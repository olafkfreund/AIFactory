---
status: draft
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
  - apps/web-server/server/config.py
  - charts/aifactory/templates/deployment.yaml
  - tests/test_workspace_store_nonblocking.py
  - docs/docs/concepts/workspace-storage.md
  - docs/docs/environment-reference.md
  - charts/aifactory/values.yaml
  - CHANGELOG.md
dependencies: []
---

# Plan: run the workspace upload off the event loop (#2534)

Decided by the manager on the owner's pre-approval of 2026-12-23.

## Approved decisions

- `upload_project` keeps its signature and awaits the blocking
  `_upload_project` (the old body, unchanged) on a module-level
  `ThreadPoolExecutor(max_workers=1)`. Not `asyncio.to_thread`: two uploads of
  one project would interleave.
- The phase transition still waits for its upload.
- Server stop: a queued upload is dropped. In the shipped image a running one
  is waited for until the pod's grace period ends; a cut one has no manifest
  and counts as no snapshot.
- Uploads are serialized per server process, not across replicas.
- The upload trigger is not changed. The texts say that only a missing or
  invalid plan starts an upload today.
- `download_project` stays, with no caller. The guide stops saying restore is
  automatic.
- What a snapshot holds does not change (no secrets filter; links are not
  followed).

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 Requests are answered during an upload | test_upload_does_not_hold_the_event_loop | pre-merge |
| O2 Uploads never mix; manifest last | test_two_uploads_of_one_project_do_not_mix, test_cancelled_upload_still_writes_its_manifest_last | pre-merge |
| O3 A failure is logged, completion kept | test_failed_upload_is_logged_and_does_not_raise | pre-merge |
| O4 Guide and chart comment are true about triggers and restore | read docs/docs/concepts/workspace-storage.md and the `workspaces.storage` comment in values.yaml | pre-merge |

## Steps

1. `apps/web-server/server/services/workspace_store.py`: import `asyncio`,
   `functools`, `ThreadPoolExecutor`. After `MANIFEST_FILENAME` (line 57) add
   `_UPLOAD_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ws-upload")`
   with the comment `shortcut: all projects share it; one lock per project if
   uploads queue up`. Rename the body of `upload_project` (line 96) to
   `def _upload_project` with the same keyword arguments; the new
   `async def upload_project` only does
   `await asyncio.get_running_loop().run_in_executor(_UPLOAD_POOL, functools.partial(self._upload_project, ...))`.
   Update the module docstring: uploads run on their own thread, restore has no
   caller. Add `tests/test_workspace_store_nonblocking.py` (5 tests, stand-in
   filesystem that sleeps in `put_file`; it also pins that links out of the
   project are not followed). → verify by
   `pytest tests/test_workspace_store_nonblocking.py tests/test_workspace_store.py`
   (24 passed).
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
   the boot log shows no upload line.
   `docs/docs/environment-reference.md` line 81: "partly wired: no automatic
   restore, see the storage guide". `CHANGELOG.md`: one line under
   `[Unreleased]`, `### Fixed`.
   → verify by `git diff`.
   Deps: 1
   Traps: none
   Skills: none

## Post-merge

Ask the owner about a follow-up issue for the upload trigger (spec, Risks and
Out of scope).

## Tests

`pytest tests/test_workspace_store_nonblocking.py tests/test_workspace_store.py tests/test_workspace_store_integration.py`
The integration file skips without a live store.

## Rollback

Revert the commit. No data or setting changes.

## Deviations

None yet.

## Evidence

## Review triage
