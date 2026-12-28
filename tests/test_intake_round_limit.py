"""#2541 — an intake round starts a limited number of runs, none that Auto-Fix has."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

_WEB_SERVER = Path(__file__).parent.parent / "apps" / "web-server"
if str(_WEB_SERVER) not in sys.path:
    sys.path.insert(0, str(_WEB_SERVER))


def _spec(root: Path, name: str, number: int | None = None) -> None:
    d = root / ".aifactory" / "specs" / name
    d.mkdir(parents=True)
    req = {} if number is None else {"provenance": {"issue_number": number}}
    (d / "requirements.json").write_text(json.dumps(req))


def _record(
    root: Path,
    name: str,
    block: str = "issue",
    repo: str = "o/r",
    built: bool = False,
) -> None:
    """An Auto-Fix (``issue``) or imported (``githubIssue``) spec of issue 7."""
    d = root / ".aifactory" / "specs" / name
    d.mkdir(parents=True)
    url = f"https://github.com/{repo}/issues/7"
    req = {"source": "github", block: {"number": 7, "url": url}}
    (d / "requirements.json").write_text(json.dumps(req))
    if built:
        (d / "task_logs.json").write_text("{}")


@pytest.fixture
def board(tmp_path, monkeypatch):
    """One project, both pollers; records every paid start."""
    from server.services import auto_fix_service, intake_poller

    settings = {"gitProvider": "github", "gitRepo": "o/r"}
    projects = {"p1": {"path": str(tmp_path), "settings": settings}}
    listed: list[SimpleNamespace] = []
    started: list[str] = []
    posted: list[int] = []

    def issue(n, *labels):
        return SimpleNamespace(
            number=n, title="x", body="b", state="open", labels=list(labels), url="u"
        )

    provider = MagicMock()
    provider.fetch_issues = AsyncMock(side_effect=lambda f: listed[: f.limit])
    provider.fetch_issue = AsyncMock(side_effect=issue)
    provider.apply_labels = AsyncMock()

    async def start(**kwargs):
        started.append(kwargs["spec_id"])

    svc = MagicMock()
    svc.is_queued_anywhere = AsyncMock(return_value=False)
    svc.start_task_execution = start
    claim = SimpleNamespace(release=AsyncMock())
    svc.claim_fixer = AsyncMock(return_value=claim)
    monkeypatch.setattr("server.project_registry.load_projects", lambda: projects)
    monkeypatch.setattr("server.project_registry.save_projects", lambda _p: None)
    monkeypatch.setattr("server.services.agent_service.get_agent_service", lambda: svc)
    monkeypatch.setattr("server.websockets.events.broadcast_event", AsyncMock())
    monkeypatch.setattr(auto_fix_service, "_provider_for", lambda _p: provider)
    monkeypatch.setattr(intake_poller, "_provider_for", lambda _c: provider)
    monkeypatch.setattr(
        intake_poller, "_post_json", lambda _u, p, **k: posted.append(p["issue_number"])
    )
    monkeypatch.setattr(
        intake_poller.processed_store, "db_path", lambda: tmp_path / "db"
    )
    monkeypatch.setenv("AIFACTORY_URL", "http://aifactory.invalid")
    monkeypatch.setenv("PFACTORY_INGEST_URL", "http://pfactory.invalid")
    monkeypatch.setattr(intake_poller._watch_state, "repos", ())
    return SimpleNamespace(
        auto=auto_fix_service,
        intake=intake_poller,
        path=tmp_path,
        listed=listed,
        issue=issue,
        started=started,
        posted=posted,
        svc=svc,
    )


def _spec_of(root: Path, name: str, repo: str) -> None:
    """Intake's spec of issue 7, built."""
    d = root / ".aifactory" / "specs" / name
    d.mkdir(parents=True)
    req = {"provenance": {"issue_number": 7, "repo": repo}}
    (d / "requirements.json").write_text(json.dumps(req))
    (d / "task_logs.json").write_text("{}")


def _poll_own(b):
    return b.intake.poll_once([_cfg(b.intake)], b.intake.build_deps())


def _cfg(intake, project_id="p1", repo="o/r"):
    return intake.RepoConfig(provider="github", repo=repo, project_id=project_id)


def _poll(b, repos=1):
    cfgs = [_cfg(b.intake, repo=f"o/r{i}") for i in range(repos)]
    return b.intake.poll_once(cfgs, b.intake.build_deps())


def test_a_round_starts_the_oldest_three_and_the_rest_wait(board):
    board.listed += [board.issue(n, "factory:low") for n in range(10, 0, -1)]
    counts = _poll(board)
    assert board.posted == [1, 2, 3]
    assert counts["waiting"] == 7
    _poll(board)
    assert board.posted == [1, 2, 3, 4, 5, 6]


def test_repos_of_one_project_share_the_limit(board):
    board.listed += [board.issue(n, "factory:low") for n in range(1, 6)]
    _poll(board, repos=2)
    assert len(board.posted) == 3


def test_the_auto_fix_setting_changes_the_limit(board, monkeypatch):
    from server.config import get_settings

    monkeypatch.setattr(get_settings(), "AUTO_FIX_MAX_STARTS_PER_ROUND", 1)
    board.listed += [board.issue(n, "factory:low") for n in (2, 1)]
    _poll(board)
    assert board.posted == [1]


def test_an_old_issue_beyond_the_newest_100_is_still_found(board):
    board.listed += [board.issue(n, "factory:low") for n in range(150, 0, -1)]
    _poll(board)
    assert board.posted == [1, 2, 3]


def test_no_intake_round_while_an_auto_fix_round_holds_the_lock(board):
    from server.services.inbox_service import _InboxLock

    board.listed.append(board.issue(1, "factory:low"))
    with _InboxLock(board.path / ".aifactory" / "auto_fix", timeout=0):
        assert _poll(board)["busy"] == 1
    assert board.posted == []
    _poll(board)
    assert board.posted == [1]


def test_from_issue_sees_the_spec_auto_fix_wrote(board):
    from server.routes.from_issue import _find_existing_spec

    _record(board.path, "001-gh7-fix-it")
    assert _find_existing_spec(board.path, 7, "o/r") == "001-gh7-fix-it"
    assert _find_existing_spec(board.path, 7, "o/other") is None
    assert _find_existing_spec(board.path, 70) is None


def test_a_title_that_looks_like_a_marker_is_not_the_issue(board):
    from server.routes.from_issue import _find_existing_spec

    _spec(board.path, "003-gh7-runner-upgrade", 99)
    assert _find_existing_spec(board.path, 7, "o/r") is None


def test_an_imported_card_does_not_stop_intake_until_it_is_built(board):
    _record(board.path, "001-gh7-fix-it", "githubIssue")
    board.listed.append(board.issue(7, "factory:hard"))
    _poll_own(board)
    assert board.posted == [7]


def test_no_planning_for_an_imported_card_that_was_built(board):
    _record(board.path, "001-gh7-fix-it", "githubIssue", built=True)
    board.listed.append(board.issue(7, "factory:hard"))
    _poll_own(board)
    assert board.posted == []


def test_another_repos_issue_of_the_same_number_is_still_routed(board):
    _record(board.path, "001-gh7-fix-it", built=True)
    board.listed.append(board.issue(7, "factory:hard"))
    _poll(board)  # watches o/r0, the spec is o/r's
    assert board.posted == [7]


def test_a_timed_out_post_counts_against_the_limit(board, monkeypatch):
    def timeout(_url, payload, **_kw):
        board.posted.append(payload["issue_number"])
        raise TimeoutError

    monkeypatch.setattr(board.intake, "_post_json", timeout)
    board.listed += [board.issue(n, "factory:low") for n in range(1, 7)]
    _poll(board)
    assert board.posted == [1, 2, 3]


@pytest.mark.asyncio
async def test_a_failed_auto_fix_start_leaves_the_issue_to_intake(board):
    from server.routes.from_issue import _find_existing_spec

    async def fail(**_kwargs):
        raise RuntimeError("no backend")

    ok = board.svc.start_task_execution
    board.svc.start_task_execution = fail
    with pytest.raises(RuntimeError):
        await board.auto.start_auto_fix("p1", 7)
    assert _find_existing_spec(board.path, 7) is None
    board.svc.start_task_execution = ok
    result = await board.auto.start_auto_fix("p1", 7)
    assert _find_existing_spec(board.path, 7) == result["specId"]
    assert len(board.started) == 1


@pytest.mark.asyncio
async def test_a_manual_start_after_a_failed_one_keeps_intakes_build(board):
    _record(board.path, "001-gh7-fix-it")
    req = board.path / ".aifactory/specs/001-gh7-fix-it/requirements.json"
    req.write_text(json.dumps(json.loads(req.read_text()) | {"startFailed": True}))
    _spec_of(board.path, "002-add-a-thing", "o/r")
    for _ in range(2):
        result = await board.auto.start_auto_fix("p1", 7)
        assert result["specId"] == "002-add-a-thing"


@pytest.mark.asyncio
async def test_a_manual_start_ignores_another_repos_spec(board):
    _spec_of(board.path, "001-add-a-thing", "o/other")
    result = await board.auto.start_auto_fix("p1", 7)
    assert result["specId"] != "001-add-a-thing"


@pytest.mark.asyncio
async def test_a_manual_start_prefers_the_built_spec_to_an_imported_card(board):
    _record(board.path, "001-gh7-fix-it", "githubIssue")
    _spec_of(board.path, "002-add-a-thing", "o/r")
    result = await board.auto.start_auto_fix("p1", 7)
    assert result["specId"] == "002-add-a-thing"


def test_no_planning_for_an_issue_already_built(board):
    _record(board.path, "001-gh7-fix-it", built=True)
    board.listed.append(board.issue(7, "factory:hard"))
    _poll_own(board)
    assert board.posted == []


@pytest.mark.asyncio
async def test_a_round_leaves_an_issue_intake_built_after_the_listing(
    board, monkeypatch
):
    monkeypatch.setattr(
        board.auto, "check_new_issues", AsyncMock(return_value=[{"number": 7}])
    )
    _spec(board.path, "001-add-a-thing", 7)
    result = await board.auto.check_new_and_start_all("p1")
    assert board.started == []
    assert result["started"] == []


@pytest.mark.asyncio
async def test_a_manual_start_reuses_intakes_spec(board):
    _spec(board.path, "001-add-a-thing", 7)
    result = await board.auto.start_auto_fix("p1", 7)
    assert result["specId"] == "001-add-a-thing"


@pytest.mark.asyncio
async def test_no_start_while_from_issue_is_taking_the_issue_in(board):
    board.svc.claim_fixer = AsyncMock(return_value=None)
    with pytest.raises(Exception, match="503"):
        await board.auto.start_auto_fix("p1", 7)
    assert board.started == []
    board.svc.claim_fixer.assert_awaited_once_with("p1#issue-7")


@pytest.mark.asyncio
async def test_auto_fix_leaves_tier_labelled_issues_to_a_watching_intake(board):
    board.listed += [
        board.issue(1, "factory:low"),
        board.issue(2, "factory:queued"),
        board.issue(3),
    ]
    assert [i["number"] for i in await board.auto.check_new_issues("p1")] == [1, 3]
    board.intake._watch_state.repos = (_cfg(board.intake, repo="o/other"),)
    assert [i["number"] for i in await board.auto.check_new_issues("p1")] == [1, 3]
    board.intake._watch_state.repos = (_cfg(board.intake),)
    assert [i["number"] for i in await board.auto.check_new_issues("p1")] == [3]


@pytest.mark.parametrize("block", ["issue", "githubIssue"])
def test_another_repos_spec_does_not_strand_a_lost_start(board, block):
    _record(board.path, "001-gh7-fix-it", block, repo="o/other", built=True)
    assert board.intake._build_exists(_cfg(board.intake), 7) is False


def test_a_lost_start_under_a_renamed_repo_is_not_a_build(board):
    _spec_of(board.path, "001-add-a-thing", "o/old-name")
    assert board.intake._build_exists(_cfg(board.intake), 7) is True
    spec = board.path / ".aifactory/specs/001-add-a-thing"
    (spec / "task_logs.json").unlink()
    req = json.loads((spec / "requirements.json").read_text())
    (spec / "requirements.json").write_text(
        json.dumps(req | {"source": "rfc0011-intake"})
    )
    assert board.intake._build_exists(_cfg(board.intake), 7) is False


def test_a_lost_intake_start_of_a_hard_issue_is_still_planned(board):
    d = board.path / ".aifactory/specs/001-add-a-thing"
    d.mkdir(parents=True)
    req = {"source": "rfc0011-intake", "provenance": {"issue_number": 7}}
    (d / "requirements.json").write_text(json.dumps(req))
    board.listed.append(board.issue(7, "factory:hard"))
    _poll_own(board)
    assert board.posted == [7]


def test_a_limit_of_zero_stops_intake(board, monkeypatch):
    from server.config import get_settings

    monkeypatch.setattr(get_settings(), "AUTO_FIX_MAX_STARTS_PER_ROUND", 0)
    board.listed.append(board.issue(1, "factory:low"))
    assert _poll(board)["waiting"] == 1
    assert board.posted == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "name,repo,number",
    [("001-gh7-other", "o/other", 7), ("001-gh7-is-a-title", "o/r", 12)],
)
async def test_a_manual_start_never_takes_another_issues_folder(
    board, name, repo, number
):
    board.intake._watch_state.repos = (_cfg(board.intake, repo="o/other"),)
    _record(board.path, name, repo=repo)
    req = board.path / f".aifactory/specs/{name}/requirements.json"
    data = json.loads(req.read_text())
    data["issue"]["number"] = number
    req.write_text(json.dumps(data))
    result = await board.auto.start_auto_fix("p1", 7)
    assert result["specId"] != name


@pytest.mark.asyncio
async def test_a_spec_without_a_url_is_told_apart_by_its_provenance(board):
    board.intake._watch_state.repos = (_cfg(board.intake, repo="o/other"),)
    _record(board.path, "001-gh7-other", block="githubIssue")
    req = board.path / ".aifactory/specs/001-gh7-other/requirements.json"
    data = json.loads(req.read_text())
    data["githubIssue"]["url"] = ""
    data["provenance"] = {"issue_number": 7, "repo": "o/other"}
    req.write_text(json.dumps(data))
    result = await board.auto.start_auto_fix("p1", 7)
    assert result["specId"] != "001-gh7-other"


@pytest.mark.asyncio
async def test_a_manual_start_after_a_rename_reuses_the_build(board):
    # gitRepo is o/r and nothing watches the URL's name: a rename, not a neighbour.
    _record(board.path, "001-gh7-fix-it", repo="o/old-name", built=True)
    result = await board.auto.start_auto_fix("p1", 7)
    assert result["specId"] == "001-gh7-fix-it"


@pytest.mark.asyncio
async def test_a_failed_start_marks_only_the_spec_it_was_starting(board):
    board.intake._watch_state.repos = (_cfg(board.intake, repo="o/other"),)
    _record(board.path, "001-gh7-other", repo="o/other")
    board.svc.start_task_execution = AsyncMock(side_effect=RuntimeError("boom"))
    with pytest.raises(RuntimeError):
        await board.auto.start_auto_fix("p1", 7)
    marked = {
        p.parent.name: json.loads(p.read_text()).get("startFailed")
        for p in board.path.glob(".aifactory/specs/*/requirements.json")
    }
    other = marked.pop("001-gh7-other")
    assert other is None
    assert list(marked.values()) == [True]


@pytest.mark.asyncio
async def test_a_failed_restart_keeps_an_earlier_start_counted(board):
    _record(board.path, "001-gh7-fix-it")  # e.g. delegated: no build record
    board.svc.start_task_execution = AsyncMock(side_effect=RuntimeError("boom"))
    with pytest.raises(RuntimeError):
        await board.auto.start_auto_fix("p1", 7)
    req = board.path / ".aifactory/specs/001-gh7-fix-it/requirements.json"
    assert "startFailed" not in json.loads(req.read_text())


@pytest.mark.asyncio
async def test_a_failed_event_does_not_mark_a_running_build(board, monkeypatch):
    # Marked, intake would start the running build a second time.
    broken = AsyncMock(side_effect=RuntimeError("socket gone"))
    monkeypatch.setattr("server.websockets.events.broadcast_event", broken)
    with pytest.raises(RuntimeError):
        await board.auto.start_auto_fix("p1", 7)
    [name] = board.started
    req = board.path / f".aifactory/specs/{name}/requirements.json"
    assert "startFailed" not in json.loads(req.read_text())


@pytest.mark.asyncio
async def test_a_failed_delegation_is_left_to_a_person(board, monkeypatch):
    # Its planner may have run: marked, intake would pay for a second one.
    from server.services import auto_fix_service, delegation_runner

    failed = AsyncMock(side_effect=delegation_runner.PlannerFailedError("no plan"))
    monkeypatch.setattr(delegation_runner, "run_delegation", failed)
    monkeypatch.setattr(
        auto_fix_service, "_read_task_metadata", lambda _d: {"enableDelegation": True}
    )
    with pytest.raises(delegation_runner.PlannerFailedError):
        await board.auto.start_auto_fix("p1", 7)
    [req] = board.path.glob(".aifactory/specs/*/requirements.json")
    assert "startFailed" not in json.loads(req.read_text())
    assert failed.await_count == 1
