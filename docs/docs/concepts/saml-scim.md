---
title: SAML 2.0 SSO + SCIM 2.0 provisioning
sidebar_position: 13
---

# SAML 2.0 SSO + SCIM 2.0 provisioning (Epic #35 #41)

> *Web SSO for ADFS-era IdPs alongside automated user lifecycle from your HR-of-record. Ship into regulated banks whose identity team mandates SAML + SCIM instead of OIDC.*

## When you need this

You want the SAML + SCIM stack when **any** of these apply:

- Your prospect's identity team mandates **SAML 2.0 Web SSO** — typical for regulated banks, ADFS-era enterprises, EU public-sector tenders.
- Your prospect's HR-of-record (Workday / SuccessFactors / BambooHR) syncs into the IdP and the IdP needs to push joiners / leavers / role changes to AIFactory automatically.
- A compliance team needs cryptographic evidence that **HR offboard within 1 hour → AIFactory account disabled within 1 hour** without a human in the loop.

You **don't** need it for:

- Okta / Auth0 / Google / GitHub deployments — the existing OIDC stack covers these.
- Single-tenant / small-team deployments where a human adds accounts.
- Laptop installs / dev sessions.

## What's in scope (and what's not)

| Aspect | Status |
|--------|-------------|
| SAML 2.0 Web SSO (SP-init + IdP-init) | Supported |
| `python3-saml` (OneLogin) wrapper with hard-coded XSW / strict defences | Supported |
| SP signing cert + optional encrypted-assertion decryption | Supported |
| IdP federation-metadata refresh (4-hour periodic, 48-hour stale-warn) | Supported |
| SCIM 2.0 full CRUD on Users + Groups (POST / GET / PATCH / PUT / DELETE) | Supported |
| SCIM soft-delete + 404-on-GET (Azure AD sync compat) | Supported |
| SCIM filter subset: `eq` on `userName` / `externalId` / `active` | Supported |
| Per-assertion-TTL replay defence (not blanket 5-min LRU) | Supported |
| HMAC-signed RelayState (SP-init CSRF defence) | Supported |
| Cross-IdP collision guard (OIDC ↔ SAML auto-link rejection) | Supported |
| Login-page IdP discovery dropdown | Supported |
| SAML Single Logout (SLO) | Supported, opt-in (`saml.slo.enabled=true`, #209) |
| Per-tenant SAML IdP routing | Not yet (ships with #36 tenant isolation) |
| Just-in-time provisioning via SAML alone (no SCIM) | No (decision #4 — SCIM provisions first) |
| OAuth client-credentials grant for SCIM | No (decision #3 — static Bearer) |
| FedRAMP / FIPS-mode crypto enforcement | No (operator picks PEM; we don't enforce FIPS) |

## How it fits together

```mermaid
sequenceDiagram
    participant U as User browser
    participant A as AIFactory
    participant I as IdP (Okta/Azure/Keycloak)
    participant H as HR-of-record
    participant S as IdP SCIM connector

    Note over H,S: Lifecycle: HR drives IdP via push API
    H->>I: Hire / role change / leave
    I->>S: Computed delta
    S->>A: POST/PATCH/DELETE /api/scim/v2/Users (Bearer)
    A-->>S: 201 / 200 / 204 (per RFC 7644)

    Note over U,A: Web SSO at login
    U->>A: GET /login
    A-->>U: dropdown of configured IdPs
    U->>A: click "Corp SSO (SAML)"
    A->>A: mint HMAC RelayState
    A-->>U: 302 → IdP SSO URL + AuthnRequest
    U->>I: GET /sso?SAMLRequest=...
    I-->>U: 200 (IdP login + MFA)
    U->>A: POST /api/auth/saml/acs (SAMLResponse + RelayState)
    A->>A: validate signature + replay + cross-IdP guard
    A-->>U: 302 → return_to + access_token cookie
```

## Helm values reference

```yaml
saml:
  enabled: true
  spEntityId: "https://aifactory.example.com/saml"
  acsUrl: "https://aifactory.example.com/api/auth/saml/acs"
  idpMetadataUrl: "https://idp.example.com/saml/metadata"
  # ─── OR, for air-gapped envs ───
  # idpMetadataSecretName: "aifactory-saml-idp"
  idpName: "corp-sso"
  idpDisplayName: "Corp SSO (SAML)"
  spCertSecretName: "aifactory-saml-sp"   # optional unless requireEncryptedAssertion
  requireEncryptedAssertion: false
  idpInitDefaultReturnTo: "https://aifactory.example.com/"

scim:
  enabled: true
  tokenSecretName: "aifactory-scim"       # Secret with key SCIM_BEARER_TOKEN
```

The `helm install` step validates four constraints up front so you never have a pod that crashloops on misconfiguration:

| Validator | What it catches |
|-----------|-----------------|
| `saml.enabled=true` requires `spEntityId` + `acsUrl` | Forgetting the SP identity. |
| `saml.enabled=true` requires exactly ONE of `idpMetadataUrl` / `idpMetadataSecretName` | Either no metadata source, or both (ambiguous). |
| `saml.requireEncryptedAssertion=true` requires `saml.enabled=true` | Encryption requirement without SAML being on is a typo. |
| `saml.requireEncryptedAssertion=true` requires `spCertSecretName` | Can't decrypt without the SP private key. |
| `scim.enabled=true` requires `scim.tokenSecretName` | SCIM exposed without auth = bad day. |

## IdP preset recipes

### Okta

1. In the Okta admin console, **Applications → Add Application → SAML 2.0**. Set:
   - Single sign on URL: `https://aifactory.example.com/api/auth/saml/acs`
   - Audience URI (SP Entity ID): `https://aifactory.example.com/saml`
   - Name ID format: `EmailAddress`
   - Application username: `Email`
2. **Applications → AIFactory → Provisioning → Configure API integration → Enable**. SCIM 2.0 base URL: `https://aifactory.example.com/api/scim/v2`. Authentication mode: `HTTP Header`. Header value: `Bearer <SCIM_BEARER_TOKEN>`.
3. Download the IdP metadata URL from Okta's app sign-on tab.

```yaml
saml:
  enabled: true
  spEntityId: "https://aifactory.example.com/saml"
  acsUrl: "https://aifactory.example.com/api/auth/saml/acs"
  idpMetadataUrl: "https://yourorg.okta.com/app/<app-id>/sso/saml/metadata"
  idpName: "okta"
  idpDisplayName: "Okta"
scim:
  enabled: true
  tokenSecretName: "aifactory-scim"
```

Vendor docs: [Okta SAML setup](https://developer.okta.com/docs/concepts/saml/) · [Okta SCIM provisioning](https://developer.okta.com/docs/guides/scim-provisioning-integration-overview/main/).

### Azure AD (Microsoft Entra ID)

1. **Enterprise applications → New application → Create your own application → Non-gallery**.
2. **Single sign-on → SAML**:
   - Identifier (Entity ID): `https://aifactory.example.com/saml`
   - Reply URL (ACS URL): `https://aifactory.example.com/api/auth/saml/acs`
   - User Identifier (NameID): `user.mail`
3. Download the **App Federation Metadata URL** from the SAML signing certificate panel.
4. **Provisioning → Automatic**. Tenant URL: `https://aifactory.example.com/api/scim/v2`. Secret Token: `<SCIM_BEARER_TOKEN>`.

```yaml
saml:
  enabled: true
  spEntityId: "https://aifactory.example.com/saml"
  acsUrl: "https://aifactory.example.com/api/auth/saml/acs"
  idpMetadataUrl: "https://login.microsoftonline.com/<tenant-id>/federationmetadata/2007-06/federationmetadata.xml?appid=<app-id>"
  idpName: "azure-ad"
  idpDisplayName: "Microsoft Entra ID"
scim:
  enabled: true
  tokenSecretName: "aifactory-scim"
```

Vendor docs: [Entra ID SAML tutorial](https://learn.microsoft.com/en-us/entra/identity-platform/single-sign-on-saml-protocol) · [Entra ID SCIM provisioning](https://learn.microsoft.com/en-us/entra/identity/app-provisioning/use-scim-to-provision-users-and-groups).

### Keycloak

1. **Realm Settings → Clients → Create client**. Client type: `SAML`. Client ID: `https://aifactory.example.com/saml`.
2. **Settings**:
   - Valid redirect URIs: `https://aifactory.example.com/api/auth/saml/acs`
   - Master SAML Processing URL: `https://aifactory.example.com/api/auth/saml/acs`
   - Name ID Format: `email`
   - Sign Assertions: `On` (must match our `wantAssertionsSigned=True`)
3. **Realm Settings → SAML 2.0 Identity Provider Metadata**: this URL is what AIFactory's `idpMetadataUrl` points at.
4. Keycloak does not ship a SCIM connector out of the box. Use a third-party Keycloak extension (e.g. `keycloak-scim`) or write user-sync via the Keycloak admin REST API into AIFactory's `/api/scim/v2`.

```yaml
saml:
  enabled: true
  spEntityId: "https://aifactory.example.com/saml"
  acsUrl: "https://aifactory.example.com/api/auth/saml/acs"
  idpMetadataUrl: "https://keycloak.example.com/realms/corp/protocol/saml/descriptor"
  idpName: "keycloak"
  idpDisplayName: "Corp Keycloak"
```

> Keycloak emits IdP-init flows without the `InResponseTo` attribute on the `<Response>`. Our SDK wrapper accepts this case (treats as IdP-init and lands on `idpInitDefaultReturnTo`) — see the test matrix.

Vendor docs: [Keycloak SAML server docs](https://www.keycloak.org/docs/latest/server_admin/index.html#_saml).

## Failure-safe contract

Same as the OTel stack (#42) and the audit anchor (#43): every SAML / SCIM code path wraps in `try/except`. A broken IdP **does not** crash the portal:

- IdP metadata fetch fails on startup → pod boots; the next login attempt logs a clear "SAML enabled but metadata not loaded" error and returns 503. Existing OIDC users keep logging in.
- IdP metadata stale > 48 hours → WARNING on every login attempt (operators wire to their alerting) but the cached metadata keeps serving logins until it actually expires.
- Malformed SCIM request → typed RFC 7644 §3.12 SCIM error response, not a generic 500.
- Replay attack (same assertion submitted twice within its `NotOnOrAfter` window) → 400 with a generic rejection message; replay-cache eviction is per-assertion-TTL, not a blanket 5-minute LRU (which would let an Azure AD assertion be replayed after 5 minutes for the rest of its 60–120 minute life).

## Operator runbooks

### SP cert rotation

The SP signing cert is what the IdP uses to verify our `AuthnRequest` signatures (and what we use to decrypt assertions when `requireEncryptedAssertion=true`). Rotation has a small overlap window so the IdP keeps trusting us while it ingests the new metadata:

1. Generate new keypair: `openssl req -x509 -newkey rsa:2048 -keyout new-key.pem -out new-cert.pem -days 365 -nodes -subj "/CN=aifactory.example.com"`.
2. Add to the Secret as a rotation overlap:
   ```bash
   kubectl get secret aifactory-saml-sp -o json | jq \
     --rawfile new_cert new-cert.pem \
     --rawfile new_key new-key.pem \
     --rawfile prev_cert <(kubectl get secret aifactory-saml-sp -o jsonpath='{.data.cert\.pem}' | base64 -d) \
     '.data["cert.pem"] = ($new_cert | @base64) | .data["key.pem"] = ($new_key | @base64) | .data["cert.pem.previous"] = ($prev_cert | @base64)' \
     | kubectl apply -f -
   ```
3. `kubectl rollout restart deployment/aifactory` — pod picks up new key for signing, old cert stays in `x509certMulti` for decryption.
4. Fetch updated SP metadata from `/api/auth/saml/metadata`, upload to the IdP, wait for IdP-side propagation (Okta ≈ 5 min, Azure AD ≈ 15 min).
5. Drop `cert.pem.previous` from the Secret + `rollout restart` again.

### IdP metadata refresh cadence

| Source | Refresh behaviour |
|--------|-------------------|
| `idpMetadataUrl` | Background task refreshes every **4 hours** with exponential backoff on failure (1 min → 2 min → 4 min → ... → 1 hour cap). |
| `idpMetadataSecretName` | No automatic refresh — rotate by recreating the Secret + pod restart. |

If the cached metadata exceeds **48 hours** without a successful refresh, the next login attempt logs a `WARNING` (operators wire to their alerting). Logins still succeed against the cached metadata until it actually expires at the IdP.

### SCIM token rotation

```bash
NEW_TOKEN=$(openssl rand -base64 48 | tr -d '\n=' | head -c 48)
kubectl create secret generic aifactory-scim \
  --from-literal=SCIM_BEARER_TOKEN="$NEW_TOKEN" \
  --dry-run=client -o yaml | kubectl apply -f -
kubectl rollout restart deployment/aifactory
# Paste $NEW_TOKEN into the IdP's SCIM connector config.
```

The token is read once at startup; the constant-time compare protects against a timing oracle. The `maxSurge: 1` rolling-update setting gives zero-downtime rotation (the new pod starts and reads the new token; the old pod stays up serving the old token until the new pod is ready, then drains).

### Logout

> **Update:** SAML Single Logout (SLO) is now supported and opt-in via `saml.slo.enabled=true`. The default behaviour (local logout only) is unchanged for backward compatibility. See below for both modes.

#### Default behaviour — local logout (backward compatible)

When `saml.slo.enabled: false` (the default), "Sign out" clears the AIFactory session cookie and redirects to the login page. No SAML `LogoutRequest` is issued to the IdP. This is the behaviour from before SLO existed.

For contexts where SLO is not required, configure short access-token TTLs (default 15 min) and rely on the IdP's session-kill admin console for force-logout scenarios.

#### SLO — SAML Single Logout (opt-in)

When `saml.slo.enabled: true`, AIFactory supports full SAML 2.0 SLO:

**SP-initiated flow** (user clicks "Sign out" in AIFactory):

1. AIFactory builds a signed `LogoutRequest` and redirects the browser to the IdP's SLO URL.
2. The IdP propagates logout to other SPs that share the same session (cross-SP propagation is the IdP's responsibility).
3. The IdP redirects the browser back to AIFactory's Single Logout Service (`POST /api/auth/saml/sls`) with a `SAMLResponse`.
4. AIFactory validates the response, clears the session cookies, and redirects to the login page.

**IdP-initiated flow** (IdP pushes a `LogoutRequest`, e.g. admin console force-logout):

1. The IdP POSTs a signed `LogoutRequest` to `POST /api/auth/saml/sls`.
2. AIFactory validates the signature, audience, and replay cache.
3. AIFactory clears the session cookies and returns a signed `LogoutResponse` to the IdP.
4. If the SP has no live session for the NameID (session already expired), AIFactory returns a `LogoutResponse` with `NoSession` status — **not a 4xx** — so the IdP can continue propagating to other SPs.

**IdP compatibility:**
- Azure AD: full SLO support over HTTP-POST binding.
- ADFS 3.0+: full SLO support; set `saml.slo.idpSloUrl` if the metadata URL differs.
- Okta: full SLO support.
- Keycloak: full SLO support.
- Legacy ADFS 2.0 / old Shibboleth: may not support HTTP-POST SLO binding; these fall back to local-only logout even when `saml.slo.enabled=true` (the routes return 503 with a diagnostic message).

**Helm setup:**

```yaml
saml:
  enabled: true
  # ... existing saml config ...
  slo:
    enabled: true             # opt-in
    idpSloUrl: ""             # leave empty to derive from IdP metadata
                              # set explicitly for ADFS overrides
```

After enabling, re-upload the SP metadata from `GET /api/auth/saml/metadata` at the IdP — the XML now includes a `<SingleLogoutService>` element.

**Session-kill scope:** SLO kills the current browser session only (the access + refresh token cookies). Other open tabs or sessions for the same user are not affected. Operators requiring full-user revocation (e.g. incident response) use the IdP's admin revoke-all console or the AIFactory admin API.

**Binding:** HTTP-POST only. HTTP-Redirect binding is not supported (see design doc `docs/plans/2026-05-29-saml-slo-design.md` decision D-3 for rationale).

## SCIM specifics (RFC 7644 deviations + caveats)

### Filter grammar subset

We support a deliberately minimal subset of [RFC 7644 §3.4.2](https://www.rfc-editor.org/rfc/rfc7644#section-3.4.2):

- Attributes: `userName`, `externalId`, `active`
- Operators: `eq` only
- No bracket grouping, no `and` / `or`

Examples that work:
```
?filter=userName eq "alice@corp.com"
?filter=externalId eq "okta-12345"
?filter=active eq false
```

Examples that return `400 {scimType: "invalidFilter"}`:
```
?filter=userName co "alice"           # operator not supported
?filter=userName eq "x" and active eq true   # boolean not supported
?filter=(active eq true)              # grouping not supported
```

This covers 100% of what Okta + Azure AD send during user-sync. Other IdPs that issue richer filters fall back to client-side filtering on a paged list.

### Soft-delete + 404-on-GET

`DELETE /scim/v2/Users/{id}` sets `active=false` and preserves the row for audit-log integrity. Subsequent `GET /scim/v2/Users/{id}` returns `404` — Azure AD re-GETs after DELETE and treats a 200 as "user is still here, retry deprovisioning forever". The row is reachable only via the admin tooling, not via SCIM.

### Multi-valued PATCH semantics

`op: add` on a multi-valued attribute (e.g. Group `members`) **appends** to the existing array. Implementing it as replace is the most common SCIM bug; Azure AD relies on the append semantics for Group member sync. The PATCH applier in `apps/web-server/server/scim/filters.py` has dedicated array handling.

### Identity-key constraint

```
scim.userName == saml.NameID == users.email
```

SCIM's `userName` and SAML's `NameID` **must** both be the user's email. The provisioning layer enforces this on `POST /scim/v2/Users`: if `userName != emails[0].value`, the response is `400 {scimType: "invalidValue"}`. Decoupled `userName` (e.g. `alice.smith` for `userName`, `alice@corp.com` for `email`) is not supported yet.

### Cross-IdP collision guard

If a User row already has an OIDC identity (`external_identities.kind = 'oidc:github'`), the first SAML login for that email returns `409` with:

> Cross-IdP linkage requires admin confirmation. Contact your AIFactory administrator to link this identity.

This closes the hijack-via-unverified-email attack: an attacker who controls a GitHub account that doesn't verify corporate email could otherwise link via OIDC, then have a corp SAML IdP silently re-bind the same User row. The safe-default block is in place; there is no admin UI yet for the legitimate link-multiple-IdPs case (the admin runbook is to verify the human identity and update `external_identities` in the DB).

## Trust scope (what this defends + what it doesn't)

| Threat | Defended? |
|--------|-----------|
| Unsigned `<Assertion>` (signed-Response-only IdP) | Defended — `wantAssertionsSigned=True` rejects |
| XML Signature Wrapping (XSW) | Defended — `strict=True` hard-coded, never operator-configurable |
| Replay of captured assertion within its `NotOnOrAfter` window | Defended — per-assertion-TTL replay cache |
| SP-init CSRF (attacker triggers `/saml/login` then steals the assertion) | Defended — HMAC-signed RelayState |
| Open-redirect via IdP-init `return_to` | Defended — validator enforces scheme + host match `spEntityId` |
| Cross-IdP email hijack (OIDC-linked GitHub account + corp SAML email) | Defended — cross-IdP collision guard → 409 |
| Stolen SCIM Bearer token | Not defended — rotate the token + restart pod. Out of scope: per-request signing. |
| IdP admin who can mint assertions | Not defended — out of scope by definition; IdP is the trust root |
| DB admin who can edit `users.email` to claim someone else's account | Not defended — out of scope; separate concern; see audit-anchor for tamper detection |

## OIDC sign-in: new and existing accounts

An account already linked by its OIDC subject signs in as before.

**A new account** is created only when the provider sends `email_verified: true`.

| Provider | Sends `email_verified` | What to do |
|---|---|---|
| Keycloak | Yes (`email` scope). `false` until the address is verified. | Turn on email verification, or *Trust email* on a brokered provider. |
| Okta | Usually not in the ID token, which is all AIFactory reads at sign-in (Okta returns it from `/userinfo`). | Set `oidc.realmOmitsEmailVerified: true`, or check that your authorization server puts the claim in the ID token. |
| Microsoft Entra ID | No | Set `oidc.realmOmitsEmailVerified: true` (`APP_OIDC_REALM_OMITS_EMAIL_VERIFIED`). It accepts a **missing** claim only; `false` is still refused. |

Turn the setting on only for a single-tenant provider whose email addresses you
control: with it, whatever address the provider sends claims a new account. It
never links an existing local account; without the claim those stay refused.

**An existing account with the same email** is linked only when the claim is `true`; the setting above does not change that. If the account has a local password, linking it also, once:

| Stops | Stays |
|---|---|
| The password and local refresh tokens | Projects and tasks |
| Access tokens issued before the link | Organisation and team memberships |
| API keys of the account, and service keys it created (expired, never re-enabled) | Organisation git credentials and settings |
| SSO refresh sessions, connected email accounts, LLM endpoints (removed) | SAML links, audit log |
| Open WebSockets and unfinished email connect flows | Terminal processes and tasks already running |

The audit log records `user.sso_bind` with the counts. Create new keys and reconnect afterwards. Accounts linked before this behaviour existed are not revisited: review their keys by hand. Also review the members of the organisation the account created at registration.

Limits: a shell or agent process the earlier holder started keeps running, so
close the account's terminals and check its tasks. A request that is still being
served while the link happens can, in rare timing, leave one new key behind. With
more than one replica, open connections on the other replicas are not closed: one
opened with a key ends at its next check, one opened with a login when it
disconnects.

## See also

- [OIDC SSO](https://github.com/olafkfreund/AIFactory/blob/main/docs-archive/2026-05-26/guides/operations/oidc-setup.md) — primary SSO for Okta / Auth0 / Google / GitHub (Epic #35 P3).
- [Signed audit-chain anchor](./audit-anchor.md) — daily HMAC-signed audit log integrity (Epic #35 #43).
- [Distributed tracing](./observability-tracing.md) — OpenTelemetry (Epic #35 #42).
- [Multi-replica deployment](./multi-replica.md) — Redis fan-out (Epic #35 #40).
- [GitHub issue #41](https://github.com/olafkfreund/AIFactory/issues/41) — original epic.
- Design doc in-repo: `docs/plans/2026-05-28-saml-scim-design.md`.
