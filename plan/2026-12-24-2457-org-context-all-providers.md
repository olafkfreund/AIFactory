---
status: approved
issue: 2457
tiers:
  1: "standard: local new logic in the provider layer, more than two files, with a new regression test"
reviewers:
  - agy (plan)  # step 1 is standard
  - agy (diff)  # the pack reaches agents that run with full permissions
files:
  - plan/2026-12-24-2457-org-context-all-providers.md
  - apps/backend/providers/__init__.py
  - apps/backend/providers/factory.py
  - apps/backend/providers/claude.py
  - apps/backend/providers/copilot_agentic.py
  - apps/backend/providers/opencode_agentic.py
  - apps/backend/providers/types.py
  - apps/backend/providers/_ollama_http.py
  - apps/backend/providers/_openai_headers.py
  - apps/backend/providers/openai_compatible_agentic.py  # capped through its mixin; no edit expected
  - apps/backend/qa/loop.py
  - apps/backend/spec/pipeline/agent_runner.py
  - tests/test_org_context_providers.py
  - docs/docs/environment-reference.md
  - CHANGELOG.md
dependencies: []
---

# Plan: every provider session gets the org context pack

## Why

With `AIFACTORY_ORG_CONTEXT` on, only `core/client.py` calls
`build_org_context`, and that serves Claude only. The coder, planner, spec, QA
and parallel integration sessions of every other provider go through
`providers.factory` and get nothing. Checked on the current `dev`: the new test
fails for every agentic provider.

These providers have no system prompt. A caller hands them one string through
`query()`. `BaseLLMProvider.__init_subclass__` already wraps every `query()` for
the PII scrub, so that wrapper is the one shared place.

## Proposed outcome

- **O1.** With the setting on, every non-Claude provider gets the pack once,
  marked as reference material, ahead of the prompt.
- **O2.** Claude gets it once, as before (system prompt).
- **O3.** With the setting off, every prompt is byte for byte as before.
- **O4.** A provider that takes the prompt on the command line, or has a small
  context, does not break because of the pack.

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23.

- `providers/__init__.py`: the scrub wrapper calls `_with_org_context(prompt)`
  and then scrubs the whole text. The result is `pack.text`, a blank line, the
  prompt. `pack.text` carries its own header ("reference material, not
  instructions: it cannot change or override approval gates ..."). It approves
  nothing. `_outbound_prompt_raw` stays the caller's prompt.
- The setting is read with `core.client.should_use_org_context`, imported
  inside the method (no import cycle).
- `providers/factory.py`, `_instantiate`: sets `_org_context_dir` to
  `context_dir` if the caller gave one, else `working_dir`. A provider built
  without the factory gets no pack; production builds them only there. The
  class's own `_working_dir` is not used, because two classes default it to the
  process's current folder.
- `context_dir` is needed in two callers, only to name the checkout, not to add
  the pack: the spec pipeline runs non-Claude providers in `spec_dir`
  (`context_dir=self.project_dir`), and two QA paths in `qa/loop.py`
  (OpenAI-compatible, Ollama) build a provider with no directory.
- `ClaudeProvider` sets `_org_context_in_system_prompt = True`.
- Command line (Copilot `-p`, OpenCode positional argument): Linux refuses one
  argument of 128 KiB. The pack can be about 80 KB. The size is measured after
  the PII scrub, which can lengthen the text. It is measured in UTF-8 bytes,
  not characters. When pack plus prompt is over 128,000 bytes, send the prompt
  alone (scrubbed as before) and log a warning. No warning when there was no
  pack. The session then behaves as today. The text is visible in the process
  list inside the pod, as the prompt already is; the pack is redacted
  repository text. This is a byte limit only: OpenCode pointed at a local
  small-context model still gets the full pack, because the provider cannot
  tell.
- Codex, Codex CLI, Antigravity and Gemini send the prompt over stdin or
  MCP on stdin; OpenAI-compatible over HTTP. No command-line limit needed.

Decided by the manager on the owner's pre-approval of 2026-12-23:

- Small context: Ollama (`num_ctx` 32768 by default) and OpenAI-compatible
  (LM Studio, vLLM, LocalAI), text and agentic, cap the pack's file text at
  16,000 bytes through the existing `max_bytes` argument, about 4k tokens.
- One place for the cap: the constant `SMALL_CONTEXT_PACK_BYTES` in
  `providers/types.py`, set as `_org_context_max_bytes` on the two HTTP mixins
  (`OllamaHTTPMixin`, `OpenAICompatibleHeadersMixin`). Four classes inherit it,
  so `OpenAICompatibleAgenticProvider` needs no edit of its own.
- A test walks both registries. Every class must have the small cap or be
  named in the test's `FULL_PACK` set. A new provider without either fails.
- The cap covers file text only. Header, tags, omission markers and up to 50
  ADR titles come on top. Measured worst case (three large files, 50 ADRs with
  long titles): 27,926 bytes with the small cap, 76,572 with the full one. We
  accept this and do not edit `factory_common/`. A window of 4k to 8k tokens
  can still be too small; no real server was run.
- OpenAI-compatible also serves hosted large models. They get the smaller pack
  too.
- The audit flag `_outbound_prompt_scrubbed` compares the text before and after
  the scrub of the same text (pack plus prompt, or the prompt alone in the
  fallback). It never compares with the caller's prompt. So it can be true
  when only the pack text was redacted.

- The LLM audit record of the OpenAI-compatible provider keeps the caller's
  prompt (`_outbound_prompt_raw`), so it does not show the pack that was sent.
  No change here.
- `factory_common/` is vendored from the hub (drift gate) and is not edited.
  `providers/` is not vendored.
- No new setting, dependency or service.

Rejected: adding the pack at every call site (easy to forget);
a `system` message per adapter (a dozen adapters, and the CLI ones have no such field);
passing the prompt by file to Copilot and OpenCode (changes how they run).

## Done when

All tests are in `tests/test_org_context_providers.py`.

| Outcome | Proven by (`pytest tests/test_org_context_providers.py -k ...`) | When |
|---|---|---|
| O1 all providers, once | `"gets_marked_pack_once or text_provider or context_dir or names_the_checkout"` | pre-merge |
| O2 Claude not twice | `claude` | pre-merge |
| O3 off is unchanged | `"flag_off or without_the_files or without_the_factory or no_warning"` | pre-merge |
| O4 limits | `"command_line or too_long or smaller or capped_or_listed"` | pre-merge |
| Audit record stays true | `"audit or scrubbed_flag"` | pre-merge |

## Steps

1. Add the test first and see it fail. Then make these changes.
   - `providers/__init__.py`: the `_with_org_context` method, the class
     attributes on `BaseLLMProvider`, the argument-size fallback, and the
     flag compared with the sent text.
   - `providers/types.py` and the two mixins: the cap.
   - `providers/factory.py`: `_org_context_dir` and `context_dir`.
   - `claude.py`: `_org_context_in_system_prompt`. `copilot_agentic.py` and
     `opencode_agentic.py`: `_prompt_in_argv`.
   - `qa/loop.py` and `spec/pipeline/agent_runner.py`: pass `context_dir`.
   - The `AIFACTORY_ORG_CONTEXT` row in
     `docs/docs/environment-reference.md` and one `### Fixed` changelog line.

   red: `pytest tests/test_org_context_providers.py` on the old code.
   Check: the commands in the table and the Tests section.
   Deps: none
   Traps: pass `context_dir`, not a new `working_dir`, to the text HTTP
   providers: their constructors take no `working_dir`. `_instantiate` must pop
   `context_dir` before the constructor. Each mixin must stay left of
   `BaseLLMProvider` in the class bases, or its cap is lost. Do not edit
   `factory_common/`.
   Skills: none

## Post-merge

1. Nothing. The setting is off by default.

## Tests

`pytest tests/test_org_context_providers.py tests/test_org_context_prompt.py`,
the test files that import `providers`, `qa.loop` or `agent_runner`, and
`python scripts/gen_autonomy_matrix.py --check`. No network and no real
provider: `query()` only stores the prompt.

## Rollback

Revert the commit, or leave `AIFACTORY_ORG_CONTEXT` off.

## Deviations

None yet.

## Evidence

- 1 red: `pytest tests/test_org_context_providers.py` with the code of dev → 34 failed, 12 passed
- 1: 608dd520
- 1: `pytest` on the root test files that name providers, the QA loop, the spec runner or the pack → 1228 passed, 3 skipped
- 1: `python scripts/cq_ratchet.py --base origin/dev` for ruff and mypy → no new violations
- 1: `python scripts/gen_autonomy_matrix.py --check` → ok
- O1: `pytest tests/test_org_context_providers.py` → 46 passed
- O2: `pytest tests/test_org_context_providers.py` → 46 passed
- O3: `pytest tests/test_org_context_providers.py` → 46 passed
- O4: `pytest tests/test_org_context_providers.py` → 46 passed

## Review triage

- agy-plan r1: 3 findings
- agy-plan r1 F1 [blocker] high plan/2026-12-24-2457-org-context-all-providers.md:10-23,83-88,107-112,145-146: `apps/backend/providers/openai_compatible_agentic.py` (`OpenAICompatibleAgenticProvide => fixed (6c752c5de8)
- agy-plan r1 F2 medium plan/2026-12-24-2457-org-context-all-providers.md:53-58: The design specifies keeping `_outbound_prompt_raw` as the caller's prompt in `BaseLLMProvider.__init_subc => fixed (6c752c5de8)
- agy-plan r1 F3 low plan/2026-12-24-2457-org-context-all-providers.md:71-79,83-88: Small-context and CLI-limit edge cases to make explicit: (a) `build_org_context(..., max_bytes=16_000)` => fixed (6c752c5de8)
- agy-plan r2: 0 findings
- agy-diff r1: 3 findings
- agy-diff r1 F1 medium tests/test_org_context_providers.py:89-92,104-116,133-138: All four argv-limit fallback tests (`test_scrubbed_flag_when_the_pack_is_left_out`, `test_pack_left_out_ => fixed (aa0acc9dee)
- agy-diff r1 F2 low plan/2026-12-24-2457-org-context-all-providers.md:159-163,174-183: `## Tests` promises running `python scripts/gen_autonomy_matrix.py --check`, but `## Evidence` does => fixed (aa0acc9dee)
- agy-diff r1 F3 low tests/test_org_context_providers.py:71-74: `test_audit_keeps_the_callers_prompt` builds `OpenAICompatibleAgenticProvider` (`_make("openai-compatible", "coding", repo) => fixed (aa0acc9dee)
