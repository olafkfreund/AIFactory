---
status: draft
issue: 2534
intent: intent/2026-12-25-2534-workspace-upload-off-loop.md
---

# Spec: run the workspace upload off the event loop (#2534)

Decided by the manager on the owner's pre-approval of 2026-12-23.

## Design

In `apps/web-server/server/services/workspace_store.py` the present body of
`upload_project` becomes the blocking `_upload_project`. `upload_project` keeps
its signature and awaits it on a module-level
`ThreadPoolExecutor(max_workers=1)`. The body and its failure handling do not
change.

- One worker keeps uploads one at a time, as the blocked loop did before. A
  cancelled caller cannot let a second upload start beside the first.
- The phase transition still waits for its own upload.
- One worker per server process. Replicas can still upload one project at
  the same time, as before.
- Server stop: lifespan shutdown no longer waits for the loop to be free. A
  queued upload whose task is cancelled is dropped. A running one finishes
  before the process exits when the server is PID 1, as in the shipped image,
  unless the pod's grace period ends first. Elsewhere SIGTERM may cut it
  (uvicorn raises the signal again after shutdown). The old
  manifest is removed first and the new one written last, so a cut upload
  counts as no snapshot.
- Packing is unchanged: files under the project folder only; links are not
  followed.

## Alternatives rejected

- `asyncio.to_thread` alone: two uploads of one project interleave (test fails).
- `to_thread` with an `asyncio.Lock`: cancellation frees the lock while the
  thread still uploads.
- One lock per project: more state; also lets waiting uploads fill the default
  executor that other requests use.
- Fire and forget: the task could end before its upload, and needs task tracking.

## Risks

- A slow or hung upload delays uploads of other projects, and the phase
  callbacks of their tasks, until a restart, and nothing logs the wait. Before,
  it stopped the whole server.
- The loop is now free while the process monitor awaits an upload, before it
  removes the finished task from `running_tasks`. A stop and a new start in
  that window would let the old monitor remove the new run's entry. Today only
  the missing-or-invalid-plan path can reach it. Whoever fixes the trigger must handle
  this (upload after cleanup, or do not await it). Read from the code, not
  reproduced.
- The web server can now change project files during a walk (agents already
  could). A file that vanishes fails that upload; it is logged, and the
  snapshot counts as missing until another upload of that project.

## Verification

- O1: heartbeat test with the sleeping stand-in store.
- O2: two concurrent uploads of one project; a cancelled upload.
- O3: failing stand-in store; `agent_emit` already catches anything else.
- O4: read the guide and the chart comment.

## Out of scope

The trigger: see the intent's open question. The `agent_emit.py` docstring that
names the four phases belongs with that fix.
