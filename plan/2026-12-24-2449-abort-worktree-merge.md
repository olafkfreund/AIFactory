---
status: draft
issue: 2449
tiers:
  1: "standard - local backend logic on a route that discards work, with new tests"
  2: "standard - one UI condition and translated text, with a new component test"
reviewers:
  - agy (plan)   # a second provider checks what abort discards and when it refuses
  - agy (diff)   # a second provider checks the diff against this plan
files:
  - apps/web-server/server/routes/worktree_merge.py
  - apps/web-server/tests/test_worktree_merge_abort.py   # new
  - apps/web-server/openapi.yaml   # generated, abort-merge description only
  - apps/frontend-web/src/shared/types/task.ts
  - apps/frontend-web/src/components/task-detail/task-review/WorkspaceStatus.tsx
  - apps/frontend-web/src/components/task-detail/task-review/WorkspaceStatus.test.tsx
  - apps/frontend-web/src/components/task-detail/task-review/README.md
  - apps/frontend-web/src/shared/i18n/locales/en/taskReview.json
  - apps/frontend-web/src/shared/i18n/locales/fr/taskReview.json
  - apps/frontend-web/src/shared/i18n/locales/pt-BR/taskReview.json
  - CHANGELOG.md
  - plan/2026-12-24-2449-abort-worktree-merge.md
dependencies: []
---

# Plan: show the abort button for a merge open in the task worktree

## Why

The review card shows "Abort merge" only when the preview says
`gitConflicts.mergeInProgress`. The preview sets it from `MERGE_HEAD` in the
project checkout only (`worktree_merge.py`, line 338).

Reproduced on `337757f6` with a conflicted merge open only in the task worktree:

- Preview: `mergeInProgress: false`, so the page shows no button.
- `GET .../worktree/status`: reports nothing about a merge.
- `POST .../worktree/abort-merge`: already works. It answers
  `abortedIn: ["worktree"]`.

Two further gaps in the same route, also reproduced:

- With a cherry-pick open it answers `success`, "No active merge found to abort".
- With a merge open inside a `git rebase -r`, it aborts that merge.

It also does not ask whether the task's build runs.

## Proposed outcome

- **O1.** A merge open only in the task worktree shows the "Abort merge" button.
- **O2.** Abort ends the merge where it is open and leaves the other checkout alone.
- **O3.** Abort answers 409 and changes nothing while the task runs.
- **O4.** Abort answers 409 and changes nothing when a rebase, cherry-pick or
  revert is in the way.
- **O5.** The dialog and notice are true for a worktree merge, in en, fr, pt-BR.

## Design

- The preview gets one new field, `gitConflicts.worktreeMergeInProgress`.
- `mergeInProgress` keeps its meaning. `unifiedMerge` (`useTaskDetail.ts`, line
  509) reads it to call `resolve-git-merge`, which acts on the project checkout
  only. Widening it would send a worktree merge there. That alternative is
  rejected.
- The same button, dialog and route are used. No second route or button.
- The route refuses before it aborts anything:
  - the task runs (`is_running_anywhere`, which reads an unreadable job store as
    running);
  - a location with an open merge also has a rebase, cherry-pick or revert;
  - no merge is open anywhere and one of those is open.
- A rebase in one location does not block aborting a merge in the other. That
  location is not touched.

What abort discards (tried with git in a throwaway repository):

- Lost: conflict resolutions, including hand edits of conflicted files; the
  merge result; anything staged, including staged changes unrelated to the
  merge. Newly added files are deleted.
- Kept: commits, untracked files, and unstaged edits to files the merge did not
  change.
- If a file the merge changed cleanly also has unstaged edits, git refuses the
  abort. The route reports git's error and nothing is lost.

The existing confirmation stays. It already says that conflict resolutions and
uncommitted merge results are discarded. It names staged changes only for
"Stage only", so that sentence now covers anything staged, including `git add`,
and says that newly added files are deleted.

Decided by the manager on the owner's pre-approval of 2026-12-23:

- A separate preview field, not a wider `mergeInProgress`.
- The status route is not changed. The button reads the preview.
- The running-build check covers this task only. A build of another task that
  uses the project checkout is not detected. The dialog already warns that the
  project merge may still be running.
- The check sits in the route, not in the preview. The button can show while the
  task runs; a click then shows "Task is running; stop it first".
- Refusals are not translated, like the route's other errors.
- Abort stays allowed while the task is paused for a person, as today
  (`test_merge_paused_guard.py` expects 200). A paused build is not running, so
  the button can discard a merge that the paused agent left in its worktree.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 button for a worktree merge | `test_worktree_merge_is_reported_and_aborted`, `offers to abort a merge open only in the task worktree` | pre-merge |
| O2 each location on its own | `test_worktree_merge_is_reported_and_aborted`, `test_project_merge_leaves_the_worktree_alone`, `test_rebase_elsewhere_does_not_block`, `test_leftover_folder_does_not_answer_for_the_project` | pre-merge |
| O3 refused while running | `test_running_build_is_refused` | pre-merge |
| O4 refused beside another operation | `test_cherry_pick_is_refused`, `test_revert_in_the_project_is_refused`, `test_apply_rebase_is_refused`, `test_merge_inside_a_rebase_is_refused` | pre-merge |
| O5 text | the existing locale tests in `WorkspaceStatus.test.tsx` and a read of the three strings | pre-merge |

## Steps

1. `apps/web-server`:
   - `server/routes/worktree_merge.py`, `get_worktree_merge_preview`: after line
     338 set `worktree_merge_in_progress = _worktree_merge_open(worktree_path)`;
     after `"mergeInProgress"` add `"worktreeMergeInProgress"`.
   - Same file, just above the `abort-merge` decorator: add
     `_worktree_merge_open(worktree)` (false without `worktree/.git`, so a
     leftover folder never answers for the project; false when git fails) and
     `_abort_refusal(project, worktree)`. It checks `rebase-merge`,
     `rebase-apply`, `CHERRY_PICK_HEAD` and `REVERT_HEAD` through `_git_path` in
     both locations, by the rules in Design.
   - `abort_worktree_merge`: after `worktree_path` is set, refuse with
     `{"success": False, "error": ...}` (`honest_status` makes it 409): first the
     running check (lazy import of `get_agent_service`, argument `task_id`), then
     `_abort_refusal`. Add one docstring sentence about the refusals.
   - New `tests/test_worktree_merge_abort.py` with the nine tests named above,
     reusing the helpers of `test_merge_paused_guard`.
   - Regenerate `openapi.yaml` with
     `APP_DISABLE_AUTH=true python scripts/generate-openapi-spec.py` and a
     temporary `HOME`. Only the description may change.
   - `CHANGELOG.md`: one entry under `[Unreleased]` / `Fixed`.
   Verify: `pytest tests/test_worktree_merge_abort.py
   tests/test_merge_linked_checkout.py tests/test_merge_paused_guard.py`, then
   `ruff check` and `ruff format --check` on the two Python files.
   Deps: none
   Traps: run tests with a temporary `HOME`. #2442 also edits this file, in
   `merge_worktree`; keep the change out of that function.
   Skills: none
2. `apps/frontend-web/src`:
   - `shared/types/task.ts`: add `worktreeMergeInProgress?: boolean` beside
     `mergeInProgress`.
   - `WorkspaceStatus.tsx` (line 224): `showAbortMerge` accepts either flag.
   - The three `taskReview.json`: `merge.abort.notice` says the merge is in the
     project checkout or this task's worktree; the first sentence of
     `merge.abort.description` says abort ends any merge open in either. Its
     "Stage only" sentence covers anything staged and newly added files.
   - `WorkspaceStatus.test.tsx`: add the worktree-only test.
   - `task-review/README.md`: the "Abort merge" paragraph names the new flag and
     the refusals.
   Verify: `NODE_ENV=test npx vitest run
   src/components/task-detail/task-review/WorkspaceStatus.test.tsx
   src/shared/i18n`, `npx tsc --noEmit -p .` and `npx eslint` on the two `.tsx`
   files.
   Deps: none
   Traps: `npm ci --ignore-scripts --no-audit --no-fund` at the repo root of the
   task worktree.
   Skills: none

## Post-merge

None.

## Tests

The commands in the steps pass. On this host `test_pr_endgame_merge_gate.py`,
`test_trusted_contract_merge.py` and `test_merge_decision_reaches_the_merge.py`
fail the same way with and without the change. Not tried in a browser.

## Rollback

Revert the commit. No data or settings change.

## Deviations

## Evidence

## Review triage
