"""#2488: a correction never starts a fixer next to a running build."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException

_ROOT = Path(__file__).parent.parent
for _p in (_ROOT / "apps" / "web-server", _ROOT / "apps" / "backend", _ROOT / "tests"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from qa import correction  # noqa: E402
from server.routes import execution  # noqa: E402
from server.services import completion_orchestration, pr_endgame  # noqa: E402
from test_completion_lands_via_merger import _finish, _make_spec  # noqa: E402
from test_queued_second_worker import TASK, issue_spec  # noqa: E402,F401
from test_stop_queued_task import (  # noqa: E402,F401 - shared fixtures
    ACCESS,
    _Proc,
    _service,
    factory,
    spec,
)

# TFactory sends a refused hand-back again only for a 409 with this text (TF#1903).
RETRIED_BY_TFACTORY = "waits in the build queue"


@pytest.fixture
def fixer(monkeypatch) -> AsyncMock:
    """A harmless fixer: no test starts an agent."""
    fake = AsyncMock(return_value={"status": "started"})
    monkeypatch.setattr(correction, "_default_fixer", fake)
    monkeypatch.setattr(execution, "has_task_worktree", lambda _s: True)  # #2535
    monkeypatch.setattr(execution, "inpod_agent_refusal", lambda: None)
    monkeypatch.setattr(
        execution,
        "get_settings",
        lambda: SimpleNamespace(REQUIRE_CORRECTION_TRIAGE=False),
    )
    for name in ("record_handback_receipt", "audit_task_action"):
        monkeypatch.setattr(execution, name, AsyncMock())
    return fake


async def _send(confirm: bool) -> dict:
    request = execution.ApplyCorrectionRequest(fix_request_md="fix it", confirm=confirm)
    return await execution.apply_task_correction(TASK, request, ACCESS)


def _files(spec_dir: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in spec_dir.iterdir() if p.is_file()}


async def _assert_refused(spec_dir: Path, fixer: AsyncMock) -> None:
    before = _files(spec_dir)
    with pytest.raises(HTTPException) as refused:
        await _send(confirm=True)
    assert refused.value.status_code == 409
    assert RETRIED_BY_TFACTORY in refused.value.detail
    fixer.assert_not_awaited()
    assert _files(spec_dir) == before


@pytest.mark.parametrize("durable", [False, True])
async def test_correction_on_a_running_task_is_refused(
    monkeypatch, issue_spec, factory, fixer, durable
):
    service, _ = _service(monkeypatch, factory if durable else None)
    project = issue_spec.parent.parent.parent
    await service.start_task_execution(
        task_id=TASK, project_path=project, spec_id=issue_spec.name
    )

    assert (await _send(confirm=False))["success"] is True  # preview still works
    await _assert_refused(issue_spec, fixer)


async def test_correction_on_a_build_of_another_replica_is_refused(
    monkeypatch, issue_spec, factory, fixer
):
    owner, _ = _service(monkeypatch, factory)
    await owner.start_task_execution(
        task_id=TASK,
        project_path=issue_spec.parent.parent.parent,
        spec_id=issue_spec.name,
    )
    other, _ = _service(monkeypatch, factory)
    assert not other.is_running(TASK)

    await _assert_refused(issue_spec, fixer)


async def test_correction_on_an_idle_task_still_starts(
    monkeypatch, issue_spec, factory, fixer
):
    _service(monkeypatch, factory)

    assert (await _send(confirm=True))["started"] is True
    fixer.assert_awaited_once()


async def _endgame_hooks(tmp_path: Path) -> dict:
    """The hooks the terminal completion of TASK hands to the PR endgame."""
    spec_dir = _make_spec(tmp_path / "built", "017-endgame", commits=["abc1234"])
    end = AsyncMock(return_value={"ok": True})
    # #2515: the watcher's fixers only run in the task's worktree.
    tree = tmp_path / "built/.aifactory/worktrees/tasks/017-endgame"
    tree.mkdir(parents=True)
    subprocess.run(["git", "init", "-qb", "factory/17"], cwd=tree, check=True)
    ctx = {
        "worktree": tree,
        "branch": "factory/17",
        "base": "dev",
        "repo": "o/r",
    }
    with (
        patch.object(pr_endgame, "is_auto_pr_enabled", return_value=True),
        patch.object(pr_endgame, "gather_pr_context", return_value=ctx),
        patch("server.services.merger.resolve_task_head", return_value="abc1234"),
        patch("server.services.qa_gate.check", return_value=None),
        patch.object(pr_endgame, "resolve_pr_reviewer", return_value="aifactory"),
        patch.object(pr_endgame, "run_pr_endgame", end),
    ):
        await _finish(
            spec_dir, tmp_path / "built", completed=True, merger=lambda *_a, **_k: {}
        )
    end.assert_awaited_once()
    return end.call_args.kwargs


async def test_the_endgame_hands_the_check_to_its_watcher(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    watch = AsyncMock(return_value={"merged": False})
    busy = AsyncMock(return_value=False)
    monkeypatch.setattr(pr_endgame, "watch_and_finish", watch)
    monkeypatch.setattr(pr_endgame, "create_pr", lambda **_kw: 42)
    monkeypatch.setattr(pr_endgame, "_pr_title_body", lambda *_a: ("t", "b"))

    await pr_endgame.run_pr_endgame(
        spec_dir=tmp_path,
        spec_id="001-x",
        worktree=tmp_path,
        branch="aifactory/001-x",
        base="main",
        repo="owner/repo",
        review_tier="auto",
        reviewer="aifactory",
        review_fn=lambda: pr_endgame.ReviewState("approved"),
        background=False,
        trusted=None,
        busy=busy,
    )

    assert watch.await_args_list[0].kwargs["busy"] is busy


@pytest.mark.parametrize("queued", [True, False])
@pytest.mark.parametrize("running", [True, False])
async def test_the_endgame_waits_for_a_queued_build_too(
    monkeypatch: pytest.MonkeyPatch, queued: bool, running: bool
) -> None:
    service = SimpleNamespace(
        is_queued_anywhere=AsyncMock(return_value=queued),
        is_running_anywhere=AsyncMock(return_value=running),
        fixer_works=AsyncMock(return_value=False),
    )
    monkeypatch.setattr(
        "server.services.agent_service.get_agent_service", lambda: service
    )

    assert await completion_orchestration._task_has_build(TASK) is (queued or running)


@pytest.mark.parametrize("building", [True, False])
@pytest.mark.parametrize("verdict", ["changes_requested", "approved"])
async def test_endgame_leaves_a_building_worktree_alone(
    monkeypatch, issue_spec, factory, tmp_path, verdict, building
):
    """The verdict watcher runs after its build ended; a later build may run.

    ``approved`` with a refused merge is the conflict path (rebase, then fixer).
    """
    service, _ = _service(monkeypatch, factory)
    hooks = await _endgame_hooks(tmp_path)
    asked: list[str] = []
    real = service.is_running_anywhere

    async def is_running_anywhere(task_id: str) -> bool:
        asked.append(task_id)
        return await real(TASK)  # the endgame's task is TASK in this test

    monkeypatch.setattr(service, "is_running_anywhere", is_running_anywhere)
    touched: list[str] = []
    monkeypatch.setattr(
        pr_endgame,
        "resolve_pr_conflicts",
        lambda *a, **k: (
            touched.append("rebase") or pr_endgame.ConflictResolution(False, [], "fake")
        ),
    )

    def runner(argv, cwd=None, **_kw):  # no real git or gh: the merge is refused
        if "merge" in argv:
            touched.append("merge")
        if "view" in argv:  # #2502: GitHub says the refused merge is a conflict
            return pr_endgame.CmdResult(0, '{"mergeStateStatus": "DIRTY"}', "")
        return pr_endgame.CmdResult(1, "", "conflict")

    await service.start_task_execution(
        task_id=TASK,
        project_path=issue_spec.parent.parent.parent,
        spec_id=issue_spec.name,
    )
    if not building:  # the monitor's exit: forget the process, free its row
        service.running_tasks.pop(TASK)
        await service._free_durable_slot_on_exit(TASK, issue_spec)

    result = await pr_endgame.watch_and_finish(
        owner="o",
        repo="r",
        pr=5,
        auto_merge=True,
        review_fn=lambda: pr_endgame.ReviewState(verdict),
        fix_fn=lambda _f: bool(touched.append("fixer")),
        conflict_fixer=lambda *_a: False,
        worktree=str(tmp_path),
        base_branch="dev",
        runner=runner,
        poll_interval=0,
        max_minutes=1,
        **({"busy": hooks["busy"]} if "busy" in hooks else {}),
    )

    if building:
        assert touched == []
        assert result["reason"] == "paused_timeout"
        assert asked and asked[0].endswith(":017-endgame")
    elif verdict == "approved":
        assert touched == ["merge", "rebase"]
    else:
        assert touched == ["fixer"]
