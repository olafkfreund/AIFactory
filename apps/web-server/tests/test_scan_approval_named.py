"""#2471: approve-plan does not count a content-scan warning nobody was shown."""

import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from review.state import ReviewState
from server.services import question_guards, task_control
from test_scan_hold_board import _approve, _held


def _covered(spec_dir: Path) -> Any:
    return task_control.read_control(spec_dir).get("planApprovedScan")


@pytest.mark.parametrize("reason", ["plan_review", "injection_scan", None])
def test_an_approval_that_names_no_warning_is_refused(tmp_path, monkeypatch, reason):
    spec_dir, client = _held(tmp_path, monkeypatch, reason or "plan_review")
    if reason is None:
        task_control.write_control(spec_dir, clear_review_reason=True)

    response = _approve(client)

    assert response.status_code == 409, response.text
    # The MCP approve tools pass this text on.
    detail = response.json()["detail"]
    assert "a person must" in detail
    assert "task page" in detail
    assert _covered(spec_dir) is None
    assert not ReviewState.load(spec_dir).approved


def test_a_built_task_is_refused_for_its_state_not_the_scan(tmp_path, monkeypatch):
    """The page cannot approve it before Recover, so do not send the person there."""
    _, client = _held(tmp_path, monkeypatch, "completed")

    response = _approve(client)

    assert response.status_code == 409, response.text
    assert response.json()["detail"] == "task is not awaiting plan review"


@pytest.mark.parametrize(
    "verdict",
    [None, {"verdict": "pass", "mode": "on"}, {"verdict": "flagged", "mode": "warn"}],
    ids=["no scan", "clean", "warn mode"],
)
def test_a_task_without_a_hold_is_approved_as_before(tmp_path, monkeypatch, verdict):
    spec_dir, client = _held(tmp_path, monkeypatch, "plan_review")
    scan = spec_dir / "injection_scan.json"
    scan.unlink() if verdict is None else scan.write_text(json.dumps(verdict))

    assert _approve(client).status_code == 200
    assert _covered(spec_dir) == task_control.approval_digest(scan)


def test_a_warning_already_approved_needs_no_digest_again(tmp_path, monkeypatch):
    spec_dir, client = _held(tmp_path, monkeypatch, "plan_review")
    named = task_control.approval_digest(spec_dir / "injection_scan.json")
    assert _approve(client, scan_digest=named).status_code == 200

    assert _approve(client).status_code == 200
    assert _covered(spec_dir) == named


@pytest.mark.parametrize("queued", [False, True], ids=["restart", "queued"])
def test_a_warning_written_during_approval_is_not_covered(
    tmp_path, monkeypatch, queued
):
    spec_dir, client = _held(tmp_path, monkeypatch, "plan_review")
    scan = spec_dir / "injection_scan.json"
    flagged = scan.read_text()
    scan.unlink()
    approve = ReviewState.approve

    def late_scan(self, *args, **kwargs):
        scan.write_text(flagged)
        approve(self, *args, **kwargs)

    monkeypatch.setattr(ReviewState, "approve", late_scan)
    if queued:  # the other place that records the approval
        monkeypatch.setattr(
            "server.routes.plan_approval.keeps_queued_place",
            AsyncMock(return_value=True),
        )

    assert _approve(client).status_code == 200
    assert _covered(spec_dir) == "missing"
    assert question_guards.scan_held(spec_dir, task_control.read_control(spec_dir))


def test_a_verdict_that_could_not_be_read_is_recorded_as_nothing(tmp_path):
    (tmp_path / "injection_scan.json").write_text("{}")

    record = task_control.record_plan_approval(tmp_path, "web_user", scan=None)

    assert record["planApprovedScan"] is None
