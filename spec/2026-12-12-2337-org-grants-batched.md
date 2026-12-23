---
status: approved
issue: 2337
intent: intent/2026-12-12-2337-org-grants-batched.md
---

# Spec: the org grants read reads team grants once, not per project

## Design

One change, in `read_grants` (`apps/web-server/server/routes/organizations.py`, the loop at about lines 1178-1188).

### D1. One batched call instead of the loop

Today, for an active org member:

```python
for project in await project_store.aregistry(org_id, include_archived=False):
    if not tenant_matches(project["tenant_id"], key.tenant_id):
        continue
    role, _ = await _team_grant(
        {"id": user_id, "org_id": org_id},
        {"org_id": org_id, "team_id": project["team_id"]},
        db,
    )
    if role is not None and _role_level(role) >= ROLE_LEVELS["viewer"]:
        projects.append({"id": project["id"], "role": role})
projects.sort(key=lambda project: project["id"])
```

After: collect the tenant-matching projects into `{project["id"]: {"org_id": org_id, "team_id": project["team_id"]}}`, call `_team_grants({"id": user_id, "org_id": org_id}, that_dict, db)` once, and build `projects` from its result with the same filter (`role is not None and _role_level(role) >= ROLE_LEVELS["viewer"]`) and the same sort by id.

The principal and the per-project dict are exactly what the loop passes today, so `_team_grants` applies the same rules to the same inputs. It is the function #2336 added and tested as equal to `_team_grant`.

### D2. Import

`organizations.py` imports `_team_grant` from `.project_authz` only for this loop. The name in that import becomes `_team_grants`.

## Alternatives rejected

- A public wrapper in `project_authz` for "one user's roles in an org": one caller, and the route already holds the tenant filter and the registry read.
- Leave it: the route is called by CFactory for each user it authorizes, and the cost grows with the org's project count.

## Risks

- Corrupt data, an org with more than one default team, and a project whose stored `team_id` is null: the loop raises there today (a 500). `_team_grants` gives that project no grant and logs a warning, as decided in #2336. Projects with a stored team are unaffected. The registry stamps a team on every project it saves, so this needs both corruptions at once.
- The grants read feeds another system's authorization. A wrong role here would be a wrong grant there; the equivalence test and the unchanged cases of `test_user_grants_read.py` guard it.

## Verification

- O1: a new test in `apps/web-server/tests/test_user_grants_read.py` counts the SQL statements that read `teams`, `team_memberships` or `org_members` during the grants read (a `before_cursor_execute` listener on the test world's engine), once with 2 and once with 8 projects. It asserts both counts are equal, more than 0 and at most 3. Before the change it fails: 6 against 24.
- O2: the existing tests of `test_user_grants_read.py` pass unchanged. One added test compares the route's answer for each member of the shared world (and for a user with a team membership on a non-default team) with `_team_grant` called per project of the org's registry.
