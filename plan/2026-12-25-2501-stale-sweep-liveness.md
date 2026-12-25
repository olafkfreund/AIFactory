---
status: approved
issue: 2501
spec: spec/2026-12-25-2501-stale-sweep-liveness.md
tiers:
  1: "heavy — a destructive sweep decides across replicas whether work is running"
  2: "light — changelog entry"
reviewers:
  - agy   # plan review: heavy concurrency change
  - agy   # diff review: a provider other than the implementer
files:
  - intent/2026-12-25-2501-stale-sweep-liveness.md
  - spec/2026-12-25-2501-stale-sweep-liveness.md
  - plan/2026-12-25-2501-stale-sweep-liveness.md
  - apps/web-server/server/routes/stale.py
  - apps/web-server/server/services/stale_reaper.py
  - apps/web-server/tests/test_stale_liveness.py
  - apps/web-server/tests/test_stale_tasks.py
  - apps/web-server/tests/test_unreadable_control.py
  - CHANGELOG.md
dependencies: []
---

# Plan: the stale sweep leaves live tasks alone (#2501)

Decided by the manager on the owner's pre-approval of 2026-12-23.

## Why

Confirmed by test on `dev` (d0d1580c): `stale.sweep` lists and cancels a quiet
task that is in `running_tasks`, has a `running` job row or a fixer claim, was
just rewritten in place, or writes in its worktree. It measures idle time from
the spec folder's mtime and never asks about liveness.

## Design

- Ask `is_running_anywhere` and `fixer_works` for each quiet task; either one
  true means it is neither listed nor cancelled. Both read true when the job
  store cannot be read.
- No Copilot check: `run_delegation` parks a delegated task in `backlog`,
  which the sweep never reaps. The auto-fix queue is not read.
- Known gap: spec creation and the build it chains into (subprocess backend)
  have no job row; other processes see them only through file writes.
- Liveness is asked again just before each cancel.
- One log line names the quiet tasks left alone.
- Idle time comes from the newest mtime of the spec folder, its files and the
  worktree's copy. Only the sweep uses it; `spec_to_task` is unchanged.
- `sweep` and `sweep_once` become `async`; file work stays in threads.
- The command `python -m server.services.stale_reaper` refuses without
  `DATABASE_URL`.
- `cancelled` keeps showing as backlog (the board has five columns).

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 A worked-on task is not listed or cancelled | test_a_task_running_here_is_left_alone, test_the_job_store_keeps_a_task_alive[other-replica], [fixer], test_a_task_started_during_the_sweep_is_not_cancelled | pre-merge |
| O2 Unreadable liveness cancels nothing | test_the_job_store_keeps_a_task_alive[unreadable], test_the_command_does_not_sweep_without_the_job_store | pre-merge |
| O3 A recent write is activity | test_a_file_rewritten_in_place_is_activity, test_progress_in_the_worktree_is_activity | pre-merge |
| O4 A dead task is still cancelled | test_a_dead_task_is_still_listed_and_cancelled, test_an_earlier_delegation_does_not_shield_a_dead_build | pre-merge |

## Steps

1. Code and tests. The tried diff is the reference.
   - `routes/stale.py`: add `_last_activity(project_path, spec_dir)` (newest
     mtime of `spec_dir`, all files and folders below it, and the same for
     `.aifactory/worktrees/tasks/<spec>/.aifactory/specs/<spec>`, skipping
     `OSError`, as aware UTC ISO; `""` when no time can be read, which
     `find_stale` skips) and use it as `updated_at` in `_all_tasks`.
     Add `_is_alive(task_id)`. Make `sweep` async: run `_all_tasks` and
     `_mark_cancelled` in `asyncio.to_thread`, and drop live tasks from
     `find_stale`'s result before `summarise`. Log the
     ids left alone. Call `_is_alive` again before each `_mark_cancelled` and
     take a task found alive out of the report (`tasks` and `stale_count`). Both routes await `sweep`.
   - `services/stale_reaper.py`: `sweep_once` async; `reaper_loop` awaits it;
     `main` returns 1 with an error when `store_enabled()` is false, else
     `asyncio.run(sweep_once())`. The module docstring says the command needs
     `DATABASE_URL` and sees spec creation and its chained build only through file writes.
   - New `tests/test_stale_liveness.py`.
   - `tests/test_stale_tasks.py`: async fakes for `sweep` and `sweep_once`;
     set `DATABASE_URL` in the exit-code test.
   - `tests/test_unreadable_control.py`: `asyncio.run(stale.sweep(...))`.
   - Do not change route docstrings (they are in `openapi.yaml`).
   → verify by the Tests command.
   Deps: none
   Traps: run tests with a temporary HOME.
   Skills: none
2. `CHANGELOG.md`, `[Unreleased]`, `### Fixed`: one entry, including the
   command's new refusal. → verify by `git diff CHANGELOG.md`.
   Deps: 1
   Traps: none
   Skills: none

## Post-merge

1. None. The reaper stays off by default.

## Tests

From `apps/web-server`, with a temporary HOME:
`pytest tests/test_stale_liveness.py tests/test_stale_tasks.py tests/test_unreadable_control.py tests/test_path_containment.py tests/test_merger.py`
→ all pass. Also `ruff check` and `ruff format --check` on the changed Python
files; CI `cq-ratchet` runs ruff and mypy `--strict` on them. On old code the new file gives 8 failed, 2 passed.

## Rollback

Revert the merge commit. No data or schema change.

## Deviations

None yet.

## Evidence

- 1 red: `pytest tests/test_stale_liveness.py` on dev's code → 9 failed, 2 passed (one failure is the missing helper)
- 1: `pytest --asyncio-mode=auto tests` in apps/web-server → 2866 passed, 1 skipped
- 1: `pytest tests/test_stale_liveness.py tests/test_stale_tasks.py` with an unreachable DATABASE_URL → 34 passed
- 2: CHANGELOG.md
- O1: `pytest tests/test_stale_liveness.py` → 11 passed, with the running-here, other-replica, fixer and started-during-the-sweep cases
- O2: `pytest tests/test_stale_liveness.py` → 11 passed, with the unreadable store, the missing database and the unreadable time cases
- O3: `pytest tests/test_stale_liveness.py` → 11 passed, with the rewritten file and worktree cases
- O4: `pytest tests/test_stale_liveness.py` → 11 passed, with test_a_dead_task_is_still_listed_and_cancelled

## Review triage

- agy-plan r1: 2 findings
- agy-plan r1 F1 nested folders and the case where no time can be read are not specified => fixed (apps/web-server/server/routes/stale.py)
- agy-plan r1 F2 the second check must correct the count too, and the tests must not leave a changed service behind => fixed (apps/web-server/tests/test_stale_liveness.py)
- agy-diff r1: 4 findings
- agy-diff r1 F1 the scan reads the files of finished tasks too => fixed (apps/web-server/server/routes/stale.py)
- agy-diff r1 F2 the count after the second check is not tested => fixed (apps/web-server/tests/test_stale_liveness.py)
- agy-diff r1 F3 the test uses a dict where the service has a set => fixed (apps/web-server/tests/test_stale_liveness.py)
- agy-diff r1 F4 the plan's Tests text has the trial's counts => rejected: it describes the trial; Evidence has the counts of the branch
