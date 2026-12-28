---
status: approved
issue: 2458
author: olafkfreund
---

# Intent: remove the Vault copy of tenant anchor keys that was never written (#2458)

## Problem

The claim is true, read in the code.

- `issue_tenant_anchor_key()` writes the wrapped key to Vault with
  `vault_client.kv_put()`. `VaultClient` has no such method, so the call raises
  and the error is caught and logged as a warning.
- Nothing in the shipped product calls `reconcile_org` or `reconcile_all`, so
  the step is not even reached, and no per-tenant key is issued.
- The guide, the runbook and the chart say the keys are in Vault and tell the
  operator and the auditor to read them there.
- The issue text also says the metadata names the wrong KMS key. That metadata
  is only written by the same dead code.

## Proposed outcome

- **O1.** Issuing a per-tenant anchor key writes it to the database only; no
  code writes it to Vault.
- **O2.** An anchor signed before this change still verifies, and keys are read
  from the same place as before.
- **O3.** The guide, the runbook and the chart say where the keys are.

## Affected users and systems

Operators and auditors who read the guides; the web server.

## Constraints

- Signing keys: signing, checking and reading keys do not change.
- No database migration, no stored data deleted, no new setting.

## Open questions

None. That nothing runs the reconciler is a separate fault and stays.
