---
status: approved
issue: 2479
author: olafkfreund
---

# Intent: TFactory receives a person's answers (#2479, #2482)

This change covers two issues. Decided by the manager on the owner's
pre-approval of 2026-12-23: #2482 is part of it.

## Problem

- #2482: Start on a TFactory spec posts to `/api/specs/ingest`. The payload has
  no `project_id` and no `spec_text`. TFactory's `SpecIngestRequest` requires
  both, so every such hand-over is refused, with or without answers.
- #2479: a person's answer counts as delivered once the spec is handed over
  (#2474). Neither hand-over carries it. The records are in
  `questions/q-*.json`, not in `spec.md`.
- The guide and `.env.example` name `/api/handoff` as the default path. The code
  uses `/api/specs/ingest`.

Read from both codebases (TFactory origin/dev bc3a4f69). Not run against a live
TFactory.

## Proposed outcome

- **O1.** Every Start hand-over of a TFactory spec sends `project_id`,
  `spec_id`, `spec_text` and `format`. Without spec text or a project, Start
  refuses plainly and sends nothing.
- **O2.** Both hand-overs carry the answered questions in `spec_text`, the field
  TFactory's planner reads.
- **O3.** An answer cannot change labels, routing or acceptance criteria, is
  bounded in size, and some recognised secret shapes are replaced.

## Affected users and systems

People who start TFactory specs or answer questions on them. AIFactory
`pfactory/` and the Start route. TFactory is read, not changed.

## Constraints

- #2474 stands: one answer leads to one hand-over; a refused or unread answer
  never counts as delivered.
- A custom `TFACTORY_HANDOFF_PATH` keeps getting the fields it gets today.
- No new field, setting or dependency.

## Open questions

None. Settled, decided by the manager on the owner's pre-approval of 2026-12-23:

- Which field carries answers? `spec_text`. TFactory keeps it verbatim in
  `context/aifactory_spec.md`, which its planner reads.
- Secrets? Records have no "secret" marking. Recognised shapes are replaced
  with `factory_common.secrets.redact`.
- Missing fields on Start? Fixed for every TFactory spec (#2482).

## Known limits

- TFactory takes a spec id once (`409`, unless the earlier planning was stopped
  and failed). A later answer does not reach it. It stays undelivered, is
  retried, and the task page does not show it. So #2479 is not fully met.
- Start sends no `git_url`, so a project TFactory does not have is still
  refused. "Send to TFactory" registers it.
