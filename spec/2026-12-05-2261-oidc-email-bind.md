---
status: approved
issue: 2261
intent: intent/2026-12-05-2261-oidc-email-bind.md
---

# Spec: OIDC login binds to an existing account only on a verified email

## Design

Mirror TFactory PR #1705 (commit fb1438bd); the provisioning code has the
same shape. Three source files change. No schema change.

1. `apps/web-server/server/oidc/provisioning.py`
   - Add `class OIDCBindRefused(Exception)`.
   - In `jit_provision_user`, after the lookup by `sub` misses and a user
     with the token's email exists:
     - raise `OIDCBindRefused("email not verified")` unless
       `userinfo.get("email_verified") is True`. The identity check is
       deliberate: the strings `"true"` and `"True"`, the integer `1`,
       `None` and a missing claim are all refused;
     - raise `OIDCBindRefused("account already linked")` when the
       account's `oidc_sub` is set and differs from the token's `sub`;
     - otherwise set `oidc_sub = sub` and `password_hash = ""`, so the
       account is SSO-only from then on.
   - The check runs before any write, so a refusal leaves the database
     unchanged and creates no user.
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

## Alternatives rejected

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
  This change does not clean them up.

## Verification

- New `apps/web-server/tests/test_oidc_email_bind.py`:
  - missing, `False`, `None`, `"true"`, `"True"` and `1` for
    `email_verified` are refused and the user row is unchanged;
  - an existing different `oidc_sub` is refused and the row is unchanged;
  - verified and no `oidc_sub`: bound, `password_hash == ""`;
  - same `sub`: normal login, no `email_verified` needed, password kept;
  - no email match: new user;
  - the callback returns 403 with `OIDC_BIND_REFUSED_DETAIL` for both
    reasons, with byte-identical bodies, no `set-cookie`, no refresh
    session, no cache entry, and the email in no log record;
  - `_verify_password("x", "")` returns `False`.
- Existing callers still pass without fixture changes (none of them
  seeds a user that is found by email only):
  `apps/web-server/tests/test_oidc_provisioning_roles.py`,
  `apps/web-server/tests/test_scoped_service_tokens.py`,
  `apps/web-server/tests/test_oidc_silent.py`,
  `tests/audit/test_access_review.py`.
- `ruff check` and `ruff format --check` on the changed files.
