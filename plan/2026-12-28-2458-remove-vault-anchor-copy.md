---
status: approved
issue: 2458
spec: spec/2026-12-28-2458-remove-vault-anchor-copy.md
tiers:
  1: "heavy - signing keys: the write path of a tenant's anchor key changes; reading and checking must not"
  2: "light - text in one changelog entry, the guide, the runbook and the chart"
reviewers:
  - agy (plan) # another provider reads the plan against the code
  - agy (diff) # another provider checks the diff against the plan
files:
  - apps/web-server/server/services/per_tenant_anchor_key.py
  - apps/web-server/server/services/tenant_reconciler.py
  - tests/audit/test_per_tenant_reconciler_hook.py
  - tests/audit/test_anchor_key_no_vault_2458.py
  - docs/docs/concepts/audit-anchor.md
  - guides/deployment/runbook.md
  - guides/compliance/iso27001-evidence.md
  - charts/aifactory/values.yaml
  - charts/aifactory/templates/deployment.yaml
  - CHANGELOG.md
  - intent/2026-12-28-2458-remove-vault-anchor-copy.md
  - spec/2026-12-28-2458-remove-vault-anchor-copy.md
  - plan/2026-12-28-2458-remove-vault-anchor-copy.md
dependencies: []
---

# Plan: remove the Vault copy of tenant anchor keys that was never written (#2458)

## Why

`VaultClient` has no `kv_put` and nothing shipped runs the reconciler, so the
Vault copy was never written, while the guides tell people to read it.

## Proposed outcome

As O1–O3 of the intent.

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23. The spec has
the full design.

- Delete the Vault write in `per_tenant_anchor_key.py`; the database issuance
  and the reconciler step that calls it stay.
- `audit_anchor.py`, `audit_anchor_cron.py`, the models and migrations are not
  touched.
- No setting is removed. Guide, runbook and chart texts are corrected.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 | `test_reconciler_issues_the_key_to_the_database_only`, `test_new_key_issued` | pre-merge |
| O2 | `test_anchor_signed_before_still_verifies` | pre-merge |
| O3 | reading the diff of the guide, runbook and chart | pre-merge |

## Steps

1. Tests first, then remove the Vault write and its parameter.
   - Deps: none.
   - Traps: the reconciler swallows any error of the issuance step, so a wrong
     call would pass unseen: the test goes through the reconciler. Never print
     key material.
   - Skills: none.
2. Changelog, guide, runbook and chart texts.
   - Deps: 1.
   - Traps: `tests/helm` may assert the chart's failure text.
   - Skills: none.

## Tests

- `tests/audit/test_anchor_key_no_vault_2458.py` (new).
- `tests/audit/test_per_tenant_reconciler_hook.py`: the Vault cases go.
- All test files that name a changed module.
- `tests/helm`: no test names the failure text (`grep -rn perTenant tests/helm` finds nothing);
  `helm template` with `audit.anchor.enabled=true` and `perTenant=true` alone still refuses, with the new text.

## Rollback

Revert the commit. No data or stored format changes.

## Deviations

None yet.

## Evidence

- 1 red: `pytest tests/audit/test_anchor_key_no_vault_2458.py tests/audit/test_per_tenant_reconciler_hook.py` on dev's code → 4 failed, 4 passed
- 1: `pytest tests/audit/test_anchor_key_no_vault_2458.py tests/audit/test_per_tenant_reconciler_hook.py` → 8 passed
- 2: CHANGELOG.md
- 2: docs/docs/concepts/audit-anchor.md
- 2: guides/deployment/runbook.md
- 2: guides/compliance/iso27001-evidence.md
- 2: `helm template` on a chart copy without its sub-chart, `audit.anchor.enabled=true`, `perTenant=true` → refused with the new text; with `tenant.isolationEnabled=true` it renders
- O1: `pytest tests/audit/test_anchor_key_no_vault_2458.py tests/audit/test_per_tenant_reconciler_hook.py` → 8 passed
- O2: `pytest tests/audit/test_anchor_key_no_vault_2458.py` → pass, part of the 8 above
- O3: docs/docs/concepts/audit-anchor.md

## Review triage

- agy-plan r1: 5 findings
- agy-plan r1 F1 [blocker] `ensure_vault_key_written` was left behind and calls a deleted function => fixed (apps/web-server/server/services/per_tenant_anchor_key.py)
- agy-plan r1 F2 The guide names the check for the shared chain => fixed (docs/docs/concepts/audit-anchor.md)
- agy-plan r1 F3 The chart's changed failure text has no check in the plan => fixed (plan/2026-12-28-2458-remove-vault-anchor-copy.md)
- agy-plan r1 F4 The ISO 27001 guide names a command and a runbook that do not exist => fixed (guides/compliance/iso27001-evidence.md)
- agy-plan r1 F5 The test checks a removed log text => fixed (tests/audit/test_anchor_key_no_vault_2458.py)
- agy-diff r1: 3 findings
- agy-diff r1 F1 [blocker] A.18.1.3 still names the missing runbook => fixed (guides/compliance/iso27001-evidence.md)
- agy-diff r1 F2 A.12.4.3 still names an audit entry that is never written => fixed (guides/compliance/iso27001-evidence.md)
- agy-diff r1 F3 Two "Fixed" headings in the changelog => fixed (CHANGELOG.md)
