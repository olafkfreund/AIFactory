---
status: approved
issue: 2666
spec: spec/2027-01-01-2666-long-build-push.md
tiers:
  1: "heavy — keeps the only copy of finished work; classifies credential failures"
  2: "heavy — the server pushes untrusted input with a credential"
  3: "heavy — decides the state, the event and the hand-over of every build"
  4: "heavy — restart, and a new start during a delivery"
  5: "heavy — a wrong resume point loses work silently"
  6: "heavy — a request can now start a delivery"
  7: "light — one reason in the portal, existing type check and tests"
  8: "light — documentation and changelog"
reviewers:
  - codex (plan)   # done, see the triage
  - codex (diff)   # another provider; security and delivery
files:
  - apps/web-server/server/services/job_state_store.py
  - docs/docs/compliance/autonomy-matrix.md
  - docs/static/compliance/autonomy-matrix.json
  - tests/test_qa_rejected_not_completed.py
  - tests/test_github_env.py
  - apps/backend/core/git_retry.py
  - tests/test_build_backend_kubejob.py
  - intent/2027-01-01-2666-long-build-push.md
  - spec/2027-01-01-2666-long-build-push.md
  - plan/2027-01-01-2666-long-build-push.md
  - apps/backend/core/workspace_fetch.py
  - apps/backend/agents/coder.py   # shared with aif-answers and aif-gates
  - apps/web-server/server/services/branch_delivery.py   # new
  - apps/web-server/server/services/completion_orchestration.py
  - apps/web-server/server/services/completion.py
  - apps/web-server/server/services/agent_service.py
  - apps/web-server/server/services/agent_kubejob.py
  - apps/web-server/server/services/build_backend.py
  - apps/web-server/server/services/github_app.py   # comment only
  - apps/web-server/server/routes/pr.py
  - apps/web-server/tests/test_branch_delivery.py   # new
  - apps/web-server/tests/test_qa_gate.py
  - apps/web-server/tests/test_unreadable_control.py
  - tests/test_workspace_fetch.py
  - tests/test_ask_human_pause.py
  - tests/test_question_checkpoint_git.py
  - apps/frontend-web/src/shared/types/task.ts
  - apps/frontend-web/src/shared/constants/task.ts
  - apps/frontend-web/src/shared/i18n/locales/*/tasks.json
  - apps/frontend-web/src/stores/__tests__/review-reason.test.ts
  - docs/docs/task-lifecycle.md
  - CHANGELOG.md
dependencies: []
---

# Plan: deliver the branch of a long build from the server

A build Job gets a GitHub token once and it expires after at most one hour. When the Job cannot push, it puts a git
bundle of its branch into the object store. The server delivers it with the token that a new Job would get.

Approved decisions:

- **Bundle:** `git bundle create <file> <branch> --not --remotes=origin`, at most 100 MiB, key `build-bundle/<run id>`
  (built as the `build-push-failed` key is). Uploaded before the report.
- **Report:** always written, on the existing key `build-push-failed/<run id>.json`: `{pushed: <sha>}`, or `branch`,
  `reason`, `at`, `kind` (`expired`, `network`, `refused`), `kept`, `sha`. Missing or unreadable means "not known yet",
  never success.
- **Record:** `build_delivery.json` in the task's folder, written at dispatch: run id, `start_sha`, `state` (`building`,
  `settling`, `delivered`, `failed`), tries, next time. `settling` is written before the job row becomes `done`. While
  it is `settling`, a new start is refused. No file (older task) means today's behaviour.
- **Untrusted input:** branch name only from `task_branch.recorded_branch`; an empty bare repository in a temporary
  folder; read the bundle header, then `git index-pack --stdin --fix-thin --strict --max-input-size`; no checkout; the
  tip must descend from `start_sha`; plain push, never forced; never the base or the default branch. One delivery at a
  time in the server; git under `sh -c 'ulimit -v 1 GiB; ulimit -f 200 MiB; exec git ...'` with a time limit.
- **No content policy check:** the Job could push the same content with its own token, so the bundle adds no right.
- **Token:** the one from `runner_github_env(project_path)`, through `use_github_token` and `authed_push_url`. Never in
  argv, a URL or a log.
- **Automatic** for `expired` and `network`. A `refused` push keeps its bundle and its own message.
- **Tries:** at once, then after 1, 2, 4 and 5 minutes. During that time `in_progress` and no end event.
- **Final failure:** `human_review` / `branch_push_failed`; event `failed`. `reviewDetail` and `halt_reason` get the same
  text: a sentence per category, whether a copy was kept, and git's first line through `factory_common.secrets.redact`.
- **By hand:** the create-pr route delivers a kept branch first, after the pause check and the QA gate for the imported
  commit. No new route.
- **LFS:** nothing is kept when a changed file is an LFS pointer, with a clear reason.
- **Limits:** a killed Job loses its work as today. `build` objects have no end date in the store.
- CFactory's three changes (spec, section 6) are made now as its own issue and released together.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 a build that ends after its token expired delivers its branch | `test_branch_delivery.py`, real git repositories | pre-merge |
| O1 the same in the cluster | a build of more than one hour; the branch is on GitHub | post-merge |
| O2 a finished build that could not push is kept and delivered later, also after a restart | `test_branch_delivery.py`: new service object, store timeout, bundle without report, second start | pre-merge |
| O3 a final failure shows the push and the reason, and the card leaves `dispatched` | tests through both status writers and the sent event | pre-merge |
| O3 the card itself, with the CFactory change | a card in CFactory after a refused push | post-merge |
| O4 a question after the token expired keeps its work | `test_question_checkpoint_git.py`, `test_branch_delivery.py` | pre-merge |
| O5 only new commits on the one expected branch | one refusal test per rule in `test_branch_delivery.py`, also by hand | pre-merge |
| O6 other refusals keep their message | `test_workspace_fetch.py`: 403, protected branch, network | pre-merge |

## Steps

Each step starts with its test, shown red.

1. `apps/backend/core/workspace_fetch.py` (`maybe_push_workspace_branch` 170-286, `_push_failure` 700,
   `maybe_fetch_push_failure` 726): add `keep_branch()`, which makes and uploads the bundle and then writes the report.
   Write `{pushed: <sha>}` after a good push. Add the classification of the git message → verify by `pytest
   tests/test_workspace_fetch.py tests/test_lfs_push_sites.py tests/test_quiesce_before_push.py
   tests/test_git_argv_credential_backend.py`
   Deps: none
   Traps: nothing here may raise, or a green build becomes red. An empty bundle makes git exit 128: nothing was built,
   so `kept` is false. The report is at most 4 KiB. `maybe_fetch_push_failure` must not read `{pushed}` as a failure, and
   must tell "no report" from "could not read". `git push` times out with an exception, not an exit code: `network`.
2. New `apps/web-server/server/services/branch_delivery.py`: the record (read, atomic write) and `deliver()` as in the
   spec, with one lock for the server and a `before_push(sha)` check that the caller can pass → verify by `pytest
   apps/web-server/tests/test_branch_delivery.py`
   Deps: 1
   Traps: git calls block, so call it in a thread. `get_bytes(max_bytes=...)` for the limit. Use `child_env()` and
   `retry_network`. A 401 on the server is temporary (the refresh can be late); a 403 or a non-fast-forward is final.
   Test an unrelated but valid history with no branch on origin.
3. `completion_orchestration.py` (369-433, 510-575), `completion.py` (`emit_terminal_completion` 1232),
   `agent_service.py` (`_update_plan_status` 729-737), `agent_kubejob.py` (`_on_kubejob_build_done` 463): settle the
   record first. Delivered → go on as a normal completion; not known yet or try again → write `in_progress`, send
   nothing, record nothing; final → return `failed` with the reason. Tag `:push` on the fire-once marker, in the emit
   block and in `_event_due` → verify by `pytest apps/web-server/tests/test_qa_gate.py
   apps/web-server/tests/test_unreadable_control.py apps/web-server/tests/test_branch_delivery.py`
   Deps: 2
   Traps: `run_terminal_completion` runs twice per build, the second time from `_update_plan_status`. The QA gate and
   the evidence gate must still run after a delivery. `test_push_failure_marker_parks_task_for_review` expects the
   return value `human_review`, which is the bug; change it to `failed`. An unreadable control file must still be
   respected. Planning-only Jobs push nothing and write no report: no record for them.
4. `build_backend.py` (`dispatch` 1663, beside `.qa_evidence_run`; `_done` 2184): write the record with the HEAD of the
   work folder as `start_sha`, remove `build_push_failed.json`; write `settling` before the row becomes `done`.
   `agent_service.py` (`start_task_execution`, before admission) and `agent_kubejob.py` (`_start_build_unit` 739, for the
   queue): refuse while `settling`. `agent_kubejob.py`: each fourth tick, run the completion for records that are
   `settling` and due → verify by `pytest apps/web-server/tests/test_branch_delivery.py`
   Deps: 3
   Traps: a dispatch that fails must put the old record back or remove the new one. The normal completion and the loop
   must not run for the same task at once. A failed, killed or stopped Job stays `building` and must not block a start.
   Gaps between tries stay under the 600 seconds of `reap_abandoned_tasks`. Test a second start while the first delivery
   is blocked, and after a restart.
5. `apps/backend/agents/coder.py` (`_checkpoint_question_branch` 335-421): on a failed push call `keep_branch()`; raise
   only when nothing was kept, with the reason. `agent_kubejob.py`, pause branch: deliver before the question is
   announced. `build_backend._fetch_question_wip` (1412): deliver a kept checkpoint first, then check that the fetched
   branch contains the delivered commit; otherwise `BuildBackendUnavailableError` with the reason → verify by `pytest
   tests/test_ask_human_pause.py tests/test_question_checkpoint_git.py apps/web-server/tests/test_branch_delivery.py`
   Deps: 4
   Traps: `push=False` (parallel waves) stays as it is. Without `WORKSPACE_URI` nothing can be kept: raise as today.
   The refusal of step 4 must not block the start after an answer: a pause ends `settling`. aif-answers and aif-gates
   also edit `coder.py`; change only this function.
6. `apps/web-server/server/routes/pr.py` (`create_pr_from_task` 145): deliver a kept branch of any kind, with
   `require_unpaused` and `qa_gate.check(spec_dir, sha)` as the check before the push; return the reason when it is
   refused or fails; after success run the completion in the background → verify by `pytest
   apps/web-server/tests/test_branch_delivery.py apps/web-server/tests/test_approve_fetches_branch.py`
   Deps: 3
   Traps: the route already requires project membership; keep the delivery after that check. A refused request leaves
   origin unchanged: test it. The PR endgame can wait for a review for a long time, so never await the completion inside
   the request.
7. Portal: add `branch_push_failed` to `ReviewReason`, the badges, the translations and `REVIEW_REASONS_WITH_DETAIL` →
   verify by the type check and `review-reason.test.ts`
   Deps: 3
   Traps: `showsMergeReview` stays true for it, because Create pull request is the way to deliver by hand.
8. `docs/docs/task-lifecycle.md`, `CHANGELOG.md` under Unreleased, and the outdated comment above `refresh_loop` in
   `github_app.py` → verify by reading
   Deps: 1, 2, 3, 4, 5, 6, 7

## Post-merge

1. The build image and the server image are released together. An old Job with a new server works as today.
2. Run one build of more than one hour; the branch is on GitHub and the card goes on.
3. Release CFactory's change together with this one, then check a card after a refused push: `failed`, with the reason.
4. Owner: decide on a rule in factory-gitops that deletes `role=build` objects. Today they stay for ever.

## Tests

With a temporary home in memory and at most 8 workers: the files named in the steps, then `ruff check apps/backend
apps/web-server scripts tests` and `ruff format --check` on the changed files. The manager runs the full suite.

## Rollback

Revert the commit and release. Kept bundles stay in the object store and are ignored. The new file in the task's
folder (`build_delivery.json`) is ignored too. Nothing is migrated. A task that is `settling` at that moment must be
started again.

## Deviations

- Step 1: the test for a network message is shared with `retry_network`, so `apps/backend/core/git_retry.py` got a small
  public function, `is_network_error`. The file was not in the plan's list.
- Step 4: the dispatch tests are in `tests/test_build_backend_kubejob.py`, where the fake cluster is. The file was not in
  the plan's list.
- Step 4: up to six server pods share the task's folder, so a guard in one process is not enough against a double
  completion. A file lock in the task's folder (`.build_delivery.lock`) does it. Checked in factory-gitops cdd6bd43:
  the folder is on the volume `aifactory-data`, `local-path` and `ReadWriteOnce`. Such a volume is a directory on one
  node, so all server pods run on that node, under one kernel, and `flock` holds between them. Not tested in the live
  cluster. Without a working lock nothing starts, ends or is delivered for the task, and an error is logged. If the
  volume moves to another storage class, check this again.
- Step 2: when a push fails, the server looks at origin again. If the commit is there, another server was faster, and
  the delivery counts as done. Create pull request delivers without the file lock, so this can happen today.
- Step 2: "one delivery at a time" holds for each server pod, not for all pods together.
- Step 2: the memory and file size limits apply to the git calls that read the bundle and to the push. `ls-remote` and
  the fetch from origin have only the time limit.
- Step 4: the record has one more state, `paused`, and the fields `checkpoint` and `finished`. They tell a question
  from a finished build, and a delivered build from one whose completion still has to run.
- Step 6: the request does not start the completion itself. The loop that looks for unfinished builds runs it, so it
  also survives a restart.

- Steps 2 to 6, after the diff review: origin decides. A run is `delivered` only when the task branch on GitHub holds
  the reported commit. Without a report (an older build image) the branch must have moved since the dispatch and contain
  the start commit. The record has origin's commit at the dispatch (`origin_tip`) for that. If GitHub could not be asked
  then, there is no proof: the normal tries, then `failed` with the reason. This is one more look at GitHub per start.
- Step 4: a start, the end of a run and a delivery by hand take the same file lock. A start is refused until the earlier
  run's end is recorded, not only while it is `settling`. The Job's own run id must be the recorded one before the row
  becomes `done`.
- Step 3: an unexpected error in the completion is tried again like a failed delivery, and then recorded as `failed`. It
  was recorded as `completed` before. For a build without a record it is `failed` at once.
- Step 3: `_finish_kubejob_build` became the function `_finish_build`. The queue, the usage report and the next
  delegated step run after the lock is free, because the queue can start the same task again.
- Tests outside the plan's list: `tests/test_qa_rejected_not_completed.py` expected `human_review` after a failed push.
  `tests/test_github_env.py` lists every allowed use of `runner_github_env`; the use in `branch_delivery.py` is added.
- Step 4: the row in the job table names the run of its Job, and `mark_terminal` in `job_state_store.py` changes the row
  only while it still runs that run. The file was not in the plan's list.
- Step 5: a checkpoint whose report could not be written asks its question when the commit is on origin or the bundle is
  stored. The server looks for it before the resume.
- Limit, not changed here: Create pull request and a new start can use the shared clone at the same time. Only the
  delivery of a kept branch takes the file lock, not the whole request. This race is older than this change.
- Limit, not changed here: the end event has no stable id and is not stored before it is sent. A crash at the wrong
  moment can send it twice, or an unreachable CFactory can miss it until the next try. CFactory also polls.
- After the pull request's code scan: the file lock is opened and closed without `ExitStack`, and the rollback of a Job
  catches `Exception` and a cancelled request instead of every `BaseException`.

## Evidence

A "red" line is the new tests with only the named source file put back to its old state.

- 1: `pytest tests/test_workspace_fetch.py` and the other files of the step → passed, part of the 605
- 1 red: `pytest tests/test_workspace_fetch.py`, old `workspace_fetch.py` → 9 failed, 23 passed
- 2: `pytest -o asyncio_mode=auto apps/web-server/tests/test_branch_delivery.py` → 56 passed
- 2 red: `pytest apps/web-server/tests/test_branch_delivery.py`, before the module → ImportError: cannot import name 'branch_delivery'
- 2 red: `pytest apps/web-server/tests/test_branch_delivery.py`, before the fix for two servers → 2 failed, 32 passed
- 2 red: `pytest apps/web-server/tests/test_branch_delivery.py`, before the fixes of the diff review → 17 failed, 34 passed
- 4 red: `pytest tests/test_build_backend_kubejob.py tests/test_workspace_fetch.py tests/test_failed_build_reaches_the_task.py`, before the fixes of the diff review → 7 failed, 175 passed
- 2 red: `pytest apps/web-server/tests/test_branch_delivery.py`, before the second round of fixes → 6 failed, 50 passed
- 4 red: `pytest tests/test_build_backend_kubejob.py`, before the second round of fixes → 3 failed
- 5 red: `pytest tests/test_question_checkpoint_git.py`, before the second round of fixes → 2 failed
- 3: `pytest -o asyncio_mode=auto apps/web-server/tests` → 3148 passed
- 3 red: `pytest test_qa_gate.py test_unreadable_control.py test_branch_delivery.py`, old `completion_orchestration.py` and `agent_service.py` → 5 failed, 175 passed
- 4: `pytest tests/test_build_backend_kubejob.py` → 141 passed
- 4 red: `pytest tests/test_build_backend_kubejob.py`, old `build_backend.py` → 6 failed, 130 passed
- 4 red: `pytest apps/web-server/tests/test_branch_delivery.py`, old `agent_kubejob.py` → 2 failed, 28 passed
- 5: `pytest tests/test_question_checkpoint_git.py` → 33 passed
- 5 red: `pytest tests/test_question_checkpoint_git.py`, old `coder.py` → 3 failed, 28 passed
- 6: `pytest -o asyncio_mode=auto apps/web-server/tests/test_branch_delivery.py` → 56 passed
- 6 red: `pytest apps/web-server/tests/test_branch_delivery.py`, old `pr.py` → 1 failed, 29 passed
- 7: `vitest run` on review-reason, TaskCard, task-detail and shared → 124 passed; 1 file not loaded, as without the change
- 8: docs/docs/task-lifecycle.md
- O1: `pytest test_branch_delivery.py -k expired_token_is_delivered` → passed
- O2: `pytest test_branch_delivery.py -k "restart or store_timeout or without_its_report"` → passed
- O3: `pytest test_branch_delivery.py -k final_failure` → passed
- O4: `pytest tests/test_question_checkpoint_git.py` → 33 passed
- O5: `pytest test_branch_delivery.py -k "refused or not_overwritten or origin_alone"` → passed
- O6: `pytest tests/test_workspace_fetch.py -k push_failure_kind` → 6 passed

## Review triage

- codex-plan r1: 11 findings
- codex-plan r1 F1 the work exists only in the Job until the push fails => fixed (intent/2027-01-01-2666-long-build-push.md)
- codex-plan r1 F2 a missing or unreadable report could count as success => fixed (spec/2027-01-01-2666-long-build-push.md)
- codex-plan r1 F3 a new start can overtake an unfinished delivery => fixed (spec/2027-01-01-2666-long-build-push.md)
- codex-plan r1 F4 a valid but unrelated history could be delivered => fixed (spec/2027-01-01-2666-long-build-push.md)
- codex-plan r1 F5 no publication policy for the content of the bundle => rejected: the Job could push the same content with its own token, so the bundle adds no right; what the normal push leaves out stays out
- codex-plan r1 F6 delivery by hand pushed before the QA gate => fixed (spec/2027-01-01-2666-long-build-push.md)
- codex-plan r1 F7 a resume could continue without the delivered checkpoint => fixed (spec/2027-01-01-2666-long-build-push.md)
- codex-plan r1 F8 no limits on memory, time and the number of imports => fixed (spec/2027-01-01-2666-long-build-push.md)
- codex-plan r1 F9 size, LFS and retention limits were not stated => fixed (intent/2027-01-01-2666-long-build-push.md)
- codex-plan r1 F10 O3 depends on a change in CFactory => fixed (intent/2027-01-01-2666-long-build-push.md)
- codex-plan r1 F11 git's raw message could carry a secret to the card => fixed (spec/2027-01-01-2666-long-build-push.md)
- codex-diff r1: 16 findings
- codex-diff r1 F1 the Job's `pushed` was trusted, also when empty => fixed (apps/web-server/server/services/branch_delivery.py)
- codex-diff r1 F2 the end of an old Job could be written to a newer run => fixed (apps/web-server/server/services/build_backend.py)
- codex-diff r1 F3 a new start could overtake an unfinished completion => fixed (apps/web-server/server/services/agent_kubejob.py)
- codex-diff r1 F4 a start and a delivery by hand could run at once => fixed (apps/web-server/server/services/agent_kubejob.py)
- codex-diff r1 F5 a pause lost the need for its checkpoint after a crash => fixed (apps/web-server/server/services/branch_delivery.py)
- codex-diff r1 F6 a run was finished before its pause was written => fixed (apps/web-server/server/services/agent_kubejob.py)
- codex-diff r1 F7 Create pull request took an unreadable store for an empty one => fixed (apps/web-server/server/services/branch_delivery.py)
- codex-diff r1 F8 the end event is not durable and has no stable id => rejected: events worked this way before this change and CFactory also polls; written as a limit. A run is no longer finished when its status was not written
- codex-diff r1 F9 the event marker was not per run => fixed (apps/web-server/server/services/completion_orchestration.py)
- codex-diff r1 F10 the completion went on without a working lock => fixed (apps/web-server/server/services/branch_delivery.py)
- codex-diff r1 F11 the bundle header was not bounded => fixed (apps/web-server/server/services/branch_delivery.py)
- codex-diff r1 F12 the lock file could be a link and was truncated => fixed (apps/web-server/server/services/branch_delivery.py)
- codex-diff r1 F13 a token or unexpected error could end as completed => fixed (apps/web-server/server/services/agent_kubejob.py)
- codex-diff r1 F14 a refused planning start lost the earlier record => fixed (apps/web-server/server/services/build_backend.py)
- codex-diff r1 F15 a good build of an older image without a report would fail => fixed (apps/web-server/server/services/branch_delivery.py)
- codex-diff r1 F16 the encoded report could be longer than the server reads => fixed (apps/backend/core/workspace_fetch.py)
- codex-diff r2: 8 findings
- codex-diff r2 F1 [blocker] the run was lost between the record and the row => fixed (apps/web-server/server/services/job_state_store.py)
- codex-diff r2 F2 [blocker] an unreported checkpoint failed for good when GitHub was down at the pause => fixed (apps/web-server/server/services/branch_delivery.py)
- codex-diff r2 F3 [blocker] a commit date was taken as proof of delivery => fixed (apps/web-server/server/services/branch_delivery.py)
- codex-diff r2 F4 [blocker] a pushed checkpoint without its report failed the Job => fixed (apps/backend/agents/coder.py)
- codex-diff r2 F5 Create pull request and a new start can share the clone => rejected: this race is older than this change; written as a limit
- codex-diff r2 F6 a marker without a run id hid the next run's event => fixed (apps/web-server/server/services/completion_orchestration.py)
- codex-diff r2 F7 a rolled-back Job lost the earlier record => fixed (apps/web-server/server/services/build_backend.py)
- codex-diff r2 F8 files outside the approved list => fixed (plan/2027-01-01-2666-long-build-push.md)
