"""#2579: a paused task starts no correction fixer and nothing is pushed for it.

Real git against a local bare repository; the agent and TFactory are stand-ins.
"""

from __future__ import annotations

import json
import sys
import threading
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

_ROOT = Path(__file__).parent.parent
for _p in (_ROOT / "apps" / "web-server", _ROOT / "apps" / "backend", _ROOT / "tests"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from core import workspace_fetch  # noqa: E402 # type: ignore[import-not-found]
from pfactory import tfactory_client  # noqa: E402 # type: ignore[import-not-found]
from qa import correction  # noqa: E402 # type: ignore[import-not-found]
from server.routes import execution  # noqa: E402
from server.services import agent_job_backend  # noqa: E402
from server.services.task_control import (  # noqa: E402
    write_control,
)
from test_correction_worktree import (  # noqa: E402,F401 # type: ignore[import-not-found]
    _git,
    _project,
    fixer_session,
)
from test_queued_second_worker import (  # noqa: E402,F401 # type: ignore[import-not-found]
    TASK,
    issue_spec,
)
from test_running_task_correction import (  # noqa: E402,F401 # type: ignore[import-not-found]
    _files,
    fixer,
)
from test_stop_queued_task import (  # noqa: E402,F401 - shared fixtures # type: ignore[import-not-found]
    ACCESS,
    _service,
    factory,
    spec,
)

BRANCH = "aifactory/001"
LOG_LINE = "The task is paused, so the correction's fix was not pushed."


@pytest.fixture
def report(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    """The call that tells TFactory about a pushed fix."""
    send = AsyncMock(return_value={"sent": True})
    monkeypatch.setattr(tfactory_client, "send_fix_completed", send)
    monkeypatch.setattr(tfactory_client, "_build_branch", lambda *_a: BRANCH)
    return send


def _origin(tmp_path: Path, tree: Path) -> Path:
    remote = tmp_path / "origin.git"
    _git(tmp_path, "init", "-q", "--bare", str(remote))
    _git(tree, "remote", "add", "origin", str(remote))
    _git(tree, "push", "-q", "origin", BRANCH)
    return remote


def _log_text(spec_dir: Path) -> str:
    return (spec_dir / "task_logs.json").read_text()


def _kept(repo: Path) -> str:
    return str(
        _git(repo, "for-each-ref", "--format=%(refname)", "refs/aifactory/failed-fix")
    )


async def _send(confirm: bool, **fields: Any) -> dict[str, Any]:
    request = execution.ApplyCorrectionRequest(
        fix_request_md="fix it", confirm=confirm, **fields
    )
    result: dict[str, Any] = await execution.apply_task_correction(
        TASK, request, ACCESS
    )
    return result


@pytest.mark.parametrize("sender", [{"tfactory_task_id": "t1"}, {"source": "other"}])
@pytest.mark.usefixtures("factory")
async def test_correction_of_a_paused_task_is_refused(
    monkeypatch: pytest.MonkeyPatch,
    issue_spec: Path,  # noqa: F811
    fixer: AsyncMock,  # noqa: F811
    sender: dict[str, str],
) -> None:
    _service(monkeypatch, None)
    write_control(issue_spec, review_reason="needs_input")
    before = _files(issue_spec)

    with pytest.raises(HTTPException) as refused:
        await _send(confirm=True, **sender)

    assert refused.value.status_code == 409
    assert refused.value.detail == "task is paused: needs_input"
    fixer.assert_not_awaited()
    assert _files(issue_spec) == before


@pytest.mark.parametrize(
    ("reason", "confirm"), [("needs_input", False), ("approval_rejected", True)]
)
@pytest.mark.usefixtures("factory")
async def test_preview_and_rejected_approval_are_not_refused(
    monkeypatch: pytest.MonkeyPatch,
    issue_spec: Path,  # noqa: F811
    fixer: AsyncMock,  # noqa: F811
    reason: str,
    confirm: bool,
) -> None:
    _service(monkeypatch, None)
    write_control(issue_spec, review_reason=reason)
    monkeypatch.setattr(execution, "_default_fixer", fixer)  # the retry's fixer

    assert (await _send(confirm=confirm, tfactory_task_id="t1"))["success"] is True
    assert fixer.await_count == int(confirm)


@pytest.mark.parametrize("commits", [False, True])
async def test_pause_while_the_fixer_works_pushes_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fixer_session: dict[str, Any],  # noqa: F811
    report: AsyncMock,
    commits: bool,
) -> None:
    monkeypatch.setattr(correction, "publish_correction", fixer_session["real_publish"])
    spec_dir, tree = _project(tmp_path, worktree=True)
    remote = _origin(tmp_path, tree)
    base = _git(tree, "rev-parse", "HEAD")
    (spec_dir / "handback_received.json").write_text(
        '{"tfactory_task_id":"t1","receipt_key":"k1"}'
    )
    reservation = spec_dir / "handback_receipts" / "k1"
    reservation.parent.mkdir()
    reservation.touch()

    def do(project_dir: Path) -> str:
        write_control(spec_dir, review_reason="needs_input")
        (project_dir / "fix.txt").write_text("x")
        if commits:
            _git(project_dir, "add", "fix.txt")
            _git(project_dir, "commit", "-qm", "own")
        return "fixed"

    fixer_session["do"] = do

    assert not await correction._run_fixer_bg(spec_dir)

    assert _git(remote, "rev-parse", BRANCH) == base
    report.assert_not_awaited()
    assert _git(tree, "rev-parse", "HEAD") == base
    assert _git(tree, "show", f"{_kept(tree)}:fix.txt") == "x"
    assert not reservation.exists()
    logged = json.dumps(json.loads((spec_dir / "task_logs.json").read_text()))
    assert "paused" in logged and "refs/aifactory/failed-fix/001/" in logged


async def test_pause_keeps_a_jobs_fix_in_the_project(
    tmp_path: Path, report: AsyncMock
) -> None:
    spec_dir, tree = _project(tmp_path, worktree=True)
    remote = _origin(tmp_path, tree)
    base = _git(tree, "rev-parse", "HEAD")
    clone = tmp_path / "clone"
    _git(tmp_path, "clone", "-q", "-b", BRANCH, str(remote), str(clone))
    (clone / "fix.txt").write_text("x")
    write_control(spec_dir, review_reason="needs_input")

    assert not await correction.publish_correction(spec_dir, clone, BRANCH, ["fix.txt"])

    assert _git(remote, "rev-parse", BRANCH) == base
    report.assert_not_awaited()
    project = spec_dir.parents[2]
    assert _git(project, "show", f"{_kept(project)}:fix.txt") == "x"
    assert LOG_LINE in _log_text(spec_dir)


async def test_without_a_pause_the_fix_is_published(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fixer_session: dict[str, Any],  # noqa: F811
    report: AsyncMock,
) -> None:
    monkeypatch.setattr(correction, "publish_correction", fixer_session["real_publish"])
    spec_dir, tree = _project(tmp_path, worktree=True)
    remote = _origin(tmp_path, tree)

    def do(project_dir: Path) -> str:
        (project_dir / "fix.txt").write_text("x")
        return "fixed"

    fixer_session["do"] = do

    assert await correction._run_fixer_bg(spec_dir)

    assert _git(remote, "show", f"{BRANCH}:fix.txt") == "x"
    report.assert_awaited_once()
    assert not _kept(tree)


@pytest.mark.usefixtures("factory")
async def test_redelivery_of_an_accepted_hand_back_is_a_duplicate_while_paused(
    monkeypatch: pytest.MonkeyPatch,
    issue_spec: Path,  # noqa: F811
    fixer: AsyncMock,  # noqa: F811
) -> None:
    _service(monkeypatch, None)
    monkeypatch.setattr(execution, "_default_fixer", fixer)
    assert (await _send(confirm=True, tfactory_task_id="t1"))["started"] is True
    write_control(issue_spec, review_reason="needs_input")
    before = _files(issue_spec)

    again = await _send(confirm=True, tfactory_task_id="t1")

    assert again["duplicate"] is True
    assert fixer.await_count == 1
    assert _files(issue_spec) == before


@pytest.mark.usefixtures("factory")
async def test_rejected_approval_with_a_scan_hold_is_refused(
    monkeypatch: pytest.MonkeyPatch,
    issue_spec: Path,  # noqa: F811
    fixer: AsyncMock,  # noqa: F811
) -> None:
    _service(monkeypatch, None)
    monkeypatch.setattr(execution, "_default_fixer", fixer)
    write_control(issue_spec, review_reason="approval_rejected")
    (issue_spec / "injection_scan.json").write_text('{"matched": []}')

    with pytest.raises(HTTPException) as refused:
        await _send(confirm=True, tfactory_task_id="t1")

    assert refused.value.detail == "task is paused: injection_scan"
    fixer.assert_not_awaited()


@pytest.mark.parametrize("answer", ["fixed", "error"])
async def test_pause_takes_a_persons_correction_off_the_branch(
    tmp_path: Path,
    fixer_session: dict[str, Any],  # noqa: F811
    report: AsyncMock,
    answer: str,
) -> None:
    spec_dir, tree = _project(tmp_path, worktree=True)
    (spec_dir / "handback_received.json").write_text("{}")
    remote = _origin(tmp_path, tree)
    base = _git(tree, "rev-parse", "HEAD")

    def do(project_dir: Path) -> str:
        (project_dir / "fix.txt").write_text("x")
        write_control(spec_dir, review_reason="needs_input")
        return answer

    fixer_session["do"] = do

    assert not await correction._run_fixer_bg(spec_dir, human=True)

    assert _git(tree, "rev-parse", BRANCH) == base
    assert _git(remote, "rev-parse", BRANCH) == base
    assert _git(tree, "show", f"{_kept(tree)}:fix.txt") == "x"
    assert _log_text(spec_dir).count(LOG_LINE) == 1
    report.assert_not_awaited()


async def test_pause_takes_a_persons_job_correction_off_the_branch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec_dir, tree = _project(tmp_path, worktree=True)
    remote = _origin(tmp_path, tree)
    base = _git(tree, "rev-parse", "HEAD")

    def fetch(target: Path, _id: str, _cancel: object, applied: list[str]) -> bool:
        (target / "fix.txt").write_text("x")
        applied.append("fix.txt")
        write_control(spec_dir, review_reason="needs_input")
        return True

    monkeypatch.setattr(workspace_fetch, "fetch_correction", fetch)

    assert not await agent_job_backend._apply_in_tree(
        spec_dir, tree, "id", threading.Event(), []
    )

    assert _git(tree, "rev-parse", BRANCH) == base
    assert _git(remote, "rev-parse", BRANCH) == base
    assert _git(tree, "show", f"{_kept(tree)}:fix.txt") == "x"
    assert _log_text(spec_dir).count(LOG_LINE) == 1


def test_a_pause_set_while_landing_takes_the_fix_off_the_branch(
    tmp_path: Path,
) -> None:
    spec_dir, tree = _project(tmp_path, worktree=True)
    remote = _origin(tmp_path, tree)
    base = _git(tree, "rev-parse", "HEAD")
    (tree / "fix.txt").write_text("x")
    write_control(spec_dir, review_reason="needs_input")

    assert not correction.land_correction(spec_dir, tree, keep_from=base)

    assert _git(tree, "rev-parse", BRANCH) == base
    assert _git(remote, "rev-parse", BRANCH) == base
    assert _git(tree, "show", f"{_kept(tree)}:fix.txt") == "x"


async def test_pause_keeps_a_jobs_fix_when_origin_is_unreachable(
    tmp_path: Path, report: AsyncMock
) -> None:
    spec_dir, tree = _project(tmp_path, worktree=True)
    remote = _origin(tmp_path, tree)
    clone = tmp_path / "clone"
    _git(tmp_path, "clone", "-q", "-b", BRANCH, str(remote), str(clone))
    _git(clone, "remote", "set-url", "origin", str(tmp_path / "gone.git"))
    (clone / "fix.txt").write_text("x")
    write_control(spec_dir, review_reason="needs_input")

    assert not await correction.publish_correction(spec_dir, clone, BRANCH, ["fix.txt"])

    project = spec_dir.parents[2]
    assert _git(project, "show", f"{_kept(project)}:fix.txt") == "x"
    assert LOG_LINE in _log_text(spec_dir)
    report.assert_not_awaited()


@pytest.mark.usefixtures("report")
async def test_pause_keeps_a_fix_the_fixer_committed_itself(tmp_path: Path) -> None:
    spec_dir, tree = _project(tmp_path, worktree=True)
    _origin(tmp_path, tree)
    base = _git(tree, "rev-parse", "HEAD")
    (tree / "fix.txt").write_text("x")
    _git(tree, "add", "fix.txt")
    _git(tree, "commit", "-qm", "fixer")
    write_control(spec_dir, review_reason="needs_input")

    assert not await correction.publish_correction(spec_dir, tree, BRANCH, None, base)

    assert _git(tree, "rev-parse", BRANCH) == base
    assert _git(tree, "show", f"{_kept(tree)}:fix.txt") == "x"
