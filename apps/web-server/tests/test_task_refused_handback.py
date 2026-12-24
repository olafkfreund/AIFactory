"""The task view shows a fix that TFactory refused (#2341).

``send_fix_completed`` leaves ``handback_refused.json`` in the spec directory.
The task then reads ``human_review`` / ``handback_refused`` with one sentence of
detail, unless a control decision was written after the refusal.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from server.routes import task_service
from server.routes.task_service import load_spec_metadata
from server.services import task_control

REFUSED = "handback_refused.json"
EARLY = "2026-12-12T10:00:00+00:00"
LATE = "2026-12-12T11:00:00+00:00"
SENTENCE = "TFactory refused the fix (409): no base clone for project 'demo'"


def _spec(tmp_path: Path) -> Path:
    spec_dir = tmp_path / ".aifactory" / "specs" / "001-x"
    spec_dir.mkdir(parents=True)
    (spec_dir / "spec.md").write_text("# Login\n\nFix the login handler.\n")
    return spec_dir


def _refuse(spec_dir: Path, status: int = 409, at: object = LATE) -> None:
    record: dict[str, Any] = {
        "head_sha": "a" * 40,
        "status": status,
        "reason": "no base clone for project 'demo'",
    }
    if at is not None:
        record["at"] = at
    (spec_dir / REFUSED).write_text(json.dumps(record))


def _control(spec_dir: Path, updated_at: object) -> None:
    """A control status with an explicit time (or none)."""
    task_control.write_control(spec_dir, status="in_progress")
    path = task_control.control_file_path(spec_dir)
    data = json.loads(path.read_text())
    if updated_at is None:
        data.pop("updatedAt", None)
    else:
        data["updatedAt"] = updated_at
    path.write_text(json.dumps(data))


def test_refused_handback_needs_a_person(tmp_path: Path) -> None:
    spec_dir = _spec(tmp_path)
    _refuse(spec_dir)

    metadata = load_spec_metadata(spec_dir)

    assert metadata["status"] == "human_review"
    assert metadata["reviewReason"] == "handback_refused"
    assert metadata["reviewDetail"] == SENTENCE


@pytest.mark.parametrize("status", [401, 403, 404])
def test_rejected_request_is_worded_as_a_rejected_handback(
    tmp_path: Path, status: int
) -> None:
    spec_dir = _spec(tmp_path)
    _refuse(spec_dir, status=status)

    detail = load_spec_metadata(spec_dir)["reviewDetail"]

    assert detail.startswith(f"TFactory rejected the handback ({status}): ")


def test_no_record_changes_nothing(tmp_path: Path) -> None:
    spec_dir = _spec(tmp_path)
    before = load_spec_metadata(spec_dir)
    _refuse(spec_dir)
    (spec_dir / REFUSED).unlink()

    after = load_spec_metadata(spec_dir)

    assert (after["status"], after["reviewReason"]) == (
        before["status"],
        before["reviewReason"],
    )
    assert after["reviewDetail"] is None


def test_refusal_newer_than_the_control_state_is_shown(tmp_path: Path) -> None:
    spec_dir = _spec(tmp_path)
    _control(spec_dir, EARLY)
    _refuse(spec_dir, at=LATE)

    metadata = load_spec_metadata(spec_dir)

    assert metadata["status"] == "human_review"
    assert metadata["reviewReason"] == "handback_refused"
    assert metadata["reviewDetail"] == SENTENCE


def test_control_decision_after_the_refusal_wins(tmp_path: Path) -> None:
    spec_dir = _spec(tmp_path)
    _refuse(spec_dir, at=EARLY)
    _control(spec_dir, LATE)

    metadata = load_spec_metadata(spec_dir)

    assert metadata["status"] == "in_progress"
    assert metadata["reviewReason"] != "handback_refused"
    assert metadata["reviewDetail"] is None


@pytest.mark.parametrize("updated_at", [None, "2026-12-12T12:00:00", 1765540800])
def test_control_state_without_a_readable_time_does_not_hide_the_refusal(
    tmp_path: Path, updated_at: object
) -> None:
    spec_dir = _spec(tmp_path)
    _control(spec_dir, updated_at)
    _refuse(spec_dir, at=EARLY)

    metadata = load_spec_metadata(spec_dir)

    assert metadata["reviewReason"] == "handback_refused"


@pytest.mark.parametrize("at", [None, "not a time", "2026-12-12T12:00:00", 1765540800])
def test_refusal_without_a_readable_time_is_ignored(tmp_path: Path, at: object) -> None:
    spec_dir = _spec(tmp_path)
    _control(spec_dir, EARLY)
    _refuse(spec_dir, at=at)

    metadata = load_spec_metadata(spec_dir)

    assert metadata["status"] == "in_progress"
    assert metadata["reviewDetail"] is None


@pytest.mark.parametrize("content", ["{not json", "[1, 2]"])
def test_unreadable_record_is_ignored(tmp_path: Path, content: str) -> None:
    spec_dir = _spec(tmp_path)
    before = load_spec_metadata(spec_dir)["status"]
    (spec_dir / REFUSED).write_text(content)

    metadata = load_spec_metadata(spec_dir)

    assert metadata["status"] == before
    assert metadata["reviewDetail"] is None


def test_task_and_its_api_shape_carry_the_detail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec_dir = _spec(tmp_path)
    _refuse(spec_dir)
    monkeypatch.setattr(
        task_service, "load_projects", lambda: {"p1": {"path": str(tmp_path)}}
    )
    monkeypatch.setattr(task_service, "resolve_project_path", lambda _pid: tmp_path)

    task = task_service.spec_to_task("p1", spec_dir)

    assert task.status == "human_review"
    assert task.review_reason == "handback_refused"
    assert task.review_detail == SENTENCE
    payload = task_service.task_to_dict(task)
    assert payload["reviewReason"] == "handback_refused"
    assert payload["reviewDetail"] == SENTENCE


def test_stalled_review_reason_and_detail_reach_the_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec_dir = _spec(tmp_path)
    detail = "Peer review stalled: cycle 3 was requested but never started"
    task_control.write_control(
        spec_dir,
        status="human_review",
        review_reason="review_stalled",
        review_detail=detail,
    )
    monkeypatch.setattr(
        task_service, "load_projects", lambda: {"p1": {"path": str(tmp_path)}}
    )
    monkeypatch.setattr(task_service, "resolve_project_path", lambda _pid: tmp_path)

    metadata = load_spec_metadata(spec_dir)
    assert metadata["status"] == "human_review"
    assert metadata["reviewReason"] == "review_stalled"
    assert metadata["reviewDetail"] == detail
    payload = task_service.task_to_dict(task_service.spec_to_task("p1", spec_dir))
    assert payload["reviewReason"] == "review_stalled"
    assert payload["reviewDetail"] == detail
