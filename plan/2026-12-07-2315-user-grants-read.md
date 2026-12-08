---
status: approved
issue: 2315
spec: spec/2026-12-07-2315-user-grants-read.md
coders:
  2: codex # owner: cheapest capable coder (gpt-6.2-sol); independent once step 1 is in
tiers:
  1: "heavy — security: service-key scopes and middleware allowlist (manager-executed, small)"
  2: "heavy — security: grant computation for another service"
reviewers:
  - codex (plan) # agent-team default plan reviewer
  - claude (diff) # step 2 is implemented by Codex
files:
  - apps/web-server/server/mcp_remote/auth.py
  - apps/web-server/server/auth.py
  - apps/web-server/server/routes/organizations.py
  - apps/web-server/server/services/audit_service.py
  - apps/web-server/tests/test_service_keys_registry.py
  - apps/web-server/tests/test_user_grants_read.py
  - apps/web-server/tests/test_project_authz_route_table.py # classify the grants route
  - apps/web-server/openapi.yaml # regenerated API contract
  - apps/web-server/openapi-optin.yaml # the opt-in snapshot techdocs.yml also checks
  - docs/docs/environment-reference.md # only if service-key docs live there
  - plan/2026-12-07-2315-user-grants-read.md
dependencies: []
---

# Plan: service read of one user's project roles

Approved spec decisions, carried over: new service scope `grants:read`;
`POST /api/orgs/{org_id}/grants` with body `{"email"}`; gate = the registry
key gate generalised by scope, identical 404 for everyone else; middleware
allows a service key exactly `GET .../registry` and `POST .../grants`;
user by exact email and `is_active`; unknown user → `{"org_admin": false,
"projects": []}`; roles from `_team_grant` per active, tenant-matching
project (never `_effective_role`); audit `grants.read` with an email hash,
never the email. Paths under `apps/web-server/server/`; lines read at
`ae7eb23f`.

## Steps

1. Scopes and gate (manager).
   - `mcp_remote/auth.py:40`: `SERVICE_SCOPES = frozenset({"registry:read",
     "grants:read"})`.
   - `auth.py:216`: replace `_SERVICE_KEY_PATH` with
     `_SERVICE_KEY_ROUTES = (("GET", re.compile(r"/api/orgs/[^/]+/registry")),
     ("POST", re.compile(r"/api/orgs/[^/]+/grants")))`; the check at
     312-321 allows a service key only when one pair matches method and
     fullmatch path.
   - `routes/organizations.py:1007-1046`: `_registry_key` becomes
     `_service_key(request, org_id, db, scope)`; `read_registry` passes
     `REGISTRY_SCOPE`. The denial audit takes the action as a parameter.
   - `services/audit_service.py:93`: add `ACTION_GRANTS_READ = "grants.read"`.
   → verify by `pytest apps/web-server/tests/test_service_keys_registry.py -q`
   (all existing cases pass unchanged).
   Traps: mint validation reads `SERVICE_SCOPES`, so `grants:read` becomes
   mintable with no other change; a key with both scopes is still a
   service key.

2. The grants read (Codex).
   - `routes/organizations.py`, after `read_registry`: `class GrantsLookup(
     BaseModel)` with `email: str` (`min_length=3`, `max_length=320`,
     `extra="forbid"`); `@router.post("/{org_id}/grants")` reading the body
     only after `_service_key(..., "grants:read")` accepts the caller (take
     `request.json()` manually, as `read_registry` reads its query as text,
     so a bad body cannot answer 422 before the uniform 404; then validate).
   - Lookup and roles as the spec says; `_team_grant` is imported from
     `routes.project_authz`.
   - `last_used_at` throttle and audit as in `read_registry:1066-1092`,
     details `{"api_key_id", "project_count", "org_admin", "subject":
     sha256(email.lower())[:16], "outcome"}`.
   - New `tests/test_user_grants_read.py` copying the `world` fixture of
     `test_service_keys_registry.py:52-153`: cases in the spec's
     Verification. Extend `test_a_service_key_reaches_no_other_route`
     (`test_service_keys_registry.py:600-654`) so a `grants:read` key gets
     200 on its route and 401/403/404 everywhere else, and a
     `registry:read`-only key gets 404 on the grants route.
   → verify by `PYTHONPATH=apps/backend apps/backend/.venv/bin/pytest
   apps/web-server/tests/test_service_keys_registry.py
   apps/web-server/tests/test_user_grants_read.py -q -o asyncio_mode=auto`.
   - **Membership first.** The user must be active, match the email
     exactly and hold an `OrgMember` row in the key's org; otherwise the
     response is exactly the unknown-user shape (`{"org_id", "org_admin":
     false, "projects": []}`). Only then call `_team_grant`, because it
     accepts a surviving `TeamMembership` row without checking `OrgMember`
     (`project_authz.py:115-131`) and removing a member deletes only the
     org row (`organizations.py:830-831`).
   - **Body errors after authorization.** `request.json()` and model
     validation errors are caught inside the handler and give a fixed
     `422 {"detail": "Invalid request"}` with no input or exception text; a
     wrong-scope key with a malformed body still gets the 404.
   - **Order.** Sort the result by project id after filtering
     (`aregistry` returns slug order).
   - **OpenAPI.** Declare the request body in `openapi_extra` (the handler
     parses it manually) and regenerate `apps/web-server/openapi.yaml` with
     the generators `.github/workflows/techdocs.yml` checks.
   - **Tests** (in addition to the spec's list): a removed member with a
     surviving team row gets the unknown-user shape; two projects whose
     slug and id orders differ come back in id order; malformed JSON and an
     invalid email give 422 with a valid key and 404 with a wrong-scope
     key; against the key's own org, a grants-only key gets 404 on the
     registry read and a registry-only key 404 on the grants read, and a
     combined key gets 200 on both; mint, list and revoke work for
     grants-only and combined keys; `test_project_authz_route_table.py`
     classifies `POST /api/orgs/{org_id}/grants` in `NON_PROJECT_ROUTES`
     beside the registry read.
   Traps: `_team_grant` returns `(None, team)` when there is no membership;
   drop those. The default team falls back to `OrgMember.role`; a
   non-default team does not. Never log the email.

## Tests

The two pytest files above; `ruff check` and the CI ratchet
(`scripts/cq_ratchet.py --base origin/dev`, ruff and mypy) stay flat.

## Rollback

First revoke every key carrying `grants:read` (after a revert the service-key list no longer shows them, so they could not be revoked through the API), then revert the commits. No schema change.

## Plan review

Codex `gpt-6-luna` (2026-12-07) rated the first draft NOT READY: a removed
member keeps team grants through `_team_grant`; the sweep tested a
placeholder org; the route-table test and the OpenAPI snapshot were
missing; malformed bodies, result order and the rollback order were
unspecified. All seven findings were confirmed and are folded into step 2
and Rollback.

## Deviations

- Step 1: `_service_key` also takes the audit `action`, so a denied grants
  read is logged as `grants.read`. `openapi-optin.yaml` is added to
  `files:` (the review named only `openapi.yaml`; CI checks both).
- Step 2: the spec's 'other tenant gives the identical 404' means a key without a tenant (flag on) gets 404; a valid key's answer is filtered to its own tenant, never chosen by a header.

