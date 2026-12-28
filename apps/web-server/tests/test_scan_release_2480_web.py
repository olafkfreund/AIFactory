"""#2480: an approval releases only the content-scan warning a person saw."""

import json
from pathlib import Path

import pytest
from review.state import ReviewState
from server.services import agent_kubejob, question_guards, task_control
from test_plan_approval_resume import _start
from test_scan_hold_board import _exit
from test_scan_pause_delegation import FLAGGED, _scan
from test_scan_pause_job_approve import _flagged, _held, _page
from test_unreadable_control import SPEC, _spec

AUTOMATIC = ["auto", "auto-simple", "trusted-plan:alice"]


def _gate_holds(spec_dir: Path) -> bool:
    return bool(_scan(spec_dir))


def _web_holds(spec_dir: Path) -> bool:
    control = task_control.read_control(spec_dir)
    return bool(question_guards.scan_held(spec_dir, control))


def _job_holds(spec_dir: Path) -> bool:
    return bool(
        agent_kubejob._pause_confirmed(
            spec_dir, spec_dir.parents[2], spec_dir.name, "injection_scan"
        )
    )


@pytest.mark.parametrize("approver", AUTOMATIC)
def test_an_automatic_approval_leaves_the_warning_held(
    tmp_path: Path, approver: str
) -> None:
    spec_dir = _flagged(tmp_path)
    ReviewState.load(spec_dir).approve(spec_dir, approved_by=approver)

    assert _gate_holds(spec_dir)
    assert _web_holds(spec_dir)
    assert _job_holds(spec_dir)


def test_an_approval_before_the_scan_releases_nothing(tmp_path: Path) -> None:
    spec_dir = _flagged(tmp_path)
    ReviewState.load(spec_dir).approve(spec_dir, approved_by="web_user")
    task_control.record_plan_approval(spec_dir, "web_user")  # no verdict yet

    assert _gate_holds(spec_dir)
    assert _web_holds(spec_dir)
    assert _job_holds(spec_dir)


@pytest.mark.parametrize("approver", AUTOMATIC)
def test_a_named_warning_stays_released_after_an_automatic_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, approver: str
) -> None:
    spec_dir = _flagged(tmp_path)
    assert _gate_holds(spec_dir)
    task_control.write_control(
        spec_dir, status="human_review", review_reason="injection_scan"
    )
    get, approve = _page(tmp_path, monkeypatch)
    assert approve(_held(get())["digest"]) == 200

    ReviewState.load(spec_dir).approve(spec_dir, approved_by=approver)

    assert not _gate_holds(spec_dir)
    assert not _web_holds(spec_dir)
    assert not _job_holds(spec_dir)


@pytest.mark.parametrize("named", [False, True])
def test_auto_simple_keeps_a_persons_release(tmp_path: Path, named: bool) -> None:
    """The real fast path: it must not wipe the warning a person named."""
    spec_dir = _flagged(tmp_path)
    (spec_dir / "implementation_plan.json").unlink(missing_ok=True)
    (spec_dir / "requirements.json").write_text(
        json.dumps(
            {"title": "t", "description": "d", "metadata": {"complexity": "simple"}}
        )
    )
    assert _gate_holds(spec_dir)
    (spec_dir / "implementation_plan.json").unlink()
    if named:
        digest = task_control.approval_digest(spec_dir / "injection_scan.json")
        ReviewState.load(spec_dir).approve(spec_dir, scan_seen=digest)

    _start(tmp_path)

    assert ReviewState.load(spec_dir).approved_by == "auto-simple"
    assert _gate_holds(spec_dir) is not named


@pytest.mark.parametrize("approver", AUTOMATIC)
def test_an_unflagged_task_runs_as_before(tmp_path: Path, approver: str) -> None:
    spec_dir = _flagged(tmp_path)
    (spec_dir / "spec.md").write_text("Add a health endpoint.\n")
    ReviewState.load(spec_dir).approve(spec_dir, approved_by=approver)

    assert not _gate_holds(spec_dir)
    assert not _web_holds(spec_dir)
    assert not _job_holds(spec_dir)


async def test_a_held_task_is_parked_not_restarted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec_dir = _spec(tmp_path)
    assert spec_dir.name == SPEC
    task_control.write_control(spec_dir, status="in_progress")
    (spec_dir / "spec.md").write_text(FLAGGED)
    ReviewState.load(spec_dir).approve(spec_dir, approved_by="auto")
    assert _gate_holds(spec_dir)

    _, spies = await _exit(tmp_path, monkeypatch)

    assert task_control.read_control(spec_dir)["reviewReason"] == "injection_scan"
    spies["start_task_execution"].assert_not_awaited()
