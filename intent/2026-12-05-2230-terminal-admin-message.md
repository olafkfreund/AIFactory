---
status: approved
issue: 2230
author: olafkfreund
---

# Intent: Say why a terminal cannot be opened

## Problem

Opening a terminal in the portal needs the `admin` role on the project,
because a shell is admin-level access (#2182). A user who can see the
project but is not an admin gets `POST /api/terminals` → 403
`{"detail":"Forbidden"}`, and the terminal pane prints `Error: Forbidden`
once per terminal. Nothing tells the user which permission is missing or
that the refusal is deliberate, so it reads as a broken product. The owner
hit this on `aifactory-demo`: the account is only `member` of the `default`
org, whose owner is the service principal.

## Proposed outcome

A project member without the admin role who opens a terminal sees
`Error: Opening a terminal needs the admin role on this project` in the
terminal pane. Admins open terminals as before. Who may open a terminal
does not change.

## Affected users and systems

- Portal users with viewer or member role on a project.
- `apps/web-server` terminal routes; `apps/frontend-web` only displays the
  text the backend returns.

## Constraints

- Must not change any authorization decision, status code or audit record.
- Must not change the shared `Forbidden` detail in
  `apps/web-server/server/routes/project_authz.py`: every project route and
  its tests depend on it, and other teams edit authz in this wave.
- Must not reveal a project to someone who cannot see it: non-members keep
  getting 404.
- No live-cluster or data change in this PR.

## Open questions

- Data half of #2230 (owner decision, not in this PR): how the first human
  owner of the `default` org is bootstrapped when the only org owner is the
  service principal, for example an env-configured owner email. Until that
  is decided the owner still cannot open a terminal; they only see why.
