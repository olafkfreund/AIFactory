---
status: approved
issue: 2326
spec: spec/2026-12-11-2326-mcp-correction-applied.md
coders:
  1: agy # owner rule (2026-12-10): Codex and agy implement, Claude manages; Codex has no shell this session
tiers:
  1: "light — one return line and tests in one file, with an existing check"
reviewers:
  - claude (diff) # a provider other than the implementer (agy); no plan review: the only step is light with a check
files:
  - apps/backend/agents/tools_pkg/tools/task_control.py
  - tests/test_mcp_task_control.py
  - plan/2026-12-11-2326-mcp-correction-applied.md
dependencies: []
---

# Plan: the MCP apply-correction tool reports a refused handback as not applied

AIFactory, branch `fix/2326-mcp-correction-applied` off `dev`. The PR says `Closes #2326`.

## Decisions carried from the spec

- `apps/backend/agents/tools_pkg/tools/task_control.py` (`task_apply_correction`, about line 646): replace `return _format_json({"correction_applied": True, "details": raw})` with
  `applied = not isinstance(raw, dict) or (bool(raw.get("success")) and not raw.get("rejected") and bool(raw.get("started") or raw.get("duplicate")))` and `return _format_json({"correction_applied": applied, "details": raw})`, with the comment `# #2326: the route answers a refused handback with 200 and success false.`
- Nothing else changes.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 A refused handback gives correction_applied false with the reason in details | new test in tests/test_mcp_task_control.py | pre-merge |
| O2 Started and duplicate corrections give true | existing started test plus a new duplicate case | pre-merge |

## Steps

1. Apply the decision. In `tests/test_mcp_task_control.py`, next to the existing `task_apply_correction` tests (about lines 667-760) and with the same stub style: a refusal stub returning `{"success": False, "rejected": True, "started": False, "stale": True, "error": "stale handback"}` → `correction_applied is False` and `details["rejected"] is True`; a duplicate stub `{"success": True, "started": False, "duplicate": True}` → `True`.
   → verify by:
   ```bash
   /mnt/code/Source-home/GitHub/AIFactory/apps/backend/.venv/bin/pytest tests/test_mcp_task_control.py -q
   /mnt/code/Source-home/GitHub/AIFactory/apps/backend/.venv/bin/ruff check apps/backend/agents/tools_pkg/tools/task_control.py tests/test_mcp_task_control.py
   /mnt/code/Source-home/GitHub/AIFactory/apps/backend/.venv/bin/ruff format --check apps/backend/agents/tools_pkg/tools/task_control.py tests/test_mcp_task_control.py
   ```
   Red run: the refusal test before the change fails (`correction_applied` is True).
   Deps: none
   Traps:
   - Run from the worktree root with the main checkout's venv (the worktree has none).
   - If ruff reports a long line, split the expression over lines; keep the logic.

## Post-merge

None.

## Tests

The commands under step 1, all green.

## Rollback

Revert the merge commit.

## Deviations

None yet.

## Evidence

- 1: `pytest tests/test_mcp_task_control.py -q` → 48 passed; ruff check and format --check → clean
- 1 red: `pytest tests/test_mcp_task_control.py -q -k apply_correction` (before the change) → 1 failed: test_apply_correction_refused_handback_reports_not_applied, assert True is False
- O1: `pytest tests/test_mcp_task_control.py -q -k refused_handback` → passed
- O2: `pytest tests/test_mcp_task_control.py -q -k apply_correction` → started and duplicate cases pass

## Review triage

- claude-diff r1: 2 findings
- claude-diff r1 F1 a non-dict response still counts as applied => rejected: the plan keeps today's behaviour for non-dict bodies; the route always returns a dict
- claude-diff r1 F2 only the stale refusal is tested => rejected: the other refusals take the same rejected branch
