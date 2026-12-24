---
status: approved
issue: 2464
tiers:
  1: "light — two conditions in one file, with tests in an existing test file"
reviewers:
  - agy (diff)
files:
  - plan/2026-12-24-2464-pack-once-per-session.md
  - apps/backend/providers/__init__.py
  - tests/test_org_context_providers.py
  - CHANGELOG.md
dependencies: []
---

# Plan: the org context pack once for each Codex session (#2464)

Decided by the manager on the owner's pre-approval of 2026-12-23.

## Why

`BaseLLMProvider` puts the org context pack in front of every `query()` (#2457).
The Codex provider keeps one session open, so a second message carries the pack
again. And a pack with a NUL byte cannot be a command-line argument, so Copilot
and OpenCode would not start.

## Proposed outcome

- **O1.** A Codex session gets the pack with its first prompt only.
- **O2.** A pack with a NUL byte is left out of a command-line prompt, with a
  warning.

## Design

O1: `_with_org_context` returns the prompt unchanged while `_thread_id` is set.
Codex sets it with the first answer and clears it when the session ends. If the
first answer fails, no thread is set and the next prompt carries the pack again,
which is right. O2: the check that leaves out a pack that is too long also
leaves out one with a NUL byte. Rejected: removing NUL bytes from the pack; that
would change the shared builder.

Risk: a very long Codex session can drop its first message; the pack goes with it.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 once for each session | `test_codex_gets_the_pack_once_per_session` | pre-merge |
| O2 NUL byte left out | `test_pack_with_a_nul_byte_is_left_out` | pre-merge |

## Steps

1. `apps/backend/providers/__init__.py`: both conditions, and `_thread_id = None`
   on the base class; `tests/test_org_context_providers.py`: the two tests;
   `CHANGELOG.md`: one line.
   → verify by `pytest tests/test_org_context_providers.py`
   Deps: none
   Traps: at most six returns in a function; the check runs after the scrub.
   Skills: none

## Post-merge

1. Nothing. The setting is off by default.

## Tests

`pytest tests/test_org_context_providers.py` and the provider tests.

## Rollback

Revert the commit.

## Deviations

None yet.

## Evidence

- 1 red: `pytest tests/test_org_context_providers.py` with the code of dev → 3 failed, 46 passed
- 1: c8e7b4a7
- 1: `pytest` on the provider tests → 1128 passed, 3 skipped
- O1: `pytest tests/test_org_context_providers.py` → 49 passed
- O2: `pytest tests/test_org_context_providers.py` → 49 passed

## Review triage

- agy-diff r1: 2 findings
- agy-diff r1 F1 low [codex_agentic.py:421-423] vs [codex_agentic.py:431], [codex_agentic.py:459-475]: `CodexAgenticProvider._run_codex_mcp` stores `self._thread_id` from `structuredConte => rejected: the order in codex_agentic.py is older; a Codex thread id means the server holds the prompt
- agy-diff r1 F2 low [test_org_context_providers.py:140-146]: `test_codex_gets_the_pack_once_per_session` toggles `provider._thread_id` directly rather than exercising `CodexAgenticProvid => rejected: mypy checks the attribute name on both classes
