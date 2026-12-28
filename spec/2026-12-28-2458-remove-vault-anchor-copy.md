---
status: approved
issue: 2458
intent: intent/2026-12-28-2458-remove-vault-anchor-copy.md
---

# Spec: remove the Vault copy of tenant anchor keys that was never written (#2458)

Decided by the manager on the owner's pre-approval of 2026-12-23.

## Design

- `per_tenant_anchor_key.py`: delete `_write_vault_key`,
  `ensure_vault_key_written` (its retry, never called), the two path templates, the Vault step and the `vault_client` parameter.
- `tenant_reconciler.py`: the one call passes `(db, org.id)`. The issuance step
  stays: it writes `audit_signing_keys`, which the daily anchor job reads.
- No setting goes: every `AUDIT_ANCHOR_*` setting is used by the job or the
  chart for more than the copy. The chart check
  `perTenant` needs `tenant.isolationEnabled` stays; only its text changes.
- `iso27001-evidence.md` names one of these commands and a runbook that does not
  exist; it points to the guide and the real check function instead.
- The guide's handover commands (`aifactory audit export`, `aifactory kms
  unwrap`, `server.audit verify-anchor`) do not exist, so they go with the
  Vault step. The guide says where the key is and that no handover command
  ships.

## Alternatives rejected

- Adding `VaultClient.kv_put`: the issue's decision is to remove the copy.
- Removing the whole issuance step: it creates the database key the job reads.
- Removing the chart check on `perTenant`: it changes behaviour.

## Risks

- A copy an operator wrote by hand from the old runbook stays in Vault and is
  no longer updated on a KMS root rotation. Nothing reads it.
- Nothing shipped runs the reconciler, so `perTenant` still issues no key.

## Verification

The real reconciler on a real database with a real Fernet key and a Vault
client limited to its real methods; a fixed anchor signature checked through
the job's key reader.
