"""The stale sweep leaves live tasks alone (#2501)."""

from __future__ import annotations

import asyncio
import inspect
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from server.routes import stale
from server.services import auto_fix_service, stale_reaper
from server.services.agent_service import get_agent_service

SPEC = "001-x"
TASK = f"p:{SPEC}"


def _age(root: Path, hours: float = 5) -> None:
    then = time.time() - hours * 3600
    for path in (*root.rglob("*"), root):
        os.utime(path, (then, then))


@pytest.fixture
def spec_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """One in_progress task whose files were last written five hours ago."""
    directory = tmp_path / ".aifactory" / "specs" / SPEC
    directory.mkdir(parents=True)
    plan = {"status": "in_progress", "phases": []}
    (directory / "implementation_plan.json").write_text(json.dumps(plan))
    (directory / "spec.md").write_text("# x\n")
    _age(directory)
    monkeypatch.setattr(stale, "load_projects", lambda: {"p": {}})
    monkeypatch.setattr(stale, "resolve_project_path", lambda _id: tmp_path)
    service = get_agent_service()
    monkeypatch.setattr(service, "running_tasks", {})
    monkeypatch.setattr(service, "_store_enabled", False)
    monkeypatch.setattr(service, "_fixers", set())
    return directory


def _sweep(*, dry_run: bool = False) -> dict[str, Any]:
    result = stale.sweep(hours=4, dry_run=dry_run)
    report: dict[str, Any] = (
        asyncio.run(result) if inspect.iscoroutine(result) else result
    )
    return report


def _listed() -> list[str]:
    return [t["id"] for t in _sweep(dry_run=True)["tasks"]]


def _status(spec_dir: Path) -> str:
    plan = json.loads((spec_dir / "implementation_plan.json").read_text())
    status: str = plan["status"]
    return status


class _Store:
    def __init__(
        self, state: str | None = None, *, fixer: bool = False, broken: bool = False
    ) -> None:
        self.state, self.fixer, self.broken = state, fixer, broken

    async def get_state(self, _job_id: str) -> dict[str, Any] | None:
        if self.broken:
            raise OSError("store down")
        return {"lifecycle_state": self.state} if self.state else None

    async def fixer_claimed(self, _job_id: str) -> bool:
        if self.broken:
            raise OSError("store down")
        return self.fixer


def test_a_dead_task_is_still_listed_and_cancelled(spec_dir: Path) -> None:
    assert _listed() == [TASK]
    assert _sweep()["reaped"] == [TASK]
    assert _status(spec_dir) == "cancelled"


def test_a_task_running_here_is_left_alone(spec_dir: Path) -> None:
    get_agent_service().running_tasks[TASK] = object()
    assert _listed() == []
    _sweep()
    assert _status(spec_dir) == "in_progress"


@pytest.mark.parametrize(
    "store",
    [_Store("running"), _Store("succeeded", fixer=True), _Store(broken=True)],
    ids=["other-replica", "fixer", "unreadable"],
)
def test_the_job_store_keeps_a_task_alive(
    spec_dir: Path, monkeypatch: pytest.MonkeyPatch, store: _Store
) -> None:
    service = get_agent_service()
    monkeypatch.setattr(service, "_store_enabled", True)
    monkeypatch.setattr(service, "_job_store", store)
    assert _listed() == []
    _sweep()
    assert _status(spec_dir) == "in_progress"


def test_an_earlier_delegation_does_not_shield_a_dead_build(
    spec_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After in_review, Start builds locally; that build can die."""
    queue = [{"specId": SPEC, "status": "in_review"}]
    monkeypatch.setattr(auto_fix_service, "get_queue", lambda _id: queue)
    assert _sweep()["reaped"] == [TASK]
    assert _status(spec_dir) == "cancelled"


def test_a_task_started_during_the_sweep_is_not_cancelled(
    spec_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    answers = iter([False, True])

    async def alive(_task_id: str) -> bool:
        return next(answers)

    monkeypatch.setattr(get_agent_service(), "is_running_anywhere", alive)
    report = _sweep()
    assert report["reaped"] == []
    assert report["tasks"] == []
    assert report["stale_count"] == 0
    assert _status(spec_dir) == "in_progress"


def test_a_file_rewritten_in_place_is_activity(spec_dir: Path) -> None:
    (spec_dir / "spec.md").write_text("# progress\n")  # folder mtime stays old
    assert _listed() == []


def test_progress_in_the_worktree_is_activity(spec_dir: Path) -> None:
    project = spec_dir.parents[2]
    copy = project / ".aifactory/worktrees/tasks" / SPEC / ".aifactory/specs" / SPEC
    copy.mkdir(parents=True)
    (copy / "task_logs.json").write_text("{}")
    assert _listed() == []


def test_the_command_does_not_sweep_without_the_job_store(
    spec_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("REAPER_DRY_RUN", "false")
    assert stale_reaper.main() == 1
    assert _status(spec_dir) == "in_progress"


def test_a_task_with_no_readable_time_is_not_called_old(tmp_path: Path) -> None:
    assert stale._last_activity(tmp_path, tmp_path / "gone") == ""
