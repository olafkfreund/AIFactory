"""#2489: a task has at most one agent in its worktree."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

_ROOT = Path(__file__).parent.parent
for _p in (_ROOT / "apps" / "web-server", _ROOT / "apps" / "backend", _ROOT / "tests"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from qa import correction  # noqa: E402
from server.routes import execution  # noqa: E402
from server.services import pr_endgame  # noqa: E402
from test_queued_second_worker import TASK, issue_spec  # noqa: E402,F401
from test_running_task_correction import (  # noqa: E402
    RETRIED_BY_TFACTORY,
    _endgame_hooks,
    _send,
)
from test_stop_queued_task import (  # noqa: E402,F401 - shared fixtures
    ACCESS,
    _service,
    factory,
    spec,
)

BACKENDS = pytest.mark.parametrize("durable", [False, True])


@pytest.fixture
async def fixers(monkeypatch):
    """Real task scheduling, fake fixer work: no test starts an agent."""
    started: list[Path] = []
    done = asyncio.Event()

    async def work(spec_dir: Path, **_kwargs: object) -> bool:
        started.append(spec_dir)
        await done.wait()
        return True

    monkeypatch.setattr(correction, "_run_fixer_bg", work)
    monkeypatch.setattr(execution, "inpod_agent_refusal", lambda: None)
    monkeypatch.setattr(execution, "has_task_worktree", lambda _s: True)  # #2535
    monkeypatch.setattr(
        execution,
        "get_settings",
        lambda: SimpleNamespace(REQUIRE_CORRECTION_TRIAGE=False),
    )
    for name in ("record_handback_receipt", "audit_task_action"):
        monkeypatch.setattr(execution, name, AsyncMock())

    async def finish() -> None:
        done.set()
        await asyncio.gather(*correction._BACKGROUND_FIXERS)
        for _ in range(20):  # the release runs after the fixer's done callback
            await asyncio.sleep(0.01)

    yield SimpleNamespace(started=started, finish=finish)
    await finish()


def _start(service, spec_dir: Path):
    return service.start_task_execution(
        task_id=TASK, project_path=spec_dir.parents[2], spec_id=spec_dir.name
    )


async def _correction_refused() -> None:
    with pytest.raises(HTTPException) as refused:
        await _send(confirm=True)
    assert refused.value.status_code == 409
    assert RETRIED_BY_TFACTORY in refused.value.detail


@BACKENDS
async def test_two_corrections_start_one_fixer(
    monkeypatch, issue_spec, factory, fixers, durable
):
    _service(monkeypatch, factory if durable else None)
    results = await asyncio.gather(
        _send(confirm=True), _send(confirm=True), return_exceptions=True
    )
    await asyncio.sleep(0.05)
    assert len(fixers.started) == 1
    assert sum(isinstance(r, HTTPException) for r in results) == 1
    await _correction_refused()

    await fixers.finish()
    assert (await _send(confirm=True))["started"] is True  # the next cycle runs


@BACKENDS
async def test_no_build_while_a_fixer_works(
    monkeypatch, issue_spec, factory, fixers, durable
):
    service, spawned = _service(monkeypatch, factory if durable else None)
    await _send(confirm=True)

    with pytest.raises(ValueError, match="fixer"):
        await _start(service, issue_spec)
    for route, args in (
        (execution.start_task, (execution.StartTaskRequest(),)),
        (execution.recover_task, (execution.RecoverTaskRequest(force=True),)),
    ):
        monkeypatch.setattr(execution, "get_agent_service", lambda: service)
        monkeypatch.setattr(execution, "agent_service", service, raising=False)
        with pytest.raises(HTTPException) as refused:
            await route(TASK, *args, ACCESS)
        assert refused.value.status_code == 409, refused.value.detail
        assert "fixer" in refused.value.detail
    assert spawned == []

    await fixers.finish()
    await _start(service, issue_spec)  # the re-test's build is not blocked
    assert spawned == [TASK]


async def test_the_claim_holds_on_another_replica(
    monkeypatch, issue_spec, factory, fixers
):
    owner, _ = _service(monkeypatch, factory)
    await _send(confirm=True)
    other, spawned = _service(monkeypatch, factory)

    await _correction_refused()
    with pytest.raises(ValueError, match="fixer"):
        await _start(other, issue_spec)
    assert spawned == []
    assert len(fixers.started) == 1


async def test_a_dead_replica_does_not_block_the_task(monkeypatch, issue_spec, factory):
    service, spawned = _service(monkeypatch, factory)
    store = service._store()
    assert await store.claim_fixer(TASK, "dead", -1)  # never renewed

    assert not await service.fixer_works(TASK)
    await _start(service, issue_spec)
    assert spawned == [TASK]


async def test_a_live_claim_is_renewed_past_its_ttl(monkeypatch, issue_spec, factory):
    from server.services import agent_queue, fixer_claim

    monkeypatch.setattr(agent_queue, "TTL_SECONDS", 0.5)
    monkeypatch.setattr(fixer_claim, "_RENEW_SECONDS", 0.1)
    service, _ = _service(monkeypatch, factory)
    claim = await service.claim_fixer(TASK)
    await asyncio.sleep(1.2)
    assert await service.fixer_works(TASK)
    await claim.release()
    assert not await service.fixer_works(TASK)


async def test_a_correction_that_starts_nothing_keeps_no_claim(
    monkeypatch, issue_spec, factory, fixers
):
    service, _ = _service(monkeypatch, factory)
    request = execution.ApplyCorrectionRequest(
        fix_request_md="fix it", confirm=True, tested_sha="not-a-sha"
    )
    result = await execution.apply_task_correction(TASK, request, ACCESS)
    assert result["rejected"] is True
    assert not await service.fixer_works(TASK)


@BACKENDS
async def test_no_claim_while_a_build_runs(monkeypatch, issue_spec, factory, durable):
    service, spawned = _service(monkeypatch, factory if durable else None)
    await _start(service, issue_spec)
    assert spawned == [TASK]
    assert await service.claim_fixer(TASK) is None
    if durable:  # a replica that does not hold the build
        other, _ = _service(monkeypatch, factory)
        assert await other.claim_fixer(TASK) is None


async def test_a_failed_store_refuses(monkeypatch, issue_spec, factory, fixers):
    service, spawned = _service(monkeypatch, factory)
    broken = AsyncMock(side_effect=RuntimeError("store down"))
    monkeypatch.setattr(service._store(), "fixer_claimed", broken)
    monkeypatch.setattr(service._store(), "claim_fixer", broken)

    await _correction_refused()
    with pytest.raises(HTTPException) as refused:
        await execution.start_task(TASK, execution.StartTaskRequest(), ACCESS)
    assert refused.value.status_code == 409
    assert spawned == fixers.started == []


@BACKENDS
async def test_a_hung_fixer_is_cancelled(
    monkeypatch, issue_spec, factory, fixers, durable
):
    from server.services import fixer_claim

    monkeypatch.setattr(fixer_claim, "MAX_FIXER_SECONDS", 0.2)
    service, _ = _service(monkeypatch, factory if durable else None)
    await _send(confirm=True)
    hung = list(correction._BACKGROUND_FIXERS)
    await asyncio.sleep(0.6)
    assert [t.cancelled() for t in hung] == [True]
    assert not await service.fixer_works(TASK)
    correction._BACKGROUND_FIXERS.difference_update(hung)


async def test_a_cancelled_release_still_ends_the_claim() -> None:
    from server.services.fixer_claim import FixerClaim

    ended = asyncio.Event()

    async def slow_release() -> None:
        await asyncio.sleep(0.02)
        ended.set()

    caller = asyncio.create_task(FixerClaim(slow_release).release())
    await asyncio.sleep(0)
    caller.cancel()
    with pytest.raises(asyncio.CancelledError):
        await caller
    await asyncio.wait_for(ended.wait(), 1)


async def test_the_watcher_does_not_merge_under_a_correction(
    monkeypatch, issue_spec, factory, fixers, tmp_path
):
    from server.services import completion_orchestration as co

    service, _ = _service(monkeypatch, factory)
    real = co._task_has_build
    await _send(confirm=True)
    calls: list[list[str]] = []

    def runner(argv, cwd=None, **_kw):
        calls.append(argv)
        return pr_endgame.CmdResult(0, "", "")

    result = await pr_endgame.watch_and_finish(
        owner="o",
        repo="r",
        pr=5,
        auto_merge=True,
        review_fn=lambda: pr_endgame.ReviewState("approved"),
        fix_fn=lambda _f: True,
        worktree=str(tmp_path),
        base_branch="dev",
        runner=runner,
        poll_interval=0,
        max_minutes=0.02,
        busy=lambda: real(TASK),
    )
    assert not [c for c in calls if "merge" in c]
    assert result["reason"] == "paused_timeout"


def _claim_of_task(monkeypatch, hooks: dict) -> dict:
    """The watcher's real claim hook, for TASK (its own build id differs here).

    ``busy`` is left out, so only the claim keeps the two fixers apart.
    """
    from server.services import completion_orchestration as co

    if "claim" not in hooks:  # before #2489
        return {}
    real = co._claim_fixer
    monkeypatch.setattr(co, "_claim_fixer", lambda _id: real(TASK))
    return {"claim": hooks["claim"]}


async def _watch(tmp_path: Path, verdict: str, hooks: dict, fix_fn, rebase=None):
    def runner(argv, cwd=None, **_kw):  # no real git or gh: the merge is refused
        if argv[-1] == "mergeable,mergeStateStatus":  # a real conflict (#2502)
            return pr_endgame.CmdResult(0, '{"mergeable": "CONFLICTING"}', "")
        return pr_endgame.CmdResult(1, "", "conflict")

    return await pr_endgame.watch_and_finish(
        owner="o",
        repo="r",
        pr=5,
        auto_merge=True,
        review_fn=lambda: pr_endgame.ReviewState(verdict),
        fix_fn=fix_fn,
        conflict_fixer=rebase,
        worktree=str(tmp_path),
        base_branch="dev",
        runner=runner,
        poll_interval=0,
        max_minutes=1,
        busy=hooks.get("busy"),
        **({"claim": hooks["claim"]} if "claim" in hooks else {}),
    )


@pytest.mark.parametrize("verdict", ["changes_requested", "approved"])
async def test_the_watcher_starts_no_fixer_next_to_a_correction(
    monkeypatch, issue_spec, factory, fixers, tmp_path, verdict
):
    _service(monkeypatch, factory)
    hooks = await _endgame_hooks(tmp_path)
    await _send(confirm=True)
    touched: list[str] = []
    monkeypatch.setattr(
        pr_endgame,
        "resolve_pr_conflicts",
        lambda *a, **k: (
            touched.append("rebase") or pr_endgame.ConflictResolution(False, [], "x")
        ),
    )
    claim = _claim_of_task(monkeypatch, hooks)
    result = await _watch(tmp_path, verdict, claim, touched.append, lambda *_a: False)
    assert touched == []
    assert result["reason"] == "paused_timeout"


@pytest.mark.parametrize("verdict", ["changes_requested", "approved"])
async def test_a_correction_is_refused_while_the_watcher_fixes(
    monkeypatch, issue_spec, factory, fixers, tmp_path, verdict
):
    service, _ = _service(monkeypatch, factory)
    hooks = _claim_of_task(monkeypatch, await _endgame_hooks(tmp_path))
    loop = asyncio.get_running_loop()
    refused: list[int] = []

    def during(*_a, **_k):
        try:
            asyncio.run_coroutine_threadsafe(_send(confirm=True), loop).result(10)
        except HTTPException as exc:
            refused.append(exc.status_code)

    def rebase(*_a, **_k):
        during()
        return pr_endgame.ConflictResolution(False, [], "fake")

    monkeypatch.setattr(pr_endgame, "resolve_pr_conflicts", rebase)
    cycles: list[int] = []

    def fix_fn(_findings) -> bool:
        cycles.append(1)
        during()
        return True

    result = await _watch(tmp_path, verdict, hooks, fix_fn, lambda *_a: False)

    assert set(refused) == {409}
    assert fixers.started == []
    if verdict == "changes_requested":
        assert len(cycles) == 2  # its own claim does not block its next cycle
        assert result["fix_cycles"] == 2
    else:
        assert result["reason"] == "merge_conflict_unresolved"
    assert not await service.fixer_works(TASK)
    assert (await _send(confirm=True))["started"] is True
