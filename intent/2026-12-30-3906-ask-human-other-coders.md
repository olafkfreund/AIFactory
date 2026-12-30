---
status: approved
issue: 3906
author: olafkfreund
---

# Intent: ask_human for coders other than Claude (Factory#3906)

## Problem

A Claude coder can stop mid-build and ask the user (AIFactory#2262, #2455).
A coder on any other provider (Codex, Antigravity/Gemini, Copilot, OpenCode,
Ollama, OpenAI-compatible, GitHub Models) cannot. It guesses or fails.

Today's code:

- `apps/backend/agents/coder.py:879` removes the ask rule from the solo prompt
  for a non-Claude provider, and `:1088` turns it off for subtask prompts.
- `apps/backend/agents/parallel_integration.py:637` does the same for workers.
- The tool is only registered on the Claude SDK client
  (`apps/backend/core/client.py:998`).

## Proposed outcome

- **O1.** A non-Claude coder that asks a question ends its turn, and the task
  pauses in `needs_input` with that question (solo and subtask sessions).
- **O2.** The same holds for a non-Claude parallel worker that has its own spec
  directory. A worker that fell back to the shared one cannot ask, as today.
- **O3.** Through the answer API, an approval question from any provider is
  answered only by a signed-in person. The coder's request file cannot set a
  status, an answer or who asked.
- **O4.** The question budgets (3 per run, 10 per task) hold for every provider.

## Affected users and systems

AIFactory build runner (`apps/backend/agents`). Users who run builds on a
non-Claude model. No web-server, portal or database change.

## Constraints

- Answering, delivery, resume and the approval rule are already built and do not
  change.
- Claude behaviour does not change.
- No new dependency and no per-provider configuration.

## Open questions

None. Answer buttons in CFactory and the live journeys are other work.
