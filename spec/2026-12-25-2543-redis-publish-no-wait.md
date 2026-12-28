---
status: approved
issue: 2543
intent: intent/2026-12-25-2543-redis-publish-no-wait.md
---

# Spec: stop waiting for an unreachable Redis (#2543)

## Design

All in `apps/web-server/server/websockets/event_bus.py`.

- One module flag says whether publishing is down. Only a publish sets it: a
  connection error, a timeout or any other error except two. A server reply
  (`redis.exceptions.ResponseError`) means Redis is reachable: it clears the
  flag. A full connection pool (`MaxConnectionsError`) says nothing about
  Redis: it leaves the flag alone. In both cases only that event is lost,
  logged at DEBUG as today. A successful publish also clears the flag. Only
  the change logs: WARNING "Redis is unreachable", INFO "Redis is back:
  reachable again".
- `publish_event` delivers locally first, as now. While the flag is clear it
  awaits the publish, as now, so order is unchanged.
- While the flag is set it does not wait. At least 5 s after the last failure
  it starts one background task that publishes the current event. No second
  task starts while one runs. Its success clears the flag. Other events are
  not sent to Redis.
- The subscriber never touches that flag: it can fail while publishing works
  (a dropped pub/sub connection, a local delivery error). It has its own flag,
  used only for logging: WARNING "Redis subscription lost", INFO "Redis
  subscription restored". If Redis is unreachable at startup the first publish
  waits 5 s, as does any publish already waiting when the first one fails; the
  intent allows both.
- `stop_redis_subscriber` cancels the background task, waits for it to finish
  before it closes the publisher, and clears both flags. The retry time needs
  no reset: it is read only while Redis is marked down.

Echo suppression and local delivery do not change, so nothing is doubled.

## Alternatives rejected

- Publish every event from a queue and a worker task: no caller would ever
  wait, but it needs a bound, a drop rule and shutdown draining.
- Shorter client timeouts: every event still waits, only less.
- Pause and then retry inside the call: one caller per pause still waits 5 s.
- A breaker library: a new dependency for one flag.

## Risks

- One publish that cannot reach Redis, including a single slow reply past the
  timeout, stops cross-replica publishing for at least 5 s. The publisher
  client does not retry (0 retries in redis-py 8.1.0 and 8.2.1).
- Publishing recovers only through the next event after the pause. With no
  events nothing is missed.
- "Redis is back" means this replica can publish. Each other replica receives
  again when its own subscriber reconnects, within 30 s.
- If Redis allowed PUBLISH but refused SUBSCRIBE, the two subscriber lines
  would repeat with each retry. Publishing is not affected.

- The pool holds 100 connections (redis-py 8.1.0 and 8.2.1). Events beyond
  that in one burst are not sent to other replicas, as today.
- The subscriber reads with no timeout, so a connection that goes silent
  without an error may not be noticed or logged. This is not new.
- The 5 s bound is redis-py's default in 8.1.0 (the image) and 8.2.1.
  `requirements.txt` also allows 5.0, which has no default socket timeout.

## Verification

- O1: a test against a silent local port; later publishes take under 0.1 s.
- O2: the same tests count what a local page received.
- O3: tests with stand-ins that go down and come back count the log lines for
  sending and for receiving.
- O4: the same tests see the event sent after Redis comes back.
- A refused publish and a failing subscriber do not stop publishing.
