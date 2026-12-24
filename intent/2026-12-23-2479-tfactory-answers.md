---
status: draft
issue: 2479
author: olafkfreund
---

# Intent: TFactory receives a person's answers (#2479)

## Problem

A person can answer a question on a spec that belongs to TFactory. The answer
counts as delivered once the spec is handed over (#2474). Neither hand-over
carries it:

- `build_ingest_payload` ("Send to TFactory", auto hand-off) sends `spec.md`.
  A question answer is stored in `questions/q-*.json`, not in `spec.md`.
- `build_handoff_payload` (Start, and the restart after an answer) reads neither
  the records nor the coder inbox.

Reproduced on origin/dev (f69b30e3) with `test_tfactory_answers.py`: 4 of 6 failed.

Also on the Start path, which is the one an answer itself takes: TFactory's
`/api/specs/ingest` requires `project_id`, `spec_id` and `spec_text` (TFactory
origin/dev `routes/specs.py`). The Start payload has no `project_id` and no
`spec_text`, so the default endpoint rejects it. Read from both codebases, not
run against a live TFactory.

## Proposed outcome

- **O1.** A hand-over of a spec with answered questions carries each question
  and its answer in `spec_text`, the field TFactory's planner reads.
- **O2.** An answer cannot change labels, routing or acceptance criteria, is
  bounded in size, and some recognised secret shapes are replaced.

## Affected users and systems

People who answer questions on TFactory specs. AIFactory
`pfactory/tfactory_client.py`. TFactory is read, not changed.

## Constraints

- #2474 stands: one answer leads to one hand-over; an unread record never counts
  as delivered.
- No new field, setting or dependency. TFactory is not changed.

## Open questions

None. Settled, decided by the manager on the owner's pre-approval of 2026-12-23:

- Which field? `spec_text`. TFactory keeps it verbatim in
  `context/aifactory_spec.md`, which its planner reads.
- Secrets? A question or an answer has no "secret" marking. Text of a recognised
  secret shape is replaced with `factory_common.secrets.redact`.
- The missing `project_id` on Start? Fixed here, only when there are answers:
  without it the answer the person gave reaches nobody.

## Known limits

- TFactory accepts a spec id once (`409 spec already exists`, unless the earlier
  planning was stopped and failed). An answer given after that does not reach
  TFactory. It stays undelivered and is retried, and the task page does not show
  it. So "Done when" is not met for later answers. Follow-up, not this issue.
