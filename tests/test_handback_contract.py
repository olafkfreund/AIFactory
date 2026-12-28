"""Tests for the typed handback triage contract + assertion-pinning guard (#467).

Three layers:
  - ``validate_triage_report`` — the dependency-free schema gate.
  - ``assertion_guard`` — the additive-only diff-gate on AIFactory's own tests.
  - ``apply_correction`` — the seam wiring them together: a malformed triage
    report blocks the QA Fixer; a legacy markdown-only POST still runs it.
"""

# ruff: noqa: S603, S607

from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from pfactory import tfactory_client
from qa.assertion_guard import (
    count_assertions,
    guard_assertion_manifest,
    snapshot_test_assertions,
)
from qa.correction import (
    apply_correction,
    check_fix_cycle_assertions,
    publish_correction,
    snapshot_correction_workspace,
)
from qa.handback_contract import CONTRACT_VERSION, validate_triage_report

FIX_MD = "# QA Fix Request\n\nLogin returns 500. Fix the handler."


# ── contract validation ──────────────────────────────────────────────────────


def test_valid_triage_with_failing_tests():
    v = validate_triage_report(
        {
            "source": "triage",
            "failing_tests": [
                {"test_id": "t1", "reason": "got 500 want 200", "file": "api.py"},
            ],
            "manifest_hash": "abc123",
            "correlation_key": "412",
        }
    )
    assert v.ok is True
    assert v.errors == []
    assert v.failing_test_count == 1
    assert v.manifest_hash == "abc123"
    assert v.correlation_key == "412"
    assert v.contract_version == CONTRACT_VERSION


def test_valid_visual_inspection_without_failing_tests():
    v = validate_triage_report({"source": "visual_inspection", "has_visual_plan": True})
    assert v.ok is True


def test_reject_non_object():
    assert validate_triage_report("nope").ok is False
    assert validate_triage_report(None).ok is False


def test_reject_missing_source():
    v = validate_triage_report({"failing_tests": [{"test_id": "t", "reason": "r"}]})
    assert v.ok is False
    assert any("source" in e for e in v.errors)


def test_reject_failing_test_missing_fields():
    v = validate_triage_report(
        {
            "source": "triage",
            "failing_tests": [{"test_id": "", "reason": "r"}, {"file": "x"}],
        }
    )
    assert v.ok is False
    assert any("test_id" in e for e in v.errors)
    assert any("reason" in e for e in v.errors)


def test_reject_nothing_to_act_on():
    v = validate_triage_report({"source": "triage", "failing_tests": []})
    assert v.ok is False
    assert any("nothing to act on" in e for e in v.errors)


def test_manifest_hash_must_be_string():
    v = validate_triage_report(
        {
            "source": "triage",
            "failing_tests": [{"test_id": "t", "reason": "r"}],
            "manifest_hash": 12345,
        }
    )
    assert v.ok is False


# ── assertion guard ──────────────────────────────────────────────────────────


def test_count_assertions_across_styles():
    py = (
        "def test_x():\n    assert a == 1\n    self.assertEqual(a, b)\n    assert (c)\n"
    )
    # bare `assert a == 1`, self.assertEqual(...), assert (c) → 3
    assert count_assertions(py) == 3
    ts = "it('x', () => { expect(a).toBe(1); assert(b); assert.equal(c, d); })"
    assert (
        count_assertions(ts) == 3
    )  # expect(, assert(, assert.equal( — no double count


def test_snapshot_counts_test_files(tmp_path: Path):
    (tmp_path / "test_a.py").write_text(
        "def test_a():\n    assert 1 == 1\n    assert 2\n"
    )
    (tmp_path / "b_test.py").write_text("def test_b():\n    assert True\n")
    (tmp_path / "helpers.py").write_text("assert 9  # not a test file\n")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "test_skip.py").write_text("assert 1\n")
    snap = snapshot_test_assertions(tmp_path)
    assert snap == {"test_a.py": 2, "b_test.py": 1}  # prunes non-tests + node_modules


def test_guard_flags_reduced_and_removed():
    before = {"test_a.py": 3, "test_b.py": 2}
    after = {"test_a.py": 1}  # a weakened, b removed
    report = guard_assertion_manifest(before, after)
    assert report.ok is False
    kinds = {v.path: v.kind for v in report.violations}
    assert kinds == {"test_a.py": "assertions_reduced", "test_b.py": "file_removed"}


def test_guard_allows_additive_changes():
    before = {"test_a.py": 2}
    after = {"test_a.py": 5, "test_new.py": 3}  # more asserts + new file
    assert guard_assertion_manifest(before, after).ok is True


# ── apply_correction integration ─────────────────────────────────────────────


async def _fake_fixer_factory(calls):
    async def fake_fixer(spec_dir):
        calls.append(spec_dir)
        return {"status": "qa_fixing"}

    return fake_fixer


async def test_malformed_triage_blocks_the_fixer(tmp_path: Path):
    calls: list = []
    res = await apply_correction(
        tmp_path,
        FIX_MD,
        confirm=True,
        fixer_fn=await _fake_fixer_factory(calls),
        triage={"source": "triage", "failing_tests": []},  # nothing to act on
        correlation_key="412",
    )
    assert res["success"] is False
    assert res["rejected"] is True
    assert res["started"] is False
    assert res["correlation_key"] == "412"
    assert res["validation_errors"]
    assert calls == []  # fixer never ran
    assert not (tmp_path / "QA_FIX_REQUEST.md").exists()  # nothing written


async def test_valid_triage_runs_fixer_and_records_manifest(tmp_path: Path):
    # A realistic spec layout so the project-root walk is well-defined.
    spec = tmp_path / "proj" / ".aifactory" / "specs" / "001"
    spec.mkdir(parents=True)
    calls: list = []
    res = await apply_correction(
        spec,
        FIX_MD,
        confirm=True,
        fixer_fn=await _fake_fixer_factory(calls),
        triage={
            "source": "triage",
            "failing_tests": [{"test_id": "t1", "reason": "500 not 200"}],
            "manifest_hash": "deadbeef",
            "correlation_key": "412",
        },
    )
    assert res["success"] is True and res["started"] is True
    assert res["manifest_hash"] == "deadbeef"
    assert res["correlation_key"] == "412"
    assert calls == [spec]
    record = json.loads((spec / "handback_received.json").read_text())
    assert record["manifest_hash"] == "deadbeef"
    assert record["correlation_key"] == "412"
    assert record["failing_test_count"] == 1
    assert "assertion_baseline" in record  # baseline captured for the guard


async def test_legacy_markdown_only_still_runs(tmp_path: Path):
    """Non-breaking: no triage block → today's behaviour, fixer runs."""
    calls: list = []
    res = await apply_correction(
        tmp_path,
        FIX_MD,
        confirm=True,
        fixer_fn=await _fake_fixer_factory(calls),
    )
    assert res["success"] is True and res["started"] is True
    assert calls == [tmp_path]
    assert (tmp_path / "QA_FIX_REQUEST.md").read_text() == FIX_MD


@pytest.mark.asyncio
async def test_non_adopted_handback_without_a_worktree_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    import phase_config
    from core import client as client_module
    from core import contract_trust
    from qa import correction, fixer

    spec = tmp_path / ".aifactory/specs/001"
    spec.mkdir(parents=True)
    (spec / "handback_received.json").write_text('{"tfactory_task_id":"t1"}')
    selected = []

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

    def create(project_dir, *_args, **_kwargs):
        selected.append(project_dir)
        return Client()

    async def run(*_args, **_kwargs):
        return "fixed", None

    async def publish(*_args):
        return True

    monkeypatch.setattr(
        contract_trust, "trusted_contract", lambda *_a: ("legacy", None, "")
    )
    monkeypatch.setattr(client_module, "create_client", create)
    monkeypatch.setattr(phase_config, "get_phase_model", lambda *_a: "claude")
    monkeypatch.setattr(phase_config, "get_phase_thinking_budget", lambda *_a: None)
    monkeypatch.setattr(phase_config, "infer_provider_from_model", lambda *_a: "claude")
    monkeypatch.setattr(fixer, "run_qa_fixer_session", run)
    monkeypatch.setattr(correction, "publish_correction", publish)
    assert not await correction._run_fixer_bg(spec)
    assert selected == []


@pytest.mark.asyncio
async def test_human_correction_fixer_uses_the_task_worktree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    import phase_config
    from core import client as client_module
    from core import contract_trust
    from qa import correction, fixer

    spec = tmp_path / ".aifactory/specs/001"
    spec.mkdir(parents=True)
    (spec / "handback_received.json").write_text('{"human_note":true}')
    tree = tmp_path / ".aifactory/worktrees/tasks/001"
    remote = tmp_path / "remote.git"

    def git(cwd: Path, *args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True
        ).stdout.strip()

    subprocess.run(["git", "init", "--bare", "-q", str(remote)], check=True)
    subprocess.run(["git", "init", "-q", "-b", "factory/001", str(tree)], check=True)
    identity = ("-c", "user.name=t", "-c", "user.email=t@t")
    git(tree, *identity, "commit", "-q", "--allow-empty", "-m", "base")
    git(tree, "remote", "add", "origin", str(remote))
    git(tree, "push", "-q", "origin", "factory/001")
    selected, guarded = [], []

    class Client:
        async def __aenter__(self) -> Client:
            return self

        async def __aexit__(self, *_args: object) -> None:
            return None

    def create(project_dir: Path, *_args: object, **_kwargs: object) -> Client:
        selected.append(project_dir)
        return Client()

    async def run(*_args: object, **_kwargs: object) -> tuple[str, None]:
        (tree / "fix.py").write_text("x = 1\n")  # left uncommitted by the agent
        (tree / ".aifactory-status").write_text("{}")  # bookkeeping
        return "fixed", None

    monkeypatch.setattr(
        correction,
        "snapshot_correction_workspace",
        lambda _spec, workspace: guarded.append(workspace),
    )
    uploaded: list[str] = []

    def upload(_run: object, ref: str) -> None:
        # Before the push: origin does not have the fix yet.
        assert git(remote, "rev-parse", "factory/001") != git(tree, "rev-parse", ref)
        uploaded.append(ref)

    def guard(_spec: Path, workspace: Path) -> dict:
        guarded.append(workspace)
        return {"ok": True}

    monkeypatch.setattr(correction, "lfs_upload", upload)
    monkeypatch.setattr(correction, "check_fix_cycle_assertions", guard)
    monkeypatch.setattr(
        contract_trust, "trusted_contract", lambda *_a: ("legacy", None, "")
    )
    monkeypatch.setattr(client_module, "create_client", create)
    monkeypatch.setattr(phase_config, "get_phase_model", lambda *_a: "claude")
    monkeypatch.setattr(phase_config, "get_phase_thinking_budget", lambda *_a: None)
    monkeypatch.setattr(phase_config, "infer_provider_from_model", lambda *_a: "claude")
    monkeypatch.setattr(fixer, "run_qa_fixer_session", run)
    assert await correction._run_fixer_bg(spec, human=True)
    assert uploaded == ["HEAD"]
    assert selected == [tree]  # #2503: never the main checkout
    assert guarded == [tree, tree]  # baseline and check
    assert git(tree, "status", "--porcelain") == "?? .aifactory-status"
    assert git(remote, "ls-tree", "--name-only", "factory/001") == "fix.py"
    assert git(remote, "show", "factory/001:fix.py") == "x = 1"


@pytest.mark.asyncio
async def test_refused_note_leaves_no_commit_and_a_second_note_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#2503: the fixer commits itself; a retry must not reset the guard."""
    import phase_config
    from core import client as client_module
    from qa import correction, fixer

    spec = tmp_path / ".aifactory/specs/001"
    spec.mkdir(parents=True)
    (spec / "handback_received.json").write_text('{"human_note":true}')
    tree = tmp_path / ".aifactory/worktrees/tasks/001"

    def git(*args: str) -> str:
        return subprocess.run(
            [
                "git",
                "-C",
                str(tree),
                "-c",
                "user.name=t",
                "-c",
                "user.email=t@t",
                *args,
            ],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    strong = "def test_a():\n    assert 1\n    assert 2\n"
    weak = "def test_a():\n    assert 1\n"
    subprocess.run(["git", "init", "-q", "-b", "factory/001", str(tree)], check=True)
    (tree / "test_a.py").write_text(strong)
    git("add", "-A")
    git("commit", "-qm", "base")
    base = git("rev-parse", "HEAD")

    class Client:
        async def __aenter__(self) -> Client:
            return self

        async def __aexit__(self, *_args: object) -> None:
            return None

    edit: list[str | None] = [weak]
    result = ["error"]

    async def run(*_args: object, **_kwargs: object) -> tuple[str, None]:
        if edit[0]:
            (tree / "test_a.py").write_text(edit[0])
        (tree / "fix.py").write_text("x = 1\n")
        git("add", "-A")
        git("commit", "-qm", "fix", "--allow-empty")  # as qa_fixer.md tells it to
        return result[0], None

    monkeypatch.setattr(client_module, "create_client", lambda *_a, **_k: Client())
    monkeypatch.setattr(phase_config, "get_phase_model", lambda *_a: "claude")
    monkeypatch.setattr(phase_config, "get_phase_thinking_budget", lambda *_a: None)
    monkeypatch.setattr(phase_config, "infer_provider_from_model", lambda *_a: "claude")
    monkeypatch.setattr(fixer, "run_qa_fixer_session", run)

    # A guard that could not do its check refuses, like a failed check.
    result[0] = "fixed"
    with monkeypatch.context() as broken:
        broken.setattr(
            correction,
            "check_fix_cycle_assertions",
            lambda *_a: {"ok": True, "violations": [], "skipped": "error"},
        )
        assert not await correction._run_fixer_bg(spec, human=True)
    assert git("rev-parse", "HEAD") == base

    # A fixer that fails after committing is judged too.
    result[0] = "error"
    assert not await correction._run_fixer_bg(spec, human=True)
    assert git("rev-parse", "HEAD") == base
    assert (tree / "test_a.py").read_text() == weak  # the files stay

    edit[0], result[0] = None, "fixed"  # the second note leaves the test as it is
    assert not await correction._run_fixer_bg(spec, human=True)
    assert git("rev-parse", "HEAD") == base

    edit[0] = strong
    assert await correction._run_fixer_bg(spec, human=True)
    assert git("show", "HEAD:fix.py") == "x = 1"
    assert not (spec / "note_assertion_baseline.json").exists()

    # After a person commits or restores the tree, the baseline is fresh again.
    (spec / "note_assertion_baseline.json").write_text('{"gone_test.py": 9}')
    edit[0] = None
    assert await correction._run_fixer_bg(spec, human=True)


def test_land_correction_leaves_a_stopped_rebase_alone(tmp_path: Path) -> None:
    """#2503: a commit there would replace the commit being replayed."""
    from qa.correction import land_correction

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@t"]
            + list(args),
            check=False,
            capture_output=True,
            text=True,
        ).stdout.strip()

    git("init", "-q", "-b", "main")
    (tmp_path / "f").write_text("base")
    git("add", "f")
    git("commit", "-qm", "base")
    git("checkout", "-qb", "task")
    (tmp_path / "f").write_text("task")
    git("commit", "-qam", "feat: the task work")
    git("checkout", "-q", "main")
    (tmp_path / "f").write_text("main")
    git("commit", "-qam", "main moves")
    git("checkout", "-q", "task")
    git("rebase", "main")
    head = git("rev-parse", "HEAD")
    (tmp_path / "f").write_text("resolved")

    assert not land_correction(tmp_path, tmp_path)
    assert git("rev-parse", "HEAD") == head
    assert git("diff", "--cached", "--name-only", "--diff-filter=AMD") == ""


@pytest.mark.asyncio
async def test_other_fixer_runs_are_not_moved_or_committed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#2503: the PR watcher commits and pushes its own fixes, also after a note."""
    import phase_config
    from core import client as client_module
    from qa import correction, fixer

    spec = tmp_path / ".aifactory/specs/001"
    spec.mkdir(parents=True)
    (spec / "handback_received.json").write_text('{"human_note":true}')
    tree = tmp_path / ".aifactory/worktrees/tasks/001"
    tree.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(tree)], check=True)
    selected: list[Path] = []
    landed: list[object] = []

    class Client:
        async def __aenter__(self) -> Client:
            return self

        async def __aexit__(self, *_args: object) -> None:
            return None

    def create(project_dir: Path, *_args: object, **_kwargs: object) -> Client:
        selected.append(project_dir)
        return Client()

    async def run(*_args: object, **_kwargs: object) -> tuple[str, None]:
        return "fixed", None

    monkeypatch.setattr(correction, "land_correction", landed.append)
    monkeypatch.setattr(client_module, "create_client", create)
    monkeypatch.setattr(phase_config, "get_phase_model", lambda *_a: "claude")
    monkeypatch.setattr(phase_config, "get_phase_thinking_budget", lambda *_a: None)
    monkeypatch.setattr(phase_config, "infer_provider_from_model", lambda *_a: "claude")
    monkeypatch.setattr(fixer, "run_qa_fixer_session", run)
    assert await correction._run_fixer_bg(spec, tree=tree)
    assert selected == [tree]
    assert landed == []


@pytest.mark.asyncio
async def test_portal_fixer_is_told_it_runs_a_persons_note(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from qa import correction

    (tmp_path / "handback_received.json").write_text('{"human_note":true}')
    run = AsyncMock(return_value=True)
    monkeypatch.setattr(correction, "_run_fixer_bg", run)
    await correction._default_fixer(tmp_path)
    await asyncio.sleep(0)
    run.assert_awaited_once_with(tmp_path, human=True)


@pytest.mark.asyncio
async def test_default_fixer_without_a_note_is_not_run_as_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#2503: only a portal note is moved to the worktree and committed."""
    from qa import correction

    (tmp_path / "handback_received.json").write_text("{}")
    run = AsyncMock(return_value=True)
    monkeypatch.setattr(correction, "_run_fixer_bg", run)
    await correction._default_fixer(tmp_path)
    await asyncio.sleep(0)
    run.assert_awaited_once_with(tmp_path)


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["missing", "plain", "detached"])
async def test_human_note_never_falls_back_to_the_main_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    """#2503: the worktree may go or change after the route checked it."""
    from core import client as client_module
    from qa import correction

    subprocess.run(["git", "init", "-q", "-b", "main", str(tmp_path)], check=True)
    spec = tmp_path / ".aifactory/specs/001"
    spec.mkdir(parents=True)
    (spec / "handback_received.json").write_text('{"human_note":true}')
    (tmp_path / "loose.py").write_text("x = 1\n")
    tree = tmp_path / ".aifactory/worktrees/tasks/001"
    if state == "plain":
        tree.mkdir(parents=True)
    elif state == "detached":
        subprocess.run(["git", "init", "-q", "-b", "t", str(tree)], check=True)
        (tree / ".git/HEAD").write_text("0" * 40 + "\n")
    created: list[object] = []
    monkeypatch.setattr(
        client_module, "create_client", lambda *a, **k: created.append(a)
    )

    assert not await correction._run_fixer_bg(spec, human=True)
    assert not correction.land_correction(spec, tree)
    assert created == []  # no agent session
    staged = subprocess.run(
        ["git", "-C", str(tmp_path), "diff", "--cached", "--name-only"],
        check=True,
        capture_output=True,
        text=True,
    )
    assert staged.stdout == ""


def test_unrecorded_human_note_does_not_start(tmp_path: Path) -> None:
    """#2503: without the record the fixer would treat it as any other run."""
    from qa.correction import record_handback

    with pytest.raises(OSError):
        record_handback(
            tmp_path / "gone",
            source="human_review",
            correlation_key=None,
            manifest_hash=None,
            failing_test_count=0,
            triage_present=False,
            human_note=True,
        )


@pytest.mark.asyncio
async def test_nonadopted_fixer_checks_out_task_branch_before_editing(
    tmp_path, monkeypatch
):
    import phase_config
    from core import client as client_module
    from core import contract_trust
    from qa import correction, fixer

    spec = tmp_path / ".aifactory/specs/001"
    spec.mkdir(parents=True)
    (spec / "handback_received.json").write_text('{"tfactory_task_id":"t1"}')
    worktree = tmp_path / ".aifactory/worktrees/tasks/001"
    (worktree / ".git").mkdir(parents=True)
    calls = []

    def run(args, **_kwargs):
        calls.append(args)
        return subprocess.CompletedProcess(
            args, 0, stdout="dev\n" if "symbolic-ref" in args else ""
        )

    class Client:
        async def __aenter__(self):
            assert any(args[1] == "checkout" for args in calls)
            return self

        async def __aexit__(self, *_args):
            return None

    monkeypatch.setattr(correction.subprocess, "run", run)
    monkeypatch.setattr(
        contract_trust, "trusted_contract", lambda *_a: ("legacy", None, "")
    )
    monkeypatch.setattr(
        client_module,
        "create_client",
        lambda project, *_a, **_k: (
            Client() if project == worktree else pytest.fail("wrong checkout")
        ),
    )
    monkeypatch.setattr(phase_config, "get_phase_model", lambda *_a: "claude")
    monkeypatch.setattr(phase_config, "get_phase_thinking_budget", lambda *_a: None)
    monkeypatch.setattr(phase_config, "infer_provider_from_model", lambda *_a: "claude")

    async def fixed(*_a, **_k):
        return "fixed", None

    async def publish(*_a):
        return True

    monkeypatch.setattr(fixer, "run_qa_fixer_session", fixed)
    monkeypatch.setattr(correction, "publish_correction", publish)
    assert await correction._run_fixer_bg(spec)
    assert [args[1] for args in calls if args[1] in ("fetch", "checkout")] == [
        "fetch",
        "checkout",
    ]


def test_check_fix_cycle_flags_weakened_assertions(tmp_path: Path):
    """End-to-end guard: baseline recorded, then a test loses an assertion."""
    proj = tmp_path / "proj"
    spec = proj / ".aifactory" / "specs" / "001"
    spec.mkdir(parents=True)
    test_file = proj / "test_login.py"
    test_file.write_text("def test_login():\n    assert a\n    assert b\n")

    # Record a handback baseline (snapshots the project's test assertions now).
    from qa.correction import record_handback

    record_handback(
        spec,
        source="triage",
        correlation_key="412",
        manifest_hash="h1",
        failing_test_count=1,
        triage_present=True,
    )

    # The fixer weakens the test to make it pass.
    test_file.write_text("def test_login():\n    assert a\n")  # dropped one assert

    report = check_fix_cycle_assertions(spec)
    assert report["ok"] is False
    assert report["correlation_key"] == "412"
    assert report["violations"][0]["path"] == "test_login.py"
    assert report["violations"][0]["kind"] == "assertions_reduced"


def test_check_fix_cycle_ok_when_additive(tmp_path: Path):
    proj = tmp_path / "proj"
    spec = proj / ".aifactory" / "specs" / "001"
    spec.mkdir(parents=True)
    test_file = proj / "test_login.py"
    test_file.write_text("def test_login():\n    assert a\n")

    from qa.correction import record_handback

    record_handback(
        spec,
        source="triage",
        correlation_key="412",
        manifest_hash="h1",
        failing_test_count=1,
        triage_present=True,
    )
    test_file.write_text("def test_login():\n    assert a\n    assert b  # added\n")
    assert check_fix_cycle_assertions(spec)["ok"] is True


def test_guard_checks_correction_checkout(tmp_path: Path):
    spec = tmp_path / "project/.aifactory/specs/001"
    spec.mkdir(parents=True)
    correction = tmp_path / "correction"
    tests = correction / "tests"
    tests.mkdir(parents=True)
    test_file = tests / "test_example.py"
    test_file.write_text("def test_example():\n    assert True\n")
    from qa.correction import record_handback

    record_handback(
        spec,
        source="triage",
        correlation_key="x",
        manifest_hash=None,
        failing_test_count=1,
        triage_present=True,
    )
    snapshot_correction_workspace(spec, correction)
    test_file.write_text("def test_example():\n    pass\n")
    assert check_fix_cycle_assertions(spec, correction)["ok"] is False


async def test_duplicate_handoff_does_not_rerun_fixer(tmp_path: Path):
    spec = tmp_path / "proj/.aifactory/specs/001"
    spec.mkdir(parents=True)
    calls: list[Path] = []

    async def fixer(path: Path) -> dict:
        calls.append(path)
        return {"status": "qa_fixing"}

    for _ in range(2):
        result = await apply_correction(
            spec,
            FIX_MD,
            confirm=True,
            fixer_fn=fixer,
            manifest_hash="manifest",
            tfactory_task_id="tf-1",
        )
    assert result["duplicate"] is True
    assert calls == [spec]
    receipt = json.loads((spec / "handback_received.json").read_text())
    assert receipt["tfactory_task_id"] == "tf-1"
    assert receipt["pre_fix_sha"] is None


async def test_tested_sha_reservation_dedups_concurrent_without_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    spec = tmp_path / "proj/.aifactory/specs/001"
    spec.mkdir(parents=True)
    calls = 0

    async def fixer(_path: Path) -> dict:
        nonlocal calls
        calls += 1
        await asyncio.sleep(0)
        return {"scheduled": True}

    results = await asyncio.gather(
        *(
            apply_correction(
                spec,
                FIX_MD,
                confirm=True,
                fixer_fn=fixer,
                tfactory_task_id="tf-1",
                tested_sha="A" * 40,
            )
            for _ in range(2)
        )
    )
    assert calls == 1
    assert sum(bool(result.get("duplicate")) for result in results) == 1
    assert (
        json.loads((spec / "handback_received.json").read_text())["pre_fix_sha"]
        == "a" * 40
    )
    receipt_key = next((spec / "handback_receipts").iterdir()).name
    pending = {
        "head_sha": "b" * 40,
        "receipt_key": receipt_key,
        "tfactory_task_id": "tf-1",
        "pre_fix_sha": "a" * 40,
    }
    (spec / "handback_pushed.json").write_text(json.dumps(pending))
    (spec / "handback_receipts" / f"{receipt_key}.pushed").write_text(
        json.dumps(pending)
    )
    delivered = []

    async def callback(_spec: Path, _id: str, *, head_sha: str, receipt: dict) -> dict:
        delivered.append(head_sha)
        return {"sent": True}

    monkeypatch.setattr(tfactory_client, "send_fix_completed", callback)
    await apply_correction(
        spec,
        FIX_MD,
        confirm=True,
        fixer_fn=fixer,
        tfactory_task_id="tf-1",
        tested_sha="a" * 40,
    )
    assert delivered == ["b" * 40]
    assert not (spec / "handback_pushed.json").exists()


# ── stale tested SHA (#2178) ─────────────────────────────────────────────────


def _two_commit_repo(proj: Path) -> tuple[str, str]:
    """A real repository with two commits; returns ``(old, head)``."""
    proj.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(proj)], check=True)
    shas = []
    for message in ("old", "head"):
        subprocess.run(
            ["git", "-C", str(proj), "-c", "user.name=t"]
            + ["-c", "user.email=t@example.com", "commit", "-q"]
            + ["--allow-empty", "-m", message],
            check=True,
        )
        shas.append(
            subprocess.run(
                ["git", "-C", str(proj), "rev-parse", "HEAD"],
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()
        )
    return shas[0], shas[1]


class _Handback:
    """One spec directory plus a recording fixer."""

    def __init__(self, proj: Path, name: str = "001") -> None:
        self.spec = proj / ".aifactory/specs" / name
        self.spec.mkdir(parents=True)
        self.calls: list[Path] = []

    async def fixer(self, path: Path) -> dict:
        self.calls.append(path)
        return {"status": "qa_fixing"}

    async def send(self, tested_sha: str, **kw) -> dict:
        kw.setdefault("tfactory_task_id", "tf-1")
        return await apply_correction(
            self.spec,
            FIX_MD,
            confirm=True,
            fixer_fn=self.fixer,
            tested_sha=tested_sha,
            **kw,
        )


def _locator(monkeypatch: pytest.MonkeyPatch, proj: Path, sha: str) -> None:
    monkeypatch.setattr(
        tfactory_client, "_locate_build_commit", lambda *_a, **_k: (proj, sha)
    )


async def test_stale_tested_sha_is_refused_and_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    proj = tmp_path / "proj"
    old, head = _two_commit_repo(proj)
    _locator(monkeypatch, proj, head)
    hb = _Handback(proj)
    result = await hb.send(old)
    assert result["rejected"] is True
    assert result["stale"] is True
    assert result["started"] is False
    assert hb.calls == []
    for name in ("QA_FIX_REQUEST.md", "handback_received.json", "handback_receipts"):
        assert not (hb.spec / name).exists()
    # Without a TFactory task id the refusal is the same.
    result = await hb.send(old, tfactory_task_id=None)
    assert result["rejected"] is True
    assert result["stale"] is True


async def test_tested_sha_not_provably_stale_is_accepted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    proj = tmp_path / "proj"
    old, head = _two_commit_repo(proj)
    _locator(monkeypatch, proj, head)
    # The head itself, in either case; an explicit retry; a commit git does not
    # know (exit 128).
    for name, sha, kw in (
        ("a", head, {}),
        ("b", head.upper(), {}),
        ("c", old, {"retry": True}),
        ("d", "f" * 40, {}),
    ):
        assert (await _Handback(proj, name).send(sha, **kw))["started"] is True, name
    # Reverse direction (exit 1): the local branch lags the tested commit.
    _locator(monkeypatch, proj, old)
    assert (await _Handback(proj, "e").send(head))["started"] is True

    def boom(*_a, **_k):
        raise subprocess.TimeoutExpired("git", 1)

    monkeypatch.setattr(tfactory_client, "_locate_build_commit", boom)
    assert (await _Handback(proj, "f").send(old))["started"] is True


async def test_replay_of_accepted_handback_stays_duplicate_after_head_moves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    import qa.correction as correction

    proj = tmp_path / "proj"
    old, head = _two_commit_repo(proj)
    _locator(monkeypatch, proj, old)
    hb = _Handback(proj)
    assert (await hb.send(old))["started"] is True
    receipt_key = next((hb.spec / "handback_receipts").iterdir()).name
    pending = {"head_sha": head, "receipt_key": receipt_key, "pre_fix_sha": old}
    (hb.spec / "handback_receipts" / f"{receipt_key}.pushed").write_text(
        json.dumps(pending)
    )
    delivered = []

    async def callback(_spec: Path, _id: str, *, head_sha: str, receipt: dict) -> dict:
        delivered.append(head_sha)
        return {"sent": True}

    def no_probe(*_a, **_k):
        pytest.fail("the ancestry probe ran for a replay")

    monkeypatch.setattr(tfactory_client, "send_fix_completed", callback)
    monkeypatch.setattr(correction, "_head_moved_past", no_probe)
    _locator(monkeypatch, proj, head)
    result = await hb.send(old)
    assert result["duplicate"] is True
    assert "rejected" not in result
    assert delivered == [head]
    assert hb.calls == [hb.spec]


async def test_superseded_marker_refuses_without_a_repository(tmp_path: Path):
    hb = _Handback(tmp_path / "proj")
    (hb.spec / "handback_superseded").mkdir()
    (hb.spec / "handback_superseded" / ("a" * 40)).touch()
    result = await hb.send("A" * 40)
    assert result["rejected"] is True
    assert result["stale"] is True
    assert hb.calls == []
    assert (await hb.send("A" * 40, retry=True))["started"] is True


async def test_fix_completed_posts_configured_url_once(monkeypatch, tmp_path: Path):
    spec = tmp_path / "proj/.aifactory/specs/001"
    spec.mkdir(parents=True)
    (spec / "handback_received.json").write_text(
        json.dumps(
            {
                "tfactory_task_id": "tf-1",
                "pre_fix_sha": "a" * 40,
                "correlation_key": "2172",
            }
        )
    )
    (spec / "task_metadata.json").write_text(
        json.dumps(
            {
                "project_id": "project",
                "source_branch": "factory/2172-test",
                "pr_number": 7,
            }
        )
    )
    (spec / "context").mkdir()
    (spec / "context/task_contract.json").write_text(
        json.dumps(
            {"contract_version": "2", "provenance": {"project_id": "signed-project"}}
        )
    )
    monkeypatch.setenv("TFACTORY_BASE_URL", "https://configured.example")
    monkeypatch.setenv("TFACTORY_HANDBACK_SECRET", "test-token")
    calls: list[tuple] = []

    async def poster(url: str, payload: dict, headers: dict) -> dict:
        calls.append((url, payload, headers))
        return {"ok": True, "status": 200}

    assert (
        await tfactory_client.send_fix_completed(
            spec, "001", poster=poster, head_sha="A" * 40
        )
    )["reason"] == "unchanged"
    assert (
        await tfactory_client.send_fix_completed(
            spec, "001", poster=poster, head_sha="B" * 40
        )
    )["sent"] is True
    assert (
        await tfactory_client.send_fix_completed(
            spec, "001", poster=poster, head_sha="b" * 40
        )
    )["reason"] == "unchanged"
    assert len(calls) == 1
    assert calls[0][0] == "https://configured.example/api/handback/aifactory-complete"
    assert calls[0][1] == {
        "tfactory_task_id": "tf-1",
        "project_id": "signed-project",
        "spec_id": "001",
        "correlation_key": "2172",
        "source_branch": "factory/2172-test",
        "head_sha": "b" * 40,
        "pr_number": 7,
        "status": "complete",
    }
    assert calls[0][2]["X-TFactory-Handback-Token"] == "test-token"
    assert calls[0][2]["Idempotency-Key"]


async def test_retry_uses_pushed_receipt_after_new_handback_arrives(
    monkeypatch, tmp_path: Path
):
    spec = tmp_path / "proj/.aifactory/specs/001"
    spec.mkdir(parents=True)
    (spec / "task_metadata.json").write_text(
        json.dumps({"source_branch": "factory/test"})
    )
    (spec / "handback_received.json").write_text(
        json.dumps(
            {
                "tfactory_task_id": "task-b",
                "correlation_key": "b",
                "pre_fix_sha": "b" * 40,
            }
        )
    )
    monkeypatch.setenv("TFACTORY_BASE_URL", "https://configured.example")
    monkeypatch.setenv("TFACTORY_HANDBACK_SECRET", "test-token")
    sent = []

    async def poster(_url: str, payload: dict, _headers: dict) -> dict:
        sent.append(payload)
        return {"ok": True}

    pushed_a = {
        "receipt_key": "a",
        "tfactory_task_id": "task-a",
        "correlation_key": "a",
        "pre_fix_sha": "a" * 40,
    }
    assert (
        await tfactory_client.send_fix_completed(
            spec, "001", head_sha="c" * 40, receipt=pushed_a, poster=poster
        )
    )["sent"]
    assert sent[0]["tfactory_task_id"] == "task-a"
    assert sent[0]["correlation_key"] == "a"


async def test_new_handback_clears_old_pending_and_duplicate_retries_own_receipt(
    monkeypatch, tmp_path: Path
):
    spec = tmp_path / "proj/.aifactory/specs/001"
    spec.mkdir(parents=True)

    async def fixer(_spec: Path) -> dict:
        return {"scheduled": True}

    await apply_correction(
        spec,
        FIX_MD,
        confirm=True,
        fixer_fn=fixer,
        tfactory_task_id="a",
        tested_sha="a" * 40,
    )
    key_a = json.loads((spec / "handback_received.json").read_text())["receipt_key"]
    pending = {
        "receipt_key": key_a,
        "head_sha": "c" * 40,
        "tfactory_task_id": "a",
        "correlation_key": "a",
        "pre_fix_sha": "a" * 40,
    }
    (spec / "handback_pushed.json").write_text(json.dumps(pending))
    (spec / "handback_receipts" / f"{key_a}.pushed").write_text(json.dumps(pending))
    await apply_correction(
        spec,
        FIX_MD,
        confirm=True,
        fixer_fn=fixer,
        tfactory_task_id="b",
        tested_sha="b" * 40,
    )
    assert not (spec / "handback_pushed.json").exists()
    delivered = []

    async def callback(_spec: Path, _id: str, *, head_sha: str, receipt: dict) -> dict:
        delivered.append((head_sha, receipt["tfactory_task_id"]))
        return {"sent": True}

    monkeypatch.setattr(tfactory_client, "send_fix_completed", callback)
    result = await apply_correction(
        spec,
        FIX_MD,
        confirm=True,
        fixer_fn=fixer,
        tfactory_task_id="a",
        tested_sha="a" * 40,
    )
    assert result["duplicate"] is True
    assert delivered == [("c" * 40, "a")]


@pytest.mark.parametrize(
    "receipt_overwritten", [False, True], ids=["ancestor", "overwritten"]
)
async def test_publish_correction_pushes_task_branch(
    monkeypatch, tmp_path: Path, receipt_overwritten: bool
):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    project = tmp_path / "project"
    remote = tmp_path / "remote.git"
    project.mkdir()
    subprocess.run(
        ["git", "init", "-q", "-b", "factory/2172-test", str(project)], check=True
    )
    subprocess.run(["git", "init", "--bare", "-q", str(remote)], check=True)
    (project / "app.py").write_text("before\n")
    subprocess.run(["git", "-C", str(project), "add", "app.py"], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(project),
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "commit",
            "-qm",
            "base",
        ],
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(project), "remote", "add", "origin", str(remote)], check=True
    )
    subprocess.run(
        [
            "git",
            "-C",
            str(project),
            "push",
            "origin",
            "HEAD:refs/heads/factory/2172-test",
        ],
        check=True,
    )
    spec = project / ".aifactory/specs/001"
    spec.mkdir(parents=True)
    (project / "app.py").write_text("after\n")
    sent: list[str] = []

    async def callback(_spec: Path, _id: str, *, head_sha: str, receipt: dict) -> dict:
        sent.append(head_sha)
        return {"sent": True}

    monkeypatch.setattr(tfactory_client, "send_fix_completed", callback)
    base = subprocess.run(
        ["git", "-C", str(project), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    receipt = spec / "handback_received.json"
    receipt.write_text(json.dumps({"pre_fix_sha": base}))
    tested = base
    if receipt_overwritten:
        tested = subprocess.run(
            [
                "git",
                "-c",
                "user.name=t",
                "-c",
                "user.email=t@t",
                "commit-tree",
                f"{base}^{{tree}}",
                "-p",
                base,
                "-m",
                "other handback",
            ],
            cwd=project,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        receipt.write_text(json.dumps({"pre_fix_sha": tested}))
    assert await publish_correction(spec, project, "factory/2172-test", ["app.py"])
    assert (spec / "handback_superseded" / tested).exists() == (not receipt_overwritten)
    remote_head = subprocess.run(
        ["git", "-C", str(remote), "rev-parse", "refs/heads/factory/2172-test"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    assert sent == [remote_head]


async def test_failed_callback_retries_with_same_idempotency_key(
    monkeypatch, tmp_path: Path
):
    spec = tmp_path / "proj/.aifactory/specs/001"
    spec.mkdir(parents=True)
    (spec / "handback_received.json").write_text(
        json.dumps({"tfactory_task_id": "tf-1", "pre_fix_sha": "a" * 40})
    )
    (spec / "task_metadata.json").write_text(
        json.dumps({"source_branch": "factory/test"})
    )
    monkeypatch.setenv("TFACTORY_BASE_URL", "https://configured.example")
    monkeypatch.setenv("TFACTORY_HANDBACK_SECRET", "token")
    keys = []

    async def poster(_url: str, _payload: dict, headers: dict) -> dict:
        keys.append(headers["Idempotency-Key"])
        return {"ok": len(keys) == 2, "status": 200 if len(keys) == 2 else 503}

    first = await tfactory_client.send_fix_completed(
        spec, "001", poster=poster, head_sha="b" * 40
    )
    assert first["sent"] is False
    second = await tfactory_client.send_fix_completed(
        spec, "001", poster=poster, head_sha="B" * 40
    )
    assert second["sent"] is True
    assert keys[0] == keys[1]

    (spec / "handback_sent.json").write_text(
        json.dumps(
            {"sent_shas": [], "pending": ["c" * 40], "pending_at": {"c" * 40: 0}}
        )
    )
    third = await tfactory_client.send_fix_completed(
        spec, "001", poster=poster, head_sha="c" * 40
    )
    assert third["sent"] is False  # the expired reservation was retried
    assert len(keys) == 3

    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_poster(_url: str, _payload: dict, _headers: dict) -> dict:
        started.set()
        await release.wait()
        return {"ok": True, "status": 200}

    first_delivery = asyncio.create_task(
        tfactory_client.send_fix_completed(
            spec, "001", poster=slow_poster, head_sha="d" * 40
        )
    )
    await started.wait()
    duplicate = await tfactory_client.send_fix_completed(
        spec, "001", poster=slow_poster, head_sha="d" * 40
    )
    assert duplicate["reason"] == "in_flight"
    release.set()
    assert (await first_delivery)["sent"] is True


async def test_publish_retries_callback_without_a_second_commit(
    monkeypatch, tmp_path: Path
):
    project = tmp_path / "project"
    remote = tmp_path / "remote.git"
    project.mkdir()
    subprocess.run(
        ["git", "init", "-q", "-b", "factory/test", str(project)], check=True
    )
    subprocess.run(["git", "init", "--bare", "-q", str(remote)], check=True)
    (project / "app.py").write_text("before\n")
    subprocess.run(["git", "-C", str(project), "add", "app.py"], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(project),
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "commit",
            "-qm",
            "base",
        ],
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(project), "remote", "add", "origin", str(remote)], check=True
    )
    spec = project / ".aifactory/specs/001"
    spec.mkdir(parents=True)
    (project / "app.py").write_text("after\n")
    sent = []

    async def callback(_spec: Path, _id: str, *, head_sha: str, receipt: dict) -> dict:
        sent.append(head_sha)
        return {"sent": len(sent) == 2}

    monkeypatch.setattr(tfactory_client, "send_fix_completed", callback)
    assert not await publish_correction(spec, project, "factory/test", ["app.py"])
    pushed_sha = json.loads((spec / "handback_pushed.json").read_text())["head_sha"]
    assert await publish_correction(spec, project, "factory/test", ["app.py"])
    assert sent == [pushed_sha, pushed_sha]
    assert not (spec / "handback_pushed.json").exists()
