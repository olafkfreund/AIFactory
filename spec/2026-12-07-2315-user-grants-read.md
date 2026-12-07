---
status: approved
issue: 2315
intent: intent/2026-12-07-2315-user-grants-read.md
---

# Spec: service read of one user's project roles

Paths are under `apps/web-server/server/`, read on `origin/dev` at
`ae7eb23f`.

## Design

- **Scope.** New service scope `grants:read`. `SERVICE_SCOPES`
  (`mcp_remote/auth.py:40`) becomes `{"registry:read", "grants:read"}`, so a
  key with either or both is a service key and mint
  (`POST /api/orgs/{org_id}/service-keys`) accepts it.
- **Route.** `POST /api/orgs/{org_id}/grants` in `routes/organizations.py`,
  body `{"email": "<verified email>"}` (POST so the email stays out of URLs
  and access logs). The gate is `_registry_key` generalised to take the
  required scope (`_service_key(request, org_id, db, scope)`), so a
  registry-only key gets the identical `404 {"detail": "Not found"}`, as do
  users, user keys, the legacy token, dev bypass, other orgs and unknown
  orgs. With multi-tenant on, a key without a tenant gets 404.
- **Middleware.** `auth.py:216,301-326`: the service-key allowlist becomes
  exactly two (method, path) pairs: `GET /api/orgs/{id}/registry` and
  `POST /api/orgs/{id}/grants`. Everything else stays 403.
- **Lookup.** The user is `User` with `email == body.email` (exact match, as
  OIDC binding does) and `is_active`; an unknown, inactive or non-member
  user gives `200 {"org_admin": false, "projects": []}` — the same shape as
  a member with no grants, so the answer does not reveal who has an
  account. Org admin is `OrgMember.role` in `admin|owner` for the key's org.
- **Roles.** For every active project of the org (`project_store.aregistry`
  with `include_archived=False`) whose tenant matches the key's tenant
  (`tenant_matches`), call `project_authz._team_grant({"id": user.id,
  "org_id": org_id}, {"org_id": org_id, "team_id": project.team_id}, db)`;
  keep rows whose role is at least viewer. `_effective_role` is not used:
  its dev-bypass and legacy-token shortcuts must not apply to a looked-up
  user. Response: `{"org_id", "org_admin": bool, "projects": [{"id",
  "role"}]}` ordered by project id.
- **Audit.** New `ACTION_GRANTS_READ = "grants.read"`; each call logs key
  id, org, project count and outcome, never the email (a SHA-256 prefix of
  the lower-cased email instead). Denials log like the registry read.
  `last_used_at` throttling as in `read_registry`.

## Alternatives rejected

- **GET with `?email=`**: puts personal data into URLs and logs.
- **Reusing `registry:read`**: grants say who can see what; a key that only
  lists projects should not learn that.
- **Returning teams and memberships**: CFactory needs only the role per
  project; less data, less to leak.

## Risks

- A wrong grant shows a user cards they should not see in CFactory.
  Mitigation: reuse `_team_grant`, the same function every AIFactory route
  uses, and test admin, member, viewer, no-membership and non-default teams.
- Email case: exact match can miss a user whose stored email differs in
  case; CFactory then shows nothing (fails closed).

## Verification

`PYTHONPATH=apps/backend pytest apps/web-server/tests/test_service_keys_registry.py
apps/web-server/tests/test_user_grants_read.py -q -o asyncio_mode=auto`:
role per project for viewer, member, admin and a non-default team; org
admin flag; unknown user gives the empty shape; registry-only key, user
JWT, other org and other tenant give the identical 404; the route sweep
still proves a service key reaches only its two routes.
