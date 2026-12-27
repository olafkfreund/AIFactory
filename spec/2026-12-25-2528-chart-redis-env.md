---
status: approved
issue: 2528
intent: intent/2026-12-25-2528-chart-redis-env.md
---

# Spec: the chart's Redis settings reach the app

## Design

1. `charts/aifactory/templates/deployment.yaml`: rename the two env vars to
   `APP_REDIS_URL` and `APP_REDIS_CHANNEL`. `secretKeyRef.key` stays
   `REDIS_URL`.
2. `apps/backend/core/auth.py`: add `APP_REDIS_URL` to
   `_AGENT_ENV_DENY_EXACT`, next to `APP_DATABASE_URL`. The URL may carry a
   password, and a holder can publish UI events. No backend code reads it.
   Plain `REDIS_URL` stays allowed: a denied name is also skipped from `.env`
   files and dropped by value, and projects under build use it for their own
   Redis. After item 1 the chart no longer puts it on the pod.
3. `apps/web-server/server/websockets/event_bus.py`, `publish_event`: move the
   `_get_redis_publisher()` call inside the existing `try`. redis-py raises
   `ValueError` for `host:port` without a scheme, which today's code would raise
   into every caller once the URL is read. The subscriber loops already catch it.
4. `apps/web-server/server/rmux/redis_transport.py`, `_get_client`: return None
   when `from_url` raises `ValueError`. `get_pane`, `publish_pane_bytes`,
   `register_pane`, `unregister_pane` and `list_panes` call it outside their
   `try`. The URL is not logged.
5. `apps/web-server/server/main.py`: the "disabled" log line names
   `APP_REDIS_URL`, not `REDIS_URL`.
6. Documentation: `docs/docs/concepts/multi-replica.md` (also its smoke check and
   its ERROR/DEBUG sentence, which did not match the code), the `values.yaml`
   comment and `CHANGELOG.md`. The guide and `values.yaml` no longer say that
   Sentinel or Cluster URLs work (the code only calls `from_url`), the guide
   says to percent-encode the password and names the 5 s wait under "Redis
   becomes unreachable", and `values.yaml` says WARNING, not ERROR, for
   reconnect attempts.

### What an existing `redis.enabled=true` install gets on upgrade

- Each replica subscribes, and publishes UI events to Redis.
- Live terminal output of tasks and the pane index (`aifactory:rmux:*`) go to
  Redis too. `redis.channel` does not separate those keys on a shared Redis.
- Redis unreachable: startup and local delivery still work, the subscriber
  retries with backoff, and each `publish_event` waits for the connect timeout
  (measured: 5.0 s against a port that drops packets, redis-py 8.2.1; the image
  locks 8.1.0).
- `networkPolicy.enabled` is true by default and allows egress on DNS and public
  443 only. Without an `extraRules` entry, a Redis on 6379 is that case. So the
  upgrade itself can create it.
- Events are published inline (for example `claude_provider.py` awaits
  `broadcast_event` per text block). With Redis blocked, streamed text and build
  progress advance about one piece per 5 s. The egress rule must be in place
  before the upgrade.
- A new chart with an older image: the image reads `APP_REDIS_URL` but does not
  hide it from agent processes. Upgrade the image before or with the chart.
- URL without a scheme: no cross-replica delivery; with item 3 nothing raises
  from publishing.
- A password with an unencoded `/`, `#` or `?` does not parse either. The
  subscriber's WARNING traceback can then show part of the password. The guide
  says to percent-encode; the logging is not changed.

## Alternatives rejected

- App reads the plain names too (`validation_alias`): two names for one setting.
- Chart sets both names: keeps a name nothing reads.
- Chart adds an egress rule for 6379: opens a port to hosts the chart cannot
  name.
- Publishing in a background task: a larger change to the event bus; the delay
  only occurs while Redis is unreachable.
- A 1 s publisher timeout: streaming would still crawl (one piece per second).
  The operator is told to open egress first instead.

## Risks

- An install with a blocked or dead Redis, harmless until now, gets slow event
  publishing. Covered by the changelog and guide, not by code.
- Someone who set `APP_REDIS_URL` by hand: the chart has no `extraEnv`, so there
  is no duplicate from chart values.
- A child process that relied on the chart's plain `REDIS_URL` in the server's
  environment (the AIFactory Redis) no longer gets it. No code in `apps/` reads
  it.

## Verification

- O1: render test: the names added by `redis.enabled=true` are fields of
  `Settings` with the `APP_` prefix, for both URL sources.
- O2: the SHA-256 of the default render is the same before and after.
- O3: `is_denied_env_key` is true for `APP_REDIS_URL` and false for `REDIS_URL`.
- O4: `publish_event`, `get_pane` and `publish_pane_bytes` with `redis:6379` return.
- O5: the changelog entry and the guide section.
