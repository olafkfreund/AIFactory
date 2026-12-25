"""Orphan-task detection.

The test that matters most is the one asserting a `human_review` task is NEVER
stale, however old. Reaping on age alone would destroy real work waiting for a
person -- three tasks on the live board had waited 19, 28 and 38 hours
legitimately when this was written, alongside one genuine orphan at 27 hours.
Age alone cannot tell those apart; ownership can.
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

_WEB_SERVER = Path(__file__).resolve().parents[1]
if str(_WEB_SERVER) not in sys.path:
    sys.path.insert(0, str(_WEB_SERVER))

from server.services.stale_tasks import (  # noqa: E402
    DEFAULT_STALE_AFTER,
    REAPED_STATUS,
    TERMINAL_STATES,
    find_stale,
    is_reapable,
    summarise,
)

_NOW = datetime(2026, 7, 29, 12, 0, 0, tzinfo=UTC)


def _task(status: str, hours_ago: float, task_id: str = "p:001-x") -> dict:
    return {
        "id": task_id,
        "status": status,
        "phase": "planning",
        "updated_at": (_NOW - timedelta(hours=hours_ago)).isoformat(),
    }


def test_human_review_is_never_stale_however_old() -> None:
    """The single most important behaviour here.

    A person has not looked yet. That is not a fault, and a reaper that
    "fixes" it destroys work nobody agreed to abandon.
    """
    for age in (5, 38, 24 * 30):
        assert find_stale([_task("human_review", age)], now=_NOW) == []


def test_machine_owned_task_gone_quiet_is_stale() -> None:
    """The real case: in_progress, no worker, 27 hours of silence."""
    stale = find_stale([_task("in_progress", 27)], now=_NOW)
    assert len(stale) == 1
    assert stale[0].status == "in_progress"
    assert 26.9 < stale[0].idle_hours < 27.1
    # The reason must name the evidence, not just assert a verdict.
    assert "27.0h" in stale[0].reason()
    assert "machine-owned" in stale[0].reason()


def test_a_queued_task_is_never_stale_however_old() -> None:
    """No worker, so nothing died.

    A backlog task's age measures queue depth, not failure. Reaping one
    cancels work that was waiting its turn -- the first version of this did
    exactly that, and wanted to cancel three real queued tasks on the live
    board because the cluster had been busy.
    """
    for status in ("backlog", "queued"):
        for age in (5, 425, 24 * 90):
            assert find_stale([_task(status, age)], now=_NOW) == [], status
        assert not is_reapable(status)


def test_recent_machine_task_is_left_alone() -> None:
    """A slow build is not an orphan."""
    assert find_stale([_task("in_progress", 0.5)], now=_NOW) == []


def test_boundary_is_inclusive_so_a_stall_cannot_hover_below_it() -> None:
    hours = DEFAULT_STALE_AFTER.total_seconds() / 3600
    assert len(find_stale([_task("in_progress", hours)], now=_NOW)) == 1
    assert find_stale([_task("in_progress", hours - 0.01)], now=_NOW) == []


def test_terminal_states_are_never_stale() -> None:
    for status in ("done", "completed", "failed", "cancelled"):
        assert find_stale([_task(status, 999)], now=_NOW) == []


def test_unknown_status_is_not_reaped() -> None:
    """A status the reaper was never taught about must survive it.

    Guessing wrong in this direction deletes live work; guessing wrong in the
    other merely leaves an orphan visible, which is what we had anyway.
    """
    assert not is_reapable("some_future_state")
    assert find_stale([_task("some_future_state", 999)], now=_NOW) == []


def test_unparseable_timestamp_is_not_evidence_of_death() -> None:
    bad = {"id": "p:001", "status": "in_progress", "updated_at": "not-a-date"}
    assert find_stale([bad], now=_NOW) == []


def test_mixed_board_picks_only_the_orphan() -> None:
    """Modelled on the live board that prompted this."""
    board = [
        _task("in_progress", 27, "p:089-memory-chain-probe-three"),
        _task("human_review", 19, "p:090-memory-chain-probe-four"),
        _task("human_review", 28, "p:088-memory-chain-probe-two"),
        _task("human_review", 38, "p:087-memory-chain-probe"),
    ]
    stale = find_stale(board, now=_NOW)
    assert [s.task_id for s in stale] == ["p:089-memory-chain-probe-three"]


def test_summary_states_what_it_did() -> None:
    stale = find_stale([_task("in_progress", 27)], now=_NOW)
    dry = summarise(stale, dry_run=True)
    assert dry["action"] == "reported" and dry["stale_count"] == 1
    wet = summarise(stale, dry_run=False)
    # The report must name the status actually written, or a caller reading
    # it learns the wrong thing about the board.
    assert wet["action"] == f"marked {REAPED_STATUS}"
    # A caller must be able to act on the report without re-deriving anything.
    assert wet["tasks"][0]["reason"]


def test_the_route_module_imports() -> None:
    """Import the ROUTE, not just the pure helper it wraps.

    The first version of this change imported `resolve_project_path` from
    task_service.py when it lives in projects.py. Every test in the repository
    failed, because a bad import in any registered route breaks app startup --
    and none of them named the route, so the cause was three screens of
    identical ImportErrors away from the file that caused it.

    Testing only the pure module could not catch that: the pure module has no
    such imports. This asserts the wiring, which is the part that broke.
    """
    # importorskip skips on a MISSING PACKAGE (an environment gap) but lets a
    # wrong NAME surface as ImportError, which is the bug this test exists for.
    stale = pytest.importorskip("server.routes.stale")

    assert stale.router is not None
    assert any(
        getattr(r, "path", "") == "/api/maintenance/stale-tasks"
        for r in stale.router.routes
    )


def test_the_route_is_not_shadowed_by_another_router() -> None:
    """Assert which route the APP resolves, not what the handler returns.

    The first version of this lived at /api/tasks/stale. tasks.py mounts
    `@router.get("/{task_id}")` under an /api/tasks prefix and is registered
    first, so FastAPI matched "stale" as a task id and the deployed endpoint
    answered `400 Invalid task ID format`. It was live and broken.

    Two earlier attempts at this test were useless: checking the ROUTER
    contains the path (the router was fine, the app's ordering was not), and
    checking the RESPONSE (both paths return 500 here for want of a workspace,
    so the assertion held either way). Resolution is the thing that broke, so
    resolution is what this asserts.
    """
    # importorskip rather than try/except+skip: it returns the module, so there
    # is no code path where the name is unbound. CodeQL flagged the earlier
    # form as py/uninitialized-local-variable because it does not model
    # pytest.skip as terminating - and it was right that the path existed.
    main = pytest.importorskip("server.main")

    app = main.create_app()
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/api/maintenance/stale-tasks",
        "headers": [],
        "root_path": "",
    }
    matched = [
        r
        for r in app.router.routes
        if r.matches(scope)[0].value >= 2  # Match.FULL
    ]
    assert matched, "no route resolves /api/maintenance/stale-tasks"
    # The FIRST match is what the app dispatches to.
    assert matched[0].endpoint.__name__ == "report_stale", (
        f"shadowed by {matched[0].path} -> {matched[0].endpoint.__name__}"
    )


def test_endpoint_requires_no_undocumented_query_parameter() -> None:
    """The third distinct wiring failure in this feature, so it gets a test.

    `require_task_access` is task-scoped: it reads a `task_id`, and on a path
    that has no such path parameter FastAPI promotes it to a REQUIRED QUERY
    parameter. The deployed endpoint answered

        422 {"loc": ["query", "task_id"], "msg": "Field required"}

    and could not be called at all. It was registered, resolvable, and unusable
    -- which no test asserting registration or resolution could see.

    Asserts against the schema the app generates, so it covers parameters
    contributed by dependencies rather than only those written in the signature.
    """
    main = pytest.importorskip("server.main")

    schema = main.create_app().openapi()
    params = schema["paths"]["/api/maintenance/stale-tasks"]["get"].get(
        "parameters", []
    )
    required = {p["name"] for p in params if p.get("required")}
    assert required == set(), f"endpoint demands query parameters: {sorted(required)}"


def test_reaping_actually_writes_both_stores(tmp_path: Path) -> None:
    """The reap must CHANGE something, and change it in both places.

    The first implementation logged, appended the id to a `reaped` list, and
    returned `"action": "marked failed"` -- while writing nothing at all. It
    reported success and left the task exactly as it found it, which is the
    precise defect this whole feature exists to detect.

    Both stores matter: implementation_plan.json is what the task list renders
    from, task_control.json is authoritative for the board column (#259).
    Writing one and not the other leaves them disagreeing.
    """
    stale_mod = pytest.importorskip("server.routes.stale")

    spec = tmp_path / "001-orphan"
    spec.mkdir(parents=True)
    (spec / "implementation_plan.json").write_text(
        json.dumps({"status": "in_progress", "title": "orphan"})
    )

    stale_mod._mark_cancelled(spec, "orphaned: no worker for 27h")

    plan = json.loads((spec / "implementation_plan.json").read_text())
    assert plan["status"] == "cancelled", "plan file still says in_progress"
    assert "orphaned" in plan["reviewReason"]

    control = json.loads((spec / "task_control.json").read_text())
    assert control["status"] == "cancelled", "control store still says in_progress"
    assert control.get("updatedBy") == "stale-task-reaper"


def test_reaped_status_is_terminal_so_it_is_not_reaped_twice() -> None:
    """A reaped task must not come back round the loop.

    If the status written were still machine-owned, every sweep would re-reap
    the same tasks forever and the report would never settle.
    """
    assert REAPED_STATUS in TERMINAL_STATES
    assert not is_reapable(REAPED_STATUS)


def test_cron_defaults_to_report_only_and_fails_closed_on_a_typo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Unset, empty, or misspelt all mean dry-run.

    REAPER_DRY_RUN=flase must not write. The cost is asymmetric: a typo that
    reports is a wasted run, a typo that writes cancels live tasks.
    """
    cron = pytest.importorskip("server.services.stale_reaper")
    monkeypatch.delenv("REAPER_DRY_RUN", raising=False)
    assert cron.dry_run() is True
    for value in ("", "true", "flase", "0", "no"):
        monkeypatch.setenv("REAPER_DRY_RUN", value)
        assert cron.dry_run() is True, f"{value!r} must not enable writing"
    # Only the word itself turns it on -- case and surrounding space are
    # normalised, because "FALSE" in a Helm value is the same intent.
    for value in ("false", "False", "  FALSE  "):
        monkeypatch.setenv("REAPER_DRY_RUN", value)
        assert cron.dry_run() is False, f"{value!r} should enable writing"


def test_cron_hours_survives_a_junk_value(monkeypatch: pytest.MonkeyPatch) -> None:
    """A bad threshold must fall back, not crash the sweep.

    Reading it as 0 would be far worse: every machine-owned task would be
    'idle longer than 0h' and the whole board would be reaped.
    """
    cron = pytest.importorskip("server.services.stale_reaper")
    monkeypatch.setenv("REAPER_STALE_HOURS", "soon")
    assert cron.stale_hours() == DEFAULT_STALE_AFTER.total_seconds() / 3600
    monkeypatch.setenv("REAPER_STALE_HOURS", "12")
    assert cron.stale_hours() == 12


def test_cron_exits_nonzero_when_a_reap_failed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A CronJob that goes green while orphans pile up is the original bug."""
    cron = pytest.importorskip("server.services.stale_reaper")
    monkeypatch.setenv("DATABASE_URL", "postgresql://unused")

    async def _failed(**_: object) -> dict[str, object]:
        return {"stale_count": 1, "failed_to_reap": ["x: EACCES"]}

    async def _clean(**_: object) -> dict[str, object]:
        return {"stale_count": 0}

    monkeypatch.setattr(cron, "sweep", _failed)
    assert cron.main() == 1
    monkeypatch.setattr(cron, "sweep", _clean)
    assert cron.main() == 0


def test_loop_is_off_unless_switched_on(monkeypatch: pytest.MonkeyPatch) -> None:
    reaper = pytest.importorskip("server.services.stale_reaper")
    monkeypatch.delenv("AIFACTORY_STALE_REAPER", raising=False)
    assert reaper.reaper_enabled() is False
    for value in ("true", "1", "yes", "TRUE"):
        monkeypatch.setenv("AIFACTORY_STALE_REAPER", value)
        assert reaper.reaper_enabled() is True, value


def test_a_zero_threshold_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """REAPER_STALE_HOURS=0 would reap the entire board.

    Every machine-owned task is idle longer than zero hours, so a stray 0 --
    or a negative from a bad template -- turns the reaper into a delete-all.
    """
    reaper = pytest.importorskip("server.services.stale_reaper")
    default = DEFAULT_STALE_AFTER.total_seconds() / 3600
    for junk in ("0", "-1", "soon", ""):
        monkeypatch.setenv("REAPER_STALE_HOURS", junk)
        assert reaper.stale_hours() == default, junk
    monkeypatch.setenv("REAPER_STALE_HOURS", "12")
    assert reaper.stale_hours() == 12


def test_the_loop_actually_sweeps_and_actually_stops(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The wiring, not the helpers.

    A loop that is registered but never ticks looks identical to one that
    works: the log is quiet either way, because a quiet board also produces
    no output. So count the ticks.

    Driven with asyncio.run rather than a pytest.mark.asyncio marker. The
    marker is the house idiom, but it degrades to an UNKNOWN MARK when the
    plugin is missing, and an async test body that is never awaited is the
    same false green this whole feature exists to catch. asyncio.run needs
    no plugin.
    """
    reaper = pytest.importorskip("server.services.stale_reaper")
    ticks = 0

    async def _count() -> dict:
        nonlocal ticks
        ticks += 1
        return {"stale_count": 0}

    monkeypatch.setattr(reaper, "sweep_once", _count)
    monkeypatch.setenv("REAPER_INTERVAL_SECONDS", "0.01")

    async def drive() -> None:
        stop = asyncio.Event()
        task = asyncio.create_task(reaper.reaper_loop(stop=stop))
        await asyncio.sleep(0.05)
        assert ticks >= 2, f"loop did not sweep repeatedly (ticks={ticks})"

        stop.set()
        await asyncio.wait_for(task, timeout=2)
        settled = ticks
        await asyncio.sleep(0.05)
        assert ticks == settled, "loop kept running after stop"

    asyncio.run(drive())


def test_a_failing_sweep_does_not_kill_the_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One bad tick must not silently end the schedule for the pod's lifetime."""
    reaper = pytest.importorskip("server.services.stale_reaper")
    calls = 0

    async def _explode() -> dict:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OSError("disk gone")
        return {"stale_count": 0}

    monkeypatch.setattr(reaper, "sweep_once", _explode)
    monkeypatch.setenv("REAPER_INTERVAL_SECONDS", "0.01")

    async def drive() -> None:
        stop = asyncio.Event()
        task = asyncio.create_task(reaper.reaper_loop(stop=stop))
        await asyncio.sleep(0.05)
        stop.set()
        await asyncio.wait_for(task, timeout=2)

    asyncio.run(drive())
    assert calls >= 2, "loop died on the first failing tick"


@pytest.fixture
def non_utc_local_tz(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Force local time to UTC+9 so a naive-local clock is 9h off UTC."""
    monkeypatch.setenv("TZ", "JST-9")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.mark.usefixtures("non_utc_local_tz")
def test_route_clock_is_utc_so_fresh_task_is_not_stale_off_utc() -> None:
    """#1624: updated_at is aware UTC since #1619; a naive-local _now() made a
    1h-old task look 10h idle on any host east of UTC and reaped live work."""
    assert time.localtime().tm_gmtoff == 9 * 3600  # fixture took effect
    stale = pytest.importorskip("server.routes.stale")  # pattern at :149

    def task(hours_ago: float) -> dict[str, str]:
        ts = (datetime.now(UTC) - timedelta(hours=hours_ago)).isoformat()
        return {"id": "p:001-x", "status": "in_progress", "updated_at": ts}

    now = stale._now()
    assert find_stale([task(1)], now=now, stale_after=timedelta(hours=2)) == []
    # Positive control: proves the [] above is not vacuous.
    assert len(find_stale([task(3)], now=now, stale_after=timedelta(hours=2))) == 1
