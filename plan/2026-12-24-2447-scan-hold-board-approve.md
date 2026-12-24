---
status: draft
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
as completed. The hold itself (#2435) does not change. The Stop button (#2448) and the
merge panel (#2449) are not touched.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 The task page of a held task lists what the scan found, as plain text, before the approve button, whatever the pause reason says | `PlanReviewSection.scan.test.tsx`, `test_scan_hold_board.py` | pre-merge |
| O2 A held task in plan review or paused for the scan is approved with one press on that page | `PlanReviewSection.scan.test.tsx`, `test_scan_hold_board.py` | pre-merge |
| O3 The press approves only the warning that was shown; a changed warning is refused and the button stays off until the result is read | `PlanReviewSection.scan.test.tsx`, `test_scan_hold_board.py` | pre-merge |

## Steps

1. Web server.
   - `services/question_guards.py`: `import hashlib`. Before `held_reason` add
     `scan_warning(spec_dir, control) -> dict | None`: `None` unless
     `scan_held`. Read `injection_scan.json` once as UTF-8 text;
     `OSError`/`UnicodeDecodeError` gives `{"findings": [], "digest": None}`.
     `findings` is `[{"pattern": str, "file": str}]` from `matched`, or `[]` on
     `ValueError`/`KeyError`/`TypeError`. `digest` is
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
   - `services/process_monitor.py`, waiting-for-review check: `held` is
     `scan_held(spec_dir, control)` with `control = _control_or_none(spec_dir)`
     (not held when `None`). A held task takes that branch also without
     `review_state.json` or with an approved one, so it becomes
     `human_review`/`plan_review`.
   - New `tests/test_scan_hold_board.py` (16 cases), including an approval with
     `auto_restart: true` and the monitor exit followed by an approval.
   - Regenerate both OpenAPI files: `HOME=$(mktemp -d) APP_DISABLE_AUTH=true
     python scripts/generate-openapi-spec.py`, then the same with `--opt-in`.
   → verify by the first command under Tests.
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
   - New `PlanReviewSection.scan.test.tsx` (12 cases). The existing
     `PlanReviewSection.test.tsx` gets a status, a reason and a wait for the
     button.
   → verify by the frontend commands under Tests.
   Deps: 1
   Traps: `injection_scan` is not in the `ReviewReason` type, so compare it as a
   `string`; never `dangerouslySetInnerHTML` or Markdown for findings; lint
   limit 2039 warnings
   Skills: none
3. `docs/docs/concepts/delegation.md`, the scan paragraph: the task page lists
   and approves the warning; which states need **Recover** (no button there); `scan_digest` and
   `scanHold.digest` over the API. `CHANGELOG.md`: one line under
   `[Unreleased]` / `Fixed` → verify by reading the diff.
   Deps: 1, 2
   Traps: none
   Skills: none

## Tests

- In `apps/web-server`: `HOME=$(mktemp -d) pytest tests/test_scan_hold_board.py tests/test_question_guards.py tests/test_scan_pause_delegation.py tests/test_unreadable_control.py tests/test_pause_copilot_guard.py tests/test_approve_delegated.py tests/test_plan_approval_resume.py tests/test_agent_service_failover.py -o asyncio_mode=auto -q`: all pass, then the whole `tests` folder. Before the fix, 13 of the 16 new server cases and all 12 new frontend cases fail.
- Root: `npm ci --ignore-scripts --no-audit --no-fund`; in `apps/frontend-web`: `NODE_ENV=test npx vitest run`, `npx tsc --noEmit -p .`, `npm run lint`.
- Mutation checks. Each must fail a test: dropping the digest comparison;
  dropping the `missing` test; allowing `injection_scan` without a digest; not
  sending `scan_digest` from the button; not passing it to the second check;
  dropping `held` in the monitor; keying the read by task id only; dropping the
  read before the press or after a refusal; a **Retry** that does nothing.

## Rollback

Revert the commit. No data format changes: `scan_digest` is optional and
`scanHold` is read-only.

## Deviations

None yet.

## Evidence

## Review triage
