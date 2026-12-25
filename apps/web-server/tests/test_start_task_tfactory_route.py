"""Start on a spec that routes to TFactory (#2470).

The hand-over is recorded in ``tfactory_handoff.json``, and once the spec has
been sent the AIFactory coder is never started, whatever fails afterwards.
"""

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException
from server.routes import execution

SENT = {"sent": True, "status": 200, "tfactory_project_id": "tf-proj"}


@pytest.fixture(autouse=True)
def no_contract_db():
    with patch.object(execution, "lookup", new=AsyncMock(return_value=None)):
        yield


@pytest.fixture
def spec_dir(tmp_path, monkeypatch):
    monkeypatch.delenv("TFACTORY_BASE_URL", raising=False)
    monkeypatch.delenv("TFACTORY_HANDOFF_PATH", raising=False)
    spec = tmp_path / "repo" / ".aifactory" / "specs" / "001-x"
    spec.mkdir(parents=True)
    (spec / "requirements.json").write_text(
        json.dumps({"githubIssue": {"labels": ["handoff:tfactory"]}})
    )
    # A runnable plan, so a fall-through really reaches the coder.
    (spec / "implementation_plan.json").write_text(
        json.dumps({"phases": [{"subtasks": [{"id": "1", "status": "pending"}]}]})
    )
    return spec


def _start(
    spec_dir: Path,
    send: AsyncMock,
    admission: AsyncMock | None = None,
    raw_request: Any = None,
    **access: Any,
) -> tuple[Any, MagicMock]:
    """Run Start. Returns (response or raised exception, agent service mock)."""
    svc = MagicMock()
    svc.stop_stale_spec_creation = AsyncMock()
    svc.is_running_anywhere = AsyncMock(return_value=False)
    svc.fixer_works = AsyncMock(return_value=False)
    svc.is_queued_anywhere = AsyncMock(return_value=False)  # no real queue store
    svc.start_task_execution = admission or AsyncMock(
        return_value=SimpleNamespace(pid=1)
    )
    svc.emit_task_status = AsyncMock()
    projects = {"p": {"path": str(spec_dir.parents[2])}}
    with (
        patch.object(execution, "load_projects", return_value=projects),
        patch.object(execution, "get_agent_service", return_value=svc),
        patch.object(execution, "emit_task_status", new=svc.emit_task_status),
        patch("pfactory.tfactory_client.send_handoff", new=send),
    ):
        try:
            result = asyncio.run(
                execution.start_task(
                    "p:001-x",
                    execution.StartTaskRequest(),
                    raw_request or SimpleNamespace(state=SimpleNamespace()),
                    **access,
                )
            )
        except Exception as e:  # noqa: BLE001 - the tests assert on it
            result = e
    return result, svc


def _record(spec_dir: Path) -> Any:
    record = json.loads((spec_dir / "tfactory_handoff.json").read_text())
    record.pop("record_id", None)  # new on every write (#2474)
    return record


def test_start_records_the_handover(spec_dir):
    result, svc = _start(spec_dir, AsyncMock(return_value=SENT))

    assert result["routed_to"] == "tfactory"
    assert _record(spec_dir) == {**SENT, "answer_ids": []}
    svc.start_task_execution.assert_not_awaited()


def test_failed_send_is_recorded_and_keeps_the_last_project(spec_dir):
    _start(spec_dir, AsyncMock(return_value=SENT))
    failed = {"sent": False, "reason": "http_error", "status": 503}

    result, svc = _start(spec_dir, AsyncMock(return_value=failed))

    assert result.status_code == 409
    assert _record(spec_dir) == {**failed, "last_sent_project_id": "tf-proj"}
    svc.start_task_execution.assert_not_awaited()


@pytest.mark.parametrize("name", ["tfactory_handoff.json", "TFACTORY_HANDOFF.md"])
def test_unwritable_file_after_the_send_never_starts_the_coder(spec_dir, name):
    (spec_dir / name).mkdir()  # the write raises OSError

    result, svc = _start(spec_dir, AsyncMock(return_value=SENT))

    svc.start_task_execution.assert_not_awaited()
    assert result["routed_to"] == "tfactory"
    if name == "TFACTORY_HANDOFF.md":
        assert _record(spec_dir) == {**SENT, "answer_ids": []}
    else:
        assert (spec_dir / "TFACTORY_HANDOFF.md").is_file()


def test_send_that_raises_never_starts_the_coder(spec_dir):
    result, svc = _start(spec_dir, AsyncMock(side_effect=OSError("boom")))

    svc.start_task_execution.assert_not_awaited()
    assert isinstance(result, OSError)


def test_error_before_the_send_never_starts_the_coder(spec_dir):
    send = AsyncMock(return_value=SENT)
    with patch.object(execution, "lookup", new=AsyncMock(side_effect=OSError("db"))):
        result, svc = _start(spec_dir, send)

    send.assert_not_awaited()
    svc.start_task_execution.assert_not_awaited()
    assert isinstance(result, OSError)


@pytest.mark.parametrize("content", [b"{not json", b"\xff\xfe", None])
def test_unreadable_labels_refuse_the_start(spec_dir, content):
    req = spec_dir / "requirements.json"
    req.unlink()
    if content is None:
        req.mkdir()  # reading it raises OSError
    else:
        req.write_bytes(content)
    send = AsyncMock(return_value=SENT)

    result, svc = _start(spec_dir, send)

    send.assert_not_awaited()
    svc.start_task_execution.assert_not_awaited()
    assert isinstance(result, HTTPException) and result.status_code == 409


@pytest.mark.parametrize("planned", [True, False])
def test_without_the_backend_client_nothing_runs_on_a_tfactory_spec(
    spec_dir, monkeypatch, planned
):
    # Without a plan file Start runs the spec creation, which goes on to the
    # coder by itself and never asks admission (#2474).
    import pfactory.tfactory_client  # noqa: F401, PLC0415 - _start patches it

    monkeypatch.setitem(sys.modules, "pfactory.tfactory_client", None)
    if not planned:
        (spec_dir / "implementation_plan.json").unlink()

    result, svc = _start(spec_dir, AsyncMock(return_value=SENT))

    assert isinstance(result, HTTPException)
    assert result.status_code == 503
    svc.start_task_execution.assert_not_called()
    svc.start_spec_creation.assert_not_called()


def test_without_the_backend_client_a_coder_spec_starts(spec_dir, monkeypatch):
    import pfactory.tfactory_client  # noqa: F401, PLC0415 - _start patches it

    monkeypatch.setitem(sys.modules, "pfactory.tfactory_client", None)
    (spec_dir / "requirements.json").write_text(
        json.dumps({"githubIssue": {"labels": ["handoff:aifactory"]}})
    )

    result, svc = _start(spec_dir, AsyncMock(return_value=SENT))

    assert not isinstance(result, HTTPException)
    svc.start_task_execution.assert_awaited_once()


@pytest.mark.parametrize("missing", [False, True])
def test_a_coder_spec_still_starts_the_coder(spec_dir, missing):
    labels = spec_dir / "requirements.json"
    labels.write_text("{}")
    if missing:
        labels.unlink()
    send = AsyncMock(return_value=SENT)

    _, svc = _start(spec_dir, send)

    send.assert_not_awaited()
    svc.start_task_execution.assert_awaited_once()
    assert not (spec_dir / "tfactory_handoff.json").exists()


@pytest.mark.parametrize("readable", [True, False])
def test_start_refuses_an_unreadable_spec_before_sending(
    spec_dir, monkeypatch, readable
):
    monkeypatch.setenv("TFACTORY_BASE_URL", "http://tf.invalid")
    monkeypatch.delenv("TFACTORY_HANDOFF_PATH", raising=False)
    (spec_dir / "spec.md").write_bytes(b"# T\n" if readable else b"\xff\xfe")
    send = AsyncMock(return_value=SENT)

    result, svc = _start(spec_dir, send)

    svc.start_task_execution.assert_not_awaited()
    if readable:
        assert send.await_args_list[0].args[0]["spec_text"].startswith("# T")
    else:
        assert result.status_code == 409 and "spec text" in result.detail
        send.assert_not_awaited()
        assert not (spec_dir / "tfactory_handoff.json").exists()
