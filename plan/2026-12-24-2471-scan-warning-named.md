---
status: approved
issue: 2471
spec: spec/2026-12-24-2471-scan-warning-named.md
tiers:
  1: "heavy - security: approval of content that may carry a prompt injection"
  2: "heavy - security: which warning is recorded as approved"
  3: "light - documentation and generated OpenAPI"
reviewers:
  - agy (plan)   # a second look for a gap in the refusal
  - agy (diff)   # the implementer's blind spots
files:
  - apps/web-server/server/routes/plan_approval.py
  - apps/web-server/server/services/task_control.py
  - apps/web-server/tests/test_scan_approval_named.py   # new
  - apps/web-server/tests/test_scan_pause_delegation.py
  - apps/web-server/openapi.yaml                        # generated
  - apps/web-server/openapi-optin.yaml                  # generated
  - docs/docs/concepts/delegation.md
  - CHANGELOG.md
  - intent/2026-12-24-2471-scan-warning-named.md
  - spec/2026-12-24-2471-scan-warning-named.md
  - plan/2026-12-24-2471-scan-warning-named.md
dependencies: []
---

# Plan: approve-plan does not count a content-scan warning nobody was shown

Decided by the manager on the owner's pre-approval of 2026-12-23. This covers
every decision below.

Today `approve-plan` without `scan_digest` answers 200 and stores the current
warning as approved. After this change it answers 409. The digest that is stored
is the one that was checked. Tasks without a warning are approved as before.

A tried fix exists: `aif2471.patch` plus `test_scan_approval_named.py`. The
steps below describe it in full.

## Decisions

- Refuse with 409 `the content scan holds this task: a person must read the
  findings on the task page and approve there`.
- Refuse when `scan_held` is true, no digest is sent, and the pause reason is
  `plan_review`, `injection_scan` or none. Other states keep
  `task is not awaiting plan review`.
- Read the verdict digest before the scan checks. Store that one.
- No change to the MCP tools. They show the server's 409 body.
- No frontend change. The page already sends the digest.

## Not covered

The owner decides these. They reverse or extend #2435 and change unattended
runs. Each was reproduced on the fixed code with a flagged verdict.

- `auto`, `auto-simple` and `trusted-plan:*` approvals release a warning: no web
  hold, Job pause check false, coder gate passes, `approve-plan` without a digest
  answers 200.
- A person's approval given before the first scan releases a later warning in the
  coder's gate. The web holds it.
- An earlier approval that named no warning stays valid on the web and in the
  coder's gate.

So do not change automatic approvals, `review_state.json`, `agents/coder.py`,
`review/state.py`, `question_guards.py` or `agent_kubejob.py`.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 409 without `scan_digest` while an unapproved warning exists; nothing recorded | `test_scan_approval_named.py` | pre-merge |
| O2 The stored digest is the checked one, queued and restart path | `test_scan_approval_named.py` | pre-merge |
| O3 The task page sends the digest of the warning it shows | `test_scan_hold_board.py`, `PlanReviewSection.scan.test.tsx` | pre-merge |
| O4 A task without a warning is approved as before | `test_scan_approval_named.py`, existing suite | pre-merge |
| O5 The 409 text says a person must approve on the task page | `test_scan_approval_named.py` | pre-merge |

## Steps

1. Refuse the unnamed approval. First add
   `apps/web-server/tests/test_scan_approval_named.py`.
   - It uses `_held` and `_approve` from `test_scan_hold_board.py`. It covers:
     refusal for reasons `plan_review`, `injection_scan` and none; the built-task
     text; approval without a hold (no scan, clean, warn mode); approving again
     after a named approval; a warning written during approval (restart and
     queued); `record_plan_approval(..., scan=None)` stores None.
   - `routes/plan_approval.py`: import `scan_held` beside
     `require_approval_clear`. In `_require_plan_review`, after the pause-reason
     list is built, read the control once. If `scan_digest is None`, the reason
     is in the list or is `injection_scan`, and `scan_held(spec_dir, control)`,
     raise the 409. Then keep the existing reason check.
   - Add `Required while the scan holds the task.` to the `scan_digest`
     description.
   - `tests/test_scan_pause_delegation.py`: the `_approve` helper sends
     `scan_digest` when `scan_held`, as the page does.

   red: `pytest apps/web-server/tests/test_scan_approval_named.py -o asyncio_mode=auto -k names_no_warning`
   on the old code: 3 failed.
   Check: the same command, 3 passed.
   Deps: none
   Traps: a built task must not be told to approve on the page. Tests need a temp
   HOME.
   Skills: none
2. Store the digest that was checked.
   - `routes/plan_approval.py`: `_require_plan_review` returns `str | None`. Read
     `current = task_control.approval_digest(spec_dir / "injection_scan.json")`
     right after `require_approval_clear`, use it in the digest comparison, and
     return it. Keep the first call's result as `seen`. Pass `scan=seen` to both
     `record_plan_approval` calls (queued path, restart path). The second check
     before restart stays as it is.
   - `services/task_control.py`: `record_plan_approval(spec_dir, approved_by,
     scan: str | None = "")`. `""` reads the file now (other callers). Any other
     value is stored, also None, which matches nothing.

   red: `pytest apps/web-server/tests/test_scan_approval_named.py -o asyncio_mode=auto -k "during_approval or could_not_be_read"`
   on the old code: 3 failed.
   Check: the same command, 3 passed.
   Deps: 1
   Traps: do not write `scan or approval_digest(...)`: None would read the file
   again.
   Skills: none
3. Documentation.
   - `docs/docs/concepts/delegation.md`, the content-scan paragraph: 409 while the
     task holds a warning no approval covers; the MCP approve tools send no
     digest, a person approves on the task page; remove "Recover, then
     approve-plan" as an MCP way. Say that the build's own gate goes on after any
     valid plan approval, also an automatic or an earlier one.
   - `CHANGELOG.md`, `[Unreleased]` > `Security`: one entry (#2471).
   - `python scripts/generate-openapi-spec.py` and again with `--opt-in`.

   Check: each OpenAPI file differs only in that description.
   Deps: 1, 2
   Traps: do not hand-edit OpenAPI.
   Skills: none

## Tests

With a temporary `HOME`, from the repo root. The two file lists are the
`test_*.py` files whose name has `approv`, `scan`, `pause` or `question`, or
whose text names `plan_approval`, `approve_plan`, `approve-plan`,
`record_plan_approval` or `scan_held`.

- `apps/web-server/tests` list (19 files), `--asyncio-mode=auto`: 565 passed,
  1 skipped.
- `tests/` list (19 files), `-m "not slow"`: 698 passed.
- The same with `DATABASE_URL=postgresql+asyncpg://nobody@127.0.0.1:1/none`:
  web 528 passed, 37 failed, 1 skipped; root 698 passed. The base has 42 web
  failures: the same 37, and 5 of the new tests. No failure is new. The failures
  are 503 "Could not check the build queue".
- The new test file (11 tests): old code 6 failed, 5 passed; fixed code 11
  passed.
- Removing any one of these makes a test fail: the refusal, `injection_scan` in
  its reason list, the reason limit, the no-digest limit, `scan=seen` on the
  queued path, `scan=seen` on the restart path, the stored `scan`, the `== ""`
  test.
- `ruff check` and `ruff format --check` on the changed Python files.
- `apps/frontend-web`: `NODE_ENV=test vitest run PlanReviewSection`: 19 passed.

## Rollback

Revert the merge commit. No data migration.

Not verified: a live `kubejob` run, and `origin/dev` with #2470 and #2472 (the
patch applies there; tests not run there).

## Deviations

None yet.

## Evidence

- 1 red: `pytest --asyncio-mode=auto tests/test_scan_approval_named.py` in apps/web-server with the code of dev → 6 failed, 5 passed
- 1: 9622ab74
- 1: `pytest` over the files in tests/ that approve, scan or pause, and tests/audit, without and with an unreachable DATABASE_URL → 726 passed both times
- 2 red: `pytest --asyncio-mode=auto tests/test_scan_approval_named.py` in apps/web-server with the code of dev → 6 failed, 5 passed
- 2: 9622ab74
- 2: `pytest --asyncio-mode=auto` over the files in apps/web-server/tests that approve, scan, pause or ask → 1550 passed, 1 skipped
- 3: CHANGELOG.md
- 3: docs/docs/concepts/delegation.md
- O1: `pytest --asyncio-mode=auto tests/test_scan_approval_named.py` → 11 passed
- O2: `pytest --asyncio-mode=auto tests/test_scan_approval_named.py` → 11 passed
- O3: `npx vitest run PlanReviewSection` → 19 passed
- O4: `pytest --asyncio-mode=auto tests/test_scan_approval_named.py` → 11 passed
- O5: `pytest --asyncio-mode=auto tests/test_scan_approval_named.py` → 11 passed

## Review triage

- agy-plan r1: 1 finding
- agy-plan r1 F1 two sentences beside the corrected one in delegation.md go stale => fixed (docs/docs/concepts/delegation.md)
- agy-diff r1: 0 findings
