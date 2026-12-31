---
status: approved
issue: 2631
tiers:
  1: "standard — one branch in the expiry function, under the lock it already takes"
  2: "standard — one refusal in the stop route becomes a stop for a waiting task"
  3: "light — prompt text and its copies, held together by a test"
  4: "light — one text in the portal, with a test"
reviewers:
  - codex   # plan review: a build must never go on where a person's permission is needed
  - codex   # diff review
files:
  - plan/2026-12-31-2631-question-default.md
  - apps/web-server/server/services/question_answers.py
  - apps/web-server/server/services/question_checker.py
  - apps/web-server/server/routes/execution.py
  - apps/web-server/tests/test_question_checker.py
  - apps/web-server/tests/test_question_default.py
  - apps/backend/pfactory/tfactory_client.py
  - tests/*tfactory*.py
  - apps/backend/prompts_pkg/prompt_generator.py
  - apps/backend/prompts/coder.md
  - apps/backend/prompts/coder_quick.md
  - apps/backend/prompts/solo.md
  - tests/test_ask_human_rule.py
  - apps/frontend-web/src/lib/questions-api.ts
  - apps/frontend-web/src/components/task-detail/NeedsInputBanner.tsx
  - apps/frontend-web/src/components/task-detail/NeedsInputBanner.test.tsx
  - apps/frontend-web/src/shared/i18n/locales/*/tasks.json
  - guides/operations/damaged-task-control.md
  - CHANGELOG.md
dependencies: []
---

# Plan: an unanswered question continues with the coder's suggested answer

## Why

A coder's question has a suggested answer (`default`) and a time limit. After the limit the question only gets the
status `expired`, and the build waits without end. A proof run stopped this way on a question that needed no
permission, and the suggestion was right. The owner decided on 2026-12-31 that such a question continues with its
suggestion.

## Proposed outcome

- **O1.** After the time limit, a question that needs no permission and has a usable suggestion is answered with it,
  and the build goes on. The record and the message to the coder say that nobody answered.
- **O2.** A question that needs permission, or has no usable suggestion, still waits for a person.
- **O3.** A task that a person stopped, archived or moved while it waited is not restarted.
- **O4.** The coder and the person see beforehand that the suggestion is used after the time limit.

## Design

`expire_open` already runs once a minute under the question lock. There, an overdue question gets the ordinary
answer fields when all of these hold: `needs_approval` is false; `default` is non-blank text and, with choices, is
one of them; the question belongs to the task's latest run (`.question_attempt`); and the task may continue: status
`human_review`, reason `needs_input`, no `archivedAt` in the plan, no content-scan hold (`scan_held`). The fields are `answered_by`
"timeout", `channel` "timeout", `auth` "none". The checker's existing retry then delivers it like any other answer,
so the restart has one path. `_admit_delivery` checks "may continue" once more, under the lock, for a batch with a
suggested answer: a person may archive or move the task between the two. If a condition fails, the question expires
as today.

The hand-over to TFactory lists answers as "Typed by a person". A suggested answer says there that nobody answered.

Questions that are `expired` already follow the same rule. One such question exists on the live system (the proof
run's), and it should continue.

A paused task is not "running", so Stop answers 404 and leaves the pause. Then the suggestion would restart a build
that a person ended. Stop therefore also ends a wait: under the question lock it moves the task to `backlog` and
clears the pause, unless an answer is already restarting the task.

Rejected: the default for permission questions (a person must decide); a new delivery path (two ways to restart).

Known limit, as for a person's answer today: a task archived in the instant between the last check and the start.

Risk: a coder leaves `needs_approval` off when it asks for permission. Both rules say to set it for every change
outside the files of the whole plan and every destructive or irreversible change, and that the suggestion is used
without a person otherwise. The final checks and the reviewer agent
still see the whole diff.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 the build goes on with the suggestion | `test_question_default.py`: a stored expired question is answered and the start is called | pre-merge |
| O2 the others wait | `test_question_default.py`, `test_question_checker.py` | pre-merge |
| O3 stopped, archived and moved tasks stay ended | `test_question_default.py` | pre-merge |
| O4 coder and person are told | `test_ask_human_rule.py`, `NeedsInputBanner.test.tsx` | pre-merge |

## Steps

1. `question_answers.py` `expire_open`, `_inbox`, `_admit_delivery`; `question_checker.py` calls `expire_open` for
   `open` and `expired`; `tfactory_client.py` `_answered_questions` → verify by `pytest apps/web-server/tests/test_question_default.py apps/web-server/tests/test_question_checker.py`
   Deps: none
   Traps: read the task control before saving, as `record_answer` does; no "question waiting" notice for an answered one.
   Skills: none
2. `question_answers.py` `stop_waiting`; `execution.py` `stop_task` uses it before its 404 → verify by the same tests
   Deps: 1
   Traps: an answer that is restarting the task keeps the 404.
   Skills: none
3. `prompt_generator.py` both rules and the three prompt files → verify by `pytest tests/test_ask_human_rule.py tests/test_ask_human_pause.py tests/test_ask_human_tool.py`
   Deps: none
   Traps: the copies must be identical; `coder.py` replaces the rule in `solo.md` by exact text.
   Skills: none
4. Banner text, `channel` type, three languages, the guide, CHANGELOG → verify by the banner test
   Deps: none
   Traps: none
   Skills: none

## Post-merge

1. After the release: the paused proof run's question gets the suggested answer and its build starts again.

## Tests

The commands above, then the full suites in CI.

## Rollback

Revert the commit. Answers already recorded stay valid.

## Deviations

- Step 2: Stop leaves a wait that includes an open permission question, because the portal shows such a question only
  while the task is paused. Nothing restarts that task by itself.

## Evidence

- 1: `pytest apps/web-server/tests/test_question_default.py apps/web-server/tests/test_question_checker.py` → 32 passed; on the old code 11 of the 22 new tests fail
- 2: `pytest` over every test file that uses the stop route → 429 passed
- 3: `pytest tests/test_ask_human_rule.py tests/test_ask_human_pause.py tests/test_ask_human_tool.py` → 70 passed
- 4: apps/frontend-web/src/components/task-detail/NeedsInputBanner.test.tsx
- O1: `test_the_build_goes_on_with_the_suggestion` → passed for an open and an expired question
- O2: `test_these_questions_wait_for_a_person` → 5 passed
- O3: `test_an_ended_task_gets_no_answer` and `test_a_task_ended_after_the_answer_does_not_start` → 10 passed
- O4: `pytest tests/test_ask_human_rule.py` → 7 passed

## Review triage

- codex-plan r1: 6 findings
- codex-plan r1 F1 [blocker] an archive or move between the answer and the start is not seen => fixed (plan/2026-12-31-2631-question-default.md)
- codex-plan r1 F2 [blocker] a content-scan hold is not checked => fixed (plan/2026-12-31-2631-question-default.md)
- codex-plan r1 F3 an old suggestion survives a Stop into the next run => fixed (plan/2026-12-31-2631-question-default.md); a late rejection after a move behaves the same today and stays
- codex-plan r1 F4 [blocker] permission to widen the scope can answer itself => fixed (plan/2026-12-31-2631-question-default.md)
- codex-plan r1 F5 TFactory is told a person typed the suggestion => fixed (plan/2026-12-31-2631-question-default.md)
- codex-plan r1 F6 the live check cannot be pre-merge => fixed (plan/2026-12-31-2631-question-default.md)
- codex-diff r1: 5 findings
- codex-diff r1 F1 [blocker] Stop hides an open permission question => fixed (apps/web-server/server/services/question_answers.py)
- codex-diff r1 F2 [blocker] Stop follows a linked spec folder into another project => fixed (apps/web-server/server/routes/execution.py)
- codex-diff r1 F3 an old suggestion reaches a later run => fixed (apps/web-server/server/services/question_answers.py)
- codex-diff r1 F4 Stop moves a finished task back => fixed (apps/web-server/server/services/question_answers.py)
- codex-diff r1 F5 the banner promises a blank suggestion => fixed (apps/frontend-web/src/components/task-detail/NeedsInputBanner.tsx)
