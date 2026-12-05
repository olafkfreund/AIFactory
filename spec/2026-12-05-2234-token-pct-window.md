---
status: approved
issue: 2234
intent: intent/2026-12-05-2234-token-pct-window.md
---

# Spec: Token usage reports a believable context share and separates cache reads

## Design

### What a "turn" is, and why last-turn input is not enough

`record_turn` is called once per agent session (`apps/backend/agents/coder.py:1212`, `parallel_integration.py:738`). Its usage comes from `run_session` (`apps/backend/agents/session.py:678-731`), which sums `ResultMessage.usage`. That usage already covers every model call in the session. The incident shows it: 1.97M input over 2 turns is about 988k per turn against a 200k window. So "the last turn's input" would still report about 494%.

The only figure that is a share of one window is the input of one model call. The SDK gives it: `AssistantMessage.usage` (claude-agent-sdk `types.py`, class `AssistantMessage`) is the usage of the call that produced that message.

### D1. Context share from the latest model call

- `session.py` keeps the latest main-thread `AssistantMessage.usage` (where `parent_tool_use_id is None`, so a subagent's own context is not mistaken for the main one). Context tokens are `input_tokens + cache_read_input_tokens + cache_creation_input_tokens` of that one call. It is added to the session's usage payload as `context_tokens` (0 when no such message carried usage).
- `TurnUsage` gets `context_tokens: int = 0`; `from_sdk_usage` reads the `context_tokens` key. `coder.py` and `parallel_integration.py` pass the key through.
- `record_turn` stores `lastContextTokens` and, with it, `lastContextWindow` (that turn's window) in `token_usage.json` when the turn's value is above 0. `maxTokens` is overwritten by every turn, so the count keeps its own window. A turn without the figure leaves both stored values as they are. New files start with both `null`.
- `render_breakdown` emits `contextTokens` and `contextWindow` (the stored values or `null`) and `pctOfWindow = min(100, contextTokens / contextWindow * 100)`, or `null` when `contextTokens` is `null`. The clamp covers a model whose real window is larger than `context_window_for_model` guesses; `contextTokens` next to `contextWindow` keeps that case visible.
- The window comes from the repo's model catalog first (`apps/backend/core/model-catalog.json`, `caps.context`, exact model id), then the existing suffix rule, then 200k. Without this, `claude-opus-5-5` (1M in the catalog) is taken as 200k and a 150k call reads 75% where 15% is right.
- Per-call usage that cannot be read as numbers counts as not measured; it must never fail the session.
- Files written before this change have no `lastContextTokens`, so they render `pctOfWindow: null`. `null` follows the existing `cacheHitRate` rule in the same function: unknown is not zero.
- Cumulative `totalInputTokens`, `totalTokens` and the rest are unchanged.

### D2. Per-category share

A category's cumulative tokens divided by the window has the same defect. The per-category `pctOfWindow` key is replaced by `pctOfTotal`: the category's share of `totalTokens` (input plus output), which sums to about 100. `CategoryBreakdown.as_dict` takes the total instead of the window. The web panel already computes this share itself and never read the old key; no other reader exists in the Factory repos.

### D3. Cache reads are their own category

- New category `cache_reads` ("Cache reads (context re-read)", colour `#64748b`) in `CATEGORY_LABELS` and `CATEGORY_COLORS`, placed after `system_instructions`.
- `attribute_turn` puts `cache_read_tokens` there. `system_instructions` keeps `cache_creation_tokens` only. The existing rule stays: when the turn reports any cached tokens the system prompt is not estimated from its segment; when it reports none, it is.
- Categories still sum to `total_input_tokens + output_tokens`.
- `_read_aggregate` already backfills new category keys with zero, so old files load.

### D4. Cost

- `totalCostUsd` is already the sum of the SDK's `total_cost_usd`. It does not change. The incident fits cache pricing: 1.97M tokens at a full Sonnet input rate would be about $5.9, and the record says $1.13. A test pins that the total equals the SDK figure.
- Per-category cost: each category's weight is its tokens, except `cache_reads`, whose tokens count at `CACHE_READ_COST_WEIGHT = 0.1` (Anthropic prices a cache read at 0.1 of base input). Cost is split by weight, so the categories still sum to the SDK total.

### D5. Web panel

`apps/frontend-web/src/components/task-detail/TokenUsagePanel.tsx`:

- The header shows total tokens and cost. The window line and bar use `contextTokens`, `contextWindow` and `pctOfWindow` from the API and are hidden when `pctOfWindow` or `contextTokens` is missing or `null` (a backend from before this change sends a cumulative `pctOfWindow` and no `contextTokens`). The local `totalTokens / maxTokens` calculation is removed.
- The category list is rendered from the API, so `cache_reads` appears without further change. The type drops the unused per-category `pctOfWindow`.
- One new translated string for the context line, in `en`, `fr` and `pt-BR`.

`docs/docs/concepts/observability-panels.md` section 1 is updated to match.

## Alternatives rejected

- **Last turn's input as the numerator** (the issue's first wording). A turn sums many model calls; it would still exceed 100% (about 494% in the incident).
- **Only fix the docstring.** Leaves a number that means nothing in the API.
- **Clamp the cumulative figure to 100.** The panel does this today; every long task reads 100%.
- **A numeric fallback for old files** (0, or a capped guess). It would present an invented figure as a measurement.
- **Keep the per-category `pctOfWindow` name with a new meaning.** A key whose name is wrong is worse than a renamed key with no readers.
- **Move cache creation out of `system_instructions` too.** Not asked for; the first call's cache write is mostly the system prefix.
- **Rewrite old files so their cache reads move to the new category.** Files from before #1398 do not record the split, the old cost cannot be repriced, and it would add a failure path to reading a file the build job wrote. Old records keep their old category figures; only their `pctOfWindow` changes, to `null`.
- **Full price weights (output at 5x, cache writes at 1.25x).** More accurate, but it differs per provider and the issue asks only about cache reads.
- **Context figure for QA sessions** (`qa/reviewer.py`, `qa/fixer.py`). They have their own message loops; wiring them is three more edits in files other teams are changing. A QA turn leaves the last measured value in place. Follow-up if the panel is used during QA.

## Risks

- `AssistantMessage.usage` is `None` on some providers or SDK paths. Then `context_tokens` is 0 and the API reports `null`: no worse than unknown.
- Test doubles for SDK messages (`MagicMock`) answer any attribute. The reader must accept only a real `dict` for usage, or a mock turns into a number.
- After a QA turn, or in a parallel build, `contextTokens` is the latest measured session's value, not necessarily the session that wrote last.
- A reader outside the Factory repos that expects a numeric `pctOfWindow`, or the per-category key, breaks. None is known.
- Old records keep cache reads under system instructions.

## Verification

- `apps/backend/.venv/bin/pytest tests/test_token_attribution.py -q` from `apps/backend` with `PYTHONPATH=.`, including a new regression test for the incident shape: 2 turns, about 1.97M cumulative input, mostly cache reads, last call's context 150k of 200k. Expect `pctOfWindow` 75.0, `cache_reads` holding the reads, `system_instructions` without them, category costs summing to the SDK total.
- A test that drives the real session loop and checks that the payload's `context_tokens` comes from the last main-thread assistant message.
- A rendered-panel test for a measured and an unknown response: `npm -w apps/frontend-web run test -- src/components/task-detail/TokenUsagePanel.test.tsx` and `npm -w apps/frontend-web run typecheck`, under Node 24.
- CI on the PR.
