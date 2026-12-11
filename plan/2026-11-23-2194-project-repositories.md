---
status: approved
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
  R2: codex # owner: cheapest capable coder (gpt-6.2-sol); independent of R3 once R1 is in
  R3: codex # same; independent store/read change
  R4: codex # same; owner chose gpt-6.2-sol for the CF#618 transaction fix after gpt-6-luna failed twice
  R5: codex # same; independent route change
tiers:
  1: "standard — new local parser for untrusted URLs, with unit tests"
  2: "heavy — migration; api_keys.user_id becomes nullable"
  3: "heavy — migration of existing data at startup, concurrency on the claim"
  4: "heavy — security: role checks and identical 404 on new routes"
  5: "heavy — security: ownerless credentials and the auth middleware"
  6: "heavy — security: cross-org and cross-tenant isolation"
  7: "heavy — security: route sweep is the only check of the least-privilege invariant"
  R1: "heavy — security: the one tenant comparison every check uses (manager-executed, small)"
  R2: "heavy — security: tenant inside authorization and a scope snapshot"
  R3: "heavy — security and concurrency: one snapshot, tenant-filtered conflicts"
  R4: "heavy — concurrency: stale save and archive after a scope move"
  R5: "heavy — security: service keys in a tenant"
  R6: "light — documentation of the ingress precondition (manager-executed)"
reviewers:
  - codex (plan) # default plan reviewer; heavy steps
  - codex (diff) # this wave implements with Claude only, so Codex reads the diff
  - codex (plan, R revision) # agent-team default plan reviewer for the 2026-12-07 revision
  - claude (diff, R revision) # R2-R5 are implemented by Codex, so Claude reads that diff
files:
  - apps/web-server/server/repo_ref.py
  - apps/web-server/server/database/models.py
  - apps/web-server/server/database/__init__.py
  - apps/web-server/server/database/engine.py
  - apps/web-server/server/database/alembic/versions/20261205_a4c7e19d2b60_project_repositories.py
  - apps/web-server/server/project_store.py
  - apps/web-server/server/project_registry.py # save wrappers pass strict_repo_claim through
  - apps/web-server/server/mcp_remote/auth.py # SERVICE_SCOPES and the MCP refusal of service keys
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
  - apps/web-server/tests/test_org_installation_wiring.py # its asave_projects stub must accept the new keyword
  - tests/test_auto_fix_pull_on_poll.py # same
  - tests/postgres/test_project_repositories_schema.py
  - apps/web-server/server/tenancy.py # R1 project_in_tenant
  - apps/web-server/tests/test_tenancy.py # R1
  - docs/docs/environment-reference.md # R6 ingress precondition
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

`projects` gains `repos_backfilled_at` (DateTime, nullable): set once a
project's repos have been derived, so a repo an admin removed is not
created again at the next start.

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
- Archiving a project sets `active_claim = NULL` on its repos, on every
  path that archives (the route and the overwrite import).
- Reactivating a project, or moving it to another org (the overwrite
  import can do both), re-claims its repos in the project's current org.
  A repo another project now holds becomes `conflict` and loses primary.
  If the project is then left without a primary, its oldest non-conflict
  repo is promoted and `repo_identity` follows. The reactivation itself
  always succeeds.
- Repo changes of one project never overlap: each takes the store's repo
  lock and locks the project row.
- Deleting the primary while other non-conflict repos exist gives 409.
  Deleting the last repo is allowed.
- `projects.repo_identity` stays the primary repo's identity: the backfill
  never changes it; a change of primary sets it to
  `normalize_repo_identity("https://" + instance + "/" + namespace)`;
  removing the last repo sets it to NULL; a project whose repos are all
  `conflict` keeps the value it had.
- The repo is parsed from the original URL where one exists
  (`clonedFrom`, or the folder's git remote), because the stored
  `repo_identity` has lost the port. Legacy rows that only have
  `repo_identity` are parsed from it; a non-default port is then missing
  and an admin fixes the row by removing and adding it.
- Every `conflict` flagged by the store writes a `project_repo.conflict`
  audit event.
- Once a project's repos have been derived (`repos_backfilled_at` set),
  only repo operations change `projects.repo_identity`. A project save
  keeps the stored value, so an older copy of the project cannot put a
  former primary's identity back.
- A repo operation names the org the caller was authorized in. The store
  checks it against the project row it has locked and answers "not found"
  when they differ.

**Service keys.** Ownerless `acw_` keys (`user_id` NULL) bound to one org,
scopes limited to `SERVICE_SCOPES = {"registry:read"}`. A "service key"
below always means: ownerless, with a non-empty scope set inside
`SERVICE_SCOPES`. Ownerless keys with other scopes (such as `api`) exist
already and keep their behaviour; the new routes never list, revoke or
limit them. A service key may call only
`GET /api/orgs/{org_id}/registry`. Every other REST route answers 403
from the middleware, the MCP entry points answer 401, the WebSocket path
refuses it, and the registry answers the identical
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
   - Keyword `allow_userinfo: bool = False`. When true, userinfo is
     dropped instead of rejected. The store uses it for `clonedFrom` and
     git remotes, which may carry a token today. The result never contains
     userinfo either way.
   - Use `urllib.parse.urlsplit` as `project_identity.py:42-50` does. No
     new dependency.
   - Check: `apps/backend/.venv/bin/pytest apps/web-server/tests/test_repo_ref.py -q -o asyncio_mode=auto`.
     The tests cover every accepted form (GitHub, `api.github.com`, GHE
     `/api/v3`, GitLab with subgroups, a port and a path prefix, Azure
     DevOps `_git`, scp-like, bare), every rejection, `match_key`
     case-folding, and that `normalize_repo_identity` output is unchanged
     for the same inputs.
   Deps: none
   Traps: by default an `https://user:pass@host/...` URL is rejected, so
   a credential typed into the repositories route is refused, not kept.
   Never log the raw input, and test that no field of `RepoRef` contains
   the userinfo when `allow_userinfo=True`.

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
   - `database/models.py`, `Project` (after line 334): add
     `repos_backfilled_at: Mapped[datetime | None]`, nullable.
   - New `database/alembic/versions/20261205_a4c7e19d2b60_project_repositories.py`:
     `revision = "a4c7e19d2b60"`, `down_revision = "6d2f0a9b8c41"`. Copy the
     style of `20261119_3c8e5a1d7f42_project_identity.py`:
     `op.create_table` with named constraints, and
     `op.batch_alter_table("api_keys")` for the nullable change and the two
     new columns (named FK `fk_api_keys_created_by_users`), and
     `op.batch_alter_table("projects")` for `repos_backfilled_at`.
   - `downgrade()`: delete `api_keys` rows where `user_id IS NULL`, restore
     NOT NULL, drop the two columns, drop `projects.repos_backfilled_at`,
     drop the table.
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
   - `_get_sessions` (line 183): the test schema creates an explicit table
     list. Add `ProjectRepository` and `AuditLog` to it.
   - `project_registry.py:150-160`: `save_projects` and `asave_projects`
     gain `*, strict_repo_claim: bool = False` and pass it on.
     `routes/projects.py:27` imports these wrappers, not the store's.
   - Split `_git_remote_identity` (295-309): a new `_git_remote_url(path)`
     returns the raw remote URL and `_git_remote_identity` normalizes its
     result, so `repo_identity` values do not change.
   - A lazily created `asyncio.Lock` for repo changes (the store runs one
     loop per process, lines 132-148). Every function below that changes
     repo rows of an existing project holds it and first runs
     `select(Project).where(Project.id == pid).with_for_update()`, which
     serializes pods on Postgres and is ignored by SQLite.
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
        primary when the project has no primary. On any `IntegrityError`
        there, do not read the constraint name (SQLite reports columns,
        Postgres the name). Query again instead: another row of the org
        holds the claim → conflict; the project now has a primary → insert
        again as non-primary; neither → raise;
     4. on a conflict: `strict=True` raises `RepoClaimConflictError`;
        `strict=False` inserts the row with `status = "conflict"`,
        `active_claim = NULL`, `primary_for = NULL`, role `service`, logs
        the project id and `match_key`, and writes the audit event
        `project_repo.conflict` with
        `log_audit_event(s, org_id=…, action=…,
        resource_type="project_repository", resource_id=<repo id>,
        details={project_id, match_key, source})` in the same store
        session. `source` is `create`, `backfill`, `reactivate` or
        `import`. Import `audit_service` lazily inside the function.
   - Internal `_repo_source(entry, path, repo_identity)` returns the text
     to parse: `entry["clonedFrom"]` when set; else, for a new project
     only, `await asyncio.to_thread(_git_remote_url, path)`; else
     `repo_identity`. It is parsed with `parse_repo_ref(…,
     provider_hint=(entry.get("settings") or {}).get("gitProvider"),
     allow_userinfo=True)`. `default_branch` is `entry.get("clonedBranch")`
     only when `clonedFrom` is set, else NULL. Creation and backfill both
     use this one function.
   - `_upsert`, lines 346-353: for an existing row whose
     `repos_backfilled_at` is set, ignore `entry["repo_identity"]` and keep
     `row.repo_identity`. New rows and rows not yet backfilled behave as
     today.
   - `_import_file` (425-457) with `overwrite=True`: move the loop that
     archives projects missing from the file (444-452) before the upsert
     loop (436-443), and release their claims there. Otherwise a project
     that replaces the holder of a repo is flagged `conflict` against a
     claim the same import releases a moment later.
   - `_upsert` (312-370): when the project row is new (`row is None` at
     line 316), set `row.repos_backfilled_at = _now()` and, when a repo
     parses, call `_claim_and_insert` after the flush at line 370. Then
     write `entry["repositories"]` back, as line 359 does for the identity
     values, so the route can answer without another load. `_upsert` and
     `_save` (373) gain `strict_repo_claim: bool = False`;
     `asave_projects` (514) and `save_projects` (509) pass it through.
   - Internal `_release_claims(s, project_id)`: set `active_claim = NULL`
     on the project's repo rows. Call it from `_archive` (518-525) and from
     the overwrite import where it archives stale projects directly
     (446-452), in the same transaction as `archived_at`.
   - Internal `_reclaim(s, project_row, source)`, the rule in Decisions:
     set every repo row's `org_id` to the project's; clear all its claims
     and flush; then, primary first, re-claim each row that is not
     `conflict` in its own savepoint. A row that cannot claim becomes
     `conflict`, loses primary and gets the audit event. Last, if no
     primary is left and a non-conflict row exists, promote the oldest and
     set `repo_identity`. Call it from `_upsert` when `reactivate=True`
     un-archives a row (368-369) and when an existing row's `org_id`
     changes (line 365).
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
     another project, raises `LookupError`. The four functions that change
     repos also take `org_id` (the caller's authorized org) and raise
     `LookupError` when the locked project row is in another org.
     - `export_repositories_json(path) -> int`: write every row of
       `project_repositories`, of active and archived projects, grouped by
       project id, with `atomic_write_secret_json` as line 490 does. Add
       the CLI subcommand `export-repositories <path>` in `_main`
       (557-575). `export_projects_json` (486-492) keeps exporting active
       projects only, now with their `repositories`.
   - `abackfill_repositories() -> dict` (counts: `created`, `conflict`,
     `skipped`): one transaction. On Postgres
     (`s.bind.dialect.name == "postgresql"`) first run
     `SELECT pg_advisory_xact_lock(:k)` with a new module constant key.
     Select projects where `repos_backfilled_at IS NULL`, active ones
     first, then archived, each group by `created_at`, then `id`. For
     each, in its own savepoint: set `repos_backfilled_at`; if the project
     already has repo rows, skip; take `_repo_source` (which never reads
     the folder for an existing project); no parse result means skip; else
     `_claim_and_insert(strict=False, source="backfill")` with the clone
     branch. An exception in one project is logged with the project id and
     the loop continues. It never changes `projects.repo_identity`.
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
     rows, one bad row does not stop the rest, the clone branch is kept; a
     project whose last repo was removed gets no repo from a second
     backfill; a clone URL with port 8443 and the same URL without a port
     give two different claims; a new local project takes its repo from
     the raw git remote, with the port and without userinfo; a new project
     saved in default mode with a taken repo is created with a `conflict`
     row and in strict mode raises and creates nothing; the overwrite
     import releases the claims of the projects it archives, and moving a
     project to another org moves its claims; reactivation with the old
     primary taken promotes the next repo, or leaves none when all are in
     conflict; two concurrent first adds to one project
     (`asyncio.gather`) leave exactly one primary and no error; each
     flagged conflict has one `project_repo.conflict` audit row with
     project id, `match_key` and source; a repo change with the wrong
     `org_id` raises `LookupError` and changes nothing; a project copy
     loaded before a promotion and saved after it leaves the new
     `repo_identity` in place; an overwrite import whose new project
     replaces the holder of a repo ends with the new project holding the
     claim, for a new and for a reactivated project; on SQLite, a claim
     taken through a second independent connection between the query and
     the insert is reported as a conflict, and a row inserted in the
     savepoint is gone after the outer transaction rolls back; `repositories` is absent from
     `settings_json` and present in `export_projects_json` output;
     `export_repositories_json` includes an archived project's rows.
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
   - `tests/test_auto_fix_pull_on_poll.py:161` and
     `apps/web-server/tests/test_org_installation_wiring.py:67-74` replace
     `asave_projects` with one-argument stubs. Give them `**kwargs`; change
     nothing else there.
   - SQLite savepoints: the store's engine (173-181) uses the driver's
     default transaction handling, where a savepoint opened after only a
     `SELECT` may not be inside a real transaction. The two SQLite tests
     above decide it. If either fails, apply SQLAlchemy's documented
     pysqlite recipe to the store's engine only: set the DBAPI
     connection's `isolation_level = None` in a `connect` listener and
     emit `BEGIN` in a `begin` listener. Then run all of
     `test_project_store.py` again.
   - `log_audit_event` swallows its own failures. If the audit chain needs
     more tables than `AuditLog` in the store's test schema, add those to
     the table list instead of dropping the audit assertion.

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
     - the response is built from `project_data` as today (line 894). The
       store has written `repositories` into it; when a test stubs the
       save, the key is absent and the response carries `[]`.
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
   - Each of the four changing routes passes `org_id=_access.org_id` to
     the store.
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
   - `mcp_remote/auth.py`: add `SERVICE_SCOPES = frozenset({"registry:read"})`
     next to `API_SCOPE` (line 37) and a property
     `AuthenticatedKey.is_service_key` (class at line 41): `user_id is
     None`, scopes non-empty and inside `SERVICE_SCOPES`. This is the one
     definition; `auth.py` and `routes/organizations.py` import it.
   - `mcp_remote/auth.py:86-120`: `authenticate` gains
     `*, allow_service_key: bool = False` and raises
     `MCPAuthError("API key is not valid for this endpoint")` for a service
     key unless it is true. `authenticate_rest` (121-131) passes true. So
     the remote MCP endpoints (`mcp_remote/server.py:131` and `:177`) and
     the stdio MCP proxy (`mcp_stdio/auth.py`, which calls `authenticate`)
     answer 401 before any stream opens, with no change in those files.
   - `routes/organizations.py`, appended after `remove_member` (line 739
     onward; file ends at 819). All three routes below first refuse key
     callers, as `api_keys.py:171-177` does (`request.state.user` has
     `api_key_id` → 403 `Service keys are managed by signed-in users
     only`); a user key of an org admin would otherwise pass
     `require_org_role` (organizations.py:162-214).
     - `POST /{org_id}/service-keys` (201): dependency
       `require_org_role("admin")`. Body
       `{name (1..255), scopes (non-empty list), expires_in_days (1..365,
       required)}`; scopes not a subset of `SERVICE_SCOPES` → 422. Create
       `ApiKey(user_id=None, created_by=<caller id>, org_id=<path>,
       tenant_id=resolve_tenant(request) if multi_tenant_enabled() else
       None, …)` with the hash, prefix and naive-UTC expiry exactly as
       `api_keys.py:199-224`. Return the raw key once.
     - `GET /{org_id}/service-keys`: admin; rows of that org that are
       service keys by the definition in Decisions (filter `user_id IS
       NULL` in SQL, then the scope set in Python); fields `id, name,
       scopes, key_preview, created_by, created_at, expires_at,
       last_used_at`. Never the hash.
     - `DELETE /{org_id}/service-keys/{key_id}` (204): admin; hard delete
       only when the row is in that org and is a service key, else 404. An
       ownerless `api` key is never listed and cannot be revoked here.
     - Audit `service_key.create` and `service_key.revoke` (new constants)
       with `resource_type="api_key"`, `resource_id` the key id, details
       `{scopes}`; commit in the same transaction as the change.
   - `routes/project_authz.py:99-104`: add
     `and scope_ceiling(principal.get("scopes")) is not None` to the
     scoped-service condition.
   - `auth.py:390-399`: after `_authenticate_acw` returns, if
     `key.is_service_key`, allow only method `GET` on a path matching
     `^/api/orgs/[^/]+/registry$`. Otherwise return
     `JSONResponse({"error": "Forbidden"}, status_code=403)` without
     calling the route. The compiled pattern is a module constant in
     `auth.py`.
   - Tests in new `apps/web-server/tests/test_service_keys_registry.py`:
     mint needs admin (member → 403), refuses other scopes (422) and a
     missing expiry; mint, list and revoke each refuse an org admin's user
     key with 403; the stored row is ownerless with `created_by` set; list
     and revoke work, never show user keys, and neither list nor revoke an
     ownerless `api` key (revoke → 404, the key still works);
     `/api/keys` never shows service keys; `authenticate()` raises for a
     service key and `authenticate_rest()` returns it; `GET
     /api/mcp-remote/sse` with a service key answers 401 and the test has
     a 5 second deadline so a stream that opens fails it instead of
     hanging; `_team_grant` gives a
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
     `GET /api/orgs/{its org}/registry`, which is 200. Set
     `AIFACTORY_MCP_REMOTE_ENABLED=true` before `create_app()` and assert
     the route table contains `/api/mcp-remote/sse`,
     `/api/mcp-remote/messages/` and at least one `/api/mcp-stdio/` route,
     so the sweep cannot pass by not mounting them (the existing
     route-table test does not enable remote MCP). Give every request a
     5 second deadline. Assert `auth._ws_acw_principal` returns `None` for
     the key.
   - The Copilot MCP app at `/mcp` (`main.py:680`,
     `routes/copilot_mcp.py:145-151`) is mounted outside `/api` and checks
     only `AIFACTORY_MCP_SECRET`. Set that variable in the sweep and
     assert the service key gets 401 on `/mcp`. With the variable unset,
     `/mcp` is open to callers with no credential at all (existing dev
     mode); a service key adds nothing there, and this plan does not
     change it. State that in a comment on the test.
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

In this order, with the new release still installed, because the
downgrade and the export need the new code and migration file:

1. `python -m server.project_store export-repositories <file>` writes the
   repo rows of every project, active and archived. Check the file's
   project count before going on.
2. `alembic downgrade 6d2f0a9b8c41`. It deletes ownerless keys and drops
   `project_repositories` and `projects.repos_backfilled_at`.
3. Deploy the previous release (or revert the pull request).

`projects.repo_identity` is untouched by the backfill, so the previous
release reads the same identities as before, except on projects whose
primary an admin changed in the meantime.

## Draft review

Codex plan review, round 1 (2026-12-05, `codex exec --sandbox read-only`,
draft at `15446556`): NOT READY, nine findings, all checked against the
code and all accepted.

| # | Finding | Result |
|---|---|---|
| 1 | The middleware limit misses remote MCP: `/api/mcp-remote/` bypasses the middleware and opens a stream for any valid key (`auth.py:288`, `mcp_remote/server.py:121,167`); the sweep's model test does not enable remote MCP | CONFIRMED. Fixed: `authenticate()` refuses service keys (step 5); the sweep enables and asserts the MCP routes, with deadlines (step 7) |
| 2 | Only mint refused key callers; list and revoke covered every ownerless key, including existing `api` keys | CONFIRMED. Fixed: all three routes refuse key callers; list and revoke are limited to service keys (step 5) |
| 3 | A removed last repo came back at the next start, from `clonedFrom` | CONFIRMED. Fixed: `projects.repos_backfilled_at` (steps 2 and 3) |
| 4 | The overwrite import archives without releasing claims and can change `org_id` | CONFIRMED. Fixed: `_release_claims` and `_reclaim` (step 3) |
| 5 | Reactivation could leave no primary; concurrent first adds could both be primary | CONFIRMED. Fixed: promotion rule in `_reclaim`; repo lock and project row lock (step 3) |
| 6 | Backfill parsed the port-less `repo_identity` before `clonedFrom`; local registration parsed a normalized remote; clone branch missing in the backfill | CONFIRMED. Fixed: `_repo_source` and `_git_remote_url` (step 3), `allow_userinfo` (step 1); legacy rows without a URL keep the documented limit |
| 7 | `routes/projects.py` imports `asave_projects` from `project_registry.py`, which takes one argument; the store's test schema lists tables explicitly; two test stubs take one argument | CONFIRMED. Fixed: wrappers, table list, stubs and `files:` (step 3); the response no longer re-reads the registry (step 4) |
| 8 | `project_repo.conflict` was a constant with no call | CONFIRMED. Fixed: written in the store session by `_claim_and_insert` and `_reclaim`, and asserted (step 3) |
| 9 | The rollback export leaves out archived projects, and reverting first removes the code the downgrade needs | CONFIRMED (the reviewer marked the plan's claim as refuted). Fixed: `export-repositories` and the ordered Rollback section |

Unverified by the reviewer, accepted with a reason: the tenant stamp at
mint comes from the caller's `X-Tenant-Id` header
(`tenancy.py:46-59`), as it does for project creation
(`routes/projects.py:877-878`). An org admin can therefore choose the
stamp of a key they mint. The registry read is still limited to that
admin's own org, so the stamp can only narrow what the key sees inside
it. Whether the ingress fixes that header is a deployment question this
plan does not answer.

The spec was amended for findings 1 to 6, 8 and 9 and approved again.

Codex plan review, round 2 (2026-12-05, draft at `90db7f23`): NOT READY.
It confirmed the round 1 fixes for key management, backfill, URL input,
wrappers, conflict audit and rollback, and raised six new findings. This
was the last of the two allowed rounds, so the fixes below were not
reviewed again; the diff review must check them.

| # | Finding | Result |
|---|---|---|
| 1 | Authorization is checked on a snapshot; an overwrite import could move the project to another org before the repo change runs | CONFIRMED. Fixed: repo changes carry the authorized `org_id` and the store checks it under the row lock (steps 3 and 4) |
| 2 | The overwrite import upserts before it archives, so a replacing project is flagged `conflict` against a claim released a moment later | CONFIRMED. Fixed: archive and release first (step 3) |
| 3 | SQLite names columns, not the constraint, in a unique violation; a savepoint after only a `SELECT` may not roll back with the outer transaction | CONFIRMED. Fixed: conflicts are classified by a second query, not by constraint name; two SQLite tests decide whether the store engine needs the pysqlite `BEGIN` recipe (step 3) |
| 4 | A project saved from an older copy could restore the former primary's `repo_identity` | CONFIRMED. Fixed: saves keep the stored `repo_identity` once repos are derived (step 3) |
| 5 | The tenant stamp at mint comes from a caller-controlled header | CONFIRMED as a fact, not changed. The app has no trusted tenant source: every tenant check reads the same header (`tenancy.py:46-59`, `routes/projects.py:468-484`). An org admin who can set it can already read the other stamp's projects in their own org through `GET /api/projects`, so the key gives them nothing new, and it never crosses orgs. Needs the owner: whether the ingress pins `X-Tenant-Id`, which is outside this repo |
| 6 | The sweep did not say what `/mcp` (Copilot MCP, own secret, open when unset) should answer | CONFIRMED. Fixed: the sweep sets the secret and expects 401; the open dev mode is stated as unchanged (step 7) |

Approval record: commit `c148c7eb` set this plan to `approved` before the
round 2 fixes were written to the file (an edit script failed and the
approval ran anyway). Its message is wrong on that point. The plan was
set back to `draft`, the fixes were added, and it was approved again in a
later commit. Only that later approval counts.

## Revision 2026-12-07: tenant isolation (spec amendment T0-T6)

The final Codex diff review of PR #2305 was NOT READY with seven
tenant-isolation findings. The owner approved the spec amendment "after the
diff review (2026-12-07)" with both default decisions: the existing
single-project routes go to AIFactory#2314, and the key tenant comes from
the ingress-stamped `X-Tenant-Id` header, recorded as a deployment
precondition. Steps R1-R6 run on the existing branch after step 7. Line
numbers were read on the branch at `c3b9610e`. Paths are under
`apps/web-server/server/` unless they start with `apps/`, `docs/` or
`tests/`.

Rules carried from the spec, which every step applies:

- **T0.** A project's tenant is its entry's `tenant_id`, else
  `DEFAULT_TENANT`. A request's tenant is `resolve_tenant(request)`. Only
  `project_in_tenant` compares them. With `AIFACTORY_MULTI_TENANT` off
  every check passes and behaviour is unchanged.
- A project in another tenant is indistinguishable from an unknown one:
  same status and same body as today's not-found answer.
- A write whose project changed scope since it was authorized writes
  nothing and gives `409 {"detail": "Project changed; retry"}`.

### Steps

R1. `tenancy.py` (after `resolve_tenant`, line 46-58): add
    `project_in_tenant(project_tenant: str | None, request) -> bool`
    returning True when multi-tenant is off, else
    `(project_tenant or DEFAULT_TENANT) == resolve_tenant(request)`.
    Replace the inline comparisons at `routes/projects.py:516-522`
    (`_visible_projects`) and `routes/organizations.py:1046-1049`
    (`read_registry`, which compares with `key.tenant_id` and so uses
    `(p["tenant_id"] or DEFAULT_TENANT) == key.tenant_id` through a second
    helper `tenant_matches(project_tenant, tenant)` that `project_in_tenant`
    calls). → verify by
    `PYTHONPATH=apps/backend pytest apps/web-server/tests/test_tenancy.py -q`
    with new cases: flag off, unstamped project, match, mismatch.
    Traps: `resolve_tenant` returns `DEFAULT_TENANT` for a missing header;
    R5 needs the header itself, not this fallback.

R2. Tenant inside authorization, and an authorized scope snapshot (T1, T4).
    - `routes/project_authz.py:28-37` `ProjectAccess` gains three fields
      after `principal`, all with defaults so positional construction
      (`tests/audit/test_task_action_audit.py:71`) keeps working:
      `stored_team_id: str | None = None` (the entry's raw `team_id`,
      which may be NULL; `team_id` stays the effective grant team from
      `_team_grant`, `project_authz.py:82-88`), `tenant_id: str | None =
      None` and `archived: bool = False`, all read from the one entry that
      `require_project_role` loads.
    - `routes/project_authz.py:149-195` `require_project_role(user,
      project_id, min_role, db, *, tenant: str | None = None)`: when
      `tenant` is given, right after the `project is None` check and
      before `_effective_role`, a project failing
      `tenant_matches(project.get("tenant_id"), tenant)` raises the
      identical `404 Project not found`, from the same loaded entry (no
      second lookup). A foreign-tenant viewer and admin both get 404,
      never 403.
    - `routes/project_authz.py:295-345`: `ProjectAccessChecker` takes
      `tenant_scoped: bool = False`; `_authorize` passes
      `tenant=resolve_tenant(request)` when it is set and multi-tenant is
      on. `require_project_access(minimum_role, *, tenant_scoped=False)`
      forwards it. Default False keeps every other route as it is
      (AIFactory#2314 flips them later).
    - `routes/projects.py:1087-1089`: `_REPO_VIEWER` and `_REPO_ADMIN`
      use `tenant_scoped=True`.
    - `project_store.py`: new `ProjectScope(org_id, team_id, tenant_id)`
      and `ProjectScopeChangedError`; `ProjectScope.team_id` is
      `ProjectAccess.stored_team_id`, never the effective team, so an
      unchanged NULL-team project matches. `_locked_project` (958-963) takes the
      scope and raises `ProjectScopeChangedError` when the locked row's
      org, team or tenant differs, or the row is now archived.
      `_list_repositories` (989-1004) adds `Project.team_id` and tenant
      conditions from the scope to its one query (no lock needed: one
      SELECT). All five repo functions take `scope=` built from
      `ProjectAccess`, never re-read after authorization.
    - `_repo_error` (1079-1084) maps `ProjectScopeChangedError` to
      `409 Project changed; retry`; add it to `_REPO_ERRORS`.
    → verify by `pytest apps/web-server/tests/test_project_repositories_api.py
    apps/web-server/tests/test_project_repositories_store.py
    apps/web-server/tests/test_project_authz_route_table.py -q`, with new
    cases: a tenant-B viewer and a tenant-B admin both get 404 (not 403)
    on all five routes for a tenant-A project and no row changes; a team
    move, a tenant change and an archive committed after authorization
    each give 409 on a write and an empty list on the read, with no row
    changes. The tests patch the store call so the move lands between the
    dependency and the store operation. One case uses a NULL-team project
    under real authorization and must list and write normally.
    Traps: the 404 body must equal today's unknown-project body; the repo
    lock is always taken before the row lock (Deviations, step 3).

R3. Registry read and conflicts report (T2, T3).
    - `project_store.py:1164-1186` `_registry`: replace the two reads
      (project query, then `_attach_repos`) with one SELECT of `Project`
      outer-joined to `ProjectRepository` on the project and org, ordered
      by slug then `_repo_order()`, grouped in Python. One statement is one
      snapshot on SQLite and Postgres alike, so no isolation-level or
      legacy-`BEGIN` handling is needed (`project_store.py:208-219`).
    - `project_store.py:1196-1210` `_registry_conflicts`: join `Project`
      and return each row's project `tenant_id`.
    - `routes/organizations.py:1080-1087` `list_registry_conflicts`: take
      `request` and keep only rows where `project_in_tenant` holds; drop
      `tenant_id` from the response.
    → verify by `pytest apps/web-server/tests/test_service_keys_registry.py
    apps/web-server/tests/test_project_repositories_store.py -q`, with new
    cases: tenant A's conflicts are not listed for tenant B; a test asserts
    `_registry` issues exactly one SELECT (SQLAlchemy `before_cursor_execute`
    counter), which is what makes the result one snapshot.
    Traps: archived filtering stays on `Project.archived_at` in the same
    statement; a project with no repos still appears (outer join).

R4. Stale save and archive (T4).
    - `project_store.py:738-790` `_save`: when `_snap` holds the entry,
      parse the original `org_id`, `team_id`, `tenant_id` and archived
      state from it and pass them to `_upsert` as `loaded_scope`.
    - `asave_projects`/`save_projects` (and `_save`) take an optional
      `authorized: dict[str, ProjectScope]`. Every handler in
      `routes/projects.py` that saves a project it authorized through
      `require_project_access` (for example `update_project`, 978-1020,
      which reloads at 984 after authorization) passes the scope built
      from `_access`. `_upsert` checks the locked row against it as well
      as against `loaded_scope`, so a move before the handler's reload is
      caught too. Find the handlers with
      `grep -n "save_projects" routes/projects.py`.
    - `project_store.py:640-652` `_upsert`: when `loaded_scope` is given
      and the locked row's org, team, tenant or archived state differs from
      it, raise `ProjectScopeChangedError` before applying any field,
      whatever the entry requests. This replaces the `moved_since_load`
      branch. `_save` lets it propagate; it is not an `IntegrityError`, so
      it never enters the slug retry.
    - `project_store.py:935-952` `_archive`, `archive_project`,
      `aarchive_project` take `scope: ProjectScope`; under the lock a
      mismatch or an already-archived row raises
      `ProjectScopeChangedError` and releases no claim.
      `routes/projects.py:1050` passes the scope from `_access`.
      `remove_project` (1026-1050) drops its post-authorization
      `aload_projects` existence check, so an archive by another request
      after authorization gives 409, not 404; an unknown project still gets
      the dependency's 404.
    - Map `ProjectScopeChangedError` to `409 Project changed; retry` at
      every save and archive call in `routes/projects.py` (the sync
      `save_projects` at 1018 and the others found by
      `grep -n "save_projects\|archive_project" routes/projects.py`).
    → verify by `pytest apps/web-server/tests/test_project_repositories_store.py
    apps/web-server/tests/test_project_store.py
    apps/web-server/tests/test_projects_registry_api.py -q`, with new
    cases asserting the HTTP response, not only the store exception: a
    save from a snapshot taken before an org move, a team move, a tenant
    change or an archive returns 409 and leaves name, settings, scope and
    claims untouched; an archive after a team move returns 409 and
    releases no claim.
    Traps: the existing `loaded_org` test that a moved project "stays where
    it is" now expects 409. Callers that need migrating:
    `test_service_keys_registry.py:361` and `test_project_store.py:72`
    (archive without scope), and `test_project_repositories_store.py:149-159`
    (passes `org_id=` and expects `LookupError` on a scope mismatch: it now
    passes `scope=` and expects `ProjectScopeChangedError`, while a missing
    repository stays `LookupError`). Record each in Deviations.

R5. Service keys in a tenant (T5), `routes/organizations.py:887-990`.
    - Mint, flag off: `tenant_id` is NULL whatever headers arrive (as now,
      line 907).
    - Mint, flag on: a missing or whitespace-only `X-Tenant-Id` header
      gives `422 {"detail": "Tenant required"}`; else `tenant_id =
      resolve_tenant(request)` (it strips the value).
    - `_service_keys(db, org_id)` (932-941) takes `tenant_id` and, when
      multi-tenant is on, filters `ApiKey.tenant_id == tenant_id`. List
      passes `resolve_tenant(request)`.
    - Revoke looks the key up through the same filter; another tenant's
      key gives the existing 404.
    → verify by `pytest apps/web-server/tests/test_service_keys_registry.py -q`,
    with new cases: flag on, mint without header or with a blank one gives
    422; flag off, mint with a header stores NULL, and after enabling the
    flag that key's registry read gives 404; tenant B lists none of tenant
    A's keys and cannot revoke one (key still present).
    Traps: `resolve_tenant` defaults a missing header to `DEFAULT_TENANT`;
    read the header directly for the 422 check.

R6. `docs/docs/environment-reference.md:507`: extend the
    `AIFACTORY_MULTI_TENANT` row: when on, the ingress must overwrite any
    client-sent `X-Tenant-Id` header; every tenant check, including
    service-key minting, trusts it. → verify by reading the rendered row.
    Traps: none.

### Plan review (revision, round 1)

Codex `gpt-6-luna` (read-only, 2026-12-07) rated the first draft NOT READY.
All six findings were confirmed against the code and are folded into
R2-R5: a foreign-tenant viewer got 403 before any tenant check
(`project_authz.py:174-187`); `ProjectAccess` carried no tenant, so the
scope was re-read after authorization; `s.begin()` does not start a
SQLite read transaction, so R3 now uses one statement; the stale-save
guard only saw an org move, so R4 compares the full loaded scope; archive
and the sync save path now map to 409; and R5 stores NULL with the flag
off.

### Plan review (revision, round 2)

Codex `gpt-6-luna` round 2 confirmed R3 and R5 closed and found five more
(all confirmed against the code and folded in above): the tenant check
belongs in `require_project_role` (the dependency factory is at
`project_authz.py:341`, the role check at 149); the scope must use the
stored team, not the effective default team; metadata saves need the
authorized scope because `update_project` reloads after authorization;
`remove_project`'s reload turned a concurrent archive into 404; and the
direct test callers of the changed interfaces are now listed. This is the
last review round before owner approval (review cap).

### Tests (revision)

- `PYTHONPATH=apps/backend pytest apps/web-server/tests/test_tenancy.py
  apps/web-server/tests/test_project_repositories_api.py
  apps/web-server/tests/test_project_repositories_store.py
  apps/web-server/tests/test_service_keys_registry.py
  apps/web-server/tests/test_project_store.py
  apps/web-server/tests/test_project_authz_route_table.py -q`: all pass.
- `ruff check` and `mypy --strict` on the touched modules, as CI runs them.
- Every new case sets `AIFACTORY_MULTI_TENANT=1` with two tenants in one
  org, plus one flag-off case proving the old behaviour.

### Rollback (revision)

Revert the R commits; no schema change is involved.

## Deviations

- Step R6, after the Claude diff review (READY, three P3): the env row
  also says to revoke service keys minted with multi-tenant off before
  turning it on. The auto-fix save race (`auto_fix_service.py:102,127`,
  a 500 instead of a silent save after a concurrent move) is noted on
  AIFactory#2314. Postgres runtime of the tenant expression is left to
  CI's Postgres job.

- Step R2: the repository store test callers that R4's Traps list
  (`test_project_repositories_store.py`) were migrated to `scope=` in R2,
  because R2 changes that argument. The tenant stamp is read from
  `settings_json` with `json_extract` on SQLite and a JSON cast on
  Postgres in `_list_repositories`.
- Step R4: by manager decision, only the metadata PUT supplies an authorized
  scope to the save. Settings and initialization map stale registry saves to
  409, with their earlier settings-store and filesystem writes deferred to
  AIFactory#2314.
- Step R4: migrated archive callers in `test_service_keys_registry.py`,
  `test_project_store.py`, `test_project_repositories_store.py` and
  `test_project_repositories_api.py` to pass the stored scope. The
  manager-authorized direct DELETE call in `test_e2e_workflows.py` now
  supplies `ProjectAccess`. The old stale-org save test now expects
  `ProjectScopeChangedError`. The existing org-move API case keeps the
  read's 404 and expects 409 for the metadata write, as do the new stale
  write cases.

- Step 1: `ssh.dev.azure.com` gives instance `dev.azure.com` (the plan
  only named the provider and the `v3/` prefix), so the SSH and HTTPS forms
  of one Azure repo give one claim. `api.github.com/repos/<o>/<r>` loses
  the `repos/` segment as the `/api/v3/repos/` form does. Local test runs
  need `PYTHONPATH=apps/backend` in front of the plan's pytest commands
  (the web-server conftest imports `core`); CI sets it up itself.
- Step 3: SQLAlchemy's pysqlite recipe was tried and not kept: with it
  `test_slug_collision_on_commit_is_rederived_not_treated_as_requested`
  fails with `database is locked` (a deferred `BEGIN` cannot write after
  another connection committed). Instead `_open_transaction` runs a no-op
  `UPDATE projects … WHERE 0` on SQLite before the savepoints, which opens
  the transaction and takes the write lock. A second connection can then
  not write between the query and the insert, so that SQLite test became
  `test_a_claim_the_query_missed_is_caught_by_the_constraint`: the first
  claim query is made to answer "free" while another project holds the
  repo, and the unique constraint reports the conflict.
- Step 3: the repo lock is taken for the whole transaction of `_save`,
  `_import_file`, `_archive` and the backfill as well as the four repo
  operations, always before any row is touched, so the lock and the
  Postgres row lock are taken in one order. `_claim_and_insert` takes
  `source`. `_repo_source` returns the parsed ref and the clone branch, and
  reads the git remote only when given a path (a new project).
  `alist_repositories(project_id)` was added for the list route.
  `aadd_repository` sets `projects.repo_identity` when the added repo
  becomes the primary. A repo operation on an archived project raises
  `LookupError`.
- Step 4: all the audit constants of this plan (repositories, service keys,
  registry read) were added to `audit_service.py` in this step. A caller
  that is an API key or a service principal is recorded with `user_id`
  NULL and `created_by` NULL (their ids are not `users` rows). The create
  route parses `gitUrl` with `allow_userinfo=True` for the pre-clone check,
  as the store does for `clonedFrom`.
- Step 5: `authenticate` keeps its one-argument signature, because more
  than twenty tests replace it with a one-argument stub. It raises
  `ServiceKeyRefusedError` (an `MCPAuthError` with the plan's message) for
  a service key. `authenticate_rest` keeps its signature too
  (`test_questions_api.py` stubs it) and refuses the key as well. The new
  `authenticate_rest_or_service_key` returns the refused key, and only the
  REST middleware calls it. So `routes/files.py` (`/serve`, which also calls
  `authenticate_rest` and is not in the plan) and the WebSocket path refuse
  a service key too. The definition is the function
  `is_service_key(user_id, scopes)`; the property delegates to it.
  `parse_scopes` was added beside it.
- Steps 5 and 6: the five new org routes were added to
  `NON_PROJECT_ROUTES` in `test_project_authz_route_table.py`, which fails
  on any route that is neither project-guarded nor listed. Steps 5 and 6
  are one commit: the step 5 tests use the registry read as the one route
  a service key may call.
- Step 6: the registry accepts a key only when it is a service key by the
  definition above (all scopes inside `SERVICE_SCOPES`) and holds
  `registry:read`; an ownerless key with `api,registry:read` gets the 404.
- Step 7: the sweep uses a UUID as the placeholder for every path
  parameter, so the pod routes the middleware exempts by UUID pattern are
  reached and answer through their own token check. Routes outside `/api`
  are compared with an explicit set, so a new one fails the test until it
  is classified.
- Diff review, round 1: `parse_repo_ref` also returns `None` when the
  derived `match_key` is longer than 512 characters (`MATCH_KEY_MAX`).
  Decisions bounded only the parts (255 and 512), but lowercasing can
  lengthen the key past its 768 column, and `projects.repo_identity`,
  derived from the same text, is 512 wide. `alist_repositories` takes
  `org_id` and reads the rows in one query joined to an active project of
  that org. `_lock_project` is the one way a write reads the project it
  decides on: it takes the SQLite write lock first, then selects the row
  `FOR UPDATE` with `populate_existing`; `_upsert`, `_archive`, the
  overwrite import and the backfill use it too. The registry's
  `include_archived` is read as text after the caller is accepted, so a
  malformed value cannot answer 422 before the uniform 404; only `1`,
  `true`, `yes` and `on` mean true. The sweep calls every declared method,
  `HEAD` and `OPTIONS` included.
- Diff review, round 2: `get_project` and `update_project` answer 404
  when the project they load is no longer in the org the caller was
  authorized in (`_still_in_org`). `_upsert` stores no `repo_identity`
  when the legacy identity is wider than its column. The overwrite import
  takes the same Postgres advisory lock as the backfill (`_bulk_lock`).
- Diff review, round 3: `_attach_repos` attaches a repo row only to a
  project read with the same `org_id`. `_save` passes the org a project was
  loaded with to `_upsert`; an entry that still carries it keeps the org
  (and team) the project has now, so a stale copy cannot move a project,
  and with it its claims, back to the org it left.
- CI gates on the first push: the generated `apps/web-server/openapi.yaml`,
  `openapi-optin.yaml`, `docs/docs/compliance/autonomy-matrix.md` and
  `docs/static/compliance/autonomy-matrix.json` were regenerated (not in
  `files:`; their checks compare them with the code). For the cq-ratchet:
  the new routes take their dependencies from module constants, the
  middleware's key branch moved into `_dispatch_acw`, and the new handlers
  have full type annotations. For the banned-constructs gate:
  `RepoRuleError` carries a fixed `message` and the route returns that
  instead of `str(exc)`. For CodeQL: no HTTP call inside an `assert` in the
  new tests, and the test constant `OWNERLESS_API_KEY` became
  `OWNERLESS_TOKEN` (its name made SHA-256 key hashing look like password
  hashing). `origin/dev` was merged for the dompurify fix (#2302).

## Evidence

Local run on 2026-12-05 (worktree, `PYTHONPATH=apps/backend`):

- `ruff check apps/web-server tests/postgres`: exit 0.
  `ruff format --check apps/web-server tests/postgres`: exit 0.
- `pytest apps/web-server/tests -q -o asyncio_mode=auto`: 1791 passed, 4
  failed. Three were `test_questions_api.py` tests that stub
  `authenticate_rest` with one argument; fixed (see the step 5 deviation)
  and passing. The fourth, `test_e2e_workflows.py::
  test_project_onboarding_workflow`, needs `APP_DISABLE_AUTH=true`, which
  CI sets (`ci.yml:179`); it passes with it.
- `pytest tests/ -m "not slow" -q`: 8759 passed, 3 failed, none in code
  this plan touches. `test_investigate_agent.py::test_options` and
  `test_mcp_server.py::…test_initialize_and_list_seven_tools` fail on the
  local MCP SDK (`'Server' object has no attribute 'list_tools'`);
  `test_worktree_cleanup.py::test_failed_removal_is_returned_and_logged`
  passes when run alone.
- The new and changed test files, run with `APP_DISABLE_AUTH=true` as in
  CI: all pass.
- After the three review rounds (commit `66364d53`), with
  `APP_DISABLE_AUTH=true`: `pytest apps/web-server/tests -q -o
  asyncio_mode=auto`: 1800 passed, exit 0. The root tests that touch keys,
  auth, the MCP proxy, WebSockets and the project store (`pytest tests/ -m
  "not slow" -k "acw or auth or mcp_stdio or ws_ or auto_fix or
  legacy_token or project_store or registry"`): 606 passed, exit 0. Both
  ruff commands: exit 0. The whole root suite was not run again.
- After the CI gate fixes and the merge of `origin/dev`:
  `pytest apps/web-server/tests` 1800 passed, exit 0; the same root
  subset passed, exit 0; `scripts/cq_ratchet.py` (ruff and mypy) against
  `origin/dev`: no regression, exit 0.
- `tests/postgres/test_project_repositories_schema.py` runs in CI only.
  Nothing here was run against Postgres: the row locks, the advisory lock
  and the savepoint paths are covered on SQLite and by review only.

## Review triage

Codex diff review, round 1 (2026-12-05), verdict NOT READY, four findings,
all confirmed and fixed:

1. High: the repository list read rows by project id alone, so a project
   moved to another org between the access check and the read could show
   the new org's rows. Fixed: the read is scoped to the authorized org.
2. High: project lifecycle writes decided on `archived_at` and `org_id`
   read without the row lock (Postgres) or before the write lock (SQLite).
   Fixed: `_lock_project`.
3. High: an accepted reference could exceed `projects.repo_identity`
   (512) and, after lowercasing, `match_key` (768). Fixed: `MATCH_KEY_MAX`.
4. Medium: an invalid `include_archived` answered 422 before the uniform
   404 and skipped the denial audit. Fixed: parsed after authorization.

Also taken: the sweep left out `HEAD` and `OPTIONS`; it now calls every
declared method.

Codex diff review, round 2 (2026-12-05), verdict NOT READY; the round 1
fixes were confirmed except part of finding 3. New findings, all fixed:

1. High: `GET /api/projects/{project_id}` reloads the project by id, so a
   project moved after the access check showed the new org's repositories.
   Fixed for the read and the update: `_still_in_org`. The same reload
   exists on other project routes on `dev`; they return no repositories and
   are not changed here.
2. Medium: the overwrite import and the startup backfill lock project rows
   in different orders and could deadlock on Postgres. Fixed: `_bulk_lock`.
   Not covered: a save of several projects at once that runs during the
   backfill of a first deploy locks rows in its own order; Postgres would
   abort one of the two, and the backfill is retried at the next start.
3. Round 1, finding 3, in part: the legacy identity of an Azure URL keeps
   `_git` and can be wider than the key. Fixed: no identity is stored then.

Codex diff review, round 3 (2026-12-05, the last round), verdict NOT
READY; the round 2 fixes were confirmed. Two new high findings, both
fixed and covered by store tests, not reviewed again:

1. `_load` reads projects and repo rows in two queries, so a move between
   them could attach the new org's rows to the old project row. Fixed:
   rows are attached only when their org is the project's.
2. A metadata save from a copy loaded before an org move applied the old
   org and re-claimed the repos there. Fixed: `loaded_org` in `_upsert`.
