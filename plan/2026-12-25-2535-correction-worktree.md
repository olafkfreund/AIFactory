---
status: approved
issue: 2535
spec: spec/2026-12-25-2535-correction-worktree.md
tiers:
  1: "heavy - decides where an agent runs and what is committed, reset and pushed"
  2: "light - guides and changelog"
reviewers:
  - agy (plan)   # a second look at the refusal cases and the set-aside of leftovers
  - agy (diff)   # the implementer's blind spots
files:
  - apps/backend/qa/correction.py
  - apps/web-server/server/routes/execution.py
  - apps/web-server/server/services/agent_job_backend.py
  - apps/web-server/server/services/completion_orchestration.py
  - apps/backend/agents/tools_pkg/tools/task_control.py
  - tests/test_correction_worktree.py             # new
  - apps/web-server/tests/test_question_guards.py
  - apps/web-server/tests/test_correction_job_backend.py
  - apps/web-server/tests/test_w2_approved_branch_handoff.py
  - tests/audit/test_task_action_audit.py
  - tests/test_correction_job.py
  - tests/test_handback_contract.py
  - tests/test_one_fixer_per_task.py
  - tests/test_running_task_correction.py
  - guides/pr-endgame.md
  - guides/operations/damaged-task-control.md
  - CHANGELOG.md
  - intent/2026-12-25-2535-correction-worktree.md
  - spec/2026-12-25-2535-correction-worktree.md
  - plan/2026-12-25-2535-correction-worktree.md
dependencies: []
---

# Plan: a correction never runs its fixer in the main checkout (#2535)

Decided by the manager on the owner's pre-approval of 2026-12-23. This covers
every decision below.

Intent: `intent/2026-12-25-2535-correction-worktree.md`. Spec:
`spec/2026-12-25-2535-correction-worktree.md`.

## Before you start

#2515 must be on `dev`; rebase on it first (`_set_aside` comes from it). The
change was tried on #2515 at 05830f46, which includes `dev` at 179b80cc.

## Decisions

- Every correction runs in the task's worktree (own `.git`, attached HEAD, the
  existing `has_task_worktree`) or is refused. Only a hand-back run as a Job
  needs none: it works in its own clone.
- A TFactory hand-back without a worktree is refused with an in-pod fixer.
- The route records `human_note=True` for every correction without
  `tfactory_task_id`, so other sources follow the note path: guard, the fixer's
  commits dropped on refusal, `land_correction` commit and push. `human` (triage
  exemption, pause refusal) still means only `source: human_review`.
- An in-pod hand-back that does not report `fixed`, or whose guard refuses or
  cannot run, is set aside with `_set_aside` under
  `refs/aifactory/failed-fix/<spec>/`.
- Before an in-pod hand-back fixer starts, uncommitted work in the worktree is
  set aside the same way (also when the fixer then changes nothing).
- `publish_correction` never adds a new `.env*` or bookkeeping file.
- A skipped guard publishes nothing, in-pod or as a Job.
- Not changed: a Request Changes fixer that reports no fix but passes the guard
  keeps its own commits (#2503).

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 Every source runs in the worktree or a Job clone, or is refused before writing | `tests/test_correction_worktree.py`, `test_question_guards.py` (refusals and the Job hand-back) | pre-merge |
| O2 A refused or failed hand-back leaves nothing on the task branch and keeps the work; earlier leftovers are never published; the guard report describes the fixer's tree | `tests/test_correction_worktree.py` (also run on its own), `test_correction_job_backend.py` (skipped guard) | pre-merge |
| O3 Another source's fix is committed by the server only after the guard | `test_question_guards.py`, `tests/test_handback_contract.py` | pre-merge |

## Steps

1. **Code and tests.** A tried patch exists as `wave4/aif2535.patch` in the
   manager's scratchpad, with the new test file in `wave4/aif2535-tests/`; apply
   both, or write the same:
   - `qa/correction.py`, `_run_fixer_bg`: replace `elif (handback or human) and
     not job_fixer` with `elif not job_fixer`; return False with a warning when
     `has_task_worktree(spec_dir)` is false; always use the worktree. Keep the
     hand-back branch checkout, and after it call
     `_set_aside(spec_dir, project_dir, spec_dir.name, *_head(project_dir))`.
     For `handback or human`, snapshot the baseline
     and record `before = _head(...)`. Remove the now unused `adopted` block.
   - Same file: add `guard_passes(spec_dir, tree)` (ok and not skipped), use it
     in `check_note_assertions`. In the fixer's `finally`, for an in-pod
     hand-back: run `guard_passes` on the fixer's tree, also when the fixer
     failed, so `handback_assertion_guard.json` describes that tree; set aside
     unless it passed and the status is `fixed`. The outer check is skipped for
     it, because the tree is already put back. Drop the second guard call before
     `publish_correction`. Update the `human_note` docstring.
   - Same file: `_set_aside` moves here from `completion_orchestration.py`, so
     the backend does not import the web server for it; the PR watcher imports
     it from `qa.correction`.
   - Same file: move `land_correction`'s env and bookkeeping exclusion into
     `_unstage_extras(git)` and call it from `publish_correction` too, when
     `paths` is None.
   - `_set_aside`: log the ref (module logger).
   - `task_control.py`: one sentence in the `task_apply_correction` description.
   - `routes/execution.py`: `_require_note_target` becomes
     `_require_correction_target(spec_dir, human, local)`, with
     `local = not (use_job and request.tfactory_task_id)`; pass
     `human_note=not request.tfactory_task_id`; update the route docstring.
   - `agent_job_backend.py`, `finish()`: use `guard_passes`.
   - Tests: new file, route cases in `test_question_guards.py` (the refused
     ones and the allowed Job hand-back); existing tests
     that post a correction without a worktree get one or stub
     `has_task_worktree`; two tests in `test_handback_contract.py` that asserted
     a main-checkout run now assert the refusal or pass `tree=`.
   → verify by the commands under Tests.
   Deps: none
   Traps: every `git diff` needs `--no-ext-diff --no-textconv`; run tests with a
   temporary HOME.
   Skills: none
2. `guides/pr-endgame.md` (before "When the merge does not go through"),
   `guides/operations/damaged-task-control.md` (step 3: needs the worktree) and a
   `CHANGELOG.md` entry → verify by reading the diff.
   Deps: 1
   Traps: none
   Skills: none

## Tests

`pytest tests/test_correction_worktree.py apps/web-server/tests/test_question_guards.py
tests/test_handback_contract.py tests/test_qa_correction.py tests/test_correction_job.py
apps/web-server/tests/test_correction_job_backend.py tests/test_handback_refused.py
tests/audit/test_task_action_audit.py apps/web-server/tests/test_inpod_slice_d.py
tests/test_watcher_fixer_worktree.py tests/test_one_fixer_per_task.py
tests/test_queued_second_worker.py tests/test_worktree_actions_ask_fixer.py
tests/test_completion_lands_via_merger.py apps/web-server/tests/test_pause_publish_guard.py
tests/test_running_task_correction.py tests/test_qa_correction_task_gc.py
apps/web-server/tests/test_w2_approved_branch_handoff.py tests/test_mcp_stdio_task_access.py
tests/test_mcp_task_control.py apps/web-server/tests/test_from_plan_route.py`

Run the web-server files from `apps/web-server` with `--asyncio-mode=auto`.
After the review fixes: 299 passed (root files), 205 passed and 1 skipped
(web-server files). The run of the new tests against the code before the change
was made before those fixes and has not been repeated.

## Rollback

Revert the commit. Refs under `refs/aifactory/failed-fix/` stay and are harmless.

## Deviations

- `apps/web-server/openapi.yaml` is regenerated: the route's description changed.

## Evidence

- 1 red: `pytest tests/test_correction_worktree.py` with the new test on dev's code → 7 failed, 1 passed
- 1: `pytest tests/test_correction_worktree.py` → 8 passed
- 1: `pytest` on the tests/ files that name delegat, correction, handback, process_monitor, auto_fix or spec_creation → 1057 passed
- 1: `pytest apps/web-server/tests` → 3001 passed, 1 skipped
- 1: `python scripts/cq_ratchet.py` with ruff and mypy → 0 regressed
- 2: CHANGELOG.md
- 2: guides/pr-endgame.md
- O1: `pytest tests/test_correction_worktree.py` → 8 passed; the refusals are in the web-server run above
- O2: `pytest tests/test_correction_worktree.py` → 8 passed
- O3: `pytest tests/test_handback_contract.py` and test_question_guards.py → passed in the two runs above

## Review triage

- agy-plan r1: 5 findings
- agy-plan r1 F1 [blocker] new test file missing from the reviewed workspace => rejected: tests/test_correction_worktree.py is in this worktree (untracked, so left out of the reviewer's diff), is listed in the plan's files:, and runs
- agy-plan r1 F2 [blocker] guard report overwritten with ok:true after the tree is put back => fixed (apps/backend/qa/correction.py)
- agy-plan r1 F3 in-pod hand-back imports the web server for _set_aside => fixed (apps/backend/qa/correction.py)
- agy-plan r1 F4 leftovers set aside before the agent client starts => rejected: accepted in the spec and intent (also when the fixer changes nothing); the work is committed to refs/aifactory/failed-fix/ and the ref is logged before the client is built
- agy-plan r1 F5 no route test for the allowed Job hand-back => fixed (apps/web-server/tests/test_question_guards.py)
- agy-diff r1: 1 finding
- agy-diff r1 F1 [blocker] a review note was committed at the repository root => fixed (removed again; the change itself had no finding)
