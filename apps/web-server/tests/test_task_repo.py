"""#2364: a task row and its completion event report the project's recorded repo."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from server import project_registry
from server.routes import projects as projects_routes
from server.routes import tasks as tasks_routes
from server.services.completion import (
    build_worker_event,
    build_worker_progress_event,
    emit_terminal_completion,
)


def _project(tmp_path: Path, pid: str, **extra: str) -> Path:
    """Register a project with one task; return the spec dir."""
    root = tmp_path / pid
    spec_dir = root / ".aifactory" / "specs" / "001-a"
    spec_dir.mkdir(parents=True)
    (spec_dir / "spec.md").write_text("# a\n")
    entry = {"path": str(root), "name": pid, "org_id": "default", **extra}
    project_registry.save_projects({pid: entry})
    return spec_dir


def _row_repos(pid: str) -> list[str | None]:
    """The repo on both task lists: per project, and ``GET /api/tasks``."""

    async def go() -> list[str | None]:
        one = await projects_routes.list_project_tasks(pid, None, None)
        request: Any = SimpleNamespace(state=SimpleNamespace(user=None))
        no_db: Any = None  # the role check that would read it is replaced
        every = await tasks_routes.list_tasks(pid, None, request, no_db)
        return [t["repo"] for t in one] + [t.repo for t in every.tasks]

    repos: list[str | None] = asyncio.run(go())
    return repos


def _event(pid: str, spec_dir: Path) -> dict[str, Any]:
    event: dict[str, Any] = emit_terminal_completion(
        spec_dir,
        task_id=f"{pid}:001-a",
        project_id=pid,
        spec_id="001-a",
        status="done",
    )
    return event


def test_cloned_project_reports_its_recorded_repo(tmp_path, monkeypatch):
    async def allow(*_a, **_k):
        return None

    monkeypatch.setattr(tasks_routes, "require_project_role", allow)
    # what add_project writes for a gitUrl: clonedFrom, no repo setting
    spec_dir = _project(
        tmp_path, "p2364", clonedFrom="https://github.com/Owner/One.git"
    )

    assert _row_repos("p2364") == ["Owner/One", "Owner/One"]
    event = _event("p2364", spec_dir)
    assert event["correlation"]["repo"] == "Owner/One"
    assert event["correlation_key"] == "af-p2364:001-a"
    # an issue number with no issue repo: the key must not pick up the project's
    (spec_dir / "requirements.json").write_text(
        json.dumps({"githubIssue": {"number": 7}})
    )
    assert _event("p2364", spec_dir)["correlation_key"] == "af-p2364:001-a"


def test_unrecorded_issue_repo_is_not_reported(tmp_path, monkeypatch):
    async def allow(*_a, **_k):
        return None

    monkeypatch.setattr(tasks_routes, "require_project_role", allow)
    spec_dir = _project(tmp_path, "p2364f", clonedFrom="https://github.com/me/mine")
    # client input: create-and-run stores provenance.repo as sent
    (spec_dir / "requirements.json").write_text(
        json.dumps({"githubIssue": {"number": 3}, "provenance": {"repo": "victim/app"}})
    )

    assert _row_repos("p2364f") == ["me/mine", "me/mine"]
    event = _event("p2364f", spec_dir)
    assert event["correlation"]["repo"] == "me/mine"
    assert event["correlation_key"] == "victim/app#3"  # unchanged
    for build in (build_worker_event, build_worker_progress_event):
        worker = build(
            task_id="p2364f:001-a",
            spec_id="001-a",
            issue_number=3,
            project_id="p2364f",
            repo="victim/app",
            worker={"worker_id": "w1"},
        )
        assert worker["correlation"]["repo"] == "me/mine"


def test_event_still_goes_out_when_the_lookup_fails(tmp_path, monkeypatch):
    spec_dir = _project(tmp_path, "p2364x", clonedFrom="https://github.com/o/x")

    def boom():
        raise RuntimeError("store down")

    monkeypatch.setattr(project_registry, "load_projects", boom)

    event = _event("p2364x", spec_dir)
    assert event is not None
    assert event["correlation"]["repo"] is None


def test_worker_event_without_the_web_server_has_no_repo(monkeypatch, caplog):
    # as agents/parallel_integration.py loads it: by path, outside its package
    path = Path(project_registry.__file__).parent / "services" / "completion.py"
    spec = importlib.util.spec_from_file_location(
        "completion_standalone", path, submodule_search_locations=[str(path.parent)]
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)

    event = module.build_worker_event(
        task_id="p:001-a",
        spec_id="001-a",
        issue_number=3,
        project_id="p",
        repo="victim/app",
        worker={"worker_id": "w1"},
    )

    assert event["correlation"]["repo"] is None
    assert "lookup failed" not in caplog.text
