---
status: draft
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
  - apps/web-server/server/routes/plan_approval.py
  - apps/web-server/server/routes/execution.py
  - apps/web-server/server/services/auto_fix_service.py
  - apps/web-server/server/services/question_answers.py
  - apps/web-server/tests/test_tfactory_never_coder.py
  - apps/web-server/tests/test_questions_api.py
  - guides/PFACTORY_TAG_TAXONOMY.md
  - CHANGELOG.md
dependencies: []
---

# Plan: no path starts the coder on a TFactory spec (#2474)

Approved decisions, decided by the manager on the owner's pre-approval of
2026-12-23:

- One check, `refuse_tfactory_spec`. It refuses with 409 a spec that belongs to
  TFactory, or whose `requirements.json` cannot be read. A missing file starts
  as today. Called at the top of `AgentService.start_task_execution` (admission)
  and in `_start_build_unit` (the queue drains go straight there).
- A queued build refused at drain is dropped and its `queued` card is set to
  `backlog`. Recover and plan approval say why nothing was restarted.
- One label reader, `tfactory_route`, shared with `start_task`.
- Only Start (also used by answered questions) hands over. Other paths refuse.
- An answer is delivered when the hand-over was sent. A failed send is retried
  with the checker's doubling delay, with no attempt limit. A send recorded
  after the claim is not repeated.
- Not changed: QA fixer (apply correction), Send to TFactory, Copilot
  assignment, task status after a delivered answer, from-plan (writes no
  labels). The hand-over payload carries no answer text, so TFactory does not
  see a delivered answer.

The table of every starter, today and after, is in the spec.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 No path starts the coder on a TFactory spec | `test_coder_refused`, `test_unreadable_labels_refuse`, `test_durable_admission_refused_before_the_store`, `test_queue_drain`, `test_refused_approval_resume_says_why`, `test_recover_does_not_restart_the_coder`, `test_refused_auto_fix_leaves_no_queue_item`, `test_coder_specs_still_start` | pre-merge |
| O2 One answer, at most one hand-over that worked | `test_answer_handed_to_tfactory_is_sent_once`, `test_handover_is_not_resent_after_a_lost_receipt`, `test_retained_claim_is_replayed_unless_handed_over` | pre-merge |

## Steps

1. Refuse at admission. Deps: none.
   - Add `services/tfactory_route.py`: `tfactory_route(spec_dir)` returns
     `(requirements, classification)` or `None`, raises `OSError`/`ValueError`;
     `refuse_tfactory_spec(spec_dir)` raises `SpecRoutingError` (409).
   - `agent_service.start_task_execution`: call
     `refuse_tfactory_spec(spec_dir_for(project_path, spec_id))` first.
   - `execution.start_task`: use `tfactory_route`; keep its hand-over block and
     its 409 text. `recover_task`: catch `SpecRoutingError` and set
     `auto_restart_error = e.detail`.
   - `agent_kubejob._start_build_unit`: call `refuse_tfactory_spec` after the
     approval check. On refusal set a `queued` card to `backlog`, then raise.
   - `plan_approval.approve_plan`: catch `SpecRoutingError` around the restart
     and add `e.detail` to the response message.
   - `auto_fix_service._queued`: also take the item back on `SpecRoutingError`.
   - Check: `pytest apps/web-server/tests/test_tfactory_never_coder.py
     apps/web-server/tests/test_start_task_tfactory_route.py -o asyncio_mode=auto`.
2. Deliver a handed-over answer once. Deps: 1.
   - `question_answers._admit_delivery`: `routed_to == "tfactory"` with
     `transport["sent"] is True` finishes the delivery.
   - Add `_handed_over_since(spec_dir, claimed_at)` and use it first in
     `_admitted`: record newer than the claim (1 s slack), `sent` true, and
     `tfactory_route` not `None`.
   - Check: `pytest apps/web-server/tests/test_questions_api.py -o asyncio_mode=auto`.
3. Documentation. Deps: 1, 2.
   - `CHANGELOG.md` under Unreleased, Fixed.
   - `guides/PFACTORY_TAG_TAXONOMY.md`, "Outbound TFactory transport": which
     paths hand over and which refuse.

## Tests

Run with a temporary HOME. Also run with
`DATABASE_URL=postgresql+asyncpg://nobody@127.0.0.1:1/none`; compare failures
with origin/dev. Run `tests/audit`. Do not run `tests/helm`.

## Rollback

Revert the commit. No data or schema changes.

## Deviations

## Evidence

## Review triage
