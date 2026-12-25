---
status: draft
issue: 2513
spec: spec/2026-12-25-2513-chart-data-volume.md
tiers:
  1: "heavy — deployment change that holds secrets and data; a wrong step loses them"
  2: "light — changelog entry"
reviewers:
  - agy   # plan review: heavy deployment change
  - agy   # diff review: a provider other than the implementer
files:
  - intent/2026-12-25-2513-chart-data-volume.md
  - spec/2026-12-25-2513-chart-data-volume.md
  - plan/2026-12-25-2513-chart-data-volume.md
  - charts/aifactory/values.yaml
  - charts/aifactory/templates/data-pvc.yaml
  - charts/aifactory/templates/deployment.yaml
  - charts/aifactory/README.md
  - tests/helm/test_data_persistence.py
  - CHANGELOG.md
dependencies: []
---

# Plan: an optional volume for the app data folder (#2513)

Decided by the manager on the owner's pre-approval of 2026-12-23.

## Why

The chart keeps `/home/nonroot/.aifactory` in an `emptyDir`. Replacing the pod
deletes portal settings, saved profiles and credentials, `.jwt_secret`,
`.token` and, with `workspaces.enabled=false` (default), cloned repositories
and task specs.

## Approved decisions

- Values `persistence.data`: `enabled: false`, `existingClaim: ""`, `size: 10Gi`,
  `storageClass: ""`, `accessMode: ReadWriteOnce`. Same names as TFactory#1915.
- Claim `<fullname>-data` in a new template, only when enabled without
  `existingClaim`.
- When enabled, add `fsGroupChangePolicy: OnRootMismatch` to the pod security
  context unless set, so 0600 files stay 0600.
- When enabled, more than one pod needs `ReadWriteMany`; else `fail`. Count:
  1 if `rmux.enabled` else `replicaCount`, raised to `autoscaling.maxReplicas`
  when autoscaling is on.
- Read values as `((.Values.persistence).data) | default dict`.
- The default render stays byte-identical.
- The chart does not set `AIFACTORY_SANDBOX_REPO_PVC`, has no migration hook and
  gets no schema entry.
- README: the upgrade uses a values file made with `helm get values`; copy
  commands pick the pod by `component=server`, not `deploy/<name>` (which can
  pick the bundled Postgres pod); the upgrade block is one `&&` chain that waits
  for the old pod to be deleted before the copy back.
- README: `set -C` so a second run cannot truncate the archive; if the second
  block stops, resume at the failed command and never re-run the first block;
  with several server pods, pick `old` by hand and set one replica, no
  autoscaling, until the data is back.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 The folder is on a volume and 0600 files stay 0600 | test_enabled_mounts_a_claim_the_chart_creates, test_existing_claim_is_used_and_none_is_created, test_a_change_policy_you_set_is_kept | pre-merge |
| O2 Default render unchanged | test_default_is_still_an_empty_dir and a before and after hash of helm template | pre-merge |
| O3 An impossible replica count is refused | test_read_write_once_refuses_several_replicas, test_existing_claim_is_held_to_the_same_replica_rule, test_rmux_pins_one_pod_so_read_write_once_renders | pre-merge |
| O4 The README copies the data safely | test_readme_copy_commands_keep_dotfiles_and_modes, test_readme_does_not_upgrade_in_the_same_block_as_the_copy_out, test_readme_copies_from_the_server_pod_not_the_database | pre-merge |

## Steps

1. Chart, README and test. The tried diff is the reference.
   - `charts/aifactory/values.yaml`: add the `persistence.data` block, with a
     comment, above the "Portal-managed project workspaces" comment header, so
     that comment stays with `workspaces:`.
   - `charts/aifactory/templates/data-pvc.yaml`: new, shaped like
     `workspaces-pvc.yaml`, component label `data`.
   - `charts/aifactory/templates/deployment.yaml`: at the pod `securityContext`
     (about line 43) set `$data` and `$podSecurity`; at the `aifactory-data`
     volume (about line 856) add the claim, the replica check and keep
     `emptyDir: {}` as the else branch.
   - `charts/aifactory/README.md`: a values table row, and the section
     "App data persistence (`persistence.data`)" before the RBAC section.
   - `tests/helm/test_data_persistence.py`: new, marked `helm`.
   → verify by `pytest tests/helm/test_data_persistence.py` (13 passed, none
   skipped) and the render hash below.
   Deps: none
   Traps: `helm template` needs the sub-chart archive in
   `charts/aifactory/charts/` (ignored by git). Run `helm dependency build`, or
   copy it from a checkout that has it. The copy test skips without `busybox` on
   PATH. Run only this test file. #2507 also edits this chart: rebase, do not
   reformat.
   Skills: none
2. `CHANGELOG.md`: one line under `## [Unreleased]`, `### Fixed`, naming
   `persistence.data.enabled`, what is lost without it and #2513.
   → verify by `git diff CHANGELOG.md`.
   Deps: 1
   Traps: none
   Skills: none

## Tests

- `PATH="$PATH:<busybox>/bin" pytest tests/helm/test_data_persistence.py -rs`:
  13 passed. On the old chart: 10 failed, 3 passed (the default-render cases).
- `helm template rel charts/aifactory` hashed before and after: equal, also with
  `rmux.enabled=true` and with `workspaces.enabled=true` plus
  `autoscaling.enabled=true`.
- `helm lint --strict charts/aifactory`, with and without
  `persistence.data.enabled=true`.
- `ruff check` and `ruff format --check` on the test.

## Rollback

Revert the commit. An operator who already turned persistence on must copy the
folder out first: without the template the claim is deleted on upgrade.

## Deviations

## Evidence

## Review triage

Three reviewers of the draft. All findings held and are fixed in the tried diff:
copy back into the terminating pod; `-f` dropping `--set` values; `existingClaim`
later deleting the chart's claim; Jobs note; settings the chart has no value for;
`<name>` undefined; values.yaml comment split; two missing assertions. Found
while fixing: `kubectl exec deploy/<name>` can pick the bundled Postgres pod.
