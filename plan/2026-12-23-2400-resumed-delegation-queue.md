---
status: approved
issue: 2400
tiers:         # every implementation step
  1: "standard - local logic in two files with a regression test"
  2: "standard - changes whether Start runs the local coder or delegates; the step 3 tests cover both"
  3: "standard - new tests with a clear check"
  4: "light - documentation, a few lines"
reviewers:
  - agy (plan)   # an independent check of where the queue is written
  - agy (diff)   # the implementer's blind spots
files:
  - apps/web-server/server/services/auto_fix_service.py
  - apps/web-server/server/services/delegation_runner.py
  - apps/web-server/server/routes/execution.py
  - apps/web-server/tests/test_delegation_queue.py     # new
  - docs/docs/concepts/delegation.md
  - plan/2026-12-23-2400-resumed-delegation-queue.md
dependencies: []
---

# Plan: a resumed delegation is tracked

Builds on #2394, which is merged into `dev`. The trial applies to
`origin/dev` at `1807de5b`. Line numbers are from that commit.

## Why

Two faults together leave a resumed delegation untracked.

1. `/start` does not see that an Auto-Fix task is delegated. It reads
   `enableDelegation` and `githubIssueNumber` from `task_metadata.json` only
   (`routes/execution.py:736-765`, `:894`). Auto-Fix writes them only to
   `requirements.json[metadata]`. So a resumed Auto-Fix task runs the local
   coder, and Copilot is never assigned.
2. Only `start_auto_fix` marks a queue item `delegated`
   (`services/auto_fix_service.py:576-586`). Even when `/start` does delegate,
   the item stays `planning`.

`scan_delegated_tasks` follows only `delegated` items, so Copilot's pull request
is never linked. Reproduced with a spec that Auto-Fix wrote itself: after pause,
resume and `/start`, no assignment and the item is still `planning`.

## Proposed outcome

- **O1.** A delegation that paused and resumed leaves its queue item `delegated`, with `delegatedAt`, and the tracker checks it.
- **O2.** A task with no queue item gets none.
- **O3.** An Auto-Fix delegation that does not pause is still marked `delegated`.
- **O4.** `"enableDelegation": false` in `task_metadata.json` keeps Start local.
- **O5.** Start on a `declined` or `in_review` task runs locally. Its queue item does not change.

## Design

`/start` takes the two delegation flags from `_read_task_metadata`, the reader
Auto-Fix already uses. It merges both files, and `task_metadata.json` wins.

`run_delegation` is the one place both callers pass through, and its docstring
already says it persists the queue state. It marks the item. `start_auto_fix`
drops its own write, so there is one writer.

- The item is found by `specId`, which is unique in a project. No item is created.
- The write comes after the assignment and before the status event, so a client
  that reloads on the event sees the new status.
- No changelog entry: `CHANGELOG.md` is written by release commits. The
  delegation guide is updated instead.

### Which tasks Start hands to Copilot

Decided by the manager on the owner's pre-approval of 2026-12-23:

- Start on a task whose queue item is `declined` runs locally, as it does today.
  It is not handed to Copilot again.
- All other tasks with delegation on go to delegation on Start.
- The rule behind it: Start must never silently hand finished or refused work to
  Copilot a second time.

The queue has five statuses: `planning`, `building`, `delegated`, `in_review`
and `declined`.

- `declined` means the tracker saw no matching pull request for 24 hours
  (`delegation_tracker.py`).
- `in_review` means the tracker found Copilot's pull request. The tracker only
  follows `delegated` items, so the item stays `in_review` when that pull request
  is merged or closed. It is finished work, so it runs locally too.
- `delegated` is neither finished nor refused. Start delegates it again: it
  posts the plan and assigns again, and the 24 hour clock restarts.

The check is `delegation_closed(project_id, spec_id)` in
`auto_fix_service.py`. It reads the queue with `get_queue`, only when delegation
is on. It does not catch errors: an unreadable queue fails the request, as it
does in `get_queue`'s other callers. It never falls through to Copilot.

**Shared with #2399 (approve route).** That plan decides delegate or local in
`delegation_issue` (`delegation_runner.py`), which is not on `dev` yet. Both
routes must also call `delegation_closed`. Whichever change lands second reuses
the function that is there: the approve route delegates only when
`delegation_issue(...)` returns a number and `delegation_closed(...)` is false.
The #2399 trial also reads `task_metadata.json` only in the approve route. It
needs `_read_task_metadata`, or an Auto-Fix task still builds locally there.

### Behaviour that changes on Start

- A task with the flags only in `requirements.json` now delegates. Before, it
  ran locally.
- Items already stuck at `planning` are not repaired. Start the task again. One
  that was resumed before this ships ran on the local agent, not Copilot.

Rejected: writing the queue in the `/start` route (a second writer, and the next
caller would miss it); letting the tracker follow `planning` items (it cannot
tell a paused task from a delegated one, and would start decline clocks early).

Risk: a failed write of the project store now also fails a `/start` delegation
after Copilot was assigned. Auto-Fix already behaves this way.

Out of scope: the approve route (#2399) and the separate `dispatch-to-copilot`
route, which does not use `run_delegation`. The Auto-Fix start route
(`start_auto_fix`) is also unchanged: asked for by issue number, it writes a new
queue item and delegates, even over a `declined` one.

**Not covered** (needs a follow-up issue): a delegation that paused before the
planner wrote `implementation_plan.json`. `/start` then runs spec creation
(except for `simple` tasks) and does not delegate. That is unchanged.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 a resumed delegation is tracked | `test_a_resumed_delegation_is_tracked` | pre-merge |
| O2 no new queue item | `test_a_task_without_a_queue_item_gets_none` | pre-merge |
| O3 an unpaused Auto-Fix delegation is marked | `test_auto_fix_marks_its_delegation_tracked` | pre-merge |
| O4 `task_metadata.json` turns delegation off | `test_task_metadata_can_turn_delegation_off` | pre-merge |
| O5 a closed delegation starts locally | `test_a_closed_delegation_starts_locally[declined]` and `[in_review]` | pre-merge |

## Steps

1. Move the queue write into the runner.
   - `apps/web-server/server/services/auto_fix_service.py:147`: before `_queued`, add

     ```python
     def mark_delegated(project_id: str, spec_id: str, delegated_at: str) -> None:
         """Set the task's queue item, if it has one, to ``delegated`` (#2400)."""
         for item in get_queue(project_id):
             if item.get("specId") == spec_id:
                 _upsert_queue_item(
                     project_id,
                     {
                         **item,
                         "status": "delegated",
                         "delegatedAt": delegated_at,
                         "updatedAt": delegated_at,
                     },
                 )
     ```

   - Same file, lines 568-586: `await run_delegation(...)` without `result =`, and
     delete the `_upsert_queue_item` block after it with its comment.
   - `apps/web-server/server/services/delegation_runner.py`: import
     `from .auto_fix_service import mark_delegated` with the other function-level
     imports (line 87) with `# noqa: PLC0415 - import cycle`, and after `delegated_at = ...` (line 186) add

     ```python
     # Here, not in the callers: a resumed task comes back through /start.
     mark_delegated(project_id, spec_id, delegated_at)
     ```

   → verify by `ruff check` on both files.
   Deps: none.
   Traps: keep the import inside the function, the two modules import each other.
   Skills: none.
2. Start reads both files and skips closed delegations.
   - `auto_fix_service.py`: before `_queued`, after `mark_delegated`, add

     ```python
     def delegation_closed(project_id: str, spec_id: str) -> bool:
         """True when the queue says Copilot refused or already answered this task."""
         return any(
             item.get("specId") == spec_id
             and item.get("status") in ("declined", "in_review")
             for item in get_queue(project_id)
         )
     ```

   - `apps/web-server/server/routes/execution.py:894-895`: before
     `wants_delegation`, import `_provider_for, _read_task_metadata,
     delegation_closed` from `server.services.auto_fix_service`, absolute like the imports at the top and drop the `_provider_for` import inside the
     `if`. Then

     ```python
     # Auto-Fix writes these two flags only to requirements.json (#2400).
     flags = _read_task_metadata(spec_dir)
     # A refused or answered delegation is never handed over again: run locally.
     wants_delegation = bool(flags.get("enableDelegation")) and not delegation_closed(
         project_id, spec_id
     )
     issue_number = flags.get("githubIssueNumber")
     ```

   → verify by `ruff check`.
   Deps: 1.
   Traps: do not reassign `task_metadata`; it is the file the route writes.
   Skills: none.
3. Add `apps/web-server/tests/test_delegation_queue.py` with the cases in
   "Done when" (six tests, one of them run for two statuses). Let Auto-Fix write
   the spec (`start_auto_fix`, or `_write_spec_dir` for the case with no queue
   item). Never hand-write the flags: that hides fault 1. Seed a second task's
   queue item and assert it is unchanged. The fake planner writes
   `implementation_plan.json` and, to pause, `review_reason="needs_input"`.
   Resume by clearing the reason and posting to the real `/start` route. For the
   closed cases, set the item's status, replace `start_task_execution` with a
   mock, and assert it ran, nothing was assigned and the item is the same.
   → verify by the first Tests command.
   Deps: 1, 2.
   Traps: pytest needs `--asyncio-mode=auto`. Run with a temporary HOME.
   Skills: none.
4. `docs/docs/concepts/delegation.md`: under the status table, before "The
   5-minute polling lag", add "A delegation that paused (for a question or a plan
   review) stays at `planning` in the Auto-Fix queue. Once the task is resumed and
   handed to the agent, the queue item moves to `delegated` and polling starts. A
   task that was never in the queue is not added to it." Under "What happens
   when Copilot declines?", replace 'uncheck "Delegate" on the same spec and
   re-trigger.' with 'press Start. A task that is `declined` or `in_review` in
   the Auto-Fix queue runs on the local agent; it is not handed to Copilot
   again.' → verify by `git diff`.
   Deps: 2.
   Traps: none.
   Skills: none.

## Tests

In `apps/web-server`, with `HOME=$(mktemp -d)`:

- `pytest --asyncio-mode=auto tests/test_delegation_queue.py` → 6 passed. On the
  old code the resumed case and the no-queue-item case fail; the other four
  pass. Without the `delegation_closed` call both closed cases fail.
  An `audit_logs` log line is expected noise.
- The same command with every test file in `tests` and `../../tests` that
  matches `enableDelegation|/start\b|start_task`, plus `test_questions_api.py`
  and `test_auto_fix_pull_on_poll.py` → all pass.
- `ruff check` and `ruff format --check` on the changed Python files → clean.
- The CI ratchet's limits, checked per changed file: `ruff check --config
  standards/ruff.toml` has no more findings per rule than the base, and `mypy
  --config-file standards/mypy.ini --strict` (with the ratchet's test flags) has
  0 errors on the new test file.

## Rollback

Revert the commit. Queue items already marked `delegated` stay valid.

## Deviations

None yet.

## Evidence

- 1 red: `pytest tests/test_delegation_queue.py --asyncio-mode=auto` on the old code → 2 failed, 4 passed
- 1: `pytest tests/test_delegation_queue.py --asyncio-mode=auto` → 6 passed
- 2: `pytest tests/test_delegation_queue.py --asyncio-mode=auto` → 6 passed
- 3: `pytest tests/test_delegation_queue.py --asyncio-mode=auto` → 6 passed
- 3: `pytest` on the web-server test files about delegation, start and Auto-Fix → 458 passed
- 2: `scripts/cq_ratchet.py` for ruff and for mypy --strict → 4 files checked each, 0 regressed
- 4: docs/docs/concepts/delegation.md
- O1: `pytest tests/test_delegation_queue.py --asyncio-mode=auto -k resumed` → passed
- O2: `pytest tests/test_delegation_queue.py --asyncio-mode=auto -k gets_none` → passed
- O3: `pytest tests/test_delegation_queue.py --asyncio-mode=auto -k marks_its` → passed
- O4: `pytest tests/test_delegation_queue.py --asyncio-mode=auto -k turn_delegation_off` → passed
- O5: `pytest tests/test_delegation_queue.py --asyncio-mode=auto -k closed_delegation` → passed; both cases fail without the check

## Review triage

- agy-plan r1: 2 findings
- agy-plan r1 F1 the import needs no lint exception when it is absolute => fixed (e515f69c34)
- agy-plan r1 F2 the risk note names projects.json, but the project store is written => fixed (e515f69c34)
- agy-diff r1: 1 finding
- agy-diff r1 F1 the lint and type checks are not in the evidence => fixed (plan/2026-12-23-2400-resumed-delegation-queue.md)
