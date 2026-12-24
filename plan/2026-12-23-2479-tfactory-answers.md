---
status: draft
issue: 2479
spec: spec/2026-12-23-2479-tfactory-answers.md
tiers:
  1: "heavy - sends person-typed text to another service; secrets must not go with it"
  2: "light - changelog and guide"
reviewers:
  - agy (plan)  # secrets and untrusted text leaving the service
  - agy (diff)  # provider other than the implementer
files:
  - intent/2026-12-23-2479-tfactory-answers.md
  - spec/2026-12-23-2479-tfactory-answers.md
  - plan/2026-12-23-2479-tfactory-answers.md
  - apps/backend/pfactory/tfactory_client.py
  - apps/backend/pfactory/test_tfactory_answers.py
  - guides/PFACTORY_TAG_TAXONOMY.md
  - CHANGELOG.md
dependencies: []
---

# Plan: TFactory receives a person's answers (#2479)

Approved decisions. Decided by the manager on the owner's pre-approval of
2026-12-23:

- Answers travel in `spec_text`, the field TFactory's planner reads. No new
  field, no TFactory change.
- Both builders in `tfactory_client.py` carry them. `build_handoff_payload`
  adds `spec_text` and `format: markdown` only when there are answered
  questions.
- Only `answered` records: answers and approvals. Open and rejected are left out.
- Secrets: records have no secret marking; `factory_common.secrets.redact`.
- One line per text behind `Q:` / `A:`; `AC<n>` ids rewritten to `A.C.`;
  limits 2000 / 4000 characters, 10 questions; anything left out is counted in
  the section.
- Delivery rules do not change.
- With answers, Start also sends `project_id` (required by TFactory's ingest)
  through `_tfactory_project`. No branch push, no `source_branch`: TFactory
  verifies the default branch.
- An unreadable `spec.md` on Start sends no `spec_text`, so the send is refused.
- Not fixed here: TFactory takes a spec once, so a later answer gets `409`,
  stays undelivered and is not shown in the UI. Needs a follow-up issue. A
  failed retry also overwrites `tfactory_handoff.json` after a successful manual
  send (#2474 behaviour); the same follow-up.

## Steps

1. In `apps/backend/pfactory/tfactory_client.py` add `_one_line`,
   `_answered_questions` and `_spec_text` (moved out of
   `build_ingest_payload`), and use them in both builders. Add
   `apps/backend/pfactory/test_tfactory_answers.py`.
2. `guides/PFACTORY_TAG_TAXONOMY.md`: replace "The hand-over does not carry the
   answer text" with what is carried and the limits. `CHANGELOG.md`:
   one line under Unreleased, Fixed.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 The first hand-over TFactory accepts carries the answered questions | `test_both_hand_overs_carry_the_answered_questions`, `test_no_answers_changes_nothing`, `test_an_unreadable_spec_does_not_break_start` | pre-merge |
| O2 An answer is bounded data without recognised secrets | `test_an_answer_is_bounded_data_without_secrets`, `test_a_record_that_cannot_be_read_is_reported`, `test_answers_past_the_limit_and_symlinked_records_are_left_out` | pre-merge |

Not met by this plan: an answer given after TFactory already took the spec is
neither received nor shown to the person. The PR says "Part of #2479", not
"Closes", unless the owner accepts that limit.

## Tests

Run with a temporary HOME.

- In `apps/backend`: `pytest pfactory/`. On origin/dev 4 of the 6 new tests fail.
- In `apps/web-server`: `pytest -o asyncio_mode=auto` over the hand-over,
  question, trusted-contract and tenancy tests.
- From the root: `tests/test_pfactory_tfactory_client.py`,
  `tests/test_tfactory_*.py`, `tests/test_handoff_push_lease.py`, `tests/audit`.

## Rollback

Revert the commit. No schema or stored data changes.

## Deviations

## Evidence

## Review triage
