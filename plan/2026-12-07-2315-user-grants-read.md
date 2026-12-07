---
status: draft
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
   Traps: `_team_grant` returns `(None, team)` when there is no membership;
   drop those. The default team falls back to `OrgMember.role`; a
   non-default team does not. Never log the email.

## Tests

The two pytest files above; `ruff check` and the CI ratchet
(`scripts/cq_ratchet.py --base origin/dev`, ruff and mypy) stay flat.

## Rollback

Revert the commits. No schema change. Revoke any `grants:read` keys minted.

## Deviations

None yet.
