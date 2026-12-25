---
status: approved
issue: 2516
tiers:
  1: "standard - one branch in the Done check and its two callers, with a regression test"
  2: "light - changelog and one guide sentence"
reviewers:
  - agy  # plan review; which cards may skip the subtask check
  - agy  # diff review; provider other than the implementer
files:
  - plan/2026-12-25-2516-close-handed-over-card.md
  - apps/web-server/server/routes/task_service.py
  - apps/web-server/server/routes/tasks.py
  - apps/web-server/tests/test_handed_over_card_done_2516.py
  - guides/PFACTORY_TAG_TAXONOMY.md
  - CHANGELOG.md
---

# Close a card that was handed over to TFactory (#2516)

## Why

The fault is still there after #2497. Start sends a TFactory spec and writes
`human_review` with review reason `handed_to_tfactory` into the control record.
AIFactory builds nothing, so the plan's subtasks stay `pending`. Moving the card
to Done then fails in `validate_done_status`
(`apps/web-server/server/routes/task_service.py:265`) with 400 "only 0/1
subtasks are completed". TFactory sends no verdict that changes an AIFactory
status, and `guides/PFACTORY_TAG_TAXONOMY.md` tells the person to "close the
task yourself". The person cannot. `force: true` on the status route skips the
check, but the page sends it only after a merge.

Reproduced on dev with the new test: 2 failed (both Done routes), 14 passed.

## Proposed outcome

- **O1.** A person can move a handed-over card to Done with one action (drag, or
  the task update API), and no build is started.
- **O2.** A card with open subtasks that was not handed over is still refused.

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23:

- `validate_done_status` also takes `spec_dir`. It skips the subtask check only
  when all of this holds: the control record says `human_review` with
  `reviewReason` `handed_to_tfactory`; it was not read from the plan
  (`_migratedFromPlan` absent); and the labels still route the spec to TFactory.
  Labels that cannot be read count as "no": the subtask check then applies.
  Both callers in `tasks.py` pass `spec_dir`. The argument is optional, so other
  callers do not change.
- The plan check is needed because a spec with no control file takes its reason
  from `implementation_plan.json`, which a build agent writes. Start always
  writes the control file.
- The routing check is needed because a coder Start does not clear the old reason
  until the build ends. It can only build a card whose labels no longer route to
  TFactory, and then the subtask check applies again.
- A card handed over before #2497 has no reason and stays refused. No migration:
  moving it to Backlog and pressing Start marks it, and TFactory does not take a
  spec twice. Backlog comes first because such a card sits In progress with
  nothing running: Stop answers 404 and the page offers Recover, not Start. The
  guide and changelog say so.
- No page change. Dragging to Done already calls the status route.
- The finished verification does not close the card. TFactory's verdict does not
  reach AIFactory's status today; adding that is a new cross-service callback.
  The issue accepts either way.
- "Send to TFactory" and the hand-off after a build set no such reason. Their
  cards keep the subtask check, so an unfinished build is still refused.
- Done behaves as it does for every card. The status route (drag) closes the
  linked GitHub issue. No TFactory verdict is checked, so the guide tells the
  person to check it first.
- Limit: Done clears the review reason. A card moved to Done and then back cannot
  be moved to Done again until Start marks it as handed over again.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 a person closes a handed-over card | `test_a_handed_over_card_with_open_subtasks_can_be_closed`, both routes | pre-merge |
| O1 an older card, after Backlog and Start | `test_an_older_card_can_be_closed_after_backlog_and_start`, both routes | pre-merge |
| O2 an unfinished build is refused | `test_an_unfinished_build_is_still_refused` (five reasons), `test_a_card_no_longer_routed_to_tfactory_is_still_refused`, `test_the_plan_alone_cannot_mark_a_card_as_handed_over`, all on both routes | pre-merge |

## Steps

1. Server check and test.
   - New `apps/web-server/tests/test_handed_over_card_done_2516.py`. It runs
     Start through `_run` from `test_start_tfactory_outcome_2497.py`, then both
     Done routes. Keep the tests synchronous: `_run` and `_start` call
     `asyncio.run`, which fails silently inside an async test.
   - `server/routes/task_service.py:265`:
     `validate_done_status(plan: dict, spec_dir: Path | None = None)`. Before
     reading `phases`, return `(True, "")` when `_handed_to_tfactory(spec_dir)`:
     the control record has `status` `"human_review"`, `reviewReason`
     `"handed_to_tfactory"` and no `_migratedFromPlan` key, and
     `tfactory_route(spec_dir)` is not `None`; `OSError` and `ValueError` from it
     mean no. Import `tfactory_route` from `server.services.tfactory_route`;
     `task_control` and `Path` are already imported. One test case more: an
     unreadable `requirements.json` is refused.
     Add a one-line comment saying why.
   - `server/routes/tasks.py:473` (`update_task_status`) and `:577`
     (`update_task`): pass `spec_dir`. `guard_task_status` already runs before
     both.
   - Check, from `apps/web-server`:
     `pytest tests/test_handed_over_card_done_2516.py tests/test_start_tfactory_outcome_2497.py --asyncio-mode=auto`,
     then `ruff format --check` and `ruff check` on the changed files.
2. Documentation.
   - `guides/PFACTORY_TAG_TAXONOMY.md`, after "close the task yourself": by
     check the verdict, then move the card to Done; open subtasks do not block it,
     no build starts, and dragging closes the linked GitHub issue. A card handed
     over earlier: move it to Backlog and press Start first.
   - `CHANGELOG.md`, `[Unreleased]`, `Fixed`: one entry naming #2516.
   - No OpenAPI change: no route, field or response changes.

## Tests

The new file, the #2497 route tests, and the existing tests that call these
routes (`tests/test_task_service_module.py`,
`tests/test_kanban_corrupt_plan_write.py` and the others that name them).

## Rollback

Revert the commit. No stored data changes shape.

## Deviations

None yet.

## Evidence

- 1 red: `pytest tests/test_handed_over_card_done_2516.py` in apps/web-server on dev → 4 failed, 16 passed
- 1: `pytest tests/test_handed_over_card_done_2516.py tests/test_start_tfactory_outcome_2497.py tests/test_start_task_tfactory_route.py tests/test_task_status_writer.py` → 62 passed
- 1: `pytest` over the test files that name these routes, web-server and root → 116 passed, 88 passed
- 1: `ratchet and format gates` → 0 regressed
- 2: guides/PFACTORY_TAG_TAXONOMY.md
- 2: CHANGELOG.md
- O1: `pytest tests/test_handed_over_card_done_2516.py` → passed within the 62
- O2: `pytest tests/test_handed_over_card_done_2516.py` → passed within the 62

## Review triage

- agy-plan r1: 2 findings
- agy-plan r1 F1 [blocker] labels that cannot be read let an unfinished build be closed => fixed (plan/2026-12-25-2516-close-handed-over-card.md, Design and step 1)
- agy-plan r1 F2 the guard does not ask for the Human Review status => fixed (plan/2026-12-25-2516-close-handed-over-card.md, Design and step 1)
- agy-diff r1: 2 findings
- agy-diff r1 F1 no test needs the Human Review check => fixed (apps/web-server/tests/test_handed_over_card_done_2516.py::test_only_a_card_in_human_review_counts_as_handed_over)
- agy-diff r1 F2 the Why section still gives the counts of the first trial => rejected: it is the approved text; Evidence holds the final counts
