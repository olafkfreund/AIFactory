---
status: approved
issue: 2514
spec: spec/2026-12-25-2514-stop-during-retry.md
tiers:
  1: "heavy — process stop and retry concurrency"
  2: "light — changelog"
reviewers:
  - agy   # plan review: heavy concurrency change
  - agy   # diff review: a provider other than the implementer
files:
  - intent/2026-12-25-2514-stop-during-retry.md
  - spec/2026-12-25-2514-stop-during-retry.md
  - plan/2026-12-25-2514-stop-during-retry.md
  - apps/web-server/server/services/agent_credential.py
  - apps/web-server/server/services/process_monitor.py
  - tests/test_stop_during_retry.py
  - CHANGELOG.md
dependencies: []
---

# Plan: a Stop during an automatic retry ends the retry too (#2514)

Decided by the manager on the owner's pre-approval of 2026-12-23.

**Order with #2494:** merge #2494 first, then update this branch from `dev`.
This change reads the `stopped_by_user` mark #2494 sets in `stop_task`, keeps
its early check in `monitor_process`, and moves its `start_new_session=True`
in the two retries into one helper. `stop_task`, `_stop_process` and
`_kill_process_group` are not changed. Recover uses `stop_task` since #2494,
so it is covered too. #2494's test
`test_a_retried_build_leads_its_own_group` must still pass.

The manager implements both steps in one session. Root cause: the retry
functions spawn after several `await`s without asking whether the run was
stopped, and the monitor then writes the new process into `running_tasks`.
The profile retry also closes only the slave end of its terminal.

## Done when

| Outcome | Proven by | When |
| ------- | --------- | ---- |
| O1 no retry starts after a Stop | `tests/test_stop_during_retry.py`, `before_spawn` cases | pre-merge |
| O2 a retry that was starting is ended | same file, `during_spawn` cases | pre-merge |
| O3 no descriptor left open | same file, `test_a_retry_keeps_no_terminal_open` | pre-merge |
| O4 a stopped spec creation chains into no build | same file, `test_a_stopped_spec_creation_chains_into_no_build` | pre-merge |
| the two follow-ups are not lost | follow-up issue(s) filed, linked in the PR | post-merge |

## Steps

1. Add `tests/test_stop_during_retry.py` and see it fail (before the fix:
   12 failed, 2 passed; only the model-retry descriptor cases already pass,
   they guard the helper). The spec-creation case asserts that neither the
   retry nor a build is started. The `before_spawn` cases also record a new
   run's tracking after the Stop and assert it is unchanged.
   The test file is typed: 0 errors under `mypy --strict`.
   Then:
   - `agent_credential.py`: add
     `async def _spawn_retry(self, cmd: list[str], project_path: Path,
     env: dict[str, str], run: asyncio.subprocess.Process | None) ->
     asyncio.subprocess.Process | None`: return
     `None` if `getattr(run, "stopped_by_user", False) is True`; open the pty;
     `create_subprocess_exec` with the arguments the retries use today
     (including `start_new_session=True`); close **both** pty ends in a
     `finally`; if `run` is now stopped, `await self._kill_process_group(proc)`
     and return `None`; else return `proc`. `is True` because tests pass
     `MagicMock` processes. Log one `_log.info` in each of the two stopped
     branches, with the pid.
   - In the mixin's `if TYPE_CHECKING:` block declare
     `async def _kill_process_group(self, proc: asyncio.subprocess.Process) -> None: ...`
     so `mypy --strict` gains no error.
   - `_retry_task_with_fallback_model` and `_retry_task_with_profile`: add
     `run: asyncio.subprocess.Process | None = None` as the last parameter and
     replace the spawn blocks with `return await self._spawn_retry(...)`
     (`new_cmd` in the model retry, `cmd` in the profile retry).
   - In both, change `_task_profiles[task_id]` only if `run` is not stopped
     (`is True`, as above): after a Stop the entry may be a newer run's.
   - `process_monitor.py`: pass `run=proc` at both calls. After each call, if
     `proc` is stopped, `service._task_stopped.discard(task_id)` and `return`.
     In the profile path this is inside `if should_retry:`, after the
     `if/else` that sets `new_proc`. The model-path check is what stops a
     spec creation from chaining into a build. The profile-path one only
     skips a misleading "trying model fallback" warning; the existing
     `_task_stopped` check after the block would return anyway.
   Verify: the tests below.
   Deps: none (after #2494 is merged).
   Traps: keep `is True`; no `await` between the helper's last check and
   `service.running_tasks[task_id] = new_proc`.
2. `CHANGELOG.md`, under `[Unreleased]` / `### Fixed`: a Stop during a retry
   now ends the retry; a profile retry no longer leaves a descriptor open
   (#2514). No guide or API description describes retries, so no other
   documentation changes.
   Deps: 1.

## Tests

- `pytest tests/test_stop_during_retry.py` → 14 passed.
- `pytest tests/test_stop_detached_process.py tests/test_from_issue_agent.py
  tests/test_model_fallback_visible.py tests/test_agent_credential_mixin.py
  apps/web-server/tests/test_tfactory_never_coder.py
  apps/web-server/tests/test_approve_delegated.py
  apps/web-server/tests/test_agent_service_failover.py
  tests/test_agent_service_durable_admission.py` → all pass.
- `ruff check` and `ruff format --check` on the changed Python files.
- `mypy --strict --config-file standards/mypy.ini` on the two changed
  modules, before and after: `agent_credential.py` 7 → 7,
  `process_monitor.py` 10 → 10.
- `scripts/gen_autonomy_matrix.py --check` → ok (it passed in the trial).

Run Python tests with a temporary `HOME`.

## Accepted risks

These behaviours are intended (from the spec).

- The profile switch or fallback message, and the active profile change on a
  rate limit, can still follow a Stop. No process is started.
- `stop_task` can return up to about 10 s before the just-started process is
  ended.
- A run started while a stopped retry is still being ended can lose or
  inherit the `_task_stopped` entry (keyed by task id). Longer than today
  only when the Stop hit the spawn itself.
- A child the new process detached in that moment into its own session is not
  found.
- Closing `master_fd` in the profile retry changes the child's stdin: a read
  ends at once, and a leader that took the terminal is hung up (the model
  retry does this today).

## After merge

File the follow-up issue (one or two): the first-start paths that never close
the terminal's master end (`agent_service.py`, `agent_spec_creation.py`), and
a Stop during the chained starts (build after spec creation,
auto-continuation), which still starts the next process; and `_task_stopped`
being keyed by task id, not by run, so a stopped run's monitor can clear or
leave behind the entry of a run started right after it.

## Rollback

Revert the commit. No stored data or schema changes.

## Deviations

None yet.

## Evidence

- 1 red: `pytest tests/test_stop_during_retry.py` with the new test on dev's code → 12 failed, 2 passed
- 1: `pytest tests/test_stop_during_retry.py` → 14 passed
- 1: `pytest` on the tests/ files that name agent_service, process_monitor, stop_task or failover → 1312 passed
- 1: `pytest apps/web-server/tests` → 2994 passed, 1 skipped
- 1: `python scripts/cq_ratchet.py` with ruff and mypy → 0 regressed
- 2: CHANGELOG.md
- O1: `pytest tests/test_stop_during_retry.py` → 14 passed
- O2: `pytest tests/test_stop_during_retry.py` → 14 passed
- O3: `pytest tests/test_stop_during_retry.py` → 14 passed
- O4: `pytest tests/test_stop_during_retry.py` → 14 passed

## Review triage

- agy-plan r1: 4 findings
- agy-plan r1 F1 a stopped retry overwrites a newer run's _task_profiles, so that run's own retry is refused => fixed (apps/web-server/server/services/agent_credential.py: both retries leave the tracking alone when run is stopped; the before_spawn cases in tests/test_stop_during_retry.py check it)
- agy-plan r1 F2 the O4 spec-creation test passes without the fix => fixed (tests/test_stop_during_retry.py also asserts that no retry process is started; both spec_creation cases fail on the old code)
- agy-plan r1 F3 planned _spawn_retry signature lacks the types mypy --strict needs => fixed (plan/2026-12-25-2514-stop-during-retry.md step 1; the code is typed, per-file mypy counts stay at 7 and 10)
- agy-plan r1 F4 the task-id-keyed _task_stopped entry can cross between a stopped run and a newer one while the retry is being ended => deferred: key _task_stopped by run, or clear it at Start, in a follow-up issue (recorded in the spec Risks and in the plan's Accepted risks and After merge)
- How to apply: on the #2494 branch (wt/aif2494), git apply wave4/aif2514.patch (code and the new test), then wave4/aif2514-changelog.patch (the CHANGELOG line, kept separate). git apply --check passes for both there.
- agy-diff r1: 0 findings
