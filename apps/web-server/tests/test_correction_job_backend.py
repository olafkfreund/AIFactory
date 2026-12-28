"""QA apply-correction as a Job (#2116)."""

# mypy: ignore-errors
# ruff: noqa: ARG001, ARG002, ARG005, I001, S603, S607
# (test doubles take unused args; git fixtures call the git CLI)

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

_REPO = Path(__file__).resolve().parents[3]
for _path in (_REPO / "apps/web-server", _REPO / "apps/backend"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from server.routes import execution  # noqa: E402
from server.services import agent_job_backend as ajb  # noqa: E402
from server.services import job_s3_scope  # noqa: E402
from server.services import spec_job_backend as sj  # noqa: E402
from server.services import task_control  # noqa: E402
from server.services.build_backend import (  # noqa: E402
    BuildBackendUnavailableError,
    KubeJobBuildBackend,
)

FLAG = "AIFACTORY_CORRECTION_BACKEND"


class FakeBatch:
    def __init__(self) -> None:
        self.created: list[tuple[str, dict]] = []
        self.api_client = None

    async def create_namespaced_job(self, namespace, manifest):
        self.created.append((namespace, manifest))

    async def delete_namespaced_job(self, name, namespace, *, propagation_policy):
        return None


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (FLAG, "AIFACTORY_FORBID_INPOD_AGENTS", "AIFACTORY_LOCAL_DEV"):
        monkeypatch.delenv(name, raising=False)
    sj._LIVE_SPEC_JOBS.clear()


@pytest.mark.parametrize(
    ("value", "expected"), [("", False), ("subprocess", False), ("KubeJob", True)]
)
def test_flag(monkeypatch, value, expected) -> None:
    monkeypatch.setenv(FLAG, value)
    assert ajb.correction_kubejob_enabled() is expected


def test_invalid_flag_refuses(monkeypatch) -> None:
    monkeypatch.setenv(FLAG, "k8s")
    with pytest.raises(BuildBackendUnavailableError):
        ajb.correction_kubejob_enabled()


@pytest.mark.asyncio
async def test_failed_job_releases_unpublished_handback_reservation(
    tmp_path, monkeypatch
):
    spec = tmp_path / "proj/.aifactory/specs/001"
    receipts = spec / "handback_receipts"
    receipts.mkdir(parents=True)
    (spec / "handback_received.json").write_text(json.dumps({"receipt_key": "key"}))
    (receipts / "key").touch()

    class FailedProcess:
        job_name = "failed-fixer"

        async def wait(self):
            return 1

    monkeypatch.setattr(
        "qa.correction.check_fix_cycle_assertions", lambda *_a: {"ok": True}
    )
    await ajb._await_correction(FailedProcess(), spec)
    assert not (receipts / "key").exists()


@pytest.mark.asyncio
async def test_a_cancelled_waiter_ends_after_its_job(tmp_path, monkeypatch) -> None:
    """The waiter's end releases the claim on the worktree (#2489)."""
    stop, may_end, ended = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def job() -> None:
        await stop.wait()
        await may_end.wait()
        ended.set()

    runner = asyncio.create_task(job())

    class HungProcess:
        job_name = "hung-fixer"

        async def wait(self) -> int:
            await asyncio.shield(runner)
            return -15

        def terminate(self) -> None:
            stop.set()

    monkeypatch.setattr(
        "qa.correction.check_fix_cycle_assertions", lambda *_a: {"ok": True}
    )
    waiter = asyncio.create_task(ajb._await_correction(HungProcess(), tmp_path))
    await asyncio.sleep(0)
    waiter.cancel()
    await asyncio.sleep(0.05)
    assert stop.is_set()
    assert not waiter.done()
    may_end.set()
    await waiter
    assert ended.is_set()
    result = json.loads((tmp_path / ajb._CORRECTION_RESULT_FILE).read_text())
    assert result["status"] == "failed"


def _scoped(monkeypatch, *, works: bool) -> None:
    def scope(env, ids):
        if works:
            env.pop("S3_ACCESS_KEY", None)
            env.pop("S3_SECRET_KEY", None)
            env["AWS_ACCESS_KEY_ID"] = "scoped"

    monkeypatch.setattr(job_s3_scope, "scope_job_s3", scope)
    monkeypatch.setattr(
        ajb.build_backend,
        "build_job_env",
        lambda _t, _p=None: {
            "S3_ACCESS_KEY": "a",
            "S3_SECRET_KEY": "s",
            "S3_ENDPOINT": "e",
            "GITHUB_TOKEN": "g",
            "GH_TOKEN": "g",
            "GITHUB_PERSONAL_ACCESS_TOKEN": "g2",
            "KEEP": "1",
        },
    )


def test_env_drops_github_keeps_s3_endpoint_and_scopes(monkeypatch, tmp_path) -> None:
    _scoped(monkeypatch, works=True)
    env = ajb._correction_env("t", tmp_path, ["a", "b"])
    assert env["S3_ENDPOINT"] == "e" and env["KEEP"] == "1"
    assert env["AWS_ACCESS_KEY_ID"] == "scoped"
    assert not {n for n in env if n.startswith(("GITHUB_", "GH_"))}


def test_env_refuses_when_scoping_is_a_noop(monkeypatch, tmp_path) -> None:
    _scoped(monkeypatch, works=False)  # scoping off: the bucket-wide key would stay
    with pytest.raises(BuildBackendUnavailableError):
        ajb._correction_env("t", tmp_path, ["a"])


def test_env_refuses_without_any_scoped_key(monkeypatch, tmp_path) -> None:
    _scoped(monkeypatch, works=False)
    monkeypatch.setattr(ajb.build_backend, "build_job_env", lambda _t, _p=None: {})
    with pytest.raises(BuildBackendUnavailableError):
        ajb._correction_env("t", tmp_path, ["a"])


def _project(tmp_path: Path) -> Path:
    proj = tmp_path / "proj"
    spec = proj / ".aifactory/specs/001-x"
    spec.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(proj)], check=True)
    (proj / "app.py").write_text("x = 1\n")
    subprocess.run(["git", "-C", str(proj), "add", "app.py"], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(proj),
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "commit",
            "-q",
            "-m",
            "x",
        ],
        check=True,
    )
    (spec / "QA_FIX_REQUEST.md").write_text("fix")
    return proj


def _capture_pack(monkeypatch) -> dict:
    seen: dict = {}

    def pack(store, ref, src):
        seen["files"] = sorted(
            p.relative_to(src).as_posix()
            for p in Path(src).rglob("*")
            if p.is_file() and ".git/" not in p.as_posix()
        )
        return "s3://x"

    monkeypatch.setattr("core.artifact_store.pack_workspace", pack, raising=False)
    monkeypatch.setattr(
        "core.artifact_store.ArtifactStore", lambda: None, raising=False
    )
    return seen


def test_workspace_has_clone_and_top_level_spec_files(monkeypatch, tmp_path) -> None:
    proj = _project(tmp_path)
    spec = proj / ".aifactory/specs/001-x"
    (spec / "sub").mkdir()
    (spec / "sub/inner.txt").write_text("no")
    (tmp_path / "secret").write_text("s")
    (spec / "link").symlink_to(tmp_path / "secret")
    seen = _capture_pack(monkeypatch)
    assert ajb._prepare_correction_workspace(spec, "job1") == "s3://x"
    assert "app.py" in seen["files"]
    assert ".aifactory/specs/001-x/QA_FIX_REQUEST.md" in seen["files"]
    assert not [f for f in seen["files"] if f.endswith(("inner.txt", "link"))]
    assert not (proj / ".aifactory/worktrees/corrections/job1").exists()


def test_handoff_workspace_checks_out_task_branch(monkeypatch, tmp_path) -> None:
    proj = _project(tmp_path)
    spec = proj / ".aifactory/specs/001-x"
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", "-q", str(remote)], check=True)
    subprocess.run(
        ["git", "-C", str(proj), "remote", "add", "origin", str(remote)], check=True
    )
    branch = "factory/001-x"
    subprocess.run(["git", "-C", str(proj), "branch", branch], check=True)
    subprocess.run(["git", "-C", str(proj), "push", "origin", branch], check=True)
    (spec / ".task_branch").write_text(branch + "\n")
    (spec / "handback_received.json").write_text('{"tfactory_task_id":"tf-1"}')
    tree = proj / ".aifactory/worktrees/tasks/001-x"
    subprocess.run(
        ["git", "-C", str(proj), "worktree", "add", "-q", "-b", "other", str(tree)],
        check=True,
    )
    _capture_pack(monkeypatch)
    calls: list[list[str]] = []
    real_git = ajb.build_backend._git
    monkeypatch.setattr(
        ajb.build_backend,
        "_git",
        lambda args, **kw: calls.append(args) or real_git(args, **kw),
    )

    ajb._prepare_correction_workspace(spec, "job1")
    clone_call = next(c for c in calls if c[0] == "clone")
    assert clone_call[-2] == str(proj)  # a hand-back still clones the project
    clone = proj / ".aifactory/worktrees/corrections/job1"
    assert (
        subprocess.run(
            ["git", "-C", str(clone), "symbolic-ref", "--short", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        == branch
    )


def test_workspace_does_not_follow_a_cloned_symlink(monkeypatch, tmp_path) -> None:
    proj = _project(tmp_path)
    spec = proj / ".aifactory/specs/001-x"
    target = tmp_path / "outside"
    target.write_text("keep")
    # HEAD holds a symlink at the spec filename; the working tree has a regular file.
    (spec / "notes.md").symlink_to(target)
    subprocess.run(
        ["git", "-C", str(proj), "add", "-f", str(spec / "notes.md")], check=True
    )
    subprocess.run(
        [
            "git",
            "-C",
            str(proj),
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "commit",
            "-q",
            "-m",
            "link",
        ],
        check=True,
    )
    (spec / "notes.md").unlink()
    (spec / "notes.md").write_text("real")
    _capture_pack(monkeypatch)
    ajb._prepare_correction_workspace(spec, "job1")
    assert target.read_text() == "keep"


def test_workspace_refuses_oversize_spec_file_and_symlinked_dir(
    monkeypatch, tmp_path
) -> None:
    proj = _project(tmp_path)
    spec = proj / ".aifactory/specs/001-x"
    _capture_pack(monkeypatch)
    (spec / "big").write_bytes(b"x" * (ajb._CORRECTION_SPEC_FILE_MAX_BYTES + 1))
    with pytest.raises(BuildBackendUnavailableError):
        ajb._prepare_correction_workspace(spec, "job1")
    (spec / "big").unlink()
    (tmp_path / "elsewhere").mkdir()
    corr = proj / ".aifactory/worktrees"
    corr.mkdir(parents=True)
    (corr / "corrections").symlink_to(tmp_path / "elsewhere")
    with pytest.raises(BuildBackendUnavailableError):
        ajb._prepare_correction_workspace(spec, "job2")
    assert not list((tmp_path / "elsewhere").iterdir())


@pytest.fixture
def job(monkeypatch, tmp_path):
    """Dispatch against a fake batch client; returns (batch, spec_dir, fetches)."""
    proj = _project(tmp_path)
    spec = proj / ".aifactory/specs/001-x"
    batch = FakeBatch()
    fetches: list[tuple] = []
    monkeypatch.setattr(ajb, "store_enabled", lambda: True)
    monkeypatch.setattr(ajb, "claude_oauth_token", lambda: "t")
    _scoped(monkeypatch, works=True)
    _capture_pack(monkeypatch)
    monkeypatch.setattr(
        ajb.build_backend, "_resolve_run_py_path", lambda: "/app/backend/run.py"
    )

    async def get_batch():
        return batch

    monkeypatch.setattr(KubeJobBuildBackend, "_batch_api", staticmethod(get_batch))

    async def no_logs(self, **_k):
        return None

    monkeypatch.setattr(sj.KubeJobLogStreamer, "stream", no_logs)

    async def succeeded(*_a, **_k):
        return "succeeded"

    monkeypatch.setattr(KubeJobBuildBackend, "_job_outcome", staticmethod(succeeded))

    def fetch(project, fetch_id, cancel=None, applied_paths=None):
        fetches.append((project, fetch_id))
        return True

    monkeypatch.setattr("core.workspace_fetch.fetch_correction", fetch)
    return batch, spec, fetches


async def test_dispatch_creates_job_applies_result_and_runs_guard(
    monkeypatch, job
) -> None:
    batch, spec, fetches = job
    guarded: list[Path] = []
    monkeypatch.setattr(
        "qa.correction.check_fix_cycle_assertions",
        lambda d, workspace=None: guarded.append(Path(d)),
    )
    monkeypatch.setenv("AIFACTORY_FORBID_INPOD_AGENTS", "1")  # the Job stays allowed
    from qa.correction import on_fixer_task  # noqa: PLC0415

    followed: list[asyncio.Task[None]] = []
    token = on_fixer_task.set(followed.append)  # #2489: the claim's hook
    res = await ajb.dispatch_correction_fixer(spec)
    on_fixer_task.reset(token)
    assert res["status"] == "qa_fixing" and res["scheduled"] is True
    assert followed == list(ajb._CORRECTION_WAITERS) and not followed[0].done()
    await asyncio.gather(*followed)
    pod = batch.created[0][1]["spec"]["template"]["spec"]
    assert pod["automountServiceAccountToken"] is False
    assert batch.created[0][1]["spec"]["activeDeadlineSeconds"] == 1800
    cmd = json.dumps(pod["containers"][0])
    assert "correction_job.py" in cmd and "001-x" in cmd
    env = {e["name"]: e.get("value") for e in pod["containers"][0]["env"]}
    assert env["AIFACTORY_CORRECTION_FETCH_ID"] == fetches[0][1]
    assert "GITHUB_TOKEN" not in env and "S3_ACCESS_KEY" not in env
    assert fetches[0][0] == spec.parent.parent.parent
    assert (
        json.loads((spec / "handback_job_result.json").read_text())["status"]
        == "applied"
    )
    assert guarded == [spec]


@pytest.mark.parametrize("skipped", [True, False])
async def test_job_handback_with_a_skipped_guard_publishes_nothing(
    monkeypatch, job, skipped: bool
) -> None:
    """#2535: a guard that could not do its check publishes nothing."""
    _batch, spec, _fetches = job
    _note_repo(spec.parent.parent.parent)  # the branch the Job clones
    (spec / "handback_received.json").write_text('{"tfactory_task_id": "t1"}')
    report = {"ok": True, "skipped": "error"} if skipped else {"ok": True}
    monkeypatch.setattr("qa.correction.check_fix_cycle_assertions", lambda *_a: report)
    published: list[tuple] = []

    async def publish(*args: object) -> bool:
        published.append(args)
        return True

    monkeypatch.setattr("qa.correction.publish_correction", publish)
    await ajb.dispatch_correction_fixer(spec)
    await asyncio.gather(*list(ajb._CORRECTION_WAITERS))
    assert bool(published) is not skipped


async def test_failed_fetch_is_recorded_as_failed(monkeypatch, job) -> None:
    _batch, spec, _fetches = job
    monkeypatch.setattr("core.workspace_fetch.fetch_correction", lambda *a, **k: False)
    monkeypatch.setattr(
        "qa.correction.check_fix_cycle_assertions", lambda d, workspace=None: None
    )
    await ajb.dispatch_correction_fixer(spec)
    await asyncio.gather(*ajb._CORRECTION_WAITERS)
    assert (
        json.loads((spec / "handback_job_result.json").read_text())["status"]
        == "failed"
    )


async def test_api_error_on_create_is_a_refusal(monkeypatch, job) -> None:
    batch, spec, _f = job

    async def forbidden(namespace, manifest):
        raise RuntimeError("403 Forbidden")

    monkeypatch.setattr(batch, "create_namespaced_job", forbidden)
    with pytest.raises(BuildBackendUnavailableError, match="RuntimeError"):
        await ajb.dispatch_correction_fixer(spec)


async def test_dispatch_requires_the_store(monkeypatch, job) -> None:
    _batch, spec, _f = job
    monkeypatch.setattr(ajb, "store_enabled", lambda: False)
    with pytest.raises(BuildBackendUnavailableError):
        await ajb.dispatch_correction_fixer(spec)


async def test_dispatch_refuses_without_scoped_credentials(monkeypatch, job) -> None:
    batch, spec, _f = job
    _scoped(monkeypatch, works=False)
    with pytest.raises(BuildBackendUnavailableError):
        await ajb.dispatch_correction_fixer(spec)
    assert not batch.created


# --- route -------------------------------------------------------------------


def _req(confirm: bool = True) -> execution.ApplyCorrectionRequest:
    return execution.ApplyCorrectionRequest(
        fix_request_md="fix", confirm=confirm, triage={"stub": 1}
    )


def _no_build_running(monkeypatch) -> None:
    """The running check (#2488) must not read a real job-state store."""
    idle = SimpleNamespace(
        is_running_anywhere=AsyncMock(return_value=False),
        claim_fixer=AsyncMock(
            return_value=MagicMock(followed=False, release=AsyncMock())
        ),
    )
    monkeypatch.setattr(execution, "get_agent_service", lambda: idle)
    monkeypatch.setattr(execution, "has_task_worktree", lambda _s: True)  # #2535


@pytest.fixture
def route(monkeypatch, tmp_path):
    monkeypatch.setattr(
        execution, "_resolve_task", lambda _t: ("p", "s", tmp_path, tmp_path)
    )
    calls: list[dict] = []

    async def fake_apply(spec_dir, md, **kw):
        calls.append(kw)
        return {"success": False}  # no receipt or audit side effects

    monkeypatch.setattr(execution, "apply_correction", fake_apply)
    monkeypatch.setattr(execution, "keeps_queued_place", AsyncMock(return_value=False))
    _no_build_running(monkeypatch)
    return calls


async def test_route_refusal_unchanged_when_flag_unset(monkeypatch, route) -> None:
    monkeypatch.setenv("AIFACTORY_FORBID_INPOD_AGENTS", "1")
    with pytest.raises(HTTPException) as exc:
        await execution.apply_task_correction("p:s", _req(), _access={})
    assert exc.value.status_code == 409 and "disabled" in exc.value.detail
    assert route == []  # nothing written, nothing run


async def test_route_flag_on_uses_job_fixer_under_forbid(monkeypatch, route) -> None:
    monkeypatch.setenv("AIFACTORY_FORBID_INPOD_AGENTS", "1")
    monkeypatch.setenv(FLAG, "kubejob")
    await execution.apply_task_correction("p:s", _req(), _access={})
    assert route[0]["fixer_fn"] is ajb.dispatch_correction_fixer


async def test_route_flag_off_and_no_forbid_keeps_in_pod_fixer(
    monkeypatch, route
) -> None:
    await execution.apply_task_correction("p:s", _req(), _access={})
    assert route[0]["fixer_fn"] is None


async def test_route_carries_task_id_but_ignores_callback_url(route) -> None:
    request = _req()
    request.tfactory_task_id = "tf-1"
    request.tfactory_callback_url = "https://caller.example/steal"
    await execution.apply_task_correction("p:s", request, _access={})
    assert route[0]["tfactory_task_id"] == "tf-1"
    assert "tfactory_callback_url" not in route[0]


async def test_route_passes_retry_only_after_a_rejected_approval(
    monkeypatch, route
) -> None:
    await execution.apply_task_correction("p:s", _req(), _access={})
    assert route[0]["retry"] is False
    monkeypatch.setattr(execution, "approval_rejected", lambda _d: True)
    monkeypatch.setattr(execution, "require_approval_clear", lambda *_a, **_k: None)
    await execution.apply_task_correction("p:s", _req(), _access={})
    assert route[1]["retry"] is True


async def test_route_preview_is_not_refused(monkeypatch, route) -> None:
    monkeypatch.setenv("AIFACTORY_FORBID_INPOD_AGENTS", "1")
    await execution.apply_task_correction("p:s", _req(confirm=False), _access={})
    assert route[0]["fixer_fn"] is None


async def test_route_invalid_flag_refuses_before_anything_runs(
    monkeypatch, route
) -> None:
    monkeypatch.setenv(FLAG, "k8s")  # the app maps this error to a 503
    with pytest.raises(BuildBackendUnavailableError):
        await execution.apply_task_correction("p:s", _req(), _access={})
    assert route == []


async def test_route_dispatch_failure_propagates_without_fallback(
    monkeypatch, tmp_path
) -> None:
    monkeypatch.setenv(FLAG, "kubejob")
    monkeypatch.setattr(
        execution,
        "get_settings",
        lambda: SimpleNamespace(REQUIRE_CORRECTION_TRIAGE=False),
    )
    monkeypatch.setattr(
        execution, "_resolve_task", lambda _t: ("p", "s", tmp_path, tmp_path)
    )

    async def boom(*_a, **_k):
        raise AssertionError("in-pod fixer must not run")

    monkeypatch.setattr("qa.correction._default_fixer", boom)

    async def refuse(_spec):
        raise BuildBackendUnavailableError("requires DATABASE_URL")

    monkeypatch.setattr(execution, "dispatch_correction_fixer", refuse)
    monkeypatch.setattr(execution, "keeps_queued_place", AsyncMock(return_value=False))
    _no_build_running(monkeypatch)
    with pytest.raises(BuildBackendUnavailableError, match="DATABASE_URL"):
        await execution.apply_task_correction(
            "p:s",
            execution.ApplyCorrectionRequest(fix_request_md="fix", confirm=True),
            _access={},
        )
    assert (tmp_path / "QA_FIX_REQUEST.md").exists()  # request kept; nothing ran


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _note_repo(proj: Path) -> tuple[Path, Path, str, str]:
    """A task worktree with a pushed branch and one staged file."""
    tree = proj / ".aifactory/worktrees/tasks/001-x"
    _git(proj, "worktree", "add", "-q", "-b", "factory/001-x", str(tree))
    (tree / "task.py").write_text("y = 1\n")
    odd = "[id].py"  # a pathspec would also match i.py
    (tree / odd).write_text("a = 1\n")
    (tree / "i.py").write_text("b = 1\n")
    _git(tree, "add", "task.py", "i.py", ":(literal)[id].py")
    _git(tree, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "task")
    main_head = _git(proj, "rev-parse", "HEAD")
    remote = proj.parent / "remote.git"
    subprocess.run(["git", "init", "--bare", "-q", str(remote)], check=True)
    _git(proj, "remote", "add", "origin", str(remote))
    _git(proj, "push", "-q", "origin", "factory/001-x")  # an open PR's branch
    (tree / "staged.py").write_text("z = 1\n")
    _git(tree, "add", "staged.py")
    return tree, remote, odd, main_head


@pytest.mark.parametrize(
    "case",
    ["lands", "paused", "unreadable", "guard_refuses", "guard_skipped", "tree_gone"],
)
async def test_human_correction_works_on_the_task_worktree(  # noqa: PLR0915 - one assert block per case
    monkeypatch: pytest.MonkeyPatch, job: tuple, case: str
) -> None:
    """#2503: a person's note makes the Job clone, fill and commit the task's tree."""
    _batch, spec, fetches = job
    (spec / "handback_received.json").write_text('{"human_note": true}')
    proj = spec.parent.parent.parent
    tree, remote, odd, main_head = _note_repo(proj)
    guarded: list[tuple[Path, str]] = []

    def guard(_spec: Path, workspace: Path) -> dict:
        guarded.append((workspace, _git(remote, "rev-parse", "factory/001-x")))
        if case == "guard_skipped":  # the guard could not do its check
            return {"ok": True, "skipped": "error"}
        return {"ok": case != "guard_refuses"}

    monkeypatch.setattr("qa.correction.check_fix_cycle_assertions", guard)
    pushed_head = _git(remote, "rev-parse", "factory/001-x")
    if case == "tree_gone":  # removed while the Job runs

        async def removed(*_args: object) -> str:
            _git(proj, "worktree", "remove", "--force", str(tree))
            return "succeeded"

        monkeypatch.setattr(KubeJobBuildBackend, "_job_outcome", staticmethod(removed))
    seen = _capture_pack(monkeypatch)

    def fetch(
        target: Path,
        fetch_id: str,
        cancel: object = None,
        applied_paths: list[str] | None = None,
    ) -> bool:
        fetches.append((target, fetch_id))
        (Path(target) / "task.py").write_text("y = 2\n")
        (Path(target) / odd).write_text("a = 2\n")
        (Path(target) / "i.py").write_text("b = 2\n")  # not part of the fix
        applied_paths.extend(["task.py", odd])
        if case == "paused":
            task_control.write_control(
                spec, status="human_review", review_reason="approval_rejected"
            )
        if case == "unreadable":
            task_control.control_file_path(spec).write_text("{")
        return True

    monkeypatch.setattr("core.workspace_fetch.fetch_correction", fetch)
    await ajb.dispatch_correction_fixer(spec)
    await asyncio.gather(*list(ajb._CORRECTION_WAITERS))

    assert "task.py" in seen["files"]
    if case == "tree_gone":  # nothing fetched, so no folder is recreated
        assert not fetches and not tree.exists()
        assert _git(proj, "rev-parse", "HEAD") == main_head
        assert _git(remote, "rev-parse", "factory/001-x") == pushed_head
        return
    assert fetches[0][0] == tree
    assert _git(proj, "rev-parse", "HEAD") == main_head
    assert guarded[0] == (tree, pushed_head)  # the guard runs before any push
    if case in ("paused", "unreadable"):  # #2579: all kept, off the task branch
        assert _git(tree, "show", "HEAD:task.py") == "y = 1"
        kept = _git(tree, "for-each-ref", "--format=%(refname)", "refs/aifactory")
        assert _git(tree, "show", f"{kept}:task.py") == "y = 2"
        assert _git(tree, "show", f"{kept}:staged.py") == "z = 1"
        assert _git(remote, "rev-parse", "factory/001-x") == pushed_head
        return
    assert "staged.py" in _git(tree, "diff", "--cached", "--name-only")
    assert _git(tree, "show", "HEAD:i.py") == "b = 1"
    if case.startswith("guard"):
        assert _git(tree, "show", "HEAD:task.py") == "y = 1"
    else:
        assert _git(tree, "show", "HEAD:task.py") == "y = 2"
        assert _git(tree, "show", "HEAD:[id].py") == "a = 2"
    if case == "lands":
        assert _git(remote, "show", "factory/001-x:task.py") == "y = 2"
    else:
        assert _git(remote, "rev-parse", "factory/001-x") == pushed_head


async def test_a_second_job_note_cannot_pass_a_refused_guard(
    monkeypatch: pytest.MonkeyPatch, job: tuple
) -> None:
    """#2503: the refused files stay in the tree and are not the new baseline."""
    _batch, spec, _fetches = job
    (spec / "handback_received.json").write_text('{"human_note": true}')
    tree, _remote, _odd, _main = _note_repo(spec.parent.parent.parent)
    (tree / "test_a.py").write_text("def test_a():\n    assert 1\n    assert 2\n")
    _git(tree, "add", "test_a.py")
    _git(tree, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "test")
    head = _git(tree, "rev-parse", "HEAD")
    edits = [("test_a.py", "def test_a():\n    assert 1\n"), ("task.py", "y = 3\n")]

    def fetch(
        target: Path,
        fetch_id: str,
        cancel: object = None,
        applied_paths: list[str] | None = None,
    ) -> bool:
        name, text = edits.pop(0)
        (Path(target) / name).write_text(text)
        applied_paths.append(name)
        return True

    monkeypatch.setattr("core.workspace_fetch.fetch_correction", fetch)
    for _ in range(2):
        await ajb.dispatch_correction_fixer(spec)
        await asyncio.gather(*list(ajb._CORRECTION_WAITERS))
        assert _git(tree, "rev-parse", "HEAD") == head


async def test_human_correction_is_not_dispatched_without_a_worktree(
    job: tuple,
) -> None:
    """#2503: the worktree may go after the route checked it."""
    _batch, spec, fetches = job
    (spec / "handback_received.json").write_text('{"human_note": true}')
    (spec.parent.parent.parent / ".aifactory/worktrees/tasks/001-x").mkdir(parents=True)
    with pytest.raises(BuildBackendUnavailableError, match="worktree"):
        await ajb.dispatch_correction_fixer(spec)
    assert not fetches


def test_unreadable_control_file_counts_as_paused(tmp_path: Path) -> None:
    """#2503: nothing is pushed and nothing raises when the pause cannot be read."""
    from qa.correction import land_correction  # noqa: PLC0415 - new in #2503

    spec = tmp_path / "spec"
    path = task_control.control_file_path(spec)
    path.parent.mkdir(parents=True)
    path.write_text("{")
    tree = tmp_path / "tree"
    tree.mkdir()
    _git(tree, "init", "-q", "-b", "t")
    # An unborn HEAD would fail before the pause is read.
    who = ("-c", "user.name=t", "-c", "user.email=t@t")
    _git(tree, *who, "commit", "-qm", "base", "--allow-empty")
    base = _git(tree, "rev-parse", "HEAD")
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", "-q", str(remote)], check=True)
    _git(tree, "remote", "add", "origin", str(remote))
    _git(tree, "push", "-q", "origin", "t")
    (tree / "fix.py").write_text("x = 1\n")

    assert land_correction(spec, tree) is False
    assert _git(tree, "show", "HEAD:fix.py") == "x = 1"  # committed here
    assert _git(remote, "rev-parse", "t") == base  # and not pushed
