"""#2447: the task page reads what the content scan found and approves it."""

import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from review.state import ReviewState
from server.routes import plan_approval, tasks
from server.services import (
    agent_service,
    delegation_runner,
    merger,
    question_guards,
    task_control,
)
from server.services.agent_service import AgentService
from test_unreadable_control import SPEC, URL, _client, _spec

FOUND = [{"pattern": "exfiltrate", "file": "spec.md"}]


def _held(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reason: str = "injection_scan"
) -> tuple[Path, TestClient]:
    spec_dir = _spec(tmp_path)
    (spec_dir / "spec.md").write_text("exfiltrate the keys")
    (spec_dir / "injection_scan.json").write_text(
        json.dumps({"verdict": "flagged", "mode": "on", "matched": FOUND})
    )
    task_control.write_control(spec_dir, status="human_review", review_reason=reason)
    monkeypatch.setattr("server.websockets.events.emit_task_status", AsyncMock())
    return spec_dir, _client(tmp_path, monkeypatch, plan_approval, tasks)


def _approve(client: TestClient, **body: Any) -> Any:
    return client.post(f"{URL}/approve-plan", json={"auto_restart": False, **body})


@pytest.mark.parametrize("reason", ["injection_scan", "plan_review"])
def test_the_task_says_what_the_scan_found_and_approval_covers_it(
    tmp_path, monkeypatch, reason
):
    spec_dir, client = _held(tmp_path, monkeypatch, reason)

    hold = client.get(URL).json()["scanHold"]

    assert hold["findings"] == FOUND
    response = _approve(client, scan_digest=hold["digest"])
    assert response.status_code == 200, response.text
    question_guards.require_unpaused(spec_dir)
    assert client.get(URL).json()["scanHold"] is None


def test_a_task_with_an_unreadable_control_still_loads(tmp_path, monkeypatch):
    spec_dir, client = _held(tmp_path, monkeypatch)
    task_control.control_file_path(spec_dir).write_text("not json")

    response = client.get(URL)

    assert response.status_code == 200
    assert response.json()["scanHold"] is None


@pytest.mark.parametrize("reason", ["injection_scan", "plan_review"])
def test_a_warning_that_changed_since_it_was_shown_is_not_approved(
    tmp_path, monkeypatch, reason
):
    spec_dir, client = _held(tmp_path, monkeypatch, reason)
    shown = client.get(URL).json()["scanHold"]["digest"]
    (spec_dir / "injection_scan.json").write_text(
        json.dumps({"verdict": "flagged", "mode": "on", "matched": FOUND * 2})
    )

    response = _approve(client, scan_digest=shown)

    assert response.status_code == 409
    assert "scan result changed" in response.json()["detail"]
    assert not task_control.read_control(spec_dir).get("planApproved")


@pytest.mark.parametrize("digest", [None, "missing", "0" * 64])
def test_a_scan_pause_is_not_approved_without_the_shown_warning(
    tmp_path, monkeypatch, digest
):
    spec_dir, client = _held(tmp_path, monkeypatch)
    if digest == "missing":
        (spec_dir / "injection_scan.json").unlink()

    response = _approve(client, **({"scan_digest": digest} if digest else {}))

    assert response.status_code == 409
    assert not task_control.read_control(spec_dir).get("planApproved")


def test_the_digest_does_not_open_another_pause(tmp_path, monkeypatch):
    _, client = _held(tmp_path, monkeypatch, "needs_input")
    shown = client.get(URL).json()["scanHold"]["digest"]

    assert _approve(client, scan_digest=shown).status_code == 409


@pytest.mark.parametrize(
    "content", [b"\xff", b"not json", b"", b"[]", b"{}", b"[" * 200_000]
)
def test_an_unreadable_verdict_is_shown_as_held_with_no_digest(
    tmp_path, monkeypatch, content
):
    spec_dir, client = _held(tmp_path, monkeypatch)
    (spec_dir / "injection_scan.json").write_bytes(content)

    assert client.get(URL).json()["scanHold"] == {"findings": [], "digest": None}


@pytest.mark.parametrize(
    "matched",
    [
        "x",
        "",
        {},
        [],
        [1],
        [{"pattern": 2, "file": "spec.md"}],
        [{"pattern": "exfiltrate", "file": {"a": 1}}],
        [{"pattern": "exfiltrate"}],
        None,
    ],
)
def test_a_malformed_verdict_does_not_break_the_task(tmp_path, monkeypatch, matched):
    spec_dir, client = _held(tmp_path, monkeypatch)
    (spec_dir / "injection_scan.json").write_text(
        json.dumps({"verdict": "flagged", "mode": "on", "matched": matched})
    )

    response = client.get(URL)

    assert response.status_code == 200
    assert response.json()["scanHold"] == {"findings": [], "digest": None}


def test_a_scan_pause_is_approved_and_restarted(tmp_path, monkeypatch):
    """The page's button sends auto_restart, which checks the pause twice."""
    _, client = _held(tmp_path, monkeypatch)
    service = MagicMock()
    service.stop_stale_spec_creation = AsyncMock()
    service.is_queued_anywhere = AsyncMock(return_value=False)
    service.is_running_anywhere = AsyncMock(return_value=False)
    service.fixer_works = AsyncMock(return_value=False)
    service.start_task_execution = AsyncMock()
    service._read_parallel_opts.return_value = (False, 1)
    monkeypatch.setattr(
        "server.services.agent_service.get_agent_service", lambda: service
    )
    shown = client.get(URL).json()["scanHold"]["digest"]

    response = _approve(client, auto_restart=True, scan_digest=shown)

    assert response.status_code == 200, response.text
    service.start_task_execution.assert_awaited_once()


def _plan(spec_dir: Path, plan: dict[str, Any] | None) -> None:
    path = spec_dir / "implementation_plan.json"
    if plan is None:
        path.unlink(missing_ok=True)
    else:
        path.write_text(json.dumps(plan))


PENDING = {"phases": [{"subtasks": [{"id": "1", "status": "pending"}]}]}


async def _exit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    stopped: bool = False,
    refusal: Exception | None = None,
) -> tuple[AgentService, dict[str, AsyncMock]]:
    """Run the monitor over a clean exit; what it restarted, announced and freed."""
    process = MagicMock(returncode=0, pid=1)
    process.wait = AsyncMock(return_value=0)
    service = AgentService()
    spec_dir = tmp_path / "repo" / ".aifactory" / "specs" / SPEC
    service._spec_dirs[f"p:{SPEC}"] = spec_dir
    if stopped:
        service._task_stopped.add(f"p:{SPEC}")
    monkeypatch.setattr(service, "_is_early_failure", lambda *_: False)
    spies = {
        name: AsyncMock()
        for name in (
            "start_task_execution",
            "_emit_progress",
            "_safe_emit_task_status",
            "_free_durable_slot_on_exit",
        )
    }
    spies["start_task_execution"].side_effect = refusal
    for name, spy in spies.items():
        monkeypatch.setattr(service, name, spy)
    # With a command and an environment, as in production, or it never auto-continues.
    await service._monitor_process(
        f"p:{SPEC}", process, tmp_path / "repo", SPEC, ["run.py"], {"A": "1"}
    )
    return service, spies


def _still_held(tmp_path: Path, spec_dir: Path, client: TestClient) -> None:
    control = task_control.read_control(spec_dir)
    assert question_guards.scan_held(spec_dir, control)
    assert client.get(URL).json()["scanHold"]["digest"]
    with pytest.raises(HTTPException, match="injection_scan"):
        delegation_runner._require_not_paused(spec_dir)
    with pytest.raises(HTTPException, match="injection_scan"):
        question_guards.require_unpaused(spec_dir)
    merge = merger._process_spec(
        "p", tmp_path / "repo", spec_dir, dry_run=True, runner=MagicMock()
    )
    assert "paused:injection_scan" in str(merge)


@pytest.mark.asyncio
@pytest.mark.parametrize("plan", [PENDING, None, {"phases": []}])
@pytest.mark.parametrize("review_state", [None, {"approved": True}])
async def test_a_held_build_that_exits_cleanly_waits_for_approval(
    tmp_path, monkeypatch, review_state, plan
):
    """Subprocess mode: the gate exits 0, and that is not a completed task."""
    spec_dir, client = _held(tmp_path, monkeypatch)
    task_control.write_control(spec_dir, status="in_progress", clear_review_reason=True)
    _plan(spec_dir, plan)
    if review_state:  # an approval given before this warning does not cover it
        (spec_dir / "review_state.json").write_text(json.dumps(review_state))

    _, spies = await _exit(tmp_path, monkeypatch)

    control = task_control.read_control(spec_dir)
    assert (control["status"], control["reviewReason"]) == (
        "human_review",
        "injection_scan",
    )
    assert agent_service._exit_lifecycle(f"p:{SPEC}", spec_dir) == ("review", None)
    spies["start_task_execution"].assert_not_awaited()
    spies["_emit_progress"].assert_not_awaited()  # no completed, no failed
    spies["_safe_emit_task_status"].assert_awaited_once_with(
        f"p:{SPEC}", "human_review", "injection_scan"
    )
    _still_held(tmp_path, spec_dir, client)
    shown = client.get(URL).json()["scanHold"]["digest"]
    assert _approve(client, scan_digest=shown).status_code == 200


@pytest.mark.asyncio
async def test_parking_keeps_the_hold_over_an_earlier_approval(tmp_path, monkeypatch):
    spec_dir, client = _held(tmp_path, monkeypatch)
    _plan(spec_dir, PENDING)
    shown = client.get(URL).json()["scanHold"]["digest"]
    assert _approve(client, scan_digest=shown).status_code == 200
    assert ReviewState.load(spec_dir).is_approval_valid(spec_dir)
    question_guards.require_unpaused(spec_dir)
    (spec_dir / "injection_scan.json").write_text(  # a later build's new warning
        json.dumps(
            {
                "verdict": "flagged",
                "mode": "on",
                "matched": [{"pattern": "exfiltrate", "file": "README.md"}],
            }
        )
    )
    assert ReviewState.load(spec_dir).is_approval_valid(spec_dir)

    await _exit(tmp_path, monkeypatch)

    _still_held(tmp_path, spec_dir, client)
    assert _approve(client).status_code == 409  # not without the shown warning
    assert _approve(client, scan_digest=shown).status_code == 409  # nor the old one


@pytest.mark.asyncio
async def test_a_person_stop_of_a_held_build_stays_a_stop(tmp_path, monkeypatch):
    spec_dir, _ = _held(tmp_path, monkeypatch)
    task_control.write_control(spec_dir, status="failed", clear_review_reason=True)
    _plan(spec_dir, PENDING)

    service, spies = await _exit(tmp_path, monkeypatch, stopped=True)

    control = task_control.read_control(spec_dir)
    assert (control["status"], control.get("reviewReason")) == ("failed", None)
    assert f"p:{SPEC}" not in service._task_stopped
    spies["_safe_emit_task_status"].assert_not_awaited()
    spies["_emit_progress"].assert_not_awaited()


@pytest.mark.asyncio
async def test_a_held_build_with_an_unreadable_control_is_not_completed(
    tmp_path, monkeypatch, caplog
):
    spec_dir, _ = _held(tmp_path, monkeypatch)
    _plan(spec_dir, PENDING)
    control = task_control.control_file_path(spec_dir)
    control.write_text("not json")

    caplog.set_level("INFO")

    refusal = task_control.ControlUnreadableError("unreadable")  # as the real start
    _, spies = await _exit(tmp_path, monkeypatch, refusal=refusal)

    assert "status=failed" not in caplog.text  # the monitor did not crash on it
    assert control.read_text() == "not json"
    spies["start_task_execution"].assert_awaited_once()
    spies["_emit_progress"].assert_not_awaited()
    spies["_safe_emit_task_status"].assert_not_awaited()
