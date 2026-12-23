---
status: approved
issue: 2342
author: olafkfreund
---

# Intent: MCP apply-correction audits only a handback that started

## Problem

The stdio-MCP proxy for `task_apply_correction` (`apps/web-server/server/mcp_stdio/router.py`, `proxy_apply_correction`) writes the `mcp.task.apply_correction` audit row when the route's answer has `success` and `confirm`. The REST route it delegates to (`apps/web-server/server/routes/execution.py`, `apply_task_correction`) also requires `started`.

A replayed handback answers `success: true, confirm: true, started: false, duplicate: true`: nothing ran. Over MCP it still gets an audit row; over REST it does not. The comment in the proxy says "Same rule as the REST route".

## Proposed outcome

- **O1.** A duplicate handback over MCP writes no audit row.
- **O2.** A handback that started over MCP still writes exactly one `mcp.task.apply_correction` row.

## Affected users and systems

Readers of the audit log; the MCP `task_apply_correction` tool (TFactory handbacks). The response body does not change.

## Constraints

- No change to the REST route or to `apply_correction`.
- No deploy, cluster or secret change.

## Open questions

None.
