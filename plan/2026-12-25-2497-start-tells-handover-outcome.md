---
status: approved
issue: 2497
tiers:
  1: "standard - route outcome, status write and answer delivery, each with a regression test"
  2: "standard - page state and labels, with a store test and the type check"
  3: "light - changelog, guide, generated OpenAPI"
reviewers:
  - agy  # plan review; the answer delivery and repeated-spec behaviour
  - agy  # diff review; provider other than the implementer
files:
  - plan/2026-12-25-2497-start-tells-handover-outcome.md
  - apps/web-server/server/routes/execution.py
  - apps/web-server/server/services/question_answers.py
  - apps/web-server/server/mcp_stdio/router.py
  - apps/web-server/openapi.yaml
  - apps/backend/pfactory/tfactory_client.py
  - tests/test_pfactory_routing.py
  - apps/web-server/tests/test_start_tfactory_outcome_2497.py
  - apps/web-server/tests/test_start_task_tfactory_route.py
  - apps/web-server/tests/test_questions_api.py
  - tests/audit/test_task_action_audit.py
  - apps/frontend-web/src/stores/task-store.ts
  - apps/frontend-web/src/stores/task-store.tfactory.test.ts
  - apps/frontend-web/src/shared/types/task.ts
  - apps/frontend-web/src/shared/constants/task.ts
  - apps/frontend-web/src/shared/i18n/locales/en/tasks.json
  - apps/frontend-web/src/shared/i18n/locales/fr/tasks.json
  - apps/frontend-web/src/shared/i18n/locales/pt-BR/tasks.json
  - guides/PFACTORY_TAG_TAXONOMY.md
  - CHANGELOG.md
dependencies: []
---

# Plan: Start says whether the hand-over to TFactory was sent (#2497)

## Why

Start on a TFactory spec answers `success: true` whatever `send_handoff` said
(`routes/execution.py`, the `route is not None` block). The page has already set
the card to In progress and only rolls back on `success: false`, so a card whose
hand-over failed stays In progress with nothing running and no message. A sent
hand-over also leaves it In progress, and Start writes no `task.handoff` row
(only "Send to TFactory" does). Both claims still hold on `dev`.

## Proposed outcome

- **O1.** A hand-over that was not sent is refused with the reason; the card
  goes back and the page shows the reason.
- **O2.** A sent hand-over shows Human Review, "Sent to TFactory", not a running
  build, also when an answered question started it.
- **O3.** A sent hand-over writes one `task.handoff` row.
- **O4.** A retry after a lost answer is not an error and sends nothing twice.

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23:

- Not sent: `{"success": false, "message", "routed_to": "tfactory",
  "transport"}`. `start_task` gets `@honest_status`, so HTTP answers 409 with
  that body. `message` comes first because the MCP remote tool
  `aifactory.start_task` shows only the first 500 characters of an error body.
  The page reads `message`, throws, restores the column and shows a toast.
- "Not sent" is claimed only when that is known: not configured, the sign-in
  preflight, a connect error (`send_handoff` marks it `unreached`) or a 4xx. A
  409 other than "spec already exists" may be a busy lock, so it says to try
  again shortly. A read timeout, another transport error or a 5xx answers "No
  confirmation from TFactory, so it may or may not have the spec."; the card
  goes back all the same and Start again checks.
- A card already In progress (stranded by this bug) with nothing running is
  moved to Backlog by the route, which adds `status` to the answer. The page no
  longer writes In progress back over such a card and takes the announced
  status.
  Known limit: a page Start writes In progress before it calls the route, so a
  refused one also announces Backlog when the card was in another column. The
  clicking page restores that column without an announcement, so other open
  boards show Backlog until reloaded.
- Sent: the route writes `human_review` with review reason `handed_to_tfactory`,
  emits the status, and adds `status` and `reviewReason` to the answer. Human
  Review is where a finished build that was auto-handed to TFactory already
  waits. TFactory's verdict does not change an AIFactory status, so `done` would
  claim a result nobody has, and `backlog` would read as not started.
- A task paused on `needs_input` is not moved by the route. `_finish_delivery`
  clears the pause; for a TFactory spec it writes the same `human_review` /
  `handed_to_tfactory` instead of `in_progress`, and `advance_delivery`
  announces it to open boards. (A rejected approval never gets this far:
  `require_approval_clear` refuses Start first.)
- "spec already exists" (`transport.spec_taken`): TFactory's ingest answers 409
  and creates nothing, unless the earlier attempt was stopped, when it replaces
  it. So Start answers success, "TFactory already has a spec with this id; it
  was not sent again.", keeps that sentence as `reviewDetail` (the task header
  shows it), moves the card the same way and writes no audit row. `transport.sent`
  stays false, so answers that were not carried stay undelivered (#2479).
  Limit: the id is (project, spec id), so it does not prove TFactory has this
  version of the spec, or even this project's (#1972). Not solved here.
- The page: `updateTaskStatus` sets the execution phase to `idle` for
  `handed_to_tfactory`. Without it the `planning` phase of the optimistic start
  stays and the card says "Planning". This covers the status event too.
- A 409 body does not reach the page (`apiRequest` keeps only the sentence), so
  the announced status is how the page learns of Backlog. When none has arrived
  for a card that was already In progress, the page reloads the project's tasks.
- `reviewDetail` comes in the HTTP answer, so `startTask` sets or clears it.
  The status event carries no detail for any reason; other open tabs see it
  after a reload. Not changed here.
- Shared code: `_record_handoff` (record file plus audit row when sent) is used
  by Start and by "Send to TFactory". "Send to TFactory" changes no status, as
  today.
- Callers of `start_task` in process: the MCP stdio proxy `proxy_start_task`
  (which the remote tool `aifactory.start_task` and the agent tool `task_start`
  reach over HTTP) and the answer resume. The proxy returns a 409 as it is and
  writes no row; the reason reaches both tools in the body. The answer resume
  (`_start`) reads a refusal as `{}`, so it stays retryable. From-issue,
  from-spec, delegation, queue drain and recover do not call the route; they
  refuse TFactory specs already (#2474).
- One `task.handoff` row per sent hand-over: the proxy writes it beside
  `mcp.task.start`, and the background answer retry, which has no access
  object, audits the answerer named in the request it builds (no `org_id`).
- Response fields `success`, `task_id`, `routed_to`, `transport`, `message` stay.

Audit gap, accepted: after a lost answer the retry gets "spec already exists"
and writes no row, because a row there would also repeat an audited send.

A handed-over card with unfinished subtasks cannot be dragged to Done
(`validate_done_status`), as before this change, and AIFactory gets no verdict.
Follow-up issue to raise: how such a card is closed.

Rejected: a new task status (every board column and caller would change);
reverting the status server-side on failure (the server has not changed it; the
page did and undoes it).

Risk: a caller that treated `success: true` with `sent: false` as fine now gets
409. That is the point of the issue.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 refused with reason, card back | `test_start_tfactory_outcome_2497.py`, `task-store.tfactory.test.ts` | pre-merge |
| O2 Human Review, not running | the same files, `test_a_handed_over_answer_leaves_no_running_build` | pre-merge |
| O3 one audit row | `test_a_sent_hand_over_waits_in_human_review_and_is_audited_once`, `test_mcp_start_audits_what_happened`, `test_a_hand_over_by_the_answer_retry_is_audited_as_the_answerer` | pre-merge |
| O4 repeat is safe | `test_a_spec_tfactory_already_has_*`, `test_only_a_connect_error_is_marked_unreached` | pre-merge |

## Steps

1. Server. Deps: none. Traps: keep edits out of the spec-creation part of
   `start_task` (#2495), `stop_task` (#2494) and `from_issue.py` (#2496).
   Skills: none.
   - `pfactory/tfactory_client.py`: `send_handoff` sets `unreached` on
     `ConnectError` / `ConnectTimeout`.
   - `routes/execution.py`: add `_record_handoff`, `_not_sent_message` and
     `_move_card` above `start_task`; import `honest_status`; stack
     `@honest_status` above `@audit_task_route`; add the docstring paragraph;
     build the answer in the TFactory block as in Design; use
     `_record_handoff` in both routes; pass the request's user as actor when
     `_access` is None.
   - `mcp_stdio/router.py`, `proxy_start_task`: return a `JSONResponse` before
     any audit; write `task.handoff` when the TFactory answer says sent.
   - `services/question_answers.py`: add `_routes_to_tfactory`, use it in
     `_handed_over_since` and in `_finish_delivery`; add `_announce_hand_over`,
     called from `advance_delivery`.
   - Tests: new `test_start_tfactory_outcome_2497.py` (also holds
     `test_only_a_connect_error_is_marked_unreached`, the proxy and the retry
     audit cases); `_start` in `test_start_task_tfactory_route.py` takes a
     request and `_access`; one new case in
     `test_questions_api.py`; the failed-send case in
     `test_start_task_tfactory_route.py` now expects 409; the source check in
     `tests/audit/test_task_action_audit.py` points at `_record_handoff`; the
     unconfigured case in `tests/test_pfactory_routing.py` now expects 409.
   - Check: the commands under Tests.
2. Page. Deps: 1. Traps: temporary `HOME`, `NODE_ENV=test`. Skills: none.
   - `stores/task-store.ts`: `startTask` applies `status` and `reviewReason`
     when `routed_to` is `tfactory`; `isIncompleteHumanReview` returns false for
     `handed_to_tfactory` (no "Resume"); it applies `reviewDetail`, and for a
     card already In progress it writes nothing back and takes the announced
     status, reloading the tasks when none was announced; `updateTaskStatus`
     sets the phase to `idle` for `handed_to_tfactory`.
   - `shared/types/task.ts`, `shared/constants/task.ts`: the reason, its badge
     "Sent to TFactory", its entry in `REVIEW_REASONS_WITH_DETAIL`, and `showsMergeReview` false (nothing to merge).
   - `reviewReason.handedToTfactory` in en, fr and pt-BR.
   - Test: new `task-store.tfactory.test.ts`.
3. Docs. Deps: 1. Traps: CI fails on a stale `openapi.yaml`. Skills: none.
   - `CHANGELOG.md` Unreleased, Fixed; `guides/PFACTORY_TAG_TAXONOMY.md`,
     "Outbound TFactory transport".
   - `APP_DISABLE_AUTH=true python scripts/generate-openapi-spec.py` (and
     `--opt-in`; only `openapi.yaml` changes), with a temporary `HOME`.

## Tests

In `apps/web-server`, with `-o asyncio_mode=auto`:
`pytest tests/test_start_tfactory_outcome_2497.py tests/test_start_task_tfactory_route.py tests/test_handoff_tfactory_route.py tests/test_tfactory_never_coder.py tests/test_questions_api.py tests/test_route_refusals_are_not_http_200.py`
and from the root `pytest tests/audit/test_task_action_audit.py
tests/test_pfactory_routing.py tests/test_pfactory_tfactory_client.py
tests/test_mcp_remote.py tests/test_mcp_stdio_task_access.py -o asyncio_mode=auto`.

In `apps/frontend-web`: `npx vitest run src/stores src/components` and
`npx tsc --noEmit -p .`; `ruff check` and `ruff format --check` on the changed
Python files.

Known: `test_double_start_2484.py::test_failed_start_cleanup_is_bounded_and_kills_the_group`
fails on unchanged `dev` in this sandbox too.

## Rollback

Revert the commit. A card already at `handed_to_tfactory` then shows Human
Review with no badge, and the old page offers the merge review and, with no
completed subtask, Resume. Move such cards to Backlog or Done. Tabs still on the
old bundle behave the same after an upgrade until reloaded.

## Deviations

None yet.

## Evidence

- 1 red: `pytest` on the start, question and audit tests on dev → 16 failed, 75 passed
- 1: `pytest --asyncio-mode=auto` on the three changed web-server files → 91 passed
- 1: `pytest --asyncio-mode=auto tests` in apps/web-server → 2873 passed, 1 skipped
- 1: `pytest` on the related root tests → 1901 passed, 26 skipped
- 2 red: `npx vitest run task-store.tfactory.test.ts` on dev → 6 failed, 1 passed
- 2: `npx vitest run` → 531 passed
- 2: `npm run lint` → 0 errors, 2039 warnings (limit 2039)
- 3: CHANGELOG.md
- O1: `pytest tests/test_start_tfactory_outcome_2497.py` and `npx vitest run task-store.tfactory.test.ts` → all passed
- O2: `pytest tests/test_start_tfactory_outcome_2497.py` and `npx vitest run task-store.tfactory.test.ts` → all passed
- O3: `pytest tests/audit/test_task_action_audit.py tests/test_pfactory_routing.py` → 51 passed
- O4: `pytest tests/test_start_tfactory_outcome_2497.py` → passed within the 91

## Review triage

- agy-plan r1: 5 findings
- agy-plan r1 F1 [blocker] card stays "Planning" after the hand-over, also via the status event => fixed (apps/frontend-web/src/stores/task-store.ts: updateTaskStatus sets phase idle for handed_to_tfactory; tests in task-store.tfactory.test.ts)
- agy-plan r1 F2 [blocker] MCP task_start audits a refused hand-over as started => fixed (apps/web-server/server/mcp_stdio/router.py: a 409 returns before any audit row; added to the plan's files:)
- agy-plan r1 F3 a 409 body loses `status`, so a stranded card can stay In progress => fixed (apps/frontend-web/src/stores/task-store.ts: reloads the tasks when no status event arrived; api-client.ts unchanged)
- agy-plan r1 F4 reviewDetail missing from the status event and stale after a later hand-over => fixed (apps/frontend-web/src/stores/task-store.ts: startTask sets or clears it; the event carries no detail for any reason, so other tabs still need a reload, as the plan's Design now says)
- agy-plan r1 F5 plan does not say which file holds the unreached test => fixed (plan/2026-12-25-2497-start-tells-handover-outcome.md: Step 1 names test_start_tfactory_outcome_2497.py)
- agy-diff r1: 2 findings
- agy-diff r1 F1 the waiting-question test passes without the change => fixed (apps/web-server/tests/test_start_tfactory_outcome_2497.py)
- agy-diff r1 F2 some cases only guard the new refusal and pass on the old code => rejected: they are guards, and say so in a comment
