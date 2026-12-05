---
status: approved
issue: 3873
author: olafkfreund
---

# Intent: one task-list request and no settings write on a page view

Tracks olafkfreund/Factory#3873 (UI test findings, umbrella). This covers the two AIFactory
findings in its 2026-11-23 follow-up comment that no other open issue owns.

## Problem

Opening a project page in the AIFactory web app does two things nobody asked for:

1. **Task-list burst.** The browser sends about 9 `GET /api/projects/{id}/tasks` in 2 seconds.
   Several parts of the app each ask for the task list, and every ask becomes its own request,
   even while an identical one is still in flight.
2. **Settings write.** Just viewing a page (seen on `/p/<slug>/agent-tools`) sends
   `PUT /api/settings`. A page view should only read. The write also rewrites `settings.json`
   and the mirrored `~/.aifactory/config.json` on the server each time.

## Proposed outcome

- Loading a project page sends one task-list request. A burst of asks for the same project
  while one request is in flight sends at most one more, so nobody gets an answer older than
  their ask.
- Moving between views of the same project does not reload the task list.
- Loading any page for a user who already finished onboarding sends no `PUT /api/settings`.
- Onboarding still works: a new user sees the wizard, and a user with the CLI and a token is
  marked as onboarded once.

## Affected users and systems

- Everyone using the AIFactory web portal; the web-server gets fewer requests and file writes.
- Code: `apps/frontend-web` only (`src/stores/task-store.ts`, `src/stores/settings-store.ts`,
  `src/App.tsx`, and their tests). No backend, API or deployment change.

## Constraints

- A project switch must still win: a late answer for the old project never replaces the new
  project's tasks.
- A caller that reloads after creating a task must still see that task.
- Keep the change to the three source files above; AIFactory#2198 work may touch the same
  frontend in this wave.
- Other #3873 items stay out: AIF-3/4/6/9/10/11/14 (AIFactory#2198), PF-5, TF-6, X-2, the 390px
  layout (Factory#3876) and the `e2e-*` sweeper (Factory#3882).
- The PR references Factory#3873 and does not close it.

## Open questions

None.
