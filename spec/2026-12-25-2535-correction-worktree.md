---
status: approved
issue: 2535
intent: intent/2026-12-25-2535-correction-worktree.md
---

# Spec: a correction never runs its fixer in the main checkout

Decided by the manager on the owner's pre-approval of 2026-12-23.

## Design

- `_run_fixer_bg` (`apps/backend/qa/correction.py`) is the one in-pod path.
  Without a `tree` argument and outside the Job, it starts no fixer unless
  `has_task_worktree` is true. The `adopted` lookup goes away.
- The route (`execution.py`) refuses with 409 before writing anything, for every
  source. Only a hand-back run as a Job needs no worktree (it clones).
- The route records `human_note` for every correction without a
  `tfactory_task_id`. The existing note path then does the rest, in-pod and as a
  Job: worktree, assertion guard with a held baseline, the fixer's commits
  dropped on refusal, `land_correction` commit and push.
- A hand-back in-pod: after the branch checkout, `_set_aside` moves what is
  uncommitted in the worktree to the failed-fix ref, a person's edits included.
  No check has passed it and publishing stages everything.
- `publish_correction` leaves out new `.env*` and bookkeeping files, with the
  same helper as `land_correction` (`_unstage_extras`). `_set_aside` leaves new
  env files untracked, so publishing must skip them.
- `_set_aside` lives in `qa/correction.py`, used by the hand-back and the PR
  watcher, and logs the ref it used. The backend needs no web-server import for
  it.
- The guard runs on every in-pod hand-back fixer's tree before that tree is put
  back, also after a failed or crashed fixer, and is not run again afterwards:
  `handback_assertion_guard.json` keeps the result for the fix.
- The `task_apply_correction` tool description says the server commits and pushes.
- A hand-back in-pod: the branch and commit are then recorded. Unless
  the fixer says `fixed` and the guard ran and passed, `_set_aside` (#2515) moves
  the fix's commits and files to `refs/aifactory/failed-fix/<spec>/<sha>` and puts the
  branch back.
- `guard_passes` (split out of `check_note_assertions`) is used by the note, the
  in-pod hand-back and the Job hand-back, so a skipped guard never publishes.

## Alternatives rejected

- Refuse corrections from other sources: breaks the MCP tool.
- `_run_watcher_fixer` for hand-backs: it goes through `_run_fixer_bg(tree=)`,
  which skips the branch checkout, and raises instead of returning a result.
- Only `_drop_commits` for hand-backs: the refused edits stay in the tree, and
  the next delivery takes them as its baseline and commits them.
- Comparing a dirty tree with the held note baseline: catches only test
  weakening that a note left, not its other files.
- Refusing a hand-back on a dirty worktree: the TFactory loop would stop until a
  person cleans up.
- Create a worktree on demand: new behaviour, not needed to close the hole.

## Risks

- Tasks without a local worktree and an in-pod fixer lose a correction path that
  wrote into the main checkout. This includes the rejected-approval retry
  described in `guides/operations/damaged-task-control.md`.
- If the agent client cannot start, leftovers have already been set aside. They
  stay in the ref.
- Earlier uncommitted work leaves the worktree on every in-pod hand-back, also
  on a paused task. It is in the ref, and the log names it.
- Not covered: commits already on the branch but never pushed (for example from
  a fixer killed by a restart) are still pushed with the next hand-back. They
  cannot be told apart from the build's own unpushed commits.
- Not changed, as on the base: a passing hand-back whose fixer committed
  everything is not pushed, because `publish_correction` returns early when
  nothing is staged. Follow-up issue for the manager to file.
- Accepted limit: the route asks for the worktree before it knows a request is a
  replay, so a duplicate delivery for a removed worktree is a 409 and does not
  resend a pending "fix completed" receipt.
- Corrections from other sources are now pushed when origin has the branch.

## Verification

- O1: route tests in `test_question_guards.py`, including the Job hand-back
  that needs no worktree; a no-worktree case in
  `tests/test_correction_worktree.py`.
- O2: refused, failed, crashed, guard-skipped and left-over cases there, with
  real git, including the guard report; the Job's guard-skipped case in `test_correction_job_backend.py`.
- O3: the record test; the existing #2503 tests cover the note path.
