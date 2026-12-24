---
status: approved
issue: 2451
author: olafkfreund
---

# Intent: KMS root rotation leaves values on the old root (#2451)

## Problem

`python -m server.crypto rotate-root` re-wraps only `kms_data_keys`. The KMS
root also wraps the audit signing keys (`audit_signing_keys.wrapped_key`), and
it directly encrypts the `EncryptedString` columns (git tokens, email OAuth
tokens, LLM API keys, SSO refresh tokens), `project_settings.settings` and the
sealed fields of `settings.json`, `claude-profiles.json` and
`api-profiles.json` (and a second `claude-profiles.json` in `~/.aifactory`
when that is another directory). All of these stay on the old root. Once it is retired they
cannot be read. The command still reports success.

It also cannot be run twice: a value already on the new root fails to open with
the old one and is reported as an error.

The command also builds a synchronous Postgres engine, and the shipped image has
no synchronous Postgres driver (`requirements.lock` has no psycopg), so it
cannot run on a production install. Read from the code, not reproduced.

## Proposed outcome

- **O1.** After a rotation every root-wrapped value in the database and in the
  JSON files opens with the new root.
- **O2.** A second run after a partial one finishes it without errors.
- **O3.** A value that neither root opens is left unchanged and reported.
- **O4.** The result says what was done for each table and file.
- **O5.** The command needs no server secret and creates no file that was not
  there.
- **O6.** No error text or report holds a secret.

## Affected

Operators who rotate the KMS root: the CLI, `server/crypto`, the deployment
runbook.

## Constraints

- No database migration, no new dependency or setting. One optional CLI
  argument, `--data-dir`.
- Tests use SQLite and a local Fernet key only.

## Open questions

None. Decided by the manager on the owner's pre-approval of 2026-12-23:

- The scope is everything the root wraps, not only the two tables in the issue.
- `LITELLM_MASTER_KEY_WRAPPED` is an env value the command cannot write. It
  warns about it; the operator re-wraps it.
- The application is stopped during a rotation. The runbook says so; the
  command does not check it.
- The command does not import the server settings. It takes an optional
  `--data-dir`, else `APP_PROJECTS_DATA_DIR`, else `~/.aifactory`, and prints the
  folder and the JSON files missing there.
- The runbook also covers the CronJobs, the one-off pod, the `emptyDir` JSON
  files and the Vault KV copy of the anchor keys.
