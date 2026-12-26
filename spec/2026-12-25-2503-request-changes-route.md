---
status: approved
issue: 2503
intent: intent/2026-12-25-2503-request-changes-route.md
---

# Spec: Request Changes starts the QA fixer and keeps the text on failure (#2503)

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23.

The cause: `lib/api-adapter.ts` posts to `/api/tasks/{id}/review`, which does
not exist, and `TaskDetailModal.tsx` and `MissionControl.tsx` ignore the false
result. `POST /api/tasks/{id}/apply-correction` already writes
`QA_FIX_REQUEST.md` and runs the QA fixer, but it needs a TFactory triage report
and, without `tfactory_task_id`, the fixer works in the main checkout
(`qa/correction.py`, `agent_job_backend.py`).

Reuse `apply-correction`. The client sends
`{fix_request_md, source: "human_review", confirm: true}`. No new route,
setting or dependency.

A note needs the task's own worktree on a branch. Without it the server answers
409 before it writes anything. This covers tasks built by the kubejob build
backend, which has no `worktrees/tasks/<spec>`. A leftover plain folder does not
count. The worktree can go after that check, so the fixer checks again and never
falls back to the main checkout: the pod run stops, the Job is not dispatched
(503) or its result is not applied, and nothing is committed outside a folder
with its own `.git`.

A note on a paused task (`plan_review`, `injection_scan`, `needs_input`, or a
control file that cannot be read) is a 409 before anything is written. A
rejected approval is not refused: `apply-correction` is how it is retried.

After the fixer, the server runs the assertion guard, also when the fixer
failed. In the pod the fixer commits on its own (`qa_fixer.md`, phase 6), so a
refusal resets the branch to the commit it had before the run. The files stay,
uncommitted. The refused run's baseline is kept in
`note_assertion_baseline.json` in the spec folder. A later note is judged against
it while the worktree has uncommitted changes, so a retry cannot pass the guard
by itself. A guard that could not do its check (a `skipped` report, for example a
missing record) counts as refused. A passing guard removes the file. If it passes, the server commits
the fix in the worktree and pushes the branch when `origin` already has it, so an
open PR gets the fix. LFS objects are uploaded before the push. A paused task is
not pushed, also one paused after the request. Nothing is committed when HEAD is
not a branch.

Only the portal's note works this way. `handback_received.json` records it as
`human_note: true`, and only the portal's own fixer start reads it. A note that
cannot be recorded does not start. The PR watcher's two fixers (rebase conflicts
and review findings), also after an earlier note, and the MCP tool without `source: human_review` behave as before: no
worktree move, commit or push from this change. The watcher keeps its own.

State rules are the existing ones. The button shows only in `human_review`
where `showsMergeReview` is true. The server answers 409 while a build or fixer
runs or is queued, while an approval question is pending, while the task is paused, and under
`AIFACTORY_FORBID_INPOD_AGENTS` without the Job backend. All of these now show
on screen.

## Alternatives rejected

- A new `/review` route: it would copy every guard of `apply-correction`.
- `/start`: `run.py` skips QA after an approved QA run, so the note is not read.
- A made-up triage report from the browser.
- Creating a worktree from the pushed branch for a kubejob-built task. It
  changes what merge and create-PR see. It needs its own issue.

## Risks

- Any project member can send `source: "human_review"` and skip triage. A member
  could already send any triage report, so no access changes.
- Request Changes does not work yet for tasks without a local worktree. They
  get a clear 409 and keep the text.
- A failed commit or push is logged and, for a Job, recorded as failed. The
  portal does not show it. The worktree may keep uncommitted files; an operator
  commits or restores them. A PR then lacks the fix, so check it before merge.
- A recorded correction turns auto-merge off for that task (existing rule in
  `pr_endgame.py`). This is wanted after a person asked for changes.
- A note whose fix the assertion guard refuses stays uncommitted in the
  worktree, also when the person asked to remove a test. Every later note is
  refused too, until a person restores the test or commits the change. The
  portal does not show the refusal. In the pod, a later note that restores the
  assertions commits the leftovers with its fix.
- A Job clones the worktree's HEAD, so a later Job note does not see the
  leftovers. It commits nothing while they weaken a test. It fails when it
  touches a changed file, and otherwise commits only its own files. A person
  restores or commits the leftovers.
- A pod that stops between the fixer's own commit and the guard leaves that
  commit on the branch, unjudged.
- A machine hand-back after a refused note treats the leftovers as before. The
  hand-back's own fixer can also commit before its guard runs. This is so before
  this change too and needs its own issue.
- A pause after the request leaves the fix committed and unpushed.
- A worktree removed after the request loses that fix. Only the log or the
  correction record says so.
- Not fixed here: the PR watcher's fixers run in the main checkout, not in the
  worktree the watcher pushes. This is so before this change too. It needs its
  own issue.
- The task stays in `human_review` while the fixer works. A toast says it works.
- A fixer that fails after the request was accepted is not shown in the portal.
  This is as for every correction today.

## Verification

- O1: component test of the button; route tests for the triage exemption, the
  missing worktree, each pause and the rejected-approval retry.
- O2: component test with a 409 answer.
- O3: tests on real worktrees with a bare `origin`, pod and Job, including a
  removed worktree, a pause, a refused guard and a guard that could not run.
- O4: route test that a hand-back without triage is 422.
