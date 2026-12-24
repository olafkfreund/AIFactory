---
status: draft
issue: 2479
intent: intent/2026-12-23-2479-tfactory-answers.md
---

# Spec: TFactory receives a person's answers (#2479)

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23.

All in `apps/backend/pfactory/tfactory_client.py`.

- `_answered_questions(spec_dir)` returns a section `## Answered questions`, or
  an empty string. It reads `questions/q-*.json` with status `answered`. An
  approval gives `approve. <note>`. Open and rejected records are left out.
- Each text is redacted, then its `AC<n>` ids are rewritten to `A.C.`, then all
  white space is collapsed to single spaces, then it is cut to the recording
  limit (question 2000, answer 4000). At most 10 questions, the task limit.
- Each text starts its line with `Q:` or `A:`, so it cannot open a heading,
  bullet, code fence or Gherkin block.
- A record that cannot be read, or is over the limit, is reported in the section
  as a count. Delivery already reads records strictly, so such an answer is not
  marked delivered.
- `_spec_text(spec_dir, requirements)` is the spec composition moved out of
  `build_ingest_payload`. It appends the section after the acceptance criteria
  are normalised, so an answer never stands in for them.
- `build_ingest_payload` uses it. `build_handoff_payload` sets `spec_text` and
  `format: markdown` from it, only when there are answered questions. It then
  also sets `project_id`, which TFactory's ingest requires, resolved as
  "Send to TFactory" resolves it. No branch is pushed and no `source_branch` is
  sent, so TFactory verifies the default branch.
- If `spec.md` cannot be read, Start sends no `spec_text`: the ingest refuses
  the send, Start does not fail, and the answer is not counted as delivered.
- Delivery rules (`question_answers.py`) do not change.

## Alternatives rejected

- A new `answers` field: TFactory drops unknown fields.
- Writing answers into `spec.md` when they are recorded: changes the question
  flow, and edits a file the coder reads.
- Adding answers to `description`: TFactory's ingest does not read it.
- Sending the Start hand-over through `build_ingest_payload`: it pushes the
  build branch from Start.

## Risks

- O1: TFactory accepts a spec id once. A later answer gets `409`, is retried
  and stays undelivered; a repeat after "Send to TFactory" does the same. The
  person is not told in the UI. The guide and changelog state the limit.
- O1: an unregistered TFactory project still rejects the send, as before.
- O2: redaction knows only some shapes. `password: hunter2`,
  `DB_PASSWORD=hunter2` and a bare `Bearer <token>` pass unchanged (run on
  origin/dev). Records have no secret marking. No second redactor here; the
  guide says not to type secrets into answers.
- O2: the answer is text a model will read. It is marked as data; nothing parses
  it into labels, routing or criteria.

## Verification

- O1: both payload builders carry an answer and an approval; the Start payload
  has `project_id`, `spec_id`, `spec_text` and `format`; no answers means no
  change; an unreadable `spec.md` does not break Start.
- O2: an answer with a heading, fence, `AC#9:`, a token and 9000 characters;
  11 records and a symlinked record are counted as left out.
  In the trial, TFactory's `parse_markdown` (origin/dev) on a spec with such a
  section returned only the spec's own criterion and kept the answer in the body.
