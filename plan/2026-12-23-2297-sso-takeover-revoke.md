---
status: approved
issue: 2297
spec: spec/2026-12-23-2297-sso-takeover-revoke.md
tiers:
  1: "heavy - authentication: revokes credentials and decides who gets an account"
  2: "heavy - authentication: which access tokens are accepted"
  3: "standard - chart passthrough of a security setting, and documentation"
reviewers:
  - agy  # plan review; security change, checked against the code before approval
  - agy  # diff review; provider other than the implementer
files:
  - plan/2026-12-23-2297-sso-takeover-revoke.md
  - apps/web-server/server/oidc/provisioning.py
  - apps/web-server/server/services/audit_service.py
  - apps/web-server/server/routes/oidc_routes.py
  - apps/web-server/server/routes/auth_routes.py
  - apps/web-server/server/routes/email.py
  - apps/web-server/server/websockets/terminal.py
  - apps/web-server/server/rmux/bridge.py
  - apps/web-server/server/auth.py
  - apps/web-server/tests/test_oidc_email_bind.py
  - apps/web-server/tests/test_oidc_provisioning_roles.py
  - apps/web-server/tests/test_scoped_service_tokens.py
  - tests/audit/test_access_review.py
  - tests/test_oidc_bind_revoke.py
  - charts/aifactory/templates/configmap.yaml
  - charts/aifactory/values.yaml
  - charts/aifactory/values.schema.json
  - docs/docs/concepts/saml-scim.md
  - docs/docs/environment-reference.md
  - CHANGELOG.md
dependencies: []
---

# Plan: taking over an account by SSO ends the registrant's access (#2297)

Approved decisions, decided by the manager on the owner's pre-approval of
2026-12-23:

- Revocation runs in the bind's transaction, only when this call filled an
  empty `oidc_sub` and the old hash starts with `$2`.
- API keys of the account, and ownerless keys it created, get
  `expires_at = now`. Never deleted, never re-enabled.
- `oidc_refresh_sessions`, `email_accounts` and `llm_endpoints` of the account
  are deleted. Git credentials (organisation-owned), memberships, projects,
  tasks, SAML links and audit rows stay.
- Audit `user.sso_bind` with counts only. No portal notice (the web app reads
  no server notifications).
- After the commit: run the revocation statements again, drop unfinished email
  connect flows, close the account's open sockets. Running shells and tasks are
  not stopped; a request still running can slip past. Both are documented.
- Access tokens carry `sso`; one without it is refused for an account with a
  subject, when OIDC is enabled.
- A new account needs `email_verified is True`.
  `APP_OIDC_REALM_OMITS_EMAIL_VERIFIED` also accepts a missing or null claim,
  never `false` or a string. Existing subject links are untouched.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 Nothing the registrant holds still works; content stays | `test_bind_revokes_what_the_registrant_could_use_once`, `test_access_token_from_before_the_bind_is_refused`, `test_what_the_registrant_started_before_the_commit_ends`, `test_a_closed_terminal_socket_writes_nothing_more` | pre-merge |
| O2 Once, also with two sign-ins at once | `test_two_sign_ins_at_once_revoke_once`, `test_a_failed_revoke_leaves_the_account_unbound`, the second sign-in in the first test | pre-merge |
| O3 Audit with counts only | audit assertion in `test_bind_revokes_what_the_registrant_could_use_once` | pre-merge |
| O4 New accounts need a verified email or the setting | `test_new_account_needs_a_verified_email` | pre-merge |

## Steps

Line numbers are of the base, c1d8c194. A tried patch of all steps and the new
test file exist outside the repository; the steps below are complete without
them.

1. Revoke on bind, and require a verified email for new accounts.
   - `server/oidc/provisioning.py`
     - `:7`, `:126`: docstrings say both rules.
     - `:28`, `:32`: import `UTC`, `datetime`, `and_`, `delete`, the models
       `ApiKey`, `EmailAccount`, `LLMEndpoint`, `OidcRefreshSession` and
       `ACTION_SSO_BIND`.
     - before `_get_or_create_default_org` (`:78`):
       `_realm_omits_email_verified()` reads the variable; `1`, `true`, `yes`.
     - before `_bind_by_email` (`:98`):
       `_stop_held_access(db, user_id) -> counts`. Four statements with
       `synchronize_session=False`: `update(ApiKey)` setting naive UTC
       `expires_at` where (`user_id` = id, or `user_id` null and `created_by` =
       id) and still live; `delete` of the three other tables.
       `_revoke_registrant_access` calls it, then
       `log_audit_event(action=ACTION_SSO_BIND, resource_type="user",
       details={"api_keys","sessions","email_accounts","llm_endpoints"})`.
     - `:110-121`: read `had_password = existing.password_hash.startswith("$2")`
       before the update; narrow the `or_(... is_(None), == sub)` to
       `User.oidc_sub.is_(None)`.
     - `:127-129`: `db.refresh(existing)` first. If `rowcount != 1`: return
       `existing` when its subject is `sub` and its email is the token's, else
       refuse. Then revoke if `had_password`.
     - `:163`, before creating a user: raise
       `OIDCBindRefused("email not verified")` unless `email_verified is True`,
       or it is `None` and the setting is on.
     - `_bind_by_email` returns `(user, revoked)`. After the last `db.commit()`
       of `jit_provision_user`, when revoked, `_end_in_flight_access`: call
       `_stop_held_access` again, commit,
       `routes.email.forget_pending_connects(user_id)`,
       `auth.close_sockets_from_before_bind(user_id)` (step 2). Imports inside
       the function.
   - `routes/email.py`, before `_cleanup_expired_states` (`:82`):
     `forget_pending_connects` pops the states of that `user_id`.
   - `services/audit_service.py:62`: `ACTION_SSO_BIND = "user.sso_bind"`.
   - `routes/oidc_routes.py:52`: `OIDC_BIND_REFUSED_DETAIL` = "This sign-in
     can't be used: its email address is not verified, or it belongs to an
     existing account that can't be linked. Sign in the way you did before, or
     ask an admin."
   - Tests: add `tests/test_oidc_bind_revoke.py` (all cases but the token and
     terminal ones).
     Delete `test_new_account_does_not_require_verified_email` from
     `test_oidc_email_bind.py`. Add `"email_verified": True` to the new-user
     claims in `test_oidc_provisioning_roles.py`,
     `test_scoped_service_tokens.py` and `tests/audit/test_access_review.py`.
   → verify: the new file and the four suites pass.
   Deps: none
   Traps: keep the conditional `update`; do not assign `existing.oidc_sub`.
   The new test sets its own `KMS_FERNET_KEY` and resets
   `server.crypto.kms._INSTANCE`, or encrypted columns fail to insert.
   `scripts/cq_ratchet.py` counts new files under `apps/web-server`, so the new
   test is under `tests/`.
   Skills: none
2. End access tokens and open sockets from before the bind.
   - `server/auth.py`, after `_try_decode_jwt` (`:213`): `async def
     predates_sso_bind(payload) -> bool`. False when `payload.get("sso")`, or
     OIDC is off (`oidc.client.is_oidc_enabled`, imported inside). Else read
     `User.oidc_sub` for `payload["sub"]` with `engine.async_session_factory()`
     and return `is not None`. Imports inside the function.
   - `:392` middleware: a decoded token that predates returns 401
     `{"error": "Session ended; sign in again"}`.
   - `:463` `verify_websocket_token` and `:508` `authenticate_websocket`: accept
     the JWT only when it does not predate.
   - `routes/auth_routes.py:22` import; `:110` add
     `"sso": user.oidc_sub is not None` to the access payload; `:160` skip a
     token that predates.
   - `server/auth.py`: `_bindable_sockets`, a `WeakKeyDictionary` of socket to
     user id, and `close_sockets_from_before_bind(user_id)` (close 4401,
     errors suppressed). `authenticate_websocket` adds a socket whose JWT has a
     `sub` and no `sso`, before `predates_sso_bind`, and one whose `acw_`
     principal has `api_key_id`.
   - `websockets/terminal.py` and `rmux/bridge.py` (`_writer_listener`): after
     `receive()`, stop when `websocket.application_state` is `DISCONNECTED`.
   - `/api/files/serve` needs no change: the middleware covers it.
   - Tests: `test_access_token_from_before_the_bind_is_refused`,
     `test_a_closed_terminal_socket_writes_nothing_more`. The bridge guard is
     the same two lines and has no test of its own.
   → verify: those tests, `tests/rmux/test_bridge.py`, `test_questions_api.py`, `test_ws_CrossOrg_authz.py`,
   `tests/test_file_containment.py`,
   `tests/test_legacy_token_shared_helper.py`.
   Deps: 1
   Traps: `_try_decode_jwt` stays synchronous (tests replace it).
   Skills: none
3. Chart and documentation.
   - `charts/aifactory/templates/configmap.yaml:22`: emit
     `APP_OIDC_REALM_OMITS_EMAIL_VERIFIED: "true"` only when
     `oidc.realmOmitsEmailVerified`, so the helm golden file does not change.
   - `values.yaml:319`: `realmOmitsEmailVerified: false` with a comment.
     `values.schema.json:170`: boolean property under `oidc`.
   - `docs/docs/concepts/saml-scim.md`, before "See also": section "OIDC
     sign-in: new and existing accounts" (provider table for `email_verified`,
     with Okta and Entra ID needing the setting and when it is safe, what stops
     and stays, limits (more than one replica included), accounts linked earlier are not revisited, check the
     personal organisation's members). This is the current SSO page; the OIDC
     guide is archived.
   - `docs/docs/environment-reference.md:485`: row for the variable.
   - `CHANGELOG.md`, Unreleased: `### Security` with two bullets.
   → verify: `helm template charts/aifactory --set oidc.enabled=true --set
   oidc.realmOmitsEmailVerified=true` shows the variable;
   `tests/helm/test_p4_helm.py` (golden file) and
   `tests/helm/test_saml_scim_toggle.py` pass; `ruff check` and
   `ruff format --check` on the changed Python files.
   Deps: 1, 2
   Traps: none
   Skills: none

## Post-merge

1. Before the deploy: check that the realm marks addresses verified, or new
   users are refused. For Okta, check whether the ID token carries
   `email_verified`, and set `oidc.realmOmitsEmailVerified` if not.

## Tests

Through `bin/t2.sh`, with `--asyncio-mode=auto`:

- root: `tests/test_oidc_bind_revoke.py tests/audit/test_access_review.py
  tests/test_file_containment.py tests/test_legacy_token_shared_helper.py
  tests/rmux/test_bridge.py tests/helm/test_p4_helm.py
  tests/helm/test_saml_scim_toggle.py`
- `apps/web-server`: `tests`
- `python3 security-lint/security_lint.py .`
- `ruff check` and `ruff format --check` on the changed Python files

## Rollback

Revert the commits. No schema or data migration. Expired keys and removed
connections stay so; users create them again.

## Deviations

- To stay within the lint limits, creating a new user moved to `_create_user` in
  `provisioning.py`, and `auth.py` tests the public prefixes and non-API paths in
  one condition. Behaviour is the same.
- The generated autonomy matrix changed too (line numbers only):
  files:
  - docs/docs/compliance/autonomy-matrix.md
  - docs/static/compliance/autonomy-matrix.json

- `tests/test_from_issue_agent.py` and `tests/test_spec_job_backend.py` each fail
  one test when run after the OIDC tests. Plain dev does the same; alone they pass.

## Evidence

- 1 red: `pytest tests/test_oidc_bind_revoke.py` on origin/dev → 10 failed, 3 passed
- 1: `pytest tests/test_oidc_bind_revoke.py` → 13 passed
- 2 red: `pytest tests/test_oidc_bind_revoke.py` on origin/dev → 10 failed, 3 passed
- 2: `pytest tests` in apps/web-server → 2593 passed, 1 skipped
- 3: `helm template x . --set oidc.enabled=true --set oidc.realmOmitsEmailVerified=true` on a chart copy without the litellm dependency → APP_OIDC_REALM_OMITS_EMAIL_VERIFIED: "true"; absent when off; a string value is refused by the schema
- O1: `pytest tests/test_oidc_bind_revoke.py` → 13 passed
- O2: `pytest tests/test_oidc_bind_revoke.py` → 13 passed
- O3: `pytest tests/test_oidc_bind_revoke.py tests/audit/test_access_review.py` → 19 passed
- O4: `pytest tests/test_oidc_bind_revoke.py` → 13 passed

## Review triage

- agy-plan r1: 1 finding
- agy-plan r1 F1 low spec/2026-12-23-2297-sso-takeover-revoke.md:62: The spec states "The chart runs one replica, so a registry in the process is enough", but charts/aifactory/values.yaml => fixed (8975e6fedf)
- agy-diff r1: 2 findings
- agy-diff r1 F1 low apps/web-server/server/oidc/provisioning.py:176-179: `_end_in_flight_access` runs the second `_stop_held_access` sweep before `forget_pending_connects(user_id)` and ` => fixed (f74d210213)
- agy-diff r1 F2 low apps/web-server/server/oidc/provisioning.py:362-363: During two concurrent first-time OIDC sign-ins for the same subject on a local account, the losing request return => rejected: the second of two first sign-ins at the same moment may have to sign in once more; waiting for the first would hold a request open
