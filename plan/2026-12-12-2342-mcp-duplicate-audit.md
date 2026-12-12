---
status: approved
issue: 2342
spec: spec/2026-12-12-2342-mcp-duplicate-audit.md
tiers:
  1: "light — one added condition in one file and one test, with an existing audit test module as the check"
reviewers:
  - claude (diff) # session rule (2026-12-12): Opus reviews the diff; the implementer is Fable. No plan review: the only step is light and has a check.
files:
  - intent/2026-12-12-2342-mcp-duplicate-audit.md
  - spec/2026-12-12-2342-mcp-duplicate-audit.md
  - plan/2026-12-12-2342-mcp-duplicate-audit.md
  - apps/web-server/server/mcp_stdio/router.py
  - tests/audit/test_task_action_audit.py
dependencies: []
---

# Plan: MCP apply-correction audits only a handback that started

AIFactory, branch `fix/2342-mcp-duplicate-audit` off `dev`. The PR says `Closes #2342`. The team lead does the one step in its own session; nothing is handed off.

## Decisions carried from the spec

- **D1** `proxy_apply_correction` (`apps/web-server/server/mcp_stdio/router.py`) audits only when the route's answer has `success`, `confirm` and `started`, as `apply_task_correction` does.
- **D2** Nothing else changes: the response, the REST route, the action name.
- Rejected, do not build: a shared predicate helper; a separate audit action for duplicates.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 A duplicate handback over MCP writes no audit row | new test test_proxy_apply_correction_duplicate_writes_no_row in tests/audit/test_task_action_audit.py | pre-merge |
| O2 A handback that started over MCP writes one mcp.task.apply_correction row | test_proxy_apply_correction_with_triage_reaches_route in the same file | pre-merge |

## Steps

1. Test first, then the fix.
   - `tests/audit/test_task_action_audit.py`: the `correction_calls` fixture's stub answers `{"success": True, "confirm": True, "started": True}` (a real start always carries `started`). Add `test_proxy_apply_correction_duplicate_writes_no_row` after `test_proxy_apply_correction_with_triage_reaches_route`: patch `execution.apply_correction` to answer `{"success": True, "confirm": True, "started": False, "duplicate": True}`, post a confirmed handback with a triage to the proxy, assert status 200, `duplicate` true in the body and `rows == []`.
   - Red run: run the new test before the fix; expected one `mcp.task.apply_correction` row.
   - `apps/web-server/server/mcp_stdio/router.py`: add `and result.get("started")` to the audit condition; the comment names a duplicate too.
   - Verify by:
     ```
     V=/mnt/code/Source-home/GitHub/AIFactory/apps/backend/.venv/bin
     env -u PYTHONPATH PYTHONPATH=apps/backend:apps/web-server $V/python -m pytest -q -p no:cacheprovider tests/audit/test_task_action_audit.py tests/test_mcp_task_control.py
     $V/ruff check apps/web-server/server/mcp_stdio/router.py tests/audit/test_task_action_audit.py
     $V/ruff format --check apps/web-server/server/mcp_stdio/router.py tests/audit/test_task_action_audit.py
     ```

   Deps: none
   Traps:
   - The fixture change is needed: without `started` the existing proxy test would lose its row.
   - The REST tests that use `correction_calls` do not assert on rows except in the 422 cases, where the stub is never called.

## Post-merge

1. Released with the next AIFactory image. Nothing else.

## Tests

The step 1 commands pass. Before the fix the new test fails with one audit row.

## Rollback

Revert the merge commit. No data or schema changes.

## Deviations

- The ratchet lines and the commit id are recorded in a second commit: the ratchet only gates committed files.

## Evidence

- 1 red: `env -u PYTHONPATH PYTHONPATH=apps/backend:apps/web-server /mnt/code/Source-home/GitHub/AIFactory/apps/backend/.venv/bin/python -m pytest -q -p no:cacheprovider tests/audit/test_task_action_audit.py -k duplicate_writes_no_row` (before the fix) → 1 failed: rows held one `mcp.task.apply_correction` row, expected none
- 1: `env -u PYTHONPATH PYTHONPATH=apps/backend:apps/web-server /mnt/code/Source-home/GitHub/AIFactory/apps/backend/.venv/bin/python -m pytest -q -p no:cacheprovider tests/audit/test_task_action_audit.py tests/test_mcp_task_control.py` → 86 passed
- 1: `ruff check apps/web-server/server/mcp_stdio/router.py tests/audit/test_task_action_audit.py` → All checks passed!
- 1: `ruff format --check apps/web-server/server/mcp_stdio/router.py tests/audit/test_task_action_audit.py` → 2 files already formatted
- 1: 57453e4d
- 1: `scripts/cq_ratchet.py --base origin/dev` with ruff (standards/ruff.toml) → cq-ratchet (ruff): 1 changed file(s) checked against the strict ruff baseline (0 improved, 1 unchanged, 0 regressed)
- 1: `scripts/cq_ratchet.py --tool mypy --base origin/dev` (standards/mypy.ini) → cq-ratchet (mypy): 1 changed file(s) checked against the mypy --strict baseline (0 improved, 1 unchanged, 0 regressed)
- O1: tests/audit/test_task_action_audit.py
- O2: tests/audit/test_task_action_audit.py

## Review triage
- claude-diff r1: 2 findings
- claude-diff r1 F1 two REST tests that share the correction_calls stub now also run the audit branch => rejected: they assert no rows, so no test intent is hidden
- claude-diff r1 F2 the one step landed in two commits => rejected: recorded under Deviations
