---
status: approved
issue: 2297
author: olafkfreund
---

# Intent: taking over an account by SSO ends the registrant's access

## Problem

#2261 binds an SSO sign-in to an existing account only on a verified email. It
clears the password and refuses the local refresh token. Two things remain, and
both are still true on `origin/dev` (c1d8c194):

1. What the account holds survives the bind. Whoever registered it keeps the
   account's API keys, the service keys they minted, and any access token until
   it expires. With such a token they can mint new keys. SSO sessions, email
   accounts and LLM endpoints stored on the account stay too.
2. A first SSO sign-in creates an account without `email_verified`. It then
   claims the address, and the real owner's later sign-in is refused.

A new test fails on the current code for both.

## Proposed outcome

- **O1.** After an SSO sign-in takes over a local password account, nothing the
  registrant holds still works: API keys, service keys, access and refresh
  tokens, SSO sessions, email accounts, LLM endpoints, open WebSockets and
  unfinished email connect flows. Projects, tasks and organisation credentials
  stay. Not covered: a shell or agent process already running on the server.
- **O2.** This happens once, also with two sign-ins at the same time. Later
  sign-ins change nothing.
- **O3.** The audit log records it with counts and no secret or name.
- **O4.** A new account is created only with a verified email, unless the
  operator states that the provider sends no such claim. Linked accounts keep
  signing in.

## Affected users and systems

Deployments with OIDC sign-in. Users who registered with a password and then
sign in by SSO. New users of a provider that does not verify email.

## Constraints

- SQLite and Postgres. No new dependency, table, service or migration.
- No call to an identity provider in tests.

## Open questions

None. Decided by the manager on the owner's pre-approval of 2026-12-23:

- The issue's three options for point 1 are settled as: revoke on bind.
- Point 2: require `email_verified` for new accounts, with one setting for
  providers that send no claim. Okta usually leaves the claim out of the ID
  token, so its operators need that setting too.
