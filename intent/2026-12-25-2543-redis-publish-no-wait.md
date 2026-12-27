---
status: approved
issue: 2543
author: olafkfreund
---

# Intent: an unreachable Redis does not slow down published events (#2543)

## Problem

When a Redis address is set but cannot be reached, every published event
waits about five seconds. Builds publish many events, so the portal gets slow
and status changes come late.

Measured on current `dev` with `redis` 8.2.1, against a local port that drops
the connection attempt and one that accepts and never answers: each
`publish` fails after 5.0 s, the client's default timeout. Four
`publish_event` calls in a row took 5.2, 5.0, 5.0 and 5.0 s.

The cause: `publish_event` (`apps/web-server/server/websockets/event_bus.py`)
delivers to this replica's pages and then awaits the Redis publish, every
time, with no memory that the last one failed. The subscriber loop also logs
a WARNING with a traceback on every retry.

## Proposed outcome

- **O1.** After one failed connection, publishing an event returns at once
  while Redis stays unreachable.
- **O2.** Pages on the same replica get every event exactly once, during the
  outage and when Redis comes back.
- **O3.** The log says once that Redis is unreachable and once that it is
  back, for each direction: sending and receiving. No line per event or retry.
- **O4.** When Redis is reachable again, events reach the other replicas
  without a restart.

## Affected users and systems

Portal users and builds on installs with a Redis address set
(`redis.enabled=true` in the chart, which #2528 makes work).

## Constraints

- Merges after #2528, which changes the same function.
- No new dependency and no new setting.
- Fan-out to other replicas stays at-most-once: no replay.

## Open questions

None. Decided by the manager on the owner's pre-approval of 2026-12-23:

- The first failed publish may still take the five seconds, and so may any
  publish already waiting when it fails; later ones must not wait.
- Events published while Redis is marked down are not sent to other replicas,
  including those in the few seconds after it is back and before a retry
  succeeds.
- The terminal pane mirror (`rmux/redis_transport.py`) is not changed: it
  already publishes in its own task and blocks nobody.
