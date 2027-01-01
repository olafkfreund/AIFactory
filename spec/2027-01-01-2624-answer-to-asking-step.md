---
status: approved
issue: 2624
intent: intent/2027-01-01-2624-answer-to-asking-step.md
---

# Spec: the answer to a question reaches the step that asked it

## Design

1. **Who asked.** A question record gets one optional field, `subtask_id`. The
   runner sets it when it takes the pause: a parallel worker for every open
   question of the run in its own spec dir (never when it fell back to the
   shared spec dir, where the asker is unknown), the serial loop for the run's
   open questions that have none. `validate_question` accepts the field as an
   optional string of 1-200 printable characters. `REQUEST_KEYS` and the
   `ask_human` tool do not accept it.
2. **All questions.** The parallel runner checkpoints once and carries every
   open question of the worker, not the first.
3. **The asking step stays open.** The pause sets the asking steps to `pending`,
   also when a session marked one completed before it asked.
4. **Delivery from the record.** At run start, before any agent session, the
   runner reads the answered and rejected records of `spec_dir/questions` (a
   fresh copy of the source spec) into `{subtask_id: prompt block}` plus the set
   of their question ids. Every prompt for that step, serial or parallel, gets
   the block: "earlier you asked ... the answer is ...". Reading does not
   consume anything, so a crash, a restart or a retry gives the same block again
   until the step completes. A completed step is not prompted again.
5. **Inbox.** Messages whose `qid` is in that set are marked read as today but
   not put into the prompt, and they no longer stop a parallel wave. All other
   messages are unchanged.
6. **Unknown asker.** No `subtask_id`, an id that is not in the plan, or an
   unreadable record: the inbox message is delivered as today.
7. A timeout suggestion that was retired for an ended run
   (`channel=timeout`, `delivery=launched`, no `_launch_answer_id`) is not shown
   and stays suppressed (#2631).

The web server needs no change: it keeps unknown record fields when it writes an
answer, and it validates only `QUESTION_FIELDS` plus the shared optional field.

## Alternatives rejected

- **Hold other steps' messages unread in the inbox.** The server marks launched
  answers read at the next pause (`_retire_launched_answers`), so a held answer
  would be lost. In a packed job the source inbox is not reachable, so the
  consume state dies with the pod.
- **Put all answers into every prompt.** Gives a step another step's permission
  ("approve") as if it were its own.
- **Let the agent pass the step id.** The agent can be wrong; the runner knows.
- **Pass the step id through `create_client` to the tool.** More plumbing and it
  does not cover the request-file coders.
- **Read the records at each prompt.** A coder can write its spec dir; reading
  before the first session keeps one step from forging a later step's approval.

## Risks

- A Job image newer than the web server (rollback only) sends a field the server
  rejects, and the pause is not confirmed. Both ship in one release.
- A step that is redone later in the same run (failed wave, serial redo) sees
  the same block again. Intended.
- Answers given during a run are not seen until the next run. A run pauses
  right after a question, so there are none.
- Limit: a question asked when the worker fell back to the shared spec dir still
  goes to the first session only.

## Verification

- O1: a test with two workers that ask at the same time, answers recorded in
  both orders, then the resumed wave: each prompt holds its own answer only.
- O2: the same resumed run twice (the first worker session fails), and a new
  run from a fresh copy of the spec dir: the block is there again.
- O3: after the resume no prompt holds the other step's answer, also not through
  the inbox block of a serial session.
- O4: a worker that records two questions leaves both in the canonical spec dir.
