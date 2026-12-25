---
status: draft
issue: 2479
tiers:
  1: "standard - local record flag and hand-over marks with a regression check; sends nothing new"
  2: "standard - one notice on the task page, with a vitest check"
  3: "light - guide and changelog"
reviewers:
  - agy (plan)  # outside check of the delivery-state design
  - agy (diff)  # provider other than the implementer
files:
  - plan/2026-12-23-2479-answer-not-passed-on.md
  - apps/backend/pfactory/tfactory_client.py
  - apps/web-server/server/services/question_answers.py
  - apps/web-server/server/routes/execution.py
  - apps/web-server/server/routes/questions.py
  - apps/web-server/tests/test_questions_api.py
  - apps/frontend-web/src/components/task-detail/NeedsInputBanner.tsx
  - apps/frontend-web/src/components/task-detail/NeedsInputBanner.test.tsx
  - apps/frontend-web/src/lib/questions-api.ts
  - apps/frontend-web/src/shared/i18n/locales/en/tasks.json
  - apps/frontend-web/src/shared/i18n/locales/fr/tasks.json
  - apps/frontend-web/src/shared/i18n/locales/pt-BR/tasks.json
  - guides/PFACTORY_TAG_TAXONOMY.md
  - CHANGELOG.md
dependencies: []
---

# Plan: say when an answer was not passed on to TFactory (#2479, remainder)

## Why

TFactory takes a spec once. PR 2483 made both hand-overs carry the answers, but
an answer given after the hand-over is still lost:

- The answer route returns `200` with `delivery: inboxed`.
- It starts the task, which sends the spec again. TFactory answers `409` "spec
  already exists". The record stays `inboxed`, so the checker sends again and
  again, with a delay that grows to 15 minutes.
- The page removes the question from the "Needs input" box. It looks delivered.

Reproduced with the real Start route and a faked HTTP POST.

## Proposed outcome

- **O1.** After TFactory's "spec already exists", the answer is marked as not
  passed on. The route returns the mark and the list keeps it.
- **O2.** The task page says the answer is saved, was not passed on, and what
  the person can do.
- **O3.** Every other failure gets no mark.
- **O4.** An answer that a successful Start or "hand off to TFactory" carried is
  not reported as not passed on.

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23, and revised
after the plan review:

- `send_handoff` adds `spec_taken: true` when the status is `409` and the JSON
  `detail` starts with `spec already exists`. TFactory's other `409`s (wrong
  repository, identity mismatch, task busy, missing clone) do not match.
- The record gets `not_passed_on: true`. `delivery` stays `inboxed` and the
  retry checker goes on as today. The "needs input" pause stays.
- The API shows `not_passed_on` only when it is true and `delivery` is not
  `launched`. The published question shape does not change otherwise.
- A successful hand-over through Start or `handoff-tfactory` marks the answers
  it carried (the first 10 by file name) as `launched`. It does nothing when the
  task folder is gone, so a deleted task stays deleted.
- The next step named to the person, read in TFactory `origin/dev` (read only):
  TFactory's page lists only specs under `<project>/.tfactory/specs`, so it has
  no Delete button for a handed-over spec. `DELETE /api/tasks/{spec_id}` removes
  it, with its test results. The person asks whoever runs TFactory. The next
  retry then passes the answer on and the pause clears by itself.

Rejected:

- A terminal `not_passed_on` delivery value. The paused task cannot move to
  Backlog (`guard_task_status` answers `409`) and has no Start button, so it
  would stay stuck for good.
- Not sending when `tfactory_handoff.json` already says sent (it changes the
  #2474 replay rules; one refused request is harmless).
- Rerun in TFactory (it does not take a new spec text).
- Naming CFactory "Remove": it removes the furthest stage of the card, which can
  be the AIFactory task.

Risks and known limits:

- A manual Start before this change sent the answers without marking them. For
  such a record the retry gets `409` and the page says "not passed on", although
  TFactory has that answer.
- The same if the reply to a successful send was lost.
- The automatic hand-over after a build (`maybe_auto_handoff_tfactory`) does not
  mark answers.
- A hand-over made outside the answer delivery marks the answers but does not
  clear the pause (as today).
- Answers past the limit of 10, or with an empty spec text, are not in the spec.
  The first are never marked. The second are (rare: no spec text).

API: the answer and list routes can add `not_passed_on: true` to a question.
Question objects are untyped in OpenAPI, so `apps/web-server/openapi.yaml` does
not change and needs no regeneration.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 marked, then passed on after a delete | `test_an_answer_tfactory_cannot_take_is_reported` | pre-merge |
| O2 the page says so | `NeedsInputBanner.test.tsx`: "says on load ...", "after sending ...", "shows the decision ..." | pre-merge |
| O3 other failures | `test_any_other_refusal_stays_retryable` | pre-merge |
| O4 carried answers | `test_an_answer_a_hand_over_carried_is_not_reported_as_lost`, `test_a_later_hand_over_clears_the_report` (Start and hand-off route) | pre-merge |

## Steps

1. Backend, tests first in `tests/test_questions_api.py` (real `start_task`
   and `handoff_to_tfactory`; only the HTTP POST, the payload build of the
   second route and its audit write are faked).
   - `pfactory/tfactory_client.py`: `_spec_taken(result)`; `send_handoff` sets
     `handoff["spec_taken"]`.
   - `services/question_answers.py`: add `answered_ids(spec_dir)` (first
     `_QUESTIONS_MAX` answered records) and `mark_handover(spec_dir, ids)`:
     nothing without ids or task folder; under `_lock`, set records in
     `answered` or `inboxed` to `launched`; never raise.
   - `_admit_delivery`: after `_start`, if `transport.spec_taken`, set
     `not_passed_on` on the batch records, then go on as before.
   - `routes/execution.py`, `start_task` and `handoff_to_tfactory`: take
     `answered_ids` before the payload is built; if the send succeeded, mark
     them.
   - `routes/questions.py` `serialize_question`: add `not_passed_on` when true.
   - Verify: `pytest --asyncio-mode=auto tests` in `apps/web-server`.
   Deps: none
   Traps: keep #2474 (never send twice for one claim), #2482 (a refused start
   delivers nothing), #2447 and #2476; do not change TFactory. `_lock` creates
   the task folder.
   Skills: none
2. Frontend.
   - `lib/questions-api.ts`: add `not_passed_on?: boolean`.
   - `NeedsInputBanner.tsx`: keep the answered question the API returns; show a
     `role="status"` block for `not_passed_on` records with the question and the
     saved answer (for an approval, the decision and the note), also when
     nothing else is open.
   - `en`, `fr`, `pt-BR` `tasks.json`: `needsInput.notPassedOn`, `savedAnswer`.
     English: "Saved, but not passed on: TFactory already has this spec and takes
     it only once. To give TFactory the answer, ask the person who runs TFactory
     to delete its task for this spec. TFactory's page has no button for this,
     and the task's test results are deleted too. The answer is then sent again
     by itself, within 15 minutes."
   - Verify: `npx vitest run src/components/task-detail/NeedsInputBanner.test.tsx`
     and `npx tsc --noEmit -p .`.
   Deps: 1
   Traps: all three locales.
   Skills: none
3. `guides/PFACTORY_TAG_TAXONOMY.md`: replace the paragraph that says the page
   does not show it. `CHANGELOG.md`: one line under Unreleased, Fixed.
   Deps: 1, 2
   Traps: none
   Skills: none

## Tests

Run Python tests with a temporary HOME. No browser, no live service.

- `apps/web-server`: `pytest --asyncio-mode=auto tests`.
- `apps/backend`: `pytest pfactory/`.
- Root: `tests/test_tfactory_*.py tests/test_pfactory*.py
  tests/test_from_issue_route.py tests/test_handoff_push_lease.py tests/audit`.
- `apps/frontend-web`: the vitest file above and `tsc`.

## Rollback

Revert the commit. The extra `not_passed_on` key in a record is ignored by the
old code, and `delivery` keeps its old values.

## Deviations

None yet.

## Evidence

## Review triage
