---
status: approved
issue: 2261
author: olafkfreund
---

# Intent: OIDC login binds to an existing account only on a verified email

## Problem

When someone signs in through OIDC and no user has that token's `sub`,
`jit_provision_user` (`apps/web-server/server/oidc/provisioning.py:119-126`)
links the sign-in to any existing user with the same email. It does not
check the `email_verified` claim, and it overwrites an `oidc_sub` that is
already set.

Local registration does not verify email addresses. So:

- An attacker registers a local account with a victim's email and a
  password of their choice. When the victim later signs in through SSO,
  the victim is bound to the attacker's account, and the attacker still
  holds a working password for it.
- With an identity provider that lets a user set an unverified email, an
  attacker signs in through SSO with a victim's email and takes over the
  victim's existing account, including one already linked to another
  subject.

TFactory had the same bug (TFactory#1704, fixed in TFactory PR #1705).
PFactory#1157 tracks it for PFactory.

## Proposed outcome

- An SSO sign-in is linked to an existing account by email only when the
  token says `email_verified` is exactly `true`, and the account has no
  `oidc_sub` or the same one.
- Linking removes the account's local password, so nobody who set that
  password before the link can use it afterwards.
- Any other email match is refused with HTTP 403 and one fixed message.
  The account is unchanged, no user or session is created, and the
  response does not say why.
- A password login to an account without a usable local password returns
  the normal 401, not a server error.
- Sign-in by a known `sub` and first sign-in with a new email work as
  before.

## Affected users and systems

- AIFactory web server: `server/oidc/provisioning.py`,
  `server/routes/oidc_routes.py` (`oidc_callback`),
  `server/routes/auth_routes.py` (`_verify_password`).
- Users who registered locally and later use SSO: they lose the local
  password at the first SSO sign-in, and get a 403 if the identity
  provider does not mark their email as verified.
- Operators of the Keycloak realm: the realm must send
  `email_verified=true` for such users.

## Constraints

- No schema change and no migration.
- The refusal must not reveal the reason, the email or the subject to
  the caller, and the email must not be written to the log.
- Keep the binding on `users.oidc_sub`. The SAML and SCIM paths are not
  part of this issue.
- Smallest change: mirror TFactory PR #1705 where the code is the same.

## Open questions

None.
