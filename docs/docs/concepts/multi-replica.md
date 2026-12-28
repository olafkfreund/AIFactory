---
title: Multi-replica deployment
sidebar_position: 10
---

# Multi-replica deployment

> *Scale AIFactory's web pod beyond one replica without losing real-time WebSocket events. Opt-in via Redis pub/sub.*

Single-replica AIFactory is the default — laptop installs, dev environments, and small pilots run one pod and everything Just Works. When you need to scale (more concurrent users, more in-flight tasks, HA across nodes), the chart originally had a hard `replicaCount: 1` pin: starting a second pod would make WebSocket events fire on one pod and disappear from the others.

An opt-in Redis pub/sub bridge that fan-outs events across all replicas. With Redis on, you can scale to `replicaCount: N` (or enable the HPA up to `maxReplicas: N`) and every replica's WebSocket clients receive every event — regardless of which replica fired it.

## Concurrency model (RFC-0016 / RFC-0017)

Event fan-out is necessary but not sufficient for true concurrency. Three further pieces make the control plane safe to run as `replicaCount: N` and able to run many builds at once:

- **Durable, shared job-state (RFC-0016).** The admission cap, the FIFO queue and the running set are stored in **Postgres**, not in process memory, with a per-service advisory lock that serializes the admission decision across every replica. Two replicas can't both think they're under the cap and over-admit. This is opt-in: the durable store activates only when a real shared `DATABASE_URL` is configured — single-instance SQLite installs are unchanged.
- **Admission control + queue (RFC-0016).** A concurrency cap with a FIFO queue in front of it. Submit more work than the cap allows and the overflow queues, so the cluster is never overwhelmed. With the queue durable, **KEDA** can scale the deployment on queue depth (we have proven a 1→3 scale-out under load).
- **Redis-backed rmux transport (RFC-0017 #681).** The live console used to assume the build ran as a subprocess of the pod your websocket landed on. With multiple replicas your websocket can hit a different replica than the build. The rmux transport now runs over **Redis**, so any replica can serve any session's live console. This is the multi-replica-correct successor to the per-replica terminal pinning described below.

## Execution model: Job-native on the live deployment, in-pod as fallback

By default the full coder loop (`run.py`) runs as an **in-pod asyncio subprocess** of the web-server pod (`AIFACTORY_BUILD_BACKEND=subprocess`). RFC-0016 / RFC-0017 add an opt-in **Kubernetes Job** backend (`AIFACTORY_BUILD_BACKEND=kubejob`) that dispatches each build as its own Job, with **Job-native log streaming** (#680) feeding the same two log sinks the in-pod path uses — so the Logs tab looks identical either way.

**Status (honest):** the default flips landed. The build flip (#671) and the verify flip (#466) are both closed, and the reference live deployment runs Job-native — gitops sets `AIFACTORY_BUILD_BACKEND=kubejob` and the verify path dispatches its own Job (proven on a real cluster Job: build → accept verdict → durable result row, with logs intact in the cockpit). The earlier blockers that held the flips — the build Job's `/work` having no `.git`, and the verify path needing an end-to-end re-validation — are fixed.

One nuance worth stating precisely: the shipped **code default is still `subprocess`** (in-pod), deliberately kept as the safe fallback. Job-native is the *deployment* default, set explicitly in gitops, not a default baked into the binary — so a fresh install with no flags runs in-pod until an operator opts in.

Going further, a `kubejob` build can now schedule on **any node**, not just the one its volumes live on. Packing the workspace to object storage (`AIFACTORY_PACK_WORKSPACE`) removed the `/work` node-pin, and baking the Nix store into a `-nix` build image (`AIFACTORY_PACKED_NIX_IN_IMAGE` + `AIFACTORY_BUILD_IMAGE`) removed the last one — the warm Nix-store PVC. A packed build Job carries no node affinity by construction. The remaining proof, an actual cross-node landing, is gated on a second cluster node (single-node today), not on more code. See [Reproducible builds in a per-task Nix env](../nix-reproducible-build) for the depin detail.

## When you need this

You want multi-replica when **any** of these apply:

- More than ~50 concurrent users on the portal (single replica starts to feel sluggish under WebSocket fan-out load).
- High availability across multiple K8s nodes (single replica = single point of failure for the control plane).
- Distinct internal traffic tiers — e.g. one replica serves long-running agent tasks, another serves interactive UI.

You **don't** need it for:

- Laptop installs.
- Single-developer / single-team pilots.
- Anything where the workload is bounded by agent throughput rather than control-plane throughput.

## What's in scope (and what's not)

| Aspect | Status |
|---|---|
| `broadcast_event`, `send_to_user`, `send_to_org` cross-replica | Works — fan-out via Redis |
| Task progress / log / status events | Works — they use the functions above |
| Agent-spawned events from any replica | Works — see above |
| Terminal WS streams (`/ws/terminal/*`) | **Stateful per-replica** — needs ingress sticky-cookie (see below) |
| Workspace storage across replicas | Not handled here: needs a shared (RWX) volume |

## Enable in AIFactory

### 1. Provision a Redis

Single instance is fine for the V1.1 pilot scale. Only `redis://`, `rediss://` and `unix://` URLs work; Sentinel and Cluster clients are not supported.

If you want one inside the cluster, a minimal `bitnami/redis` chart or even a single-pod Deployment is enough. Production deployments typically point at managed Redis (ElastiCache, Azure Cache for Redis, Memorystore, etc.).

### 2. Create the Secret (production path)

```bash
kubectl create secret generic aifactory-redis \
  --from-literal=REDIS_URL='redis://:<password>@redis.aifactory.svc:6379/0' \
  --namespace aifactory
```

The Secret MUST have a key named `REDIS_URL`.

### 3. Flip the chart toggle + scale up

```yaml
# values.yaml overrides
replicaCount: 3                       # or enable HPA — both work

redis:
  enabled: true
  externalSecretName: aifactory-redis  # references the Secret above
  # channel: aifactory:events          # default; override only for shared Redis

# Recommended for any replicas>1 setup — stateful terminal streams
# need to pin to the replica that owns their rmux subprocess.
ingress:
  annotations:
    # Example for nginx-ingress; equivalent annotations exist for
    # most controllers. See your controller's WebSocket affinity docs.
    nginx.ingress.kubernetes.io/affinity: "cookie"
    nginx.ingress.kubernetes.io/affinity-mode: "persistent"
    nginx.ingress.kubernetes.io/session-cookie-name: "aifactory-affinity"
    nginx.ingress.kubernetes.io/session-cookie-path: "/ws/terminal"
```

`helm upgrade` and the next pod rollout will land with `APP_REDIS_URL` + `APP_REDIS_CHANNEL` injected (the Secret key stays `REDIS_URL`). Each replica's startup logs a line like:

```
Redis pub/sub enabled — replica f0e9d8c7-… on channel 'aifactory:events'
```

The UUID is unique per pod instance; logging it makes Redis traffic correlatable when you're debugging cross-replica behavior.

## Before you upgrade or enable

Chart releases before issue 2528 set `REDIS_URL` / `REDIS_CHANNEL`, which the app never read: an install with `redis.enabled=true` ran without Redis. From this release it connects. Check:

- **The URL** starts with `redis://`, `rediss://` or `unix://`. Without a scheme there is no cross-replica delivery. Percent-encode special characters in the password (`/` as `%2F`, `#` as `%23`, `?` as `%3F`): unencoded, the URL does not parse and the warning in the server log can show part of the password.
- **Image.** Run an image that contains this fix; upgrade it before or with the chart. An older image also reads `APP_REDIS_URL`, but passes it (with any password) to agent processes, and a URL without a scheme raises errors in it.
- **NetworkPolicy. Do this before you upgrade.** `networkPolicy.enabled` is on by default and allows egress on DNS and public 443 only. With Redis blocked, events do not reach the other replicas. Publishes already waiting when the first one fails wait about 5 seconds; later events do not wait. Add the rule that fits your Redis:

  ```yaml
  networkPolicy:
    egress:
      extraRules:
        # Redis in the cluster: its namespace (redis.aifactory.svc is in "aifactory").
        - to: [{namespaceSelector: {matchLabels: {kubernetes.io/metadata.name: aifactory}}}]
          ports: [{protocol: TCP, port: 6379}]
        # Managed or external Redis: use its address range and port instead.
        # - to: [{ipBlock: {cidr: 10.0.0.0/24}}]
        #   ports: [{protocol: TCP, port: 6379}]
  ```

- **Check after the upgrade:** each pod logs `Subscribed to Redis channel` and no `Redis subscription lost` or `Redis is unreachable` warnings. `Redis pub/sub enabled` only means a URL is set; it is logged even when Redis is unreachable.
- **What goes to Redis:** UI events and live terminal output of running tasks. Use a Redis you trust, with a password, and `rediss://` if it crosses an untrusted network.
- **Shared Redis:** `redis.channel` separates the event channel only. The terminal keys (`aifactory:rmux:*`) are not separated.

## Dev-only inline URL

For local testing against a Docker Redis you can skip the Secret and inline the URL:

```yaml
redis:
  enabled: true
  url: "redis://localhost:6379/0"     # NEVER use in production
```

The chart's render-time validator blocks `helm template` when `redis.enabled=true` but both `url` and `externalSecretName` are empty.

## Failure modes

### Redis becomes unreachable mid-session

The web-server keeps accepting traffic. Sending and receiving each log one line when they fail and one when they work again: WARNING `Redis is unreachable` and INFO `Redis is back` for publishing, WARNING `Redis subscription lost` and INFO `Redis subscription restored` for the subscriber. The subscriber lines appear when its connection fails with an error; a connection that goes silent without one may not be reported. The subscriber task reconnects with exponential backoff (1s → 30s, capped). While Redis is down:

- Publishing does not wait for Redis. Publishes already waiting when Redis stops answering wait about five seconds. Once one of them has failed, events go out locally at once, and one background attempt at a time, at least five seconds after the last failure, checks whether Redis is back. Events published before that attempt succeeds are not sent to other replicas.
- Own-replica delivery still works — events fired by replica A still reach replica A's own clients (local delivery is synchronous and independent of the Redis path).
- Other replicas' clients miss events fired during the outage window — at-most-once semantics, no replay.

When Redis recovers, the next background attempt (made by the next event) restores publishing, and each replica receives again when its subscriber reconnects, within 30 s. No app restart needed.

### Redis unreachable at startup

The pod starts anyway. The subscriber enters the reconnect loop. The `Redis subscription lost` WARNING fires on the first failed connect; later retries log at DEBUG. Events published before the first publish has failed wait about 5 s; then the pod logs `Redis is unreachable` and later ones do not wait.

### Multi-replica without Redis

The chart doesn't block this — single-replica deployments often want to test scaling locally first. But every replica's clients will only see events fired on their own replica. You'll see a startup log:

```
Redis pub/sub disabled (APP_REDIS_URL unset) — in-process broadcasts only
```

Use this as a smoke check during deployment: if you see this log with `replicaCount > 1`, you forgot to enable Redis.

## What about terminal streams?

Terminal WebSocket streams (`/ws/terminal/{id}`) carry stateful rmux subprocesses tied to one specific replica. Cross-replica fan-out doesn't help — the subprocess's state can't be replicated cheaply.

The ingress sticky-cookie annotation in the example above is the recommended pattern: each browser session pins to one replica for the duration of its terminal interactions. The cookie path scoped to `/ws/terminal` means general-events WebSocket traffic on `/ws/events` is still free to land on any replica.

If you need true cross-replica terminal routing (e.g. one user's terminal needs to survive a pod restart on a different replica), that's not supported today.

## Operator notes

- **Channel name overrides**: if you run multiple AIFactory deployments against a single shared Redis, override `redis.channel` per deployment to avoid cross-talk.
- **Password rotation**: Update the Secret + restart pods. The subscriber connection is long-lived; rotating without restarting will fail authentication on the next reconnect attempt.
- **Multiple AIFactory clusters → one Redis**: works, but watch the channel namespacing carefully — events labeled `broadcast` go to every subscriber regardless of cluster.
- **Audit log**: cross-replica fan-out does NOT bypass `AuditLog` writes — those happen at the routes that emit events, before the bus is touched.

## Related

- Epic [#35](https://github.com/olafkfreund/AIFactory/issues/35) — Enterprise hardening
- Issue [#40](https://github.com/olafkfreund/AIFactory/issues/40) — original two-half issue (Redis + S3)
- Design doc — `docs/plans/2026-05-28-redis-ws-fanout-design.md`
- [gVisor sandboxing](./gvisor-sandbox) — companion isolation feature
