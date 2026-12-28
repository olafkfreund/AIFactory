---
status: approved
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
the first one's TTL. The same when storing the Job ref fails and the rollback
delete does not answer 404 or succeed. A card that cannot be written is logged;
the dispatch error still reaches the caller.

**One delivery.** `create_from_issue` takes the existing cross-replica claim
`agent_service.claim_fixer(f"{project_id}#issue-{number}")` after the issue is
resolved and before the duplicate lookup, and holds it until the start returns.
So two deliveries of one issue, first or retried, on one or two replicas, give
one spec and one build. The key is not a task id, so `admit` is not blocked. The
repo is not in the key: it is optional in a request, so a delivery with it and
one without would miss each other. A claim not granted (held, or the store is
down) is a 503, which the poller retries. Without an integer issue number there
is no duplicate check and no claim.

`_start_build` runs under that claim and checks the records, the control status
among them, before it starts, on the first start and on a retry.

Spec ids can come back: `specs/.counter` lives in `specs/` and goes with it.
So the first start of a new spec ignores old job rows and worktrees; it only
skips a running or queued task, or a record in its own spec dir.

**Which spec.** `_find_existing_spec` compares the repo ignoring case, because
from-issue stores the declared spelling. When several specs match one issue, a
started one wins over an earlier lost one, for the dedup and for the poller.

**Retry.** In the dedup branch, a spec that from-issue wrote
(`requirements.source == "rfc0011-intake"`) with no file or status record goes
to `_start_build` with the stored `skipPlanning` and `base_branch`, after the
availability check for the stored agent. The response shape does not change.

**Poller.** `intake_poller._build_exists` looks up the spec for this repo,
spelled as from-issue spells the poller's request (`_declared_ref(cfg)`, then
`_check_declared_repo`), and answers False for a lost start, so the existing
self-heal re-queues it. With no spec for this repo, any spec with that issue
number still counts, as before: a renamed or transferred repo's spec carries
the old name. When it cannot tell (repo refused with 400, control
record unreadable) it logs and answers True: never re-dispatch on a guess, and
never raise into the poll loop. It reads files only, not the job store.
`apps/backend/intake/poller.py` does not change.

**Siblings.** `from-plan` has no dedup: every call makes a new spec and starts
it, so it cannot report a lost build as accepted. There is no other from-spec
ingest route.

## Alternatives rejected

- A "started" marker or new column: the existing records are enough.
- Delete the spec when the start fails: loses the card, and does nothing when
  the process dies between the write and the start.
- A claim per task id around the start only: two first deliveries of a new issue
  mint two spec ids and take two claims, so they start two builds.
- Only fix the poller: a webhook or a manual retry would still be told success.

## Risks

- On the first poll after the release the self-heal starts every low or medium
  open issue the poller routed that is stuck today. Each costs one build.
- A start that is refused for good (no build backend, a Job create refused with
  403 or 422) is now retried on every poll, with no label and no comment; only
  the log shows it. Before, the second poll labelled the issue
  `factory:queued` and stopped. No build is started or paid for.
- A renamed or transferred repo: a redelivery by the webhook or a person under
  the new name still misses the old spec and builds again, as before. The
  self-heal does not.
- In a project with several repositories, a lost start that left no spec stays
  stuck when another repo has a spec with the same number, as before.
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
- A delivery during another one of the same issue answers 503, also for a
  duplicate that would only have been acknowledged. So does a duplicate while
  the job store is down.
- `_build_exists` does not ask the job store. A kubejob build that runs without
  `task_logs.json` or a plan is re-queued every grace period: the retry finds it
  live and starts nothing, so only the label churns. A kubejob stopped before
  writing either is re-queued once; the retry answers 409 and the issue is
  labelled failed. Neither starts a second build.
- A reused spec id whose first start failed before admission can meet the old
  row on retry and answer 409.
- The from-issue route now uses the job store once more. A store that is down
  answers 503 where admission would have failed anyway.
- The poller labels `factory:queued` on any `deduplicated` success, also for a
  stopped or failed build. Not changed here (intent, out of scope).

## Verification

- O1: `test_retry_starts_the_lost_build_once`,
  `test_retry_after_a_refused_kubejob_dispatch`, `test_a_failed_job_create`
  (403), `test_a_new_spec_ignores_an_old_row`,
  `test_retry_checks_the_stored_agent`, `test_a_failed_rollback` (404)
- O2: `test_a_respelled_or_renamed_repo_keeps_its_build`,
  `test_a_started_duplicate_spec_wins`,
  `test_retry_leaves_a_started_build_alone`,
  `test_retry_leaves_a_stopped_job_alone`,
  `test_another_paths_spec_is_not_started`, `test_a_failed_job_create` and
  `test_a_failed_rollback` (no answer),
  `test_a_record_written_before_the_claim_wins`
- O3: `test_two_retries_start_one_build`,
  `test_two_first_deliveries_start_one_build`, `test_no_claim_means_503`
- O4: `test_an_unreadable_store_starts_nothing`,
  `test_retry_with_unreadable_control_starts_nothing`
- O5: `test_retry_starts_the_lost_build_once`,
  `test_build_exists_asks_for_this_repo`,
  `test_build_exists_spells_the_repo_as_the_route`
