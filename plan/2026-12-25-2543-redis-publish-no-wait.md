---
status: approved
issue: 2543
spec: spec/2026-12-25-2543-redis-publish-no-wait.md
tiers:
  1: "heavy - concurrency: a background task and state shared by concurrent publishes"
  2: "light - changelog and guide"
reviewers:
  - agy  # plan review; step 1 is heavy
  - agy  # diff review; provider other than the implementer
files:
  - intent/2026-12-25-2543-redis-publish-no-wait.md
  - spec/2026-12-25-2543-redis-publish-no-wait.md
  - plan/2026-12-25-2543-redis-publish-no-wait.md
  - apps/web-server/server/websockets/event_bus.py
  - tests/test_event_bus_redis_down.py
  - tests/test_event_bus.py
  - CHANGELOG.md
  - docs/docs/concepts/multi-replica.md
dependencies: []
---

# Plan: stop waiting for an unreachable Redis (#2543)

With a Redis address set but unreachable, `publish_event` awaits the publish
on every call and each one fails only after redis-py's 5 s default. Measured
on `dev`: 5.2, 5.0, 5.0, 5.0 s. With the change: 5.2, 0.0, 0.0, 0.0 s.

Start after #2528 is merged: it moves the `try` in `publish_event` and edits
the same guide and changelog. Line numbers below are with #2528 applied.

Decisions (Decided by the manager on the owner's pre-approval of 2026-12-23):
the first failed publish, and any already waiting when it fails, may take 5 s;
events published while Redis is down
are not replayed to other replicas; the retry pause is a 5 s constant, not a
setting; the terminal pane mirror is left as it is.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 After one failed connection, publishing returns at once | `test_black_hole_address_delays_only_the_first_event`, `test_outage_is_logged_once_and_recovery_once` | pre-merge |
| O2 Local pages get every event exactly once | the same two tests (page counts 6 and 15) | pre-merge |
| O3 One line when down, one when back, per direction | `test_outage_is_logged_once_and_recovery_once`, `test_subscriber_failure_does_not_stop_publishing` | pre-merge |
| O4 Fan-out resumes without a restart | the same two tests | pre-merge |
| One attempt per pause, none during it | `test_outage_is_logged_once_and_recovery_once` (pause 60 s) | pre-merge |
| Only an unreachable Redis stops publishing | `test_a_refused_publish_does_not_stop_publishing`, `test_subscriber_failure_does_not_stop_publishing` | pre-merge |
| Shutdown leaves no background attempt | `test_shutdown_cancels_the_background_attempt` | pre-merge |

## Steps

1. Test first, then the code.
   - In `tests/test_event_bus.py`,
     `test_publish_event_swallows_redis_publish_failure` now marks Redis down,
     which would make the next publish in the same process skip the inline
     send: `monkeypatch.setattr(event_bus, "_redis_is_down", False,
     raising=False)` there, so the flag is restored after the test.
   - New `tests/test_event_bus_redis_down.py`, five tests: a real listening
     socket that never answers, with `socket_timeout=0.3` in the URL; a
     stand-in publisher that fails, then works, with the pause at 60 s and
     `_redis_retry_at` set to 0 to end it; a publisher that raises
     `ResponseError` or `MaxConnectionsError` (one
     test, two cases); a stand-in subscriber that fails, then subscribes; and
     shutdown with a hung attempt, which must be cancelled and finished when
     `stop_redis_subscriber` returns. Bound each publish with `asyncio.wait_for`,
     or old code hangs the last test. Reset `_redis_publisher`,
     `_redis_is_down`, `_redis_retry_at`, `_redis_probe`,
     `_redis_subscriber_task`, `_redis_subscription_lost` and `_clients` with
     `monkeypatch` so state does not leak between tests.
   - `apps/web-server/server/websockets/event_bus.py`:
     - line 19, module docstring: say that after a failure publishing does not
       wait; add `import time`.
     - line 403, next to the backoff constants: `_REDIS_RETRY_PAUSE = 5.0`,
       `_redis_is_down = False`, `_redis_retry_at = 0.0`,
       `_redis_probe: asyncio.Task[None] | None = None`,
       `_redis_subscription_lost = False`.
     - new `_send_to_redis(client: Any, channel, envelope)`: publish. On
       `redis.exceptions.MaxConnectionsError` log DEBUG and return, marking nothing; on
       `ResponseError` log DEBUG and `_mark_redis_up()`; on
       any other exception `_mark_redis_down()`; else `_mark_redis_up()`.
     - new `_mark_redis_down()` (sets the retry time to now plus the pause;
       WARNING with traceback only on the change, else DEBUG) and
       `_mark_redis_up()` (INFO "Redis is back: reachable again", only on the
       change).
     - `publish_event` (371-393): if not down, await `_send_to_redis`; else,
       if the retry time has passed and `_redis_probe` is None or done, set
       `_redis_probe = asyncio.create_task(_send_to_redis(...))`. Keep the
       client creation and serialising inside the existing `try`, so a bad
       URL or payload still never reaches the caller.
     - `stop_redis_subscriber` (448): cancel `_redis_probe`, wait for it with
       `await asyncio.wait([...])` (before the publisher is closed), drop it,
       clear `_redis_is_down` and `_redis_subscription_lost`. No reset of
       `_redis_retry_at`: it is read only while `_redis_is_down`.
     - `_subscriber_loop` (483-498): do not call `_mark_redis_down/up`. In
       `except`, replace the per-retry WARNING by one WARNING "Redis
       subscription lost" (with traceback) when `_redis_subscription_lost`
       turns true, and a DEBUG line with the backoff. After subscribing, if it
       was true, clear it and log INFO "Redis subscription restored".
   Verify: `pytest tests/test_event_bus_redis_down.py tests/test_event_bus.py`.
   Deps: none
   Traps: keep the task reference in `_redis_probe` (ruff RUF006). Assert on
   "Redis is back", not "is back": the warning also contains "is back".
   The test must yield once before counting the background attempt.
   Skills: none
2. `CHANGELOG.md`, under `[Unreleased]` / `Fixed`:
   - after the #2528 line: events no longer wait about five seconds each when
     Redis is unreachable (publishes already waiting when it stops
     answering still do); the log says once when sending or receiving fails
     and once when it works again (#2543);
   - in the #2528 line: replace "each published event waits about 5 seconds,
     so ... crawl" by "events do not reach the other replicas (see #2543)".

   `docs/docs/concepts/multi-replica.md`:
   - the NetworkPolicy bullet (111): with Redis blocked, events do not reach
     the other replicas; publishes already waiting when it stops
     answering wait about 5 s, later ones do not. Keep the instruction to add the egress rule before upgrading;
   - delete the bullet "If Redis does not answer at all ... each published
     event waits about 5 s" (149);
   - "Check after the upgrade" (125): expect no `Redis subscription lost` or
     `Redis is unreachable` warnings (the old `subscriber dropped` text is
     gone);
   - "Redis becomes unreachable mid-session" (143) and "Redis unreachable at
     startup" (153): the four log lines, that publishes already waiting when
     Redis stops answering wait about 5 s and later ones do not, that a
     connection which goes silent without an error may not be reported by the
     subscriber, the background attempt at least 5 s after a failure,
     that events published before it succeeds are not sent to other replicas,
     and that each replica receives again when its subscriber reconnects,
     within 30 s.
   Verify: `grep -n "5 s\|5 second" docs/docs/concepts/multi-replica.md CHANGELOG.md`
   shows no line saying that each event waits, and
   `grep -rn 'subscriber dropped' docs/docs apps --include=*.md --include=*.py`
   shows nothing.
   Deps: 1
   Traps: none
   Skills: none

## Tests

Through `t2.sh` (temporary HOME), one process at a time:

- `pytest tests/test_event_bus_redis_down.py tests/test_event_bus.py
  tests/rmux/test_redis_transport.py tests/test_redis_ws_fanout_integration.py
  tests/test_ws_org_routing.py tests/test_ws_task_access.py
  tests/test_ws_all_task_access.py tests/test_tracing.py
  tests/test_ws_acw_auth.py`. On the trial copy (`origin/dev` 0e7071c9, which
  has #2528, plus this change): 158 passed, 2 skipped. The new file and
  `test_event_bus.py` also pass with redis-py 8.1.0, the lock file's pin.
- Without the code change, the new file and `test_event_bus.py`: 4 failed,
  19 passed (in the new file the two refused-publish cases pass, because old
  code also carries on from them).
- `ruff check` and `ruff format --check` on the three Python files.

## Rollback

Revert the commit. No stored data or setting changes.

## Deviations

- Step 1: the state of the Redis connection is one small object (`_RedisState`) instead of four module variables, which the lint gate counts against the file; behaviour is unchanged.

## Evidence

- 1 red: `pytest tests/test_event_bus_redis_down.py tests/test_event_bus.py` with dev's event_bus.py, before the state object → 4 failed, 19 passed
- 1: `pytest tests/test_event_bus_redis_down.py tests/test_event_bus.py tests/rmux/test_redis_transport.py tests/test_redis_ws_fanout_integration.py tests/test_ws_*.py tests/test_tracing.py` → 158 passed, 2 skipped
- 1: `python scripts/ratchet_lint.py` with ruff and mypy → 0 regressed
- 2: CHANGELOG.md
- 2: docs/docs/concepts/multi-replica.md
- O1: `pytest tests/test_event_bus_redis_down.py -k black_hole` → passed in the run above
- O2: `pytest tests/test_event_bus_redis_down.py` → passed in the run above (page counts 6 and 15)
- O3: `pytest tests/test_event_bus_redis_down.py -k "logged_once or subscriber_failure"` → passed in the run above
- O4: `pytest tests/test_event_bus_redis_down.py -k "logged_once or subscriber_failure"` → passed in the run above

## Review triage

- agy-plan r1: 3 findings
- agy-plan r1 F1 swallow test leaves Redis marked down => fixed (tests/test_event_bus.py)
- agy-plan r1 F2 no test for the one-probe guard => rejected: test_outage_is_logged_once_and_recovery_once already publishes four times while the background attempt is in flight and asserts two calls; with the guard removed it fails with 'assert 5 == 2'
- agy-plan r1 F3 stop does not await the probe before close, nor reset the retry time => fixed (apps/web-server/server/websockets/event_bus.py); the retry-time reset part is rejected: it is read only while _redis_is_down is true, and _mark_redis_down writes it first. The probe was already cancelled before close, but stop could return with it unfinished; the tightened shutdown test failed on that
- agy-diff r1: 3 findings
- agy-diff r1 F1 an event during shutdown can start a new background attempt => fixed (apps/web-server/server/websockets/event_bus.py; tests/test_event_bus_redis_down.py::test_an_event_during_shutdown_starts_no_new_attempt)
- agy-diff r1 F2 the two refusals are not tested while Redis is marked down => fixed (tests/test_event_bus_redis_down.py::test_an_answer_ends_the_outage_a_full_pool_does_not)
- agy-diff r1 F3 a full pool during an outage does not lengthen the pause => rejected: the spec leaves the state alone in that case, and nothing else uses the pool while Redis is down
