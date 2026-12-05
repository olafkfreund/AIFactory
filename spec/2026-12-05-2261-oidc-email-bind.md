---
status: approved
issue: 2261
intent: intent/2026-12-05-2261-oidc-email-bind.md
---

# Spec: OIDC login binds to an existing account only on a verified email

## Design

Mirror TFactory PR #1705 (commit fb1438bd); the provisioning code has the
same shape. Three source files change. No schema change. Items 1b and
4 go beyond TFactory's fix; the plan review (Codex, 2026-12-05) found
the gaps they close, in two rounds.

1. `apps/web-server/server/oidc/provisioning.py`
   - Add `class OIDCBindRefused(Exception)`.
   - In `jit_provision_user`, after the lookup by `sub` misses and a user
     with the token's email exists:
     - raise `OIDCBindRefused("email not verified")` unless
       `userinfo.get("email_verified") is True`. The identity check is
       deliberate: the strings `"true"` and `"True"`, the integer `1`,
       `None` and a missing claim are all refused;
     - otherwise write `oidc_sub = sub` and `password_hash = ""` (the
       account is SSO-only from then on) with one conditional statement,
       see 1b;
     - raise `OIDCBindRefused("account already linked")` when that
       statement changes no row, which is the case when the account's
       `oidc_sub` is set and differs from the token's `sub`.
   - A refusal leaves the database unchanged and creates no user.
   - 1b. The write is
     `UPDATE users SET oidc_sub = :sub, password_hash = '' WHERE id = :id
     AND (oidc_sub IS NULL OR oidc_sub = :sub)`, and the bind counts
     only when it changed exactly one row. The check and the write are
     one statement, so of two callbacks for the same email with
     different subjects only the first can bind, on Postgres and on
     SQLite (the default database when `DATABASE_URL` is unset). A
     separate read followed by an ORM assignment would let the later
     write replace the earlier subject.
   - The bind log line no longer contains the email.
   - A token whose `sub` already matches a user is not affected: no
     `email_verified` check, no password change. A new email still
     creates a new user without needing `email_verified`.
   - Update the module and function docstrings to the new precedence.

2. `apps/web-server/server/routes/oidc_routes.py`, `oidc_callback` (the
   only production caller, line 220)
   - Catch `OIDCBindRefused` around `jit_provision_user(db, userinfo)`,
     log a warning with the `sub` and the reason (no email), and raise
     `HTTPException(403)` with the module constant
     `OIDC_BIND_REFUSED_DETAIL`. Both refusal reasons give the same
     response body. No refresh session, cookie or userinfo cache entry is
     created, because the exception is raised before that code.
   - Text of the constant, the same as TFactory's: "This email belongs to
     an existing account that can't be linked to this sign-in. Sign in
     the way you did before, or ask an admin."

3. `apps/web-server/server/routes/auth_routes.py`, `_verify_password`
   (line 41)
   - Return `False` when `bcrypt.checkpw` raises `ValueError`. With an
     empty or placeholder hash it raises `ValueError: Invalid salt`
     (checked with the repo's bcrypt), which today turns a password login
     into a 500. That already happens for JIT-created (`""`),
     SCIM-created (`"scim-provisioned"`) and system (`"disabled"`) users.
     This change adds bound accounts to that group: accounts whose
     password login worked the day before. The guard makes all of them
     return the normal 401 and keeps the failed-login audit event.

4. `apps/web-server/server/routes/auth_routes.py`, `refresh` (line 353)
   - Refuse the local refresh when the user has an `oidc_sub`:
     `if user is None or not user.is_active or user.oidc_sub:` with the
     existing 401. Registration and password login hand out a refresh
     token that is a plain signed JWT, valid for
     `JWT_REFRESH_TOKEN_EXPIRE_DAYS` and not stored anywhere. Without
     this check, an attacker who registered the victim's email keeps
     minting access tokens for the bound account after the password is
     cleared. SSO sessions refresh through `/api/auth/oidc/refresh`,
     which checks the stored session and the identity provider. Nothing
     in this repo calls `/api/auth/refresh` for an SSO user.

## Alternatives rejected

- **Revoke local tokens with a per-user token version or a "valid
  after" timestamp.** It would also end the attacker's access token at
  once, but it needs a new column and a check on every request. Refusing
  the local refresh for SSO accounts needs neither.
- **A row lock (`SELECT ... FOR UPDATE`) on the email lookup.** SQLite
  ignores it, and it is harder to test than the conditional update.
- **Delete the account's API keys and other stored credentials on
  bind.** A key made before the bind keeps working for the orgs the
  account was in. Deleting user data, or refusing to bind any account
  with a local password, is an owner decision: #2297.
- **Require `email_verified` for a new account too.** Users of a realm
  that does not send the claim could no longer sign in at all. #2297.

- **Move the OIDC binding to `external_identities`** (the issue's note).
  The OIDC path does not use `ExternalIdentity`; only `saml/routes.py`
  does. Migration `20260528_7a3e1c8f9b2d` only backfills
  `users.oidc_sub` into that table. Moving the lookup is a redesign with
  a migration, and it does not change the check this issue needs.
- **Treat a string `"true"` as verified.** A lenient parse is where this
  kind of bug comes back. Keycloak sends a JSON boolean.
- **Keep the local password after binding.** The password may have been
  set by whoever registered the email first, which is the attack.
- **Create a second user when the bind is refused.** `users.email` is
  unique, and two accounts for one email would confuse every later
  lookup.
- **Different messages per refusal reason.** They would tell a caller
  whether an account exists and whether it is already linked.
- **Leave the 500 on password login for a separate issue.** This change
  would turn working password logins into server errors, and a 500
  versus a 401 also shows which accounts are SSO-only.
- **Email verification for local registration.** Larger feature, needs
  mail delivery. Not needed to close this hole.

## Risks

- Not checked: whether the deployed Keycloak realm sends
  `email_verified=true` for every user (TFactory's intent says it does).
  If it does not, a user who registered locally gets a 403 at the first
  SSO sign-in after the release. The fix is on the Keycloak side (mark
  the email verified) or an admin sets `oidc_sub` for that user.
- A user whose account is bound loses the local password. Intended, but
  there is no password reset flow that restores one.
- An account already linked to another subject (for example after the
  realm was recreated and subjects changed) is refused until an admin
  clears or updates `users.oidc_sub`.
- Accounts bound before this fix keep whatever local password they had.
  This change does not clean them up. Their local refresh tokens stop
  working, because they have an `oidc_sub`.
- An access token issued before the bind stays valid until it expires
  (`JWT_ACCESS_TOKEN_EXPIRE_MINUTES`, 15 minutes by default). Accepted.
- A client outside this repo that sends an SSO user's refresh token to
  `/api/auth/refresh` instead of `/api/auth/oidc/refresh` gets a 401
  after this change. That path skipped the identity provider check, so
  the 401 is the correct answer.
- API keys, git credentials, email accounts and LLM endpoints stored on
  the account before the bind stay. If someone else registered the
  email, their API key keeps working for the account's personal org.
  Open, owner decision: #2297.
- A first SSO sign-in with an unverified email still creates an account
  for that email, and a later sign-in by another subject with the same
  email is refused. Needs an identity provider that gives two subjects
  the same email. Open: #2297.

## Verification

- New `apps/web-server/tests/test_oidc_email_bind.py`:
  - missing, `False`, `None`, `"true"`, `"True"` and `1` for
    `email_verified` are refused and the user row is unchanged;
  - an existing different `oidc_sub` is refused and the row is unchanged;
  - verified and no `oidc_sub`: bound, `password_hash == ""`;
  - same `sub`: normal login, no `email_verified` needed, password kept;
  - no email match: new user;
  - the callback returns 403 with `OIDC_BIND_REFUSED_DETAIL` for both
    reasons, with byte-identical bodies, no `access_token` or
    `refresh_token` cookie, no refresh session, no cache entry, and the
    email in no log record. In production the response may carry a
    `Set-Cookie` that clears the `aif_oidc_session` state cookie; that
    is Authlib's doing and is allowed;
  - a password login to a bound account returns 401 and writes the
    `bad_credentials` audit event;
  - a local refresh token issued before the bind is refused with 401
    after it; a local user without `oidc_sub` can still refresh.
  - race: a second subject binds the same account between this
    sign-in's read and its write; this sign-in is refused and the first
    subject stays.
- Existing callers still pass without fixture changes (none of them
  seeds a user that is found by email only):
  `apps/web-server/tests/test_oidc_provisioning_roles.py`,
  `apps/web-server/tests/test_scoped_service_tokens.py`,
  `apps/web-server/tests/test_oidc_silent.py`,
  `tests/audit/test_access_review.py`.
- `ruff check` and `ruff format --check` on the changed files.
