---
status: approved
issue: 2528
author: olafkfreund
---

# Intent: the chart's Redis settings reach the app

## Problem

With `redis.enabled=true` the Helm chart sets `REDIS_URL` and `REDIS_CHANNEL`
on the pod. The web server reads only `APP_`-prefixed names
(`apps/web-server/server/config.py`, `env_prefix="APP_"`), so it starts without
Redis and logs only "Redis pub/sub disabled". Replicas do not share events.
Nothing else in `apps/` reads the plain names.

## Proposed outcome

- **O1.** With `redis.enabled=true` the pod gets the URL and channel under names the app reads.
- **O2.** The default render does not change.
- **O3.** `APP_REDIS_URL` is not passed to agent or build processes. The web
  terminal shell keeps the server's environment, as before.
- **O4.** A URL the Redis client cannot parse does not make event publishing or the terminal mirror raise.
- **O5.** An operator with `redis.enabled=true` is told what changes before upgrading.

## Affected users and systems

Helm installs with `redis.enabled=true`. They have been running without Redis
and will start using it on upgrade. Default installs are not affected.

## Constraints

No cluster access. No new setting, dependency or NetworkPolicy rule. Existing
Secrets keep working unchanged.

## Open questions

None. Decided by the manager on the owner's pre-approval of 2026-12-23:

- The chart changes, not the app: `APP_` is the app's documented prefix.
- The Secret key stays `REDIS_URL`, so no operator has to edit a Secret.
- No automatic egress rule: the chart cannot know the Redis host or port from a
  Secret. In-cluster Postgres is handled the same way, with `extraRules`.
- O3 and O4 are included because this change makes Redis live for the first time.
