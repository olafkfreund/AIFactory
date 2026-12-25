---
status: approved
issue: 2534
---

# Intent: the workspace snapshot upload must not stop the web server (#2534)

Decided by the manager on the owner's pre-approval of 2026-12-23.

## Problem

`WorkspaceStore.upload_project` is `async` but does every file walk and object
store call on the event loop. While it runs, the web server answers nothing.
Reproduced with a stand-in store that sleeps 0.2 s per file: three files held
the loop for 1.07 s.

It runs rarely today, not at the end of a build as the issue says. The trigger
in `agent_emit.py` accepts `coding`, `review_pending`, `completed` and `failed`,
but normal phase changes send `in_progress`, `ai_review` or `human_review`. A
probe with `WorkspaceStore` stubbed out found one path that uploads: a build
whose plan is found missing or invalid. The guide and chart comment promise more.

## Proposed outcome

- **O1.** Other requests are answered while an upload runs.
- **O2.** Two uploads of one project never mix, and the manifest is written last.
- **O3.** A failed or hung upload does not lose or hold up the build's
  completion; a failure is logged.
- **O4.** The guide, chart comment, `.env.example` and README lines say what is
  true about triggers and restore.

## Affected

Installs with `workspaces.storage` enabled. Others: no change.

## Constraints

No new dependency or setting. Tests use a stand-in store only.

## Open questions

- Should the trigger be fixed, and restore wired? Not here: issue #2540. It would start real, billable uploads
  of the whole project (`.env` and `.git` included) for the first time, and
  is an owner decision.

## Settled questions

- Is `download_project` needed? Nothing calls it, so no snapshot is restored
  automatically, although the guide said it was. Keep the function (tested; the
  base for restore), correct the guide, and leave wiring restore to #2540.
- Should the snapshot leave out secrets files? Not here. It copies the whole
  project folder (`.env` and `.git` included) to the operator's own bucket, as
  designed. The workspace pack in `core/artifact_store.py` filters no secrets
  either; the name lists in the code are for exports and checkpoint commits.
  Changing what a snapshot holds is a separate decision.
