"""A paused task is not merged, pushed or given a pull request (#2385)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import httpx
import pytest
import server.routes.pr as pr_route
import server.services.completion_orchestration as orch
import server.services.gh as gh_service
import server.services.pr_endgame as pe
from fastapi import FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from runners.github.providers.azure_devops_provider import AzureDevOpsProvider
from runners.github.providers.gitlab_provider import GitLabProvider
from server.routes import github
from server.services import merger
from test_merge_paused_guard import SPEC, TASK_ID, _git, _init, _pause, _task
from test_qa_gate import _BACKEND, _LOG, _write_gate_files

REAL_RUN = subprocess.run
BRANCH = f"aifactory/{SPEC}"
PR_URL = "https://github.com/owner/repo/pull/7"


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    return _init(tmp_path / "repo")


def _damage(spec_dir: Path, state: str) -> None:
    _pause(spec_dir, "needs_input")
    if state == "unreadable":
        (spec_dir / "task_control.json").write_text("{nope")


def _client(router: Any, prefix: str) -> TestClient:
    app = FastAPI()
    app.include_router(router, prefix=prefix)
    for route in app.routes:
        if isinstance(route, APIRoute):
            for dep in route.dependant.dependencies:
                assert dep.call is not None
                app.dependency_overrides[dep.call] = lambda: {}
    return TestClient(app)


def _fake_gh(
    monkeypatch,
    on=lambda _argv: None,
    head: str | None = BRANCH,
    fork: str = "owner",
    fail: tuple[str, ...] = (),
) -> list[Any]:
    calls: list[list[str]] = []

    def run(argv, *a, **k):
        argv = list(argv)
        calls.append(argv)
        on(argv)
        if argv[0] != "gh":
            return REAL_RUN(argv, *a, **k)
        out = {"list": "[]", "create": PR_URL}.get(argv[2], "")
        if argv[2] == "view":
            if head is None:
                return subprocess.CompletedProcess(argv, 1, "", "no such pr")
            out = json.dumps(
                {
                    "headRefName": head,
                    "headRepository": {"name": "repo"},
                    "headRepositoryOwner": {"login": fork},
                    "url": PR_URL,
                    "mergeStateStatus": "DIRTY",
                }
            )
        if argv[2] in fail:
            return subprocess.CompletedProcess(argv, 1, "", "not mergeable")
        return subprocess.CompletedProcess(argv, 0, out, "")

    monkeypatch.setattr(subprocess, "run", run)
    return calls


def _gh(calls: list[Any], verb: str) -> list[Any]:
    return [c for c in calls if c[:3] == ["gh", "pr", verb]]


def _pushes(calls: list[Any]) -> list[Any]:
    return [c for c in calls if c[0] == "git" and "push" in c]


def _on_env(monkeypatch, module: Any, action: Any) -> None:
    """Run *action* while credentials are prepared."""
    real = module.project_github_env

    @contextlib.contextmanager
    def env(path, base):
        with real(path, base) as out:
            action()
            yield out

    monkeypatch.setattr(module, "project_github_env", env)


def _origin(repo: Path, tmp_path: Path) -> None:
    bare = tmp_path / "origin.git"
    _git(tmp_path, "init", "-q", "--bare", str(bare))
    _git(repo, "remote", "add", "origin", str(bare))
    _git(repo, "push", "-q", "origin", "main")


# -- automatic merge ----------------------------------------------------------


def _watch(tmp_path: Path, spec: Path, **kw: Any) -> dict[str, Any]:
    out: dict[str, Any] = asyncio.run(
        pe.watch_and_finish(
            owner="o",
            repo="r",
            pr=1,
            auto_merge=True,
            spec_dir=spec,
            worktree=str(tmp_path),
            poll_interval=0,
            max_minutes=1,
            **kw,
        )
    )
    return out


def _spec(tmp_path: Path) -> Path:
    spec = tmp_path / ".aifactory/specs" / SPEC
    spec.mkdir(parents=True)
    return spec


def _approved() -> pe.ReviewState:
    return pe.ReviewState("approved")


@pytest.fixture
def quick(monkeypatch):
    """A few polls instead of the real 20 minutes."""
    ticks = iter(range(0, 10**6, 10))
    # only this module's clock: asyncio reads time.monotonic too
    monkeypatch.setattr(pe, "time", SimpleNamespace(monotonic=lambda: next(ticks)))


@pytest.mark.parametrize("state", ["paused", "unreadable"])
@pytest.mark.parametrize("when", ["before", "during_review", "credentials"])
@pytest.mark.usefixtures("quick")
def test_endgame_does_not_merge(tmp_path, monkeypatch, state, when):
    spec = _spec(tmp_path)
    calls = _fake_gh(monkeypatch)
    if when == "before":
        _damage(spec, state)
    if when == "credentials":
        _on_env(monkeypatch, pe, lambda: _damage(spec, state))

    def review():
        if when == "during_review":
            _damage(spec, state)
        return pe.ReviewState("approved")

    out = _watch(tmp_path, spec, review_fn=review)
    assert not _gh(calls, "merge")
    assert out["reason"] == "paused_timeout"


def test_endgame_merges_after_the_pause_is_lifted(tmp_path, monkeypatch):
    spec = _spec(tmp_path)
    paused_at_merge: list[bool] = []

    def on(argv):
        if argv[:3] == ["gh", "pr", "merge"]:
            paused_at_merge.append((spec / "task_control.json").exists())

    calls = _fake_gh(monkeypatch, on)
    _pause(spec, "needs_input")
    real_sleep = asyncio.sleep
    polls: list[int] = []

    async def sleep(_seconds):
        polls.append(1)
        if len(polls) == 3:
            (spec / "task_control.json").unlink()
        await real_sleep(0)

    monkeypatch.setattr(pe.asyncio, "sleep", sleep)
    out = _watch(tmp_path, spec, review_fn=_approved)
    assert out["merged"] is True
    assert len(_gh(calls, "merge")) == 1
    assert len(polls) >= 3
    assert paused_at_merge == [False]


@pytest.mark.parametrize(("after", "merges"), [("merge", 0), ("update-branch", 1)])
@pytest.mark.usefixtures("quick")
def test_endgame_pause_between_merge_commands(tmp_path, monkeypatch, after, merges):
    """Update-branch and the retry are checked one by one."""
    spec = _spec(tmp_path)

    def on(argv):
        if argv[:3] == ["gh", "pr", after]:
            _pause(spec, "needs_input")

    calls = _fake_gh(monkeypatch, on, fail=("merge",))
    _watch(tmp_path, spec, review_fn=_approved)
    assert len(_gh(calls, "merge")) == 1
    assert len(_gh(calls, "update-branch")) == merges


@pytest.mark.usefixtures("quick")
def test_endgame_conflict_push_is_refused(tmp_path, monkeypatch):
    spec = _spec(tmp_path)
    calls = _fake_gh(monkeypatch)
    monkeypatch.setattr(pe, "merge_pr", lambda *_a, **_k: False)
    resolved: list[bool] = []

    def resolve(*_a, **_k):
        resolved.append(True)
        _pause(spec, "plan_review")
        return type("R", (), {"resolved": True, "reason": None})()

    monkeypatch.setattr(pe, "resolve_pr_conflicts", resolve)
    _watch(tmp_path, spec, review_fn=_approved, conflict_fixer=lambda *_a: True)
    assert resolved
    assert not _pushes(calls)


@pytest.mark.parametrize("state", ["paused", "unreadable"])
def test_endgame_opens_no_pr(tmp_path, monkeypatch, caplog, state):
    caplog.set_level("INFO")
    spec = _spec(tmp_path)
    calls = _fake_gh(monkeypatch)
    monkeypatch.setattr(pe, "_pr_title_body", lambda *_a: ("t", "b"))
    _damage(spec, state)
    out = asyncio.run(
        pe.run_pr_endgame(
            spec_dir=spec,
            spec_id=SPEC,
            worktree=tmp_path,
            branch=BRANCH,
            base="main",
            repo="owner/repo",
            background=False,
            trusted=None,
        )
    )
    assert out == {"ok": False, "reason": "paused"}
    assert "no PR" in caplog.text
    assert not _gh(calls, "create")
    assert not _pushes(calls)


def test_adopted_pr_is_not_marked_ready(tmp_path, monkeypatch):
    _pause(tmp_path, "needs_input")
    calls = _fake_gh(monkeypatch)
    monkeypatch.setattr(pe, "_pr_head", lambda *_a: "h1")
    monkeypatch.setattr(pe, "_POLL_INTERVAL_SECONDS", 1)
    monkeypatch.setattr(pe, "_MAX_POLL_MINUTES", 0)
    out = asyncio.run(
        pe._finish_adopted_pr(
            7,
            lambda _h: True,
            head=AsyncMock(return_value="h1"),
            ready=lambda head: pe._github_ready(
                tmp_path, ("o", "r"), 7, head, pe._default_runner
            ),
            label=AsyncMock(),
        )
    )
    assert out["ready"] is False
    assert not _gh(calls, "ready")


def _complete(tmp_path: Path, spec: Path, endgame: AsyncMock) -> None:
    # #2515: the watcher's fixer only runs in the task's worktree.
    tree = tmp_path / ".aifactory/worktrees/tasks" / SPEC
    if not tree.exists():
        _init(tree)
        _git(tree, "checkout", "-qb", BRANCH)
    ctx = {"worktree": tree, "branch": BRANCH, "base": "main", "repo": "o/r"}
    with (
        patch("server.services.completion.emit_terminal_completion"),
        patch(
            "pfactory.tfactory_client.maybe_auto_handoff_tfactory",
            new=AsyncMock(return_value={"sent": False}),
        ),
        patch.object(orch, "handoff_contract", return_value=None),
        patch.object(orch, "_build_wrote_nothing", return_value=False),
        patch.object(pe, "is_auto_pr_enabled", return_value=True),
        patch.object(pe, "gather_pr_context", return_value=ctx),
        patch("server.services.merger._ref_sha", return_value="h1"),
        patch.object(pe, "resolve_pr_reviewer", return_value="aifactory"),
        patch.object(pe, "run_pr_endgame", endgame),
        patch("server.services.merger.process_one", return_value={"action": "skipped"}),
    ):
        asyncio.run(
            orch.run_terminal_completion(
                spec_dir=spec,
                project_path=tmp_path,
                spec_id=SPEC,
                task_id=f"proj:{SPEC}",
                backend_path=_BACKEND,
                is_terminal=True,
                is_completed=True,
                terminal_status="completed",
                logger=_LOG,
            )
        )


def test_a_paused_endgame_runs_again_after_resume(tmp_path):
    spec = _spec(tmp_path)
    _write_gate_files(spec, head_sha="h1")
    endgame = AsyncMock(return_value={"ok": False, "reason": "paused"})
    _complete(tmp_path, spec, endgame)
    assert not (spec / ".pr_endgame_done").exists()
    _complete(tmp_path, spec, endgame)
    assert endgame.await_count == 2


@pytest.mark.parametrize("state", ["paused", "unreadable"])
@pytest.mark.parametrize("lifted", ["later", "before_the_result"])
def test_fix_push_held_by_a_pause(tmp_path, monkeypatch, state, lifted):
    """The last fix cycle: not used up, not fix_failed, pushed after resume."""
    spec = _spec(tmp_path)
    _write_gate_files(spec, head_sha="h1")
    endgame = AsyncMock(return_value={"ok": True, "pr": 1})
    _complete(tmp_path, spec, endgame)
    assert endgame.await_args is not None
    fix_fn = endgame.await_args.kwargs["fix_fn"]
    order: list[str] = []
    control = spec / "task_control.json"

    def on(argv: list[str]) -> None:
        if "push" in argv or argv[:3] == ["gh", "pr", "merge"]:
            assert not control.exists(), argv
            order.append("push" if "push" in argv else "merge")

    _fake_gh(monkeypatch, on)
    faked = subprocess.run

    def run(argv, *a, **k):
        if "push" in argv:
            on(list(argv))
            return subprocess.CompletedProcess(argv, 0, "", "")
        return faked(argv, *a, **k)

    monkeypatch.setattr(subprocess, "run", run)

    def fix(findings):
        try:
            return fix_fn(findings)
        finally:
            if lifted == "before_the_result":
                control.unlink(missing_ok=True)

    real_sleep = asyncio.sleep
    polls: list[int] = []

    async def sleep(_seconds):
        polls.append(1)
        if len(polls) == 4:
            control.unlink(missing_ok=True)
        await real_sleep(0)

    monkeypatch.setattr(pe.asyncio, "sleep", sleep)

    verdicts = iter(["changes_requested"])

    def review():  # a fresh review approves the unfixed head during the pause
        return pe.ReviewState(next(verdicts, "approved"))

    fixer = AsyncMock(side_effect=lambda *_a, **_k: _damage(spec, state))
    with patch("qa.correction.apply_correction", new=fixer):
        out = _watch(tmp_path, spec, fix_fn=fix, review_fn=review, max_fix_cycles=1)
    assert out["merged"] is True, out
    assert order == ["push", "merge"]
    assert fixer.await_count == 1


def test_merger_opens_no_pr(repo, tmp_path, monkeypatch):
    spec = _task(repo)
    _origin(repo, tmp_path)
    monkeypatch.setenv("AIFACTORY_AUTO_PR", "true")
    monkeypatch.setattr(merger.gate, "check", lambda *_a: None)

    paused: list[bool] = []

    def on(argv):
        if argv[0] == "git" and "push" in argv and not paused:
            paused.append(True)
            _pause(spec, "needs_input")

    calls = _fake_gh(monkeypatch, on)
    result = merger.process_one("p", repo, spec)
    assert result["reason"].startswith("paused:")
    assert not _gh(calls, "create")
    (spec / "task_control.json").unlink()
    assert merger.process_one("p", repo, spec)["action"] == "opened"


def test_merger_skips_an_unreadable_task(repo, monkeypatch, caplog):
    spec = _task(repo)
    _damage(spec, "unreadable")
    calls = _fake_gh(monkeypatch)
    result = merger.process_one("p", repo, spec)
    assert result["reason"] == "paused:unreadable"
    assert "skipped" in caplog.text
    monkeypatch.setattr(merger, "load_projects", lambda: {"p": {"path": str(repo)}})
    monkeypatch.setattr(merger, "resolve_project_path", lambda _p: repo)
    report = merger.sweep(dry_run=False)
    assert [r["reason"] for r in report["results"]] == ["paused:unreadable"]
    assert not _pushes(calls)


# -- create-pr ----------------------------------------------------------------


@pytest.mark.parametrize("state", ["paused", "unreadable"])
@pytest.mark.parametrize(
    ("when", "pushed"),
    [
        ("fetch", False),
        ("push_credentials", False),
        ("lfs_upload", False),
        ("push", True),
        ("create_credentials", True),
        ("provider_construction", True),
    ],
)
def test_create_pr_late_pause(repo, tmp_path, monkeypatch, when, pushed, state):  # noqa: PLR0913 - parametrized
    spec = _task(repo)
    _origin(repo, tmp_path)
    monkeypatch.setattr(pr_route, "load_projects", lambda: {"p": {"path": str(repo)}})
    monkeypatch.setattr(pr_route.qa_gate, "check", lambda *_a: None)
    monkeypatch.setattr(github, "_use_provider_api", lambda _p: False)
    posts: list[str] = []

    def on(argv):
        if argv[0] == "git" and when in argv:
            _damage(spec, state)

    calls = _fake_gh(monkeypatch, on)
    if when == "push_credentials":
        _on_env(monkeypatch, pr_route, lambda: _damage(spec, state))
    if when == "lfs_upload":

        def upload(run, _ref):
            run(["git", "version"], 5)
            _damage(spec, state)
            run(["git", "lfs", "push"], 5)

        monkeypatch.setattr(pr_route, "lfs_upload", upload)
    if when == "create_credentials":

        def late():
            if _pushes(calls):
                _damage(spec, state)

        _on_env(monkeypatch, gh_service, late)
    if when == "provider_construction":
        _provider(monkeypatch, "gitlab", methods=posts)
        build = github._get_project_provider

        def construct(*a, **k):
            if _pushes(calls):
                _damage(spec, state)
            return build(*a, **k)

        monkeypatch.setattr(github, "_get_project_provider", construct)
    response = _client(pr_route.router, "/api/tasks").post(
        f"/api/tasks/{TASK_ID}/worktree/create-pr", json={"baseBranch": "main"}
    )
    assert response.status_code == 409, response.json()
    assert not _gh(calls, "create")
    assert not posts
    assert ["git", "lfs", "push"] not in calls
    remote = _git(repo, "ls-remote", "origin", f"refs/heads/{BRANCH}")
    assert bool(remote) is pushed


# -- merge by number ----------------------------------------------------------


def _merge(monkeypatch, projects: dict[str, Any], project_id: str = "p"):
    monkeypatch.setattr(github, "load_projects", lambda: projects)
    monkeypatch.setattr(
        github,
        "_resolve_project_path",
        lambda pid: Path(projects[pid]["path"]),
    )
    return _client(github.project_router, "/p/{projectId}").post(
        f"/p/{project_id}/prs/7/merge"
    )


def _entry(path: Path, **kw: Any) -> dict[str, Any]:
    return {"path": str(path), "org_id": "o1", **kw}


@pytest.mark.parametrize(
    ("head", "state", "when", "status"),
    [
        (BRANCH, "paused", "before", 409),
        (BRANCH, "unreadable", "before", 409),
        (f"other-prefix/{SPEC}", "paused", "before", 409),
        (BRANCH, "paused", "lookup", 409),
        (BRANCH, "paused", "credentials", 409),
        (BRANCH, "unreadable", "credentials", 409),
        (BRANCH, None, "before", 200),
        ("feature/unrelated", "paused", "before", 200),
        (None, None, "before", 409),
    ],
)
def test_merge_by_number(repo, monkeypatch, head, state, when, status):  # noqa: PLR0913 - parametrized
    spec = _task(repo)
    monkeypatch.setattr(github, "_use_provider_api", lambda _p: False)

    def on(argv):
        if when == "lookup" and argv[:3] == ["gh", "pr", "view"]:
            _damage(spec, state)

    calls = _fake_gh(monkeypatch, on, head)
    if state and when == "before":
        _damage(spec, state)
    if when == "credentials":

        def late():
            if _gh(calls, "view"):
                _damage(spec, state)

        _on_env(monkeypatch, gh_service, late)
    response = _merge(monkeypatch, {"p": _entry(repo)})
    assert response.status_code == status, response.json()
    assert len(_gh(calls, "merge")) == (1 if status == 200 else 0)


GITHUB = {"gitProvider": "github", "gitRepo": "owner/repo"}
GITLAB = {"gitProvider": "gitlab", "gitRepo": "g/repo"}


@pytest.mark.parametrize(
    ("mine", "theirs", "org", "status"),
    [
        (GITHUB, GITHUB, "o1", 409),
        (GITHUB, {"gitRepo": "https://github.com/Owner/Repo.git"}, "o1", 409),
        (GITLAB, GITLAB, "o1", 409),
        (GITHUB, {"gitRepo": "owner/else"}, "o1", 200),
        (GITLAB, {**GITLAB, "gitRepo": "g/else"}, "o1", 200),
        (GITHUB, GITHUB, "o2", 200),
    ],
)
def test_merge_by_number_across_projects(  # noqa: PLR0913 - parametrized
    repo, tmp_path, monkeypatch, mine, theirs, org, status
):
    other = tmp_path / "other"
    spec = other / ".aifactory/specs" / SPEC
    spec.mkdir(parents=True)
    _pause(spec, "needs_input")
    projects = {
        "p": _entry(repo, settings=mine),
        "q": {"path": str(other), "org_id": org, "settings": theirs},
    }
    monkeypatch.setattr(github, "_use_provider_api", lambda _p: False)
    calls = _fake_gh(monkeypatch)
    response = _merge(monkeypatch, projects)
    assert response.status_code == status, response.json()
    assert len(_gh(calls, "merge")) == (1 if status == 200 else 0)


def _provider(
    monkeypatch, kind: str, on_get=lambda: None, methods: list[Any] | None = None
) -> list[str]:
    """A real GitLab or Azure DevOps provider over a fake transport."""
    methods = [] if methods is None else methods

    gets: list[str] = []

    def path_of(request: httpx.Request) -> str:
        return request.url.path

    def handle(request: httpx.Request) -> httpx.Response:
        if request.method != "GET":
            methods.append(request.method)
        else:
            gets.append(path_of(request))
        path = request.url.path
        if request.method == "GET":
            if not path.endswith(("/diffs", "/iterations")):
                on_get()
            if path.endswith("/diffs") or path.endswith("/iterations"):
                return httpx.Response(200, json=[] if kind == "gitlab" else {})
            return httpx.Response(
                200,
                json={
                    "iid": 7,
                    "title": "t",
                    "pullRequestId": 7,
                    "source_branch": BRANCH,
                    "sourceRefName": f"refs/heads/{BRANCH}",
                    "lastMergeSourceCommit": {"commitId": "abc"},
                },
            )
        return httpx.Response(200, json={})

    cls = GitLabProvider if kind == "gitlab" else AzureDevOpsProvider
    provider = (
        cls(_repo="g/repo")
        if kind == "gitlab"
        else cls(_repo="repo", _organization="o", _project="p")
    )
    monkeypatch.setattr(
        cls,
        "_client",
        lambda _self: httpx.AsyncClient(
            transport=httpx.MockTransport(handle), base_url="https://host.test"
        ),
    )
    monkeypatch.setattr(github, "_use_provider_api", lambda _p: True)
    monkeypatch.setattr(github, "_get_project_provider", lambda _p, **_k: provider)
    return methods


@pytest.mark.parametrize("kind", ["gitlab", "azure_devops"])
@pytest.mark.parametrize(
    ("when", "status"),
    [("never", 200), ("before", 409), ("lookup", 409), ("second_read", 409)],
)
def test_merge_by_number_provider_path(repo, monkeypatch, kind, when, status):
    spec = _task(repo)
    reads: list[int] = []

    def on_get():
        reads.append(1)
        if len(reads) == {"lookup": 1, "second_read": 2}.get(when):
            _pause(spec, "needs_input")

    methods = _provider(monkeypatch, kind, on_get)
    if when == "before":
        _pause(spec, "needs_input")
    if kind == "gitlab" and when == "second_read":
        pytest.skip("GitLab reads the merge request once")
    response = _merge(monkeypatch, {"p": _entry(repo)})
    assert response.status_code == status, response.json()
    assert any(m in {"PUT", "PATCH"} for m in methods) is (status == 200)


AZURE = {
    "gitProvider": "azure_devops",
    "gitRepo": "r",
    "gitOrg": "o",
    "gitProject": "a",
}


@pytest.mark.parametrize(
    ("mine", "theirs", "fork", "status"),
    [
        (AZURE, AZURE, "owner", 409),
        (AZURE, {**AZURE, "gitProject": "b"}, "owner", 200),
        (AZURE, {**AZURE, "gitOrg": "p"}, "owner", 200),
        (GITHUB, {"gitRepo": "someone/repo"}, "someone", 409),
        (GITHUB, {"gitRepo": "someone/repo"}, "another", 200),
    ],
)
def test_merge_by_number_repository_identity(  # noqa: PLR0913 - parametrized
    repo, tmp_path, monkeypatch, mine, theirs, fork, status
):
    other = tmp_path / "other"
    spec = other / ".aifactory/specs" / SPEC
    spec.mkdir(parents=True)
    _pause(spec, "needs_input")
    projects = {
        "p": _entry(repo, settings=mine),
        "q": _entry(other, settings=theirs),
    }
    monkeypatch.setattr(github, "_use_provider_api", lambda _p: False)
    _fake_gh(monkeypatch, fork=fork)
    response = _merge(monkeypatch, projects)
    assert response.status_code == status, response.json()


@pytest.mark.parametrize(
    ("evidence", "head", "status"),
    [
        ("marker", "custom/fix", 409),
        ("marker", f"release/{SPEC}", 200),
        ("source_branch", "custom/fix", 409),
        ("source_branch", f"release/{SPEC}", 200),
        ("build_clone", "custom/fix", 409),
        ("empty", BRANCH, 409),
        ("not_a_name", BRANCH, 409),
        ("none", f"release/{SPEC}", 409),
    ],
)
def test_merge_by_number_branch_evidence(repo, monkeypatch, evidence, head, status):
    """No git ref for the head is needed: the branch may already be deleted."""
    spec = repo / ".aifactory/specs" / SPEC
    spec.mkdir(parents=True)
    _pause(spec, "needs_input")
    unpaused = repo / ".aifactory/specs/002-other"
    unpaused.mkdir()
    if evidence == "marker":
        (spec / ".task_branch").write_text("custom/fix\n")
    if evidence == "source_branch":
        (spec / "task_metadata.json").write_text('{"source_branch": "custom/fix"}')
    if evidence == "empty":
        (spec / "task_metadata.json").write_text('{"source_branch": ""}')
    if evidence == "not_a_name":
        (spec / "task_metadata.json").write_text(
            '{"source_branch": {}, "base_branch": []}'
        )
    if evidence == "build_clone":
        clone = repo / ".aifactory/worktrees/builds" / SPEC
        _git(repo, "clone", "-q", str(repo), str(clone))
        _git(clone, "checkout", "-q", "-b", "custom/fix")
    monkeypatch.setattr(github, "_use_provider_api", lambda _p: False)
    _fake_gh(monkeypatch, head=head)
    response = _merge(monkeypatch, {"p": _entry(repo)})
    assert response.status_code == status, response.json()


@pytest.mark.parametrize("scan", [1, 2])
def test_merge_by_number_pause_during_the_branch_search(repo, monkeypatch, scan):
    """No folder is searched between reading a task's state and the merge."""
    spec = _task(repo)
    for n in range(8):  # some are listed after this task, whatever the order
        other = repo / f".aifactory/specs/10{n}-other"
        other.mkdir()
        _pause(other, "needs_input")
    monkeypatch.setattr(github, "_use_provider_api", lambda _p: False)
    merged_while_paused: list[bool] = []

    def on(argv):
        if argv[:3] == ["gh", "pr", "merge"]:
            merged_while_paused.append((spec / "task_control.json").exists())

    _fake_gh(monkeypatch, on)
    state, search = github.require_unpaused, github._is_task_branch
    reads: list[str] = []

    def read_state(spec_dir):
        state(spec_dir)
        reads.append(spec_dir.name)

    def search_folder(root, spec_dir, branch):
        if reads.count(SPEC) == scan:
            _pause(spec, "needs_input")
        return search(root, spec_dir, branch)

    monkeypatch.setattr(github, "require_unpaused", read_state)
    monkeypatch.setattr(github, "_is_task_branch", search_folder)
    assert _merge(monkeypatch, {"p": _entry(repo)}).status_code == 200
    assert merged_while_paused == [False]


def test_merge_by_number_pause_while_a_provider_is_built(repo, monkeypatch):
    spec = _task(repo)
    methods = _provider(monkeypatch, "gitlab")
    build = github._get_project_provider
    built: list[int] = []

    def construct(*a, **k):
        if built:
            _pause(spec, "needs_input")
        built.append(1)
        return build(*a, **k)

    monkeypatch.setattr(github, "_get_project_provider", construct)
    _merge(monkeypatch, {"p": _entry(repo)})
    assert not (methods and (spec / "task_control.json").exists())
    assert built == [1]


@pytest.mark.parametrize(
    ("where", "status"), [("mine", 409), ("same_repo", 409), ("unrelated", 200)]
)
def test_merge_by_number_unreadable_spec_folder(
    repo, tmp_path, monkeypatch, where, status
):
    root = repo if where == "mine" else tmp_path / "other"
    (root / ".aifactory").mkdir(parents=True, exist_ok=True)
    (root / ".aifactory/specs").symlink_to("specs")  # a loop: listing it fails
    theirs = GITHUB if where == "same_repo" else {**GITHUB, "gitRepo": "o/else"}
    projects = {"p": _entry(repo, settings=GITHUB)}
    if where != "mine":
        projects["q"] = _entry(root, settings=theirs)
    monkeypatch.setattr(github, "_use_provider_api", lambda _p: False)
    calls = _fake_gh(monkeypatch)
    assert _merge(monkeypatch, projects).status_code == status
    assert bool(_gh(calls, "merge")) is (status == 200)


def test_merge_by_number_invalid_method(repo, monkeypatch):
    monkeypatch.setattr(github, "_use_provider_api", lambda _p: False)
    monkeypatch.setattr(github, "_resolve_project_path", lambda _p: repo)
    calls = _fake_gh(monkeypatch, head=None)
    response = _client(github.project_router, "/p/{projectId}").post(
        "/p/p/prs/7/merge", json={"mergeMethod": "yolo"}
    )
    assert response.status_code == 400, response.json()
    assert not [c for c in calls if c[0] == "gh"]
