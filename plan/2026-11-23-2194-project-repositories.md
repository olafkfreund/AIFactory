---
status: draft
issue: 2194
spec: spec/2026-11-23-2194-project-repositories.md
coders:
  1: claude # Fable-only wave; independent: a pure module with its own tests
  2: claude # Fable-only wave; heavy: schema migration
  3: claude # Fable-only wave; heavy: claim uniqueness and startup backfill
  4: claude # Fable-only wave; heavy: project authorization on new routes
  5: claude # Fable-only wave; heavy: new credential type and auth middleware
  6: claude # Fable-only wave; heavy: tenant isolation of the registry read
  7: claude # Fable-only wave; heavy: proves the service key reaches nothing else
tiers:
  1: "standard — new local parser for untrusted URLs, with unit tests"
  2: "heavy — migration; api_keys.user_id becomes nullable"
  3: "heavy — migration of existing data at startup, concurrency on the claim"
  4: "heavy — security: role checks and identical 404 on new routes"
  5: "heavy — security: ownerless credentials and the auth middleware"
  6: "heavy — security: cross-org and cross-tenant isolation"
  7: "heavy — security: route sweep is the only check of the least-privilege invariant"
reviewers:
  - codex (plan) # default plan reviewer; heavy steps
  - codex (diff) # this wave implements with Claude only, so Codex reads the diff
files:
  - apps/web-server/server/repo_ref.py
  - apps/web-server/server/database/models.py
  - apps/web-server/server/database/__init__.py
  - apps/web-server/server/database/engine.py
  - apps/web-server/server/database/alembic/versions/20261205_a4c7e19d2b60_project_repositories.py
  - apps/web-server/server/project_store.py
  - apps/web-server/server/routes/projects.py
  - apps/web-server/server/routes/organizations.py
  - apps/web-server/server/routes/project_authz.py
  - apps/web-server/server/auth.py
  - apps/web-server/server/services/audit_service.py
  - apps/web-server/tests/test_repo_ref.py
  - apps/web-server/tests/test_project_repositories_migration.py
  - apps/web-server/tests/test_project_repositories_store.py
  - apps/web-server/tests/test_project_repositories_api.py
  - apps/web-server/tests/test_service_keys_registry.py
  - apps/web-server/tests/test_project_store.py # only if an existing assertion needs the new `repositories` key
  - apps/web-server/tests/test_projects_registry_api.py # same
  - apps/web-server/tests/test_project_authz_route_table.py # only the scoped-service grant test, if it needs a scope
  - tests/postgres/test_project_repositories_schema.py
  - plan/2026-11-23-2194-project-repositories.md
dependencies: []
---

# Plan: projects hold many repos; service registry read (backend)

This plan covers the backend of AIFactory#2194 (spec D1 to D7). The frontend
(spec D8) is a second pull request with its own plan, so the pull request for
this plan says "Part of #2194", not "Closes".

Paths below are under `apps/web-server/server/` unless they start with
`apps/` or `tests/`. Line numbers were read on `origin/dev` at `34e19b4b`.
Tests live in `apps/web-server/tests/`.

## Decisions (copied from the approved spec)

**Repository identity.** `repo_ref.parse_repo_ref(url_or_ref, *,
provider_hint=None)` returns `RepoRef(provider, instance, namespace,
match_key)` or `None`.
- `provider` is `github`, `gitlab`, `azure_devops` or `unresolved`.
- `instance` is the lowercased host, plus `:port` when the port is not the
  scheme's default.
- `namespace` is the full path without leading or trailing `/` and without
  `.git`, case preserved.
- `match_key` is `instance + "/" + namespace.lower()`.
- `project_identity.normalize_repo_identity` (34-55) is not changed.

**Table `project_repositories`.** Columns:

| Column | Type | Notes |
|---|---|---|
| `id` | String(36) pk, uuid | |
| `project_id` | String(36), FK `projects.id` | not null, indexed |
| `org_id` | String(36), FK `organizations.id` | not null |
| `provider` | String(16) | not null |
| `instance` | String(255) | not null |
| `namespace` | String(512) | not null |
| `match_key` | String(768) | not null |
| `default_branch` | String(255) | nullable |
| `role` | String(16) | `primary`, `service`, `lib`, `docs`, `infra`; not null, default `service` |
| `status` | String(16) | `ok`, `unresolved`, `conflict`; not null, default `ok` |
| `active_claim` | String(768) | nullable; equals `match_key` while the project is active and `status != conflict` |
| `primary_for` | String(36) | nullable; equals `project_id` on the primary repo |
| `created_at`, `updated_at` | DateTime | as on `Project` (models.py:336-344) |
| `created_by` | String(36), FK `users.id` | nullable |

Unique constraints: `uq_project_repos_org_claim (org_id, active_claim)`,
`uq_project_repos_primary (primary_for)`,
`uq_project_repos_project_match (project_id, match_key)`. NULLs never
collide, on SQLite and Postgres alike.

**Rules.**
- Uniqueness is per org. Two orgs may hold the same repo. A conflict
  message never names another project.
- `role == "primary"` exactly when `primary_for` is set. A project with one
  or more non-conflict repos has exactly one primary. The first repo added
  becomes primary whatever role was sent.
- A `conflict` row has no claim and is never primary. To resolve it, an
  admin deletes it and adds the repo again once it is free.
- An `unresolved` row (unknown provider) still holds its claim and may be
  primary. Setting its provider makes it `ok`.
- Archiving a project sets `active_claim = NULL` on its repos. Reactivating
  restores it. If another project now holds the repo, that row becomes
  `conflict` (and loses primary) and the reactivation still succeeds.
- Deleting the primary while other non-conflict repos exist gives 409.
  Deleting the last repo is allowed.
- `projects.repo_identity` stays the primary repo's identity: the backfill
  never changes it; a change of primary sets it to
  `normalize_repo_identity("https://" + instance + "/" + namespace)`;
  removing the last repo sets it to NULL.

**Service keys.** Ownerless `acw_` keys (`user_id` NULL) bound to one org,
scopes limited to `SERVICE_SCOPES = {"registry:read"}`. Such a key may call
only `GET /api/orgs/{org_id}/registry`. Everything else answers 403 from
the middleware, and the registry answers the identical
`404 {"detail": "Not found"}` to every caller that is not an ownerless
`registry:read` key of the path org.

**Registry payload** (CFactory#574 and #575 read this; do not rename
fields):

```json
{"org_id": "...", "projects": [{"id": "...", "name": "...", "slug": "...",
 "team_id": "...", "archived": false,
 "repositories": [{"id": "...", "provider": "...", "instance": "...",
  "namespace": "...", "default_branch": null, "role": "primary",
  "primary": true, "status": "ok"}]}]}
```

Projects are ordered by slug. No `path`, no `settings`, no credentials.

## Steps

1. New `repo_ref.py` and `apps/web-server/tests/test_repo_ref.py`.
   - A frozen dataclass `RepoRef` and `parse_repo_ref` as in Decisions.
     Constants `PROVIDERS = ("github", "gitlab", "azure_devops")` and
     `ROLES = ("primary", "service", "lib", "docs", "infra")`.
   - Accepted: `https://`, `http://`, `ssh://`, `git://` URLs; scp-like
     `git@host:path`; bare `host/path` (no scheme, first segment contains a
     dot or a port).
   - `api.github.com` maps to instance `github.com`.
     `https://<host>/api/v3/repos/<o>/<r>` maps to `<host>` and `<o>/<r>`.
   - Provider: `github.com` → `github`; `gitlab.com` → `gitlab`;
     `dev.azure.com`, `ssh.dev.azure.com` and `*.visualstudio.com` →
     `azure_devops` with the `_git` segment removed (and the `v3/` prefix
     of the Azure SSH form); else `provider_hint` when it is in
     `PROVIDERS`; else `unresolved`.
   - GitLab path prefixes stay in `namespace`.
   - Return `None` for: empty input; local paths (`/`, `.`, `~`);
     `file://`; any URL with userinfo except `git@` in the scp and `ssh://`
     forms; a path with fewer than two segments; a namespace longer than
     512 or an instance longer than 255 characters.
   - Use `urllib.parse.urlsplit` as `project_identity.py:42-50` does. No
     new dependency.
   - Check: `apps/backend/.venv/bin/pytest apps/web-server/tests/test_repo_ref.py -q -o asyncio_mode=auto`.
     The tests cover every accepted form (GitHub, `api.github.com`, GHE
     `/api/v3`, GitLab with subgroups, a port and a path prefix, Azure
     DevOps `_git`, scp-like, bare), every rejection, `match_key`
     case-folding, and that `normalize_repo_identity` output is unchanged
     for the same inputs.
   Deps: none
   Traps: an `https://user:pass@host/...` URL must be rejected, not
   stripped, so a credential never reaches the table or a log. Do not log
   the raw input.

2. Model and migration.
   - `database/models.py`: add class `ProjectRepository` after `Project`
     (after line 357) with the columns and three named unique constraints
     from Decisions, plus `Index("ix_project_repositories_project_id",
     "project_id")`. Export it in `database/__init__.py` (import list near
     line 10 and `__all__` near line 42).
   - `database/models.py:476-478`: `ApiKey.user_id` becomes
     `Mapped[str | None]`, `nullable=True`. Add
     `created_by: Mapped[str | None]` (String(36), FK `users.id`,
     nullable) and `tenant_id: Mapped[str | None]` (String(64), nullable).
     Line 500: `user: Mapped["User | None"]`, and give the relationship
     `foreign_keys=[user_id]`, because `created_by` is a second FK to
     `users`. `User.api_keys` (line 111) needs
     `foreign_keys="ApiKey.user_id"` for the same reason.
   - New `database/alembic/versions/20261205_a4c7e19d2b60_project_repositories.py`:
     `revision = "a4c7e19d2b60"`, `down_revision = "6d2f0a9b8c41"`. Copy the
     style of `20261119_3c8e5a1d7f42_project_identity.py`:
     `op.create_table` with named constraints, and
     `op.batch_alter_table("api_keys")` for the nullable change and the two
     new columns (named FK `fk_api_keys_created_by_users`).
   - `downgrade()`: delete `api_keys` rows where `user_id IS NULL`, restore
     NOT NULL, drop the two columns, drop the table.
   - New `apps/web-server/tests/test_project_repositories_migration.py`
     (pattern: `test_project_identity_migration.py:1-60`, `PREV =
     "6d2f0a9b8c41"`, `REV = "a4c7e19d2b60"`): seed a user, org, project
     and a user-owned api key at `PREV`; upgrade; assert the rows survive,
     the table and its three constraints exist, `api_keys.user_id` accepts
     NULL; insert an ownerless key; downgrade; assert the user key remains,
     the ownerless key is gone and `user_id` is NOT NULL again.
   - New `tests/postgres/test_project_repositories_schema.py` (pattern:
     `tests/postgres/test_project_identity_schema.py`, markers `postgres`
     and `slow`): after `upgrade head`, assert the columns, that two rows
     with the same `(org_id, active_claim)` raise `IntegrityError`, that
     two rows with NULL `active_claim` do not, and that
     `api_keys.user_id` is nullable.
   - Check: `apps/backend/.venv/bin/pytest apps/web-server/tests/test_project_repositories_migration.py apps/web-server/tests/test_project_identity_migration.py -q -o asyncio_mode=auto`.
     The Postgres test runs in CI (`ci.yml:275`).
   Deps: none
   Traps: before opening the pull request, list the Alembic heads again.
   Other teams add migrations in this wave; if `dev` has a new head, set
   `down_revision` to it and update `PREV`. Two heads break startup. The
   SQLite batch alter rebuilds `api_keys`: keep every existing column,
   including `autonomy_ceiling`.

3. `project_store.py`: repos, claims, backfill.
   - Add `"repositories"` to the keys left out of the settings blob
     (line 65 `_IDENTITY_KEYS`, used at 360 and 380-384), so the list never
     reaches `settings_json`.
   - `_load` (410-417): after loading the projects, load their
     `ProjectRepository` rows in one query and attach them. `_to_dict`
     (215-225) adds `repositories`: a list of dicts with `id`, `provider`,
     `instance`, `namespace`, `default_branch`, `role`, `primary` (bool),
     `status`, ordered primary first, then `created_at`. A project with
     none gets `[]`.
   - Add `class RepoClaimConflictError(ValueError)` and
     `class RepoRuleError(ValueError)` next to `SlugConflictError` (71-76).
   - Internal `_claim_and_insert(s, project_row, ref, *, role,
     default_branch, created_by, strict)`:
     1. status is `unresolved` when `ref.provider == "unresolved"`, else
        `ok`;
     2. query for a row with the same `org_id` and
        `active_claim == ref.match_key`; if found, it is a conflict;
     3. otherwise insert inside `async with s.begin_nested()` with
        `active_claim = match_key` when the project is not archived, and
        primary when the project has no primary; an `IntegrityError` on
        `uq_project_repos_org_claim` there is also a conflict;
     4. on a conflict: `strict=True` raises `RepoClaimConflictError`;
        `strict=False` inserts the row with `status = "conflict"`,
        `active_claim = NULL`, `primary_for = NULL`, role `service`, and
        logs the project id and `match_key`.
   - `_upsert` (312-370): when the project row is new (`row is None` at
     line 316) and a repo is known, call `_claim_and_insert` after the
     flush at line 370. The input is `parse_repo_ref(entry.get("clonedFrom")
     or repo, provider_hint=(entry.get("settings") or {}).get("gitProvider"))`.
     `default_branch` is `entry.get("clonedBranch")` only when
     `clonedFrom` is set. `_upsert` and `_save` (373) gain
     `strict_repo_claim: bool = False`; `asave_projects` (514) and
     `save_projects` (509) pass it through.
   - `_upsert` with `reactivate=True` (368-369) on a row that was archived:
     restore `active_claim` per the reactivation rule in Decisions, one
     savepoint per repo row.
   - `_archive` (518-525): in the same transaction, set
     `active_claim = NULL` on the project's repo rows.
   - New public functions, each one transaction on the store's loop with an
     `a…` twin through `_arun` (pattern at 505-534):
     - `arepo_claimed(org_id, match_key) -> bool`;
     - `aadd_repository(project_id, ref, *, role, default_branch,
       created_by) -> dict` (strict; a duplicate `(project_id, match_key)`
       raises `RepoRuleError("Repository is already in this project")`);
     - `aupdate_repository(project_id, repo_id, *, role=None,
       default_branch=None, provider=None) -> dict`. `role` may be
       `service`, `lib`, `docs` or `infra`; changing the primary's role
       raises `RepoRuleError("Promote another repository first")`.
       Setting `provider` on an `unresolved` row sets `status = "ok"`;
     - `aset_primary_repository(project_id, repo_id) -> dict`: a
       `conflict` row raises `RepoRuleError`. Otherwise clear the old
       primary (`primary_for = NULL`, role `service`), flush, set the new
       one (role `primary`), and update `projects.repo_identity`;
     - `aremove_repository(project_id, repo_id) -> dict`: the rules in
       Decisions; returns the removed row's dict for the audit event;
     - `aregistry(org_id, include_archived) -> list[dict]`: every project
       of the org, all teams, each with `id`, `name`, `slug`, `team_id`,
       `archived`, `tenant_id` (from the blob, for the caller's filter) and
       `repositories`, ordered by slug;
     - `aregistry_conflicts(org_id) -> list[dict]`: repo rows of that org
       with status `conflict` or `unresolved`, with their project id.
     A `project_id` or `repo_id` that does not exist, or a repo under
     another project, raises `LookupError`.
   - `abackfill_repositories() -> dict` (counts: `created`, `conflict`,
     `skipped`): one transaction. On Postgres
     (`s.bind.dialect.name == "postgresql"`) first run
     `SELECT pg_advisory_xact_lock(:k)` with a new module constant key.
     Select projects that have no repo row, active ones first, then
     archived, each group by `created_at`, then `id`. For each, in its own
     savepoint: parse `row.repo_identity`, else the blob's `clonedFrom`,
     with the `gitProvider` hint; no parse result means skip; else
     `_claim_and_insert(strict=False)`. An exception in one project is
     logged with the project id and the loop continues. It never changes
     `projects.repo_identity`.
   - `database/engine.py:426-429`: after `await aimport_pending()`, call
     `await abackfill_repositories()` (import by the same lazy form as line
     426) and log the counts.
   - New `apps/web-server/tests/test_project_repositories_store.py`
     (fixture pattern: `test_project_store.py:1-40`). Tests:
     primary invariant (first is primary, promote, delete-primary refused,
     delete-last allowed, `repo_identity` follows); claim unique within an
     org and allowed across two orgs; archive releases and reactivation
     (`import --overwrite` path, pattern at `test_project_store.py:223`)
     restores or flags `conflict`; backfill: oldest wins, second run
     changes nothing, unresolved provider, remote-less project gets zero
     rows, one bad row does not stop the rest; a new project saved in
     default mode with a taken repo is created with a `conflict` row and in
     strict mode raises and creates nothing; `repositories` is absent from
     `settings_json` and present in `export_projects_json` output.
   - Check: `apps/backend/.venv/bin/pytest apps/web-server/tests/test_project_repositories_store.py apps/web-server/tests/test_project_store.py -q -o asyncio_mode=auto`.
   Deps: 1, 2
   Traps:
   - `_save` (387-407) retries on any `IntegrityError` as a slug race. A
     claim conflict must never surface as a bare `IntegrityError`: catch it
     inside the savepoint.
   - The store has its own thread, loop and engine (module docstring,
     lines 8-11). All repo writes go through it; never write
     `project_repositories` from a request session.
   - `test_project_store.py:146` (`test_repo_identity_is_recorded_not_merged`)
     registers two projects with one remote and must still pass: default
     mode creates both.
   - The no-snapshot branch of `_save` (391-395) compares `_to_dict(row)`
     with the entry; make sure the added `repositories` key cannot cause a
     write loop or drop a save.
   - `seed_tenant_defaults` swallows exceptions (engine.py:430-431), so a
     broken backfill is silent: the store test, not startup, is the check.

4. `routes/projects.py`: repository routes and responses.
   - `project_to_response` (387-433): add `"repositories"`, mapped from
     `project_data.get("repositories", [])` to camelCase
     (`defaultBranch`); keep `repoIdentity` at line 432 as is.
   - `add_project` (742-898):
     - before the clone (before `_refuse_clone_overlap` at line 793) and
       only when `project.gitUrl` parses: if
       `await arepo_claimed(org_id, ref.match_key)`, raise 409 with detail
       `Repository already belongs to another project in this organization`;
     - line 890: `await asave_projects(projects, strict_repo_claim=True)`
       and map `RepoClaimConflictError` to the same 409, next to the
       `SlugConflictError` handler at 891-892;
     - build the response from the saved entry re-read with
       `aload_projects()`, so it carries `repositories`.
   - New routes after `remove_project` (ends at line 990), all with
     `project_id` in the path:

     | Route | Dependency | Result |
     |---|---|---|
     | `GET /{project_id}/repositories` | `require_project_access("viewer")` | 200, list |
     | `POST /{project_id}/repositories` | `require_project_access("admin")` | 201; body `{url, role?, default_branch?, provider?}` |
     | `PATCH /{project_id}/repositories/{repo_id}` | admin | 200; body `{role?, default_branch?, provider?}` |
     | `POST /{project_id}/repositories/{repo_id}:primary` | admin | 200 |
     | `DELETE /{project_id}/repositories/{repo_id}` | admin | 204 |

     Pydantic bodies with `extra="forbid"`; `role` is a `Literal` of the
     four non-primary roles; `provider` a `Literal` of `PROVIDERS`;
     `default_branch` max 255; `url` max 2048.
     Errors: unparseable `url` → 422 `Unrecognized repository URL`;
     `RepoClaimConflictError` → 409 with the detail above;
     `RepoRuleError` → 409 with its message; `LookupError` → 404
     `Repository not found`.
   - Audit each change through `log_audit_event` (audit_service.py:185)
     with the request `db` session, then `await db.commit()`: actions
     `project_repo.add`, `.update`, `.primary`, `.remove`; `user_id` from
     the principal (None for a key), `org_id` from `_access.org_id`,
     `resource_type="project_repository"`, `resource_id` the repo id,
     details `{project_id, match_key, api_key_id?}`. Add the constants
     `ACTION_PROJECT_REPO_ADD/UPDATE/PRIMARY/REMOVE/CONFLICT` after
     audit_service.py:83.
   - New `apps/web-server/tests/test_project_repositories_api.py`
     (fixture pattern: `test_projects_registry_api.py:21-100`): identical
     404 body for an unknown and an invisible project on all five routes;
     403 for a viewer on the four writes; a `repo_id` of another project →
     404; every operation and each error above; create with a taken repo →
     409 and no project row; project responses carry `repositories`; one
     audit row per change.
   - Check: `apps/backend/.venv/bin/pytest apps/web-server/tests/test_project_repositories_api.py apps/web-server/tests/test_projects_registry_api.py apps/web-server/tests/test_project_authz_route_table.py -q -o asyncio_mode=auto`.
   Deps: 3
   Traps:
   - `test_every_project_route_ws_and_mcp_tool_is_guarded`
     (test_project_authz_route_table.py:324) fails on any new project
     route without a guard. Use the dependency, not an inline check.
   - The handler touches the repo only after the dependency returned, so a
     caller without access cannot tell whether a `repo_id` exists.
   - `{repo_id}:primary` is one path segment. Confirm with a test that
     `DELETE /{repo_id}` and `PATCH /{repo_id}` still match plain ids and
     that `POST …/abc:primary` reaches the primary handler.
   - Use absolute `server.` imports for new lazy imports, as line 34 does
     (ruff TID252 and the cq-ratchet count relative ones).

5. Service keys and their limits.
   - `routes/organizations.py`, appended after `remove_member` (line 739
     onward; file ends at 819), with module constant
     `SERVICE_SCOPES = frozenset({"registry:read"})`:
     - `POST /{org_id}/service-keys` (201): dependency
       `require_org_role("admin")`. Refuse key callers first, as
       `api_keys.py:171-177` does (`request.state.user` has `api_key_id` →
       403 `Service keys cannot be created with an API key`). Body
       `{name (1..255), scopes (non-empty list), expires_in_days (1..365,
       required)}`; scopes not a subset of `SERVICE_SCOPES` → 422. Create
       `ApiKey(user_id=None, created_by=<caller id>, org_id=<path>,
       tenant_id=resolve_tenant(request) if multi_tenant_enabled() else
       None, …)` with the hash, prefix and naive-UTC expiry exactly as
       `api_keys.py:199-224`. Return the raw key once.
     - `GET /{org_id}/service-keys`: admin; rows with `org_id` and
       `user_id IS NULL`; fields `id, name, scopes, key_preview,
       created_by, created_at, expires_at, last_used_at`. Never the hash.
     - `DELETE /{org_id}/service-keys/{key_id}` (204): admin; hard delete
       where id, org and `user_id IS NULL` all match, else 404.
     - Audit `service_key.create` and `service_key.revoke` (new constants)
       with `resource_type="api_key"`, `resource_id` the key id, details
       `{scopes}`; commit in the same transaction as the change.
   - `routes/project_authz.py:99-104`: add
     `and scope_ceiling(principal.get("scopes")) is not None` to the
     scoped-service condition.
   - `auth.py:390-399`: after `_acw_principal(key)` is built, if
     `key.user_id is None` and the key's scopes are a non-empty subset of
     the service scopes, allow only method `GET` on a path matching
     `^/api/orgs/[^/]+/registry$`. Otherwise return
     `JSONResponse({"error": "Forbidden"}, status_code=403)` without
     calling the route. Put the scope set and the compiled pattern in
     `auth.py` as module constants; `routes/organizations.py` imports the
     scope set from there, so there is one definition.
   - Tests in new `apps/web-server/tests/test_service_keys_registry.py`:
     mint needs admin (member → 403), refuses a key caller, refuses other
     scopes (422) and a missing expiry; the stored row is ownerless with
     `created_by` set; list and revoke work and never show user keys;
     `/api/keys` never shows service keys; `_team_grant` gives a
     `registry:read` principal no role and an ownerless `api` principal
     the default-team grant as before; the middleware answers 403 to a
     service key on `GET /api/projects` and `POST /api/orgs/x/registry`,
     and leaves a user key and an ownerless `api` key untouched.
   - Check: `apps/backend/.venv/bin/pytest apps/web-server/tests/test_service_keys_registry.py apps/web-server/tests/test_project_authz_route_table.py tests/test_acw_rest_scope.py tests/test_acw_key_lookup.py tests/test_auth_acw_main_api.py tests/test_ws_acw_auth.py -q -o asyncio_mode=auto`.
   Deps: 2
   Traps:
   - `routes/api_keys.py:27` imports from `organizations.py`. Import its
     helpers (`_store_key_hash`, `KEY_PREFIX`, `KEY_PREVIEW_LENGTH`,
     `_extract_preview`) inside the handlers, with the repo's
     `# noqa: PLC0415` form, or the modules form a cycle.
   - Never log or audit the raw key or the hash.
   - `test_cross_team_and_cross_org_service_key_denial`
     (test_project_authz_route_table.py:656) builds a scoped-service
     principal by hand. If it has no project scope, give it one in the
     test; do not weaken the new condition.
   - `require_org_role` (organizations.py:162-214) loads a `User`, so
     dev-bypass admins may mint. That is intended for local use.

6. Registry read and the conflict report, in `routes/organizations.py`
   after the step 5 routes.
   - `GET /{org_id}/registry` with query `include_archived: bool = False`.
     No `get_current_user`, no `require_org_role`. Read
     `request.state.user`. Allowed only when it is a dict with
     `api_key_id`, `scoped_service` true, `"registry:read"` in `scopes`
     and `org_id` equal to the path. Then load the `ApiKey` row by id;
     when `multi_tenant_enabled()` and the row has no `tenant_id`, refuse.
     Every refusal raises the same
     `HTTPException(404, detail="Not found")`.
   - On success: `await project_store.aregistry(org_id, include_archived)`.
     When multi-tenant is on, keep only projects where
     `(tenant_id or DEFAULT_TENANT) == key.tenant_id`. Remove `tenant_id`
     from each project. Return the payload in Decisions.
   - Update `last_used_at` with one statement:
     `UPDATE api_keys SET last_used_at = :now WHERE id = :id AND
     (last_used_at IS NULL OR last_used_at < :now - 60 s)` (naive UTC).
   - Audit `registry.read` (new constant; `resource_type="organization"`,
     `resource_id=org_id`, details `{api_key_id, project_count, outcome:
     "ok"}`). For a refused caller that presented an API key, audit with
     `outcome: "denied"`, `org_id=None` and the path org in details (an
     unknown org id would break the FK). Commit once.
   - `GET /{org_id}/registry/conflicts`: `require_org_role("admin")`;
     returns `await project_store.aregistry_conflicts(org_id)`.
   - Tests added to `test_service_keys_registry.py`: the key reads its
     org; byte-identical 404 body for a JWT user who is org owner, a user
     key with `api`, the legacy token with
     `LEGACY_SHARED_TOKEN_FULL_ACCESS` on and off, `DISABLE_AUTH`, a
     service key of another org, and an unknown org id; no `path`,
     `settings` or `tenant_id` anywhere in the payload; non-default-team
     projects are included; archived ones only with
     `include_archived=true`, marked `archived: true`; multi-tenant on:
     only the key's tenant, the `X-Tenant-Id` header changes nothing, a
     key without `tenant_id` gets 404; `last_used_at` set on first read
     and not moved by a second read within a minute; one `registry.read`
     audit row per read; the conflicts route needs org admin.
   - Check: `apps/backend/.venv/bin/pytest apps/web-server/tests/test_service_keys_registry.py -q -o asyncio_mode=auto`.
   Deps: 3, 5
   Traps:
   - Do not derive the tenant from the request header here
     (`tenancy.resolve_tenant` reads `X-Tenant-Id`, which the caller
     controls). Use the key's stored `tenant_id`.
   - The conflicts path does not match the middleware pattern, so a
     service key gets 403 there. Keep the pattern anchored.
   - `log_audit_event` swallows its own errors; the read must still
     answer when the audit insert fails.

7. Sweep and full suites.
   - In `test_service_keys_registry.py`, add a sweep in the style of
     `test_project_authz_route_table.py:293-330`: build the real app with
     `create_app()`, mint a real `registry:read` key in the test database,
     and call every `APIRoute` in the route table with every method it
     declares, path parameters filled with placeholder values, using that
     key. Assert each answer is 401, 403 or 404, except
     `GET /api/orgs/{its org}/registry`, which is 200. Include routes
     under `/api/mcp-remote/` and `/api/mcp-stdio/` when those routers are
     mounted (enable them in the test as the route-table test does), and
     assert `auth._ws_acw_principal` returns `None` for the key.
   - Run the suites in Tests below and fix what this change broke. A
     failure that also happens on `origin/dev` is recorded in the pull
     request, not fixed here.
   - Check: the commands under Tests.
   Deps: 4, 5, 6
   Traps:
   - A route that answers 200, 422 or 500 to the service key is a finding
     against step 5, not a reason to add it to an allowlist. The only
     allowlisted route is the registry read.
   - Public paths (`auth.py:256-296`, such as `/api/health` and
     `/api/auth/`) need no credentials at all. List them explicitly in the
     test as public, with that reason, instead of skipping by prefix
     silently.
   - `uncollected-tests-allowlist.toml` must stay empty: new tests go only
     in `apps/web-server/tests/` and `tests/postgres/`, which CI collects.

## Post-merge

1. Nothing to deploy by hand in this plan. After the next release, the
   owner (or the release run) mints one `registry:read` key per org for
   CFactory through `POST /api/orgs/{org_id}/service-keys` and stores it
   in CFactory's secret store. This plan does not touch the cluster,
   secrets or factory-gitops.
2. Check the startup log of the first pod for the backfill counts, and
   `GET /api/orgs/{org_id}/registry/conflicts` for rows to fix.
3. Open the second plan for spec D8 (frontend).

## Tests

Run from the repository root.

```bash
apps/backend/.venv/bin/ruff check apps/web-server tests/postgres
apps/backend/.venv/bin/ruff format --check apps/web-server tests/postgres
apps/backend/.venv/bin/pytest apps/web-server/tests -q -o asyncio_mode=auto
apps/backend/.venv/bin/pytest tests/ -m "not slow" -q
```

Expected: all pass. `tests/postgres/ -m postgres` runs in CI with a
database (`ci.yml:275`); the cq-ratchet, security-lint and test-collection
workflows must stay green.

## Rollback

Revert the pull request, then `alembic downgrade 6d2f0a9b8c41`. The
downgrade deletes ownerless keys and drops `project_repositories`. Before
it, `python -m server.project_store export` writes every project with its
`repositories` list, which keeps the links. `projects.repo_identity` is
untouched by the backfill, so the reverted code reads the same identities
as before.

## Draft review

Pending.

## Deviations

None yet.

## Evidence

None yet.

## Review triage

None yet.
