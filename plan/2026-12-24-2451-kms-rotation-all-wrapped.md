---
status: approved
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
  - docs/docs/concepts/audit-anchor.md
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
- `claude-profiles.json` in the app data directory is rotated too when it is
  another file (`extra_profiles` argument), reported by path. The CLI computes
  it as `Path.home() / ".aifactory" / "claude-profiles.json"`. It does not call
  `get_data_file`: that creates the folder.
- Preflight: the new root encrypts and decrypts a probe before any write.
- A database error is recorded per table and column and the run goes on. Batch
  counts are added after the commit. The engine uses `hide_parameters=True`.
- Errors carry the exception type only (`_reason`), inside `rotate_root`. An
  exception text can hold a whole file or row values. Only the preflight keeps
  the full text: its probe is 32 zero bytes.
- A JSON file is read again before the replace. If it changed, it is kept and
  reported.
- The CLI uses `create_async_engine` (asyncpg / aiosqlite) and
  `greenlet_spawn`; no psycopg.
- The report counts `rotated`, `skipped` (plaintext) and `failed` per table and
  file. A file that is absent is listed with zeros.
- `data_dir` is an optional argument of `rotate_root`.
- The CLI never imports `server.config`: that writes token files, prints the
  first-run banner and can fail without `APP_API_TOKEN`. It does not read
  `.env`. Importing `server.paths` creates nothing.
- Data folder: the optional `--data-dir` argument, else
  `APP_PROJECTS_DATA_DIR`, else `Path.home() / ".aifactory"`. Before the run the
  CLI prints `Data folder: <full path>` and, if any of the three JSON files is
  missing there, `Not there: <names>`. A wrong folder is then visible. The
  runbook tells people who set the folder in `apps/web-server/.env` to pass
  `--data-dir`.
- `LITELLM_MASTER_KEY_WRAPPED` is only warned about.
- The Vault KV copy of a tenant anchor key is read by auditors. The command
  does not write it. The runbook has the operator write it from the database.
- The application is stopped during a rotation (runbook). No migration.
- Runbook pod: CronJobs suspended and drained first; same volumes; no probes;
  new key from a Secret by reference.
  Its labels are those of the chart's `jobPodLabels` with component
  `kms-rotate`, built by `jq` from the Deployment's pod labels: name
  `<name>-kms-rotate`, the same instance, part-of `aifactory`. So the chart's
  NetworkPolicy selects it, and the Service and Deployment do not. With the
  chart's `emptyDir`, JSON files are copied out first or entered again. The runbook
  writes `anchor-key-wrapped` and `anchor-key-metadata` (version, org id, the new
  key label) for each tenant.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 Every root-wrapped value opens with the new root | `test_every_wrapped_column_moves_to_the_new_root`, `test_json_stores_move_to_the_new_root`, `test_rotation_list_matches_the_models`, `test_cli_rotates_database_and_data_dir`, `test_a_value_the_new_root_opens_is_still_wrapped_again`, `test_new_root_that_cannot_decrypt_changes_nothing`, `test_cli_uses_the_drivers_the_image_ships` | pre-merge |
| O2 A second run finishes a partial one | `test_second_run_finishes_and_loses_nothing` | pre-merge |
| O3 A value neither root opens is unchanged and reported | `test_value_neither_root_opens_is_left_as_it_is`, `test_value_changed_during_the_run_keeps_the_newer_value`, `test_json_store_written_during_the_run_keeps_the_newer_file` | pre-merge |
| O4 The result names each table and file, and the data folder | the O1 tests (`report.places`, CLI output), `test_data_dir_option_wins_and_the_folder_is_shown`, `test_database_error_is_reported_and_the_rest_still_runs`, `test_batch_that_does_not_commit_is_not_counted` | pre-merge |
| O5 No server secret needed, no new file | `test_cli_needs_no_server_settings_and_creates_no_file` (with and without `APP_REQUIRE_ENV_SECRETS`) | pre-merge |
| O6 No secret in errors | `test_errors_carry_no_file_content_or_row_values`, `test_row_and_value_errors_carry_no_exception_text` | pre-merge |

## Steps

1. One commit, test first. Tier heavy.
   - `tests/secrets/test_p2_rotation_all_places.py` (new, 18 tests): the tests
     above. SQLite, local Fernet keys, a temporary `HOME`.
   - `apps/web-server/server/crypto/rotation.py`: add `_WRAPPED_COLUMNS`,
     `_reason`, `_rewrap`, `_rewrap_sealed`, `_rotate_column`, `_rotate_store`
     (with the read-again check); add `places` to `RotationReport`; add
     `data_dir` and `extra_profiles` to `rotate_root`; add the preflight and the
     per-column error handling; drop the `rotated_at` skip; fix the docstring.
   - `apps/web-server/server/crypto/__main__.py`: drop the `server.config`
     import; add `--data-dir`; pick and print the data folder and the missing
     files as in Decisions; pass `data_dir` and `extra_profiles`; run
     over the async driver (`_async_url`, `_rotate`);
     print the `LITELLM_MASTER_KEY_WRAPPED` warning and failures as
     `place:row`; fix the docstring and help text.
   - `guides/deployment/runbook.md`: section "Rotating the KMS root key" as in
     Decisions; fix the dead link to the old runbook.
   - `docs/docs/concepts/audit-anchor.md`: after a rotation, write the Vault
     copy again.
   - `CHANGELOG.md`: one line under Unreleased, Fixed.
   red: `pytest tests/secrets/test_p2_rotation_all_places.py -q` (18 fail before
   the change)
   -> verify by `pytest tests/secrets -q` (27 pass, 6 cloud tests skip)
   Then check the runbook pod: run its `jq` filter on a sample Deployment with
   the chart's pod labels. The NetworkPolicy selector from
   `charts/aifactory/templates` must match the result. The Service and
   Deployment selectors must not.
   Deps: none
   Traps: never read these columns through the ORM models here. Never import
   `server.config` from the CLI. Never put `repr(exc)` in the report. Tests use
   no real KMS, database or `HOME`.
   Skills: none

## Post-merge

None. The command is run by an operator.

## Tests

`pytest tests/secrets tests/audit tests/test_profile_token_at_rest.py -q`.
Expected: 159 pass, 6 skip, 2 fail. The 2 failures are
`tests/audit/test_security_event_coverage.py` (`no such table: audit_logs`);
they also fail on the base commit in this set.
`tests/helm` is not run.

## Rollback

A rotation already run is not undone by a revert: first rotate back with the
two keys swapped, then revert the commit.

## Deviations

None yet.

## Not verified

- No run against a Postgres server: the asyncpg statements were only compiled.
  Before approval or merge, the owner may want one run on a throwaway Postgres.
- No cloud KMS or Vault was used.
- The runbook was not run against a cluster, Vault or `psql`. Its `jq` filter
  was run on a sample deployment, and the pod labels were matched against the
  selectors read from the chart templates, not against a rendered chart. Its shell blocks were only syntax-checked.

## Evidence

- 1 red: `pytest tests/secrets/test_p2_rotation_all_places.py` with the code of dev → 18 failed
- 1: 1484b644bc
- 1: `pytest tests/secrets` → 28 passed, 6 skipped
- 1: `pytest tests/secrets tests/audit tests/test_profile_token_at_rest.py` → 159 passed, 6 skipped, 2 failed; the 2 are the ones the plan names
- O1: `pytest tests/secrets/test_p2_rotation_all_places.py` → 19 passed
- O2: `pytest tests/secrets/test_p2_rotation_all_places.py` → 19 passed
- O3: `pytest tests/secrets/test_p2_rotation_all_places.py` → 19 passed
- O4: `pytest tests/secrets/test_p2_rotation_all_places.py` → 19 passed
- O5: `pytest tests/secrets/test_p2_rotation_all_places.py` → 19 passed
- O6: `pytest tests/secrets/test_p2_rotation_all_places.py` → 19 passed

## Review triage

- agy-plan r1: 5 findings
- agy-plan r1 F1 [blocker] high apps/web-server/server/config.py:300-316,442 & apps/web-server/server/paths.py:10 (plan:38-40,48-49): The CLI plan passes `get_settings().PROJECTS_DATA_DIR` and uses => fixed (dd06c78eab)
- agy-plan r1 F2 medium charts/aifactory/templates/cronjob-audit-anchor.yaml:15-92 & charts/aifactory/templates/deployment.yaml:24-31,483-496,870-871 (plan:49,77-78): The plan's runbook s => fixed (dd06c78eab)
- agy-plan r1 F3 medium apps/web-server/server/crypto/rotation.py:158-161 (plan:42-43,56-63): `hide_parameters=True` is only planned on the CLI's engine. Direct callers of `rotate_root(sy => fixed (dd06c78eab)
- agy-plan r1 F4 low apps/web-server/server/services/per_tenant_anchor_key.py:167-182 & docs/docs/concepts/audit-anchor.md:211-225 (spec:72-73, plan:50): The spec and plan state "The Vaul => fixed (dd06c78eab)
- agy-plan r1 F5 low apps/web-server/server/paths.py:79-83 (plan:36-37,59-61): Concurrent-write protection differs between DB and JSON stores — DB updates use compare-and-swap on the old  => fixed (dd06c78eab)
- agy-plan r2: 4 findings
- agy-plan r2 F1 medium spec/2026-12-24-2451-kms-rotation-all-wrapped.md:45-46 & plan/2026-12-24-2451-kms-rotation-all-wrapped.md:62,65-66 (vs apps/web-server/server/config.py:300-304): A => fixed (7bc3035952)
- agy-plan r2 F2 medium plan/2026-12-24-2451-kms-rotation-all-wrapped.md:49 (vs apps/web-server/server/paths.py:10,29-37 & spec/2026-12-24-2451-kms-rotation-all-wrapped.md:45-46): The pla => fixed (7bc3035952)
- agy-plan r2 F3 low spec/2026-12-24-2451-kms-rotation-all-wrapped.md:68-70 & plan/2026-12-24-2451-kms-rotation-all-wrapped.md:74 (vs charts/aifactory/templates/networkpolicy.yaml:11-28 & => fixed (7bc3035952)
- agy-plan r2 F4 low spec/2026-12-24-2451-kms-rotation-all-wrapped.md:76-78 & plan/2026-12-24-2451-kms-rotation-all-wrapped.md:70-71 (vs apps/web-server/server/services/per_tenant_anchor_ => fixed (7bc3035952)
- agy-diff r1: 2 findings
- agy-diff r1 F1 low [apps/web-server/server/crypto/rotation.py:194] & [apps/web-server/server/crypto/__main__.py:197-202]: `batch_size` is not validated to be `>= 1`. If a caller passes  => fixed (cfb947a746)
- agy-diff r1 F2 low [guides/deployment/runbook.md:185-194]: Step 6 scales `deployment/<name>` back up and immediately instructs copying the rotated JSON files into `deployment/<name> -c  => fixed (cfb947a746)
