---
status: draft
issue: 2261
spec: spec/2026-12-05-2261-oidc-email-bind.md
coders:
  1: claude # owner's rule for this wave: Fable-only team, the team's implementer does every step
  2: claude # same; small sequential step after 1
  3: claude # same; proves steps 1 and 2
tiers:
  1: "heavy — authentication: decides which account an SSO sign-in is bound to"
  2: "heavy — authentication: password verification for every local login"
  3: "heavy — regression tests that prove the security invariant of steps 1 and 2"
reviewers:
  - codex (plan) # security change; independent check of the plan against the code
  - codex (diff) # provider other than the implementer checks the diff against this plan
files:
  - apps/web-server/server/oidc/provisioning.py
  - apps/web-server/server/routes/oidc_routes.py
  - apps/web-server/server/routes/auth_routes.py
  - apps/web-server/tests/test_oidc_email_bind.py
  - plan/2026-12-05-2261-oidc-email-bind.md
dependencies: []
---

# Plan: OIDC login binds to an existing account only on a verified email

Approved decisions (from the spec; this plan can be implemented without it):

- `jit_provision_user` links an SSO sign-in to an existing account by
  email only when `userinfo.get("email_verified") is True` (identity
  check: `"true"`, `"True"`, `1`, `None` and a missing claim are refused)
  and the account's `oidc_sub` is empty or equal to the token's `sub`.
- A successful link sets `oidc_sub = sub` and `password_hash = ""`.
- Any other email match raises `OIDCBindRefused` before any write. The
  callback turns it into HTTP 403 with one fixed detail string, the same
  for both reasons. No user, session, cookie or cache entry is created.
  The email is never logged.
- A lookup that matches by `sub`, and a first sign-in with a new email,
  behave as before and do not need `email_verified`.
- `_verify_password` returns `False` for a hash bcrypt cannot parse, so a
  password login to an SSO-only account returns 401 instead of 500.
- The binding stays on `users.oidc_sub`. No schema change, no migration.
  `external_identities`, SAML and SCIM are out of scope.
- The reference is TFactory commit `fb1438bd` (PR #1705). Read it with
  `git -C /mnt/code/Source-home/GitHub/TFactory show fb1438bd`. Do not
  copy its `datetime.UTC` edits: this repo already uses `UTC`.

Run every command from the worktree root. The backend venv is
`apps/backend/.venv` (a symlink to the main clone's venv; it is ignored
by git, do not add it).

## Steps

1. `apps/web-server/server/oidc/provisioning.py` and
   `apps/web-server/server/routes/oidc_routes.py`: refuse unsafe binds.
   - `provisioning.py:33-34`, after `logger = ...`: add

     ```python
     class OIDCBindRefused(Exception):  # noqa: N818
         """An existing account cannot be linked to this OIDC sign-in."""
     ```

   - `provisioning.py:119-126`, replace the email fallback block with:

     ```python
     if user is None:
         result = await db.execute(select(User).where(User.email == email))
         existing = result.scalar_one_or_none()
         if existing is not None:
             if userinfo.get("email_verified") is not True:
                 raise OIDCBindRefused("email not verified")
             if existing.oidc_sub and existing.oidc_sub != sub:
                 raise OIDCBindRefused("account already linked")
             existing.oidc_sub = sub
             existing.password_hash = ""  # binding makes the account SSO-only
             user = existing
             logger.info("OIDC bound existing local user to sub=%s", sub)
     ```

   - `provisioning.py:4-6` (module docstring) and `:99-104` (function
     docstring, lookup precedence): say that step 2 of the precedence is
     "existing email match: bind only with a verified email and no
     conflicting subject", and step 3 is "create a new User when the
     email has no match".
   - `oidc_routes.py:40`: import `OIDCBindRefused` next to
     `jit_provision_user` (keep the existing relative import style:
     `from ..oidc.provisioning import OIDCBindRefused, jit_provision_user`).
   - `oidc_routes.py:46-47`, after `router = ...`: add

     ```python
     OIDC_BIND_REFUSED_DETAIL = (
         "This email belongs to an existing account that can't be linked to this sign-in. "
         "Sign in the way you did before, or ask an admin."
     )
     ```

   - `oidc_routes.py:220`, replace the call with:

     ```python
     try:
         user = await jit_provision_user(db, userinfo)
     except OIDCBindRefused as exc:
         logger.warning("OIDC account bind refused for sub=%s: %s", sub, exc)
         raise HTTPException(
             status_code=status.HTTP_403_FORBIDDEN,
             detail=OIDC_BIND_REFUSED_DETAIL,
         ) from exc
     ```

   → verify by
   `apps/backend/.venv/bin/pytest apps/web-server/tests/test_oidc_provisioning_roles.py apps/web-server/tests/test_scoped_service_tokens.py apps/web-server/tests/test_oidc_silent.py -q -o asyncio_mode=auto`
   (19 passed before the change) and
   `apps/backend/.venv/bin/pytest tests/audit/test_access_review.py -q`
   (6 passed before the change).
   Deps: none
   Traps: the two refusal checks must come before any assignment, so a
   refusal writes nothing. `is not True` must stay an identity check; do
   not "simplify" it to `not userinfo.get(...)`. The exception messages
   are fixed strings: never put the email in them or in a log call. The
   lines after 126 that log `email` for new users and role changes are
   not part of this issue; leave them. Do not echo `exc` in the HTTP
   detail. The existing callers of `jit_provision_user` in tests never
   seed a user that is found by email only, so their fixtures need no
   change; if one fails, find out why before editing a fixture.

2. `apps/web-server/server/routes/auth_routes.py:41-42`: make
   `_verify_password` return `False` when the stored hash is not a bcrypt
   hash:

   ```python
   def _verify_password(secret: str, hashed: str) -> bool:
       try:
           return _bcrypt.checkpw(secret.encode(), hashed.encode())
       except ValueError:  # "" or a placeholder hash: no local password
           return False
   ```

   → verify by
   `cd apps/web-server && ../backend/.venv/bin/python -c "from server.routes.auth_routes import _verify_password as v; assert v('x', '') is False; assert v('x', 'scim-provisioned') is False; print('ok')"`
   Deps: none
   Traps: catch `ValueError` only, not `Exception`. Do not change the
   login route itself (`auth_routes.py:270-291`): with `False` it already
   rolls back, writes the failed-login audit event and returns 401. Other
   teams are editing this file in the same wave: change these two lines
   only.

3. New `apps/web-server/tests/test_oidc_email_bind.py`. Start from
   TFactory's file of the same name
   (`git -C /mnt/code/Source-home/GitHub/TFactory show origin/dev:apps/web-server/tests/test_oidc_email_bind.py`);
   its imports (`server.database.Base`, `User`, `server.database.engine.get_db`,
   `server.database.models.OidcRefreshSession`, `server.routes.oidc_routes`)
   all exist here. It uses an in-memory `sqlite+aiosqlite://` engine with
   `Base.metadata.create_all` and `asyncio.run`, so it needs no fixtures
   from `conftest.py`. Required tests:
   - `email_verified` missing, `False`, `None`, `"true"`, `"True"`, `1`:
     `OIDCBindRefused` with message `email not verified`; the only user
     row is unchanged (`oidc_sub` is `None`, password hash kept);
   - verified, existing `oidc_sub` differs: `OIDCBindRefused` with
     message `account already linked`; row unchanged;
   - verified, no `oidc_sub`: same user id returned, `oidc_sub` set,
     `password_hash == ""`, still exactly one user row;
   - user already has this `sub`, token has another email and no
     `email_verified`: same user returned, password hash kept;
   - no user at all, no `email_verified`: one new user with this `sub`;
   - callback: with `is_oidc_enabled`, `get_oauth_client`,
     `authorize_access_token` and `cache_put` patched on `oidc_routes`,
     `GET /api/auth/oidc/callback?code=test&state=test` returns 403 and
     `{"detail": OIDC_BIND_REFUSED_DETAIL}` for the unverified case and
     the already-linked case; the two response bodies are equal; no
     `set-cookie` header; no `OidcRefreshSession` row; `cache_put` not
     called; a WARNING record from `server.routes.oidc_routes` contains
     the reason and the `sub`; no log record contains the email;
   - `_verify_password("x", "")` is `False` (import from
     `server.routes.auth_routes`), and after a successful bind
     `_verify_password("anything", user.password_hash)` is `False`.

   → verify by
   `apps/backend/.venv/bin/pytest apps/web-server/tests/test_oidc_email_bind.py -q -o asyncio_mode=auto`
   (all pass), then the red check: `git stash` is forbidden in this
   worktree, so prove red by running the new file against the base code
   in a throwaway copy:
   `d=$(mktemp -d) && git archive origin/dev apps/web-server tests/conftest.py | tar -x -C "$d" && cp apps/web-server/tests/test_oidc_email_bind.py "$d/apps/web-server/tests/" && (cd "$d" && "$OLDPWD/apps/backend/.venv/bin/pytest" apps/web-server/tests/test_oidc_email_bind.py -q -o asyncio_mode=auto; true)`
   must fail (import error for `OIDCBindRefused` is an acceptable red).
   Record both results under `## Evidence`.
   Deps: 1, 2
   Traps: the AIFactory `jit_provision_user` also creates the default
   org, team and memberships and commits; assert on `users` rows only,
   as TFactory's `_assert_only_user` does. `caplog` must be set to INFO
   before the calls or the "no email in logs" assertion proves nothing.
   The file must be collected by CI (`apps/web-server/tests` is collected
   by `ci.yml:225`), so no entry in `uncollected-tests-allowlist.toml`.
   Tests may use `assert` and a literal password hash; add `# noqa: S105`
   or `S106` only where ruff asks for it.

## Post-merge

1. Owner: confirm the deployed Keycloak realm sends `email_verified=true`
   for the existing users before the release that contains this change
   reaches production. If it does not, users who registered locally get
   a 403 at their first SSO sign-in.

## Tests

```bash
apps/backend/.venv/bin/pytest \
  apps/web-server/tests/test_oidc_email_bind.py \
  apps/web-server/tests/test_oidc_provisioning_roles.py \
  apps/web-server/tests/test_scoped_service_tokens.py \
  apps/web-server/tests/test_oidc_silent.py \
  -q -o asyncio_mode=auto                      # all pass
apps/backend/.venv/bin/pytest tests/audit/test_access_review.py -q   # 6 passed
apps/backend/.venv/bin/ruff check \
  apps/web-server/server/oidc/provisioning.py \
  apps/web-server/server/routes/oidc_routes.py \
  apps/web-server/server/routes/auth_routes.py \
  apps/web-server/tests/test_oidc_email_bind.py   # no findings
apps/backend/.venv/bin/ruff format --check \
  apps/web-server/server/oidc/provisioning.py \
  apps/web-server/server/routes/oidc_routes.py \
  apps/web-server/server/routes/auth_routes.py \
  apps/web-server/tests/test_oidc_email_bind.py   # already formatted
apps/backend/.venv/bin/python scripts/cq_ratchet.py --help   # then run it as
# .github/workflows/cq-ratchet.yml does, with --base origin/dev: no regression
```

`tests/oidc/test_p3_oidc.py` needs a live Keycloak and runs only in CI
(`-m oidc`); it signs in by a new `sub` and then the same `sub`, so it is
not affected.

## Rollback

Revert the implementation commit. No data migration to undo. Accounts
bound while the fix was live keep `oidc_sub` and an empty password hash;
they continue to sign in through SSO.

## Deviations

None yet.

## Evidence

None yet.

## Review triage

None yet.
