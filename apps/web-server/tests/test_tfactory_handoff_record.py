"""#2467: a failed hand-over keeps the project of the last one that worked."""

import asyncio
import json
import shutil
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import pfactory.tfactory_client as tc
import pytest
from server.routes import execution

OK = {"sent": True, "tfactory_project_id": "2b2e"}
FAILED = {"sent": False, "reason": "http_error", "status": 500}
SPEC = "042-go-hello"


def _auto(_tmp_path: Path, spec_dir: Path, result: dict[str, Any], send=None) -> None:
    with (
        patch.object(tc, "wants_auto_handoff", return_value=True),
        patch.object(tc, "build_commit_count", return_value=1),
        patch.object(tc, "build_ingest_payload", return_value={}),
        patch.object(tc, "send_handoff", new=send or AsyncMock(return_value=result)),
    ):
        out = asyncio.run(tc.maybe_auto_handoff_tfactory(spec_dir, SPEC, contract=None))
    assert out == result


def _route(tmp_path: Path, _spec_dir: Path, result: dict[str, Any], send=None) -> None:
    projects = {"p": {"path": str(tmp_path)}}
    with (
        patch.object(execution, "load_projects", return_value=projects),
        patch.object(tc, "build_ingest_payload", return_value={}),
        patch.object(tc, "send_handoff", new=send or AsyncMock(return_value=result)),
    ):
        out = asyncio.run(execution.handoff_to_tfactory(f"p:{SPEC}", _access={}))
    assert out["sent"] is result["sent"]
    assert "last_sent_project_id" not in out


@pytest.fixture
def spec_dir(tmp_path):
    path = tmp_path / ".aifactory" / "specs" / SPEC
    path.mkdir(parents=True)
    return path


def _record(spec_dir: Path) -> dict[str, Any]:
    record: dict[str, Any] = json.loads(
        (spec_dir / "tfactory_handoff.json").read_text()
    )
    record.pop("record_id", None)  # new on every write (#2474)
    return record


@pytest.mark.parametrize("hand_over", [_auto, _route])
def test_failed_repeat_keeps_the_project(tmp_path, spec_dir, hand_over):
    hand_over(tmp_path, spec_dir, OK)
    for _ in range(2):  # the second failure reads a failed record
        hand_over(tmp_path, spec_dir, FAILED)
        assert _record(spec_dir) == {**FAILED, "last_sent_project_id": "2b2e"}
        assert tc._recorded_tfactory_project(spec_dir) == "2b2e"
    # A later success to another project replaces the whole record.
    other = {"sent": True, "tfactory_project_id": "9f9f"}
    hand_over(tmp_path, spec_dir, other)
    # Only the route knows which answers it carried (#2479).
    known: dict[str, Any] = {"answer_ids": []} if hand_over is _route else {}
    assert _record(spec_dir) == {**other, **known}
    assert tc._recorded_tfactory_project(spec_dir) == "9f9f"
    # A success without a project id keeps nothing from before.
    hand_over(tmp_path, spec_dir, {"sent": True})
    assert tc._recorded_tfactory_project(spec_dir) is None


@pytest.mark.parametrize("hand_over", [_auto, _route])
@pytest.mark.parametrize(
    "old",
    [
        None,
        "not json",
        "[]",
        json.dumps(FAILED),
        json.dumps({"sent": False, "tfactory_project_id": "2b2e"}),
        json.dumps({"sent": True, "tfactory_project_id": "../x"}),
        json.dumps({"sent": False, "last_sent_project_id": ".."}),
        json.dumps({"sent": False, "last_sent_project_id": 7}),
        json.dumps({"last_sent_project_id": "2b2e"}),
        json.dumps({"sent": "no", "last_sent_project_id": "2b2e"}),
    ],
)
def test_nothing_usable_is_carried_over(tmp_path, spec_dir, hand_over, old):
    if old is not None:
        (spec_dir / "tfactory_handoff.json").write_text(old)
    hand_over(tmp_path, spec_dir, FAILED)
    assert _record(spec_dir) == FAILED
    assert tc._recorded_tfactory_project(spec_dir) is None


@pytest.mark.parametrize("hand_over", [_auto, _route])
def test_a_link_in_the_spec_folder_is_not_written_through(
    tmp_path, spec_dir, hand_over
):
    target = tmp_path / "elsewhere"
    target.write_text("keep")
    (spec_dir / "tfactory_handoff.json").symlink_to(target)
    hand_over(tmp_path, spec_dir, FAILED)
    assert target.read_text() == "keep"
    assert _record(spec_dir) == FAILED


@pytest.mark.parametrize("hand_over", [_auto, _route])
def test_a_task_deleted_during_the_send_stays_deleted(tmp_path, spec_dir, hand_over):
    async def send(_payload):
        shutil.rmtree(spec_dir)
        return OK

    hand_over(tmp_path, spec_dir, OK, send=send)  # the result still comes back
    assert not spec_dir.exists()
