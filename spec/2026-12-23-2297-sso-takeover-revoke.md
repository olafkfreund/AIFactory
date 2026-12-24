---
status: approved
issue: 2297
intent: intent/2026-12-23-2297-sso-takeover-revoke.md
---

# Spec: taking over an account by SSO ends the registrant's access

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23.

### When it runs

In `_bind_by_email` (`oidc/provisioning.py`), in the bind's transaction, when
both hold:

- this call's `UPDATE ... WHERE oidc_sub IS NULL` changed the row. That is true
  once per account. A concurrent sign-in of the same subject changes no row,
  sees its own subject, and signs in without revoking;
- the old password hash is bcrypt (`$2`). Only registration writes one. SCIM
  rows (`scim-provisioned`) were not registered by a stranger.

### Every table with something owned by a user

| Table | On bind | Why |
|---|---|---|
| `users` | password cleared (#2261) | the registrant knows it |
| `api_keys`, `user_id` = account | `expires_at = now` | the registrant holds the secret. No revoked state exists; an expired key is refused, the row stays, no route extends it |
| `api_keys`, ownerless, `created_by` = account | `expires_at = now` | a service key's secret went only to its minter |
| `oidc_refresh_sessions` | deleted | deleting the row is how logout revokes |
| `email_accounts` | deleted | personal credential; no revoked state |
| `llm_endpoints` | deleted | personal credential and URL chosen by the registrant |
| `git_credentials` | kept | organisation-owned (`org_id`); `created_by` is provenance. No personal git credential exists |
| `organizations.owner_id` | kept | organisation belongs to the account |
| `org_members`, `team_memberships` | kept | the account's access, now the email owner's |
| `projects`, `project_repositories`, `tasks` | kept | content, not credentials |
| `external_identities` | kept | written only by a SAML assertion from the IdP |
| `scim_group_members` | kept | written by the IdP |
| `audit_logs` | kept | evidence |

The other tables in `models.py` have no user column. CLI logins and portal
settings are files of the host, not of an account.

### Access tokens

`create_access_token` adds `sso: oidc_sub is not None`. A new
`auth.predates_sso_bind(payload)` refuses a token without it when the account
now has a subject. It is used by the HTTP middleware, both WebSocket checks
and `get_current_user`. `/api/files/serve` is behind the middleware, so it needs
no check of its own. The database is read only for tokens without the claim, and
only with OIDC enabled.

### What is already under way

`authenticate_websocket` remembers, in this process, each socket opened with a
token without `sso` or with an account's `acw_` key. After the bind commits:

- the revocation statements run a second time, for rows a request wrote while
  the bind was open;
- the account's unfinished email connect flows are dropped;
- its remembered sockets are closed with 4401. The terminal and agent console
  read loops also stop on a closed socket, so later input is not written.

The chart runs one replica by default, so a registry in the process covers it.

Limits, not covered:

- a shell or agent process the registrant started keeps running, and tasks keep
  running;
- a request still running at the second sweep can leave a row behind. An email
  callback that already took its state can still finish. Closing this needs the
  writing routes to lock the user row;
- if the second sweep fails, the bind stands and the sweep is not repeated;
- with more than one replica, a socket or an unfinished email connect on another
  replica is not reached. A socket opened with an `acw_` key ends at its own
  recheck; one opened with a login ends when it disconnects. The database part
  covers every replica.

### New accounts

Created only when `email_verified is True`.
`APP_OIDC_REALM_OMITS_EMAIL_VERIFIED=true` (chart
`oidc.realmOmitsEmailVerified`, default off) also accepts a missing or null
claim. `false` and `"true"` are always refused. Sign-in reads the ID token
only. Keycloak puts the claim there with the `email` scope. Okta usually does
not: its ID token from the code flow is a thin one, and the claim comes from
`/userinfo`. Microsoft Entra ID does not send it. Both need the setting, which
is safe only for a single-tenant provider whose addresses the operator
controls. This is from provider documentation, not tried against a live
provider.

The refusal reuses `OIDCBindRefused`. Its one message is reworded to fit both
cases, so the reply still does not say whether an account exists.

### Telling the person

One audit entry `user.sso_bind` with four counts. No portal notice: the server
has a notification list, but the web app does not read it.

## Alternatives rejected

- Delete API keys: loses the record.
- Never bind an account with a password: needs an admin linking flow that does
  not exist.
- A `sessions_valid_after` column: a migration, and still a read per request.
- Fetch `/userinfo` when the ID token has no claim (would cover Okta without
  the setting): a new call to the provider with its own subject check and
  failure paths. The approver may ask for it instead.
- Recheck each socket on a timer instead of a registry: four loops to change,
  and input is accepted until the next tick.
- Leave access tokens to expire (15 minutes): long enough to mint a new key,
  which the one-time revocation would then miss.

## Risks

- A legitimate local user loses keys and connections once, and must recreate
  them. Integrations using their service keys stop.
- SSO users' access tokens issued before the deploy are refused once. Refresh
  or sign-in gives a new one.
- A new user whose Keycloak address is unverified, or a new Entra ID or Okta
  user without the setting, is refused.

## Verification

- O1: `test_bind_revokes_what_the_registrant_could_use_once`,
  `test_access_token_from_before_the_bind_is_refused` (HTTP, both WebSocket
  checks, open JWT and key sockets),
  `test_what_the_registrant_started_before_the_commit_ends`,
  `test_a_closed_terminal_socket_writes_nothing_more`
- O2: the first test's second sign-in, `test_two_sign_ins_at_once_revoke_once`,
  and for the one transaction
  `test_a_failed_revoke_leaves_the_account_unbound`
- O3: the first test's audit assertion
- O4: `test_new_account_needs_a_verified_email`, `test_oidc_email_bind.py`
