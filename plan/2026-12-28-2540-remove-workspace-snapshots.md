---
status: approved
issue: 2540
tiers:
  1: "standard - new regression tests for a removal"
  2: "standard - removes code, a setting and a chart block of an opt-in feature"
  3: "light - documentation and changelog"
reviewers:
  - agy (plan)  # provider other than the author
  - agy (diff)  # provider other than the implementer
files:
  - plan/2026-12-28-2540-remove-workspace-snapshots.md
  - tests/test_workspace_snapshot_removed.py
  - tests/test_workspace_store.py
  - tests/test_workspace_store_integration.py
  - tests/test_workspace_store_nonblocking.py
  - tests/helm/test_workspace_storage_toggle.py
  - tests/helm/test_otel_toggle.py
  - tests/helm/test_workspace_storage_removed.py
  - apps/web-server/server/services/workspace_store.py
  - apps/web-server/server/services/agent_emit.py
  - apps/web-server/server/services/build_backend.py
  - apps/web-server/server/config.py
  - apps/web-server/.env.example
  - apps/web-server/requirements.txt
  - charts/aifactory/values.yaml
  - charts/aifactory/templates/deployment.yaml
  - .github/workflows/ci.yml
  - docs/docs/concepts/workspace-storage.md
  - docs/docs/concepts/tenant-isolation.md
  - docs/docs/concepts/multi-replica.md
  - docs/docs/environment-reference.md
  - guides/deployment/upgrade.md
  - guides/security/threat-model.md
  - guides/compliance/dpia-data-flow.md
  - guides/compliance/iso27001-evidence.md
  - guides/compliance/soc2-evidence.md
  - CHANGELOG.md
dependencies: []
---

# Plan: Remove the workspace snapshot upload

## Why

`_safe_emit_task_status` uploads a snapshot only for `coding`, `review_pending`,
`completed` and `failed`. Normal builds send `in_progress`, `ai_review` and
`human_review`; only the invalid-plan path (`failed`) reaches the upload.
`download_project` has no caller, so nothing restores a snapshot. A snapshot holds
the whole project folder, `.env` and `.git` included.

## Proposed outcome

- **O1.** No status change uploads the project folder, also with the old setting set.
- **O2.** An install that still sets the removed settings starts and renders.
- **O3.** No current guide promises snapshots.
- **O4.** Job workspace packing, the artifact store and other bucket settings are unchanged.

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23: remove.

- Delete `workspace_store.py` (only importer: `agent_emit.py`), the hook,
  `WORKSPACE_S3_URI_BASE`, the chart's `workspaces.storage` block and the four test
  files that only test these. Delete the CI S3 test server: only the integration
  test used it.
- Old env values are ignored (`Settings` has `extra="ignore"`); old chart values are
  ignored (the schema allows extra keys).
- The `task:phase:<status>` trace span stays: it is tracing, not upload.
- No stored data is deleted.
- Deployment change beyond the upload: with `workspaces.storage.enabled=true` and a
  static Secret, the chart also put `AWS_ACCESS_KEY_ID` and
  `AWS_SECRET_ACCESS_KEY` in the app pod. Other AWS clients there could have used
  them. They are no longer set; `extraEnv` can set them. Stated in the changelog.
- The `fsspec[s3]` dependency stays: dropping it means recompiling
  `requirements.lock` and changes the image. Follow-up. Decided by the manager on
  the owner's pre-approval of 2026-12-23.
- The guide page stays as a short removal note, so links keep working.

Rejected: a working upload with restore (the issue's other option).

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 nothing is uploaded | `test_status_change_uploads_nothing` | pre-merge |
| O2 old settings are accepted | `test_old_settings_still_start`, `test_old_storage_values_render_and_do_nothing` | pre-merge |
| O3 no promise left | search of the guides for the removed names | pre-merge |
| O4 other bucket users unchanged | existing tests of the modules that use them | pre-merge |

## Steps

1. Write `tests/test_workspace_snapshot_removed.py` → verify it fails on HEAD.
   Deps: none
   Traps: the upload ran on its own thread, so the test must wait for it.
   Skills: none
2. Remove code, setting, chart block, old tests and the CI S3 server → verify by
   the new tests and the tests naming changed modules.
   Deps: 1
   Traps: `S3_*` (artifact store, Job packing) is another namespace: keep it.
   Skills: none
3. Correct the guides and the changelog → verify by searching for the removed names.
   Deps: 2
   Traps: design documents, blog posts and old changelog entries are history.
   Skills: none

## Tests

`tests/test_workspace_snapshot_removed.py`, then every test file that names a
changed module. `tests/helm/test_workspace_storage_removed.py` and
`tests/helm/test_otel_toggle.py` run locally on a chart copy without its
sub-chart and in CI with it; `tests/docker` runs in CI only.

## Rollback

Revert the commit.

## Deviations

None yet.

## Evidence

## Review triage

- agy-plan r1: 5 findings
- agy-plan r1 F1 The chart test does not run in CI => fixed (tests/helm/test_workspace_storage_removed.py)
- agy-plan r1 F2 The threat model still names the S3 storage => fixed (guides/security/threat-model.md)
- agy-plan r1 F3 The SOC 2 guide still asks for S3 replication => fixed (guides/compliance/soc2-evidence.md)
- agy-plan r1 F4 The environment reference still names the workspace store => fixed (docs/docs/environment-reference.md)
- agy-plan r1 F5 The start test covers one of the old settings => fixed (tests/test_workspace_snapshot_removed.py)
