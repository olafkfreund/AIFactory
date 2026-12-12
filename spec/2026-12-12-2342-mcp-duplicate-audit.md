---
status: approved
issue: 2342
intent: intent/2026-12-12-2342-mcp-duplicate-audit.md
---

# Spec: MCP apply-correction audits only a handback that started

## Design

- **D1.** In `proxy_apply_correction` the audit condition becomes `success and confirm and started`, the REST route's rule.
- **D2.** Nothing else changes: the response, the REST route, and the audit action name.

## Alternatives rejected

- **Share one predicate between the route and the proxy.** A helper for one three-term condition used twice; not worth a new name.
- **Audit duplicates under a separate action.** Nobody asked for it, and REST does not record them either.

## Risks

- A caller that counted `mcp.task.apply_correction` rows as deliveries sees fewer rows. None is known; the REST rows already count starts only.

## Verification

- O1: a proxy test in `tests/audit/test_task_action_audit.py` where the route answers a duplicate: status 200 and no audit row.
- O2: the existing proxy test `test_proxy_apply_correction_with_triage_reaches_route`, with its stub answering `started: true`, still sees one row.

## Open questions

None.
