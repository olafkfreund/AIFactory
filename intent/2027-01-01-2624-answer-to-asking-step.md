---
status: approved
issue: 2624
author: olafkfreund
---

# Intent: the answer to a question reaches the step that asked it

## Problem

Two parallel workers of one wave each ask a question and the build pauses. The
question record does not say which step asked. On resume every answer is in one
inbox, and `coder.py` drains it into the first serial session's prompt. The
other step runs without its answer and can ask again or guess.

Found on the same path: only one question per worker is kept. A second question
from the same worker is deleted with the worker's worktree, although it was
charged against the budget.

## Proposed outcome

- **O1.** Each resumed step's prompt holds the answers to its own questions, in
  a parallel worker's prompt too, and no other step's answers.
- **O2.** No answer is lost: not when answers arrive in either order, not when a
  job restarts between the answer and its use, and not when a step is retried.
- **O3.** An answer is never given to another step as a new message.
- **O4.** Every question a worker asks is kept, not only the first.

## Affected users and systems

AIFactory runner (serial, parallel, packed Kubernetes job). The web server
imports the same question validator. Portal and API behaviour do not change.

## Constraints

- The runner, not the agent, decides which step asked.
- The approval rule and the answer API do not change.
- A question with no known step (planning, solo, old records) behaves as today.

## Open questions

None.
