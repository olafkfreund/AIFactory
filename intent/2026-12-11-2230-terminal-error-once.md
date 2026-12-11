---
status: approved
issue: 2230
author: olafkfreund
---

# Intent: a refused terminal reports its error once, not on every re-render

## Problem

#2298 made the server say "Opening a terminal needs the admin role on this project" instead of a bare `Forbidden`. The portal still prints the error over and over. In `usePtyProcess` (`apps/frontend-web/src/components/terminal/usePtyProcess.ts`) the create effect is guarded only by "creating" and "created" refs. After a refused create both are false again, so the effect runs again whenever any dependency changes, and `onError` is a new inline function on every render of `Terminal.tsx`. Each re-render (and each resize) posts `POST /api/terminals` again and prints another `Error: ...` line.

## Proposed outcome

- **O1.** After a refused or failed create (or restore), the terminal makes no further create request and prints the error once, until its terminal id, working directory or project changes.
- **O2.** A successful create, restore and the controlled re-create on a working-directory change behave as today.

## Affected users and systems

AIFactory portal terminal grid (users without the project admin role, or any failing create).

## Constraints

Frontend only; no new dependency; no change to the server or the shared factory-ui files.

## Open questions

None. Disabling the "New terminal" button for non-admins needs the project role in the frontend, which it does not have today; out of scope.
