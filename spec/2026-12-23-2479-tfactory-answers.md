---
status: approved
issue: 2479
intent: intent/2026-12-23-2479-tfactory-answers.md
---

# Spec: TFactory receives a person's answers (#2479, #2482)

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23. The change
covers #2479 and #2482.

### One set of helpers, two payloads

`build_handoff_payload` (Start) always sets `project_id`, `spec_text` and
`format: markdown`. It uses the same helpers as `build_ingest_payload`:
`_tfactory_project` and `_spec_text`. All its other fields stay.

Start does not use `build_ingest_payload`, because on a spec that was never
built that builder:

- sends `source_branch: aifactory/<spec>`, a branch that does not exist, so
  TFactory would be told to fetch nothing;
- pushes the build branch when there is one (LFS upload up to 600 s);
- raises `PushFailed`, `RemoteBranchMoved` and `ValueError`, which only the
  `handoff-tfactory` route handles (it answers 502 or 409);
- reads the trusted contract and the git state;
- does not send `handoff`, `labels`, `types`, `priority` or `pfactory_meta`,
  which a custom path receives today.

So two payloads stay. The spec text and the project come from one place.

`project_id` on Start is the id TFactory returned on the last successful
hand-over, else `TFACTORY_PROJECT_ID`, else the project's name.

### Refusal

`handoff_refusal(payload)` returns a plain reason when `spec_text` or
`project_id` is empty. It applies only when TFactory is configured and the path
is `/api/specs/ingest`. The Start route then answers `409` with that reason.

- Nothing is sent and nothing is written. The task keeps its status.
- No queue slot is used: the route returns before the coder's admission.
- An answer's resume treats it as a failed start: the claim is released, the
  answer is not delivered, and it is retried.
- A custom path or an unset `TFACTORY_BASE_URL` behaves as before.

Spec text is `spec.md`, else the description or title. An unreadable `spec.md`
gives none. `load_pfactory_metadata` raised `UnicodeDecodeError` on such a file,
so Start failed with 500 before it could refuse. It now ignores the file.

### Answers

- `_answered_questions(spec_dir)` returns a section `## Answered questions`, or
  an empty string. It reads `questions/q-*.json` with status `answered`. An
  approval gives `approve. <note>`. Open and rejected records are left out.
- Each text is redacted, its `AC<n>` ids become `A.C.`, white space collapses to
  single spaces, and it is cut (question 2000, answer 4000). At most 10.
- Each text starts its line with `Q:` or `A:`, so it cannot open a heading,
  bullet or fence.
- A record that cannot be read, is a symlink, or is over the limit is counted
  in the section.
- `_spec_text` appends the section after the criteria are normalised, and only
  when there is spec text. Both builders use it.
- Delivery rules (`question_answers.py`) do not change.

The default path is corrected to `/api/specs/ingest` in the guide, both
`.env.example` files, the environment reference and the module docstring.

### Clarified after the outside plan review

- The pattern for acceptance ids also matches across line breaks and runs before
  white space collapses, so `AC` + newline + `#9:` is rewritten too; tested.
- A symlinked `questions/` folder is refused like a symlinked record; tested.
- A `spec.md` that exists but cannot be read gives no spec text. There is no
  fallback to the description or title, so Start refuses.
- Without a `spec_dir`, `build_handoff_payload` answers the fields it does today.
- The existing Start tests clear `TFACTORY_BASE_URL` and `TFACTORY_HANDOFF_PATH`.
- `test_a_refused_start_does_not_deliver_the_answer` passes on dev as well: it
  pins behaviour that must not change and is not a red test.

## Alternatives rejected

- Start through `build_ingest_payload`: see above.
- Fields only when there are answers: plain Start stays broken (#2482).
- A new `answers` field: TFactory drops unknown fields.
- Writing answers into `spec.md`: edits a file the coder reads.
- A `200` with `sent: false` on refusal: it looks like a started task.

## Risks

- O1: a project TFactory does not have is still refused by TFactory.
- O1: Start now sends `spec.md` to TFactory, as "Send to TFactory" does.
- O2: TFactory takes a spec once. A later answer gets `409`, is retried and
  stays undelivered. The UI does not say so. The guide states it.
- O3: redaction knows only some shapes. `password: hunter2`,
  `DB_PASSWORD=hunter2` and a bare `Bearer <token>` pass unchanged (run on
  origin/dev). No second redactor here; the guide says not to type secrets.
- O3: a model reads the answer. It is marked as data.

## Verification

- O1: a test lists the required fields of `SpecIngestRequest` and checks the
  Start payload of a spec without answers. Refusal is tested for a missing and
  an unreadable spec and for no project, and through the route.
- O2: both builders carry an answer and an approval.
- O3: heading, fence, `AC#9:`, token, long texts, 11 records and symlinks. In
  the earlier trial, TFactory's `parse_markdown` returned only the spec's own
  criterion for a spec with such a section.
