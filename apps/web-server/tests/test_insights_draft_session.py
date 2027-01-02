"""Opening Chat saves nothing; the first message does (AIFactory#2198)."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

WEB_SERVER = Path(__file__).resolve().parents[1]
for _root in (WEB_SERVER, WEB_SERVER.parent / "backend"):
    if str(_root) not in sys.path:
        sys.path.insert(0, str(_root))

from server.routes import changelog  # noqa: E402
from server.routes.changelog import InsightsMessageRequest  # noqa: E402
from server.services import insights_service  # noqa: E402
from server.services.insights_service import InsightsService  # noqa: E402


def _saved(project: Path) -> list[str]:
    return sorted(p.name for p in project.rglob("*") if p.is_file())


def test_reading_the_current_session_saves_nothing(tmp_path):
    service = InsightsService()

    first = service.get_current_session(tmp_path, "p")

    assert service.get_current_session(tmp_path, "p").id != first.id  # nothing kept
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

    await service._send_message(tmp_path, "p", "hi", None, shown.id)

    assert [s["id"] for s in service.list_sessions(tmp_path)] == [shown.id]
    # a restarted server still opens it
    assert InsightsService().get_current_session(tmp_path, "p").id == shown.id


def _reply_with(monkeypatch) -> None:
    async def _reply(**_kwargs):
        return "hello"

    monkeypatch.setattr(
        insights_service,
        "get_provider",
        lambda _id: SimpleNamespace(send_message=_reply),
    )


async def test_another_instance_saves_under_the_id_that_was_shown(
    tmp_path, monkeypatch
):
    _reply_with(monkeypatch)
    shown = InsightsService().get_current_session(tmp_path, "p")
    other = InsightsService()

    await other._send_message(tmp_path, "p", "hi", {"model": "opus"}, shown.id)

    saved = InsightsService().get_current_session(tmp_path, "p")
    assert (saved.id, saved.model_config["model"]) == (shown.id, "opus")
    assert [m.content for m in saved.messages] == ["hi", "hello"]


async def test_the_message_goes_to_the_shown_session_not_the_current_one(
    tmp_path, monkeypatch
):
    _reply_with(monkeypatch)
    service = InsightsService()
    shown = service.get_current_session(tmp_path, "p")
    other = service.create_session(tmp_path, "p")

    await service._send_message(tmp_path, "p", "hi", None, shown.id)

    assert [m.content for m in service._load_session(tmp_path, shown.id).messages][
        0
    ] == "hi"
    assert service._load_session(tmp_path, other.id).messages == []


def test_another_projects_session_is_refused(tmp_path):
    service = InsightsService()
    theirs = service.create_session(tmp_path, "p")

    assert service.is_other_projects_session(tmp_path, "q", theirs.id)
    assert not service.is_other_projects_session(tmp_path, "p", theirs.id)


def test_the_session_id_must_be_a_uuid():
    with pytest.raises(ValidationError):
        InsightsMessageRequest(message="hi", sessionId="../../etc/passwd")


async def test_an_in_pod_refusal_is_answered_before_the_send_is_accepted(
    tmp_path, monkeypatch
):
    # A stream error after "accepted" left a history row for an unsaved session.
    monkeypatch.setenv("AIFACTORY_FORBID_INPOD_AGENTS", "1")
    monkeypatch.delenv("AIFACTORY_LOCAL_DEV", raising=False)
    monkeypatch.setattr(changelog, "_get_project_path", lambda _p: tmp_path)
    monkeypatch.setattr(
        insights_service.InsightsService,
        "start_message",
        lambda *_a, **_k: pytest.fail("accepted"),
    )

    res = await changelog.send_insights_message(
        projectId="p", request=InsightsMessageRequest(message="hi")
    )

    assert res.status_code == 409 and b"disabled" in res.body
    assert _saved(tmp_path) == []


def test_a_cached_session_is_not_served_to_another_project(tmp_path):
    # A legacy file has no projectId, so only its folder says whose it is.
    mine, theirs = tmp_path / "a", tmp_path / "b"
    service = InsightsService()
    legacy = service.create_session(mine, "")
    assert service._load_session(mine, legacy.id) is not None

    assert service._load_session(theirs, legacy.id) is None


async def test_the_task_is_made_from_the_shown_session_not_the_current_one(
    tmp_path, monkeypatch
):
    # Tab A shows one conversation while tab B has made another one current.
    _reply_with(monkeypatch)
    service = InsightsService()
    shown = service.create_session(tmp_path, "p")
    await service._send_message(tmp_path, "p", "from tab A", None, shown.id)
    other = service.create_session(tmp_path, "p")
    await service._send_message(tmp_path, "p", "from tab B", None, other.id)
    prompts: list[str] = []

    async def _scrub(prompt, _path):
        prompts.append(prompt)
        return prompt

    async def _exec(*_cmd, **_kwargs):
        async def _communicate():
            return b'{"title": "t", "description": "d"}', b""

        return SimpleNamespace(communicate=_communicate, returncode=0)

    monkeypatch.setattr(insights_service, "_scrub_chat_prompt", _scrub)
    monkeypatch.setattr(insights_service.asyncio, "create_subprocess_exec", _exec)
    monkeypatch.setattr(changelog, "_get_project_path", lambda _p: tmp_path)
    monkeypatch.setattr(changelog, "get_insights_service", lambda: service)
    monkeypatch.setattr(changelog, "inpod_agent_refusal", lambda: None)

    for session_id in (shown.id, None):  # None keeps today's: the current one
        await changelog.generate_task_from_chat(
            projectId="p",
            request=changelog.GenerateTaskRequest(sessionId=session_id),
        )

    assert "from tab A" in prompts[0] and "from tab B" not in prompts[0]
    assert "from tab B" in prompts[1]
