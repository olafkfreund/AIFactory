---
status: draft
issue: 2451
intent: intent/2026-12-24-2451-kms-rotation-all-wrapped.md
---

# Spec: KMS root rotation covers everything the root wraps (#2451)

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23.

`apps/web-server/server/crypto/rotation.py`:

- One fixed list of wrapped columns: `kms_data_keys.wrapped_key`,
  `audit_signing_keys.wrapped_key`, `git_credentials.token`,
  `email_accounts.access_token` and `.refresh_token`, `llm_endpoints.api_key`,
  `oidc_refresh_sessions.idp_refresh_token`, `project_settings.settings`. A
  test compares it with the models, so a new encrypted column cannot be missed.
- Columns are read and written raw (`sa.table`), so `EncryptedString` does not
  decrypt them. Rows are paged by primary key and committed per batch. The
  update matches the old value, so a concurrent write is reported, not lost.
- `settings.json`, `claude-profiles.json` and `api-profiles.json` under
  `PROJECTS_DATA_DIR` are re-sealed with the field lists of `secret_field.py`
  and written with `atomic_write_secret_json`.
- The credentials import writes `claude-profiles.json` to `~/.aifactory`. When
  that is not `PROJECTS_DATA_DIR`, this second file is rotated too and is
  reported under its full path.
- Before any write the new root encrypts and decrypts a probe. If that fails,
  nothing is changed and the report says so.
- A database error fails that table and column in the report; the other tables
  and files still run. A batch is counted only after it commits. Errors are
  printed without SQL parameters.
- The CLI runs `rotate_root` over the async drivers the image ships (asyncpg,
  aiosqlite) through SQLAlchemy's `greenlet_spawn`. No new dependency.
- One rule per value: open with the old root, else with the new one, then wrap
  with the new one. If neither opens it, nothing is written for it.
- A value opened by the new root is wrapped again on purpose. AWS KMS opens a
  blob with whichever key made it, so that decrypt does not show which root
  holds it.
- The report counts `rotated`, `skipped` (not encrypted: legacy plaintext) and
  `failed` per table and file. Any failure gives exit code 1, as before.
- The `rotated_at >= started_at` skip is removed: it never matched a value from
  an earlier run.

Documentation: a "Rotating the KMS root key" section in
`guides/deployment/runbook.md` (with a one-off pod built from the deployment's
pod template, and the dead link to the old runbook fixed), the two module
docstrings and the changelog. There is no HTTP API change.

## Alternatives rejected

- Only add `audit_signing_keys`: credentials and project settings are still
  lost when the old root is retired.
- Skip a value the new root can open: on AWS KMS this can leave it on the old
  key.
- Add psycopg to the image: a new runtime dependency for one command.
- A rotation status column or table: needs a migration and is not needed for a
  safe re-run.
- Move the columns to the per-organization data keys: a data migration, far
  larger than this issue.

## Risks

- A running application reads with one root only (Fernet, Vault, Azure, GCP).
  It would fail to read rotated values and could write a JSON store back
  without them. The runbook stops it first.
- Every value is one or two KMS calls. A large `oidc_refresh_sessions` table is
  slow and may hit rate limits; failed values are reported and a re-run fixes
  them.
- The copy of a tenant anchor key in Vault KV stays wrapped with the old root.
  Nothing reads it; the database row is authoritative.
- A rotation done with an earlier release left values on the old root. They can
  be recovered only while that root still exists (runbook, changelog).

## Verification

`tests/secrets/test_p2_rotation_all_places.py` with SQLite and two local Fernet
keys: every model column, a re-run over a partial rotation, a value neither
root opens, the JSON files (both profile files), the list against the models,
the CLI end to end, a new root that opens old blobs (as AWS KMS does), a failed
preflight, a missing table, a failed commit and a value changed mid-run.
Cloud backends are not exercised. The asyncpg path is not run against a
Postgres server, and the runbook pod is not run against a cluster.
