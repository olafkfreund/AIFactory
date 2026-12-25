---
status: approved
issue: 2499
author: olafkfreund
tiers:
  1: "standard - local new logic in the CLI, with regression tests"
  2: "standard - server completion path and two verdict-key lists (the key can only demote a build), with regression tests"
  3: "light - changelog entry"
reviewers:
  - agy  # plan review; the signal and the cluster path, checked before approval
  - agy  # diff review; provider other than the implementer
files:
  - plan/2026-12-25-2499-qa-rejected-not-completed.md
  - apps/backend/cli/build_commands.py
  - apps/web-server/server/services/task_phase.py
  - apps/web-server/server/services/process_monitor.py
  - apps/web-server/server/services/agent_service.py
  - apps/web-server/server/services/agent_emit.py
  - apps/web-server/server/services/completion_orchestration.py
  - apps/backend/plan_progress.py
  - apps/backend/core/workspace_fetch.py
  - tests/test_qa_rejected_not_completed.py
  - CHANGELOG.md
dependencies: []
---

# Plan: a build QA did not approve is not reported as completed (#2499)

## Why

The claim holds on current `dev`. `handle_build_command`
(`apps/backend/cli/build_commands.py`) prints "QA VALIDATION INCOMPLETE"
when `run_qa_validation_loop` returns False, then exits 0. The server takes
success from the exit code (`process_monitor.py:747`), and the cluster path
asks for `completed` whenever the Job succeeds
(`agent_kubejob.py`, `_emit_kubejob_terminal_completion`). The task shows
Human Review / `completed`, sends a success notification (local builds) and a
`completed` event, and runs the TFactory handoff and the PR endgame.

How a QA loop ends today:

| End | What is on disk | Exit |
|---|---|---|
| approved | `qa_signoff.status: approved` | 0 |
| max iterations, recurring issues | `qa_signoff.status: rejected` | 0 |
| repeated errors, fixer error, guardrail halt, no independent reviewer | no `qa_signoff` (the loop removes it each iteration) or a stale one | 0 |
| interrupted during QA | anything | 0 |
| QA skipped (`--skip-qa`, quick mode) or not reached | no QA record | unchanged |
| exception out of the loop | nothing | 1, already `failed` |

So `qa_signoff` alone cannot carry the verdict, and the exit code must not.

## Proposed outcome

- **O1.** A build whose QA ran and did not approve shows Human Review with
  `reviewReason: qa_rejected` ("QA Issues"), on the local and cluster paths.
- **O2.** It sends no success notification, a `failed` completion event (also
  after an earlier run's event, and followed by `completed` if a later run is
  approved), and starts no TFactory handoff, PR endgame or merger landing.
  Exception: if the Job's branch push also failed, the existing
  `branch_push_failed` path wins and the event says `human_review`.
- **O3.** An approved build, and a build with QA skipped or not reached,
  behave as before.

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23.

- Signal: the CLI writes `qa_incomplete: true` into
  `implementation_plan.json` when QA ran and did not approve. The plan
  already reaches the server on both paths (`sync_plan_to_source`, and the
  Job's plan push).
- The exit code stays 0. A non-zero exit would set off the monitor's early
  retry, profile failover and Job failure handling, and would report a crash.
- The CLI clears the key at the top of `handle_build_command`, before any
  early exit, on the source plan and on a kept task worktree's copy (the
  server's sync copies that one over the source plan). It clears the
  worktree's copy again before the agent runs.
- If the verdict cannot be written (plan unreadable or save failed), or, in a
  worktree build, not copied to the source spec (`sync_plan_to_source` returns
  False), the CLI exits 1. This is the one non-zero exit: the server reads the
  source plan, so exit 0 would read as completed.
- `qa_incomplete` joins the other verdict keys: `PLAN_PROGRESS_KEYS`, so it
  does not void the plan approval, and `_PLAN_VERDICT_KEYS`, so a spec session
  cannot set it.
- `.terminal_completion_emitted` now starts with the status sent, plus `:qa`
  when QA had not approved. A different status is sent again only when the
  earlier event or this one carries a rejection. The tag stays on the marker
  until `completed` has been sent, so a run in between that ends another way
  does not swallow the later approval. Everything else still fires
  once, so a build with QA skipped or not reached is unchanged, and so is an
  approved one. A marker from before this change has no tag: its spec sends
  again only if QA now rejects it. CFactory dedups by (service,
  correlation_key, status).
- A phase marker cannot name a review reason: `_parse_phase_event` drops
  `review_reason`.
- **For the approver: this narrows Factory#2586.** Today the merger lands a
  build QA refused, as a "not verified" PR, at build end. A rejected build is
  now not completed, so that does not happen: the server neither pushes the
  branch nor opens a PR. A cluster Job with a packed workspace still pushes
  its branch to origin (`cli/main.py`, unchanged). On the local path the
  commits stay in the task worktree until someone creates the PR. To keep #2586 instead, run the
  `process_one` block for `qa_incomplete` builds too and keep `qa_rejected`
  over the merger's reason.
- Server: one predicate, `is_qa_incomplete(plan)`. A rejected build follows
  the existing failed-build path, with reason `qa_rejected` in place of
  `errors`. The frontend already renders `qa_rejected`.

Not done: no new exit code, `qa_signoff` value, setting or frontend change.

Known limits, unchanged by this plan:

- That exit 1 on a cluster Job also skips the pushes after the build in
  `cli/main.py`, the branch push among them, so the Job's commits are lost. It
  needs a failed plan write or copy.
- The merger sweep (`AIFACTORY_MERGER_SWEEP`, off by default) can still open
  its "not verified" PR for such a task later, and then sets the reason from
  the PR, as it does for other Human Review tasks.
- `run.py --qa` run by hand does not clear the key or the `qa_rejected`
  label. Starting the task again does.
- On the cluster path the server does not clear the key at dispatch. A re-run
  that fails or is stopped before the Job pushes its plan is labelled "QA
  Issues", not "Errors", from the earlier run's copy.
- A task that sent a plan-review event still sends no `completed` event when
  it finishes without a rejection, as today.
- No failure or success notification is sent on the cluster path, as today.
- The cluster path needs the new CLI in the worker image; an old worker
  writes no key and behaves as today. If the plan cannot be fetched from the
  object store, or the Job ends before it pushes the plan, the server judges
  the copy it has.
- CFactory drops a status it already saw for a task, so completed, then
  rejected, then approved ends as `failed` there.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 QA Issues on both paths | `test_monitor_does_not_report_completed`, `test_job_completion_is_downgraded`, `test_emit_progress_sends_the_given_reason` | pre-merge |
| O2 no success side effects | same monitor and Job tests (event status, `merger.process_one` not called, no `.terminal_side_effects_done`; the monitor test also: only a `task_failed` notification), `test_completion_resend_is_limited_to_qa` | pre-merge |
| O2 exception: branch push failed | `test_branch_push_failure_wins_over_the_qa_rejection` | pre-merge |
| Verdict never lost silently | `test_unrecordable_verdict_does_not_exit_0`, `test_verdict_that_cannot_reach_the_source_plan_does_not_exit_0` | pre-merge |
| O3 others unchanged | `test_cli_records_qa_verdict[approved]`, `[skipped]`, `test_verdict_does_not_void_the_plan_approval`, `test_completion_resend_is_limited_to_qa[no-rejection]`, and the existing completion tests | pre-merge |

## Steps

1. `apps/backend/cli/build_commands.py`: record the verdict.
   - Add `_set_qa_incomplete(spec_dir, incomplete)` above
     `handle_build_command` (line 255). It loads the plan, sets or deletes
     `qa_incomplete`, saves only on a change. It returns False, with an error
     printed, when a True verdict cannot be written or a save fails. Import `load_implementation_plan` and `save_implementation_plan`
     from `qa_loop` inside the function.
   - Add `_clear_qa_incomplete(project_dir, spec_dir)`: set False on the
     spec dir of `get_existing_build_worktree(...)`, when there is one, and
     on `spec_dir`.
   - Call it right after the lazy imports. Call `_set_qa_incomplete(spec_dir,
     False)` again next to the `qa_evidence` cleanup (about line 527).
   - Inside the `if not skip_qa and should_run_qa(...)` block, after its
     `try`/`except KeyboardInterrupt` (about line 670): when not
     `qa_approved`, set True, call `sync_plan_to_source` again, and
     `sys.exit(1)` if the write failed, or if `source_spec_dir` is set, is not
     `spec_dir`, and `sync_plan_to_source` returned False.
   Verify: the CLI tests (verdict, worktree, early exit, unwritable plan,
   failed copy).
   Deps: none
   Traps: #2494, #2495 and #2497 edit nearby code; keep the diff local.
2. `apps/web-server/server/services/`: read the verdict.
   - `task_phase.py`: add `is_qa_incomplete(plan) -> bool` before
     `_FAILED_SUBTASK_STATUSES`; true only for `qa_incomplete is True`.
   - `process_monitor.py` (about line 747): where the plan is read for
     `is_failed_build`, also set `qa_incomplete` and `build_succeeded = False`.
     In the failure branch use the message "QA did not approve the build —
     needs attention" and pass `data={"review_reason": "qa_rejected"}` in the
     `TaskProgress`. Import through the `.agent_service` block.
   - `agent_service.py`: re-export the predicate; in `_update_plan_status`
     (about line 647), a FAILED phase on such a plan gets `qa_rejected`.
   - `agent_emit.py` (about line 325): `progress.data["review_reason"]`, when
     present, wins over `phase_to_review_reason`.
   - `completion_orchestration.py`: add `_qa_did_not_approve(spec_dir)`, and
     after the evidence gate, before `if is_terminal`, downgrade a completed
     build the same way, writing control `human_review` / `qa_rejected`
     (`updated_by="qa_gate"`). This is the cluster path's gate. Store the sent
     status, tagged `:qa` on a rejection, in `.terminal_completion_emitted`.
     Keep the tag on a later status other than `completed`. Skip when the
     new mark matches, or when neither side carries the tag.
     Correct the Factory#2586 comment above the merger call.
   - `agent_emit.py`, `_parse_phase_event`: drop `review_reason`.
   - `apps/backend/plan_progress.py` and `core/workspace_fetch.py`: add
     `qa_incomplete` to `PLAN_PROGRESS_KEYS` and `_PLAN_VERDICT_KEYS`.
   Verify: the server tests in `tests/test_qa_rejected_not_completed.py`.
   Deps: 1
   Traps: `task_phase` must keep importing nothing from `agent_service`.
3. `CHANGELOG.md`, `[Unreleased]` / `Fixed`: one entry for #2499.
   Verify: read the diff.
   Deps: 2
   Traps: none

## Tests

Through `t2.sh` (temporary HOME), one process at a time:

- `tests/test_qa_rejected_not_completed.py`: new, 21 cases. All pass on the
  trial copy. On current `dev` 19 fail (some only because they seed the new
  key); `[no-rejection]` and the branch-push precedence test pass, as they
  guard present behaviour.
- Related existing files, those that name a changed module or function.
  Root `tests/`, 112 files (the new one among them): 1579 passed.
  `apps/web-server/tests`, 43 files,
  with `--asyncio-mode=auto`: 980 passed, 1 skipped.
- `ruff check` and `ruff format --check` on the changed files.

## Rollback

Revert the commit. A plan that already holds `qa_incomplete` is then ignored,
but the old code counts the key in the approval hash, so such a task may need
approval again. New completion markers still suppress a re-send.

## Deviations

- Step 2: `process_monitor.py` imports `is_qa_incomplete` from `task_phase`, where
  it is defined, instead of through `agent_service`, which mypy refuses.

## Evidence

- 1 red: `pytest tests/test_qa_rejected_not_completed.py` on dev → 19 failed, 2 passed
- 1: `pytest tests/test_qa_rejected_not_completed.py` → 21 passed
- 1: `pytest -n 4` on the related root tests → 2493 passed, 3 skipped, 1 xpassed
- 2: `pytest --asyncio-mode=auto -n 4 tests` in apps/web-server → 2855 passed, 1 skipped
- 2: `cq_ratchet.py --base origin/dev` for ruff and mypy → 0 regressed
- 3: CHANGELOG.md
- O1: `pytest tests/test_qa_rejected_not_completed.py` → 21 passed
- O2: `pytest tests/test_qa_rejected_not_completed.py` → 21 passed
- O3: `pytest tests/test_qa_rejected_not_completed.py` → 21 passed

## Review triage

- agy-plan r1: 3 findings
- agy-plan r1 F1 no test for the success notification or for branch_push_failed winning over qa_rejected => fixed (tests/test_qa_rejected_not_completed.py: the monitor test sets a notify user and expects only task_failed; test_branch_push_failure_wins_over_the_qa_rejection)
- agy-plan r1 F2 sync_plan_to_source failure ignored, so a rejected worktree build could exit 0 with a stale source plan => fixed (apps/backend/cli/build_commands.py: exits 1 when the source spec differs and the copy returned False; test_verdict_that_cannot_reach_the_source_plan_does_not_exit_0)
- agy-plan r1 F3 no-merger-landing only inferred from the side-effects marker => fixed (tests/test_qa_rejected_not_completed.py: the monitor, Job and branch-push tests assert merger.process_one is not called)
- agy-diff r1: 1 finding
- agy-diff r1 F1 the import differs from step 2 and is not recorded => fixed (plan/2026-12-25-2499-qa-rejected-not-completed.md)
