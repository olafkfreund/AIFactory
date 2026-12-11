---
status: approved
issue: 2326
author: olafkfreund
---

# Intent: the MCP apply-correction tool reports a refused handback as not applied

## Problem

`task_apply_correction` (`apps/backend/agents/tools_pkg/tools/task_control.py`, about line 646) returns `{"correction_applied": true, "details": raw}` for every response that is not an HTTP error. The apply-correction route answers a refused handback (stale `tested_sha`, bad format, missing triage fields) with HTTP 200 and `{"success": false, "rejected": true, "started": false, ...}` (`apps/backend/qa/correction.py`). An MCP caller (Claude Code, TFactory's MCP client) is told the fix was applied when nothing started.

## Proposed outcome

- **O1.** A refused handback (`success` false or `rejected` true) gives `correction_applied: false`, with the server's response, including its reason, under `details`.
- **O2.** A started correction, and a duplicate of an already accepted one, still give `correction_applied: true`.

## Affected users and systems

AIFactory MCP server: the `task_apply_correction` tool and its callers.

## Constraints

No change to the route, the service or the request the tool sends.

## Open questions

None.
