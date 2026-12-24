---
status: approved
issue: 2401
author: olafkfreund
---

# Intent: choose the agent on POST /api/tasks/from-issue (#2401)

## Problem

`FromIssueRequest` has no way to say which agent builds the task. The model
comes only from the difficulty tier (`intake/execution_block.py`,
`_STATIC_MODEL` and the low-tier resolver), so a caller that wants Codex cannot
ask for it, although planning and coding already route by model
(`phase_config.infer_provider_from_model`). Checked on `876494f7`: still true.
CFactory#676 will be the caller.

## Proposed outcome

- **O1.** `agent` = `claude`, `codex` or `antigravity` runs that build's planning, coding (every subtask) and QA-fix phases on that agent.
- **O2.** Any other value is refused with 422.
- **O3.** A disabled or logged-out agent is refused with 422 `agent_unavailable` and no task is created.
- **O4.** A request without `agent` behaves as before.
- **O5.** The agent is recorded in `task_metadata.json` and in a task audit log entry, and a response to a request with `agent` says which agent the task has.

## Affected users and systems

Callers of `POST /api/tasks/from-issue` (CFactory#676 next), the AIFactory web
server and build runs, and whoever pays for the chosen provider.

## Constraints

- A fixed allowlist. A caller can never pass a model, provider, flag or endpoint string.
- No silent fallback to another provider.
- A request without the field behaves as before.

## Open questions

None.
