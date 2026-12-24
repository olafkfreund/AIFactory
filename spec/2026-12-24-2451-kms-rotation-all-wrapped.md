---
status: approved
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
  reported under its full path. The CLI computes that path from `Path.home()`.
  It calls no function that creates a folder.
- Before any write the new root encrypts and decrypts a probe. If that fails,
  nothing is changed and the report says so.
- A database error fails that table and column in the report; the other tables
  and files still run. A batch is counted only after it commits.
- An error in the report, the log or the output is the exception's type only
  (and the driver's type). Its text can hold a whole file (a decode error) or
  row values. This is done in `rotate_root`, so direct callers get it too. The
  preflight keeps the full text: it only handles a probe of zero bytes. The
  CLI engine also uses `hide_parameters=True`.
- A JSON file is read again just before it is replaced. If it changed, it is
  left as it is and reported. A write between that read and the replace is still
  lost, so the application must be stopped.
- The CLI does not import `server.config`. That import writes `~/.aifactory/.token`
  and `.jwt_secret`, prints the first-run banner and fails when
  `APP_REQUIRE_ENV_SECRETS` is set without them. It does not read
  `.env`.
- The data folder is the optional `--data-dir` argument, else
  `APP_PROJECTS_DATA_DIR`, else `~/.aifactory` (the settings' default). Before
  the run the CLI prints the full folder path and which of the three JSON files
  are not there, so a wrong folder is visible. Decided by the manager on the
  owner's pre-approval of 2026-12-23. `server.paths` stays
  imported: its import creates nothing (`migrate_legacy_data` copies
  `~/.aifactory` onto itself, so it never does anything).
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

Documentation: the changelog, the two module docstrings, one note in
`docs/docs/concepts/audit-anchor.md`, the dead link to the old runbook, and a
"Rotating the KMS root key" section in `guides/deployment/runbook.md`:

- Suspend the `audit-anchor` and `tenant-teardown` CronJobs and wait for running
  jobs. Then scale the Deployment to 0.
- A one-off pod from the Deployment's pod template, with the same volumes. No
  probes. It gets the labels of the chart's own job pods (`jobPodLabels`,
  component `kms-rotate`): the chart's NetworkPolicy selects it, the Service and
  the Deployment do not.
- The chart's data volume is an `emptyDir`: the JSON files are gone when the web
  pod stops. The runbook says to copy them out first, rotate the copies and copy
  them into the new pod, or to enter the settings again.
- The new key comes from a Secret by reference. It is made into a file, never
  typed on a command line or written in a manifest.
- Before retiring the old root: re-wrap `LITELLM_MASTER_KEY_WRAPPED`, and write
  each tenant's Vault KV anchor key copy and its metadata
  (`anchor-key-metadata`, with the new key label) again from
  `audit_signing_keys`.
  Auditors read that copy.

There is no HTTP API change. The CLI gets one optional argument, `--data-dir`.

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
- The command does not write the Vault KV copy of a tenant anchor key. The
  auditor handover reads it (`audit-anchor.md`), so the runbook has the operator
  write it again.
- Errors name a type, not a message. An operator may need the KMS or database
  logs to find the cause.
- A rotation done with an earlier release left values on the old root. They can
  be recovered only while that root still exists (runbook, changelog).

## Verification

`tests/secrets/test_p2_rotation_all_places.py` with SQLite and two local Fernet
keys (18 tests): every model column, a re-run over a partial rotation, a value neither
root opens, the JSON files (both profile files), the list against the models,
the CLI end to end, the `--data-dir` argument and the
printed folder, a new root that opens old blobs (as AWS KMS does), a failed
preflight, a missing table, a failed commit, a value and a JSON file changed
mid-run, errors with no secrets, and the CLI in a fresh process with a temporary
`HOME` and no server secrets (no new file, no banner).
Cloud backends are not exercised. The asyncpg path is not run against a
Postgres server. The runbook is not run against a cluster, Vault or `psql`; its
`jq` filter was run on a sample deployment and the pod labels were matched
against the chart's selectors and its shell blocks were only
syntax-checked.
