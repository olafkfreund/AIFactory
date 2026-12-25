---
status: draft
issue: 2496
intent: intent/2026-12-25-2496-retry-starts-lost-build.md
---

# Spec: a retried from-issue starts a build that never started

Decided by the manager on the owner's pre-approval of 2026-12-23.

## Design

**Proof of a start.** A build was started when any of these exists:

- in the spec dir, or in the task worktree's copy of it: `task_logs.json` or
  `implementation_plan.json`;
- a `status` in the control record (queued, stopped, failed, any);
- the task in this process's running set or queue, or a `queued`/`running`
  job row.

The bare worktree is not proof: a kubejob dispatch makes it before the Job
create. A job row that is `failed` with `spawn failed during admission` means
not started. Any other ended row with no record is neither: the retry answers
409, so the poller marks the issue failed and a person decides.

**A Job create with no clear answer.** When `create_namespaced_job` raises
anything but a 4xx other than 409, the Job may exist. `build_backend.dispatch`
then writes `human_review` on the card, so no retry starts a second Job after
the first one's TTL.

**One start.** `from_issue._start_build` takes the existing cross-replica claim
`agent_service.claim_fixer(f"{task_id}#start")`, checks the records, starts,
and releases. The key differs from the task id, so `admit` is not blocked. A
claim not granted (held, or the store is down) is a 503, which the poller
retries. The first start and the retry both pass through it.

Spec ids can come back: `specs/.counter` lives in `specs/` and goes with it.
So the first start of a new spec ignores old job rows and worktrees; it only
skips a running or queued task, or a record in its own spec dir.

**Retry.** In the dedup branch, a spec that from-issue wrote
(`requirements.source == "rfc0011-intake"`) with no file or status record goes
to `_start_build` with the stored `skipPlanning` and `base_branch`, after the
availability check for the stored agent. The response shape does not change.

**Poller.** `intake_poller._build_exists` looks up the spec for this repo (as
from-issue spells it) and answers False for such a spec, so the existing
self-heal re-queues it. An unreadable control record raises, which
the poller already treats as retry later. `apps/backend/intake/poller.py` does
not change: it labels `factory:queued` only after the route succeeds.

**Siblings.** `from-plan` has no dedup: every call makes a new spec and starts
it, so it cannot report a lost build as accepted. There is no other from-spec
ingest route.

## Alternatives rejected

- A "started" marker or new column: the existing records are enough.
- Delete the spec when the start fails: loses the card, and does nothing when
  the process dies between the write and the start.
- Claim in `create_from_issue` before the spec is written: same effect, but
  every test that fakes `_start_build` would then need a job store.
- Only fix the poller: a webhook or a manual retry would still be told success.

## Risks

- On the first poll after the release the self-heal starts every low or medium
  open issue the poller routed that is stuck today. Each costs one build.
- A record missed by the list above would allow a second build. A record
  wrongly counted only means a person presses Start.
- A spec made before control records existed, with no log, plan or job row,
  reads as never started. Only from-issue specs qualify, and only on a
  redelivery or self-heal.
- A kubejob create that failed for good (cluster unreachable) also pauses the
  card and is not retried.
- A crash between admission and launch leaves a `running` row. The retry
  answers success and starts nothing until the reaper fails the row; the
  poller's next self-heal then gets 409 and labels the issue failed.
- A second request that arrives before the first takes the claim (during the
  audit write) may start the build itself, with its own `auto_continue`. Still
  one build.
- A reused spec id whose first start failed before admission can meet the old
  row on retry and answer 409.
- The from-issue start now reads and writes the job store once more. A store
  that is down answers 503 where admission would have failed anyway.
- The poller labels `factory:queued` on any `deduplicated` success, also for a
  stopped or failed build. Not changed here (intent, out of scope).

## Verification

- O1: `test_retry_starts_the_lost_build_once`,
  `test_retry_after_a_refused_kubejob_dispatch`, `test_a_failed_job_create`
  (403), `test_a_new_spec_ignores_an_old_row`
- O2: `test_retry_leaves_a_started_build_alone`,
  `test_retry_leaves_a_stopped_job_alone`,
  `test_another_paths_spec_is_not_started`, `test_a_failed_job_create` (no
  answer), `test_a_record_written_before_the_claim_wins`
- O3: `test_two_retries_start_one_build`, `test_no_claim_means_503`
- O4: `test_an_unreadable_store_starts_nothing`,
  `test_retry_with_unreadable_control_starts_nothing`
- O5: `test_retry_starts_the_lost_build_once`,
  `test_build_exists_asks_for_this_repo`
