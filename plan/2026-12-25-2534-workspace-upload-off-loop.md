---
status: approved
issue: 2534
spec: spec/2026-12-25-2534-workspace-upload-off-loop.md
tiers:
  1: "heavy — concurrency: uploads move to another thread"
  2: "light — guide, variable table, chart comment and changelog text"
reviewers:
  - agy   # plan review: heavy concurrency change
  - agy   # diff review: a provider other than the implementer
files:
  - intent/2026-12-25-2534-workspace-upload-off-loop.md
  - spec/2026-12-25-2534-workspace-upload-off-loop.md
  - plan/2026-12-25-2534-workspace-upload-off-loop.md
  - apps/web-server/server/services/workspace_store.py
  - apps/web-server/server/services/agent_emit.py
  - apps/web-server/server/config.py
  - charts/aifactory/templates/deployment.yaml
  - tests/test_workspace_store_nonblocking.py
  - docs/docs/concepts/workspace-storage.md
  - docs/docs/environment-reference.md
  - charts/aifactory/values.yaml
  - CHANGELOG.md
  - apps/web-server/.env.example
  - README.md
  - docs/index.md
dependencies: []
---

# Plan: run the workspace upload off the event loop (#2534)

Decided by the manager on the owner's pre-approval of 2026-12-23.

## Approved decisions

- The old body of `upload_project` (unchanged) becomes the blocking
  `_upload_project`. `start_upload` queues it on a module-level
  `ThreadPoolExecutor(max_workers=1)`; `upload_project` keeps its signature
  and awaits that. Not `asyncio.to_thread`: two uploads of one project would
  interleave.
- A status change does not wait for its upload: `agent_emit.py` calls
  `start_upload`. A slow or hung store cannot hold up a completion, a stop or
  the kubejob reconcile loop. No time limit or task tracking: nothing reads a
  snapshot, so nothing depends on when it ends.
- Server stop: queued and running uploads are finished before exit. In the
  shipped image they are waited for until the pod's grace period ends; a cut
  one has no manifest and counts as no snapshot.
- Uploads are serialized per server process, not across replicas.
- The upload trigger is not changed (#2540). The texts say that only a missing
  or invalid plan starts an upload today.
- The chart's variable name was corrected by #2507, which merged first.
- `download_project` stays, with no caller. The guide and `.env.example` stop
  saying restore is automatic. README and the docs index stop saying S3 storage
  enables horizontal scaling.
- What a snapshot holds does not change (no secrets filter; links are not
  followed).

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 Requests are answered during an upload | test_upload_does_not_hold_the_event_loop | pre-merge |
| O2 Uploads never mix; manifest last | test_two_uploads_of_one_project_do_not_mix, test_cancelled_upload_still_writes_its_manifest_last | pre-merge |
| O3 A failed or hung upload keeps the completion and does not hold it up | test_status_change_does_not_wait_for_the_upload, test_failed_upload_is_logged_and_does_not_raise, test_error_escaping_a_queued_upload_is_logged | pre-merge |
| O4 Guide and chart comment are true about triggers and restore | read docs/docs/concepts/workspace-storage.md, the `workspaces.storage` comment in values.yaml, `.env.example`, and the multi-replica line in README.md and docs/index.md | pre-merge |

## Steps

1. `apps/web-server/server/services/workspace_store.py`: import `asyncio`,
   `Future`, `ThreadPoolExecutor`. After `MANIFEST_FILENAME` add
   `_UPLOAD_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ws-upload")`
   with the comment `shortcut: all projects share it; one lock per project if
   uploads queue up`, and `_log_upload_bug(future)`, which warns when the
   future holds an exception. Rename the body of `upload_project` to
   `def _upload_project` with the same keyword arguments. Add
   `def start_upload(self, **kwargs) -> Future[None]` (submit
   `_upload_project` to the pool, add the callback, return the future); the
   new `async def upload_project` awaits
   `asyncio.wrap_future(self.start_upload(...))`. Update the module docstring:
   uploads run on their own thread, restore has no caller.
   In `apps/web-server/server/services/agent_emit.py`,
   `_snapshot_project_workspace` calls `store.start_upload(...)` instead of
   `await store.upload_project(...)`.
   Add `tests/test_workspace_store_nonblocking.py` (8 tests, stand-in
   filesystem that sleeps or hangs in `put_file`; it also pins that links out
   of the project are not followed). → verify by
   `pytest tests/test_workspace_store_nonblocking.py tests/test_workspace_store.py`
   (27 passed).
   Deps: none
   Traps: run pytest with a temporary HOME. Never a real object store.
   Skills: none
2. `docs/docs/concepts/workspace-storage.md`: add a "What works today" note at
   the top (only a missing or invalid plan starts an upload; nothing restores), and remove
   or reword every claim of per-phase uploads, automatic restore and survival of
   pod or volume loss. `charts/aifactory/values.yaml`: the same in the
   `workspaces.storage` comment (also: S3 does not replace the PVC), no value
   changes. Say the same in the comments in `config.py`
   (`WORKSPACE_S3_URI_BASE`) and `templates/deployment.yaml`. In the guide, say
   nothing is uploaded at boot and point to #2540. Drop #2507's guide sentence
   that uploads run on the event loop.
   `docs/docs/environment-reference.md` line 81: "partly wired: no automatic
   restore, see the storage guide". `CHANGELOG.md`: one line under
   `[Unreleased]`, `### Fixed`. `apps/web-server/.env.example`: the
   `APP_WORKSPACE_S3_URI_BASE` comment says upload only, partly wired, no
   restore. `README.md` and `docs/index.md`: the multi-replica line keeps only
   Redis pub/sub ("fans events out across replicas").
   → verify by `git diff`.
   Deps: 1
   Traps: none
   Skills: none

## Post-merge

None.

## Tests

`pytest tests/test_workspace_store_nonblocking.py tests/test_workspace_store.py tests/test_workspace_store_integration.py`
The integration file skips without a live store.

## Rollback

Revert the commit. No data or setting changes.

## Deviations

None yet.

## Evidence

- 1 red: `pytest tests/test_workspace_store_nonblocking.py` with dev's code → 5 failed, 3 passed
- 1: `pytest tests/test_workspace_store*.py` → 28 passed, 2 skipped
- 1: `pytest` over the storage, setting and event tests → 465 passed, 1 failed (test_network_check_accepts_chart_and_rejects_broad_policies, which needs a chart that is not on this computer)
- 1: the four lint and type gates against dev → 0 regressed
- 2: 8b360123
- 2: `pytest tests/helm/test_workspace_storage_toggle.py` → 11 passed
- O1: `pytest tests/test_workspace_store_nonblocking.py` → passed
- O2: `pytest tests/test_workspace_store_nonblocking.py` → passed
- O3: `pytest tests/test_workspace_store_nonblocking.py` → passed
- O4: docs/docs/concepts/workspace-storage.md

## Review triage

- agy-plan r1: 5 findings
- agy-plan r1 F1 inline upload holds up kubejob loop, stop_task and completions => fixed (apps/web-server/server/services/agent_emit.py calls start_upload and does not wait; apps/web-server/server/services/workspace_store.py; spec and plan updated)
- agy-plan r1 F2 O3 not tested at the status boundary; most tests pass on old code => fixed (tests/test_workspace_store_nonblocking.py: hung and failing store through _safe_emit_task_status; on the old code 5 of 8 fail, the rest are regression guards)
- agy-plan r1 F3 local-only call still hops to the upload thread => rejected: the only production caller returns before it (agent_emit.py, `if not store.is_remote(): return`), so local installs never reach the pool
- agy-plan r1 F4 sync load_projects in the snapshot hook => rejected: out of scope. It is a registry read, not the upload, is used synchronously across the server, and awaiting it would add a suspension point to the status-change path
- agy-plan r1 F5 chart env var name differs from what the app reads => fixed (charts/aifactory/templates/deployment.yaml; #2507 corrected the name and merged first)
- agy-diff r1: 3 findings
- agy-diff r1 F1 the thread's function has no defaults for the two optional names => fixed (apps/web-server/server/services/workspace_store.py)
- agy-diff r1 F2 a heading says 3 bullets and there are 4 => fixed (docs/docs/concepts/workspace-storage.md)
- agy-diff r1 F3 the example log line shows a scheme that the server does not log => fixed (docs/docs/concepts/workspace-storage.md)
