---
status: approved
issue: 2474
spec: spec/2026-12-24-2474-tfactory-specs-no-coder.md
tiers:
  1: "standard - one check at the admission point, with regression tests"
  2: "heavy - replay protection: a wrong rule sends a spec twice or drops an answer"
  3: "light - changelog and guide"
reviewers:
  - agy  # plan review; answer replay protection, checked before approval
  - agy  # diff review; provider other than the implementer
files:
  - intent/2026-12-24-2474-tfactory-specs-no-coder.md
  - spec/2026-12-24-2474-tfactory-specs-no-coder.md
  - plan/2026-12-24-2474-tfactory-specs-no-coder.md
  - apps/web-server/server/services/tfactory_route.py
  - apps/web-server/server/services/agent_service.py
  - apps/web-server/server/services/agent_kubejob.py
  - apps/web-server/server/services/agent_credential.py
  - apps/web-server/server/services/process_monitor.py
  - apps/web-server/server/routes/plan_approval.py
  - apps/web-server/server/routes/execution.py
  - apps/web-server/server/services/auto_fix_service.py
  - apps/web-server/server/services/question_answers.py
  - apps/backend/pfactory/tfactory_client.py
  - apps/web-server/tests/test_tfactory_never_coder.py
  - apps/web-server/tests/test_questions_api.py
  - apps/web-server/tests/test_start_task_tfactory_route.py
  - apps/web-server/tests/test_tfactory_handoff_record.py
  - apps/backend/pfactory/test_tfactory_verdict.py
  - guides/PFACTORY_TAG_TAXONOMY.md
  - CHANGELOG.md
dependencies: []
---

# Plan: no path starts the coder on a TFactory spec (#2474)

Approved decisions. Decided by the manager on the owner's pre-approval of
2026-12-23:

- One check, `refuse_tfactory_spec`. It refuses with 409 a spec that belongs to
  TFactory, or whose `requirements.json` cannot be read. A missing file starts
  as today. It is called at the top of `AgentService.start_task_execution`, in
  `_start_build_unit` (queue drains go straight there) and in the two retry
  functions that start `run.py` themselves.
- One reader, `tfactory_route`, shared with `start_task`.
- Auto-Fix records labels under `issue.labels`. `tfactory_route` reads them when
  `githubIssue` and `metadata` give no label result. `classify_requirements` and
  Auto-Fix's writer are not changed, so governance and priority of other specs
  do not move. Specs imported before this change are covered.
- A queued build refused at drain is dropped and its `queued` card is set to
  `backlog`. Recover and plan approval say why nothing was restarted. A refused
  auto-start after spec creation sets the card to `backlog`, not completed.
- Only Start (also used by answered questions) hands over. Other paths refuse.
- An answer is delivered when the hand-over was sent. A failed send is retried
  with the checker's doubling delay, with no attempt limit.
- Replay protection uses an identity, not file times. `write_handoff_record`
  gives every write a new `record_id`. The claim keeps the id it saw
  (`_launch_previous_handoff`). A replay counts as sent only when the record
  says `sent: true`, has a `record_id` different from that one, and the spec
  belongs to TFactory. A record without `record_id` is not proof.
- A server stop between the send and the record write sends the spec once more.
  Accepted: closing it needs an idempotency key in TFactory.
- Not changed: QA fixer (apply correction), Send to TFactory, Copilot
  assignment, task status after a delivered answer, from-plan (writes no
  labels). The hand-over payload carries no answer text.

Where each importer writes labels in `requirements.json`:

| Writer | Labels at |
|---|---|
| from-issue (`routes/from_issue.py`) | `githubIssue.labels` |
| GitHub import (`routes/github.py`) | `githubIssue.labels` |
| Task create (`routes/tasks.py`, `routes/projects.py`) | `metadata.labels`, only if the client sends them |
| Auto-Fix (`services/auto_fix_service.py`) | `issue.labels` (the only one the classifier does not read) |
| from-plan, create-and-run (`routes/execution.py`) | none |

The table of every starter, today and after, is in the spec.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 No web-server path starts the coder on a TFactory spec | `test_coder_refused`, `test_unreadable_labels_refuse`, `test_durable_admission_refused_before_the_store`, `test_queue_drain`, `test_refused_approval_resume_says_why`, `test_recover_does_not_restart_the_coder`, `test_refused_auto_fix_leaves_no_queue_item`, `test_auto_fix_import_of_a_tfactory_issue_never_starts_the_coder`, `test_a_relabelled_spec_is_not_retried`, `test_refused_auto_start_is_not_recorded_completed`, `test_without_the_backend_client_nothing_runs_on_a_tfactory_spec`, `test_coder_specs_still_start`, `test_issue_labels_do_not_override_the_github_labels` | pre-merge |
| O2 One answer, at most one recorded hand-over that worked | `test_answer_handed_to_tfactory_is_sent_once` (also the failed send: stays `inboxed`, sent again), `test_handover_is_not_resent_after_a_lost_receipt`, `test_retained_claim_is_replayed_unless_handed_over` (coder spec, failed send, record from before the claim, record without id, crash before the record, unreadable labels) | pre-merge |

## Steps

All pytest commands use `-o asyncio_mode=auto`. `$T` is
`apps/web-server/tests`.

1. Refuse every coder start. Deps: none.
   - Add `services/tfactory_route.py`: `tfactory_route(spec_dir)` returns
     `(requirements, classification)` or `None` and raises
     `OSError`/`ValueError`. It falls back to `issue.labels`.
     `refuse_tfactory_spec(spec_dir)` raises `SpecRoutingError` (409).
     `coder_allowed(spec_dir)` is the same check as a bool.
   - `agent_service.start_task_execution`: call `refuse_tfactory_spec` first.
   - `execution.start_task`: use `tfactory_route`; keep its hand-over block.
     A missing backend client on a TFactory spec answers 503 and starts
     nothing: without a plan file Start runs the spec creation, which goes on
     to the coder and does not pass admission.
   - `execution.recover_task`: set `auto_restart_error = e.detail`.
   - `agent_kubejob._start_build_unit`: refuse after the approval check. Set a
     `queued` card to `backlog`, then raise.
   - `plan_approval.approve_plan`: add `e.detail` to the response message.
   - `auto_fix_service._queued`: take the item back on `SpecRoutingError`.
   - `agent_credential._retry_task_with_fallback_model` and
     `_retry_task_with_profile`: return `None` unless `coder_allowed`. For a
     spec creation `spec_id` is `None`; the spec then comes from the task id.
   - `process_monitor`, auto-start after spec creation: on `SpecRoutingError`
     set `backlog`.
   - `test_without_the_backend_client_the_coder_starts` becomes
     `test_without_the_backend_client_nothing_runs_on_a_tfactory_spec`. It
     hides the client module, with and without a plan file: a coder spec
     starts, a TFactory spec answers 503.
   - Check: `pytest $T/test_tfactory_never_coder.py
     $T/test_start_task_tfactory_route.py $T/test_agent_service_failover.py`.
2. Deliver a handed-over answer once. Deps: 1.
   - `tfactory_client.write_handoff_record`: add `record_id` (uuid4 hex) to
     every write. Tests that compare the whole record drop that key first
     (`test_tfactory_handoff_record.py`, `test_start_task_tfactory_route.py`,
     `test_tfactory_verdict.py`).
   - `question_answers`: save `_launch_previous_handoff` with the claim and
     drop it with the claim. `_admit_delivery`: `routed_to == "tfactory"` with
     `transport["sent"] is True` finishes the delivery.
     `_handed_over_since(spec_dir, claim)` runs first in `_admitted`, and
     before a claim is dropped after a failed start: the start can fail after
     the hand-over was sent. An
     unreadable record or unreadable labels mean "not handed over".
   - red: `pytest $T/test_questions_api.py -k "handed_to_tfactory or
     not_resent"` fails before this step (3 failed).
   - Check: `pytest $T/test_questions_api.py $T/test_tfactory_handoff_record.py
     $T/test_start_task_tfactory_route.py
     apps/backend/pfactory/test_tfactory_verdict.py`.
3. Documentation. Deps: 1, 2.
   - `CHANGELOG.md` under Unreleased, Fixed.
   - `guides/PFACTORY_TAG_TAXONOMY.md`, "Outbound TFactory transport".
   - Check: read the diff.

## Tests

Run with a temporary HOME. Also run with
`DATABASE_URL=postgresql+asyncpg://nobody@127.0.0.1:1/none`; compare failures
with origin/dev. Run `tests/audit`. Do not run `tests/helm`.

Trial counts (cases): `test_tfactory_never_coder.py` 19,
`test_questions_api.py` 39, `test_start_task_tfactory_route.py` 13,
`test_tfactory_handoff_record.py` 26.

## Merge notes

origin/dev has #2472. Only `CHANGELOG.md` did not apply there in the trial: keep
both lines. #2448 and #2471 also touch `plan_approval.py`.

## Rollback

Revert the commit. No schema changes. The extra `record_id` key and claim field
are ignored by the old code.

## Deviations

## Evidence

- 1 red: `pytest` over the four test files of steps 1 and 2 in apps/web-server with the code of dev → 22 failed, 79 passed
- 1: 52369327
- 1: `pytest --asyncio-mode=auto tests` in apps/web-server → 2787 passed, 1 skipped
- 1: `pytest` over the files in tests/ about start, recover, Auto-Fix, import and delegation, and tests/audit, with an unreachable DATABASE_URL → 1741 passed, 4 skipped, 2 failed (test_security_event_coverage: the same two fail in the same run on dev, and pass alone on both)
- 2 red: `pytest` over the four test files of steps 1 and 2 in apps/web-server with the code of dev → 22 failed, 79 passed
- 2: 52369327
- 2: `pytest pfactory/test_*.py` in apps/backend → 101 passed
- 3: CHANGELOG.md
- 3: guides/PFACTORY_TAG_TAXONOMY.md
- O1: `pytest --asyncio-mode=auto tests/test_tfactory_never_coder.py tests/test_start_task_tfactory_route.py tests/test_questions_api.py` → 75 passed
- O2: `pytest --asyncio-mode=auto tests/test_tfactory_never_coder.py tests/test_start_task_tfactory_route.py tests/test_questions_api.py` → 75 passed

## Review triage

- agy-plan r1: 7 findings
- agy-plan r1 F1 [blocker] Auto-Fix records its labels where the check does not look => fixed (spec/2026-12-24-2474-tfactory-specs-no-coder.md)
- agy-plan r1 F2 a test file is missing from files, and one test hides the client module => fixed (spec/2026-12-24-2474-tfactory-specs-no-coder.md)
- agy-plan r1 F3 replay protection relies on file times => fixed (spec/2026-12-24-2474-tfactory-specs-no-coder.md)
- agy-plan r1 F4 unreadable labels could stop the replay check before it looks for a running coder => rejected: the error was already caught there, and a test now holds it
- agy-plan r1 F5 the model and profile retries start run.py without the check => fixed (spec/2026-12-24-2474-tfactory-specs-no-coder.md)
- agy-plan r1 F6 a refused start after spec creation is recorded as completed => fixed (spec/2026-12-24-2474-tfactory-specs-no-coder.md)
- agy-plan r1 F7 the O2 row names no test for a failed send => fixed (spec/2026-12-24-2474-tfactory-specs-no-coder.md)
- agy-plan r2: 3 findings
- agy-plan r2 F1 [blocker] without the client module a TFactory spec without a plan file still reaches the coder => fixed (apps/web-server/server/routes/execution.py)
- agy-plan r2 F2 a start that fails after the hand-over drops the claim and sends again => fixed (apps/web-server/server/services/question_answers.py)
- agy-plan r2 F3 the retry of a spec creation has no spec id => fixed (apps/web-server/server/services/agent_credential.py)
- agy-diff r1: 1 finding
- agy-diff r1 F1 the O1 row names a test that was renamed => fixed (plan/2026-12-24-2474-tfactory-specs-no-coder.md)
