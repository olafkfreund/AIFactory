---
status: approved
issue: 2336
intent: intent/2026-12-12-2336-project-list-one-pass.md
---

# Spec: the project list reads team grants once, not per project

## Design

All changes are in `apps/web-server/server/routes/project_authz.py` and the list route in `apps/web-server/server/routes/projects.py`.

### D1. A batched grant read: `_team_grants`

```python
async def _team_grants(
    principal: dict[str, object],
    projects: dict[str, dict[str, object]],
    db: AsyncSession,
) -> dict[str, tuple[str | None, str | None]]:
```

It returns, for every project id, the same `(role, team_id)` that `_team_grant(principal, project, db)` returns today, with at most three queries in total:

1. Teams of the orgs involved: `select(Team.id, Team.org_id, Team.is_default).where(Team.org_id.in_(org_ids))`. This answers both of `_team_grant`'s team questions: the default team of an org (for a project without `team_id`) and whether a project's `team_id` exists in its org and is the default.
2. The caller's team memberships: `select(TeamMembership.team_id, TeamMembership.role).where(TeamMembership.user_id == user_id, TeamMembership.team_id.in_(team_ids))`.
3. The caller's org memberships: `select(OrgMember.org_id, OrgMember.role).where(OrgMember.user_id == user_id, OrgMember.org_id.in_(org_ids))`, only when some project on a default team has no team membership row.

Queries 2 and 3 are skipped when the principal has no `id`; all three are skipped when no project passes the org filter. The per-project rules are copied from `_team_grant` in the same order:

- no `org_id`, or the principal is bound to another org → `(None, None)`;
- `team_id` missing → the org's default team; none → `(None, None)`;
- the team is not in the project's org → `(None, None)`;
- a scoped service key of that org on a default team, with a scope ceiling → `("admin", team_id)`;
- no principal id → `(None, team_id)`;
- the team membership role, else on a default team the org membership role.

`_team_grant` itself stays, unchanged, for `require_project_role`.

### D2. One pass for visibility and role: `visible_project_roles`

```python
async def visible_project_roles(request: Request, db: AsyncSession) -> dict[str, str]:
    """Registered projects the caller may see, with the role require_project_role enforces."""
```

It holds what `accessible_project_ids` does today before its loop (load the registry, tenant filter, principal defaulting when auth is disabled, the legacy shared token cases, the scope ceiling), then calls `_team_grants` once and clamps each role by the ceiling exactly as `_effective_role` does. A project is in the result when its effective role is at least `viewer`.

- Auth disabled, or the legacy shared token with full access: every project, role `owner`, no query (as `_effective_role` and `accessible_project_ids` answer today).
- Legacy shared token without full access, no principal, or no scope ceiling: empty, no query.
- It ends the read transaction in a `finally`, as today.

`accessible_project_ids(request, db, minimum_role)` becomes a filter over it: the ids whose role is at least `minimum_role`. This is the same set as today, because "grant ≥ minimum and ceiling ≥ minimum" equals "min(grant, ceiling) ≥ minimum". Its signature and its callers do not change.

### D3. The list route uses the one pass

In `projects.py`, `_visible_projects` is built on `visible_project_roles` and the list route takes the roles from the same call:

- a new private helper returns `(project_id, project, role)` for the caller's visible projects (registry order, then the existing `project_in_tenant` filter);
- `_visible_projects` keeps its return type by dropping the role, so `get_project_by_slug` is untouched;
- `list_projects` builds its response from the helper, `"role": role`.

### D4. `project_roles` is removed

Its only caller was `list_projects`. Removing it removes the `db: AsyncSession | None` parameter and the `type: ignore[arg-type]`; `visible_project_roles` takes `db: AsyncSession` and returns before using it in the modes that need no query (which is what lets `test_tenancy.py` call the route with `db=None` under disabled auth, as it does today through `accessible_project_ids`). It leaves `__all__`; `visible_project_roles` joins it.

## Alternatives rejected

- Make `_team_grant` a wrapper around `_team_grants` so there is one implementation: the batch's rule for an org with two default teams (below, under Risks) would then apply to `require_project_role` too, which would answer 404 for such a project where it raises (a 500) today. Corrupt data would be hidden on the check that guards every request. The two are kept in step by tests instead (see Verification, O2).
- Cache grants per request or per process: a cache of authorization data needs invalidation on every membership change; batching removes the cost without one.
- Keep two passes and batch each: still double the reads, and the role would still be computed apart from the visibility decision.
- Keep `project_roles` and only fix its type: it would have no caller.

## Risks

- A second implementation of the grant rules can drift from `_team_grant`. The role test compares both for every project of the shared world, and a comment on each names the other.
- Corrupt data, more than one default team in an org: `_team_grant` raises (`scalar_one_or_none`), which today turns the list into a 500. `_team_grants` changes only default-team resolution for such an org: a project without its own `team_id` gets no grant (hidden) and a warning is logged; a project with an explicit `team_id` is resolved as before. Fail closed; no valid data is affected.
- Every caller of `accessible_project_ids` moves to the batched read. The result set is the same by construction; `test_user_grants_read.py`, `test_tenancy.py` and the route-table tests guard it.
- `apps/web-server/server/routes/organizations.py` (the grants read, about line 1182) loops `_team_grant` per project in the same way. It is not changed here; a follow-up issue covers it.
- `IN` lists grow with the number of orgs and teams in the registry, not with the number of projects; both are small.

## Verification

- O1: a new test in `apps/web-server/tests/test_project_list_role.py` counts the SQL statements that read `teams`, `team_memberships` or `org_members` during `GET /api/projects` (a SQLAlchemy `before_cursor_execute` listener on the test world's engine, so every read of the request's session is counted and no other engine is touched), once with 2 and once with 8 visible projects. It asserts both counts are equal and at most 3. Before the change it fails: 12 against 48.
- O2: the existing cases of `test_project_list_role.py` pass unchanged. One added test calls `_team_grants` and `_team_grant` for a matrix of principals over the shared world's projects plus hand-built ones that reach every branch (no `team_id`, no `org_id`, an empty `team_id`, an unknown team, a team of another org) and asserts equal results. A second added test covers the one intended difference: with two default teams in an org, a project without `team_id` gets `(None, None)` and a warning, and a project with an explicit team is unchanged.
- O3: `project_roles` and its `type: ignore` no longer exist (`grep`), and the mypy ratchet passes on `project_authz.py` and `projects.py`.
