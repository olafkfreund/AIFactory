---
status: approved
issue: 3906
intent: intent/2026-12-30-3906-ask-human-other-coders.md
---

# Spec: ask_human for coders other than Claude (Factory#3906)

## Design

Every agentic coder can write a file in its working directory. So a non-Claude
coder asks by writing a request file, and the runner records the question.

1. The coder writes `<spec dir>/ask_human.json` with `question` and optionally
   `choices`, `needs_approval`, `context`, `default`, `timeout_minutes`, then
   ends its turn. The prompt says so, with the same triggers as `ASK_HUMAN_RULE`.
2. After the session, the runner reads the file, deletes it, and calls the
   existing `write_question` (`apps/backend/agents/questions.py:201`). That
   function validates the fields and charges the budgets.
3. From there the existing path runs unchanged: branch checkpoint, pause,
   listing, answer, inbox, resume.

Rules for the file, because the agent writes it:

- It must be a regular file (no symlink, no FIFO), at most 32 KiB, a JSON object.
  The runner checks the file it has open, not the path, and reads no more than
  the limit.
- `question` is required. Only the six keys above are accepted. A missing
  `question` or any other key refuses the whole request.
- The runner sets `id`, `status`, `run_id`, `asked_at` and `asked_by_model`.
- A leftover file is deleted before each session. If it cannot be deleted, the
  file is not offered and not read for that session.

A refused request (bad file or no budget): in the serial path the next prompt
says why; a parallel worker's session counts as failed, so the serial path
redoes the subtask.

The request is offered only when the spec dir is inside the coder's working
directory. A session that is not offered it neither deletes nor reads the file.
So a parallel worker that fell back to the shared spec dir cannot ask (as today),
and two workers never share one file.

The parallel prompt limits a worker to its subtask's files, so it also names
the request file as the one exception.

The approval rule needs no change: the web server decides who may answer from
the request's identity, not from the provider
(`apps/web-server/server/routes/questions.py:69` and `:204-216`).

## Alternatives rejected

- Register an MCP `ask_human` tool per provider: each runtime has its own
  mechanism, and Ollama and OpenAI-compatible have their own tool loops. That is
  several implementations of one question.
- Parse the coder's reply text: a quoted example would trigger a pause.
- Let the coder write `questions/q-*.json` itself: it would choose the id, run
  id and model name, and skip the budgets.

## Risks

- A weak model may ignore the rule. That is today's behaviour.
- The coder may keep working after writing the file. The pause happens after the
  turn and the checkpoint keeps all its work.
- The runner reads a file the agent wrote. The file rules above limit it.

## Verification

- O1: a runner test where a Codex session writes the file returns `needs_input`.
- O2: a parallel test where a Codex worker writes the file yields the question.
  O1 and O2 tests use the real prompt builders.
- O3: unit tests refuse a missing `question`, extra keys (`status`, `answer`, `asked_by_model`), a
  symlink and an oversized file; the existing approval tests in
  `apps/web-server/tests/test_questions_api.py` still pass.
- O4: unit tests for the run limit, the task limit and the shared budget of a
  parallel worker.
