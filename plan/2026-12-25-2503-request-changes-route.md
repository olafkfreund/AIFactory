---
status: approved
issue: 2503
spec: spec/2026-12-25-2503-request-changes-route.md
tiers:
  1: "standard - which apply-correction requests may skip the triage report; access rules unchanged, tested"
  2: "heavy - decides what is committed and pushed: a guard, a pause check and concurrent worktree changes, in the pod and as a Job"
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

Intent: `intent/2026-12-25-2503-request-changes-route.md`. Spec: `spec/2026-12-25-2503-request-changes-route.md`.

## Decisions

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

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 The note starts the fixer on a task with a worktree, else it is refused with nothing written | `RequestChanges.test.tsx`, `test_human_review_note_needs_no_triage`, `test_human_note_without_a_worktree_is_refused`, `test_human_note_on_a_paused_task_is_refused`, `test_human_note_retries_a_rejected_approval`, `test_unrecorded_human_note_does_not_start` | pre-merge |
| O2 The text stays until accepted and a refusal is shown | `RequestChanges.test.tsx` | pre-merge |
| O3 The fix lands on the task branch only, and reaches `origin` when the branch is there, unless paused or refused by the guard | `test_human_correction_fixer_uses_the_task_worktree`, `test_human_correction_works_on_the_task_worktree` (all cases), `test_human_note_never_falls_back_to_the_main_checkout`, `test_default_fixer_without_a_note_is_not_run_as_one`, `test_human_correction_is_not_dispatched_without_a_worktree`, `test_unreadable_control_file_counts_as_paused`, `test_refused_note_leaves_no_commit_and_a_second_note_is_refused`, `test_a_second_job_note_cannot_pass_a_refused_guard`, `test_other_fixer_runs_are_not_moved_or_committed`, `test_land_correction_leaves_a_stopped_rebase_alone` | pre-merge |
| O4 A machine hand-back without triage is still refused | `test_machine_handback_still_needs_triage` | pre-merge |

## Steps

1. Triage exemption. `routes/execution.py`, `apply_task_correction`:
   - `human = request.source == "human_review" and not request.tfactory_task_id`.
   - Require triage only when `not human`.
   - Add `_require_note_target(spec_dir, human)`, used in step 2: for a note,
     `require_unpaused` unless the approval was rejected, then the worktree
     check.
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
     branch) and `land_correction(spec_dir, tree, paths=None)`. It returns False
     unless `tree` has its own `.git`. It then reads the branch and stops when
     HEAD is detached. It commits with the AIFactory
     identity, no hooks and `--literal-pathspecs`, limited to `paths` if given,
     else without bookkeeping files. If the task is paused it does not push.
     Else it uploads LFS objects (`lfs_upload`) and pushes when `origin` has the
     branch. It returns False and never raises on a git error.
     `_paused` calls `require_unpaused` and counts any `HTTPException`, an
     unreadable control file included, as paused. `record_handback` raises when
     a note's record cannot be written.
   - `routes/execution.py`: pass `human_note=human`. After the Job or in-pod
     choice, call `_require_note_target`: a confirmed note on a paused task or
     without a task worktree is a 409.
   - `_run_fixer_bg`: choose `.aifactory/worktrees/tasks/<spec>` for a hand-back
     or a human note, non-Job only. It takes `human: bool = False`, and only
     `_default_fixer` passes it (from `is_human_note`), so the watcher's run
     ignores an old record. A note needs `has_task_worktree`, else it returns
     False. A hand-back keeps its directory test. Keep
     `_checkout_handback_branch` for hand-backs only. Call
     `snapshot_correction_workspace` in that branch, unguarded as before: a
     failed snapshot stops the fixer. For a note, record the branch and HEAD,
     and after the fixer (in a `finally`) run `check_note_assertions`; a refusal
     runs `git reset -q <sha>` when the branch is unchanged. Then
     `check_fix_cycle_assertions` and `publish_correction` (hand-back), or
     `land_correction` (human note), after a fixed run.
   - `snapshot_correction_workspace`, for a note: use the baseline in
     `note_assertion_baseline.json` if that file exists and the tree has
     uncommitted changes outside the bookkeeping paths, else take a new one.
     Write the used baseline to the file. `check_note_assertions` removes it
     when the guard passes.
     `check_note_assertions` returns False when the report is not ok or has
     `skipped`. `check_fix_cycle_assertions` itself does not change.
   - `agent_job_backend.py`: add `_correction_tree(spec_dir)` (the project, as
     before; for a human note the worktree, and
     `BuildBackendUnavailableError` without `has_task_worktree`). Read the
     receipt before the clone, and clone the project for a hand-back, else that
     tree. Take the assertion baseline from the clone if it exists, else the
     tree. Snapshot only with a clone or for a note, unguarded as before.
     Without a clone, `_apply_in_tree` fetches into the tree. When
     the tree is not the project it first checks `has_task_worktree` again, and
     after applied paths it runs `check_note_assertions`, then `land_correction`. `_await_correction` takes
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
     stubbed `fetch`; success and 409, each also in `MissionControl`.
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
- At the root: `pytest tests/test_handback_contract.py tests/test_correction_job.py`, and the
  files that use the correction or the watcher's fixer.
- `scripts/cq_ratchet.py` (ruff and mypy) against `origin/dev`: no regression.

## Rollback

Revert the merge commit. No schema changes. Data from accepted requests stays:
`handback_received.json`, `note_assertion_baseline.json` (after a refusal), the `HandbackReceipt` row and the fix commits (also on
`origin`). Auto-merge stays off for those tasks. The merge gate reports such a
note as a `handback` verdict.

## Deviations

- Step 2: the `git diff` call in `apps/backend/qa/correction.py` also passes
  `--no-textconv`, which `tests/test_diff_no_ext_textconv.py` requires of every
  such call.
- Step 2: `docs/docs/compliance/autonomy-matrix.md` and
  `docs/static/compliance/autonomy-matrix.json` were regenerated, because the
  generator records the changed modules.

- `apps/web-server/openapi.yaml` is generated again: it carries the changed description
  of the correction route.

## Evidence

- 1 red: `pytest tests/test_handback_contract.py` on dev → 15 failed, 74 passed (with tests/test_correction_job.py)
- 1: `pytest tests/test_handback_contract.py` → passed within the group of 3956
- 2 red: `pytest --asyncio-mode=auto tests/test_correction_job_backend.py tests/test_question_guards.py` in apps/web-server on dev → 9 failed, 39 passed
- 2: `pytest --asyncio-mode=auto -n 4 tests` in apps/web-server → 2874 passed, 1 skipped
- 2: `pytest -n 4` on the root tests that name correction, handback, worktree or human_review → 3956 passed, 28 skipped, 8 failed; test_worktree_commit_logging.py (7) passes alone and fails the same way on another branch, test_standalone_omits_ask_human depends on order (#2517)
- 3 red: `vitest run RequestChanges.test.tsx` on dev → 4 failed
- 3: `npm test` → 528 passed, 6 skipped; typecheck, lint and build pass
- 4: CHANGELOG.md
- O1: `pytest tests/test_handback_contract.py` → passed; `vitest run RequestChanges.test.tsx` → passed
- O2: `vitest run RequestChanges.test.tsx` → passed
- O3: `pytest tests/test_handback_contract.py` and `pytest tests/test_correction_job_backend.py` → passed
- O4: `pytest tests/test_handback_contract.py` → passed

## Review triage

- agy-plan r1: 5 findings
- agy-plan r1 F1 [blocker] a note can fall back to the main checkout when the worktree is gone or plain => fixed (apps/web-server/server/services/agent_job_backend.py, apps/backend/qa/correction.py)
- agy-plan r1 F2 an unreadable control file raises out of land_correction; no pause row in Done when => fixed (apps/backend/qa/correction.py, plan/2026-12-25-2503-request-changes-route.md)
- agy-plan r1 F3 a note on a paused task is accepted and committed => fixed (apps/web-server/server/routes/execution.py)
- agy-plan r1 F4 MissionControl wiring is untested => fixed (apps/frontend-web/src/components/task-detail/RequestChanges.test.tsx)
- agy-plan r1 F5 step 2 should be heavy => rejected: no secrets, migration or manifest change, and the worktree, main-checkout, pause, push and refused-guard invariants each have a direct test on real git repos
- agy-plan r2: 4 findings
- agy-plan r2 F1 [blocker] a guard that could not do its check passes, so the note is committed and pushed => fixed (apps/backend/qa/correction.py, tests/test_handback_contract.py, apps/web-server/tests/test_correction_job_backend.py)
- agy-plan r2 F2 the unreadable control file test passes without the pause rule because HEAD is unborn => fixed (apps/web-server/tests/test_correction_job_backend.py)
- agy-plan r2 F3 the paused-task test does not isolate the pause refusal, checks no detail, and omits injection_scan and the rejected-approval retry => fixed (apps/web-server/tests/test_question_guards.py)
- agy-plan r2 F4 step 2 is under-graded and should be heavy => fixed (plan/2026-12-25-2503-request-changes-route.md, spec/2026-12-25-2503-request-changes-route.md, intent/2026-12-25-2503-request-changes-route.md)
- agy-diff r1: 0 findings
