"""#2585: the server follows delegated tasks itself, with no page and Auto-Fix off."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from fastapi import FastAPI
from runners.github.gh_client import GHCommandError
from runners.github.providers.github_provider import GitHubProvider
from runners.github.providers.gitlab_provider import GitLabProvider
from runners.github.providers.http_github_provider import HttpGitHubProvider
from server import project_registry
from server.config import get_settings
from server.services import auto_fix_service, delegation_tracker
from test_question_checker import (
    isolated_lifespan,  # noqa: F401
)


def _project(path: Path, status: str = "delegated") -> dict[str, Any]:
    item = {
        "issueNumber": 1,
        "specId": "001-gh1-x",
        "status": status,
        "delegatedAt": datetime.now(UTC).isoformat(),
    }
    return {
        "path": str(path),
        "settings": {"autoFix": {"enabled": False, "queue": [item]}},
    }


def _pr(**fields: Any) -> MagicMock:
    values: dict[str, Any] = {
        "number": 7,
        "author": "copilot-swe-agent",
        "title": "Fix #1",
        "body": "",
        "url": "u",
        "state": "open",
        "created_at": datetime.now(UTC),
        "updated_at": datetime.now(UTC),
    }
    return MagicMock(**(values | fields))


def _provider() -> MagicMock:
    pr = _pr()

    async def fetch_prs(_filters: object) -> list[MagicMock]:
        await asyncio.sleep(0.01)  # a provider call: two rounds can overlap here
        return [pr]

    return MagicMock(provider_type="github", fetch_prs=AsyncMock(side_effect=fetch_prs))


@pytest.fixture
def board(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[dict[str, Any], dict[str, MagicMock], AsyncMock]:
    """One project with a delegated item, one without; the network is a stand-in."""
    projects = {
        "p1": _project(tmp_path / "one"),
        "quiet": _project(tmp_path / "quiet", status="in_review"),
    }
    providers = {pid: _provider() for pid in ("p1", "p2", "quiet")}
    events = AsyncMock()
    monkeypatch.setattr(project_registry, "load_projects", lambda: projects)
    monkeypatch.setattr(
        project_registry, "aload_projects", AsyncMock(return_value=projects)
    )
    monkeypatch.setattr(project_registry, "save_projects", lambda _p: None)
    monkeypatch.setattr(auto_fix_service, "_provider_for", providers.__getitem__)
    monkeypatch.setattr("server.websockets.events.broadcast_event", events)
    return projects, providers, events


def _status(projects: dict[str, Any], project_id: str) -> str:
    return str(projects[project_id]["settings"]["autoFix"]["queue"][0]["status"])


async def test_follows_with_auto_fix_off_and_starts_nothing(
    board: tuple[dict[str, Any], dict[str, MagicMock], AsyncMock],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    projects, providers, events = board
    agent = MagicMock()
    monkeypatch.setattr("server.services.agent_service.get_agent_service", agent)

    await delegation_tracker.follow_delegated_once()

    assert _status(projects, "p1") == "in_review"
    events.assert_awaited_once_with(
        "task:status", {"taskId": "p1:001-gh1-x", "status": "in_review"}
    )
    providers["quiet"].fetch_prs.assert_not_called()
    assert [c[0] for c in providers["p1"].method_calls] == ["fetch_prs"]
    agent.assert_not_called()


async def test_two_rounds_send_nothing_twice(
    board: tuple[dict[str, Any], dict[str, MagicMock], AsyncMock],
) -> None:
    _, providers, events = board
    once = delegation_tracker.follow_delegated_once

    await asyncio.gather(once(), once())
    await once()

    providers["p1"].fetch_prs.assert_awaited_once()
    events.assert_awaited_once()


async def test_a_project_another_replica_holds_is_left_alone(
    board: tuple[dict[str, Any], dict[str, MagicMock], AsyncMock],
) -> None:
    projects, providers, _ = board

    with auto_fix_service.round_lock(Path(projects["p1"]["path"])):
        await delegation_tracker.follow_delegated_once()

    providers["p1"].fetch_prs.assert_not_called()
    assert _status(projects, "p1") == "delegated"


@pytest.mark.parametrize("broken", ["provider", "entry"])
async def test_a_failing_project_does_not_stop_the_others(
    board: tuple[dict[str, Any], dict[str, MagicMock], AsyncMock],
    tmp_path: Path,
    broken: str,
) -> None:
    projects, providers, _ = board
    projects["p2"] = _project(tmp_path / "two")
    if broken == "provider":
        providers["p1"].fetch_prs.side_effect = OSError("down")
    else:
        del projects["p1"]["path"]

    await delegation_tracker.follow_delegated_once()

    assert (_status(projects, "p1"), _status(projects, "p2")) == (
        "delegated",
        "in_review",
    )


async def test_an_item_changed_during_the_provider_call_is_kept(
    board: tuple[dict[str, Any], dict[str, MagicMock], AsyncMock],
) -> None:
    projects, providers, events = board
    answer = providers["p1"].fetch_prs.side_effect

    async def fail_meanwhile(filters: object) -> list[MagicMock]:
        auto_fix_service.mark_failed("p1", "001-gh1-x", "planner failed")
        prs: list[MagicMock] = await answer(filters)
        return prs

    providers["p1"].fetch_prs.side_effect = fail_meanwhile

    await delegation_tracker.follow_delegated_once()

    assert _status(projects, "p1") == "failed"
    events.assert_not_awaited()


async def test_an_item_changed_while_another_is_announced_is_kept(
    board: tuple[dict[str, Any], dict[str, MagicMock], AsyncMock],
) -> None:
    projects, providers, events = board
    queue = projects["p1"]["settings"]["autoFix"]["queue"]
    queue.append({**queue[0], "issueNumber": 2, "specId": "002-gh2-y"})
    providers["p1"].fetch_prs.side_effect = None
    providers["p1"].fetch_prs.return_value = [_pr(), _pr(number=8, title="Fix #2")]

    async def fail_meanwhile(*_a: object, **_k: object) -> None:
        if events.await_count == 1:  # only while the first item is announced
            auto_fix_service.mark_failed("p1", "002-gh2-y", "stopped")

    events.side_effect = fail_meanwhile

    await delegation_tracker.follow_delegated_once()

    items = projects["p1"]["settings"]["autoFix"]["queue"]
    assert [i["status"] for i in items] == ["in_review", "failed"]


async def test_the_provider_is_built_off_the_event_loop(
    board: tuple[dict[str, Any], dict[str, MagicMock], AsyncMock],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, providers, _ = board
    threads: list[threading.Thread] = []

    def build(project_id: str) -> MagicMock:
        threads.append(threading.current_thread())  # it may run git
        return providers[project_id]

    monkeypatch.setattr(auto_fix_service, "_provider_for", build)

    await delegation_tracker.follow_delegated_once()

    assert threads and threading.current_thread() not in threads


async def test_zero_turns_the_loop_off(monkeypatch: pytest.MonkeyPatch) -> None:
    once = AsyncMock()
    monkeypatch.setattr(delegation_tracker, "follow_delegated_once", once)
    monkeypatch.setattr(get_settings(), "DELEGATION_FOLLOW_INTERVAL_MINUTES", 0)

    await asyncio.wait_for(delegation_tracker.follow_loop(stop=asyncio.Event()), 0.5)

    once.assert_not_awaited()


async def test_the_loop_survives_a_failed_round_and_stops(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stop = asyncio.Event()
    rounds: list[int] = []

    async def fail() -> None:
        rounds.append(1)
        if len(rounds) > 1:
            stop.set()
        raise OSError("store down")

    monkeypatch.setattr(delegation_tracker, "follow_delegated_once", fail)
    monkeypatch.setattr(get_settings(), "DELEGATION_FOLLOW_INTERVAL_MINUTES", 0.0001)

    await asyncio.wait_for(delegation_tracker.follow_loop(stop=stop), 2)

    assert len(rounds) == 2


@pytest.mark.usefixtures("isolated_lifespan")
async def test_the_server_runs_the_follower_and_stops_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from server.main import lifespan  # noqa: PLC0415 - startup test only

    ran = asyncio.Event()

    async def once() -> None:
        ran.set()

    monkeypatch.setattr(delegation_tracker, "follow_delegated_once", once)
    app = FastAPI()
    app.state.investigations_on = False

    async with lifespan(app):
        await asyncio.wait_for(ran.wait(), 0.5)
        task = app.state.delegation_follow_task
        assert not task.done()

    assert task.done() and not task.cancelled()


_DAY_OLD = timedelta(hours=25)


def _overdue(projects: dict[str, Any]) -> dict[str, Any]:
    """Make p1's hand-over old enough to be declined."""
    item: dict[str, Any] = projects["p1"]["settings"]["autoFix"]["queue"][0]
    item["delegatedAt"] = (datetime.now(UTC) - _DAY_OLD).isoformat()
    return item


@pytest.mark.parametrize(
    "answer",
    [
        {"author": "app/copilot-swe-agent"},  # gh
        {"author": "Copilot"},  # REST
        {"author": "app/github-copilot"},
        {"state": "MERGED"},
        {"state": "closed"},
        {"title": "Fix", "body": "Fixes #1."},
        {"created_at": datetime.now(UTC) - _DAY_OLD - timedelta(minutes=50)},
    ],
)
async def test_a_delivered_pull_request_is_never_declined(
    board: tuple[dict[str, Any], dict[str, MagicMock], AsyncMock],
    answer: dict[str, Any],
) -> None:
    projects, providers, _ = board
    _overdue(projects)
    providers["p1"].fetch_prs.side_effect = None
    providers["p1"].fetch_prs.return_value = [_pr(**answer)]

    await delegation_tracker.follow_delegated_once()

    assert _status(projects, "p1") == "in_review"
    filters = providers["p1"].fetch_prs.call_args.args[0]
    assert filters.state == "all"
    assert filters.since < datetime.now(UTC) - _DAY_OLD


@pytest.mark.parametrize(
    "other",
    [{"title": "Fix #12"}, {"created_at": datetime.now(UTC) - 2 * _DAY_OLD}],
)
async def test_another_issues_or_an_earlier_pull_request_does_not_count(
    board: tuple[dict[str, Any], dict[str, MagicMock], AsyncMock],
    other: dict[str, Any],
) -> None:
    projects, providers, _ = board
    _overdue(projects)
    providers["p1"].fetch_prs.side_effect = None
    providers["p1"].fetch_prs.return_value = [_pr(**other)]

    await delegation_tracker.follow_delegated_once()

    assert _status(projects, "p1") == "declined"


async def test_an_open_pull_request_wins_over_a_closed_one(
    board: tuple[dict[str, Any], dict[str, MagicMock], AsyncMock],
) -> None:
    projects, providers, _ = board
    providers["p1"].fetch_prs.side_effect = None
    providers["p1"].fetch_prs.return_value = [
        _pr(number=9, state="closed"),
        _pr(number=8),
    ]

    await delegation_tracker.follow_delegated_once()

    item = projects["p1"]["settings"]["autoFix"]["queue"][0]
    assert item["prNumber"] == 8


@pytest.mark.parametrize(
    ("oldest", "status"),
    [(timedelta(0), "delegated"), (3 * _DAY_OLD, "declined")],
)
async def test_nothing_is_declined_on_a_list_that_was_cut_off(
    board: tuple[dict[str, Any], dict[str, MagicMock], AsyncMock],
    oldest: timedelta,
    status: str,
) -> None:
    """A full list counts as whole only when it reaches back past the hand-over."""
    projects, providers, _ = board
    _overdue(projects)
    other = _pr(author="someone", updated_at=datetime.now(UTC))
    last = _pr(author="someone", updated_at=datetime.now(UTC) - oldest)
    providers["p1"].fetch_prs.side_effect = None
    providers["p1"].fetch_prs.return_value = [other] * 199 + [last]

    await delegation_tracker.follow_delegated_once()

    assert _status(projects, "p1") == status


def _rest(status: int, payload: object) -> HttpGitHubProvider:
    transport = httpx.MockTransport(lambda _r: httpx.Response(status, json=payload))
    return HttpGitHubProvider(_repo="o/r", _token="t", _transport=transport)  # noqa: S106


def _gh() -> GitHubProvider:
    provider = GitHubProvider(_repo="o/r")
    error = GHCommandError("gh pr list failed")
    provider._gh_client = MagicMock(pr_list=AsyncMock(side_effect=error))
    return provider


def _gitlab() -> GitLabProvider:
    """The list answers, one merge request in it does not: the provider drops it."""

    def serve(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/merge_requests"):
            return httpx.Response(200, json=[{"iid": 7}])
        return httpx.Response(502, json={})

    provider = GitLabProvider(_repo="o/r", _token="t", _base_url="https://gitlab.test")  # noqa: S106
    provider._client = lambda: httpx.AsyncClient(  # type: ignore[method-assign]
        transport=httpx.MockTransport(serve), base_url="https://gitlab.test"
    )
    return provider


@pytest.mark.parametrize(
    "failing",
    [lambda: _rest(403, {}), lambda: _rest(200, {"message": "odd"}), _gh, _gitlab],
    ids=["rest-status", "rest-not-a-list", "gh", "gitlab-one-mr"],
)
async def test_a_provider_error_keeps_the_items_as_they_are(
    board: tuple[dict[str, Any], dict[str, MagicMock], AsyncMock],
    failing: Callable[[], Any],
) -> None:
    projects, providers, events = board
    before = dict(_overdue(projects))
    providers["p1"] = failing()

    summary = await delegation_tracker.scan_delegated_tasks("p1")

    assert not summary["declined"]
    assert projects["p1"]["settings"]["autoFix"]["queue"] == [before]
    events.assert_not_awaited()
