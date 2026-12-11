---
status: approved
issue: 2230
intent: intent/2026-12-05-2230-terminal-admin-message.md
---

# Spec: Say why a terminal cannot be opened

## Design

Backend only, one file plus its test.

- `apps/web-server/server/routes/terminal.py`, `_authorize_project`
  (lines 181-192): add an optional keyword argument `denied: str | None =
  None`. When `require_project_role` raises an `HTTPException` with status
  403 and `denied` is set, raise `HTTPException(403, denied)` from it. Every
  other `HTTPException` (401, 404) is re-raised unchanged, and the generic
  `except Exception` branch keeps `Project authorization unavailable`.
- `create_terminal` passes the message at both of its calls (lines 245 and
  275): `Opening a terminal needs the admin role on this project`. Line 245
  covers a request with `projectId`; line 275 covers a request with only
  `cwd` or `projectPath`, which is what the portal sends
  (`apps/frontend-web/src/components/terminal/usePtyProcess.ts:88-94`).
- `require_project_role` raises 403 in exactly one place
  (`project_authz.py:187`, role below the minimum). A caller with no role on
  the project gets 404 before that line, so the new text is shown only to
  someone who can already see the project. It discloses nothing new.
- The denial is still audited inside `require_project_role`; the status code
  stays 403.
- Frontend: no change. `request()` in
  `apps/frontend-web/src/lib/api-client.ts:91-99` puts the response's string
  `detail` into `result.error`; `usePtyProcess.ts:103` passes it to
  `onError`; `Terminal.tsx:103-104` prints `Error: <detail>`.

## Alternatives rejected

- Change the detail in `project_authz.py:187`: shared by every project
  route and their tests, and other teams are editing that file in this wave.
- Map `Forbidden` to the message in the frontend: the frontend cannot tell a
  role denial from other 403s, and other API clients would still get the bare
  text.
- Disabled terminal button with the reason: the project role is not exposed
  to the frontend today; that is a larger change than this bug needs.
- Same message on `create_terminal_worktree` (line 529, also `admin`): it
  creates a worktree, not a terminal, so the text would be wrong. Left as is.
- Print the error once instead of once per terminal: each pane reports its
  own failed create; with a clear message the repetition is acceptable.

## Risks

- A client that matches on the exact string `Forbidden` for terminal create
  would stop matching. None found in `apps/frontend-web` or the tests; the
  status code is unchanged.
- The owner still cannot open a terminal until the org-role question in the
  intent is settled. This PR does not close that half of #2230.

## Verification

- `tests/test_terminal_ownership.py`: a project member without admin gets
  403 with the new detail for `cwd`, `projectId` and `projectPath` requests;
  an admin gets 201; a database failure still returns
  `Project authorization unavailable`; worktree create still returns
  `Forbidden`.
- `apps/backend/.venv/bin/pytest tests/test_terminal_ownership.py -q` passes.
