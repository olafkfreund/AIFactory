---
status: approved
issue: 2624
spec: spec/2027-01-01-2624-answer-to-asking-step.md
tiers:
  1: "heavy — security and concurrency: a new field on the validated question record"
  2: "heavy — concurrency: parallel pause, question transfer and plan state"
  3: "heavy — concurrency: delivery across restart, retry and parallel prompts"
  4: "light — one changelog entry"
reviewers:
  - codex (diff)   # a provider other than the implementer
files:
  - intent/2027-01-01-2624-answer-to-asking-step.md
  - spec/2027-01-01-2624-answer-to-asking-step.md
  - plan/2027-01-01-2624-answer-to-asking-step.md
  - apps/backend/agents/questions.py
  - apps/backend/agents/coder.py
  - apps/backend/agents/parallel_integration.py
  - apps/backend/agents/inbox.py
  - tests/test_questions_store.py
  - tests/test_ask_human_pause.py
  - tests/test_ask_human_tool.py
  - tests/test_inbox_messaging.py
  - CHANGELOG.md
dependencies: []
---

# Plan: the answer to a question reaches the step that asked it (AIFactory#2624)

Decisions (from the spec):

- A question record gets an optional `subtask_id` (1-200 printable characters),
  set only by the runner. Not in `REQUEST_KEYS`, not a tool argument.
- A parallel worker stamps and keeps every open question of its run. It does not
  stamp when it fell back to the shared spec dir.
- The pause sets the asking steps to `pending`.
- At run start, before any session, answered and rejected records become
  `{subtask_id: block}` and a set of routed qids. Every prompt for the step gets
  the block. Nothing is consumed.
- Inbox messages with a routed qid are marked read, left out of the prompt and
  do not stop a wave.
- No `subtask_id`, unknown step or unreadable record: delivered as today.
- A retired timeout suggestion (`channel=timeout`, `delivery=launched`, no
  `_launch_answer_id`) is suppressed and not shown.
- No web-server change.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 each resumed step gets its own answers only | step 3 two-worker test, both answer orders | pre-merge |
| O2 no answer is lost on restart or retry | step 3 rerun test | pre-merge |
| O3 no answer reaches another step as new | step 3 inbox tests | pre-merge |
| O4 every question of a worker is kept | step 2 test | pre-merge |

## Steps

1. `apps/backend/agents/questions.py` (`QUESTION_FIELDS` line 41,
   `validate_question` lines 188-210): accept exactly `QUESTION_FIELDS`, with or
   without `subtask_id`; check the value. Add `stamp_question(spec_dir, qid,
   subtask_id)` on `update_question` (`expected_status="open"`), not replacing
   an existing value. Tests in `tests/test_questions_store.py`: accepted, bad
   values refused, a request file with `subtask_id` refused, `create_question`
   copies it.
   → verify by `pytest tests/test_questions_store.py apps/web-server/tests/test_questions_api.py`
   Deps: none
   Traps: `question_answers.read_record` builds `core` from `QUESTION_FIELDS`;
   keep it working for records with and without the field.
   Skills: none

2. `apps/backend/agents/parallel_integration.py` (`_checkpoint_worker_question`
   lines 474-505, its use 854-862, `merge_subtask` 942-946) and
   `apps/backend/agents/coder.py` (`_write_question_pause` lines 243-257, the
   serial pause at 1341-1342):
   - Return all open questions of the run; `detail["questions"]`; one checkpoint.
   - When `child_spec_dir != spec_dir`, stamp each with `subtask.id` before it
     is merged into the canonical spec dir.
   - Serial: stamp the run's unstamped open questions with `subtask_id` (when
     set) before `_pause_for_question`. Do not stamp on the parallel branch
     (line 1079).
   - `_write_question_pause` also sets subtasks named by the open questions to
     `pending`.
   - Tests in `tests/test_ask_human_tool.py` (`codex_worker` fixture) and
     `tests/test_ask_human_pause.py`: two workers ask at the same time, each
     record names its step; one worker with two questions keeps both; a serial
     session that marks its step completed and asks leaves it `pending`, in the
     source plan too.
   → verify by `pytest tests/test_ask_human_tool.py tests/test_ask_human_pause.py`
   Deps: 1
   Traps: `QuestionCheckpointError` must still end the run.
   Skills: none

3. `apps/backend/agents/coder.py` (near line 600, lines 1049, 1119-1130,
   1166-1175), `parallel_integration.py` (`run_parallel_coding_phase`, prompt at
   665-680), `apps/backend/agents/inbox.py` (`has_pending`, `drain_unread`):
   - `answered_by_step(spec_dir) -> tuple[dict[str, str], set[str]]` in
     `questions.py`: skip unreadable, linked, unstamped and unknown-step
     records (ids from the plan); apply the retired-timeout rule. Block text:
     "Question <qid> (you asked this earlier): ... / Answer: ..." or
     "Decision: ... Note: ...", as `question_answers._inbox` words it.
   - Call it once before the first session; pass it through
     `_maybe_run_parallel_phase`.
   - Append the step's block to the serial prompt and the worker prompt.
   - `has_pending(spec_dir, skip_qids=...)` and
     `drain_unread(..., skip_qids=...)`: skipped messages are still marked read
     in both inboxes, but not returned.
   - Tests: `tests/test_ask_human_pause.py` runs pause, then `record_answer` for
     both questions in each order, then the resumed run: each worker prompt has
     its own answer only; a second run from a fresh spec copy after a failed
     worker has it again; a `needs_approval` decision reaches only its step; an
     unstamped record is delivered through the inbox as today.
     `tests/test_inbox_messaging.py`: `skip_qids`.
   - These fail today: the second worker's prompt has no answer.
   → verify by `pytest tests/test_ask_human_pause.py tests/test_ask_human_tool.py tests/test_inbox_messaging.py tests/test_ask_human_rule.py`
   Deps: 2
   Traps: read the records before any agent session, never later. Keep functions
   under the complexity limit.
   Skills: none

4. `CHANGELOG.md` under Unreleased: one Fixed line.
   → verify by `git diff CHANGELOG.md`
   Deps: 3
   Traps: none
   Skills: none

## Tests

`pytest tests/test_questions_store.py tests/test_ask_human_pause.py
tests/test_ask_human_tool.py tests/test_ask_human_rule.py
tests/test_inbox_messaging.py apps/web-server/tests/test_questions_api.py
apps/web-server/tests/test_question_default.py` with `HOME` and `TMPDIR` in
`/dev/shm/ft/<new>`; `ruff check apps/backend apps/web-server scripts tests` and
`ruff format --check` on changed files.

## Rollback

Revert the merge commit. The answer API reads only `QUESTION_FIELDS`, so
answered records with `subtask_id` still load. The old validator rejects the
field on a pause that is being confirmed: restart such a task.

## Deviations

- CodeQL (py/overly-permissive-file) on the combined PR: the lock file is created
  with mode 0600, like the question files next to it.
- Step 0 (added by the manager): neither the web worktree sync nor the packed
  Job's push can put an old question file over an answered source record. The
  mirror copies an allowlist without `questions/`
  (`agent_worktree_sync.py`), the Job sends only this run's open records, and
  `create_question` never replaces a file. No fix; one guard test in
  `apps/web-server/tests/test_question_default.py` (not in `files:`). It passes
  without this change.
- Inbox: instead of `skip_qids` on `has_pending` and `drain_unread`, the runner
  marks routed answers read once at run start (`drain_unread(only_qids=...)`).
  With `skip_qids` a run that went straight into a wave never marked them read,
  and the web server takes that mark as proof a launch was accepted
  (`question_answers._admitted`): after a server crash the claim stayed open and
  held later answers back.
- The runner's stamp replaces any `subtask_id` already in an open record, so the
  agent cannot name the step. Serial and parallel use the same call.
- A worker's further questions travel in `detail["more_questions"]`, so
  `parallel_runner.py` is unchanged.
- Review r1: the runner keeps question id -> step in memory from the start
  snapshot (`StepAnswers`). A later answer moves to its step's block, or is
  dropped when already delivered. Stamps made during a run are not added: a
  question pauses the run, so no prompt follows. An answer that arrives after its
  step finished stays in the record and is shown to no other step.

## Evidence

- 1: `pytest tests/test_questions_store.py tests/test_ask_human_pause.py tests/test_ask_human_tool.py tests/test_ask_human_rule.py tests/test_inbox_messaging.py` → 168 passed
- 1 red: `pytest tests/test_questions_store.py` on the HEAD sources → ImportError: cannot import name 'stamp_question'
- 2: `pytest tests/test_ask_human_tool.py tests/test_ask_human_pause.py` (in the 168) → passed
- 2 red: `pytest tests/test_ask_human_tool.py -k "request_file or shared_spec"` on the HEAD sources → 1 failed (KeyError: 'subtask_id'), 2 passed
- 3: `pytest apps/web-server/tests/test_question*.py apps/backend/pfactory/test_tfactory_answers.py -o asyncio_mode=auto` → 184 passed
- 3 red: `pytest tests/test_ask_human_pause.py -k "second_question or after_completing or resumed_wave"` on the HEAD sources → 4 failed; step one saw both answers, step two none
- 4: `CHANGELOG.md`
- O1: `pytest tests/test_ask_human_pause.py -k resumed_wave` → both answer orders pass
- O2: `pytest tests/test_ask_human_pause.py -k "retry_and_a_restart"` → passed (in the 168)
- O3: `pytest tests/test_ask_human_pause.py tests/test_inbox_messaging.py` (in the 168) → passed
- O4: `pytest tests/test_ask_human_pause.py -k second_question` → passed (in the 168)
- 2 red: `pytest tests/test_ask_human_pause.py tests/test_ask_human_tool.py` with the r1 tests on commit 727347d37 → 6 failed, 71 passed (F1, F2, F3, F4)
- 2 red: `pytest tests/test_ask_human_pause.py -n 8` with the r2 tests on commit f5db3327c → 6 failed, 49 passed

## Review triage

- codex-diff r1: 5 findings
- codex-diff r1 F1 [blocker] an agent-written open record kept its own subtask_id when the asker was unknown => fixed (apps/backend/agents/questions.py)
- codex-diff r1 F2 [blocker] an answer reaching the inbox after the start drain went to the next step, or was delivered twice => fixed (apps/backend/agents/questions.py)
- codex-diff r1 F3 [blocker] a failed stamp or re-read lost the question silently => fixed (apps/backend/agents/parallel_integration.py)
- codex-diff r1 F4 [blocker] the pause reset only subtasks, not chunks => fixed (apps/backend/agents/coder.py)
- codex-diff r1 F5 [blocker] the restart test restored the state from before the launch => fixed (tests/test_ask_human_pause.py)
- codex-diff r2: 3 findings
- codex-diff r2 F1 [blocker] an answer arriving during a wave was not routed before the next wave => fixed (apps/backend/agents/parallel_integration.py)
- codex-diff r2 F2 [blocker] a linked questions directory or record let the runner write outside the worktree => fixed (apps/backend/agents/questions.py)
- codex-diff r2 F3 [blocker] a question gone before the second listing dropped out of the checkpoint => fixed (apps/backend/agents/parallel_integration.py)
