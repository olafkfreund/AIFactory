---
status: approved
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
- **D1.** The latest main-thread `AssistantMessage.usage` (SDK field, per model call; main thread means `parent_tool_use_id is None`) gives `context_tokens = input_tokens + cache_read_input_tokens + cache_creation_input_tokens`. It travels: session usage payload key `context_tokens` → `TurnUsage.context_tokens` → `token_usage.json` keys `lastContextTokens` and `lastContextWindow` → API keys `contextTokens`, `contextWindow` and `pctOfWindow`. The window of the measuring turn is stored with the count, because `maxTokens` is overwritten by every turn and a later turn may use another model. `pctOfWindow = min(100, contextTokens / contextWindow * 100)`, rounded to 2 places, or `null` when `contextTokens` is unknown (old files, providers without per-call usage). A turn with `context_tokens == 0` leaves both stored values unchanged. Cumulative totals and `maxTokens` are unchanged.
- **D1b.** The window comes from the repo's model catalog first. `context_window_for_model` returned 200k for `claude-opus-5-5`, which the catalog (`apps/backend/core/model-catalog.json`, `models.<id>.caps.context`) lists at 1M; a 150k call would have shown 75% in place of 15%. Order: exact catalog entry for the model id, then the existing `[1m]` / `-1m` suffix rule, then 200k. This also corrects `maxTokens` for catalogued models.
- **D2.** Per-category `pctOfWindow` is removed and replaced by `pctOfTotal`: category tokens as a percent of `totalTokens` (input plus output).
- **D3.** New category `cache_reads`, label `Cache reads (context re-read)`, colour `#64748b`, placed directly after `system_instructions`. It holds `cache_read_tokens`. `system_instructions` keeps `cache_creation_tokens` only. Categories still sum to total input plus output.
- **D4.** `totalCostUsd` is unchanged (it is the SDK's figure). Per-category cost is split by weight: tokens, except `cache_reads` tokens count at `CACHE_READ_COST_WEIGHT = 0.1`. The category costs still sum to the turn's SDK cost.
- **D5.** The web panel shows the API's `contextTokens / contextWindow (pctOfWindow%)` and hides the line and bar when `pctOfWindow` is `null`.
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
     `def context_tokens_of(msg: Any) -> int`: return 0 unless `type(msg).__name__ == "AssistantMessage"`, `getattr(msg, "parent_tool_use_id", None) is None` and `isinstance(getattr(msg, "usage", None), dict)`; otherwise the sum of `input_tokens`, `cache_read_input_tokens`, `cache_creation_input_tokens`, each as `int(x or 0)`. Wrap the sum in `try/except (TypeError, ValueError, OverflowError)` and return 0 there, and return 0 for a negative sum: this runs inside the session loop, where an exception ends the session as an error (`session.py:754`), so unusable telemetry must read as "not measured".
   - 167-183 `CategoryBreakdown.as_dict(self, key, total_tokens)`: emit `"pctOfTotal": round(tokens / total_tokens * 100, 2)` (0.0 when the total is 0) in place of `"pctOfWindow"`. Keep the key order otherwise.
   - 186-197 `TurnAttribution`: add `context_tokens: int = 0`; fix the comment at 194-195 (`system_instructions` is no longer the sum).
   - 200-275 `attribute_turn`: keep `cached_tokens > 0` as the switch for "do not estimate the system prompt". Inside it set `cats["system_instructions"].tokens = usage.cache_creation_tokens` and `cats["cache_reads"].tokens = usage.cache_read_tokens`. Replace the cost block at 262-266: weight per category is `cat.tokens`, times `CACHE_READ_COST_WEIGHT` for `cache_reads`; `cat.cost_usd = usage.cost_usd * weight / weight_total` when `weight_total > 0 and usage.cost_usd > 0`. Return `context_tokens=usage.context_tokens`. Update the docstring bullets (cached, cost).
   - 278-290 `context_window_for_model`: before the suffix rule, look the model id up in the catalog: a module-level `_catalog_context(model: str) -> int | None` that reads `Path(__file__).resolve().parent.parent / "core" / "model-catalog.json"` once (cache the parsed `models` dict in a module global; on `OSError`, `ValueError` or a wrong shape cache `{}`), and returns `models[model]["caps"]["context"]` only when it is an `int` above 0 (not `bool`). Exact key match only; no prefix guessing. Update the docstring.
   - 293-316 `_empty_aggregate`: add `"lastContextTokens": None` and `"lastContextWindow": None` with a one-line comment (#2234: input of the latest model call and the window it ran in; None = not measured). Fix the #1398 comment at 301.
   - 465-608 `record_turn`: in the `try` branch, after the cache counters (530-535): `if attribution.context_tokens > 0:` set `agg["lastContextTokens"] = attribution.context_tokens` and `agg["lastContextWindow"] = window` together. In the `except OSError` branch (576-592): when `attribution.context_tokens > 0` set the same two keys on `single`.
   - 611-663 `render_breakdown`: rewrite the docstring to state D1 and D2. Read `ctx = agg.get("lastContextTokens")` and `ctx_window = agg.get("lastContextWindow")`; treat a value that is not an `int` above 0 as `None` (`bool` is not accepted). If `ctx` is `None`, `ctx_window` is `None` too; if `ctx` is set and `ctx_window` is `None`, use `max_tokens`. Pass `total_tokens` (computed at 634; move that line above the loop) to `as_dict`. Emit `"contextTokens": ctx`, `"contextWindow": ctx_window` and `"pctOfWindow": round(min(100.0, ctx / ctx_window * 100.0), 2) if ctx else None`.
   Tests in `tests/test_token_attribution.py`:
   - 48-60: rename to `test_cache_reads_and_writes_land_in_separate_categories`; expect `system_instructions == 1000`, `cache_reads == 5000`, `user_messages == 100`.
   - 63-80: expect `cache_reads == 1000` and `system_instructions == 0`.
   - 114-119: expect `cache_reads == 100` and `system_instructions == 0`.
   - 133-153 `test_pct_of_window_math`: aggregate gets `"lastContextTokens": 20_000, "lastContextWindow": 200_000` → `pctOfWindow == 10.0`, `contextTokens == 20_000`, `contextWindow == 200_000`; the `user_messages` entry has `pctOfTotal == 100.0` and no `pctOfWindow` key. Add: without `lastContextTokens` → `pctOfWindow is None`; with `lastContextTokens: 500_000` on a 200k window → `100.0`; with `lastContextTokens: 150_000`, `lastContextWindow: 200_000` and `maxTokens: 1_000_000` → `75.0` (the stored window wins).
   - 414-421: rename to `..._system_instructions_holds_only_writes`; expect `system_instructions == 100`, `cache_reads == 900`; the sum assertion at 419 stays.
   - 445-450 legacy file test: also assert `pctOfWindow is None`, `contextTokens is None` and `contextWindow is None`.
   - New `test_cache_reads_cost_weighted_at_cache_rate`: `TurnUsage(input_tokens=100, output_tokens=100, cache_read_tokens=1000, cost_usd=1.0)` with `PromptSegments(user_prompt="u" * 400)` → `user_messages`, `cache_reads` and `thinking_and_output` each cost `pytest.approx(1 / 3)`; the category costs sum to 1.0.
   - New `test_issue_2234_two_turn_incident(tmp_path)`: two `record_turn` calls, each `TurnUsage(input_tokens=40, output_tokens=500, cache_read_tokens=958_000, cache_creation_tokens=30_000, cost_usd=0.565, context_tokens=150_000)`, model `claude-sonnet-4-5`, `duration_ms=1`. Expect `turns == 2`, `totalInputTokens == 1_976_080`, `pctOfWindow == 75.0`, `contextTokens == 150_000`, `cache_reads` tokens `1_916_000`, `system_instructions` tokens `60_000`, `totalCostUsd == pytest.approx(1.13)`, category `costUsd` sum `pytest.approx(1.13, abs=1e-4)`, and `json.loads(usage_file_path(tmp_path).read_text())["lastContextTokens"] == 150_000`. A measured turn on `claude-opus-5-5` with `context_tokens=150_000` in a fresh directory gives `pctOfWindow == 15.0` and `contextWindow == 1_000_000`. Back in the incident directory, a third `record_turn` with `context_tokens` left at 0 and `model="claude-opus-5-5"` (unsuffixed; 1M in the catalog) gives `maxTokens == 1_000_000` but keeps `contextTokens == 150_000`, `contextWindow == 200_000` and `pctOfWindow == 75.0`.
   - 156-159 `test_context_window_for_model`: keep the three assertions; add `"claude-opus-5-5"` → 1_000_000 and `"claude-sonnet-5-5"` → 1_000_000 (catalog), `"claude-haiku-4-5-20251001"` → 200_000 (catalog), `"no-such-model"` → 200_000.
   - New `test_context_tokens_of`: with tiny local classes named `AssistantMessage` and `ResultMessage`: main-thread assistant with `usage={"input_tokens": 5, "cache_read_input_tokens": 100, "cache_creation_input_tokens": 20}` → 125; same with `parent_tool_use_id="t1"` → 0; `usage=None` → 0; a `ResultMessage` with usage → 0; a `MagicMock()` → 0; `usage={"input_tokens": "unavailable"}` → 0; `usage={"input_tokens": float("inf")}` → 0; `usage={"input_tokens": [1]}` → 0.
   Traps:
   - `_read_aggregate` (330-349) runs on a file the build job wrote and only suppresses `JSONDecodeError`/`OSError`. Do not add `int()` calls on file values there; do the `lastContextTokens` type check in `render_breakdown` with `isinstance`, so a bad value renders `null` and cannot raise.
   - `MagicMock` messages answer every attribute, and `int(MagicMock())` is 1. `context_tokens_of` must use the `type(msg).__name__` and `isinstance(..., dict)` checks exactly as written.
   - Grep `tests/` and `apps/` for `pctOfWindow` and `system_instructions` after the change; only this module, its test and the panel (step 3) may match. `as_dict` has one caller (`render_breakdown`).
   - `render_breakdown({})` must still work (asserted at the end of the #2233 test, about line 475).
   - The module is stdlib-only by design (plus `routing_policy`). Add no import; the catalog is read with `json` and `Path`, not through `core.budget_enforcement`.
   - `context_window_for_model` has no caller outside this module and its test (checked by grep); `record_turn` calls it only when `max_tokens` is not passed. The catalog read must never raise.
   - Tests elsewhere that pin `maxTokens == 200_000` use `claude-sonnet-4-5`, which is not in the catalog; if one uses a catalogued model, update its expectation and say so under Deviations.
   - Do not touch `_fold_worker`, `_stamp_fallback`, `read_breakdown` or the `emit_usage` call.

2. `apps/backend/agents/session.py`, `coder.py`, `parallel_integration.py`: carry `context_tokens` from the session to `record_turn` → verify by the step 1 command plus `PYTHONPATH=. .venv/bin/pytest ../../tests/test_worker_duration_ms.py ../../tests/test_marker_nonce.py -q`
   Deps: 1
   Changes:
   - `session.py` 46-48: add `from .token_attribution import context_tokens_of` to the relative imports. At 505-509 add `_context_tokens = 0`. In the message loop, directly after `msg_type = type(msg).__name__` (512) and before the `AssistantMessage` branch (521): `_context_tokens = context_tokens_of(msg) or _context_tokens`. In `usage_payload` (725-732) add `"context_tokens": _context_tokens`. Add the key to the docstring list at 467-473.
   - `coder.py` 1181-1193 and `parallel_integration.py` 717-729: add `"context_tokens": usage_payload.get("context_tokens", 0)` (`_usage_payload` in the parallel file) to the dict passed to `TurnUsage.from_sdk_usage`.
   - `tests/test_token_attribution.py`: new async `test_session_payload_carries_last_main_thread_context(tmp_path, monkeypatch)` that drives the real loop (pattern: `tests/test_marker_nonce.py:354-367`, which calls `session.run_agent_session(_Client(), "m", tmp_path)` with a tiny fake client). `_Client.query` is an async no-op. `monkeypatch.setattr(session, "safe_receive_messages", fake)` where `fake(client, *, caller)` is an async generator yielding, in order, local fake classes named `AssistantMessage` (fields `content=[]`, `parent_tool_use_id`, `usage`) and `ResultMessage` (fields `usage`, `total_cost_usd`, `session_id`): main-thread assistant with context 1,000; main-thread assistant with context 150,000; a subagent assistant (`parent_tool_use_id="t1"`) with context 9,000; a main-thread assistant with `usage=None`; a main-thread assistant with `usage={"input_tokens": "unavailable"}`; a result with `usage={"input_tokens": 40, "output_tokens": 5, "cache_read_input_tokens": 958_000, "cache_creation_input_tokens": 30_000}`. Assert the returned status is not `"error"`, `error_info["usage"]["context_tokens"] == 150_000` and that `cache_read_tokens == 958_000` is unchanged.
   - Same file: new `test_producers_pass_context_tokens`: read `agents/coder.py` and `agents/parallel_integration.py` with `Path.read_text` (approach of `tests/test_worker_duration_ms.py:133-155`) and assert `.get("context_tokens", 0)` is in both. These two call sites sit deep in long functions; a source check is the existing house test for them.
   Traps:
   - The `AssistantMessage` branch at 521 is `if ... elif` chained to the `ResultMessage` branch at 678. Add the new line as its own statement above the `if`, not as a new branch, or the chain breaks.
   - `token_attribution` imports nothing from `agents`, so the new import cannot cycle. Check with `PYTHONPATH=. .venv/bin/python -c "import agents.session"`.
   - `charge_tokens(spec_dir, usage_payload)` reads the same payload; an extra key must not change it (it reads named token keys only; confirm by reading it before editing).
   - The session test must fail if the accumulator keeps the first value or counts the subagent; check by temporarily breaking the line once.
   - If `run_agent_session` needs more from the fake client or `tmp_path` than the pattern test gives it, add the smallest stub; do not mock `run_agent_session` itself.
   - Do not edit `qa/reviewer.py` or `qa/fixer.py` (decided: out of scope).
   - Other teams edit `coder.py` and `session.py` in this wave: change only the lines named, and rebase on `origin/dev` before pushing.

3. `apps/frontend-web/src/components/task-detail/TokenUsagePanel.tsx`, new `TokenUsagePanel.test.tsx`, and `tokenUsage` in the three `tasks.json` locale files → verify by `npm -w apps/frontend-web run test -- src/components/task-detail/TokenUsagePanel.test.tsx && npm -w apps/frontend-web run typecheck && npm -w apps/frontend-web run lint` from the worktree root
   Deps: none (the API shape is fixed by this plan)
   Changes:
   - Header comment 4-8 and types 19-38: `TokenCategory` drops `pctOfWindow`; `TokenUsageData.pctOfWindow` becomes optional `number | null`; add `contextTokens?: number | null` and `contextWindow?: number | null`.
   - 108-110: replace the local calculation with `const windowPct = data.pctOfWindow == null || data.contextTokens == null ? null : Math.min(100, Math.round(data.pctOfWindow));`. Both fields are required: a backend from before this change sends a numeric cumulative `pctOfWindow` and no `contextTokens`, and that must not be shown as measured context.. No new export from this file (`react-refresh/only-export-components` is on, `eslint.config.js:65`).
   - 115-128 summary row: show `formatTokens(data.totalTokens)` and the cost only. Below it, when `windowPct !== null`, one line with `data-testid="context-line"` and text `t('tasks:tokenUsage.context', { used: formatTokens(data.contextTokens), max: formatTokens(data.contextWindow ?? data.maxTokens), pct: windowPct })`.
   - 131-143 bar: render only when `windowPct !== null`, with `data-testid="context-bar"` on the outer div; thresholds unchanged.
   - Locale files, `tokenUsage` block (`en` 251-255, `fr` 246-250, `pt-BR` 241-245), new key `context`: en `Context: {{used}} / {{max}} ({{pct}}%)`, fr `Contexte : {{used}} / {{max}} ({{pct}} %)`, pt-BR `Contexto: {{used}} / {{max}} ({{pct}}%)`.
   - `TokenUsagePanel.test.tsx`, rendering the component (pattern: `NeedsInputBanner.test.tsx` in the same folder: `/** @vitest-environment jsdom */`, `@testing-library/react`, `vi.mock('react-i18next', ...)` with a `t` that fills `{{name}}` from `en/tasks.json`; note the panel's keys are `tasks:tokenUsage.<key>`). Mock `../../lib/api-client` so `get` resolves `{ success: true, data }`. Cases:
     - measured: `totalTokens: 1_977_080, maxTokens: 200_000, contextTokens: 150_000, contextWindow: 200_000, pctOfWindow: 75, totalCostUsd: 1.13`, categories including `cache_reads` → `context-line` has text `Context: 150.0k / 200.0k (75%)`, `context-bar` exists and its inner div has `style.width === '75%'`, the label `Cache reads (context re-read)` is shown, and `988` and `100%` appear nowhere in the container text.
     - unknown: same data with `pctOfWindow: null, contextTokens: null` → no `context-line`, no `context-bar`; total `1.98M` and the cost are still shown.
     - legacy backend: `pctOfWindow: 988.05` with no `contextTokens` and no `contextWindow` keys → no `context-line`, no `context-bar`.
   Traps:
   - Frontend tools: the repo needs Node 24 (`.nvmrc`); the default shell has Node 22 and the main clone's `node_modules` has no vitest. In the worktree run `npm ci` at the repo root under Node 24 (for example `nix shell nixpkgs#nodejs_24 -c npm ci`), as CI does (`.github/workflows/ci.yml:845-857`). Never run npm in the main clone, and commit no `node_modules`. If Node 24 cannot be had locally, say so in `## Evidence` and take the result from the CI job `frontend (vitest)`.
   - The commit hook (`.husky/pre-commit`) only runs frontend checks for `apps/frontend/`, not `apps/frontend-web/`, and runs no pytest. The commands in this plan are the check; the hook passing proves nothing for this step.
   - Compare with `== null` / `!== null`, never truthiness. Inside the `windowPct !== null` branch TypeScript does not know `contextTokens` is set; read it into a `const` and narrow on that, without a non-null assertion or cast.
   - `npm run lint` has a warning cap (`--max-warnings 2039`); add no warning.
   - The category list (156-179) already renders whatever the API sends; leave it.

4. `docs/docs/concepts/observability-panels.md` section 1 (lines 17-18): header line is total tokens and cost; a context line shows the latest model call's input against the window and is hidden when unknown; add **Cache reads (context re-read)** to the category list; "share of the window" becomes "share of the total" → verify by `grep -n "Cache reads" docs/docs/concepts/observability-panels.md`
   Deps: 1, 3
   Traps: keep the example plausible (no `3.19M / 200.0k (100%)`); change nothing outside section 1.

5. Whole-change check: step 1, 2 and 3 commands again, then `apps/backend/.venv/bin/ruff check apps/backend/agents tests/test_token_attribution.py` and `ruff format --check` on the same paths; commit (never skip the hook; it runs ruff on staged Python but no pytest and no `apps/frontend-web` checks, so the commands above are the evidence); `git fetch origin dev && git rebase origin/dev`; push; open the PR against `dev` linking intent, spec and plan → verify by `gh pr checks --watch --interval 60` (the jobs `frontend (vitest)` and the backend pytest job must be green)
   Deps: 1, 2, 3, 4
   Traps: a failure shared by every PR in the wave (for example a base-image CVE) means stop and report blocked. Never merge the PR. `git status` must not show the `.venv` symlink or `node_modules` staged.

## Post-merge

1. None required. After the next deploy the owner may open a new task's Observability tab and confirm the context line is at or below 100% and "Cache reads" is listed. Records written before the deploy show no context line.

## Tests

- `cd apps/backend && PYTHONPATH=. .venv/bin/pytest ../../tests/test_token_attribution.py ../../tests/test_worker_duration_ms.py ../../tests/test_model_fallback_visible.py ../../tests/test_qa_evidence.py -q` → all pass.
- From the worktree root, Node 24: `npm -w apps/frontend-web run test -- src/components/task-detail/TokenUsagePanel.test.tsx && npm -w apps/frontend-web run typecheck` → pass.
- Red before the fix: on the current code `test_issue_2234_two_turn_incident` fails with `TypeError` (`TurnUsage` has no `context_tokens`); the same two turns without that argument render `pctOfWindow` 988.04 and no `cache_reads` category (replayed by the plan reviewer).

## Rollback

Revert the PR. Nothing needs migrating, but files written while the change was live look different under the old code: it ignores `lastContextTokens` / `lastContextWindow`, and it renders only the categories it knows, so `cache_reads` is not shown and the listed categories add up to less than `totalTokens` (in the incident shape: about 61k listed of 1.98M). The totals, `cacheReadTokens` and the cost stay correct, and `pctOfWindow` goes back to the cumulative figure.

## Draft review

Codex plan review, `codex exec --sandbox read-only`, 2026-12-05, round 1: NOT READY, 5 findings. All five were accepted and fixed in this plan before approval.

1. CONFIRMED, blocker: a retained `lastContextTokens` would be divided by a later turn's `maxTokens` (75% became 15% after an unmeasured 1M-window turn). Fixed: `lastContextWindow` is stored with the count and used for the percent; tests added (D1, step 1).
2. CONFIRMED, blocker: the session check was a source-string test and could pass with a wrong accumulator. Fixed: step 2 drives the real `run_agent_session` loop with two main-thread messages, a subagent message and a result.
3. CONFIRMED, blocker: the UI test covered rounding only. Fixed: step 3 renders the panel for a measured and a `null` response; the exported helper is gone.
4. Reviewer marked my claim REFUTED: the main clone's `node_modules` has no vitest and the shell has Node 22, and the commit hook runs no pytest and no `apps/frontend-web` checks. Fixed: step 3 and 5 use `npm ci` under Node 24 as CI does and no longer lean on the hook.
5. CONFIRMED: rollback hides the `cache_reads` category under the old renderer. Fixed: stated in Rollback.

Round 2 (final; the wave allows two rounds): NOT READY, 3 new findings. All three were accepted and fixed in this plan. These fixes were not reviewed again; the diff review is the next check.

1. CONFIRMED, blocker: the stored window was the inferred one, 200k for `claude-opus-5-5` (really 1M). Fixed: D1b, the window comes from `core/model-catalog.json` first; tests for unsuffixed catalogued models.
2. CONFIRMED, high: `int()` on a malformed per-call usage value could raise inside the session loop and end a healthy session as an error. Fixed: `context_tokens_of` returns 0 on unusable values; unit cases and a session-loop case added.
3. CONFIRMED, medium: a backend from before this change sends a numeric `pctOfWindow` without `contextTokens`; the panel would have shown `Context: 0 / 200.0k (100%)`. Fixed: the panel requires both fields; legacy fixture test added.

Round 1, also taken from its checked claims: the regression fixture passes `duration_ms`, and the "red" note now says how the test fails before the fix. UNVERIFIED by the reviewer: live per-call usage from the SDK version the repo requires (it used the installed 0.2.82), and the new tests' results (not yet written).

## Deviations

- Step 1: the catalog is cached with `functools.cache` on a small loader (`_catalog_models`) in place of a module global. The commit hook's strict ratchet rejects a new `global` statement (`PLW0603`, 5 -> 6 violations on the file). `functools` is stdlib, so the module stays stdlib-only; behaviour is as planned (read once, unreadable reads as empty, never raises).
- Step 1: the loader also suppresses `AttributeError`, for a catalog file whose top level is not an object (the plan's "wrong shape").
- Step 1: three extra assertions beyond the plan's list: a non-int or `bool` `lastContextTokens` renders `pctOfWindow` `null`; a count without a stored window uses `maxTokens`; a negative per-call usage value reads as 0.
- Step 1 follow-on: the autonomy-matrix generator records the line of a dynamic import in `agents/token_attribution.py` (675 -> 778), so `docs/docs/compliance/autonomy-matrix.md` and `docs/static/compliance/autonomy-matrix.json` are regenerated (CI check `autonomy matrix matches the policy`).

## Evidence

Local run, 2026-12-05, team worktree, after step 4 (commit 772c45a0), all exit 0:

- `cd apps/backend && PYTHONPATH=. .venv/bin/pytest ../../tests/test_token_attribution.py ../../tests/test_worker_duration_ms.py ../../tests/test_marker_nonce.py ../../tests/test_model_fallback_visible.py ../../tests/test_qa_evidence.py -q` → 100 passed.
- Nine other test files that read token usage (`test_build_report`, `test_terminal_completion_characterization`, `test_task_control_plane`, `test_openai_compatible_providers`, `test_cli_build_push_on_exit`, `test_live_usage_marker`, `test_tasks_usage_route`, `test_usage_snapshot`, `test_workspace_fetch`) → 149 passed (run after step 1).
- Step 2 trap: with the accumulator changed to keep the first value, `test_session_payload_carries_last_main_thread_context` fails (`1000 == 150000`); restored.
- `PYTHONPATH=. .venv/bin/python -c "import agents.session"` → no import cycle.
- `ruff check` and `ruff format --check` on `apps/backend/agents tests/test_token_attribution.py` → clean.
- `scripts/cq_ratchet.py --base origin/dev` for ruff and for mypy, as CI runs them → 4 files, 0 regressed, both.
- Node 24 (`nix shell nixpkgs#nodejs_24`, `npm ci` in the worktree): `npm -w apps/frontend-web run test -- src/components/task-detail/TokenUsagePanel.test.tsx` → 3 passed; `npm -w apps/frontend-web run typecheck` → clean; `npm -w apps/frontend-web run lint` → 0 errors, 2004 warnings (cap 2039); the panel file has the same 3 warnings as before the change.

Not run locally: the full backend and frontend suites (left to CI).

## Review triage
