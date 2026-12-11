---
status: approved
issue: 2194
intent: intent/2026-11-23-2194-project-repositories.md
---

# Spec: projects hold many repos; service registry read

Paths are relative to `apps/web-server/server/` unless stated, re-read on
`origin/dev` at `34e19b4b` on 2026-12-05 (after #2200 and #2262). The
Alembic head is `6d2f0a9b8c41`. The intent keeps its 2026-11-23 slug and
approval; its line references are from that date and are superseded by the
ones here.

## Decisions taken from the intent's open questions

The owner approved this wave unseen, so the three open questions take their
written defaults:

1. Uniqueness is per org: `(org_id, match_key)`.
2. Only service keys may call the registry read. Users keep
   `GET /api/projects`.
3. On a duplicate, the oldest project keeps the link and the others are
   flagged `conflict`.

## Delivery

Two pull requests. The first holds D1 to D7 (backend), which is all
CFactory#574 needs. The second holds D8 (frontend) under its own plan. The
first pull request says "Part of #2194", so the issue stays open for D8.

## Design

### D1. Repository identity: new module `repo_ref.py`

`parse_repo_ref(url_or_ref, *, provider_hint=None) -> RepoRef | None`
returns these fields:
- `provider` ∈ {`github`, `gitlab`, `azure_devops`, `unresolved`}. These
  are the Factory `ProviderType` values.
- `instance`: lowercased host, plus `:port` when it is not the scheme
  default.
- `namespace`: the full path without a leading or trailing `/` or `.git`,
  case preserved.
- `match_key`: `instance + "/" + namespace.lower()`.

Accepted forms:
- `https://`, `http://`, `ssh://` and `git://` URLs;
- scp-like `git@host:path`;
- bare `host/path`.

Rules:
- **GitHub API hosts.** `api.github.com` maps to `github.com`. An
  `https://<host>/api/v3/repos/<o>/<r>` URL maps to `<host>` and `<o>/<r>`.
- **Provider detection:**
  - `github.com` gives `github`; `gitlab.com` gives `gitlab`;
  - `dev.azure.com` and `*.visualstudio.com` give `azure_devops`, with the
    `_git` segment stripped;
  - otherwise `provider_hint` (the project settings `gitProvider`);
  - otherwise `unresolved`.
- **GitLab path prefixes** are kept in `namespace` (e.g.
  `gitlab/group/sub/repo` for `https://corp/gitlab/group/sub/repo`).
  Consumers match a connection's web path prefix against the start of
  `namespace`, so no prefix knowledge is needed here.
- **Rejected inputs:** local paths, `file://`, and URLs with userinfo.
  `user@` is allowed only in the scp/ssh form.

`project_identity.normalize_repo_identity` is unchanged, so `repoIdentity`
stays byte-identical for current readers.

### D2. Table `project_repositories`

Migration `20261205_a4c7e19d2b60_project_repositories.py`, with
`down_revision` `6d2f0a9b8c41`. If another migration lands on `dev` first,
`down_revision` moves to that new head before the pull request opens. It follows the project_identity migration style:
`batch_alter_table`, named constraints, nullable additions.

Columns:

| Column | Type | Notes |
|---|---|---|
| `id` | String(36), uuid pk | |
| `project_id` | FK projects | not null, indexed |
| `org_id` | FK organizations | not null |
| `provider` | String(16) | not null |
| `instance` | String(255) | not null |
| `namespace` | String(512) | not null |
| `match_key` | String(768) | not null |
| `default_branch` | String(255) | nullable |
| `role` | String(16) | `primary`, `service`, `lib`, `docs` or `infra`; not null, default `service` |
| `status` | String(16) | `ok`, `unresolved` or `conflict` |
| `active_claim` | String(768) | nullable; `match_key` when the project is active and `status != conflict`, else NULL |
| `primary_for` | String(36) | nullable; `project_id` when this repo is the primary, else NULL |
| `created_at`, `updated_at` | | |
| `created_by` | FK users | nullable |

Constraints:
- `uq_project_repos_org_claim` unique `(org_id, active_claim)`.
  Because NULLs never collide, this enforces "one active project per repo
  per org" on SQLite and Postgres alike.
- `uq_project_repos_primary` unique `(primary_for)`: at most one primary
  per project.
- `uq_project_repos_project_match` unique `(project_id, match_key)`.

Rules, enforced in `project_store` inside one transaction:
- **Archive** (`_archive`) sets `active_claim = NULL` on the project's
  repos.
- **Reactivate** restores `active_claim`. A unique violation there means
  the repo is now held by another project, so the repo is set to
  `status = conflict` and stays readable. Reactivation itself still
  succeeds.
- **Primary invariant:**
  - when a project has 1 or more non-conflict repos, exactly one is
    primary;
  - the first repo added becomes primary;
  - deleting the primary while others exist returns 409 "promote another
    repository first";
  - deleting the last repo is allowed.

### D3. Backfill (runtime, idempotent)

There is no data migration; this follows the repo's runtime-fill pattern
(`project_store._upsert`). Function `backfill_repositories()` in
`project_store`:

- **When it runs:** at app startup, after `configure()`. On Postgres it
  holds an advisory lock; on SQLite it relies on the single writer.
- **Order:** active projects without repo rows, oldest `created_at`
  first, then archived ones.
- **Input:** `repo_identity`, else `settings.clonedFrom`, parsed with
  `parse_repo_ref(provider_hint=settings.gitProvider)`.
- **Result:**
  - the repo row is inserted as primary;
  - `default_branch` is set from `settings.clonedBranch` only when the
    project was created in clone mode, else NULL;
  - `status` is `ok`, or `unresolved` when the provider is unresolved.
- **Conflicts:** a claim conflict inserts the row as `status = conflict`
  with no claim and no primary, and logs it.
- **Report:** `GET /api/orgs/{org_id}/registry/conflicts` (org admin)
  lists conflicts and unresolved rows.
- **Repeat runs:** a project already holding repo rows is skipped.
- **One bad row** is logged and skipped; it never stops startup.

From now on, every project insert in `project_store._upsert` (312-370)
creates the primary row in the same transaction.

- `POST /api/projects` (`routes/projects.py:742-898`) saves in strict
  mode. A claim conflict there creates nothing and gives
  `409 {"detail": "Repository already belongs to another project in this organization"}`.
  The same check also runs before a clone starts, so a duplicate fails
  before any git work.
- Every other creator (the `projects.json` import, MCP project create)
  saves in the default mode: the project is created and the repo row is
  flagged `conflict`, as in the backfill.
- Only same-org projects are ever compared.
- `_save` (373-407) retries on `IntegrityError` to re-derive a slug. A
  claim conflict must not enter that retry: it is found by a query, and the
  insert runs in a savepoint whose `IntegrityError` is turned into the
  claim conflict.

The store returns the repos with each project: `_to_dict` (215-225) adds
`repositories`. That key is never written to `settings_json`. It is
included in `export_projects_json`, which is the rollback export the intent
asks for.

### D4. Repository routes

All under `/api/projects/{project_id}/repositories` in `routes/projects.py`.
P3 resolution comes first (`require_project_access`), so unknown and
invisible projects get the identical `404 Project not found` and too low a
role gets 403. Repo lookups run only after the project is authorized.

| Method and path | Role | Body / effect |
|---|---|---|
| `GET` | viewer | list |
| `POST` | admin | `{url, role?, default_branch?, provider?}` → parse, claim; 422 if unparseable, 409 if same-org conflict |
| `PATCH /{repo_id}` | admin | `{role?, default_branch?, provider?}`; setting `provider` resolves an `unresolved` row |
| `POST /{repo_id}:primary` | admin | makes it the primary |
| `DELETE /{repo_id}` | admin | per the D2 rules |

A `repo_id` that is not under that project returns 404.

`project_to_response` (`routes/projects.py:387-433`) gains
`repositories: [{id, provider, instance, namespace, defaultBranch, role,
primary, status}]`.

`repoIdentity` keeps its format and stays the primary repo's identity:
- the backfill never changes `projects.repo_identity`;
- when the primary changes (first repo added, `:primary`), the store sets
  `repo_identity` to `normalize_repo_identity("https://" + instance + "/" +
  namespace)`;
- when the last repo is removed, `repo_identity` becomes NULL.

### D5. Service keys

- **Migration:** `api_keys.user_id` becomes nullable, and two columns are
  added: `created_by` (FK users, nullable) and `tenant_id` (String(64),
  nullable).
- **Mint, list and revoke:** `routes/organizations.py`,
  `POST /api/orgs/{org_id}/service-keys`, with
  `GET /api/orgs/{org_id}/service-keys` and
  `DELETE /api/orgs/{org_id}/service-keys/{key_id}`.
  - Callers need `require_org_role("admin")`, and must be human users:
    key callers are refused.
  - Body: `{name, scopes, expires_in_days 1..365}`. Scopes must be a
    subset of `SERVICE_SCOPES = {"registry:read"}`; anything else gives
    422.
  - The new row has `user_id = None`, `created_by` set to the caller,
    `org_id` from the path, and `tenant_id = resolve_tenant(request)` when
    multi-tenant is on.
  - The raw key is returned once, in the existing `acw_` format.
  - List shows the preview, name, scopes, created_by, expiry and last
    used. Revoke hard-deletes, matching user keys.
- **User key routes** (`/api/keys`) are unchanged. They already filter by
  `user_id` and never see service keys.
- **Principal handling.** `_acw_principal` already yields
  `scoped_service` for `user_id is None`. Ownerless keys already skip the
  `api` rule in `authenticate_rest`. Two additions make sure a
  `registry:read` key reaches nothing else:
  1. `routes/project_authz._team_grant`: the scoped-service branch
     (99-104) applies only when the key's scopes reach a project role
     (`scope_ceiling(scopes) is not None`). `registry:read` gives `None`,
     so there is no default-team admin grant.
  2. `auth.py` `TokenAuthMiddleware.dispatch`, in the `acw_` branch
     (390-399): an ownerless key whose scopes are a non-empty subset of
     `SERVICE_SCOPES` may call only `GET /api/orgs/{org_id}/registry`.
     Any other path or method gets `403 {"error": "Forbidden"}` before
     the route runs. Many routes only need an authenticated caller
     (`GET /api/projects` returns an empty list, for example), so the
     limit has to sit in one place. Ownerless keys with other scopes
     behave as before.
  3. A test sweeps every route in the app table
     (`test_project_authz_route_table.py` pattern). A `registry:read` key
     must get 401, 403 or 404 everywhere except the registry read. The
     sweep includes the `/api/mcp-remote/` and `/api/mcp-stdio/` prefixes,
     which bypass the middleware and check keys themselves, and the
     WebSocket path, which already refuses ownerless keys
     (`auth.py:233-236`).
- **Last used.** The registry read updates `last_used_at` on the key, at
  most once a minute, with one conditional `UPDATE`. Nothing updates it
  today, and the registry read is the only thing a service key can call.

### D6. Registry read

`GET /api/orgs/{org_id}/registry?include_archived=false`, in
`routes/organizations.py`. It reads `request.state.user` itself and does
not use `get_current_user` or `require_org_role`, which need a user row.
A request with no credentials gets the middleware's 401, as on every
route.

- **Allowed caller:** an ownerless key with `registry:read` whose `org_id`
  equals the path org. Every other caller gets the identical
  `404 {"detail": "Not found"}`: users, user keys, the legacy shared token
  (whatever `LEGACY_SHARED_TOKEN_FULL_ACCESS` says), dev bypass, a
  different org, or an unknown org. This is unlike `require_org_role`'s
  403.
- **Multi-tenant.** When it is on, results are limited to projects whose
  stamp equals the key's stored `tenant_id`. The stamp is the registry
  entry's top-level `tenant_id`, and a project without one belongs to
  `DEFAULT_TENANT`, as in `_visible_projects` (`routes/projects.py:468-484`).
  The `X-Tenant-Id` request header is ignored on this route. A key with no
  `tenant_id` gets 404.
- **Response:**
  ```json
  {"org_id": "...", "projects": [{"id": "...", "name": "...",
   "slug": "...", "team_id": "...", "archived": false,
   "repositories": [{"id": "...", "provider": "...", "instance": "...",
    "namespace": "...", "default_branch": null, "role": "primary",
    "primary": true, "status": "ok"}]}]}
  ```
  It never includes `path`, `settings` or credentials. Ordering is by
  slug.
- **Errors** carry no detail beyond the fixed messages.

### D7. Audit

All events go through `services/audit_service.log_audit_event`, in the
request's DB session.

| Action | When |
|---|---|
| `registry.read` | each registry read: key id, org, project count |
| `service_key.create`, `service_key.revoke` | mint and revoke: actor, key id, scopes |
| `project_repo.add`, `.update`, `.primary`, `.remove` | repo changes: actor, project id, repo id, `match_key` |
| `project_repo.conflict` | backfill or reactivation conflicts |

The existing unused `ACTION_API_KEY_*` and `ACTION_PROJECT_*` constants
stay as they are.

### D8. Frontend (`apps/frontend-web/src/`), second pull request

The frontend has no organization settings page today. The second plan
decides where the Service keys section goes: the likely place is next to
`components/settings/sections/APIKeysSettings.tsx`.

- **Project settings.**
  - New section `repositories`: add it to `ProjectSettingsSection`, to
    `SectionRouter`'s switch and to the `AppSettings`
    `projectNavItemsConfig`.
  - Component `components/project-settings/RepositoriesSection.tsx`:
    - a list with provider, `instance/namespace`, role, default branch,
      primary and status badges;
    - admins can add by URL, set primary, change role or branch, resolve
      the provider of `unresolved` rows, and remove.
- **Org settings.** A Service keys section: create (name, scopes fixed to
  `registry:read`, expiry), list and revoke. The raw key is shown once
  with a copy button.
- **Plumbing.** `lib/api-adapter.ts` calls, `shared/types/project.ts`
  `ProjectRepository`, and vitest tests for both sections.

### Amendments for the D8 plan (2026-12-07)

- **E1. Service key scopes.** Since AIFactory#2315 a service key may carry
  `registry:read` and/or `grants:read` (`SERVICE_SCOPES`). The Service keys
  form offers both as checkboxes (at least one), instead of a fixed
  `registry:read`, because CFactory#575 needs `grants:read` keys.
- **E2. Where Service keys live.** In the app-level **API keys** settings
  section, below the existing MCP keys list (`McpApiKeysSettings.tsx`),
  reusing its org id (`aifactory.apiKeys.orgId` in local storage) and its
  show-once-and-copy pattern; there is no organization settings page.
- **E3. Role-unaware controls.** The frontend does not know the caller's
  project or org role. Admin controls are always shown; a `403` from the
  server is shown as an error, as the existing key screens do.

### Amendments after the plan review (2026-12-05)

The Codex plan review found gaps in D2, D3, D5 and the rollback. These
rules replace the text above where they differ. The plan carries them in
full.

- **D2.** `projects` gains `repos_backfilled_at` (nullable DateTime).
- **D2, claims.** Every path that archives a project releases its claims,
  including the overwrite import. Reactivating a project or moving it to
  another org re-claims its repos in the project's current org. If the
  primary is lost to a conflict, the oldest non-conflict repo is promoted.
  Repo changes of one project are serialized.
- **D3, input.** The repo is parsed from the original URL where one
  exists: `clonedFrom`, or the folder's git remote for a new local
  project, with userinfo dropped. Only legacy rows without a URL are
  parsed from `repo_identity`, which has lost the port.
- **D3, repeat runs.** The backfill selects projects whose
  `repos_backfilled_at` is NULL and stamps each one, so a repo an admin
  removed does not come back at the next start. The clone branch is kept.
- **D5, limits.** A "service key" is an ownerless key whose scopes are a
  non-empty subset of `SERVICE_SCOPES`. `mcp_remote.auth.authenticate`
  refuses service keys, which closes the remote and stdio MCP endpoints
  that bypass the middleware. `authenticate_rest` accepts them, and the
  middleware then allows only the registry read.
- **D5, management.** Mint, list and revoke all refuse API-key callers.
  List and revoke cover service keys only, never other ownerless keys.
- **D7.** `project_repo.conflict` is written by the store, in its own
  session, wherever a row is flagged.
- **Rollback.** A new `export-repositories` command writes the repo rows
  of active and archived projects. The order is: export, downgrade, then
  the previous release.

### Amendments after the diff review (2026-12-07)

The final Codex diff review of #2305 (gpt-6.2-astra, 2026-12-05) was NOT
READY with seven tenant-isolation findings. The cause is in this spec: it
scopes every new route by org and team (`require_project_access`,
`require_org_role`) and never by tenant, while only the list route
`_visible_projects` (`routes/projects.py:507-523`) applies the tenant
filter. These rules replace the text above where they differ. With
multi-tenant off, every tenant below is `DEFAULT_TENANT` and behaviour is
unchanged.

- **T0. One tenant rule.** A project's tenant is its registry entry's
  `tenant_id`, else `DEFAULT_TENANT`. A request's tenant is
  `resolve_tenant(request)`. One helper, `project_in_tenant(project,
  request)`, in `tenancy.py`, is the only place that compares them, and
  every check below uses it.
- **T1. Repository routes (D4).** After `require_project_access`, all five
  routes check T0. A project in another tenant gives the same
  `404 Project not found` as an unknown project. The check runs before any
  repo lookup.
- **T2. Registry read (D6).** Projects and their repo rows come from one
  read: one DB session and one transaction, and on Postgres
  `REPEATABLE READ`, so a project and its repos are never from two
  snapshots. `_registry` and `_attach_repos` do not read separately.
- **T3. Conflicts report (D3).** `GET /api/orgs/{org_id}/registry/conflicts`
  returns only rows whose project passes T0.
- **T4. Writes re-check scope (D2, D4).** Every repo write and every claim
  change re-reads the project's org, team, tenant and archive state inside
  the per-project serialized section, and compares them with what was
  authorized. If any changed, the write gives
  `409 {"detail": "Project changed; retry"}` and writes nothing. This
  covers a stale save after a scope move (it never writes into the
  destination project) and archive releasing claims (it releases only
  claims of the project as it is now, in the org it is in now).
- **T5. Service keys in a tenant (D5).**
  - Mint: when multi-tenant is on, the key's `tenant_id` is the caller's
    tenant, and a request without an `X-Tenant-Id` header gives 422
    instead of silently using `DEFAULT_TENANT`.
  - List and revoke return and accept only keys whose `tenant_id` equals
    the caller's tenant. Another tenant's key gives 404 on revoke.
  - Trust: like every other tenant check in AIFactory, this trusts the
    `X-Tenant-Id` header that the ingress stamps (`tenancy.py:1-10`). The
    plan records as a deployment precondition that the ingress overwrites
    any client-sent header (owner decision 2).
- **T6. Tests.** For each of T1 to T5, one test with multi-tenant on and
  two tenants in one org: tenant B's caller gets 404 (or an empty list) for
  tenant A's project, repos, conflicts and keys, and nothing is written.

**Owner decisions (2026-12-07)**

1. Existing single-project routes (`GET`, `PATCH`, `DELETE
   /api/projects/{id}`) stay out of this slice. A follow-up issue applies
   T0 to them.
2. The key's tenant comes from the ingress-stamped `X-Tenant-Id` header,
   as in the rest of the app. The plan records this as a deployment
   precondition. No server-side user-to-tenant mapping in this slice.

## Alternatives rejected

- **Global `(host, namespace)` uniqueness.** It leaks another org's use of
  a repo and blocks two tenants tracking one repo (intent decision).
- **A partial unique index referencing `projects.archived_at`.** Neither
  SQLite nor Postgres allows a cross-table partial index. The nullable
  `active_claim` column gives the same guarantee.
- **An Alembic data migration for the backfill.** The repo fills identity
  at runtime (`_upsert`), and a migration could not read `settings` or git
  remotes safely.
- **Widening `GET /api/projects` for service keys.** It mixes user and
  service semantics and would carry local paths and settings.
- **Reusing `project:read` for the registry.** It maps to viewer on every
  project route through `scope_ceiling`.
- **Extending `normalize_repo_identity`.** It would change the
  `repoIdentity` existing readers see.

## Risks

- **A nullable `api_keys.user_id`** touches code that assumes an owner:
  `ApiKey.user`, `_lookup_by_digest` owner checks
  (`mcp_remote/auth.py:146-165`), and the WebSocket rejection
  (`auth.py:233-236`). Tests cover each path.
- **Registering a second folder of a repo now fails.** Until now two
  projects in one org could point at the same remote. `POST /api/projects`
  now answers 409 for the second. Existing duplicates keep working and are
  flagged `conflict`. Test or e2e flows that register one repo twice in
  one org must archive the first project or use another org.
- **The middleware limit on service keys** is a new early return in the
  auth path of every request. It applies only to ownerless keys whose
  scopes are all service scopes, and a test proves a user key and an
  ownerless `api` key are unaffected.
- **The backfill on large registries** runs once and is idempotent.
  Startup is held under the advisory lock on Postgres. The backfill logs
  progress and never blocks startup on a single bad row.
- **Path-prefixed GitLab** makes `namespace` carry the prefix. CFactory
  must strip it using its connection's web path. That is documented in the
  D6 consumer notes and in #574's spec.
- **Unresolved providers** stay usable but are flagged until an admin
  fixes them.

## Verification

- **Unit, `repo_ref`.** Every accepted form:
  - GitHub, `api.github.com`, GHE `/api/v3`;
  - GitLab with subgroups, port and path prefix;
  - Azure DevOps `_git`;
  - scp-like, bare.

  Plus rejections (local, file://, userinfo) and `match_key` case-folding.
- **Migration.** SQLite upgrade and downgrade per
  `test_project_identity_migration.py`, and Postgres under
  `tests/postgres/`:
  - existing rows survive;
  - `api_keys.user_id` becomes nullable;
  - constraints exist.
- **Store.**
  - Primary invariant.
  - Claim uniqueness within an org, and the same repo allowed in two orgs.
  - Archive releases the claim; reactivation gives a conflict when the
    repo is taken.
  - Backfill: oldest wins, idempotent, unresolved provider, remote-less
    project has zero repos.
  - `POST /api/projects` creates the primary, and a same-org duplicate
    gives 409.
- **Routes.**
  - Identical 404 for unknown and invisible projects; 403 for a
    low-role caller.
  - `repo_id` under another project gives 404.
  - Every D4 operation and its errors.
- **Service keys.**
  - Mint needs org admin and refuses key callers and non-service scopes.
  - The key is ownerless and works on the registry read.
  - The route-table sweep shows it is refused everywhere else.
  - Revoke works.
  - `last_used_at` is throttled.
- **Registry read.** The identical 404 for each listed caller kind, and
  multi-tenant filtering. The payload has no `path` or `settings`.
  `include_archived` works.
- **Audit.** One event per D7 action, with the listed fields.
- **Frontend (second pull request).** vitest covers both sections, plus
  typecheck and lint.
- **CI suites.** `pytest tests/ -m "not slow"`,
  `pytest apps/web-server/tests`, Postgres and the cq-ratchet all pass.
- **Live (after release).**
  - Mint a `registry:read` key (with the API until D8 ships) and read
    `/api/orgs/{org}/registry`. Both demo projects should be listed with
    their primary repos.
  - The legacy shared token gets 404 on that route.
  - An existing user key still works everywhere else.
