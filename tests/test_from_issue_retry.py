"""A retried from-issue starts a build that never started, once (#2496)."""

from __future__ import annotations

import asyncio
import json
import shutil
import sys
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException
from kubernetes_asyncio.client import ApiException

_ROOT = Path(__file__).resolve().parents[1]
for _p in (_ROOT / "apps" / "web-server", _ROOT / "apps" / "backend", _ROOT / "tests"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import test_stop_queued_task as stop_queued  # noqa: E402
from server.routes import from_issue  # noqa: E402
from server.services import (  # noqa: E402
    agent_kubejob,
    agent_service,
    build_backend,
    intake_poller,
    job_state_store,
    project_settings_store,
    task_control,
)
from server.services.build_backend import BuildBackendUnavailableError  # noqa: E402

_service = stop_queued._service
factory = stop_queued.factory  # a fixture

BACKENDS = pytest.mark.parametrize("durable", [False, True])


@pytest.fixture
def project(tmp_path, monkeypatch) -> Path:
    monkeypatch.setattr(from_issue, "_resolve_project_path", lambda _pid: tmp_path)
    # No project registry here: the poller's repo is taken as declared.
    monkeypatch.setattr(from_issue, "_check_declared_repo", lambda _i, _p, r: r)
    return tmp_path


def _ingest(labels: str = "factory:low", base_branch: str | None = None):
    return from_issue.create_from_issue(
        from_issue.FromIssueRequest(
            project_id="proj",
            base_branch=base_branch,
            payload={"number": 7, "title": "Lost start", "labels": [labels]},
        )
    )


def _spec_dir(project: Path) -> Path:
    (spec_dir,) = (project / ".aifactory" / "specs").glob("*-lost-start")
    return spec_dir


def _backend(monkeypatch, factory: Any, durable: bool):
    service, spawned = _service(monkeypatch, factory if durable else None)
    service.settings.MAX_CONCURRENT_TASKS = 5
    return service, spawned


async def _fail_first_start(monkeypatch, service) -> None:
    """from-issue writes the spec, then the start answers 503."""
    works = service._start_build_unit
    monkeypatch.setattr(
        service,
        "_start_build_unit",
        AsyncMock(side_effect=BuildBackendUnavailableError("no backend")),
    )
    with pytest.raises(BuildBackendUnavailableError):
        await _ingest(base_branch="dev")
    monkeypatch.setattr(service, "_start_build_unit", works)


def _old_spec(project: Path, name: str, repo: str, *, ran: bool) -> None:
    spec_dir = project / ".aifactory" / "specs" / name
    spec_dir.mkdir(parents=True)
    requirements = {
        "source": "rfc0011-intake",
        "provenance": {"issue_number": 7, "repo": repo},
    }
    (spec_dir / "requirements.json").write_text(json.dumps(requirements))
    if ran:
        (spec_dir / "task_logs.json").write_text("{}")


@pytest.mark.parametrize("stored", ["A/X", "old/name"])
def test_a_respelled_or_renamed_repo_keeps_its_build(project, stored):
    _old_spec(project, "001-a", stored, ran=True)
    cfg = intake_poller.RepoConfig(provider="github", repo="a/x", project_id="proj")

    assert intake_poller._build_exists(cfg, 7) is True


async def test_a_started_duplicate_spec_wins(monkeypatch, project, factory):
    service, spawned = _backend(monkeypatch, factory, False)
    _old_spec(project, "001-a", "a/x", ran=False)
    _old_spec(project, "002-b", "a/x", ran=True)
    cfg = intake_poller.RepoConfig(provider="github", repo="a/x", project_id="proj")

    assert intake_poller._build_exists(cfg, 7) is True
    assert (await _ingest())["spec_id"] == "002-b"
    assert spawned == []


@BACKENDS
async def test_retry_starts_the_lost_build_once(monkeypatch, project, factory, durable):
    service, spawned = _backend(monkeypatch, factory, durable)
    await _fail_first_start(monkeypatch, service)
    cfg = intake_poller.RepoConfig(provider="github", repo="a/x", project_id="proj")
    assert intake_poller._build_exists(cfg, 7) is False

    calls: list[dict] = []
    works = service._start_build_unit

    async def spy(**kwargs):
        calls.append(kwargs)
        return await works(**kwargs)

    monkeypatch.setattr(service, "_start_build_unit", spy)
    retry = await _ingest()

    assert retry["deduplicated"] is True
    assert spawned == [retry["task_id"]]
    # The stored profile and branch, not the retry's request.
    assert (calls[0]["force"], calls[0]["base_branch"]) == (True, "dev")
    await _ingest()
    assert spawned == [retry["task_id"]]


async def test_retry_after_a_refused_kubejob_dispatch(monkeypatch, project, factory):
    """The real launch path: what a failed dispatch leaves behind is no start."""
    service = agent_service.AgentService()
    service._store_enabled = True
    service._job_store = job_state_store.JobStateStore(factory)
    monkeypatch.setattr(agent_service, "get_agent_service", lambda: service)
    monkeypatch.setattr(agent_kubejob, "backend_config_error", lambda _s: None)
    monkeypatch.setattr(service, "_kubejob_backend_enabled", lambda: True)
    dispatch = AsyncMock(side_effect=[BuildBackendUnavailableError("503"), None])
    monkeypatch.setattr(service, "_dispatch_build_job", dispatch)

    with pytest.raises(BuildBackendUnavailableError):
        await _ingest()
    await _ingest()
    await _ingest()

    assert dispatch.await_count == 2


@pytest.mark.parametrize(
    "record", ["task_logs", "plan", "worktree", "stopped", "queued", "failed"]
)
async def test_retry_leaves_a_started_build_alone(
    monkeypatch, project, factory, record
):
    service, spawned = _backend(monkeypatch, factory, False)
    await _fail_first_start(monkeypatch, service)
    spec_dir = _spec_dir(project)
    if record == "task_logs":
        (spec_dir / "task_logs.json").write_text("{}")
    elif record == "plan":  # ran, or waits for plan approval
        (spec_dir / "implementation_plan.json").write_text("{}")
    elif record == "worktree":  # the build's own plan, not yet synced back
        tree = project / ".aifactory/worktrees/tasks" / spec_dir.name
        (tree / ".aifactory/specs" / spec_dir.name).mkdir(parents=True)
        (tree / ".aifactory/specs" / spec_dir.name / "implementation_plan.json").touch()
    else:
        status = {"stopped": "backlog", "failed": "human_review"}.get(record, record)
        task_control.write_control(spec_dir, status=status)

    assert (await _ingest())["deduplicated"] is True
    assert spawned == []


async def test_retry_leaves_a_stopped_job_alone(monkeypatch, project, factory):
    """An ended row with no file: no second build, and no false success (#2496)."""
    service, spawned = _backend(monkeypatch, factory, True)
    result_of_first = await _ingest()
    task_id = result_of_first["task_id"]
    await service._store().mark_terminal(task_id, "failed", error="stopped by user")
    service.running_tasks.clear()

    with pytest.raises(HTTPException) as refused:
        await _ingest()

    assert refused.value.status_code == 409
    assert spawned == [task_id]


async def test_a_new_spec_ignores_an_old_row(monkeypatch, project, factory):
    """Spec ids come back after a wipe; the old job row must not block them."""
    service, spawned = _backend(monkeypatch, factory, True)
    task_id = (await _ingest())["task_id"]
    await service._store().mark_terminal(task_id, "done")
    service.running_tasks.clear()
    shutil.rmtree(project / ".aifactory" / "specs")

    assert (await _ingest())["task_id"] == task_id
    assert spawned == [task_id, task_id]


@pytest.mark.parametrize(
    ("durable", "broken"), [(False, "held"), (True, "held"), (True, "store")]
)
async def test_no_claim_means_503(monkeypatch, project, factory, durable, broken):
    service, spawned = _backend(monkeypatch, factory, durable)
    await _fail_first_start(monkeypatch, service)
    if broken == "held":
        monkeypatch.setattr(service, "claim_fixer", AsyncMock(return_value=None))
    else:
        monkeypatch.setattr(
            job_state_store.JobStateStore,
            "claim_fixer",
            AsyncMock(side_effect=OSError("down")),
        )

    with pytest.raises(HTTPException) as refused:
        await _ingest()

    assert refused.value.status_code == 503
    assert spawned == []


async def test_a_record_written_before_the_claim_wins(monkeypatch, project, factory):
    service, spawned = _backend(monkeypatch, factory, False)
    await _fail_first_start(monkeypatch, service)
    claim = service.claim_fixer

    async def late(task_id: str):
        (_spec_dir(project) / "task_logs.json").write_text("{}")
        return await claim(task_id)

    monkeypatch.setattr(service, "claim_fixer", late)

    assert (await _ingest())["deduplicated"] is True
    assert spawned == []


async def test_retry_checks_the_stored_agent(monkeypatch, project, factory):
    service, spawned = _backend(monkeypatch, factory, False)
    await _fail_first_start(monkeypatch, service)
    meta = _spec_dir(project) / "task_metadata.json"
    meta.write_text(json.dumps(json.loads(meta.read_text()) | {"requestedAgent": "x"}))
    refuse = HTTPException(status_code=422, detail="agent unavailable")
    check = MagicMock(side_effect=refuse)
    monkeypatch.setattr(from_issue, "_require_agent_available", check)

    with pytest.raises(HTTPException) as refused:
        await _ingest()

    assert refused.value.status_code == 422
    check.assert_called_once_with("x")
    assert spawned == []


async def test_retry_with_unreadable_control_starts_nothing(
    monkeypatch, project, factory
):
    service, spawned = _backend(monkeypatch, factory, False)
    await _fail_first_start(monkeypatch, service)
    task_control.control_file_path(_spec_dir(project)).write_text("{not json")

    with pytest.raises(task_control.ControlUnreadableError):
        await _ingest()

    assert spawned == []


def _kubejob(monkeypatch, project: Path, factory: Any) -> tuple[Any, MagicMock]:
    """A service on the real kubejob dispatch, with a fake cluster."""
    monkeypatch.setenv("AIFACTORY_DATA_ROOT", str(project))
    service = agent_service.AgentService()
    service._store_enabled = True
    service._job_store = job_state_store.JobStateStore(factory)
    monkeypatch.setattr(agent_service, "get_agent_service", lambda: service)
    monkeypatch.setattr(agent_kubejob, "backend_config_error", lambda _s: None)
    monkeypatch.setattr(service, "_kubejob_backend_enabled", lambda: True)
    monkeypatch.setattr(service, "_start_kubejob_log_stream", AsyncMock())

    def bare_worktree(project_path: Path, spec_id: str, *_a: Any) -> Path:
        tree = project_path / ".aifactory" / "worktrees" / "tasks" / spec_id
        tree.mkdir(parents=True, exist_ok=True)
        return tree

    monkeypatch.setattr(
        project_settings_store, "mcp_spawn_env", AsyncMock(return_value={})
    )
    batch = MagicMock(api_client=None)
    monkeypatch.setattr(build_backend, "populate_build_worktree", bare_worktree)
    monkeypatch.setattr(
        build_backend.KubeJobBuildBackend,
        "_batch_api",
        AsyncMock(return_value=batch),
    )
    return service, batch


@pytest.mark.parametrize(
    ("error", "starts_again"),
    [(ApiException(status=403), True), (TimeoutError("no answer"), False)],
)
async def test_a_failed_job_create(monkeypatch, project, factory, error, starts_again):
    """The real dispatch: a refusal is retried, a lost answer is not (#2496)."""
    _, batch = _kubejob(monkeypatch, project, factory)
    batch.create_namespaced_job = AsyncMock(side_effect=[error, None])

    with pytest.raises((HTTPException, type(error))):
        await _ingest()
    cfg = intake_poller.RepoConfig(provider="github", repo="a/x", project_id="proj")
    assert intake_poller._build_exists(cfg, 7) is not starts_again
    await _ingest()

    assert batch.create_namespaced_job.await_count == (2 if starts_again else 1)


def test_build_exists_asks_for_this_repo(monkeypatch, project):
    """Another repo's #7 that ran must not hide this repo's lost start."""
    for name, repo in (("001-a", "a/x"), ("002-b", "b/y")):
        spec_dir = project / ".aifactory" / "specs" / name
        spec_dir.mkdir(parents=True)
        (spec_dir / "requirements.json").write_text(
            json.dumps(
                {
                    "source": "rfc0011-intake",
                    "provenance": {"issue_number": 7, "repo": repo},
                }
            )
        )
    (project / ".aifactory/specs/001-a/task_logs.json").write_text("{}")

    exists = {
        repo: intake_poller._build_exists(
            intake_poller.RepoConfig(provider="github", repo=repo, project_id="proj"),
            7,
        )
        for repo in ("a/x", "b/y")
    }

    assert exists == {"a/x": True, "b/y": False}


@BACKENDS
async def test_two_retries_start_one_build(monkeypatch, project, factory, durable):
    service, spawned = _backend(monkeypatch, factory, durable)
    await _fail_first_start(monkeypatch, service)

    results = await asyncio.gather(_ingest(), _ingest(), return_exceptions=True)

    assert len(spawned) == 1
    for result in results:
        if isinstance(result, BaseException):
            assert isinstance(result, HTTPException) and result.status_code == 503


async def test_an_unreadable_store_starts_nothing(monkeypatch, project, factory):
    service, spawned = _backend(monkeypatch, factory, True)
    await _fail_first_start(monkeypatch, service)
    monkeypatch.setattr(
        service._store(), "get_state", AsyncMock(side_effect=OSError("down"))
    )

    with pytest.raises(HTTPException) as refused:
        await _ingest()

    assert refused.value.status_code == 500
    assert spawned == []


async def test_another_paths_spec_is_not_started(monkeypatch, project, factory):
    service, spawned = _backend(monkeypatch, factory, False)
    await _fail_first_start(monkeypatch, service)
    spec_dir = _spec_dir(project)
    requirements = spec_dir / "requirements.json"
    requirements.write_text(
        requirements.read_text().replace("rfc0011-intake", "github-import")
    )

    await _ingest()

    assert spawned == []
    cfg = intake_poller.RepoConfig(provider="github", repo="a/x", project_id="proj")
    assert intake_poller._build_exists(cfg, 7) is True


@pytest.mark.parametrize(
    ("delete_error", "starts_again"),
    [(ApiException(status=404), True), (TimeoutError("no answer"), False)],
)
async def test_a_failed_rollback(
    monkeypatch, project, factory, delete_error, starts_again
):
    """The Job was made, its ref not stored: retry only if it is surely gone."""
    service, batch = _kubejob(monkeypatch, project, factory)
    batch.create_namespaced_job = AsyncMock()
    batch.delete_namespaced_job = AsyncMock(side_effect=delete_error)
    monkeypatch.setattr(
        job_state_store.JobStateStore,
        "set_worker_ref",
        AsyncMock(side_effect=[OSError("db"), None]),
    )

    with pytest.raises(HTTPException):
        await _ingest()
    await _ingest()

    assert batch.create_namespaced_job.await_count == (2 if starts_again else 1)


async def test_two_first_deliveries_start_one_build(monkeypatch, project, factory):
    """A new issue delivered twice at once: one spec, one build (#2496)."""
    service, spawned = _backend(monkeypatch, factory, True)
    record = from_issue._record_agent

    async def slow(*args):
        await asyncio.sleep(0.2)  # both are now between dedup check and start
        await record(*args)

    monkeypatch.setattr(from_issue, "_record_agent", slow)
    results = await asyncio.gather(_ingest(), _ingest(), return_exceptions=True)

    assert [r.status_code for r in results if isinstance(r, HTTPException)] == [503]
    assert len(spawned) == 1
    assert len(list((project / ".aifactory" / "specs").glob("*-lost-start"))) == 1


@pytest.mark.parametrize(
    ("provider", "repo"), [("gitlab", "g/p"), ("github", "not/ours")]
)
def test_build_exists_spells_the_repo_as_the_route(
    monkeypatch, project, provider, repo
):
    """The poller's repo carries its provider, and a refusal never escapes."""
    seen: list[str] = []

    def check(_project_id: str, _path: Path, repo_ref: str) -> str:
        seen.append(repo_ref)
        raise HTTPException(status_code=400, detail="not this project's repository")

    monkeypatch.setattr(from_issue, "_check_declared_repo", check)
    cfg = intake_poller.RepoConfig(provider=provider, repo=repo, project_id="proj")

    assert intake_poller._build_exists(cfg, 7) is True
    assert seen == [intake_poller._declared_ref(cfg)]
