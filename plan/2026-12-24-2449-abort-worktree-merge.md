---
status: approved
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

More gaps in the same route:

- With a cherry-pick open it answers `success`, "No active merge found to abort".
- With a merge open inside a `git rebase -r`, it aborts that merge.
- It does not ask whether the task's build runs.
- With a merge open in both checkouts, one abort can fail and the other work.
  The route then answers `success` and drops git's error.

## Proposed outcome

- **O1.** A merge open only in the task worktree shows the "Abort merge" button.
- **O2.** Abort ends the merge where it is open and leaves the other checkout alone.
- **O3.** Abort answers 409 and changes nothing while the task runs.
- **O4.** Abort answers 409 and changes nothing when a rebase, cherry-pick or
  revert is in the way. The button is hidden then.
- **O5.** The dialog and notice are true for a worktree merge, in en, fr, pt-BR.
- **O6.** A failed abort is a failure on the page, also when the other checkout
  was aborted.
- **O7.** A missing or broken worktree folder never makes the preview or the
  abort raise.

## Design

One helper, `_git_state(repo)`, answers two questions for one checkout: is a
merge open, and is a rebase, cherry-pick or revert open. It holds all guards:

- A folder without `.git` answers "nothing open". This covers a missing folder
  and a leftover folder, where git would answer for the project.
- A broken `.git` pointer makes git fail. It also answers "nothing open".

`_abort_refusal(project, worktree)` is built on that helper. It refuses when:

- a checkout with an open merge also has a rebase, cherry-pick or revert;
- no merge is open anywhere and one of those is open.

A rebase in one checkout does not block aborting a merge in the other. That
checkout is not touched.

The preview gets two new fields:

- `gitConflicts.worktreeMergeInProgress`: a merge is open in the task worktree,
  and no other operation is open there.
- `gitConflicts.abortMergeBlocked`: `_abort_refusal` gives a reason. The page
  then hides the button. This also covers a project merge inside a rebase.

`mergeInProgress` keeps its meaning. `unifiedMerge` (`useTaskDetail.ts`) reads
it to call `resolve-git-merge`, which acts on the project checkout only.
Widening it would send a worktree merge there. That alternative is rejected.

The route refuses before it aborts anything: first when the task runs
(`is_running_anywhere`, which reads an unreadable job store as running), then by
`_abort_refusal`.

If any abort fails, the route answers 409 with `success: false`.
`data.abortedIn` names what was aborted. `error` names the checkout that failed,
with git's message, and repeats what was aborted. The page already shows
`error`: `apiRequest` reads it, `abortMerge` stores it, `WorkspaceStatus`
renders it.

A broken worktree pointer cannot be checked by the route. The route still aborts
the project merge and answers 409, naming the worktree.

The same button, dialog and route are used. No second route or button.

What abort discards (tried with git in a throwaway repository):

- Lost: conflict resolutions, including hand edits of conflicted files; the
  merge result; anything staged, including staged changes unrelated to the
  merge. Newly added files are deleted.
- Kept: commits, untracked files, and unstaged edits to files the merge did not
  change.
- If a file the merge changed cleanly also has unstaged edits, git refuses the
  abort. That checkout keeps everything. The route reports git's error. The
  other checkout may already be aborted, and the answer says so.

The dialog and notice say that the merge may be in the project checkout or in
this task's worktree. They say that anything staged is lost, including
`git add`, and that newly added files are deleted.

Decided by the manager on the owner's pre-approval of 2026-12-23:

- F1. If one checkout's abort works and the other fails, the answer is
  `success: false`. `abortedIn` still names what was aborted. The error names the
  failed checkout with git's message. The page shows it.
- F2. The guards for a missing folder, a folder without `.git` and a broken
  `.git` pointer sit in the one helper that preview and refusal both use.
- F3. The button and the route agree about rebase, cherry-pick and revert,
  through that one helper. `worktreeMergeInProgress` is false when the merge is
  inside another operation there. The one exception is a running build: the
  button shows, and the route answers 409 with the reason.
- F4. A test checks the worktree wording in en, fr and pt-BR.
- F5. The API script runs from the repository root. The change stays small and
  keeps away from the lines #2442 changes in `worktree_merge.py`.

Also decided:

- A separate preview field, not a wider `mergeInProgress`.
- The status route is not changed. The button reads the preview.
- The running-build check covers this task only. A build of another task that
  uses the project checkout is not detected. The dialog already warns that the
  project merge may still be running.
- Refusals are not translated, like the route's other errors.
- Abort stays allowed while the task is paused for a person, as today
  (`test_merge_paused_guard.py` expects 200). A paused build is not running, so
  the button can discard a merge that the paused agent left in its worktree.

## Done when

Python tests are in `test_worktree_merge_abort.py`. Page tests are in
`WorkspaceStatus.test.tsx`.

| Outcome | Proven by | When |
|---|---|---|
| O1 button for a worktree merge | `test_worktree_merge_is_reported_and_aborted`, `offers to abort a merge open only in the task worktree` | pre-merge |
| O2 each checkout on its own | `test_worktree_merge_is_reported_and_aborted`, `test_project_merge_leaves_the_worktree_alone`, `test_rebase_elsewhere_does_not_block` | pre-merge |
| O3 refused while running | `test_running_build_is_refused` | pre-merge |
| O4 refused and hidden | `test_cherry_pick_is_refused`, `test_revert_in_the_project_is_refused`, `test_apply_rebase_is_refused`, `test_merge_inside_a_rebase_is_refused`, `test_merge_beside_a_blocked_one_offers_no_button`, `no button when the server would refuse the abort` | pre-merge |
| O5 text | `%s abort text covers a worktree merge` (en, fr, pt-BR) | pre-merge |
| O6 failure shown | `test_one_failed_abort_is_reported`, `shows why an abort failed` | pre-merge |
| O7 broken folders | `test_unusable_worktree_does_not_break_the_preview`, `test_unusable_worktree_does_not_break_the_abort` (three cases each) | pre-merge |

## Steps

1. `apps/web-server`:
   - `server/routes/worktree_merge.py`: just above the `abort-merge` decorator
     add `_OTHER_OPERATIONS` (`rebase-merge`, `rebase-apply`,
     `CHERRY_PICK_HEAD`, `REVERT_HEAD`), `_git_state(repo)` and
     `_abort_refusal(project, worktree)`, by the rules in Design.
   - Same file, `get_worktree_merge_preview`: after `merge_in_progress` set the
     two new values and add them to `gitConflicts`.
   - Same file, `abort_worktree_merge`: after `worktree_path` is set, refuse with
     `{"success": False, "error": ...}` (`honest_status` makes it 409). First the
     running check (lazy import of `get_agent_service`, argument `task_id`), then
     `_abort_refusal`. Answer errors before success. Add one docstring sentence
     about the refusals.
   - New `tests/test_worktree_merge_abort.py`, reusing the helpers of
     `test_merge_paused_guard`.
   - From the repository root, with a temporary `HOME`, regenerate the API file:
     `APP_DISABLE_AUTH=true python scripts/generate-openapi-spec.py`. Only the
     abort-merge description may change.
   - `CHANGELOG.md`: one entry under `[Unreleased]` / `Fixed`.
   red: `cd apps/web-server && pytest tests/test_worktree_merge_abort.py` with
   the test file only: 13 of 16 fail.
   Verify: `pytest tests/test_worktree_merge_abort.py
   tests/test_merge_linked_checkout.py tests/test_merge_paused_guard.py
   tests/test_no_worktree_head_as_branch.py
   tests/test_route_refusals_are_not_http_200.py
   tests/test_semantic_conflicts_read_the_pushed_work.py
   tests/test_worktree_branch_as_truth.py`: 154 pass. Then `ruff check` and
   `ruff format --check` on the two Python files.
   Deps: none
   Traps: run tests with a temporary `HOME`. #2442 also edits this file, in
   `merge_worktree`; keep the change out of that function.
   Skills: none
2. `apps/frontend-web/src`:
   - `shared/types/task.ts`: add `worktreeMergeInProgress?: boolean` and
     `abortMergeBlocked?: boolean` beside `mergeInProgress`.
   - `WorkspaceStatus.tsx`: `showAbortMerge` accepts either merge flag and is
     false when `abortMergeBlocked` is set.
   - The three `taskReview.json`: change `merge.abort.notice` and
     `merge.abort.description`, as in Design.
   - `WorkspaceStatus.test.tsx`: add the tests named above.
   - `task-review/README.md`: the "Abort merge" paragraph names both flags, the
     refusals and the partial failure.
   red: `NODE_ENV=test npx vitest run
   src/components/task-detail/task-review/WorkspaceStatus.test.tsx` with the
   test file only: 5 of 13 fail. `shows why an abort failed` passes on the old
   code too, because the page already shows `error`.
   Verify: `NODE_ENV=test npx vitest run
   src/components/task-detail/task-review/WorkspaceStatus.test.tsx
   src/shared/i18n` (15 pass), `npx tsc --noEmit -p .` and `npx eslint` on the
   two `.tsx` files (no errors).
   Deps: 1
   Traps: run `npm ci --ignore-scripts --no-audit --no-fund` at the repo root of
   the task worktree.
   Skills: none

## Post-merge

None.

## Tests

The commands in the steps pass in a trial copy. Each guard was removed alone in
another copy, and a test failed each time. Not tried in a browser.

On this host `test_pr_endgame_merge_gate.py`, `test_trusted_contract_merge.py`
and `test_merge_decision_reaches_the_merge.py` failed the same way with and
without the first trial change. They were not run again.

## Rollback

Revert the commit. No data or settings change.

## Deviations

## Evidence

- 1 red: `pytest apps/web-server/tests/test_worktree_merge_abort.py` with the code of dev → 13 failed, 3 passed
- 1: b031c48e
- 1: `pytest` on the web-server files about merges → 1650 passed, 1 skipped
- 2: b031c48e
- 2: `npx vitest run` → 500 passed, 6 skipped
- 2: `npx tsc --noEmit -p .` → no errors
- O1: `pytest apps/web-server/tests/test_worktree_merge_abort.py` → 16 passed
- O2: `pytest apps/web-server/tests/test_worktree_merge_abort.py` → 16 passed
- O3: `pytest apps/web-server/tests/test_worktree_merge_abort.py` → 16 passed
- O4: `pytest apps/web-server/tests/test_worktree_merge_abort.py` → 16 passed
- O5: `npx vitest run` → 500 passed, 6 skipped
- O6: `pytest apps/web-server/tests/test_worktree_merge_abort.py` → 16 passed
- O7: `pytest apps/web-server/tests/test_worktree_merge_abort.py` → 16 passed

## Review triage

- agy-plan r1: 5 findings
- agy-plan r1 F1 Medium [worktree_merge.py:1898-1907]: `abort_worktree_merge` returns `200 {"success": True, ...}` and silently drops `errors` whenever `aborted_locations` is non-empty. I => fixed (f71c6aa6a6)
- agy-plan r1 F2 Medium [2026-12-24-2449-abort-worktree-merge.md:122-128] & [worktree_merge.py:532-542]: `_abort_refusal(project, worktree)` is specified as calling `_git_path` on both lo => fixed (f71c6aa6a6)
- agy-plan r1 F3 Medium [2026-12-24-2449-abort-worktree-merge.md:118-128] & [WorkspaceStatus.tsx:224-226]: The button and the route disagree when a merge is open inside a `git rebase -r`  => fixed (f71c6aa6a6)
- agy-plan r1 F4 Low [2026-12-24-2449-abort-worktree-merge.md:111] & [WorkspaceStatus.test.tsx:76-82]: Outcome O5 ("The dialog and notice are true for a worktree merge, in en, fr, pt-BR") => fixed (f71c6aa6a6)
- agy-plan r1 F5 Low [2026-12-24-2449-abort-worktree-merge.md:136]: Step 1 (scoped to `apps/web-server`) instructs running `APP_DISABLE_AUTH=true python scripts/generate-openapi-spec.py`, => fixed (f71c6aa6a6)
- agy-plan r2: 0 findings
- agy-diff r1: 0 findings
