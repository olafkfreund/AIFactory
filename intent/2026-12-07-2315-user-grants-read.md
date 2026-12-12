---
status: approved
issue: 2315
author: olafkfreund
---

# Intent: service read of one user's project roles in a tenant

## Problem

CFactory#575 adds project and team authorization inside a CFactory tenant.
The owner decided (2026-12-07) that AIFactory stays the only source of team
and project grants, and that CFactory asks it per request with a short
cache. CFactory knows a person only by the email in a verified OIDC ID
token. AIFactory has no way for a service to ask "which projects may this
user see, with which role" — the registry read from #2194 lists projects,
not grants.

## Proposed outcome

A service holding a scoped AIFactory service key can ask for one user's
project roles inside the key's org and tenant, and whether the user is an
org admin. Nothing else becomes reachable with that key, and every other
caller gets the same 404 as an unknown org.

## Affected users and systems

AIFactory web-server (organizations routes, auth middleware, service-key
scopes, audit). CFactory as the first caller (CFactory#575).

## Constraints

- Same rules as the #2194 registry read: ownerless service key, org from
  the path must equal the key's org, tenant from the key never a header,
  identical 404, audit every call, least privilege proved by the route sweep.
- The user's email must not appear in URLs or access logs.
- No change to how users, teams or roles are stored.

## Open questions

None: settled by the CFactory#575 owner decisions (pre-approved bulk run,
2026-12-07).
