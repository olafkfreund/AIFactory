---
status: approved
issue: 2261
spec: spec/2026-12-05-2261-oidc-email-bind.md
coders:
  1: claude # owner's rule for this wave: Fable-only team, the team's implementer does every step
  2: claude # same; small step, own commit
  3: claude # same; proves steps 1 and 2
tiers:
  1: "heavy — authentication: decides which account an SSO sign-in is bound to"
  2: "heavy — authentication: password check and token refresh for local logins"
  3: "heavy — regression tests that prove the security invariants of steps 1 and 2"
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
- A successful link sets `oidc_sub = sub` and `password_hash = ""` with
  one conditional `UPDATE ... WHERE oidc_sub IS NULL OR oidc_sub = :sub`.
  The bind counts only when that statement changed one row, so of two
  concurrent callbacks for one email only the first can bind, on
  Postgres and on SQLite.
- Any other email match raises `OIDCBindRefused` and changes nothing. The
  callback turns it into HTTP 403 with one fixed detail string, the same
  for both reasons. No user, refresh session, `access_token` or
  `refresh_token` cookie, or cache entry is created. The email is never
  logged.
- A lookup that matches by `sub`, and a first sign-in with a new email,
  behave as before and do not need `email_verified`.
- `_verify_password` returns `False` for a hash bcrypt cannot parse, so a
  password login to an SSO-only account returns 401 instead of 500.
- The local `/api/auth/refresh` refuses a user who has an `oidc_sub`, so
  a refresh token from before the bind stops working. SSO sessions use
  `/api/auth/oidc/refresh`. An access token from before the bind lives
  until it expires (15 minutes by default); accepted.
- The binding stays on `users.oidc_sub`. No schema change, no migration.
  `external_identities`, SAML and SCIM are out of scope.
- The reference is TFactory commit `fb1438bd` (PR #1705). Read it with
  `git -C /mnt/code/Source-home/GitHub/TFactory show fb1438bd`. Do not
  copy its `datetime.UTC` edits: this repo already uses `UTC`. The
  conditional update and the refresh check are not in TFactory's fix.
- Not solved here, owner decision in #2297: API keys and other stored
  credentials of the account survive the bind, and a first sign-in with
  an unverified email still creates an account.

Run every command from the worktree root. The backend venv is
`apps/backend/.venv` (a symlink to the main clone's venv; it is ignored
by git, do not add it). `git stash` is forbidden in this worktree.

## Steps

1. `apps/web-server/server/oidc/provisioning.py` and
   `apps/web-server/server/routes/oidc_routes.py`: refuse unsafe binds.
   - `provisioning.py:33-34`, after `logger = ...`: add

     ```python
     class OIDCBindRefused(Exception):  # noqa: N818
         """An existing account cannot be linked to this OIDC sign-in."""
     ```

   - `provisioning.py:26`: extend the import to
     `from sqlalchemy import or_, select, update`.
   - `provisioning.py:119-126`, replace the email fallback block with:

     ```python
     if user is None:
         result = await db.execute(select(User).where(User.email == email))
         existing = result.scalar_one_or_none()
         if existing is not None:
             if userinfo.get("email_verified") is not True:
                 raise OIDCBindRefused("email not verified")
             # One statement checks and writes, so a concurrent bind of
             # another subject cannot be overwritten (#2261).
             bound = await db.execute(
                 update(User)
                 .where(
                     User.id == existing.id,
                     or_(User.oidc_sub.is_(None), User.oidc_sub == sub),
                 )
                 .values(oidc_sub=sub, password_hash="")
                 .execution_options(synchronize_session=False)
             )
             if bound.rowcount != 1:
                 raise OIDCBindRefused("account already linked")
             await db.refresh(existing)
             user = existing
             logger.info("OIDC bound existing local user to sub=%s", sub)
     ```

   - `provisioning.py:4-6` (module docstring) and `:99-104` (function
     docstring, lookup precedence): say that step 2 of the precedence is
     "existing email match: bind only with a verified email and no
     conflicting subject", and step 3 is "create a new User when the
     email has no match".
   - `oidc_routes.py:40`: import `OIDCBindRefused` next to
     `jit_provision_user` (keep the existing relative import:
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
   (19 passed on `origin/dev` at 34e19b4b) and
   `apps/backend/.venv/bin/pytest tests/audit/test_access_review.py -q`
   (6 passed on the same commit).
   Deps: none
   Traps: do not replace the conditional `update` by assigning
   `existing.oidc_sub = sub`; the read may be stale and the assignment
   would overwrite another subject. Keep `synchronize_session=False`
   plus `db.refresh(existing)`: the default would evaluate the `WHERE`
   in Python against the stale object and mark it bound even when the
   database changed no row. The `email_verified` check must come before
   the update. `is not True` must stay an identity check; do not
   "simplify" it to `not userinfo.get(...)`. The exception messages
   are fixed strings: never put the email in them or in a log call. The
   lines after 126 that log `email` for new users and role changes are
   not part of this issue; leave them. Do not echo `exc` in the HTTP
   detail. If mypy rejects `bound.rowcount`, follow what other
   `update(...)` call sites in `apps/web-server/server` do; do not drop
   the row count check. The existing
   callers of `jit_provision_user` in tests never seed a user that is
   found by email only, so their fixtures need no change; if one fails,
   find out why before editing a fixture.

2. `apps/web-server/server/routes/auth_routes.py`, two edits, committed
   separately from step 1 so a rollback of step 1 can keep them:
   - `:41-42`, `_verify_password` returns `False` when the stored hash
     is not a bcrypt hash:

     ```python
     def _verify_password(secret: str, hashed: str) -> bool:
         try:
             return _bcrypt.checkpw(secret.encode(), hashed.encode())
         except ValueError:  # "" or a placeholder hash: no local password
             return False
     ```

   - `:353`, in `refresh`, refuse SSO accounts:

     ```python
     # SSO accounts refresh through /api/auth/oidc/refresh only (#2261).
     if user is None or not user.is_active or user.oidc_sub:
     ```

     Keep the existing 401 and its detail text.

   → verify by
   `PYTHONPATH=apps/web-server:apps/backend apps/backend/.venv/bin/python -c "from server.routes.auth_routes import _verify_password as v; assert v('x', '') is False; assert v('x', 'scim-provisioned') is False; print('ok')"`
   (prints `ok`; on `origin/dev` it exits 1 with `ValueError: Invalid
   salt`, checked 2026-12-05) and
   `apps/backend/.venv/bin/pytest apps/web-server/tests/test_audit_siem.py -q -o asyncio_mode=auto`
   (still passes).
   Deps: none
   Traps: catch `ValueError` only, not `Exception`. Do not change the
   login route itself (`:270-291`): with `False` it already rolls back,
   writes the `bad_credentials` audit event and returns 401. Do not add
   an audit event or a new message to the refresh refusal. Other teams
   edit this file in the same wave: change these lines only.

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
   - race, on a file database (`tmp_path`, two sessions from one
     `async_sessionmaker`): wrap session B's `execute` so that, just
     before it runs the first statement that is a
     `sqlalchemy.sql.dml.Update`, session A sets the same user's
     `oidc_sub` to another subject and commits; then delegate. Call
     `jit_provision_user(session_b, verified claims)`: it raises
     `OIDCBindRefused` with `account already linked`, and a fresh
     session reads A's subject and the original password hash. This
     test must fail if the update loses its `oidc_sub` predicate;
   - callback: with `is_oidc_enabled`, `get_oauth_client`,
     `authorize_access_token` and `cache_put` patched on `oidc_routes`,
     `GET /api/auth/oidc/callback?code=test&state=test` returns 403 and
     `{"detail": OIDC_BIND_REFUSED_DETAIL}` for the unverified case and
     the already-linked case; the two response bodies are equal; the
     response sets no `access_token` and no `refresh_token` cookie; no
     `OidcRefreshSession` row; `cache_put` not called; a WARNING record
     from `server.routes.oidc_routes` contains the reason and the `sub`;
     no log record contains the email;
   - password login after a bind: seed a user with a real bcrypt hash
     (`auth_routes._hash_password`), bind it with a verified token, then
     call `auth_routes.login(LoginRequest(...), _conn(), db)` the way
     `apps/web-server/tests/test_audit_siem.py:227-248` does (its
     `_conn()` helper and its `sent` fixture show how to capture the
     audit event). Expect `HTTPException` 401 and one `bad_credentials`
     event;
   - refresh after a bind: make a local refresh token with
     `auth_routes._create_refresh_token(user)` before the bind; after
     the bind `auth_routes.refresh(RefreshRequest(refresh_token=...), _conn(), db)`
     raises `HTTPException` 401. The same call for a local user without
     `oidc_sub` returns a `TokenResponse`.

   → verify by
   `apps/backend/.venv/bin/pytest apps/web-server/tests/test_oidc_email_bind.py -q -o asyncio_mode=auto`
   (all pass). Red check: save the script below as `red.py` outside the
   repo (for example in `$(mktemp -d)`) and run it twice.

   ```python
   import asyncio

   from server.database import Base, User
   from server.oidc.provisioning import jit_provision_user
   from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine


   async def main() -> None:
       e = create_async_engine("sqlite+aiosqlite://")
       async with e.begin() as c:
           await c.run_sync(Base.metadata.create_all)
       async with async_sessionmaker(e, expire_on_commit=False)() as db:
           db.add(User(id="victim", email="v@example.test", password_hash="attacker-hash"))
           await db.commit()
           try:
               u = await jit_provision_user(db, {"sub": "s", "email": "v@example.test"})
           except Exception as exc:
               if type(exc).__name__ != "OIDCBindRefused":
                   raise
               print("GREEN: refused")
               return
           assert u.id != "victim", "RED: unverified email bound to existing account"
           raise SystemExit("unexpected: no bind and no refusal")


   asyncio.run(main())
   ```

   - Base: `d=$(mktemp -d)`, then
     `git archive origin/dev apps/web-server | tar -x -C "$d"`, then
     `PYTHONPATH="$d/apps/web-server" apps/backend/.venv/bin/python red.py`.
     Required: exit status 1 and the last line
     `AssertionError: RED: unverified email bound to existing account`
     (seen on `origin/dev` 34e19b4b, 2026-12-05). Any other output, for
     example an import error, is not a valid red.
   - Worktree after step 1:
     `PYTHONPATH=apps/web-server apps/backend/.venv/bin/python red.py`.
     Required: exit status 0 and the line `GREEN: refused`.

   Record both under `## Evidence` (`- 1 red:` and `- 3 red:` may cite
   the base run), and the step 2 command as `- 2 red:`.
   Deps: 1, 2
   Traps: the AIFactory `jit_provision_user` also creates the default
   org, team and memberships and commits; assert on `users` rows only,
   as TFactory's `_assert_only_user` does. `caplog` must be set to INFO
   before the calls or the "no email in logs" assertion proves nothing.
   TFactory's test asserts `"set-cookie" not in response.headers`; that
   holds here only because the test app has no session middleware, so
   assert on the two cookie names instead. `login` and `refresh` need
   `JWT_SECRET` from settings; if `get_settings()` fails in the test,
   copy how `test_audit_siem.py` sets it up instead of inventing a
   secret. The file is collected by CI (`ci.yml:225` collects
   `apps/web-server/tests`), so no entry in
   `uncollected-tests-allowlist.toml`. In the race test, SQLite must
   let A commit while B has only read; if A's commit blocks, B still
   holds a read transaction, so look at how B's session was used before
   the hook instead of raising a timeout. Add `# noqa: S105`/`S106` and
   `# gitleaks:allow` only where the tools ask for it.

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
  apps/web-server/tests/test_audit_siem.py \
  -q -o asyncio_mode=auto                      # all pass
apps/backend/.venv/bin/pytest tests/audit/test_access_review.py -q   # 6 passed
F="apps/web-server/server/oidc/provisioning.py apps/web-server/server/routes/oidc_routes.py \
  apps/web-server/server/routes/auth_routes.py apps/web-server/tests/test_oidc_email_bind.py"
apps/backend/.venv/bin/ruff check $F            # no findings
apps/backend/.venv/bin/ruff format --check $F   # already formatted
# per-file ratchet as .github/workflows/cq-ratchet.yml:107-112 runs it,
# with --base origin/dev: no regression
```

`tests/oidc/test_p3_oidc.py` needs a live Keycloak and runs only in CI
(`-m oidc`); it signs in by a new `sub` and then the same `sub`, so it is
not affected.

## Rollback

Undo step 1 only, by file, because step 1 spans more than one commit
and a revert of the first alone conflicts: restore
`apps/web-server/server/oidc/provisioning.py` and
`apps/web-server/server/routes/oidc_routes.py` from the commit before
this change reached the branch
(`git checkout <merge-commit>^ -- <the two files>`). In the same commit,
edit `apps/web-server/tests/test_oidc_email_bind.py`: it imports
`OIDCBindRefused` and `OIDC_BIND_REFUSED_DETAIL`, which the restore
removes, so delete those imports and every test that uses them, and keep
the two `auth_routes` tests (password login and local refresh for an
account with `oidc_sub`). The file must collect and pass before the
rollback is committed.
Keep step 2 (`auth_routes.py`): accounts bound
while the fix was live keep `oidc_sub` and an empty password hash, and
without the `_verify_password` guard a password login to them is a 500.
No data migration to undo; those accounts continue to sign in through
SSO.

## Draft review

Codex plan review, `codex exec --sandbox read-only`, 2026-12-05, two
rounds (the maximum). Both verdicts: NOT READY. Every finding was
checked against the code. The plan was revised after round 2 and not
reviewed again, so the round 2 fixes have no independent check; the
diff review (Codex) is the next one.

Round 1, on the first draft (commit bec2e10e), five findings:

- F1 (high, confirmed): a local refresh token issued at registration
  still works after the bind (`auth_routes.py:257`, `:337-353`). Checked:
  the token is a stateless JWT, 7 days, not rotated. Fixed: spec
  reopened and re-approved with the refresh refusal; step 2 and a test
  in step 3. Round 2 confirmed the fix.
- F2 (high, confirmed): two concurrent callbacks for one email can both
  read an unbound row and the later one overwrites the subject. First
  fix (row lock) was found incomplete in round 2, see R2 F2.
- F3 (medium, the draft's claim refuted): in production a refusal can
  carry a `Set-Cookie` that clears Authlib's `aif_oidc_session` state
  cookie, so "no set-cookie" was wrong. Fixed: spec and step 3 now say
  no `access_token` or `refresh_token` cookie. Round 2 confirmed.
- F4 (medium, confirmed): the red check ended in `; true` and accepted
  an import error. First fix was found incomplete in round 2, see R2 F5.
- F5 (medium, confirmed): a full revert brings the 500 back for accounts
  bound meanwhile. Fixed: step 2 is its own commit and the rollback
  keeps it. Round 2 confirmed.

Round 2, on commit 52b934a9, five findings:

- R2 F1 (high, confirmed): API keys owned by the account survive the
  bind (`mcp_remote/auth.py:144-174`). Checked: true; a key reaches
  only the orgs the account was in before the bind. Not fixed here:
  deleting user credentials, or refusing to bind accounts with a local
  password, is an owner decision. Recorded in the spec's risks and
  filed as #2297.
- R2 F2 (high, confirmed): SQLite ignores `FOR UPDATE`, so the row lock
  left the race open on the default database. Fixed: the row lock is
  replaced by one conditional `UPDATE` with a row count check (step 1),
  which holds on both databases; prototyped on SQLite on 2026-12-05
  (second subject refused, first subject kept). Race test in step 3.
- R2 F3 (medium, confirmed): a first sign-in with an unverified email
  creates the account, and the verified owner of that email is refused
  later. Not fixed here: requiring `email_verified` for new accounts
  can lock out a whole realm. It needs an identity provider that gives
  two subjects one email. Recorded in the spec's risks and in #2297.
- R2 F4 (medium, confirmed): the Postgres lock test could pass without
  proving a wait. Resolved by R2 F2: the lock and that test are gone;
  the race test in step 3 is deterministic.
- R2 F5 (medium, round 1 fix refuted): the red script accepted any
  exception and the wrapper hid the exit status. Fixed: the script
  accepts only `OIDCBindRefused`, and step 3 states the required exit
  status and last line for the base run and the fixed run.

Left unverified by the reviewer in both rounds: the baseline test counts
(19 and 6; run here on 34e19b4b) and what the deployed Keycloak realm
sends for `email_verified` (see Post-merge).

## Deviations

- Step 1: the email lookup and bind live in a new helper,
  `_bind_by_email`, which `jit_provision_user` calls; the statements and
  their order are the plan's. Inline, the function went over the strict
  ruff limits (PLR0915 56 > 50, PLR0912 14 > 12) and failed the per-file
  ratchet.
- Step 1: the update's result is `cast` to `CursorResult[Any]` before
  `rowcount` is read; `mypy --strict` rejects `Result.rowcount` and the
  ratchet counted it. The row count check is unchanged.
- Step 1: `oidc_routes.py` imports `OIDCBindRefused` with
  `from server.oidc.provisioning import OIDCBindRefused`, not on the
  relative import line. Each relative name counts as one TID252 finding
  and the ratchet allows no new one; the file already imports
  `server.oidc` this way.
- Step 1 (diff review r1 F1): the update also requires
  `User.email == userinfo["email"]`. Without it, an email change
  committed between the lookup and the update (SCIM can do this) still
  bound the account. The refusal is the existing "account already
  linked" one, so the 403 stays identical.
- Step 3 (diff review r1 F1): the race test is parametrised and renamed
  `test_concurrent_change_between_read_and_write_refuses_the_bind`; the
  second case renames the account between the read and the write.
- Rollback (diff review r1 F2): by file instead of by commit, see
  Rollback.
- Step 3: the tests use `local@example.com`, not TFactory's
  `local@example.test`. `LoginRequest.email` is an `EmailStr` and the
  validator rejects the reserved `.test` domain.
- Step 3: the seeded user gets a `name`. A successful `login` builds a
  `UserResponse`, whose `name` must be a string.
- Steps 1 and 3 follow-up: the refused-bind warning logs the first 12 hex
  characters of the subject's SHA-256 digest. The callback test also
  uses an email as the subject and checks that it is absent from the log.
- Rollback follow-up: keep `test_password_login_after_bind_is_401` with
  its direct setup of the post-bind state. After confirming the local
  password works, set `oidc_sub` to `SUB` and `password_hash` to `""`,
  then commit the row before asserting the next password login returns
  401. The restored provisioner sets the subject but leaves the
  password hash in place.

## Evidence

- 1 red: `PYTHONPATH="$d/apps/web-server" apps/backend/.venv/bin/python red.py`
  on an archive of `origin/dev` 34e19b4b: exit 1, last line
  `AssertionError: RED: unverified email bound to existing account`.
  The same script on the worktree after step 1: exit 0, `GREEN: refused`.
- 2 red: the step 2 `_verify_password` command before the edit: exit 1,
  `ValueError: Invalid salt`. After the edit: exit 0, `ok`.
- 3 red: the base run under `1 red`. Also, with the `or_(...)` predicate
  removed from the update, `test_oidc_email_bind.py` fails 3 tests,
  among them `test_concurrent_bind_cannot_overwrite_another_subject`;
  with it, 14 passed.
- diff review r1 F1 red: with the renamed-email case added and no email
  predicate in the update, `test_oidc_email_bind.py`: exit 1, 1 failed
  (`...refuses_the_bind[raced_values1]`), 14 passed. With the predicate:
  exit 0, 15 passed.

## Review triage

- codex-plan r1: 5 findings
- codex-plan r1 F1 [blocker] local refresh token survives the bind => fixed (plan step 2, spec item 4)
- codex-plan r1 F2 [blocker] concurrent callbacks overwrite a linked subject => fixed (plan step 1, spec item 1b)
- codex-plan r1 F3 refusal may carry a state-cookie Set-Cookie => fixed (plan step 3, spec verification)
- codex-plan r1 F4 red check could pass without failing a test => fixed (plan step 3)
- codex-plan r1 F5 full revert reintroduces the login 500 => fixed (plan rollback)
- codex-plan r2: 5 findings
- codex-plan r2 F1 [blocker] API keys owned by the account survive the bind => deferred: #2297
- codex-plan r2 F2 [blocker] SQLite ignores the row lock => fixed (plan step 1, conditional update)
- codex-plan r2 F3 unverified first sign-in reserves an email => deferred: #2297
- codex-plan r2 F4 Postgres lock test may not prove a wait => fixed (test removed with the lock; race test in plan step 3)
- codex-plan r2 F5 red script accepts any exception => fixed (plan step 3)
- codex-diff r1: 2 findings
- codex-diff r1 F1 [high] email change between lookup and update still binds => fixed (email predicate in the update, race test case)
- codex-diff r1 F2 rollback by commit conflicts at HEAD => fixed (plan rollback, by file)
- codex-diff r2: 2 findings
- codex-diff r2 F1 rollback leaves the test module importing removed names => fixed (plan rollback names the test edit)
- codex-diff r2 F2 auth tests can write `~/.aifactory/.token` and `.jwt_secret` => rejected: `server/config.py:445` builds `Settings()` when `server.config` is imported, so every web-server test that imports the app does this already; not introduced by this diff
