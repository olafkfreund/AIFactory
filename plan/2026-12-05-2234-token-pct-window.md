---
status: draft
issue: 2234
spec: spec/2026-12-05-2234-token-pct-window.md
coders:
  1: claude # independent: no Deps, passes its own pytest file alone
  2: claude # Deps 1 done; wave is Claude-only by owner decision
  3: claude # independent of 2: frontend only, passes vitest alone
  4: claude # documentation, after 1 and 3 fix the wording
tiers:
  1: "standard — local new logic in one module with a regression test"
  2: "standard — small wiring across three files, checked by a unit test and a source check"
  3: "standard — one component, three locale files and a new unit test"
  4: "light — one documentation paragraph"
  5: "light — runs the existing checks, no code"
reviewers:
  - codex (plan) # default plan reviewer; checks the steps against the code
  - codex (diff) # a provider other than the implementer reviews the diff
files:
  - apps/backend/agents/token_attribution.py
  - apps/backend/agents/session.py
  - apps/backend/agents/coder.py
  - apps/backend/agents/parallel_integration.py
  - tests/test_token_attribution.py
  - apps/frontend-web/src/components/task-detail/TokenUsagePanel.tsx
  - apps/frontend-web/src/components/task-detail/TokenUsagePanel.test.tsx
  - apps/frontend-web/src/shared/i18n/locales/en/tasks.json
  - apps/frontend-web/src/shared/i18n/locales/fr/tasks.json
  - apps/frontend-web/src/shared/i18n/locales/pt-BR/tasks.json
  - docs/docs/concepts/observability-panels.md
  - plan/2026-12-05-2234-token-pct-window.md
dependencies: []
---

# Plan: Token usage reports a believable context share and separates cache reads

Issue #2234. `GET /api/tasks/{id}/token-usage` reported `pctOfWindow` 988.05 on a 2-turn task and put 1.97M cache-read tokens under "System instructions".

Approved decisions (from the spec; this plan can be implemented without it):

- **A turn is a whole agent session.** `record_turn` gets usage summed over every model call in the session (`apps/backend/agents/session.py:678-731`). So "last turn's input" can still exceed the window. The numerator must be the input of one model call.
- **D1.** The latest main-thread `AssistantMessage.usage` (SDK field, per model call; main thread means `parent_tool_use_id is None`) gives `context_tokens = input_tokens + cache_read_input_tokens + cache_creation_input_tokens`. It travels: session usage payload key `context_tokens` → `TurnUsage.context_tokens` → `token_usage.json` key `lastContextTokens` → API keys `contextTokens` and `pctOfWindow`. `pctOfWindow = min(100, contextTokens / maxTokens * 100)`, rounded to 2 places, or `null` when `contextTokens` is unknown (old files, providers without per-call usage). A turn with `context_tokens == 0` leaves the stored value unchanged. Cumulative totals are unchanged.
- **D2.** Per-category `pctOfWindow` is removed and replaced by `pctOfTotal`: category tokens as a percent of `totalTokens` (input plus output).
- **D3.** New category `cache_reads`, label `Cache reads (context re-read)`, colour `#64748b`, placed directly after `system_instructions`. It holds `cache_read_tokens`. `system_instructions` keeps `cache_creation_tokens` only. Categories still sum to total input plus output.
- **D4.** `totalCostUsd` is unchanged (it is the SDK's figure). Per-category cost is split by weight: tokens, except `cache_reads` tokens count at `CACHE_READ_COST_WEIGHT = 0.1`. The category costs still sum to the turn's SDK cost.
- **D5.** The web panel shows the API's `contextTokens / maxTokens (pctOfWindow%)` and hides the line and bar when `pctOfWindow` is `null`.
- **Not done, on purpose:** no rewrite of old files; no price weights for output or cache writes; no context figure from QA sessions (`qa/reviewer.py`, `qa/fixer.py` are not touched); no change to the per-worker map, the completion event, `emit_usage`, the route or `openapi.yaml`.

Run every command from the team worktree. Backend tests: `cd apps/backend && PYTHONPATH=. .venv/bin/pytest ../../tests/test_token_attribution.py -q` (the `.venv` is a symlink to the main clone's; do not commit it).

## Steps

1. `apps/backend/agents/token_attribution.py` and `tests/test_token_attribution.py`: categories, cost, context share → verify by `cd apps/backend && PYTHONPATH=. .venv/bin/pytest ../../tests/test_token_attribution.py -q` (all pass)
   Deps: none
   Changes, by current line:
   - 30-32 (module docstring) and 83-86 (comment above `_FRESH_INPUT_CATEGORIES`): say that cache writes fund `system_instructions` and cache reads have their own category.
   - 68-81 `CATEGORY_LABELS` / `CATEGORY_COLORS`: insert `"cache_reads": "Cache reads (context re-read)"` and `"cache_reads": "#64748b"` as the second entry of each dict. Add `CACHE_READ_COST_WEIGHT = 0.1` below them with a one-line why (Anthropic bills a cache read at 0.1 of base input).
   - 137-164 `TurnUsage`: add field `context_tokens: int = 0` (after `cost_usd`, so positional construction in tests still works). In `from_sdk_usage` add `context_tokens=int(usage.get("context_tokens", 0) or 0)`.
   - After `TurnUsage`: add a pure helper
     `def context_tokens_of(msg: Any) -> int`: return 0 unless `type(msg).__name__ == "AssistantMessage"`, `getattr(msg, "parent_tool_use_id", None) is None` and `isinstance(getattr(msg, "usage", None), dict)`; otherwise the sum of `input_tokens`, `cache_read_input_tokens`, `cache_creation_input_tokens` with the same `int(x or 0)` pattern as `from_sdk_usage`.
   - 167-183 `CategoryBreakdown.as_dict(self, key, total_tokens)`: emit `"pctOfTotal": round(tokens / total_tokens * 100, 2)` (0.0 when the total is 0) in place of `"pctOfWindow"`. Keep the key order otherwise.
   - 186-197 `TurnAttribution`: add `context_tokens: int = 0`; fix the comment at 194-195 (`system_instructions` is no longer the sum).
   - 200-275 `attribute_turn`: keep `cached_tokens > 0` as the switch for "do not estimate the system prompt". Inside it set `cats["system_instructions"].tokens = usage.cache_creation_tokens` and `cats["cache_reads"].tokens = usage.cache_read_tokens`. Replace the cost block at 262-266: weight per category is `cat.tokens`, times `CACHE_READ_COST_WEIGHT` for `cache_reads`; `cat.cost_usd = usage.cost_usd * weight / weight_total` when `weight_total > 0 and usage.cost_usd > 0`. Return `context_tokens=usage.context_tokens`. Update the docstring bullets (cached, cost).
   - 293-316 `_empty_aggregate`: add `"lastContextTokens": None` with a one-line comment (#2234: input of the latest model call; None = not measured). Fix the #1398 comment at 301.
   - 465-608 `record_turn`: in the `try` branch, after the cache counters (530-535): `if attribution.context_tokens > 0: agg["lastContextTokens"] = attribution.context_tokens`. In the `except OSError` branch (576-592): `single["lastContextTokens"] = attribution.context_tokens or None`.
   - 611-663 `render_breakdown`: rewrite the docstring to state D1 and D2. Read `ctx = agg.get("lastContextTokens")`; treat anything that is not an `int` above 0 as `None` (`bool` is not accepted). Pass `total_tokens` (computed at 634; move that line above the loop) to `as_dict`. Emit `"contextTokens": ctx` and `"pctOfWindow": round(min(100.0, ctx / max_tokens * 100.0), 2) if ctx else None`.
   Tests in `tests/test_token_attribution.py`:
   - 48-60: rename to `test_cache_reads_and_writes_land_in_separate_categories`; expect `system_instructions == 1000`, `cache_reads == 5000`, `user_messages == 100`.
   - 63-80: expect `cache_reads == 1000` and `system_instructions == 0`.
   - 114-119: expect `cache_reads == 100` and `system_instructions == 0`.
   - 133-153 `test_pct_of_window_math`: aggregate gets `"lastContextTokens": 20_000` → `pctOfWindow == 10.0`, `contextTokens == 20_000`; the `user_messages` entry has `pctOfTotal == 100.0` and no `pctOfWindow` key. Add: without `lastContextTokens` → `pctOfWindow is None`; with `lastContextTokens: 500_000` on a 200k window → `100.0`.
   - 414-421: rename to `..._system_instructions_holds_only_writes`; expect `system_instructions == 100`, `cache_reads == 900`; the sum assertion at 419 stays.
   - 445-450 legacy file test: also assert `pctOfWindow is None` and `contextTokens is None`.
   - New `test_cache_reads_cost_weighted_at_cache_rate`: `TurnUsage(input_tokens=100, output_tokens=100, cache_read_tokens=1000, cost_usd=1.0)` with `PromptSegments(user_prompt="u" * 400)` → `user_messages`, `cache_reads` and `thinking_and_output` each cost `pytest.approx(1 / 3)`; the category costs sum to 1.0.
   - New `test_issue_2234_two_turn_incident(tmp_path)`: two `record_turn` calls, each `TurnUsage(input_tokens=40, output_tokens=500, cache_read_tokens=958_000, cache_creation_tokens=30_000, cost_usd=0.565, context_tokens=150_000)`, model `claude-sonnet-4-5`. Expect `turns == 2`, `totalInputTokens == 1_976_080`, `pctOfWindow == 75.0`, `contextTokens == 150_000`, `cache_reads` tokens `1_916_000`, `system_instructions` tokens `60_000`, `totalCostUsd == pytest.approx(1.13)`, category `costUsd` sum `pytest.approx(1.13, abs=1e-4)`, and `json.loads(usage_file_path(tmp_path).read_text())["lastContextTokens"] == 150_000`. Then a third `record_turn` with `context_tokens` left at 0 keeps `contextTokens == 150_000`.
   - New `test_context_tokens_of`: with tiny local classes named `AssistantMessage` and `ResultMessage`: main-thread assistant with `usage={"input_tokens": 5, "cache_read_input_tokens": 100, "cache_creation_input_tokens": 20}` → 125; same with `parent_tool_use_id="t1"` → 0; `usage=None` → 0; a `ResultMessage` with usage → 0; a `MagicMock()` → 0.
   Traps:
   - `_read_aggregate` (330-349) runs on a file the build job wrote and only suppresses `JSONDecodeError`/`OSError`. Do not add `int()` calls on file values there; do the `lastContextTokens` type check in `render_breakdown` with `isinstance`, so a bad value renders `null` and cannot raise.
   - `MagicMock` messages answer every attribute, and `int(MagicMock())` is 1. `context_tokens_of` must use the `type(msg).__name__` and `isinstance(..., dict)` checks exactly as written.
   - Grep `tests/` and `apps/` for `pctOfWindow` and `system_instructions` after the change; only this module, its test and the panel (step 3) may match. `as_dict` has one caller (`render_breakdown`).
   - `render_breakdown({})` must still work (asserted at the end of the #2233 test, about line 475).
   - The module is stdlib-only by design (plus `routing_policy`). Add no import.
   - Do not touch `_fold_worker`, `_stamp_fallback`, `read_breakdown` or the `emit_usage` call.

2. `apps/backend/agents/session.py`, `coder.py`, `parallel_integration.py`: carry `context_tokens` from the session to `record_turn` → verify by the step 1 command plus `PYTHONPATH=. .venv/bin/pytest ../../tests/test_worker_duration_ms.py ../../tests/test_session_connect_watchdog.py -q`
   Deps: 1
   Changes:
   - `session.py` 46-48: add `from .token_attribution import context_tokens_of` to the relative imports. At 505-509 add `_context_tokens = 0`. In the message loop, directly after `msg_type = type(msg).__name__` (512) and before the `AssistantMessage` branch (521): `_context_tokens = context_tokens_of(msg) or _context_tokens`. In `usage_payload` (725-732) add `"context_tokens": _context_tokens`. Add the key to the docstring list at 467-473.
   - `coder.py` 1181-1193 and `parallel_integration.py` 717-729: add `"context_tokens": usage_payload.get("context_tokens", 0)` (`_usage_payload` in the parallel file) to the dict passed to `TurnUsage.from_sdk_usage`.
   - `tests/test_token_attribution.py`: new `test_session_and_producers_carry_context_tokens`: read the three source files with `Path.read_text` (same approach as `tests/test_worker_duration_ms.py:133-155`) and assert `'"context_tokens": _context_tokens'` is in `session.py` and `.get("context_tokens", 0)` is in the other two.
   Traps:
   - The `AssistantMessage` branch at 521 is `if ... elif` chained to the `ResultMessage` branch at 678. Add the new line as its own statement above the `if`, not as a new branch, or the chain breaks.
   - `token_attribution` imports nothing from `agents`, so the new import cannot cycle. Check with `PYTHONPATH=. .venv/bin/python -c "import agents.session"`.
   - `charge_tokens(spec_dir, usage_payload)` reads the same payload; an extra key must not change it (it reads named token keys only; confirm by reading it before editing).
   - Do not edit `qa/reviewer.py` or `qa/fixer.py` (decided: out of scope).
   - Other teams edit `coder.py` and `session.py` in this wave: change only the lines named, and rebase on `origin/dev` before pushing.

3. `apps/frontend-web/src/components/task-detail/TokenUsagePanel.tsx`, new `TokenUsagePanel.test.tsx`, and `tokenUsage` in the three `tasks.json` locale files → verify by `cd apps/frontend-web && npx vitest run src/components/task-detail/TokenUsagePanel.test.tsx && npm run typecheck`
   Deps: none (the API shape is fixed by this plan)
   Changes:
   - Header comment 4-8 and types 19-38: `TokenCategory` drops `pctOfWindow`; `TokenUsageData.pctOfWindow` becomes `number | null`, optional; add `contextTokens?: number | null`.
   - Add `export function contextPercent(pctOfWindow: number | null | undefined): number | null` returning `null` for `null`/`undefined`, else `Math.min(100, Math.round(pctOfWindow))`.
   - 108-110: replace the local `windowPct` calculation with `const windowPct = contextPercent(data.pctOfWindow);`.
   - 115-128 summary row: show `formatTokens(data.totalTokens)` and the cost only. Below it, when `windowPct !== null`, one line with `t('tasks:tokenUsage.context', { used: formatTokens(data.contextTokens ?? 0), max: formatTokens(data.maxTokens), pct: windowPct })`.
   - 131-143 bar: render only when `windowPct !== null`; thresholds unchanged.
   - Locale files, `tokenUsage` block (`en` 251-255, `fr` 246-250, `pt-BR` 241-245), new key `context`: en `Context: {{used}} / {{max}} ({{pct}}%)`, fr `Contexte : {{used}} / {{max}} ({{pct}} %)`, pt-BR `Contexto: {{used}} / {{max}} ({{pct}}%)`.
   - `TokenUsagePanel.test.tsx` (pattern: `TaskMetadata.test.tsx` in the same folder): `contextPercent(null)` and `(undefined)` → `null`; `(65.6)` → 66; `(988.05)` → 100; `(0)` → 0.
   Traps:
   - The worktree has no `node_modules`. Symlink `apps/frontend-web/node_modules` from the main clone (`/mnt/code/Source-home/GitHub/AIFactory/apps/frontend-web/node_modules`) and do not commit it; never run npm in the main clone.
   - `0` is a real percent: compare with `!== null`, never truthiness.
   - `npm run lint` has a warning cap (`--max-warnings 2039`); add no warning.
   - The category list (156-179) already renders whatever the API sends; leave it.

4. `docs/docs/concepts/observability-panels.md` section 1 (lines 17-18): header line is total tokens and cost; a context line shows the latest model call's input against the window and is hidden when unknown; add **Cache reads (context re-read)** to the category list; "share of the window" becomes "share of the total" → verify by `grep -n "Cache reads" docs/docs/concepts/observability-panels.md`
   Deps: 1, 3
   Traps: keep the example plausible (no `3.19M / 200.0k (100%)`); change nothing outside section 1.

5. Whole-change check: step 1, 2 and 3 commands again, then `apps/backend/.venv/bin/ruff check apps/backend/agents tests/test_token_attribution.py` and `ruff format --check` on the same paths; commit (the pre-commit hook runs the suite; never skip it); `git fetch origin dev && git rebase origin/dev`; push; open the PR against `dev` linking intent, spec and plan → verify by a green hook and `gh pr checks --watch --interval 60`
   Deps: 1, 2, 3, 4
   Traps: a failure shared by every PR in the wave (for example a base-image CVE) means stop and report blocked. Never merge the PR. `git status` must not show the `.venv` or `node_modules` symlinks staged.

## Post-merge

1. None required. After the next deploy the owner may open a new task's Observability tab and confirm the context line is at or below 100% and "Cache reads" is listed. Records written before the deploy show no context line.

## Tests

- `cd apps/backend && PYTHONPATH=. .venv/bin/pytest ../../tests/test_token_attribution.py ../../tests/test_worker_duration_ms.py ../../tests/test_model_fallback_visible.py ../../tests/test_qa_evidence.py -q` → all pass.
- `cd apps/frontend-web && npx vitest run src/components/task-detail/TokenUsagePanel.test.tsx && npm run typecheck` → pass.
- Red before the fix: `test_issue_2234_two_turn_incident` fails on the current code (`pctOfWindow` 988.04, no `cache_reads` category).

## Rollback

Revert the PR. `token_usage.json` files written meanwhile carry two extra keys (`lastContextTokens`, the `cache_reads` category) that the old code ignores or renders as an unlabelled category; nothing needs migrating.

## Draft review

Pending.

## Deviations

None yet.

## Evidence

## Review triage
