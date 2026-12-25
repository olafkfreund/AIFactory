---
status: approved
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
  context unless set, so 0600 files stay 0600. Merge into a `deepCopy` of
  `podSecurityContext`, only inside the enabled branch.
- When enabled, more than one pod needs `ReadWriteMany`; else `fail`. Count:
  1 if `rmux.enabled` else `replicaCount`, raised to `autoscaling.maxReplicas`
  when autoscaling is on.
- Read values as `((.Values.persistence).data) | default dict`.
- The default render stays byte-identical.
- The chart does not set `AIFACTORY_SANDBOX_REPO_PVC`, has no migration hook and
  gets no schema entry.
- README: the upgrade uses a values file made with `helm get values -o yaml`
  (the bare command prints a header line that `-f` cannot use); copy commands
  pick the pod by `component=server`, not `deploy/<name>` (which can pick the
  bundled Postgres pod).
- README: the upgrade block is one `&&` chain. It waits for the old pod to be
  deleted before the copy back, and restarts the Deployment after it: the new
  pod caches the token, JWT secret and MCP files it started with
  (`server/config.py`, `core/mcp_credentials.py`).
- README: `set -C` so a second run cannot truncate the archive; if the second
  block stops, resume at the failed command and never re-run the first block;
  with several server pods, pick `old` by hand and set one replica, no
  autoscaling, until the data is back.

The README commands, exactly (add `-n <namespace>` outside the current one):

```bash
(umask 077; helm get values <release> -o yaml > release-values.yaml)
```

If that file says only `null`, empty it. Add `persistence.data.enabled: true` to
it. Then:

```bash
umask 077
set -C  # never overwrite an archive you already have
server=app.kubernetes.io/instance=<release>,app.kubernetes.io/component=server
old=$(kubectl get pod -l "$server" -o name)
kubectl exec "$old" -- sh -c 'cd /home/nonroot/.aifactory && find . -mindepth 1 -maxdepth 1 -exec tar -cf - {} +' > aifactory-data.tar
tar -tf aifactory-data.tar > /dev/null
```

Only when all succeeded:

```bash
test -n "$old" &&
  helm upgrade <release> charts/aifactory -f release-values.yaml &&
  kubectl rollout status deploy/<name> &&
  kubectl wait --for=delete "$old" --timeout=120s &&
  new=$(kubectl get pod -l "$server" -o name) &&
  kubectl exec -i "$new" -- sh -c 'umask 0 && tar -C /home/nonroot/.aifactory -xf -' < aifactory-data.tar &&
  kubectl rollout restart deploy/<name> &&
  kubectl rollout status deploy/<name>
```

The archive holds the folder's entries, not the folder itself, so the copy back
leaves the volume root's group and setgid bit alone and `OnRootMismatch` keeps
holding.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 The folder is on a volume and 0600 files stay 0600 | test_enabled_mounts_a_claim_the_chart_creates, test_existing_claim_is_used_and_none_is_created | pre-merge |
| O2 Default render unchanged | test_default_is_still_an_empty_dir, test_a_change_policy_you_set_is_kept (a guard: your own value is not overridden) and a before and after hash of helm template | pre-merge |
| O3 An impossible replica count is refused | test_read_write_once_refuses_several_replicas, test_existing_claim_is_held_to_the_same_replica_rule, test_rmux_pins_one_pod_so_read_write_once_renders | pre-merge |
| O4 The README copies the data safely | test_readme_copy_commands_keep_dotfiles_and_modes, test_readme_does_not_upgrade_in_the_same_block_as_the_copy_out, test_readme_copies_from_the_server_pod_not_the_database | pre-merge |

## Steps

1. Chart, README and test.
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
   - `tests/helm/test_data_persistence.py`: new, marked `helm`, 10 tests, 13
     cases: the ones named under "Done when" (two default cases, three replica
     cases). The copy test also checks the volume root keeps mode 2775.
   → verify by `pytest tests/helm/test_data_persistence.py` (13 passed, none
   skipped) and the render hash below.
   Deps: none
   Traps: `helm template` needs the sub-chart archive in
   `charts/aifactory/charts/` (ignored by git). Run `helm dependency build`, or
   copy it from a checkout that has it. A stub `litellm-helm/Chart.yaml`
   (version 1.86.2) there is enough offline. The copy test skips without `busybox` on
   PATH. Run only this test file. #2507 also edits this chart: rebase, do not
   reformat.
   Skills: none
2. `CHANGELOG.md`: one line under `## [Unreleased]`, `### Fixed`, a few
   entries down (#2507 adds at the top), naming
   `persistence.data.enabled`, what is lost without it and #2513.
   → verify by `git diff CHANGELOG.md`.
   Deps: 1
   Traps: none
   Skills: none

## Tests

- `PATH="$PATH:<busybox>/bin" pytest tests/helm/test_data_persistence.py -rs`:
  13 passed. On the old chart: 10 failed, 3 passed (the two default-render cases
  and the guard test_a_change_policy_you_set_is_kept, which pass on both).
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

- 1 red: `pytest tests/helm/test_data_persistence.py` on dev → 10 failed, 3 passed
- 1: `pytest tests/helm/test_data_persistence.py` → 13 passed
- 1: `helm template aifactory charts/aifactory | sha256sum` before and after → both 6703829891afdf09
- 2: CHANGELOG.md
- O1: `pytest tests/helm/test_data_persistence.py` → passed within the 13
- O2: `helm template aifactory charts/aifactory | sha256sum` before and after → both 6703829891afdf09
- O3: `pytest tests/helm/test_data_persistence.py` → passed within the 13
- O4: `pytest tests/helm/test_data_persistence.py` → passed within the 13

## Review triage

- agy-plan r1: 3 findings
- agy-plan r1 F1 [blocker] no restart after the copy back, setgid risk => fixed (charts/aifactory/README.md runs `rollout restart` then `rollout status` after the copy back; plan and spec say so. The archive holds the folder's entries, not the root, so setgid stays; tests/helm/test_data_persistence.py asserts root mode 2775 and the restart order)
- agy-plan r1 F2 plan leans on an absent tried diff; commands, deepCopy and test names unstated => fixed (plan/2026-12-25-2513-chart-data-volume.md: exact commands with `helm get values -o yaml`, deepCopy only when enabled. All 10 test names are listed; 13 is the case count, and the plan says so)
- agy-plan r1 F3 rmux test passes on the unchanged chart => rejected: it unpacks exactly one PVC and reads `persistentVolumeClaim.claimName`. Rerun on the old chart, test_rmux_pins_one_pod_so_read_write_once_renders is FAILED
- agy-diff r1: 0 findings
