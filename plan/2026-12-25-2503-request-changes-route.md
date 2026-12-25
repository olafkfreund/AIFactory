---
status: draft
issue: 2503
tiers:
  1: "standard - which apply-correction requests may skip the triage report; access rules unchanged, tested"
  2: "standard - where the fix lands and whether it ships; real worktree and bare origin tests for pod and Job, and a refusal test"
  3: "standard - button wiring, kept text and error message, with a component test"
  4: "light - documentation and changelog"
reviewers:
  - agy (plan)   # a second look at the triage exemption and the Job path
  - agy (diff)   # the implementer's blind spots
files:
  - apps/web-server/server/routes/execution.py
  - apps/web-server/server/config.py                    # comment only
  - apps/web-server/server/services/agent_job_backend.py
  - apps/backend/qa/correction.py
  - apps/web-server/tests/test_question_guards.py
  - apps/web-server/tests/test_correction_job_backend.py
  - tests/test_handback_contract.py
  - apps/frontend-web/src/lib/api-adapter.ts
  - apps/frontend-web/src/shared/types/ipc.ts
  - apps/frontend-web/src/stores/task-store.ts
  - apps/frontend-web/src/components/task-detail/hooks/useTaskDetail.ts
  - apps/frontend-web/src/components/task-detail/TaskDetailModal.tsx
  - apps/frontend-web/src/components/MissionControl.tsx
  - apps/frontend-web/src/components/task-detail/RequestChanges.test.tsx   # new
  - apps/frontend-web/src/shared/i18n/locales/en/tasks.json
  - apps/frontend-web/src/shared/i18n/locales/fr/tasks.json
  - apps/frontend-web/src/shared/i18n/locales/pt-BR/tasks.json
  - docs/docs/environment-reference.md
  - CHANGELOG.md
  - plan/2026-12-25-2503-request-changes-route.md
dependencies: []
---

# Plan: Request Changes starts the QA fixer and keeps the text on failure

Decided by the manager on the owner's pre-approval of 2026-12-23. This covers
every decision below.

## Why

The claim of #2503 holds on `origin/dev`.

- `lib/api-adapter.ts` posts to `/api/tasks/{id}/review`. No such route exists,
  so the answer is 404.
- `TaskDetailModal.tsx` and `MissionControl.tsx` ignore the false result and
  clear the textbox.

`POST /api/tasks/{id}/apply-correction` already writes `QA_FIX_REQUEST.md` and
runs the QA fixer. Two things stop the button from using it as it is:

- It answers 422 without a TFactory triage report
  (`APP_REQUIRE_CORRECTION_TRIAGE`, on by default).
- Without `tfactory_task_id` the fixer works in the main checkout, not in the
  task's worktree. This is so in the pod (`qa/correction.py`, `_run_fixer_bg`)
  and as a Job (`agent_job_backend.py`, `_prepare_correction_workspace`).

## Proposed outcome

- **O1.** Request Changes on a task under review with a local worktree starts the
  QA fixer with the typed text. Without one it is refused.
- **O2.** The text stays until the server accepts it. A refusal shows the
  server's message.
- **O3.** The fix lands on the task's branch, not on the main checkout, and
  reaches `origin` when the branch is already there.
- **O4.** A machine hand-back without triage is still refused.

## Design

Reuse `apply-correction`. The client sends
`{fix_request_md, source: "human_review", confirm: true}`. No new route,
setting or dependency.

A note needs the task's own worktree on a branch. Without it the server answers
409 before it writes anything. This covers tasks built by the kubejob build
backend, which has no `worktrees/tasks/<spec>`. A leftover plain folder does not
count.

After the fixer, the server runs the assertion guard. If it passes, it commits
the fix in the worktree and pushes the branch when `origin` already has it, so an
open PR gets the fix. LFS objects are uploaded before the push. A paused task is
not pushed. Nothing is committed when HEAD is not a branch.

Only the portal's note works this way. `handback_received.json` records it as
`human_note: true`. The PR watcher's two fixers (rebase conflicts and review
findings) and the MCP tool without `source: human_review` behave as before: no
worktree move, commit or push from this change. The watcher keeps its own.

State rules are the existing ones. The button shows only in `human_review`
where `showsMergeReview` is true. The server answers 409 while a build or fixer
runs or is queued, while an approval question is pending, and under
`AIFACTORY_FORBID_INPOD_AGENTS` without the Job backend. All of these now show
on screen.

Rejected:

- A new `/review` route: it would copy every guard of `apply-correction`.
- `/start`: `run.py` skips QA after an approved QA run, so the note is not read.
- A made-up triage report from the browser.
- Creating a worktree from the pushed branch for a kubejob-built task. It
  changes what merge and create-PR see. It needs its own issue.

Risks:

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
  worktree, also when the person asked to remove a test. A later note commits it
  if the guard passes then.
- A pause after the request leaves the fix committed and unpushed.
- Not fixed here: the PR watcher's fixers run in the main checkout, not in the
  worktree the watcher pushes. This is so before this change too. It needs its
  own issue.
- The task stays in `human_review` while the fixer works. A toast says it works.
- A fixer that fails after the request was accepted is not shown in the portal.
  This is as for every correction today.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 The note reaches the fixer without triage, or is refused | `RequestChanges.test.tsx`, `test_human_review_note_needs_no_triage`, `test_human_note_without_a_worktree_is_refused` | pre-merge |
| O2 Text kept and error shown on refusal | `RequestChanges.test.tsx` | pre-merge |
| O3 Fixer works in the task worktree, pod and Job | `test_human_correction_fixer_uses_the_task_worktree`, `test_human_correction_works_on_the_task_worktree` | pre-merge |
| O3 Other fixer runs are not moved, committed or pushed | `test_other_fixer_runs_are_not_moved_or_committed`, `test_land_correction_leaves_a_stopped_rebase_alone` | pre-merge |
| O4 Machine hand-back without triage is 422 | `test_machine_handback_still_needs_triage` | pre-merge |

## Steps

1. Triage exemption. `routes/execution.py`, `apply_task_correction`:
   - `human = request.source == "human_review" and not request.tfactory_task_id`.
   - Require triage only when `not human`.
   - Say so in the docstring and in the comment on `REQUIRE_CORRECTION_TRIAGE`
     in `config.py`.
   - Tests go at the end of `test_question_guards.py` (it has the `client`
     fixture). Patch `qa.correction._default_fixer`, `record_handback_receipt`
     and `execution.get_settings` (that fixture sets the flag to False).
   Deps: none. Traps: web-server tests need `-o asyncio_mode=auto`.
   Skills: none.
2. Work in the task worktree and land the fix.
   - `qa/correction.py`: `apply_correction` and `record_handback` take
     `human_note` and record it. Add `is_human_note(spec_dir)`,
     `has_task_worktree(spec_dir)` (the folder has its own `.git` and HEAD is a
     branch) and `land_correction(spec_dir, tree, paths=None)`. It first reads
     the branch and stops when HEAD is detached. It commits with the AIFactory
     identity, no hooks and `--literal-pathspecs`, limited to `paths` if given,
     else without bookkeeping files. If the task is paused it does not push.
     Else it uploads LFS objects (`lfs_upload`) and pushes when `origin` has the
     branch. It returns False and never raises on a git error.
   - `routes/execution.py`: pass `human_note=human`. After the Job or in-pod
     choice, a confirmed human note without a task worktree is a 409.
   - `_run_fixer_bg`: choose `.aifactory/worktrees/tasks/<spec>` for a hand-back
     or a human note, non-Job only. A human note without it returns False. Keep
     `_checkout_handback_branch` for hand-backs only. Call
     `snapshot_correction_workspace` in that branch, inside
     `contextlib.suppress(OSError, ValueError)`. After a fixed run, run
     `check_fix_cycle_assertions`, then `publish_correction` (hand-back) or
     `land_correction` (human note).
   - `agent_job_backend.py`: add `_correction_tree(spec_dir)` (the worktree for
     a human note when it is a directory, else the project, as before). Read the
     receipt before the clone, and clone the project for a hand-back, else that
     tree. Take the assertion baseline from the clone if it exists, else the
     tree. When the tree is not the project and paths were applied, run the
     guard, then `land_correction`. `_await_correction` takes
     `tree: Path | None = None` and guards `clone or tree`.
   - Tests use a real worktree and a bare `origin`: pod and stopped rebase
     (`test_handback_contract.py`), Job with pause, guard refusal and bracket
     names (`test_correction_job_backend.py`).
   Deps: 1. Traps: the hand-back and watcher paths must not change. Run the
   web-server tests without `DATABASE_URL`. Skills: none.
3. Wire the button.
   - `api-adapter.ts` and `ipc.ts`: `submitReview(taskId, feedback)` posts to
     `/tasks/{id}/apply-correction`. Nothing calls it with `approved = true`.
   - `task-store.ts`, `submitReview`: return `{success, error}`. Remove the
     local jump to `in_progress`: the server does not change the status.
   - `useTaskDetail.ts`: add `requestChanges`. It clears the text and toasts
     `tasks:labels.changesRequested` on success. Otherwise it toasts
     `tasks:labels.error` with the server's message and keeps the text.
   - `TaskDetailModal.tsx` and `MissionControl.tsx`: delete `handleReject`, pass
     `state.requestChanges`.
   - Add `labels.changesRequested` in en, fr and pt-BR.
   - New `RequestChanges.test.tsx`: the modal with the real `webAPI` and a
     stubbed `fetch`; success and 409.
   Deps: 1, 2. Traps: `pt-BR` has no `labels.error`; English is the fallback, as
   for the other task errors. Skills: none.
4. `CHANGELOG.md`, `[Unreleased]`, Fixed. In `environment-reference.md`, the
   `AIFACTORY_FORBID_INPOD_AGENTS` row: note that Request Changes calls
   `apply-correction` and shows the 409.
   Deps: 1-3. Traps: none. Skills: none.

## Post-merge

1. None beyond the next release.

## Tests

- `NODE_ENV=test npx vitest run`, `npx tsc --noEmit -p .`, `npm run lint` in
  `apps/frontend-web`: all pass, lint with 0 errors.
- In `apps/web-server`: `pytest tests -o asyncio_mode=auto`.
- At the root: `pytest tests/test_handback_contract.py tests/test_correction_job.py`.

## Rollback

Revert the merge commit. No schema changes. Data from accepted requests stays:
`handback_received.json`, the `HandbackReceipt` row and the fix commits (also on
`origin`). Auto-merge stays off for those tasks. The merge gate reports such a
note as a `handback` verdict.

## Deviations

None yet.

## Evidence

Trial copy, 2026-12-25, after the last change:

- Web-server, pause, job, question-guard, endgame and gate files: 215 passed, 1
  skipped, and 282 passed, 1 skipped.
- Root correction and hand-back files: 599 passed. Root files that use the
  watcher: 237 passed.
- `RequestChanges.test.tsx`: passes. The frontend did not change since the last
  check run: 526 passed, `tsc` and lint clean.
- `ruff check` and `ruff format` pass on the changed Python files.
- Not run: the full web-server and root suites after the last change, a real
  fixer, a Kubernetes Job or a GitHub PR.

## Review triage

Plan check by three reviewers, 2026-12-25:

- Main checkout used when there is no worktree: confirmed, now a 409.
- Fix not pushed to an open PR: confirmed, now pushed.
- No commit in the pod path, commit could raise, whole index committed:
  confirmed, fixed by `land_correction`.
- Missing tests for baseline, guard tree and hand-back clone: confirmed, added.
- Rollback note incomplete: confirmed, fixed.
- Step 2 should be heavy: kept standard. No manifest, secret or schema changes,
  and the tests now check the branch and `origin` directly.

Second check, 2026-12-25:

- The watcher's conflict fixer committed inside a rebase, and its review fix was
  pushed past the pause check: confirmed by reading the callers. Now only the
  portal's note is moved, committed and pushed, and `land_correction` stops on a
  detached HEAD.
- Human push without pause check or LFS upload: confirmed, both added.
- Push before the assertion guard: confirmed, the guard now runs first.
- Bracket file names matched other files: fixed with `--literal-pathspecs`.
- Untyped test helpers and `noqa` without a reason on new lines: fixed.
