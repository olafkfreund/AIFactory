"""Unit tests for the RFC-0017 Stage E (#190) workspace consumer.

The Job entrypoint (``cli/main.py``) calls ``core.workspace_fetch.maybe_unpack_workspace``
before it resolves the spec: when a packed-workspace Job sets ``WORKSPACE_URI`` it
reconstitutes ``/work`` from object storage; otherwise (the single-node co-mount
path, and every non-Job run) it is a no-op.

Both behaviours are pinned here through the artifact-store module's in-memory fake
S3, so they run on every PR without Docker, S3, or MinIO.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

_BACKEND = Path(__file__).parent.parent / "apps" / "backend"
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

from core import artifact_store as a_s  # noqa: E402
from core import workspace_fetch as wf  # noqa: E402
from core.workspace_fetch import maybe_unpack_workspace  # noqa: E402


def test_no_uri_is_noop(monkeypatch, tmp_path) -> None:
    # No WORKSPACE_URI → the co-mount path; the function must not touch the dest.
    monkeypatch.delenv("WORKSPACE_URI", raising=False)
    dest = tmp_path / "work"
    assert maybe_unpack_workspace(dest) is False
    assert not dest.exists()


def test_blank_uri_is_noop(monkeypatch, tmp_path) -> None:
    # A present-but-blank value (e.g. an unset templated env) is treated as absent.
    monkeypatch.setenv("WORKSPACE_URI", "   ")
    dest = tmp_path / "work"
    assert maybe_unpack_workspace(dest) is False
    assert not dest.exists()


def test_unpack_round_trip(monkeypatch, tmp_path) -> None:
    # Build a persistent fake store, pack a worktree into it, then assert the
    # consumer reconstitutes that exact tree at the dest from WORKSPACE_URI.
    store = a_s._fake_store()  # built BEFORE patching → no _fake_store recursion
    src = tmp_path / "src"
    (src / "pkg").mkdir(parents=True)
    (src / "main.py").write_text("print('hi')\n")
    (src / "pkg" / "mod.py").write_text("X = 1\n")
    ref = a_s.ArtifactRef(
        service="aifactory",
        job_id="proj-1:042-go",
        role="workspace",
        correlation_key=482,
    )
    uri = a_s.pack_workspace(store, ref, src)

    # The consumer constructs ArtifactStore() internally — route it to our store.
    monkeypatch.setattr(a_s, "ArtifactStore", lambda *a, **k: store)
    monkeypatch.setenv("WORKSPACE_URI", uri)
    # Stub the git safe.directory call so the test never writes the runner's
    # global gitconfig (asserted on its own in test_unpack_marks_git_safe_directory).
    monkeypatch.setattr(wf.subprocess, "run", lambda *a, **k: None)

    dest = tmp_path / "work"
    assert maybe_unpack_workspace(dest) is True
    assert (dest / "main.py").read_text() == "print('hi')\n"
    assert (dest / "pkg" / "mod.py").read_text() == "X = 1\n"


def test_unpack_marks_git_safe_directory(monkeypatch, tmp_path) -> None:
    # After a successful unpack the consumer must mark the dest git-safe: the
    # emptyDir /work mount root is root-owned while the build runs nonroot, so
    # git would otherwise refuse the repo with "dubious ownership" (#190).
    store = a_s._fake_store()
    src = tmp_path / "src"
    src.mkdir()
    (src / "f.txt").write_text("x\n")
    ref = a_s.ArtifactRef(
        service="aifactory", job_id="j", role="workspace", correlation_key=1
    )
    uri = a_s.pack_workspace(store, ref, src)
    monkeypatch.setattr(a_s, "ArtifactStore", lambda *a, **k: store)
    monkeypatch.setenv("WORKSPACE_URI", uri)

    calls: list[list[str]] = []
    monkeypatch.setattr(wf.subprocess, "run", lambda cmd, **k: calls.append(cmd))

    dest = tmp_path / "work"
    assert maybe_unpack_workspace(dest) is True
    safe = [c for c in calls if "safe.directory" in c]
    assert safe, "expected git safe.directory to be configured after unpack"
    assert str(dest) in safe[0]


def test_fetch_error_propagates(monkeypatch, tmp_path) -> None:
    # Fail-LOUD: once on the URI path there is no co-mount fallback, so a fetch
    # error must raise (not silently build on an empty /work).
    def _boom(*_a, **_k):
        raise RuntimeError("object store unreachable")

    monkeypatch.setattr(a_s, "unpack_workspace", _boom)
    monkeypatch.setattr(a_s, "ArtifactStore", lambda *a, **k: object())
    monkeypatch.setenv(
        "WORKSPACE_URI", "s3://factory-artifacts/aifactory/482/j/workspace"
    )

    dest = tmp_path / "work"
    try:
        maybe_unpack_workspace(dest)
    except RuntimeError as exc:
        assert "object store unreachable" in str(exc)
    else:
        raise AssertionError("expected the fetch error to propagate")


# ---------------------------------------------------------------------------
# Producer push-back: persist the build branch on the packed (ephemeral /work)
# path so the control-plane handoff/PR push doesn't degrade to `main` (#190).
# ---------------------------------------------------------------------------


def test_push_no_uri_is_noop(monkeypatch, tmp_path) -> None:
    monkeypatch.delenv("WORKSPACE_URI", raising=False)
    assert wf.maybe_push_workspace_branch(tmp_path, "042-x") is False


def test_push_no_worktree_is_noop(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("WORKSPACE_URI", "s3://bucket/key")
    # No .aifactory/worktrees/tasks/042-x dir → nothing to push.
    assert wf.maybe_push_workspace_branch(tmp_path, "042-x") is False


def test_push_branch_pushes_to_origin(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("WORKSPACE_URI", "s3://bucket/key")
    monkeypatch.setenv("GITHUB_TOKEN", "ghs_faketoken")  # noqa: S105 - test placeholder
    wt = tmp_path / ".aifactory" / "worktrees" / "tasks" / "042-x"
    wt.mkdir(parents=True)
    calls = []

    class _R:
        def __init__(self, stdout="", rc=0):
            self.stdout = stdout
            self.stderr = ""
            self.returncode = rc

    envs = []
    hosts = []
    recorded = []

    class Store:
        def put_bytes(self, *args, **kwargs):
            recorded.append((args, kwargs))

    monkeypatch.setattr(a_s, "ArtifactStore", Store)

    def fake_run(args, **kwargs):
        calls.append(args)
        envs.append(kwargs.get("env"))
        env = kwargs.get("env") or {}
        # the per-call dir is removed on exit: read hosts.yml at call time
        hosts.append(
            Path(env["GH_CONFIG_DIR"], "hosts.yml").read_text()
            if "GH_CONFIG_DIR" in env
            else ""
        )
        if args[:2] == ["git", "rev-parse"]:
            return _R(stdout="aifactory/042-x" if "--abbrev-ref" in args else "a" * 40)
        if args[:3] == ["git", "remote", "get-url"]:
            return _R(stdout="https://github.com/o/r.git")
        if args[:2] == ["git", "grep"]:
            return _R(rc=1)  # no filter=lfs: no LFS step (#1721)
        return _R(rc=0)  # push

    monkeypatch.setattr(wf.subprocess, "run", fake_run)
    assert wf.maybe_push_workspace_branch(tmp_path, "042-x") is True
    idx = next(i for i, c in enumerate(calls) if c[:2] == ["git", "push"])
    push, push_env = calls[idx], envs[idx]
    # Plain URL: since AIFactory#1366/#1723 the token rides in a per-call
    # GH_CONFIG_DIR, never in argv, where /proc/<pid>/cmdline publishes it.
    assert push[2] == "https://github.com/o/r.git"
    assert push[3] == "HEAD:aifactory/042-x"
    assert recorded[0][0][1] == b"a" * 40
    assert "ghs_faketoken" in hosts[idx]  # vacuity guard
    assert "GIT_PASS" not in push_env


def test_rejected_workflow_push_is_reported_per_run(
    monkeypatch, tmp_path, caplog
) -> None:
    def git(cwd: Path, *args: str) -> str:
        return subprocess.run(
            ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
        ).stdout.strip()

    origin = tmp_path / "origin.git"
    git(tmp_path, "init", "--bare", str(origin))
    wt = tmp_path / ".aifactory" / "worktrees" / "tasks" / "042-x"
    wt.mkdir(parents=True)
    git(wt, "init")
    git(wt, "checkout", "-b", "b")
    git(wt, "remote", "add", "origin", str(origin))
    workflow = wt / ".github" / "workflows" / "ci.yml"
    workflow.parent.mkdir(parents=True)
    workflow.write_text("name: ci\n")
    git(wt, "add", ".")
    git(
        wt,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.invalid",
        "commit",
        "-m",
        "workflow",
    )
    hook = origin / "hooks" / "pre-receive"
    rejection = "workflows permission denied " + "x" * 250
    hook.write_text(
        "#!/bin/sh\nwhile read old new ref; do\n"
        '  git diff-tree --root --no-commit-id --name-only -r "$new" | '
        "grep -q '^.github/workflows/' && "
        f"{{ echo '{rejection}' >&2; exit 1; }}\ndone\n"
    )
    hook.chmod(0o755)

    store = a_s._fake_store()
    monkeypatch.setattr(a_s, "ArtifactStore", lambda *a, **k: store)
    monkeypatch.setenv("WORKSPACE_URI", "s3://bucket/key")
    monkeypatch.setenv("AIFACTORY_QA_RUN_ID", "a" * 32)
    assert wf.maybe_push_workspace_branch(tmp_path, "042-x") is False
    assert rejection in caplog.text
    cp = tmp_path / "control"
    cp.mkdir()
    (cp / ".qa_evidence_run").write_text("a" * 32)
    assert wf.maybe_fetch_push_failure(cp, "042-x") is True
    marker = json.loads((cp / "build_push_failed.json").read_text())
    assert marker["branch"] == "b"
    assert "workflows permission denied" in marker["reason"]
    assert marker["at"]
    (cp / ".qa_evidence_run").write_text("b" * 32)
    assert wf.maybe_fetch_push_failure(cp, "042-x") is False
    assert not (cp / "build_push_failed.json").exists()


@pytest.mark.parametrize(
    ("message", "kind"),
    [
        ("remote: Invalid username or token.\nfatal: Authentication failed", "expired"),
        ("fatal: unable to access: The requested URL returned error: 403", "refused"),
        ("remote: Permission to a/b.git denied to x", "refused"),
        ("remote: error: GH006: Protected branch update failed", "refused"),
        ("fatal: unable to access: Could not resolve host: github.com", "network"),
        ("Command '['git', 'push']' timed out after 180 seconds", "network"),
    ],
)
def test_push_failure_kind(message, kind):
    """#2666: only an expired token and the network are the server's to repeat."""
    assert wf.push_failure_kind(message) == kind


def _branch_with(tmp_path, monkeypatch, name, text):
    store = a_s._fake_store()
    monkeypatch.setattr(a_s, "ArtifactStore", lambda *a, **k: store)
    monkeypatch.setenv("AIFACTORY_QA_RUN_ID", "a" * 32)
    repo = tmp_path / "repo"
    repo.mkdir()
    for args in (
        ["init", "-q", "-b", "b"],
        ["config", "user.name", "t"],
        ["config", "user.email", "t@example.invalid"],
    ):
        subprocess.run(["git", *args], cwd=repo, check=True)
    (repo / name).write_text(text)
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-qm", "x"], cwd=repo, check=True)
    return repo, store


def test_keep_branch_uploads_the_bundle_before_the_report(tmp_path, monkeypatch):
    repo, store = _branch_with(tmp_path, monkeypatch, "a.txt", "a")
    assert wf.keep_branch(repo, "042-x", "b", "Invalid username or token") is True
    keys = [call["Key"] for call in store._s3.calls]
    run = "a" * 32
    assert keys == [wf.bundle_key("042-x", run), wf.push_report_key("042-x", run)]
    assert wf.fetch_push_report("042-x", run)["kept"] is True


def test_report_of_a_message_that_json_makes_longer_is_readable(tmp_path, monkeypatch):
    repo, _ = _branch_with(tmp_path, monkeypatch, "a.txt", "a")
    assert wf.keep_branch(repo, "042-x", "b", "\x01" * 4000)
    report = wf.fetch_push_report("042-x", "a" * 32)
    assert report["kept"] is True
    assert report["reason"]


@pytest.mark.parametrize("why", ["lfs", "size"])
def test_keep_branch_says_why_nothing_was_kept(tmp_path, monkeypatch, why):
    pointer = (
        f"version https://git-lfs.github.com/spec/v1\noid sha256:{'1' * 64}\nsize 9\n"
    )
    repo, store = _branch_with(
        tmp_path, monkeypatch, "a.bin", pointer if why == "lfs" else "a"
    )
    if why == "size":
        monkeypatch.setattr(wf, "BUNDLE_MAX_BYTES", 1)
    assert wf.keep_branch(repo, "042-x", "b", "Invalid username or token") is False
    report = wf.fetch_push_report("042-x", "a" * 32)
    assert (report["kept"], report["not_kept"]) == (False, why)
    assert len(store._s3.calls) == 1  # the report only


# ---------------------------------------------------------------------------
# Usage propagation: token_usage.json from the packed Job's /work back to the
# control plane via object storage, so CFactory shows token usage (#190).
# ---------------------------------------------------------------------------


def test_push_usage_no_uri_is_noop(monkeypatch, tmp_path):
    monkeypatch.delenv("WORKSPACE_URI", raising=False)
    (tmp_path / "token_usage.json").write_text("{}")
    assert wf.maybe_push_usage(tmp_path, "042-x") is False


def test_push_usage_no_file_is_noop(monkeypatch, tmp_path):
    monkeypatch.setenv("WORKSPACE_URI", "s3://b/k")
    assert wf.maybe_push_usage(tmp_path, "042-x") is False


def test_usage_round_trip(monkeypatch, tmp_path):
    store = a_s._fake_store()
    monkeypatch.setattr(a_s, "ArtifactStore", lambda *a, **k: store)
    # producer: Job pushes token_usage.json
    monkeypatch.setenv("WORKSPACE_URI", "s3://b/k")
    job_spec = tmp_path / "job"
    job_spec.mkdir()
    (job_spec / "token_usage.json").write_text('{"total_tokens": 123}')
    assert wf.maybe_push_usage(job_spec, "042-x") is True
    # consumer: control-plane spec dir is empty -> fetch reconstitutes the file
    cp_spec = tmp_path / "cp"
    cp_spec.mkdir()
    assert wf.maybe_fetch_usage(cp_spec, "042-x") is True
    import json as _json

    assert (
        _json.loads((cp_spec / "token_usage.json").read_text())["total_tokens"] == 123
    )


def _seed(monkeypatch, payload):
    """Install a fake store as ArtifactStore; put ``payload`` at the usage key."""
    store = a_s._fake_store()
    monkeypatch.setattr(a_s, "ArtifactStore", lambda *a, **k: store)
    if payload is not None:
        store.put_bytes(wf._usage_key("042-x"), payload)
    return store


def _local(tmp_path, payload: bytes):
    f = tmp_path / "token_usage.json"
    f.write_bytes(payload)
    return f


def test_fetch_usage_without_s3_endpoint_keeps_local(monkeypatch, tmp_path):
    monkeypatch.delenv("S3_ENDPOINT", raising=False)
    f = _local(tmp_path, b'{"totalTokens":5}')
    assert wf.maybe_fetch_usage(tmp_path, "042-x") is False
    assert f.read_bytes() == b'{"totalTokens":5}'


def test_fetch_usage_overwrites_lower_local(monkeypatch, tmp_path):
    _seed(monkeypatch, b'{"totalTokens":500}')
    f = _local(tmp_path, b'{"totalTokens":100}')
    assert wf.maybe_fetch_usage(tmp_path, "042-x") is True
    assert json.loads(f.read_text())["totalTokens"] == 500


@pytest.mark.parametrize("local", [500, 900])
def test_fetch_usage_keeps_equal_or_higher_local(monkeypatch, tmp_path, local):
    _seed(monkeypatch, b'{"totalTokens":500}')
    body = b'{"totalTokens":%d}' % local
    f = _local(tmp_path, body)
    assert wf.maybe_fetch_usage(tmp_path, "042-x") is False
    assert f.read_bytes() == body


def test_fetch_usage_unreadable_local_is_lower(monkeypatch, tmp_path):
    _seed(monkeypatch, b'{"totalTokens":500}')
    f = _local(tmp_path, b"not json")
    assert wf.maybe_fetch_usage(tmp_path, "042-x") is True
    assert json.loads(f.read_text())["totalTokens"] == 500


@pytest.mark.parametrize(("size_delta", "expected"), [(0, True), (1, False)])
def test_fetch_usage_size_cap(monkeypatch, tmp_path, size_delta, expected):
    base = b'{"totalTokens":%d}' % 10**6
    payload = base + b" " * ((1 << 20) + size_delta - len(base))
    _seed(monkeypatch, payload)
    f = _local(tmp_path, b'{"totalTokens":1}')
    assert wf.maybe_fetch_usage(tmp_path, "042-x") is expected
    if not expected:
        assert f.read_bytes() == b'{"totalTokens":1}'


@pytest.mark.parametrize(
    "payload", [b"\x00garbage{", b"[1, 2]"], ids=["non_json", "non_dict"]
)
def test_fetch_usage_skips_bad_payload(monkeypatch, tmp_path, payload):
    _seed(monkeypatch, payload)
    f = _local(tmp_path, b'{"totalTokens":1}')
    assert wf.maybe_fetch_usage(tmp_path, "042-x") is False
    assert f.read_bytes() == b'{"totalTokens":1}'


def test_fetch_usage_no_object_leaves_local(monkeypatch, tmp_path):
    _seed(monkeypatch, None)
    f = _local(tmp_path, b'{"totalTokens":1}')
    assert wf.maybe_fetch_usage(tmp_path, "042-x") is False
    assert f.read_bytes() == b'{"totalTokens":1}'


def test_fetch_usage_failed_replace_leaves_local(monkeypatch, tmp_path):
    _seed(monkeypatch, b'{"totalTokens":500}')
    f = _local(tmp_path, b'{"totalTokens":100}')

    def _boom(*_a, **_k):
        raise OSError("replace failed")

    monkeypatch.setattr(wf.os, "replace", _boom)
    assert wf.maybe_fetch_usage(tmp_path, "042-x") is False
    assert json.loads(f.read_text())["totalTokens"] == 100
    assert [p.name for p in tmp_path.iterdir()] == ["token_usage.json"]
