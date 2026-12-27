"""A build that QA did not approve must not read as completed (#2499)."""

from __future__ import annotations

import contextlib
import json
import logging
import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

_ROOT = Path(__file__).parent.parent
for _p in (_ROOT / "apps" / "backend", _ROOT / "apps" / "web-server"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from server.services import task_control  # noqa: E402
from server.services.agent_service import AgentService, TaskPhase  # noqa: E402
from server.services.process_monitor import monitor_process  # noqa: E402

_EMIT = "server.services.completion.emit_terminal_completion"
_MERGE = "server.services.merger.process_one"
_NOTIFY = "server.services.notification_service.notification_service.notify"


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AIFACTORY_AUTH_PREFLIGHT", "off")
    monkeypatch.setenv("AIFACTORY_MODEL_REGISTRY_ENFORCE", "off")
    monkeypatch.delenv("AIFACTORY_SOLO_MODE", raising=False)


def _spec(project: Path, **extra: object) -> Path:
    spec = project / ".aifactory" / "specs" / "001"
    spec.mkdir(parents=True, exist_ok=True)
    (spec / "spec.md").write_text("# Feature\n")
    plan = {
        "feature": "a",
        "status": "in_progress",
        "phases": [{"phase": 1, "subtasks": [{"id": "1", "status": "completed"}]}],
        **extra,
    }
    (spec / "implementation_plan.json").write_text(json.dumps(plan))
    return spec


def _plan(spec: Path) -> dict:
    return json.loads((spec / "implementation_plan.json").read_text())


def _build(
    spec: Path,
    qa: AsyncMock,
    *,
    skip_qa: bool,
    worktree_spec: Path | None = None,
    valid_env: bool = True,
) -> None:
    from cli import build_commands  # noqa: PLC0415

    tmp_path = spec.parents[2]  # the project _spec() built under
    modes = build_commands.WorkspaceMode
    mode = modes.ISOLATED if worktree_spec else modes.DIRECT
    patches = [
        patch("agent.run_autonomous_agent", new=AsyncMock()),
        patch("qa_loop.run_qa_validation_loop", new=qa),
        patch("cli.utils.validate_environment", return_value=valid_env),
        patch("cli.utils.print_banner"),
        patch.object(build_commands, "choose_workspace", return_value=mode),
        patch.object(
            build_commands,
            "setup_workspace",
            return_value=(tmp_path, None, worktree_spec),
        ),
        patch.object(build_commands, "build_is_silent_noop", return_value=False),
        patch.object(build_commands, "_record_git_baseline_early"),
        patch.object(build_commands, "_check_qa_git_metadata"),
        patch("phase_event.emit_phase"),
    ]
    with contextlib.ExitStack() as stack:
        for item in patches:
            stack.enter_context(item)
        build_commands.handle_build_command(
            project_dir=tmp_path,
            spec_dir=spec,
            model="sonnet",
            max_iterations=1,
            verbose=False,
            force_isolated=False,
            force_direct=worktree_spec is None,
            auto_continue=True,
            skip_qa=skip_qa,
            force_bypass_approval=True,
        )


@pytest.mark.parametrize(
    ("qa", "skip_qa", "incomplete"),
    [
        (AsyncMock(return_value=False), False, True),
        (AsyncMock(side_effect=KeyboardInterrupt), False, True),
        (AsyncMock(return_value=True), False, False),
        (AsyncMock(return_value=False), True, False),
    ],
    ids=["not_approved", "interrupted", "approved", "skipped"],
)
def test_cli_records_qa_verdict(
    tmp_path: Path, qa: AsyncMock, skip_qa: bool, incomplete: bool
) -> None:
    # A value left by an earlier run never survives.
    spec = _spec(tmp_path, qa_incomplete=not incomplete)

    _build(spec, qa, skip_qa=skip_qa)  # exit 0 either way

    assert _plan(spec).get("qa_incomplete", False) is incomplete


@pytest.mark.parametrize("approved", [False, True])
def test_worktree_verdict_reaches_the_source_plan(
    tmp_path: Path, approved: bool
) -> None:
    """The real sync_plan_to_source runs: the server only reads the source plan."""
    spec = _spec(tmp_path, qa_incomplete=approved)
    worktree = _spec(tmp_path / "wt", qa_incomplete=approved)

    qa = AsyncMock(return_value=approved)
    _build(spec, qa, skip_qa=False, worktree_spec=worktree)

    assert _plan(worktree).get("qa_incomplete", False) is not approved
    assert _plan(spec).get("qa_incomplete", False) is not approved


def test_verdict_that_cannot_reach_the_source_plan_does_not_exit_0(
    tmp_path: Path,
) -> None:
    spec = _spec(tmp_path)
    worktree = _spec(tmp_path / "wt")
    qa = AsyncMock(return_value=False)

    with (
        patch("agents.utils.shutil.copy2", side_effect=OSError("disk full")),
        pytest.raises(SystemExit) as exit_info,
    ):
        _build(spec, qa, skip_qa=False, worktree_spec=worktree)

    assert exit_info.value.code == 1


def test_run_that_ends_before_qa_drops_the_old_verdict(tmp_path: Path) -> None:
    spec = _spec(tmp_path, qa_incomplete=True)

    with pytest.raises(SystemExit):
        _build(spec, AsyncMock(), skip_qa=False, valid_env=False)

    assert "qa_incomplete" not in _plan(spec)


@pytest.mark.asyncio
async def test_early_exit_verdict_survives_the_worktree_sync(tmp_path: Path) -> None:
    spec = _spec(tmp_path, qa_incomplete=True)
    kept = tmp_path / ".aifactory" / "worktrees" / "tasks" / "001"
    _spec(kept, qa_incomplete=True)

    with pytest.raises(SystemExit):
        _build(spec, AsyncMock(), skip_qa=False, valid_env=False)
    await AgentService()._sync_worktree_files(tmp_path, "001")

    assert "qa_incomplete" not in _plan(spec)


def test_unrecordable_verdict_does_not_exit_0(tmp_path: Path) -> None:
    spec = _spec(tmp_path)

    async def qa(**_kwargs: object) -> bool:
        (spec / "implementation_plan.json").write_text("{ broken")
        return False

    with pytest.raises(SystemExit) as exit_info:
        _build(spec, AsyncMock(side_effect=qa), skip_qa=False)

    assert exit_info.value.code == 1


def test_verdict_does_not_void_the_plan_approval(tmp_path: Path) -> None:
    from review.state import _compute_spec_hash  # noqa: PLC0415

    before = _compute_spec_hash(_spec(tmp_path / "a"))

    assert _compute_spec_hash(_spec(tmp_path / "b", qa_incomplete=True)) == before


def test_spec_session_cannot_set_the_verdict() -> None:
    from core.workspace_fetch import _checked_spec_json  # noqa: PLC0415

    fetched = _checked_spec_json(
        "implementation_plan.json", b'{"qa_incomplete": true, "feature": "a"}'
    )

    assert json.loads(fetched) == {"feature": "a"}


def test_phase_marker_cannot_name_the_review_reason() -> None:
    event = AgentService()._parse_phase_event('{"review_reason": "completed"}')

    assert event == {}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("calls", "expected"),
    [
        # (QA rejected, status) per terminal call
        (
            [(True, "failed"), (True, "failed"), (False, "completed")],
            ["failed", "completed"],
        ),
        ([(False, "human_review"), (True, "failed")], ["human_review", "failed"]),
        # A run that errors in between does not swallow the later approval.
        (
            [(True, "failed"), (False, "failed"), (False, "completed")],
            ["failed", "completed"],
        ),
        # No rejection involved: fire once, as before.
        ([(False, "human_review"), (False, "completed")], ["human_review"]),
    ],
    ids=["approved-rerun", "rejected-after-event", "errored-between", "no-rejection"],
)
async def test_completion_resend_is_limited_to_qa(
    tmp_path: Path, calls: list[tuple[bool, str]], expected: list[str]
) -> None:
    from server.services.completion_orchestration import (  # noqa: PLC0415
        run_terminal_completion,
    )

    with patch(_EMIT, return_value={"_delivered": True}) as emit:
        for rejected, status in calls:
            spec = _spec(tmp_path, qa_incomplete=rejected)
            await run_terminal_completion(
                spec_dir=spec,
                project_path=tmp_path,
                spec_id="001",
                task_id="proj:001",
                backend_path=None,
                is_terminal=True,
                is_completed=False,
                terminal_status=status,
                logger=logging.getLogger(__name__),
            )

    assert [call.kwargs["status"] for call in emit.call_args_list] == expected


@pytest.mark.asyncio
async def test_monitor_does_not_report_completed(tmp_path: Path) -> None:
    spec = _spec(tmp_path, qa_incomplete=True)
    task_control.write_control(spec, status="in_progress", updated_by="test")
    service = AgentService()
    service._emit_progress = AsyncMock()  # type: ignore[method-assign]
    service._task_user_ids["proj:001"] = "user-1"

    class _Exit0:
        pid = 1

        async def wait(self) -> int:
            return 0

    with (
        patch(_EMIT) as emit,
        patch(_MERGE) as merge,
        patch(_NOTIFY, new_callable=AsyncMock) as notify,
    ):
        await monitor_process(service, "proj:001", _Exit0(), tmp_path, "001")  # type: ignore[arg-type]

    merge.assert_not_called()
    assert [c.kwargs["type"] for c in notify.await_args_list] == ["task_failed"]
    control = task_control.read_control(spec)
    assert control.get("status") == "human_review"
    assert control.get("reviewReason") == "qa_rejected"
    assert emit.call_args_list[-1].kwargs.get("status") == "failed"
    assert not (spec / ".terminal_side_effects_done").exists()
    progress = service._emit_progress.await_args_list[-1].args[0]
    assert progress.phase is TaskPhase.FAILED
    assert progress.data == {"review_reason": "qa_rejected"}


@pytest.mark.asyncio
async def test_job_completion_is_downgraded(tmp_path: Path) -> None:
    """The cluster path asks for "completed", then records what was decided."""
    from server.services.completion_orchestration import (  # noqa: PLC0415
        run_terminal_completion,
    )

    spec = _spec(tmp_path, qa_incomplete=True)
    with patch(_EMIT) as emit, patch(_MERGE) as merge:
        effective = await run_terminal_completion(
            spec_dir=spec,
            project_path=tmp_path,
            spec_id="001",
            task_id="proj:001",
            backend_path=None,
            is_terminal=True,
            is_completed=True,
            terminal_status="completed",
            logger=logging.getLogger(__name__),
        )
        # The gate's own write: _update_plan_status below would hide its loss.
        assert task_control.read_control(spec)["reviewReason"] == "qa_rejected"
        await AgentService()._update_plan_status(
            tmp_path, "001", effective, "proj:001", emit_events=False
        )

    assert effective == "failed"
    merge.assert_not_called()
    assert emit.call_args_list[-1].kwargs.get("status") == "failed"
    assert not (spec / ".terminal_side_effects_done").exists()
    assert task_control.read_control(spec).get("reviewReason") == "qa_rejected"


@pytest.mark.asyncio
async def test_branch_push_failure_wins_over_the_qa_rejection(tmp_path: Path) -> None:
    from server.services.completion_orchestration import (  # noqa: PLC0415
        run_terminal_completion,
    )

    def push_failed(spec_dir: Path, _spec_id: str) -> bool:
        marker = {"branch": "aifactory/001", "reason": "denied"}
        (spec_dir / "build_push_failed.json").write_text(json.dumps(marker))
        return True

    spec = _spec(tmp_path, qa_incomplete=True)
    with (
        patch("core.workspace_fetch.maybe_fetch_push_failure", push_failed),
        patch(_EMIT) as emit,
        patch(_MERGE) as merge,
    ):
        effective = await run_terminal_completion(
            spec_dir=spec,
            project_path=tmp_path,
            spec_id="001",
            task_id="proj:001",
            backend_path=None,
            is_terminal=True,
            is_completed=True,
            terminal_status="completed",
            logger=logging.getLogger(__name__),
        )
        await AgentService()._update_plan_status(
            tmp_path, "001", effective, "proj:001", emit_events=False
        )

    assert effective == "human_review"
    merge.assert_not_called()
    assert emit.call_args_list[-1].kwargs.get("status") == "human_review"
    assert task_control.read_control(spec).get("reviewReason") == "branch_push_failed"


@pytest.mark.asyncio
async def test_emit_progress_sends_the_given_reason() -> None:
    from server.services.agent_service import TaskProgress  # noqa: PLC0415

    service = AgentService()
    service._safe_emit_task_status = AsyncMock()  # type: ignore[method-assign]
    service._safe_emit_task_update = AsyncMock()  # type: ignore[method-assign]
    await service._emit_progress(
        TaskProgress(
            task_id="proj:001",
            phase=TaskPhase.FAILED,
            message="x",
            data={"review_reason": "qa_rejected"},
        ),
        previous_phase=TaskPhase.QA_REVIEW,
    )
    service._safe_emit_task_status.assert_awaited_once_with(
        "proj:001", "human_review", "qa_rejected"
    )
