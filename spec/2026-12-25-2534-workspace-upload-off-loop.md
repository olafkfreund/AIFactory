---
status: approved
issue: 2534
intent: intent/2026-12-25-2534-workspace-upload-off-loop.md
---

# Spec: run the workspace upload off the event loop (#2534)

Decided by the manager on the owner's pre-approval of 2026-12-23.

## Design

In `apps/web-server/server/services/workspace_store.py` the present body of
`upload_project` becomes the blocking `_upload_project`. A new
`start_upload` queues it on a module-level
`ThreadPoolExecutor(max_workers=1)` and returns the future; a done callback
logs an error that escapes the body. `upload_project` keeps its signature and
awaits that future. The body and its failure handling do not change.

The only production caller, `_snapshot_project_workspace` in
`agent_emit.py`, calls `start_upload` and does not wait. Every status change
goes through it, including the ones in the kubejob reconcile loop and
`stop_task`, so no completion, stop or queue drain waits for the store.

- One worker keeps uploads one at a time, as the blocked loop did before.
- One worker per server process. Replicas can still upload one project at
  the same time, as before.
- The task may end before its upload does. Nothing reads a snapshot, so
  nothing depends on the order.
- Server stop: Python finishes queued and running uploads before it exits.
  In the shipped image the server is PID 1, so they are waited for until the
  pod's grace period ends. Elsewhere SIGTERM may cut them (uvicorn raises the
  signal again after shutdown). The old manifest is removed first and the new
  one written last, so a cut upload counts as no snapshot.
- Packing is unchanged: files under the project folder only; links are not
  followed.

## Alternatives rejected

- `asyncio.to_thread` alone: two uploads of one project interleave (test fails).
- `to_thread` with an `asyncio.Lock`: cancellation frees the lock while the
  thread still uploads.
- One lock per project: more state; also lets waiting uploads fill the default
  executor that other requests use.
- Await the upload, as before: a slow or hung store holds up the status
  change, and with it the kubejob reconcile loop, `stop_task` and the process
  monitor's cleanup.
- Await with a time limit: still holds each of those for the limit, and the
  limit would be a new value to choose.

## Risks

- A hung upload holds back all later uploads in that process until a restart,
  and nothing logs the wait. It also holds the process at server stop until
  the grace period ends. Before, it stopped the whole server.
- The web server and agents can change project files during a walk. A file
  that vanishes fails that upload; it is logged, and the snapshot counts as
  missing until another upload of that project.
- The `task:phase:<status>` trace span now covers only the queueing, not the
  upload.

## Verification

- O1: heartbeat test with the sleeping stand-in store.
- O2: two concurrent uploads of one project; a cancelled upload.
- O3: `_safe_emit_task_status` with a hung store, and a hung then failing one:
  it emits the status and returns while the upload still runs; the failure is
  logged.
- O4: read the guide, the chart comment, `.env.example` and the multi-replica
  line in README.md and docs/index.md. That line keeps only Redis pub/sub, and
  `.env.example` no longer promises restore.

## Out of scope

- The trigger and the restore: #2540. The `agent_emit.py` docstring that names
  the four phases belongs there.
- The chart's variable name: corrected by #2507, which merged first.
