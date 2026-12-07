---
status: approved
issue: 2234
author: olafkfreund
---

# Intent: Token usage reports a believable context share and separates cache reads

## Problem

`GET /api/tasks/{id}/token-usage` returned a record that cannot be right for the E2E P1 task (Factory#3882, run `mvr-20261124`): 2 turns, 1,976,107 input tokens, 1,976,027 of them under "System / CLAUDE.md / AGENTS.md", and `pctOfWindow` 988.05.

Three things are wrong:

- `pctOfWindow` divides the input summed over the whole task by the context window. The docstring says it uses the live context. A sum over many model calls is not a share of one window.
- Every cache read is counted as system instructions. A cache read is the model re-reading the earlier conversation on each call. It is not fresh system text, and it dominates the category.
- Each category's cost is its raw token share of the bill. Cache reads cost about a tenth of fresh input, so the category that holds them is shown as far more expensive than it was.

The task detail panel has the same first defect: it divides total tokens by the window and caps the result at 100%, so every long task shows 100%.

## Proposed outcome

- `pctOfWindow` is the share of the context window that the latest model call used. It is never above 100. When that figure is not known, it is `null`, not a made-up number.
- Cache reads are their own category in the breakdown. "System instructions" no longer contains them.
- Category costs weight cache reads at the cache-read rate and still add up to the provider-reported total. `totalCostUsd` stays the provider-reported total.
- The task detail panel shows the context share from the API, or hides it when it is unknown.
- Cumulative totals stay in the response as raw fields.

## Affected users and systems

- AIFactory backend: `apps/backend/agents/token_attribution.py`, the agent session loop that reports usage, and the two callers that pass it on.
- AIFactory web UI: the token usage panel on the task detail page.
- Readers of `token_usage.json` and of the token-usage API. No reader of `pctOfWindow` or of the category keys was found in CFactory, TFactory, PFactory or Factory.
- People reading E2E campaign cost and context reports.

## Constraints

- Additive on disk: `token_usage.json` files written before this change must still load.
- Category tokens must still add up to total input plus output.
- Token accounting must never fail a build or the API read.
- No change to `totalCostUsd`, to the per-worker map, or to the completion event.
- Other teams are changing nearby code in this wave: keep the diff to this issue.
- No cluster, secret or gitops change.

## Open questions

None. The wave is approve-unseen; design choices are recorded in the spec.
