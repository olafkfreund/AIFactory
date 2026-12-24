---
status: draft
issue: 2451
spec: spec/2026-12-24-2451-kms-rotation-all-wrapped.md
tiers:
  1: "heavy - security: rewrites every stored credential and signing key"
reviewers:
  - agy (plan)  # key handling, before approval
  - agy (diff)  # diff review; Claude implements
files:
  - intent/2026-12-24-2451-kms-rotation-all-wrapped.md
  - spec/2026-12-24-2451-kms-rotation-all-wrapped.md
  - plan/2026-12-24-2451-kms-rotation-all-wrapped.md
  - apps/web-server/server/crypto/rotation.py
  - apps/web-server/server/crypto/__main__.py
  - tests/secrets/test_p2_rotation_all_places.py
  - guides/deployment/runbook.md
  - CHANGELOG.md
dependencies: []
---

# Plan: KMS root rotation covers everything the root wraps (#2451)

`rotate_root` re-wraps only `kms_data_keys`. The root also wraps
`audit_signing_keys.wrapped_key` and directly encrypts the `EncryptedString`
columns, `project_settings.settings` and three JSON stores. These are lost when
the old root is retired. A re-run also reports every finished row as an error.

## Decisions

Decided by the manager on the owner's pre-approval of 2026-12-23:

- Covered: `kms_data_keys.wrapped_key`, `audit_signing_keys.wrapped_key`,
  `git_credentials.token`, `email_accounts.access_token` and `.refresh_token`,
  `llm_endpoints.api_key`, `oidc_refresh_sessions.idp_refresh_token`,
  `project_settings.settings` (`enc.v1:` text), and the sealed fields of
  `settings.json`, `claude-profiles.json`, `api-profiles.json`.
- Per value: open with the old root, else the new one, then wrap with the new
  one. Never skip on a new-root decrypt: AWS KMS opens a blob with whichever
  key made it. Neither opens it: write nothing, report it.
- Database: raw `sa.table` reads and writes, paged by primary key, one
  transaction per batch, update matches the old value. `kms_data_keys` also
  gets `kms_key_id` and `rotated_at`, as today.
- Files: re-seal with `secret_field`'s field lists, write with
  `atomic_write_secret_json` only if something changed.
- `claude-profiles.json` in the app data directory (`get_data_file`) is rotated
  too when it is another file (`extra_profiles` argument), reported by path.
- Preflight: the new root encrypts and decrypts a probe before any write.
- A database error is recorded per table and column and the run goes on. Batch
  counts are added after the commit. The engine uses `hide_parameters=True`.
- The CLI uses `create_async_engine` (asyncpg / aiosqlite) and
  `greenlet_spawn`; no psycopg.
- The report counts `rotated`, `skipped` (plaintext) and `failed` per table and
  file. A file that is absent is listed with zeros.
- `data_dir` is an optional argument of `rotate_root`; the CLI passes
  `get_settings().PROJECTS_DATA_DIR`.
- `LITELLM_MASTER_KEY_WRAPPED` is only warned about. The Vault KV copy of
  anchor keys is left (nothing reads it).
- The application is stopped during a rotation (runbook). No migration.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 Every root-wrapped value opens with the new root | `test_every_wrapped_column_moves_to_the_new_root`, `test_json_stores_move_to_the_new_root`, `test_rotation_list_matches_the_models`, `test_cli_rotates_database_and_data_dir`, `test_a_value_the_new_root_opens_is_still_wrapped_again`, `test_new_root_that_cannot_decrypt_changes_nothing`, `test_cli_uses_the_drivers_the_image_ships` | pre-merge |
| O2 A second run finishes a partial one | `test_second_run_finishes_and_loses_nothing` | pre-merge |
| O3 A value neither root opens is unchanged and reported | `test_value_neither_root_opens_is_left_as_it_is`, `test_value_changed_during_the_run_keeps_the_newer_value` | pre-merge |
| O4 The result names each table and file | the same tests (`report.places`, CLI output), `test_database_error_is_reported_and_the_rest_still_runs`, `test_batch_that_does_not_commit_is_not_counted` | pre-merge |

## Steps

1. One commit, test first:
   - `tests/secrets/test_p2_rotation_all_places.py` (new): the tests above,
     SQLite and two local Fernet keys. All fail before the change.
   - `apps/web-server/server/crypto/rotation.py`: add `_WRAPPED_COLUMNS`,
     `_rewrap`, `_rewrap_sealed`, `_rotate_column`, `_rotate_store`; add
     `places` to `RotationReport`; add `data_dir` and `extra_profiles` to
     `rotate_root`; add the preflight and the per-column error handling; drop the
     `rotated_at` skip; correct the module docstring.
   - `apps/web-server/server/crypto/__main__.py`: pass `data_dir`, print the
     `LITELLM_MASTER_KEY_WRAPPED` warning, print failures as `place:row`,
     run over the async driver (`_async_url`, `_rotate`), pass
     `extra_profiles`, correct the docstring and help text.
   - `guides/deployment/runbook.md`: section "Rotating the KMS root key",
     with the one-off pod; fix the dead link to the old runbook.
   - `CHANGELOG.md`: one line under Unreleased, Fixed.
   -> verify by `pytest tests/secrets -q`
   Deps: none
   Traps: never read these columns through the ORM models here; tests use no
   real KMS and a temporary HOME.
   Skills: none

## Post-merge

None. The command is run by an operator.

## Tests

`pytest tests/secrets tests/audit tests/test_profile_token_at_rest.py -q`.
Expected: all pass, cloud backends skip.
`tests/audit/test_security_event_coverage.py` has two failures
(`no such table: audit_logs`) that also occur on the base commit in this set.

## Rollback

A rotation already run is not undone by a revert: first rotate back with the
two keys swapped, then revert the commit.

## Deviations

None yet.

## Not verified

- No run against a Postgres server: the asyncpg statements were only compiled.
  Before approval or merge, the owner may want one run on a throwaway Postgres.
- The runbook pod: the `jq` filter was run on a sample deployment, not applied
  to a cluster.

## Evidence

## Review triage
