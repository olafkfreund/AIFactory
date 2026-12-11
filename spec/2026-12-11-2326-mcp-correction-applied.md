---
status: approved
issue: 2326
intent: intent/2026-12-11-2326-mcp-correction-applied.md
---

# Spec: the MCP apply-correction tool reports a refused handback as not applied

## Design

In `task_apply_correction`, compute `applied` from the response instead of the constant: when `raw` is a dict, `applied = bool(raw.get("success")) and not raw.get("rejected") and bool(raw.get("started") or raw.get("duplicate"))`; any other response type keeps `True` (today's behaviour). Return `{"correction_applied": applied, "details": raw}`.

The service's shapes (`apps/backend/qa/correction.py`): refused → `success: false, rejected: true, started: false`; started → `success: true, started: true`; duplicate → `success: true, started: false, duplicate: true`; dry run (`confirm: false`) → `success: true, started: false`, which the tool never sends (it always sends `confirm: true`).

## Alternatives rejected

- Return an MCP error for a refusal: callers parse `correction_applied`; an error changes the tool's contract more than needed.

## Risks

A caller that ignored `correction_applied` is unaffected; one that trusted it now sees the truth.

## Verification

- O1: `tests/test_mcp_task_control.py`: a stubbed refusal response gives `correction_applied` false and `details.rejected` true.
- O2: the existing started test still passes; a new duplicate case gives true.
