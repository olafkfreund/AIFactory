---
status: approved
issue: 2479
spec: spec/2026-12-23-2479-tfactory-answers.md
tiers:
  1: "heavy - sends spec and person-typed text to another service; secrets must not go with it"
  2: "light - changelog, guide and examples"
reviewers:
  - agy (plan)  # secrets and untrusted text leaving the service
  - agy (diff)  # provider other than the implementer
files:
  - intent/2026-12-23-2479-tfactory-answers.md
  - spec/2026-12-23-2479-tfactory-answers.md
  - plan/2026-12-23-2479-tfactory-answers.md
  - apps/backend/pfactory/tfactory_client.py
  - apps/backend/pfactory/metadata.py
  - apps/backend/pfactory/test_tfactory_answers.py
  - apps/web-server/server/routes/execution.py
  - apps/web-server/tests/test_start_task_tfactory_route.py
  - apps/web-server/tests/test_questions_api.py
  - guides/PFACTORY_TAG_TAXONOMY.md
  - CHANGELOG.md
  - apps/web-server/.env.example
  - apps/backend/.env.example
  - docs/docs/environment-reference.md
dependencies: []
---

# Plan: TFactory receives a person's answers (#2479, #2482)

This change covers #2479 and #2482.

Decided by the manager on the owner's pre-approval of 2026-12-23:

- #2482 is part of this change.
- Start keeps its builder, `build_handoff_payload`. It now always sends
  `project_id`, `spec_text` and `format: markdown`, for every TFactory spec.
- It does not use `build_ingest_payload`. On a spec that was never built that
  builder names a branch that does not exist, can push, raises three errors and
  drops fields a custom path gets today.
- Both builders share `_tfactory_project` and `_spec_text`.
- `project_id`: the last successful hand-over's id, else `TFACTORY_PROJECT_ID`,
  else the project name.
- `spec_text`: `spec.md`, else description or title, then the answers. Answers
  alone are not a spec.
- No readable spec text or no project: Start answers `409` and sends and writes
  nothing. Only on path `/api/specs/ingest` with `TFACTORY_BASE_URL` set. A
  custom path gets today's fields and these, and is never refused.
- After a `409` the task keeps its status, no queue slot is used, and an answer
  stays undelivered and is retried.
- Only `answered` records: answers and approvals. Open and rejected are left out.
- Records have no secret marking; use `factory_common.secrets.redact`.
- One line per text behind `Q:` / `A:`; `AC<n>` ids become `A.C.`; limits 2000 /
  4000 characters, 10 questions; anything left out is counted.
- Delivery rules do not change.
- Not fixed: TFactory takes a spec once, so a later answer gets `409`. No UI.
  The guide says so.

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

## Steps

1. Code and tests.
   - `pfactory/tfactory_client.py`: add `_one_line`, `_answered_questions`,
     `_spec_text` (moved out of `build_ingest_payload`) and `handoff_refusal`.
     Use them in `build_handoff_payload`. Fix the path in the docstring.
   - `pfactory/metadata.py`: `load_pfactory_metadata` ignores a `spec.md` that
     is not UTF-8. It raised, so Start failed with 500.
   - `server/routes/execution.py`: in `start_task`, answer `409` when
     `handoff_refusal` returns a reason, before `send_handoff`.
   - Tests: new `pfactory/test_tfactory_answers.py` (12 cases), 2 cases in
     `test_start_task_tfactory_route.py`, 1 in `test_questions_api.py`.
   - red: `cd apps/backend && pytest pfactory/test_tfactory_answers.py`. On
     origin/dev it fails to import `handoff_refusal`. With a stub that returns
     None, 10 of 12 fail.
   - red: `cd apps/web-server && pytest -o asyncio_mode=auto
     tests/test_start_task_tfactory_route.py tests/test_questions_api.py`. On
     origin/dev the 2 new route cases fail. The new question test passes there:
     it pins that a refused start delivers nothing.
2. Documents. Guide: what Start sends, when it refuses, what answers carry, the
   `409` for later answers. Path `/api/specs/ingest` in the guide, both
   `.env.example` files and `docs/docs/environment-reference.md`. One line in
   `CHANGELOG.md` under Unreleased, Fixed.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 Start sends what TFactory requires, or refuses | `test_start_sends_what_tfactory_requires_without_answers`, `test_start_uses_the_project_of_the_last_hand_over`, `test_start_is_refused_without_spec_text`, `test_start_is_refused_without_a_project`, `test_nothing_is_refused_for_a_custom_path_or_when_unset`, `test_start_refuses_an_unreadable_spec_before_sending`, `test_a_refused_start_does_not_deliver_the_answer` | pre-merge |
| O2 Both hand-overs carry the answers | `test_both_hand_overs_carry_the_answered_questions` | pre-merge |
| O3 An answer is bounded data without recognised secrets | `test_an_answer_is_bounded_data_without_secrets`, `test_a_record_that_cannot_be_read_is_reported`, `test_answers_past_the_limit_and_symlinked_records_are_left_out`, `test_long_questions_are_cut_and_symlinks_are_not_read` | pre-merge |

Not met: an answer given after TFactory took the spec is neither received nor
shown. The PR says "Closes #2482" and "Part of #2479".

## Tests

Run with a temporary HOME.

- `apps/backend`: `pytest pfactory/` (113 passed).
- `apps/web-server`: `pytest -o asyncio_mode=auto` over start-route, questions,
  question checker and guards, hand-over, never-coder, trusted-contract,
  from-plan and refusal tests (299 passed).
- Root: `tests/test_pfactory_tfactory_client.py`, `test_pfactory_routing.py`,
  `test_tfactory_auto_handoff.py`, `test_from_issue_route.py`,
  `test_handoff_push_lease.py`, `test_handback_*.py`, `tests/audit` (280
  passed); `tests/test_tfactory_*.py tests/test_pfactory*.py` (120 passed).

## Rollback

Revert the commit. No schema or stored data changes.

## Deviations

## Evidence

- 1 red: `pytest pfactory/test_tfactory_answers.py` in apps/backend with the code of dev and a stub for the new name → 10 failed, 2 passed
- 1 red: `pytest --asyncio-mode=auto tests/test_start_task_tfactory_route.py` in apps/web-server with the code of dev → 2 failed, 14 passed
- 1: a2485bf1
- 1: `pytest pfactory/test_*.py` in apps/backend → 113 passed
- 1: `pytest --asyncio-mode=auto tests` in apps/web-server → 2801 passed, 1 skipped
- 1: `pytest` over the files in tests/ that name handoff, tfactory, pfactory or start_task, with an unreachable DATABASE_URL → 1399 passed
- 2: guides/PFACTORY_TAG_TAXONOMY.md
- 2: CHANGELOG.md
- O1: `pytest --asyncio-mode=auto tests/test_start_task_tfactory_route.py tests/test_questions_api.py` → 57 passed
- O2: `pytest pfactory/test_tfactory_answers.py` → 12 passed
- O3: `pytest pfactory/test_tfactory_answers.py` → 12 passed

## Review triage

- agy-plan r1: 6 findings
- agy-plan r1 F1 an acceptance id split by a line break could survive => rejected: the pattern spans line breaks; text clarified and a test case added
- agy-plan r1 F2 a symlinked questions folder is not guarded => rejected: the code refuses it and a test covers it; text clarified
- agy-plan r1 F3 unclear fallback when spec.md cannot be read => fixed (spec/2026-12-23-2479-tfactory-answers.md)
- agy-plan r1 F4 no spec_dir would raise => rejected: the fields are only set when there is one; text clarified
- agy-plan r1 F5 existing Start tests depend on the environment => fixed (apps/web-server/tests/test_start_task_tfactory_route.py)
- agy-plan r1 F6 one named test passes on dev => fixed (plan/2026-12-23-2479-tfactory-answers.md)
- agy-diff r1: 1 finding
- agy-diff r1 F1 the unreadable case does not prove that there is no fallback to the title => fixed (apps/backend/pfactory/test_tfactory_answers.py)
