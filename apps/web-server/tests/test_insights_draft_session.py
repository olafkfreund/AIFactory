"""Opening Chat saves nothing; the first message does (AIFactory#2198)."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

WEB_SERVER = Path(__file__).resolve().parents[1]
for _root in (WEB_SERVER, WEB_SERVER.parent / "backend"):
    if str(_root) not in sys.path:
        sys.path.insert(0, str(_root))

from server.services import insights_service  # noqa: E402
from server.services.insights_service import InsightsService  # noqa: E402


def _saved(project: Path) -> list[str]:
    return sorted(p.name for p in project.rglob("*") if p.is_file())


def test_reading_the_current_session_saves_nothing(tmp_path):
    service = InsightsService()

    first = service.get_current_session(tmp_path, "p")

    assert service.get_current_session(tmp_path, "p").id == first.id
    assert service.update_model_config(tmp_path, first.id, {"model": "opus"})
    assert service.list_sessions(tmp_path) == []
    assert _saved(tmp_path) == []


async def test_the_first_message_saves_the_session_that_was_shown(
    tmp_path, monkeypatch
):
    async def _reply(**_kwargs):
        return "hello"

    monkeypatch.setattr(
        insights_service,
        "get_provider",
        lambda _id: SimpleNamespace(send_message=_reply),
    )
    service = InsightsService()
    shown = service.get_current_session(tmp_path, "p")

    await service._send_message(tmp_path, "p", "hi")

    assert [s["id"] for s in service.list_sessions(tmp_path)] == [shown.id]
    # a restarted server still opens it
    assert InsightsService().get_current_session(tmp_path, "p").id == shown.id
