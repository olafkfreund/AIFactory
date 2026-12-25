---
status: approved
issue: 2513
intent: intent/2026-12-25-2513-chart-data-volume.md
---

# Spec: an optional volume for the app data folder (#2513)

Decided by the manager on the owner's pre-approval of 2026-12-23.

## Design

- `values.yaml`: `persistence.data` with `enabled: false`, `existingClaim: ""`,
  `size: 10Gi`, `storageClass: ""`, `accessMode: ReadWriteOnce`.
- New `templates/data-pvc.yaml`: claim `<fullname>-data`, rendered only when
  enabled and no `existingClaim`.
- `templates/deployment.yaml`: the `aifactory-data` volume becomes the claim
  when enabled, else stays `emptyDir: {}`.
- When enabled, the pod gets `fsGroupChangePolicy: OnRootMismatch` unless the
  operator set one. The default policy makes every file group-writable on each
  mount, and the app refuses group-readable `mcp-credentials.json` and
  `mcp-servers.json` (`apps/backend/core/mcp_credentials.py`).
- When enabled, more than one pod (`replicaCount`, or `autoscaling.maxReplicas`;
  `rmux` pins the Deployment to 1) needs `ReadWriteMany`, else the render fails.
- All reads use `((.Values.persistence).data) | default dict`, so
  `helm upgrade --reuse-values` still renders.
- README section with the copy-out and copy-in commands and the limits.
  CHANGELOG entry under Unreleased, Fixed.
- The README upgrade starts from `helm get values -o yaml`, so earlier `--set` values
  (`postgres.bundled=true` in the quick start) are not dropped by `-f`.
- The README copy commands pick the pod by `component=server`: the Deployment's
  selector also matches the bundled Postgres pod. The upgrade block waits for
  the old pod to be deleted before the copy back.
- After the copy back the block restarts the Deployment and waits for it. The
  new pod booted on the empty volume and caches the token, JWT secret and MCP
  files it found then. The archive leaves out the volume root, so its setgid
  bit and `OnRootMismatch` are unaffected.
- The archive may be the only copy: the copy-out block sets `set -C`, and the
  README says to resume a stopped upgrade without re-running that block.
- With several server pods each has its own folder: the operator picks one by
  name and runs one replica until the data is back.

## Alternatives rejected

- StatefulSet or `helm.sh/resource-policy: keep`: a larger change and a
  different shape from TFactory and from the workspaces claim.
- Reusing the workspaces volume: existing installs would need a layout move,
  and `workspaces` is off by default.
- Setting `AIFACTORY_SANDBOX_REPO_PVC` from the chart: it also turns on
  behaviour in investigation export. Outside this issue.
- A schema entry in `values.schema.json`: `workspaces` has none either and the
  schema allows extra keys.

## Risks

- Turning it on starts from an empty volume. Mitigated by the README copy steps.
- Turning it off again, `helm uninstall` or a rollback deletes the chart's
  claim. Documented.
- A release named so that the claim is `aifactory-data` collides with a claim
  made by hand. Documented: use `existingClaim`.
- Storage that ignores `fsGroup` needs a writable claim root. Documented.
- Not tried on a cluster.

## Verification

- O1: chart tests for the claim, the existing claim and the change policy.
- O2: the default-render test, and a hash of `helm template` before and after.
- O3: chart tests for the replica rule.
- O4: a test runs the README's own copy commands with BusyBox and checks the
  volume root keeps its mode; another checks the restart follows the copy back.
