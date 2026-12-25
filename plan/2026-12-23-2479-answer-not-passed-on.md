---
status: approved
issue: 2479
tiers:
  1: "standard - local flag and one new finish condition with a regression check; sends nothing new"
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
- **O4.** An answer that a successful Start or "hand off to TFactory" carried
  counts as delivered. It is not reported as lost, and the pause ends.

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23, and revised
after the plan review:

- `send_handoff` adds `spec_taken: true` when the status is `409` and the JSON
  `detail` starts with `spec already exists`. TFactory's other `409`s (wrong
  repository, identity mismatch, task busy, missing clone) do not match.
- `tfactory_handoff.json` gets `answer_ids`: the answers the last successful
  hand-over carried (the first 10 answered, by file name). Start and "Send to
  TFactory" pass them to `write_handoff_record`. A failed send writes the old
  list again, so it cannot erase it. Today a failed send replaces the file.
- No time is compared. An id can only be in the list if the answer existed when
  the spec was sent, so the list says both "later" and "carried".
- A hand-over never changes a question record. There is no `mark_handover`.
- The decision is made in one place, `_admit_delivery`, only after `spec_taken`:
  - Every answer of the batch is in the list: it was delivered.
    `_finish_delivery` runs, so the answers are `launched` and the pause ends.
  - Otherwise the answers not in the list get `not_passed_on: true`. The whole
    batch stays `inboxed` and the retry goes on as today. The pause stays.
- `_handed_over_since` (skip a second send after a crash) also needs every
  answer of the claim in `answer_ids`. A hand-over by hand can start before the
  answer is saved and end after the claim. A record without the list, from
  before this change, counts as today.
- `answer_ids` holds each record's `answer_id`, not the question id. It is read
  through `list_records`, which skips files that are not question records. The
  spec section reads every `q-*.json`; such a stray file can only shift which
  answer is tenth.
- Nothing changes for a coder spec. Only Start's TFactory route returns
  `spec_taken`. "Send to TFactory" on a coder spec records the ids, and nothing
  reads them.
- The API shows `not_passed_on` only when it is true and `delivery` is not
  `launched`. The published question shape does not change otherwise.
- The page reloads the list when the answer comes back with `not_passed_on`,
  because one send can mark several answers. It does not show the block under a
  rejected approval, where nothing is retried. The text says AIFactory tries
  "about every 15 minutes or sooner".
- The next step named to the person, read in TFactory `origin/dev` (read only):
  TFactory's page lists only specs under `<project>/.tfactory/specs`, so it has
  no Delete button for a handed-over spec. `DELETE /api/tasks/{spec_id}` removes
  it, with its test results. The person asks whoever runs TFactory. The next
  retry then passes the answer on and the pause clears by itself.

Why one file and no `heavy` tier:

- Only `_finish_delivery` marks an answer `launched`, as today. It can be run
  again after a crash: it first saves that the delivery was admitted.
- The evidence is a list of ids, written in one atomic write after a confirmed
  send. If it is missing, the answer is marked and retried. It is not lost and
  not marked delivered.
- A test breaks the finish step and checks that the retry completes it.

Rejected:

- Marking answers `launched` at the hand-over (`mark_handover`, the first
  draft). A crash before `_finish_delivery` left the pause stuck for good. On a
  coder spec it stopped the coder from getting the answer.
- A terminal `not_passed_on` delivery value. The paused task cannot move to
  Backlog (`guard_task_status` answers `409`) and has no Start button, so it
  would stay stuck for good.
- Not sending when `tfactory_handoff.json` already says sent (it changes the
  #2474 replay rules; one refused request is harmless).
- Rerun in TFactory (it does not take a new spec text).
- Naming CFactory "Remove": it removes the furthest stage of the card, which can
  be the AIFactory task.

Risks and known limits:

- A hand-over recorded before this change has no `answer_ids`. The retry gets
  `409` and the page says "not passed on", although TFactory has that answer.
- The same if the reply to a successful send, or the write of its record, was
  lost.
- A hand-over by hand does not end the pause at once. The next retry does.
- A batch with one carried and one new answer stays `inboxed` as a whole until
  the new one gets through. Only the new one is marked.
- The spec carries 10 answers and says how many it left out. If the first send
  succeeds, the delivery ends as today, also for the answers left out: they
  could never be passed on, and the task would stay paused. After a `409` they
  are marked. With more
  than 10, one given while "Send to TFactory" builds can shift which 10 are
  recorded. An answer with no spec text is counted as carried (rare).

API: the answer and list routes can add `not_passed_on: true` to a question.
Question objects are untyped in OpenAPI, so `apps/web-server/openapi.yaml` does
not change and needs no regeneration.

## Done when

| Outcome | Proven by (`tests/test_questions_api.py` unless named) | When |
|---|---|---|
| O1 marked, then passed on after a delete | `test_an_answer_tfactory_cannot_take_is_reported` | pre-merge |
| O2 the page says so | `NeedsInputBanner.test.tsx`: "says on load ...", "after sending ...", "does not promise a retry ...", "shows the decision ..." | pre-merge |
| O3 other failures | `test_any_other_refusal_stays_retryable` | pre-merge |
| O4 carried answers end the pause | `test_an_answer_a_later_hand_over_carried_is_delivered` (both routes) | pre-merge |
| O4 nothing falsely delivered | `test_an_answer_no_hand_over_carried_is_not_taken_as_delivered`, `test_an_unreadable_carried_list_counts_as_nothing_carried`, `test_only_the_answers_a_payload_can_hold_count_as_carried`, `test_only_a_hand_over_with_these_answers_ends_the_claim` | pre-merge |
| O4 survives a failed send and a crash | `test_a_failed_send_keeps_what_the_last_one_carried`, `test_a_crash_while_finishing_a_carried_answer_is_retried` | pre-merge |

## Steps

1. Backend, tests first in `tests/test_questions_api.py` (real `start_task`
   and `handoff_to_tfactory`; only the HTTP POST, the payload build of the
   second route and its audit write are faked).
   - `pfactory/tfactory_client.py`: `_spec_taken(result)`; `send_handoff` sets
     `handoff["spec_taken"]`. Add `handed_over_answers(spec_dir)` (a list, or
     empty when the file or the key is unreadable).
     `write_handoff_record(spec_dir, result, answer_ids=())` writes
     `answer_ids` when the send worked, else the old list.
   - `services/question_answers.py`: add `answered_ids(spec_dir)`: the first
     `_QUESTIONS_MAX` answered records, empty on a bad folder.
   - `_admit_delivery`: after `_start`, if `spec_taken`, find the batch answers
     not in `handed_over_answers`. None: `_finish_delivery`. Some: set
     `not_passed_on` on exactly those, on the batch objects (the claim is one of
     them, so the later save keeps it).
   - `routes/execution.py`, `start_task` and `handoff_to_tfactory`: take
     `answered_ids` before the payload is built and pass it to
     `write_handoff_record`.
   - `routes/questions.py` `serialize_question`: add `not_passed_on` when true
     and not `launched`.
   - red: `cd apps/web-server && pytest --asyncio-mode=auto
     tests/test_questions_api.py` fails 8 of 52 on the old code.
   - Verify: `pytest --asyncio-mode=auto tests/test_questions_api.py`.
   Deps: none
   Traps: keep #2474 (never send twice for one claim), #2482 (a refused start
   delivers nothing), #2447, #2476 and #2484; do not change TFactory.
   Skills: none
2. Frontend.
   - `lib/questions-api.ts`: add `not_passed_on?: boolean`.
   - `NeedsInputBanner.tsx`: keep the answered question the API returns, and
     reload the list when it has `not_passed_on`. Show a `role="status"` block
     for those records with the question and the saved answer (for an approval,
     the decision and the note), also when nothing else is open. Not when
     `rejected`.
   - `en`, `fr`, `pt-BR` `tasks.json`: `needsInput.notPassedOn`, `savedAnswer`.
     English: "Saved, but not passed on: TFactory already has this spec and takes
     it only once. To give TFactory the answer, ask the person who runs TFactory
     to delete its task for this spec. TFactory's page has no button for this,
     and the task's test results are deleted too. AIFactory then sends the answer
     again by itself; it tries about every 15 minutes or sooner."
   - red: `cd apps/frontend-web && npx vitest run
     src/components/task-detail/NeedsInputBanner.test.tsx` fails 3 of 15.
   - Verify: that command and `npx tsc --noEmit -p .`.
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

- `apps/web-server`: `pytest --asyncio-mode=auto tests`. Trial run of the files
  the change concerns (`test_q*`, `test_*tfactory*`, `test_approve_delegated`,
  `test_plan_approval_resume`): 302 passed.
- `apps/backend`: `pytest pfactory/`. Trial run: 113 passed.
- Root: `tests/test_tfactory_*.py tests/test_pfactory*.py
  tests/test_from_issue_route.py tests/test_handoff_push_lease.py tests/audit`.
  Trial run: 302 passed.
- `apps/frontend-web`: the vitest file (15 passed) and `tsc` (no errors).

## Rollback

Revert the commit. The extra keys (`not_passed_on` in a record, `answer_ids` in
`tfactory_handoff.json`) are ignored by the old code, and `delivery` keeps its
old values.

## Deviations

- Step 1: a successful send writes `answer_ids` also when it is empty. Without
  it, a hand-over that carried nothing looked like a record from before this
  change. Only the hand-over after a build, which does not know the answers,
  leaves the list out.
- Step 1 also changes `apps/web-server/tests/test_start_task_tfactory_route.py`
  and `apps/web-server/tests/test_tfactory_handoff_record.py`: they compare the
  whole record, which now has the list.
- Step 1: `_handed_over_since` checks the list too (found in the plan review).

## Evidence

- 1 red: `pytest tests/test_questions_api.py` in apps/web-server with the code of dev → 11 failed, 46 passed
- 1: 10c93ab2
- 1: ef16e00a
- 1: `pytest tests` in apps/web-server → 2853 passed, 1 skipped
- 1: `pytest pfactory/` in apps/backend → 113 passed
- 1: `pytest` on the 47 root test files that name TFactory or questions → 1023 passed, 1 failed (test_standalone_omits_ask_human, which fails in the same run on dev and passes alone)
- 2 red: `vitest run NeedsInputBanner.test.tsx` with the code of dev → 3 failed, 12 passed
- 2: 10c93ab2
- 2: `vitest run` in apps/frontend-web → 524 passed, 6 skipped
- 2: `tsc --noEmit` → no errors
- 3: CHANGELOG.md
- 3: guides/PFACTORY_TAG_TAXONOMY.md
- O1: `pytest tests/test_questions_api.py` → 57 passed
- O2: `vitest run` in apps/frontend-web → 524 passed, 6 skipped
- O3: `pytest tests/test_questions_api.py` → 57 passed
- O4: `pytest tests/test_questions_api.py` → 57 passed

## Review triage

- agy-plan r1: 5 findings
- agy-plan r1 F1 [blocker] marking at Start breaks the recovery after a crash => fixed (d80eaa82)
- agy-plan r1 F2 a hand-over by hand can mark a coder's answer as delivered => fixed (d80eaa82)
- agy-plan r1 F3 the second answer hides the notice of the first => fixed (d80eaa82)
- agy-plan r1 F4 the time on the page is not always true, and a rejected approval is not retried => fixed (d80eaa82)
- agy-plan r1 F5 the cap and the claim save need care in the code => fixed (d80eaa82)
- agy-plan r2: 3 findings
- agy-plan r2 F1 [blocker] a hand-over without the answer can end the claim => fixed (1b607636)
- agy-plan r2 F2 answers past the tenth end as delivered after a first send => rejected: the spec says how many were left out and they can never be passed on, so holding the task would block it; the plan now says this
- agy-plan r2 F3 which id is stored, and stray files => fixed (1b607636)
- agy-diff r1: 2 findings
- agy-diff r1 F1 [blocker] a hand-over that carried no answer leaves no list and can end the claim => fixed (apps/backend/pfactory/tfactory_client.py)
- agy-diff r1 F2 a record without an answer id raises => fixed (apps/web-server/server/services/question_answers.py)
- agy-diff r2: 2 findings
- agy-diff r2 F1 a damaged list with mixed types raises on a failed send => fixed (apps/backend/pfactory/tfactory_client.py)
- agy-diff r2 F2 a damaged list that is no list counts as an older record => rejected: our own code never writes one, and it then behaves as before this change
