---
status: approved
issue: 2551
intent: intent/2026-12-27-2551-auto-fix-switch-on-server.md
---

# Spec: the server checks the Auto-Fix switch (#2551)

Decided by the manager on the owner's pre-approval of 2026-12-23.

## Design

The change of PFactory#1299 and TFactory#1955, in
`apps/web-server/server/services/auto_fix_service.py`:

- `_switched_on(project_id)` reads the saved `enabled` value each time it is
  called.
- `_run_round` lists issues only when it is on; else the list is empty.
- The start loop checks it before every start and stops when it is off.
- `waiting` becomes listed minus started minus failed, so issues left by a
  stopped round are counted. It is the same number as before otherwise.
- The git pull and the delegation tracker run as before. The tracker only
  follows tasks already handed over.
- One info log line when the switch is off at listing, and one when it stops a
  round. As in TFactory#1955.

## Alternatives rejected

- Check in the route: does not stop a running round.
- Reload the switch in the page: an old tab keeps its old code and state.
- Answer 4xx when off: the page's timer would log errors; an empty answer is
  enough.

## Risks

- A script that calls `check-new` on a project with the switch off now gets an
  empty answer. The changelog says so.
- The start in progress still finishes, with its delegation.
- A page loaded with Auto-Fix off does not poll (`useAutoFix.ts`), and only
  `check-new` runs the delegation tracker. Delegated tasks then keep their
  status until Auto-Fix is on again or `check-new` is called. This is not new
  with this change. A tracker trigger of its own would be a follow-up issue; the
  PR text says so.
- The one-issue start route does not check the switch: it is a manual action.

## Verification

Two tests in `tests/test_auto_fix_round_limit.py` (off starts none; switched
off during a round stops it), which fail on `dev`. The first also checks that the
git pull and the tracker still run. The fixture there now turns
Auto-Fix on. The other Auto-Fix and delegation tests stay green.
