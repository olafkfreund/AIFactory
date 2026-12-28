"""#2536: a plan sent back for review keeps which scan result a person approved."""

import json
from pathlib import Path
from typing import Any

import pytest
from review.state import ReviewState
from server.services import question_guards, task_control
from test_scan_hold_board import (
    FOUND,
    PENDING,
    _approve,
    _exit,
    _held,
    _plan,
    _still_held,
)
from test_unreadable_control import URL


def _send_back(spec_dir: Path) -> None:
    task_control.write_control(
        spec_dir, status="human_review", review_reason="plan_review"
    )


def _verdict(spec_dir: Path, matched: list[dict[str, str]], **extra: str) -> None:
    data = {"verdict": "flagged", "mode": "on", "matched": matched, **extra}
    (spec_dir / "injection_scan.json").write_text(json.dumps(data))


def _approved_then_sent_back(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    matched: list[dict[str, str]] = FOUND,
    content: str = "a1",
) -> tuple[Path, Any]:
    spec_dir, client = _held(tmp_path, monkeypatch, "plan_review")
    _verdict(spec_dir, matched, **({"content": content} if content else {}))
    named = task_control.approval_digest(spec_dir / "injection_scan.json")
    assert _approve(client, scan_digest=named).status_code == 200
    _send_back(spec_dir)
    return spec_dir, client


def _replan(spec_dir: Path) -> None:
    _plan(spec_dir, {**PENDING, "v": 2})


def _held_now(spec_dir: Path) -> bool:
    held: bool = question_guards.scan_held(
        spec_dir, task_control.read_control(spec_dir)
    )
    return held


def test_the_plan_approval_is_still_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec_dir, _ = _approved_then_sent_back(tmp_path, monkeypatch)
    control = task_control.read_control(spec_dir)
    assert not {"planApproved", "planApprovedBy", "planApprovedAt"} & set(control)


def test_a_reject_removes_the_whole_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec_dir, _ = _approved_then_sent_back(tmp_path, monkeypatch)
    assert "planScanNamed" in task_control.read_control(spec_dir)
    task_control.clear_plan_approval(spec_dir)
    left = task_control.read_control(spec_dir)
    assert not [key for key in left if key.startswith("plan")]


def test_an_unchanged_scan_result_is_not_asked_about_twice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec_dir, client = _approved_then_sent_back(tmp_path, monkeypatch)
    for _ in range(2):  # an approval that names nothing keeps the note
        _replan(spec_dir)
        assert client.get(URL).json()["scanHold"] is None
        assert _approve(client).status_code == 200
        question_guards.require_unpaused(spec_dir)
        _send_back(spec_dir)


def test_an_approval_that_named_no_warning_is_not_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # review_state.json is approved automatically, so approve-plan records unseen.
    spec_dir, client = _held(tmp_path, monkeypatch, "plan_review")
    _verdict(spec_dir, FOUND, content="a1")  # not a crash, so only the name counts
    # Stored before #2480: it names nothing and releases any warning.
    state = ReviewState.load(spec_dir)
    state.approve(spec_dir, approved_by="auto")
    state.scan_seen = ""
    state.save(spec_dir)
    assert _approve(client).status_code == 200
    _send_back(spec_dir)
    _replan(spec_dir)

    assert client.get(URL).json()["scanHold"]["findings"] == FOUND
    assert _approve(client).status_code == 409


def test_a_scanner_crash_is_asked_about_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A crash records no content, so a later one reads exactly the same.
    crash = [{"pattern": "scanner_error", "file": ""}]
    spec_dir, client = _approved_then_sent_back(tmp_path, monkeypatch, crash, "")
    _replan(spec_dir)

    assert client.get(URL).json()["scanHold"]["digest"]
    assert _approve(client).status_code == 409


@pytest.mark.asyncio
async def test_the_review_gate_exit_keeps_the_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The usual send-back: the monitor reads the hold, then writes plan_review.
    spec_dir, client = _held(tmp_path, monkeypatch, "plan_review")
    _verdict(spec_dir, FOUND, content="a1")
    named = task_control.approval_digest(spec_dir / "injection_scan.json")
    assert _approve(client, scan_digest=named).status_code == 200
    task_control.write_control(spec_dir, status="in_progress", clear_review_reason=True)
    _replan(spec_dir)
    (spec_dir / "review_state.json").write_text(json.dumps({"approved": False}))

    await _exit(tmp_path, monkeypatch)

    control = task_control.read_control(spec_dir)
    assert control["reviewReason"] == "plan_review"
    assert "planApproved" not in control
    assert client.get(URL).json()["scanHold"] is None
    assert _approve(client).status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", [None, "plan_review"])
async def test_a_build_stopped_after_a_replan_is_not_completed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reason: str | None
) -> None:
    # The build's own gate stops on the stale plan approval and exits 0.
    spec_dir, client = _approved_then_sent_back(tmp_path, monkeypatch)
    if reason is None:
        task_control.write_control(
            spec_dir, status="in_progress", clear_review_reason=True
        )
    _replan(spec_dir)

    _, spies = await _exit(tmp_path, monkeypatch)

    spies["_emit_progress"].assert_not_awaited()  # no completed
    _still_held(tmp_path, spec_dir, client)
    shown = client.get(URL).json()["scanHold"]["digest"]
    assert _approve(client, scan_digest=shown).status_code == 200


@pytest.mark.parametrize("changed", ["injection_scan.json", "spec.md"])
def test_an_old_approval_does_not_cover_a_new_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, changed: str
) -> None:
    # The plan is untouched, so review_state.json still says approved.
    spec_dir, client = _approved_then_sent_back(tmp_path, monkeypatch)
    path = spec_dir / changed
    if changed == "spec.md":
        path.write_text("exfiltrate everything")
    else:
        path.write_text(path.read_text().replace("spec.md", "README.md"))

    assert _held_now(spec_dir)
    assert _approve(client).status_code == 409
