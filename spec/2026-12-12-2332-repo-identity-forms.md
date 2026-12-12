---
status: approved
issue: 2332
intent: intent/2026-12-12-2332-repo-identity-forms.md
---

# Spec: one repository has one identity in the project registry

## Design

Three changes, all in the web server. No schema change, no API shape change.

### 1. Parser rules (`apps/web-server/server/repo_ref.py`)

`parse_repo_ref` gains these rules. `RepoRef` and the function signature do not change.

- **`www.github.com`** is `github.com`, next to the existing `api.github.com` rule (line 94).
- **GitHub: owner and repository only.** When the host is `github.com`, keep the first two path segments and drop the rest (`/tree/main`, `/pull/3`, `/blob/...`). Only for the host `github.com`: a self-hosted server that an admin marked `github` may live under a path prefix, and cutting there could name the wrong repository.
- **GitLab: cut at `/-/`.** When the provider is `gitlab` or `unresolved`, drop the first path segment that is exactly `-` and everything after it. GitLab reserves `-` for its own routes, so it is never part of a group or project path. `unresolved` is included because a self-hosted GitLab is `unresolved` until an admin names its provider.
- **`.git` in any letter case** is stripped from the last segment, after the two cuts above, and repeatedly (`repo.git.git` gives `repo`), so that parsing a result again gives the same result.
- **Azure DevOps on `visualstudio.com`.**
  - `<org>.visualstudio.com/...` becomes instance `dev.azure.com` with `<org>` as the first namespace segment. A leading `DefaultCollection` segment is dropped (the legacy collection name; the same repository).
  - `vs-ssh.visualstudio.com` (the legacy SSH host) is treated like `ssh.dev.azure.com` (line 100): instance `dev.azure.com`, leading `v3` dropped, no org added. Without this rule the mapping above would read `vs-ssh` as an organization.
  - A port other than the default stays part of the instance, as today, and such a host is not mapped.
- **Azure clone URL with the organization before `@`.** In `_split` (line 54), userinfo is also accepted when all of these hold: there is no password; the host is `dev.azure.com` or `<org>.visualstudio.com`; and the name before `@` equals the organization (the first path segment on `dev.azure.com`, the subdomain on `visualstudio.com`), compared without letter case. This is exactly the URL Azure's Clone dialog shows. Everything else is refused as today: `user:password`, a name that is not the organization, and any name before `@` on another host, where it can be a token (`https://<token>@github.com/...`). The name never reaches the result.
- **SSH clone address with any user.** The form `<user>@<host>:<path>` is accepted for any user name, not only `git` (`_split`, line 41): `org-123@github.com:org/repo.git` gives `github.com/org/repo`. An SSH user name is not a credential, and this form cannot carry a password: `user:pw@host:path` does not match the form's pattern, falls through to the URL rules and is refused there. The user name never reaches the result. A `?query` or `#fragment` after the path is dropped in this form, as the URL forms already do. The `ssh://` URL form is not changed: it still accepts only `git`.

Known limit, not changed: `dev.azure.com/<org>/_git/<repo>` (Azure's short form when the repository is named after its project) keeps the identity `<org>/<repo>`, which differs from the long form `<org>/<project>/<repo>`.

### 2. Removing the primary (`apps/web-server/server/project_store.py`, `_remove_repository`, line 1190)

`project.repo_identity` is cleared when the removed row was the primary, as well as when no row is left. The existing rule still refuses to remove the primary while another usable row exists, so this only happens when every other row is in conflict.

### 3. Re-key stored rows at start (`project_store.py`, `apps/web-server/server/database/engine.py`)

The registry is released (v3.24.0) and the startup backfill gave every project a row, so rows of the old form can exist. A new `arekey_repositories()` runs once per server start, directly after `abackfill_repositories()` (`engine.py` line 433), and logs its counts.

- **New identity of a row.** The row is parsed again from `https://<instance>/<namespace>`, with the row's provider as the hint. A row that no longer parses is left alone. An instance that carries a port (`ssh.github.com:443`) is kept as stored, because the `https://` form would drop a port that is only the default for `https`; such a row can still get a new namespace.
- **Picking projects.** A first scan, without locks, only finds the projects that have a row whose identity would change. Nothing is decided from that scan.
- **Per project**, active projects before archived ones and older before newer (the backfill's order), each in its own savepoint so one failure does not stop the rest: lock the project, load its rows in the store's order (primary first, then oldest), compute the new identities from those rows, then write.
  - A row takes its new identity (provider, instance, namespace, match key; nothing else) when no other row of the project has that match key. A row with provider `unresolved` whose host is now known gets that provider, and status `unresolved` becomes `ok`. A provider an admin set is kept. A row in `conflict` stays in `conflict`.
  - A row whose new match key another row of the same project already has (`Owner/One` next to `Owner/One/tree/main`) cannot take it: the table allows a match key once per project. It keeps its stored identity and becomes `conflict`, with no claim and not primary, and is audited as `project_repo.conflict` with source `rekey`. If it is already in `conflict` it is left as it is, so later starts change nothing.
  - If anything was written, the project's claims are released and taken again with the existing `_reclaim` (source `rekey`). A row whose new identity another project already holds becomes `conflict`, loses primary, and is audited, exactly as on reactivation. The next usable row becomes primary. If the project has a primary afterwards, `repo_identity` is set from it.
- **Who keeps a contested repository.** A project whose rows did not change always keeps it, because its claim is never released. Between two projects whose rows both changed, the older project wins.
- **Nothing is deleted** automatically; an admin removes a row left in `conflict`.
- **Audit and log.** Only rows that end in `conflict` get an audit entry. A re-key without a conflict is not audited; the start log line carries the counts (`rekeyed`, `conflict`).
- **Locks and repeat runs.** It takes the same locks as the backfill (`_repo_lock`, `_bulk_lock`), so replicas starting together run it one after the other, and the second finds nothing to change. A second run changes nothing.
- A failure is logged and does not stop the server from starting (the hook already sits inside `seed_tenant_defaults`' non-fatal block).

## Alternatives rejected

- **No re-key; fix new input only.** Rows of the old form would keep a repository that does not exist, and the duplicate claim this issue is about would stay for them. The registry is live, so "no rows yet" cannot be shown.
- **Alembic data migration.** It would need the parser inside a migration file, or a copy of it, and it runs once: a row written by an old replica during a rolling deploy would be missed. The startup hook reuses the parser and the store's claim logic.
- **Re-key lazily when a row is read or written.** The registry read would then report old identities until someone touches the project, and the conflict would appear at an unrelated moment.
- **Delete a row that collapses onto another.** Silent data loss; `conflict` plus the existing admin view (`GET /api/orgs/{id}/registry/conflicts`) is the established way.
- **Accept any name before `@` without a password.** On GitHub and GitLab a lone name is often a token. The existing tests refuse `https://token@github.com/...` and that stays.
- **Accept any user in `ssh://` URLs too.** Not asked for; that form can carry a password, so it would need its own rule.
- **Cut to owner/repo for every `github` provider.** Wrong for a self-hosted server under a path prefix.

## Risks

- **A wrong rule merges two different repositories.** The cuts are narrow (host `github.com` only; the reserved `-` segment; `visualstudio.com` hosts) and each has a test for a form that must stay as it is (GitLab nested groups, a self-hosted host with a port).
- **Re-key marks a row `conflict` that was usable.** Intended when two projects named one repository; the row stays listed and audited. A project can lose its primary this way and gets the next usable row.
- **Readers of the registry** (CFactory) see `dev.azure.com/<org>/...` where they saw `<org>.visualstudio.com/...`. No such row is known in production, which uses GitHub.
- **Postgres.** The re-key uses the ORM and `_reclaim`, both already run on Postgres, but its own test runs on SQLite only.
- **Rolling deploy.** A replica still on the old version can write an old-form row after the re-key ran; the next start fixes it.

## Verification

- O1: `apps/web-server/tests/test_repo_ref.py`: `/tree/main`, `/pull/3`, `Repo.GIT` and `www.github.com` forms equal the plain form's identity. `apps/web-server/tests/test_project_repositories_api.py`: a second project adding `https://github.com/Owner/One/tree/main` after `https://github.com/Owner/One` gets 409.
- O2: `test_repo_ref.py`: `https://gitlab.com/g/sub/repo/-/tree/main` equals `https://gitlab.com/g/sub/repo`; a nested group path without `-` is unchanged.
- O3: `test_repo_ref.py`: `https://org.visualstudio.com/proj/_git/repo`, the `DefaultCollection` form and `org@vs-ssh.visualstudio.com:v3/org/proj/repo` (with `allow_userinfo`) equal `https://dev.azure.com/org/proj/_git/repo`.
- O4: `test_repo_ref.py`: `https://org@dev.azure.com/org/proj/_git/repo` is accepted with the plain form's identity; `https://org:pw@dev.azure.com/...`, `https://other@dev.azure.com/org/...` and `https://token@github.com/...` are refused. `test_project_repositories_api.py`: the route answers 201 for the Azure form.
- O1 (repeat parse): `test_repo_ref.py`: `repo.git.git` gives `repo`, and parsing `https://<instance>/<namespace>` of every accepted result whose instance has no port gives the same result.
- O7: `test_repo_ref.py`: `git@github.com:org/repo.git?ref=main` gives `org/repo`; `org-123@github.com:org/repo.git` and `deploy@github.com:acme/widgets` are accepted without `allow_userinfo` and equal the `git@` form's identity, and the user name appears in no field of the result; `org-123:pw@github.com:org/repo.git` is refused.
- O5: `apps/web-server/tests/test_project_repositories_store.py`: after removing the primary of a project whose other row is in conflict, `repo_identity` is `None`.
- O6: `test_project_repositories_store.py`: rows written in the old form are re-keyed by `arekey_repositories()`; a row that now collides with another project's claim is `conflict` and the holder is unchanged; two rows of one project that collapse to one identity leave the first with the identity and the other in `conflict` with its stored identity; a row with instance `ssh.github.com:443` is not changed; a second run returns zero changes and writes no audit entry.
