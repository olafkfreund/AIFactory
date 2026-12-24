---
status: approved
issue: 2447
spec: spec/2026-12-24-2447-scan-hold-board-approve.md
tiers:
  1: "heavy - security: the approval of content that may carry a prompt injection"
  2: "heavy - security: only the page makes sure the warning was seen"
  3: "light - documentation"
reviewers:
  - agy (plan)   # a second look for a way to approve a warning nobody saw
  - agy (diff)   # the implementer's blind spots
files:
  - apps/web-server/server/services/question_guards.py
  - apps/web-server/server/routes/plan_approval.py
  - apps/web-server/server/routes/tasks.py
  - apps/web-server/server/services/process_monitor.py
  - apps/web-server/tests/test_scan_hold_board.py   # new
  - apps/web-server/openapi.yaml                    # generated
  - apps/web-server/openapi-optin.yaml              # generated
  - apps/frontend-web/src/components/task-detail/PlanReviewSection.tsx
  - apps/frontend-web/src/components/task-detail/PlanReviewSection.scan.test.tsx   # new
  - apps/frontend-web/src/components/task-detail/PlanReviewSection.test.tsx
  - apps/frontend-web/src/components/task-detail/TaskDetailModal.tsx
  - apps/frontend-web/src/components/MissionControl.tsx
  - docs/docs/concepts/delegation.md
  - CHANGELOG.md
  - intent/2026-12-24-2447-scan-hold-board-approve.md
  - spec/2026-12-24-2447-scan-hold-board-approve.md
  - plan/2026-12-24-2447-scan-hold-board-approve.md
dependencies: []
---

# Plan: approve a content-scan hold on the task page

Decided by the manager on the owner's pre-approval of 2026-12-23.

A task held by the content scan has no approve button, and the page does not say
what the scan found. `approve-plan` also answers 409 while the control state
says `injection_scan` (`kubejob`), so the board cannot just call it.

The task page reads `scanHold` from `GET /api/tasks/{id}`, lists the findings as
plain text and approves with the digest of that warning. `approve-plan` accepts
`injection_scan` only with the matching digest. Without a digest it behaves as
before. A subprocess build the scan stops is parked for approval, not recorded
as completed. The hold itself (#2435) does not change.

The first rule: nothing in this change lifts a scan hold. Only an approval of
the shown warning does, or a later clean scan, as today. Decided by the manager
on the owner's pre-approval of 2026-12-23. The Stop button (#2448) and the
merge panel (#2449) are not touched.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 The task page of a held task lists what the scan found, as plain text, before the approve button, whatever the pause reason says | `PlanReviewSection.scan.test.tsx`, `test_scan_hold_board.py` | pre-merge |
| O2 A held task in plan review or paused for the scan is approved with one press on that page | `PlanReviewSection.scan.test.tsx`, `test_scan_hold_board.py` | pre-merge |
| O3 The press approves only the warning that was shown; a changed warning is refused and the button stays off until the result is read | `PlanReviewSection.scan.test.tsx`, `test_scan_hold_board.py` | pre-merge |

## Decisions

Decided by the manager on the owner's pre-approval of 2026-12-23.

- A held subprocess build is parked as `human_review` / `injection_scan`, never
  `plan_review`: that write drops `planApprovedScan`, and an older valid
  `review_state.json` would then lift the hold.
- The monitor writes `task_control.json` itself, so a missing or empty plan
  does not matter.
- An unreadable or wrongly shaped verdict gives no findings and `digest: null`.
  `pattern` and `file` must be strings.
- A held task uses the `needs_input` branch of the monitor: no completed event.
  A person's stop still counts as a stop.
- Approve-plan without `scan_digest` answers 409 for a parked task. Over MCP,
  use **Recover** first.

## Steps

1. Web server.
   - `services/question_guards.py`: `import hashlib`. Before `held_reason` add
     `scan_warning(spec_dir, control) -> dict | None`: `None` unless
     `scan_held`. Read `injection_scan.json` once as UTF-8 text;
     `OSError`/`UnicodeDecodeError` gives `{"findings": [], "digest": None}`.
     `findings` is `[{"pattern", "file"}]` from `matched`. The same empty result
     with `digest: None` on `ValueError`/`KeyError`/`TypeError`, when `matched`
     is empty, or when a `pattern` or `file` is not a string. Else `digest` is
     `sha256(text.encode()).hexdigest()`, equal to `approval_digest`.
   - `routes/plan_approval.py`: `ApprovePlanRequest.scan_digest: str | None`
     with a description. `_require_plan_review(spec_dir, scan_digest=None)`: when
     a digest is sent, compare it with
     `task_control.approval_digest(spec_dir / "injection_scan.json")`; raise 409
     "the content scan result changed; reload the task and read it" when it
     differs or the current value is `"missing"`; else also allow the reason
     `injection_scan`. Pass `request.scan_digest` at both calls.
   - `routes/tasks.py` `get_task`: add `result["scanHold"]` from
     `scan_warning`; `None` on `task_control.ControlUnreadableError`.
   - `services/process_monitor.py`, waiting-for-review check: import
     `_control_or_none` and `scan_held`. `held` is true when the task is not in
     `service._task_stopped`, `control = _control_or_none(spec_dir)` is not
     `None`, and `scan_held(spec_dir, control)`. Set `pause = "needs_input" if
     needs_input else "injection_scan" if held else None`. Every place in that
     branch that tests `needs_input` tests `pause`: write_control with
     `review_reason=pause` and `updated_by=f"{pause}_pause"`, emit the status,
     and return before the progress event. Only
     `question_pause.on_question_open` stays under `needs_input`.
   - New `tests/test_scan_hold_board.py` (33 cases): the read and approve
     side; verdicts that are invalid, empty or wrongly shaped; an approval with
     `auto_restart: true`; the monitor exit with a full, a missing and an empty
     plan; an older approval followed by a new warning in `README.md` (held,
     `scanHold`, delegation and merge refusal); a stopped task; an unreadable
     control file.
   - Regenerate both OpenAPI files: `HOME=$(mktemp -d) APP_DISABLE_AUTH=true
     python scripts/generate-openapi-spec.py`, then the same with `--opt-in`.
   → verify by the first command under Tests.
   red: `cd apps/web-server && HOME=$(mktemp -d) pytest tests/test_scan_hold_board.py -o asyncio_mode=auto -q`
   (old code: 28 of 33 fail; with the step: all pass)
   Deps: none
   Traps: temporary `HOME`, `-o asyncio_mode=auto`; `tests/test_unreadable_control.py`
   calls `_require_plan_review(spec_dir)` with one argument, so keep the default;
   CI (techdocs) checks the OpenAPI files for drift
   Skills: none
2. Frontend.
   - `PlanReviewSection.tsx`: `useScanHold(task)` returns
     `{scanHold, readFailed, reload}`; `scanHold` is `'unknown'` until
     `GET /tasks/{id}` answers for this id, status and reason, and a late
     answer for an older key is dropped. The exported `PlanReviewSection`
     calls it, renders nothing unless the task is held or in `human_review`
     with `plan_review`/`injection_scan`, and otherwise renders `before` and
     the card keyed by task id. A held task gets the title "Held by the Content
     Scan", the findings as `pattern in file` text nodes, the button "Approve
     Despite the Warning" and `scan_digest` in the request. Approve is off when
     `'unknown'`, when the digest is `null`, for `injection_scan` without a
     hold, and for any reason other than none, `plan_review` or
     `injection_scan` (then the text says to use the recover API or
     `task_recover`). With no hold shown, the press calls `reload` first and
     posts only if it answers `null`. A refused approval calls `reload`. A
     failed read shows **Retry**.
   - `TaskDetailModal.tsx` and `MissionControl.tsx`: render
     `<PlanReviewSection>` for every task (the modal passes
     `before={<Separator />}`); drop their own `plan_review` condition.
   - New `PlanReviewSection.scan.test.tsx` (14 cases), including a failed read
     before the press and a task that changes during it. The existing
     `PlanReviewSection.test.tsx` gets a status, a reason and a wait for the
     button.
   → verify by the frontend commands under Tests.
   red: `cd apps/frontend-web && NODE_ENV=test npx vitest run PlanReviewSection.scan`
   (old code: 14 of 14 fail; with the step: all pass)
   Deps: 1
   Traps: `injection_scan` is not in the `ReviewReason` type, so compare it as a
   `string`; never `dangerouslySetInnerHTML` or Markdown for findings; lint
   limit 2039 warnings
   Skills: none
3. `docs/docs/concepts/delegation.md`, the scan paragraph: the task page lists
   and approves the warning; which states need **Recover** (no button there); `scan_digest` and
   `scanHold.digest` over the API. `CHANGELOG.md`: one line under
   `[Unreleased]` / `Fixed`, saying that a parked build needs `scan_digest` → verify by reading the diff.
   Deps: 1, 2
   Traps: none
   Skills: none

## Tests

- In `apps/web-server`: `HOME=$(mktemp -d) pytest tests/test_scan_hold_board.py tests/test_question_guards.py tests/test_scan_pause_delegation.py tests/test_unreadable_control.py tests/test_pause_copilot_guard.py tests/test_approve_delegated.py tests/test_plan_approval_resume.py tests/test_agent_service_failover.py tests/test_subprocess_gate_refusal.py -o asyncio_mode=auto -q`: all pass (331), then the whole `tests` folder.
- Root: `npm ci --ignore-scripts --no-audit --no-fund`; in `apps/frontend-web`: `NODE_ENV=test npx vitest run`, `npx tsc --noEmit -p .`, `npm run lint`.
- Mutation checks. Removing any one of these must fail a test:
  - server: parking with `injection_scan` (park as `plan_review`, or through
    `_update_plan_status`); `held`; the stop check; the `control is not None`
    check; the early return; the empty-`matched` check; the string check;
    `digest: None` for a bad shape; the unreadable-control guard in `get_task`;
    the not-held check in `scan_warning`; the digest comparison; the `missing`
    test; refusing `injection_scan` without a digest; passing the digest to the
    second check.
  - frontend: off for a `null` digest; off for `injection_scan` without a hold;
    off for another reason; off while unread; sending `scan_digest`; the read
    before the press; no post after a failed read; the read after a refusal;
    keying the read by status and reason; dropping a late answer; **Retry**.

## Rollback

Revert the commit. No data format changes: `scan_digest` is optional and
`scanHold` is read-only.

## Deviations

- From the second plan review: a deeply nested verdict file (`RecursionError`)
  counts as unreadable, in `scan_held` too, and an `injection_scan` pause with
  no hold behind it shows the Recover text instead of only a disabled button.

## Evidence

- 1 red: `pytest tests/test_scan_hold_board.py` in `apps/web-server` with the code of dev → 29 failed, 5 passed (the five guard behaviour that stays)
- 1: 0d326f0e
- 1: `pytest --asyncio-mode=auto tests` in `apps/web-server` → 2700 passed, 1 skipped; dev: 2666 passed, 1 skipped
- 1: `pytest` on the 16 root test files that name the changed code → 424 passed
- 2 red: `npx vitest run src/components/task-detail/PlanReviewSection.scan.test.tsx` with the page of dev → 15 failed
- 2: 0d326f0e
- 2: `npx vitest run` → 494 passed, 6 skipped
- 2: `npx tsc --noEmit -p .` → no errors
- 2: `npm run lint` → 0 errors, 2013 warnings (limit 2039)
- 3: docs/docs/concepts/delegation.md
- O1: `npx vitest run` and `pytest tests/test_scan_hold_board.py` → all passed, 34 in the server file
- O2: `npx vitest run` and `pytest tests/test_scan_hold_board.py` → all passed, 34 in the server file
- O3: `npx vitest run` and `pytest tests/test_scan_hold_board.py` → all passed, 34 in the server file

## Review triage

- agy-plan r1: 5 findings
- agy-plan r1 F1 [blocker] HIGH [process_monitor.py:591-593], [task_control.py:224-226], [question_guards.py:42-53]: Parking a held subprocess build as `human_review`/`plan_review` silently lifts t => fixed (59170cc729)
- agy-plan r1 F2 [blocker] HIGH [process_monitor.py:591-593], [agent_service.py:560-618], [coder.py:1572-1583]: Routing a held subprocess build through `service._update_plan_status(project_path, sp => fixed (59170cc729)
- agy-plan r1 F3 [blocker] HIGH [plan/2026-12-24-2447-scan-hold-board-approve.md:54-60] vs [spec/2026-12-24-2447-scan-hold-board-approve.md:14-18]: `scan_warning` only returns `digest: None` on `OS => fixed (59170cc729)
- agy-plan r1 F4 MEDIUM [process_monitor.py:610-632, 725]: In the waiting-for-review branch, if `actual_phase` is `CODING`/`QA_REVIEW`/`QA_FIXING`/`COMPLETED`, `process_monitor` emits `Ta => fixed (59170cc729)
- agy-plan r1 F5 LOW [plan/2026-12-24-2447-scan-hold-board-approve.md:56-58]: `scan_warning` should explicitly check `isinstance(matched, list)` and `isinstance(item["pattern"], str) and  => fixed (59170cc729)
- agy-plan r2: 2 findings
- agy-plan r2 F1 LOW plan/2026-12-24-2447-scan-hold-board-approve.md:107-118: When `task.status === "human_review"` and `reviewReason === "injection_scan"` with `scanHold === null` (e.g.  => fixed (7637075a63)
- agy-plan r2 F2 LOW plan/2026-12-24-2447-scan-hold-board-approve.md:65-72: `scan_warning` catches `OSError`/`UnicodeDecodeError`/`ValueError`/`KeyError`/`TypeError`, but not `RecursionEr => fixed (7637075a63)
- agy-diff r1: 3 findings
- agy-diff r1 F1 MEDIUM [PlanReviewSection.tsx] and [PlanReviewSection.tsx]: When `reload()` fails after an earlier successful read for the same `key` (for example, on the pre-press re-re => fixed (7b48391763)
- agy-diff r1 F2 LOW [PlanReviewSection.tsx] and [PlanReviewSection.tsx]: `useScanHold` fetches `GET /tasks/${task.id}` (which returns the live `reviewReason` alongside `scanHold`) but on => rejected: the server refuses with 409 and the page then reads the hold again; a status event refreshes the list
- agy-diff r1 F3 LOW [test_scan_hold_board.py] and [test_scan_hold_board.py]: `_exit()` invokes `service._monitor_process` with `cmd=None, env=None`, so the auto-continuation path in [pro => fixed (7b48391763)
