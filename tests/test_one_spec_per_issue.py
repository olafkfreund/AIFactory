"""#2546: import, from-issue, the intake label and Auto-Fix find one spec per issue."""

# ruff: noqa: F811, ARG005, E501, PLC0415 - fixtures, stub lambdas, case table, lazy import
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT / "apps" / "web-server"))
sys.path.insert(0, str(_ROOT / "apps" / "backend"))

from server.routes import from_issue, github  # noqa: E402
from server.routes.from_issue import FromIssueRequest, create_from_issue  # noqa: E402
from server.services import intake_poller, issue_specs  # noqa: E402

from tests.test_auto_fix_round_limit import board  # noqa: E402, F401
from tests.test_from_issue_route import project  # noqa: E402, F401

URL = "https://github.com/a/x/issues/1"
OTHER = "https://github.com/b/y/issues/1"
START_BUILD = from_issue._start_build  # before the project fixture fakes it


def _spec(root: Path, name: str, requirements: object) -> Path:
    d = root / ".aifactory" / "specs" / name
    d.mkdir(parents=True)
    (d / "requirements.json").write_text(json.dumps(requirements))
    return d


def _imported(root: Path, url: str = URL) -> Path:
    return _spec(
        root,
        "001-gh1-t",
        {
            "title": "edited title",
            "description": "edited body",
            "source": "github",
            "githubIssue": {"number": 1, "url": url},
            "originator": "importer",
            "governed": True,
        },
    )


def _specs(root: Path) -> list[str]:
    return sorted(d.name for d in (root / ".aifactory" / "specs").iterdir())


async def _from_issue(**kwargs):
    payload = {"number": 1, "title": "t", "body": "b", "labels": []}
    return await create_from_issue(
        FromIssueRequest(project_id="p", payload=payload, **kwargs)
    )


async def _import(monkeypatch, root: Path, url: str = URL) -> dict:
    issue = {"number": 1, "title": "t", "body": "b", "labels": [], "url": url}
    monkeypatch.setattr(github, "_resolve_project_path", lambda _p: root)
    monkeypatch.setattr(
        github,
        "run_gh_command",
        lambda *a, **k: {"success": True, "output": json.dumps(issue)},
    )
    result = await github.import_github_issues(
        "p", github.ImportIssuesRequest(issueNumbers=[1])
    )
    [item] = result["data"]["issues"]
    return item


@pytest.mark.parametrize(
    "requirements",
    [
        {"provenance": {"issue_number": 1}},  # from-issue and intake
        {"metadata": {"githubIssueNumber": 1}},  # POST /tasks
        {"issue": {"number": 1}},  # Auto-Fix
        {"issue": {"number": "1"}, "provenance": "bad"},
    ],
)
async def test_import_and_from_issue_find_every_record(
    project, monkeypatch, requirements
):
    root, started = project
    _spec(root, "001-t", requirements)
    assert (await _import(monkeypatch, root))["skipped"] is True
    assert (await _from_issue())["spec_id"] == "001-t"
    assert _specs(root) == ["001-t"]
    assert not started


async def test_from_issue_builds_an_unstarted_imported_card_in_place(
    project, monkeypatch
):
    root, started = project
    card = _imported(root)
    # No job row; only this call is faked, as _start_build already is.
    service = SimpleNamespace(prior_build=AsyncMock(return_value=None))
    monkeypatch.setattr(
        "server.services.agent_service.get_agent_service", lambda: service
    )
    out = await _from_issue()
    assert out["spec_id"] == started["spec_id"] == "001-gh1-t"
    assert _specs(root) == ["001-gh1-t"]
    stored = json.loads((card / "requirements.json").read_text())
    assert stored["title"] == "edited title" and stored["governed"] is True
    assert stored["description"] == "edited body"
    assert stored["originator"] == "importer"
    # The request's payload has no URL: the card's one is not blanked.
    assert stored["githubIssue"]["url"] == URL
    assert stored["provenance"]["issue_number"] == 1
    assert (card / "spec.md").exists() and (card / "task_metadata.json").exists()
    started.clear()
    assert (await _from_issue())["deduplicated"] is True
    assert not started


async def test_from_issue_leaves_a_built_imported_card_alone(project):
    root, started = project
    (_imported(root) / "task_logs.json").write_text("{}")
    assert (await _from_issue())["deduplicated"] is True
    assert _specs(root) == ["001-gh1-t"] and not started


def _agent(monkeypatch, prior):
    """The real _start_build over an agent service whose job row says ``prior``."""
    service = SimpleNamespace(
        prior_build=AsyncMock(return_value=prior), start_task_execution=AsyncMock()
    )
    monkeypatch.setattr(
        "server.services.agent_service.get_agent_service", lambda: service
    )
    monkeypatch.setattr("server.websockets.events.emit_task_status", AsyncMock())
    monkeypatch.setattr(from_issue, "_start_build", START_BUILD)
    return service


async def test_a_card_with_an_ended_job_is_not_started_again(project, monkeypatch):
    root, _ = project
    card = _imported(root)
    service = _agent(monkeypatch, "ended")
    with pytest.raises(HTTPException) as refused:
        await _from_issue()
    assert refused.value.status_code == 409
    service.start_task_execution.assert_not_called()
    assert not (card / "task_metadata.json").exists()


async def test_a_card_with_a_live_job_is_not_rewritten(project, monkeypatch):
    root, _ = project
    card = _imported(root)
    before = (card / "requirements.json").read_text()
    service = _agent(monkeypatch, "live")
    assert (await _from_issue())["deduplicated"] is True
    service.start_task_execution.assert_not_called()
    assert (card / "requirements.json").read_text() == before
    assert not (card / "task_metadata.json").exists()


@pytest.mark.parametrize("review", [True, False])
async def test_a_card_that_asks_for_plan_review_is_not_forced(
    project, monkeypatch, review
):
    root, _ = project
    card = _imported(root)
    (card / "task_metadata.json").write_text(
        json.dumps({"requireReviewBeforeCoding": review, "model": "users-model"})
    )
    service = _agent(monkeypatch, None)
    await _from_issue()
    assert service.start_task_execution.call_args.kwargs["force"] is not review
    # The label's tier sets the model.
    stored = json.loads((card / "task_metadata.json").read_text())
    assert stored["model"] != "users-model"


def test_the_intake_label_sends_an_unstarted_card_only(tmp_path, monkeypatch):
    monkeypatch.setattr(from_issue, "_resolve_project_path", lambda _p: tmp_path)
    monkeypatch.setattr(from_issue, "_check_declared_repo", lambda *_: "a/x")
    monkeypatch.setattr(intake_poller, "_declared_ref", lambda _c: "a/x")
    cfg = SimpleNamespace(project_id="p", repo="a/x")
    card = _imported(tmp_path)
    assert intake_poller._build_exists(cfg, 1) is False
    (card / "task_logs.json").write_text("{}")
    assert intake_poller._build_exists(cfg, 1) is True


@pytest.mark.parametrize(
    ("record", "exists"),
    [
        ({"source": "github", "githubIssue": {"number": 1, "url": OTHER}}, False),
        ({"issue": {"number": 1, "url": OTHER}}, False),
        # Renamed repository: from-issue's own record still counts (#2496).
        ({"provenance": {"issue_number": 1, "repo": "a/old"}}, True),
    ],
)
def test_the_intake_fallback_ignores_other_repos_cards(
    tmp_path, monkeypatch, record, exists
):
    monkeypatch.setattr(from_issue, "_resolve_project_path", lambda _p: tmp_path)
    monkeypatch.setattr(from_issue, "_check_declared_repo", lambda *_: "a/x")
    monkeypatch.setattr(intake_poller, "_declared_ref", lambda _c: "a/x")
    _spec(tmp_path, "001-t", record)
    cfg = SimpleNamespace(project_id="p", repo="a/x")
    assert intake_poller._build_exists(cfg, 1) is exists


async def test_import_does_not_count_another_repositorys_spec(project, monkeypatch):
    root, _ = project
    _spec(root, "001-t", {"issue": {"number": 1, "url": OTHER}})
    assert not (await _import(monkeypatch, root)).get("skipped")
    assert len(_specs(root)) == 2


@pytest.mark.parametrize(
    "built", ["002-t", "001-gh1-t"], ids=["from-issue-built", "card-built"]
)
async def test_manual_start_takes_the_built_spec_of_a_pair(board, tmp_path, built):
    service, _, _ = board
    _imported(tmp_path, "u")  # the board's issue URL
    _spec(tmp_path, "002-t", {"provenance": {"issue_number": 1}})
    (tmp_path / ".aifactory" / "specs" / built / "task_logs.json").write_text("{}")
    assert (await service.start_auto_fix("p1", 1))["specId"] == built


async def test_manual_start_prefers_the_built_spec_without_a_marker(board, tmp_path):
    service, _, _ = board
    _spec(tmp_path, "001-t", {"metadata": {"githubIssueNumber": 1}})
    built = _spec(tmp_path, "002-t", {"provenance": {"issue_number": 1}})
    (built / "task_logs.json").write_text("{}")
    assert (await service.start_auto_fix("p1", 1))["specId"] == "002-t"


@pytest.mark.parametrize(
    ("record", "asked", "same"),
    [
        ({"provenance": {"issue_number": 1, "repo": "b/y"}}, "a/x", False),
        ({"provenance": {"issue_number": 1, "repo": "gitlab:a/x"}}, "a/x", False),
        ({"issue": {"number": 1, "url": "https://github.com/b/y/issues/1"}}, "a/x", False),
        ({"issue": {"number": 1, "url": URL}}, "a/x", True),
        ({"issue": {"number": 1, "url": "https://api.github.com/repos/a/x/issues/1"}}, URL, True),
        ({"provenance": {"issue_number": 1, "repo": "a/x"}}, URL, True),
        ({"issue": {"number": 1, "url": "https://gitlab.com/a/x/-/issues/1"}}, URL, False),
        ({"githubIssue": {"number": 1, "repo": "b/y"}}, "a/x", False),
        ({"issue": {"number": 1, "url": URL}}, "gitlab:a/x", False),
        ({"issue": {"number": 1, "url": "https://git.example.com/api/v3/repos/a/x/issues/1"}}, "https://git.example.com/a/x/issues/1", True),
        ({"issue": {"number": 1, "url": "https://dev.azure.com/o/p/_workitems/edit/1"}}, "azure_devops:o/p/r", True),
    ],
)  # fmt: skip
def test_another_repository_or_provider_is_not_a_match(tmp_path, record, asked, same):
    _spec(tmp_path, "001-t", record)
    assert (from_issue._find_existing_spec(tmp_path, 1, asked) is not None) is same


def test_a_bad_file_hides_no_issue(tmp_path):
    (_spec(tmp_path, "001-gh1-t", {}) / "requirements.json").write_text("{")
    _spec(tmp_path, "002-t", [1])
    _spec(tmp_path, "003-t", {"provenance": {"issue_number": True}})
    _spec(tmp_path, "004-t", {"issue": {"number": "9" * 5000}})  # int() refuses
    assert from_issue._find_existing_spec(tmp_path, 1) == "001-gh1-t"


async def test_auto_fix_round_does_not_count_another_repositorys_spec(board, tmp_path):
    service, started, _ = board
    _spec(tmp_path, "001-t", {"provenance": {"issue_number": 1, "repo": "b/y"}})
    await service.check_new_and_start_all("p1")
    assert "gh1" in started


async def test_a_marker_folder_of_another_repository_is_not_reused(
    board, tmp_path, monkeypatch
):
    service, _, _ = board
    # #2541: only a repo intake watches is told apart from a renamed one.
    monkeypatch.setattr(service, "_listed_repo", lambda *_: "a/x")
    monkeypatch.setattr(intake_poller, "watched_repos", lambda _p: ["b/y"])
    _imported(tmp_path, OTHER)
    assert (await service.start_auto_fix("p1", 1))["specId"] != "001-gh1-t"
    assert 1 not in [i["number"] for i in await service.check_new_issues("p1")]


@pytest.mark.asyncio
async def test_auto_fix_round_and_manual_start_use_the_same_lookup(
    board,
    tmp_path,
):
    service, started, _ = board
    _spec(tmp_path, "001-t", {"provenance": {"issue_number": 1}})
    await service.check_new_and_start_all("p1")
    assert started == ["gh2", "gh3", "gh4"]
    assert (await service.start_auto_fix("p1", 1))["specId"] == "001-t"
    assert not [n for n in _specs(tmp_path) if "-gh1-" in n]


@pytest.mark.asyncio
async def test_manual_start_reads_a_bare_listed_repo_as_the_projects_provider(
    board, tmp_path
):
    from server.project_registry import load_projects

    service, _, _ = board
    load_projects()["p1"]["settings"].update(gitProvider="gitlab", gitRepo="g/p")
    _spec(tmp_path, "001-t", {"provenance": {"issue_number": 1, "repo": "gitlab:g/p"}})
    assert (await service.start_auto_fix("p1", 1))["specId"] == "001-t"


@pytest.mark.parametrize(
    "address",
    [
        "https://github.com/a/x",
        "https://github.com/a/x.git",
        "git@github.com:a/x.git",
    ],
)
async def test_a_listed_repo_given_as_an_address_is_one_repository(
    board, tmp_path, address
):
    from server.project_registry import load_projects

    service, _, _ = board
    load_projects()["p1"]["settings"]["gitRepo"] = address
    _spec(tmp_path, "001-t", {"provenance": {"issue_number": 1, "repo": "b/y"}})
    own = {"provenance": {"issue_number": 2, "repo": "a/x"}}
    _spec(tmp_path, "002-t", own)
    assert (await service.start_auto_fix("p1", 2))["specId"] == "002-t"
    assert (await service.start_auto_fix("p1", 1))["specId"] != "001-t"


async def test_a_listed_gitlab_address_keeps_its_provider(board, tmp_path):
    from server.project_registry import load_projects

    service, _, _ = board
    load_projects()["p1"]["settings"].update(
        gitProvider="gitlab", gitRepo="https://gitlab.com/g/p.git"
    )
    _spec(tmp_path, "001-t", {"provenance": {"issue_number": 1, "repo": "gitlab:g/p"}})
    assert (await service.start_auto_fix("p1", 1))["specId"] == "001-t"


@pytest.mark.parametrize(
    "repo", ["https://github.com/a/x", "gitlab:https://gitlab.com/a/x"]
)
async def test_a_hard_issue_of_a_repo_address_ignores_another_repos_spec(
    project, monkeypatch, repo
):
    root, _ = project
    sent = []
    _spec(root, "001-t", {"provenance": {"issue_number": 1, "repo": "b/y"}})
    monkeypatch.setattr(from_issue, "_resolve_project_path", lambda _p: root)
    monkeypatch.setattr(intake_poller, "_post_json", lambda *a, **k: sent.append(a))
    monkeypatch.setenv("PFACTORY_INGEST_URL", "http://pfactory.invalid")
    cfg = intake_poller.RepoConfig(repo=repo, project_id="p", provider="github")
    issue = SimpleNamespace(number=1, title="t", body="b", labels=[])
    intake_poller._route_hard(cfg, issue, intake_poller.Tier.HARD)
    assert sent


@pytest.mark.parametrize(
    "url, asked, same",
    [
        ("https://gitlab.com/org/team/repo/-/issues/1", "gitlab:team/repo", False),
        ("https://github.com/org/a/x/issues/1", "a/x", False),
        ("https://gitlab.com/org/team/repo/-/issues/1", "gitlab:org/team/repo", True),
        ("https://git.corp/sub/team/repo/-/issues/1", "gitlab:team/repo", True),
    ],
)
def test_only_a_self_hosted_url_may_carry_a_subpath(tmp_path, url, asked, same):
    _spec(tmp_path, "001-t", {"githubIssue": {"number": 1, "url": url}})
    assert (from_issue._find_existing_spec(tmp_path, 1, asked) is not None) is same


def test_the_github_prefix_names_the_same_repository(tmp_path):
    _spec(tmp_path, "001-t", {"githubIssue": {"number": 1, "repo": "github:a/x"}})
    assert from_issue._find_existing_spec(tmp_path, 1, "a/x") == "001-t"


def test_a_digit_string_is_intakes_own_record(tmp_path):
    record = {"issue_number": "1", "repo": "old/name"}
    _spec(tmp_path, "001-gh1-t", {"provenance": record})
    assert from_issue._find_existing_spec(tmp_path, 1, intake_only=True)
    assert not from_issue._spec_is_of_another(
        tmp_path / ".aifactory" / "specs" / "001-gh1-t", 1, "new/name", []
    )


def _listed_at(provider, url: str) -> None:
    issue = SimpleNamespace(
        number=1, title="x", body="b", state="open", labels=[], url=url
    )
    provider.fetch_issues = AsyncMock(return_value=[issue])
    provider.fetch_issue = AsyncMock(return_value=issue)


@pytest.mark.parametrize("repo, listed_again", [("a/x", False), ("b/y", True)])
async def test_auto_fix_round_matches_an_issue_url(board, tmp_path, repo, listed_again):
    service, _, provider = board
    _listed_at(provider, URL)
    _spec(tmp_path, "001-t", {"provenance": {"issue_number": 1, "repo": repo}})
    assert bool(await service.check_new_issues("p1")) is listed_again


async def test_without_a_listed_repo_a_watched_repos_marker_is_not_reused(
    board, tmp_path, monkeypatch
):
    service, _, provider = board
    _listed_at(provider, URL)
    monkeypatch.setattr(service, "_listed_repo", lambda *_: "")
    monkeypatch.setattr(intake_poller, "watched_repos", lambda _p: ["b/y"])
    _imported(tmp_path, OTHER)
    assert await service.check_new_issues("p1")
    assert (await service.start_auto_fix("p1", 1))["specId"] != "001-gh1-t"


async def test_without_a_listed_repo_a_renamed_repos_marker_is_reused(
    board, tmp_path, monkeypatch
):
    service, _, provider = board
    _listed_at(provider, URL)
    monkeypatch.setattr(service, "_listed_repo", lambda *_: "")
    monkeypatch.setattr(intake_poller, "watched_repos", lambda _p: ["a/x"])
    _imported(tmp_path, "https://github.com/a/old/issues/1")
    assert not await service.check_new_issues("p1")
    assert (await service.start_auto_fix("p1", 1))["specId"] == "001-gh1-t"


@pytest.mark.parametrize(
    "value, form",
    [
        ("Org/Repo.git", ("github", "org/repo")),
        ("github:org/repo", ("github", "org/repo")),
        ("gitlab:g/sub/p", ("gitlab", "g/sub/p")),
        ("github.com/org/repo", ("github", "org/repo")),
        ("https://github.com/org/repo/", ("github", "org/repo")),
        ("gitlab:https://gitlab.com/g/p.git", ("gitlab", "g/p")),
        ("git@gitlab.com:g/sub/p.git", ("gitlab", "g/sub/p")),
        ("ssh://git@github.com/org/repo.git", ("github", "org/repo")),
        ("https://github.com/org/repo/issues/1#issuecomment-2", ("github", "org/repo")),
        ("https://gitlab.com/g/sub/p/-/issues/1?tab=x", ("gitlab", "g/sub/p")),
        ("https://api.github.com/repos/org/repo/issues/1", ("github", "org/repo")),
        ("https://ghe.corp/api/v3/repos/org/repo/issues/1", ("", "org/repo")),
        ("https://git.corp/sub/g/p", ("", "sub/g/p")),
        ("gitlab:https://git.corp/g/p", ("gitlab", "g/p")),
        ("https://dev.azure.com/o/proj/_git/r", ("azure_devops", "o/proj/r")),
        ("git@ssh.dev.azure.com:v3/o/proj/r", ("azure_devops", "o/proj/r")),
        ("https://dev.azure.com/o/proj/_workitems/edit/5", ("", "")),
        ("https://git.corp/api/v4/projects/7/issues/1", ("", "")),
    ],
)
def test_every_form_of_a_repository_has_one_comparable_form(value, form):
    provider, _, path = issue_specs.repo_form(value)
    assert (provider, path) == form


def test_an_own_base_url_subpath_is_dropped():
    base = issue_specs.repo_id("https://git.corp/sub")
    assert issue_specs.repo_id("gitlab:https://git.corp/sub/g/p", base)[1] == "g/p"


@pytest.mark.parametrize(
    "stored, asked, same",
    [
        ("gitlab:org/team/repo", "gitlab:team/repo", False),
        ("gitlab:org/team/repo", "gitlab:repo", True),
        ("https://github.com/b/y", "a/x", False),
        ("https://github.com/b/y/issues/1#issuecomment-2", "a/x", False),
        ("gitlab:https://gitlab.com/g/p", "gitlab:a/x", False),
        ("https://gitlab.com/g/p", "gitlab:g/p", True),
        ("https://gitlab.com/g/p", "g/p", False),
        ("https://one.corp/g/p", "https://two.corp/g/p", False),
    ],
)
def test_a_stored_repository_matches_only_itself(tmp_path, stored, asked, same):
    record = {"issue_number": 1, "repo": stored}
    _spec(tmp_path, "001-t", {"provenance": record})
    assert (from_issue._find_existing_spec(tmp_path, 1, asked) is not None) is same


@pytest.mark.parametrize(
    "stored, sent_to_planning", [("gitlab:g/p", False), ("g/p", True)]
)
def test_a_hard_issue_of_a_gitlab_address_keeps_its_provider(
    project, monkeypatch, stored, sent_to_planning
):
    root, _ = project
    sent = []
    _spec(root, "001-t", {"provenance": {"issue_number": 1, "repo": stored}})
    (root / ".aifactory" / "specs" / "001-t" / "task_logs.json").write_text("{}")
    monkeypatch.setattr(from_issue, "_resolve_project_path", lambda _p: root)
    monkeypatch.setattr(intake_poller, "_post_json", lambda *a, **k: sent.append(a))
    monkeypatch.setenv("PFACTORY_INGEST_URL", "http://pfactory.invalid")
    cfg = intake_poller.RepoConfig(
        repo="https://gitlab.com/g/p", project_id="p", provider="gitlab"
    )
    issue = SimpleNamespace(number=1, title="t", body="b", labels=[])
    intake_poller._route_hard(cfg, issue, intake_poller.Tier.HARD)
    assert bool(sent) is sent_to_planning
    request = FromIssueRequest(
        project_id="p", issue_number=1, repo=cfg.repo, provider=cfg.provider
    )
    assert from_issue._declared_repo(request) == f"gitlab:{cfg.repo}"


@pytest.mark.parametrize(
    "stored",
    ["https://github.com/b/y", "https://github.com/b/y/issues/1#issuecomment-2"],
)
def test_a_stored_address_that_is_no_page_excludes_another_repo(tmp_path, stored):
    _spec(tmp_path, "001-t", {"githubIssue": {"number": 1, "repo": stored}})
    assert from_issue._find_existing_spec(tmp_path, 1, URL) is None


def test_a_prefixed_address_in_git_repo_is_listed_by_its_path():
    from server.services.auto_fix_service import _listed_repo

    settings = {"gitRepo": "gitlab:https://gitlab.com/G/p.git"}
    assert _listed_repo(settings, "") == "G/p"
