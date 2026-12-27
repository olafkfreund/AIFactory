---
status: approved
issue: 2513
author: olafkfreund
---

# Intent: the Helm chart can keep the app data folder on a volume (#2513)

Decided by the manager on the owner's pre-approval of 2026-12-23.

## Problem

The chart mounts `/home/nonroot/.aifactory` as an `emptyDir` and offers no
alternative (`charts/aifactory/templates/deployment.yaml`, volume
`aifactory-data`; confirmed on `dev` e94ed5de). An upgrade, rollout or eviction
deletes it. It holds portal settings, saved CLI profiles and MCP credentials,
`.jwt_secret` and `.token`. With `workspaces.enabled=false`, the default, it
also holds cloned repositories and their task specs. The project registry is in
the database and survives. This is the fault of TFactory#1915.

## Proposed outcome

- **O1.** With one value set, the data folder is on a volume (the chart's claim or the operator's own) and the app's 0600 files stay 0600 across restarts.
- **O2.** With nothing set, the rendered chart is byte-identical to before.
- **O3.** A replica count the volume cannot serve is refused at render time with a message that says what to set.
- **O4.** The chart README says how to copy the current data across the switch without losing it.

## Affected users and systems

Operators of the AIFactory Helm chart. No app code changes. No host is deployed
by this task.

## Constraints

- Off by default.
- Offline `helm template` only. No cluster is contacted.
- Same shape and value names as TFactory#1915.
- #2507 also changes this chart, so the diff stays small.

## Open questions

None. Settled by the manager:

- The chart does not set `AIFACTORY_SANDBOX_REPO_PVC` for Build Jobs. The README
  explains the claim name.
- No automatic data migration (no init container or hook). The operator copies.
