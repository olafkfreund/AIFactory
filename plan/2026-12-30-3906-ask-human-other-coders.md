---
status: approved
issue: 3906
spec: spec/2026-12-30-3906-ask-human-other-coders.md
tiers:
  1: "heavy — security: the runner reads a file the agent wrote, at a trust boundary"
  2: "standard — local wiring in the serial and solo paths with a regression test"
  3: "heavy — concurrency: parallel workers and their shared question budget"
  4: "light — one changelog entry"
reviewers:
  - codex (plan)   # a provider other than the author
  - codex (diff)   # a provider other than the implementer
files:
  - intent/2026-12-30-3906-ask-human-other-coders.md
  - spec/2026-12-30-3906-ask-human-other-coders.md
  - plan/2026-12-30-3906-ask-human-other-coders.md
  - apps/backend/agents/questions.py
  - apps/backend/agents/tools_pkg/tools/human.py
  - apps/backend/prompts_pkg/prompt_generator.py
  - apps/backend/agents/coder.py
  - apps/backend/agents/parallel_integration.py
  - tests/test_questions_store.py
  - tests/test_ask_human_pause.py
  - tests/test_ask_human_tool.py
  - CHANGELOG.md
dependencies: []
---

# Plan: ask_human for coders other than Claude (Factory#3906)

A non-Claude coder asks by writing `<spec dir>/ask_human.json` and ending its
turn. The runner reads and deletes the file and calls the existing
`write_question`. Pause, answer, approval rule, delivery and resume are unchanged.
Claude keeps its SDK tool.

Decisions (from the spec):

- The file is a regular file (no symlink or FIFO), at most 32 KiB, a JSON object.
- `question` is required. Accepted keys only: `question`, `choices`,
  `needs_approval`, `context`, `default`, `timeout_minutes`. A missing
  `question` or any other key refuses the request.
- The runner sets `id`, `status`, `run_id`, `asked_at`, `asked_by_model`.
- A leftover file is deleted before each session.
- Offered only when `spec_dir.is_relative_to(<coder working dir>)` and no
  leftover file remains. A session that is not offered it neither deletes nor
  reads the file.
- A refused request: serial puts the reason in the next prompt; parallel marks
  the worker session failed.
- No web-server change. No per-provider MCP setup.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 a non-Claude coder's question pauses the task | step 2 runner tests | pre-merge |
| O2 the same for a parallel worker | step 3 parallel test | pre-merge |
| O3 through the answer API only a person approves; the request file cannot set status, answer or asker | step 1 refusal tests and `apps/web-server/tests/test_questions_api.py` | pre-merge |
| O4 budgets hold for every provider | step 1 budget tests | pre-merge |

## Steps

1. `apps/backend/agents/questions.py` (after `write_question`, lines 201-263),
   `apps/backend/agents/tools_pkg/tools/human.py:55-66`:
   - Add `REQUEST_FILE = "ask_human.json"`, a 32 KiB limit and the six allowed keys.
   - Move the `AIFACTORY_TASK_QUESTION_COUNT` parsing from `human.py` into
     `task_question_count(prior_task_count) -> int`; `human.py` calls it.
   - Add `clear_question_request(spec_dir) -> bool`: unlink; `True` when the
     file is gone (removed or `FileNotFoundError`), `False` on any other
     `OSError`.
   - Add `collect_question_request(spec_dir, *, model, budget_spec_dir=None,
     prior_task_count=None) -> str | None`. Open with
     `os.open(O_RDONLY | O_NOFOLLOW | O_NONBLOCK)`; `FileNotFoundError`: `None`.
     Then `fstat` the descriptor (regular file), read at most limit + 1 bytes
     (longer is refused), parse, check that it is an object with `question` and
     no unknown key, call `write_question` with `run_id=question_run_id(budget_spec_dir or spec_dir)`
     `asked_by_model=model` and
     `prior_task_count=task_question_count(prior_task_count)`, and always try to
     remove the file (ignore `OSError`). Return `None` when
     recorded, else a short reason. Catch `OSError`, `ValueError` (includes bad
     JSON, bad UTF-8 and budget), `RecursionError`.
   - Tests in `tests/test_questions_store.py`: a good request is recorded and the
     file removed; `{}`, `status`/`answer`/`asked_by_model` keys, a symlink, a
     FIFO, a directory, an oversized file, a non-object and bad JSON each record
     nothing and do not raise; `clear_question_request` returns `False` for a
     directory; the fourth request in a run is refused; with
     `prior_task_count=9` one request is recorded and the next refused; with a
     separate `budget_spec_dir` the budget file is written there and the record
     in `spec_dir`; `needs_approval: true` is kept and the record is `open`.
     They fail today (no such function).
   → verify by `pytest tests/test_questions_store.py tests/test_ask_human_tool.py`
   Deps: none
   Traps: do not weaken `validate_question`; the env-count tests in
   `test_ask_human_tool.py` must pass unchanged.
   Skills: none

2. `apps/backend/prompts_pkg/prompt_generator.py:18-23,83-136`,
   `apps/backend/agents/coder.py:874-881,1077-1089,1180-1284`:
   - Add `ask_human_file_rule(path: str) -> str`: same triggers as
     `ASK_HUMAN_RULE`, then "write JSON to `path`" with the keys, `needs_approval`
     true when permission is needed, then end the turn without further changes.
   - `generate_subtask_prompt` takes `ask_human_file: bool = False` and appends
     the rule with `f"{get_relative_spec_path(spec_dir, project_dir)}/ask_human.json"`.
   - In the coder loop, after `provider_name` and before the prompt branches,
     set `file_ask = ask_human_enabled and provider_name != "claude" and
     spec_dir.is_relative_to(project_dir) and (not first_run or
     solo_plans_inline) and clear_question_request(spec_dir)`. The order
     matters: only an eligible session deletes the file. `file_ask` is set anew
     each iteration.
   - The path in both prompts is
     `f"{get_relative_spec_path(spec_dir, project_dir)}/ask_human.json"`.
   - Solo prompt: replace `ASK_HUMAN_RULE` with the file rule when `file_ask`,
     else remove it as today.
   - After the token block and before `if _open_run_questions(spec_dir)`
     (line 1284): when `file_ask`, call `collect_question_request(spec_dir,
     model=phase_model, prior_task_count=prior_task_count)`. On a reason, print a
     warning and append "Your question was not recorded: <reason>. Proceed on
     your best reading or stop." to `pending_recovery_block`.
   - Tests in `tests/test_ask_human_pause.py` using the `coder_run` fixture:
     phase model `gpt-5.3-codex`, `get_provider` and `_can_ask_human` patched,
     the fake session records its prompt and writes the request file. Two cases,
     each with the real prompt builder: subtask (set
     `coder.generate_subtask_prompt` back to the real function) and solo inline
     (`AIFACTORY_SOLO_MODE=true`, `is_first_run` true). Each asserts the prompt
     names `./001-x/ask_human.json` and `run()` returns `"needs_input"`. A third
     case: a Claude session's prompt does not name `ask_human.json`, and a file
     placed beforehand is left in place. The first two fail today.
   → verify by `pytest tests/test_ask_human_pause.py tests/test_ask_human_tool.py`
   Deps: 1
   Traps: `first_run` is set to False before the session runs, so do not use it
   after the prompt branches. Claude prompts stay byte for byte the same.
   Skills: none

3. `apps/backend/agents/parallel_integration.py:629-638,680-800`:
   - `file_ask = ask_human_enabled and sub_provider != "claude" and
     child_spec_dir.is_relative_to(child_path) and
     clear_question_request(child_spec_dir)`, set before the prompt is built;
     pass it as `ask_human_file`.
   - When `file_ask`, add one line to the PARALLEL ISOLATION text: the one
     exception to "only your subtask's files" is the request file (same relative
     path), to ask a question.
   - After the token attribution block and before the `if not session_ok` log,
     when `file_ask`: `collect_question_request(child_spec_dir, model=sub_model,
     budget_spec_dir=spec_dir, prior_task_count=prior_task_count)`. On a reason
     set `session_ok = False` and put the reason in `_err["message"]`.
   - The existing `_checkpoint_worker_question` then picks the question up.
   - Test in `tests/test_ask_human_tool.py`, next to
     `test_parallel_worker_inherits_registration`: a `gpt-5.3-codex` worker whose
     fake session writes the request file returns a result with
     `detail["question"]`, and the prompt names `ask_human.json` in both the rule
     and the isolation exception. Put a `spec.md` in the parent spec dir and call
     `start_question_run` first, or the worker falls back. A second case: with no
     `spec.md` (fallback) the prompt does not name the file, and a file placed in
     the shared spec dir is left in place. The first fails today.
   → verify by `pytest tests/test_ask_human_tool.py tests/test_ask_human_pause.py`
   Deps: 1, 2
   Traps: budget is charged on the parent spec dir, the record is written in the
   child spec dir. `GitMetadataChangedError` and `QuestionCheckpointError` must
   still propagate.
   Skills: none

4. `CHANGELOG.md` under `## [Unreleased]`: "Coders on other providers than Claude
   can also ask you a question mid-build. (Factory#3906)".
   → verify by `git diff --stat CHANGELOG.md`
   Deps: 2, 3
   Traps: none
   Skills: none

## Post-merge

1. On the next live build with a non-Claude model, check that a question shows in
   Needs you. Not an outcome of this plan; the live journeys are tracked on the
   issue.

## Tests

`pytest tests/test_questions_store.py tests/test_ask_human_tool.py
tests/test_ask_human_pause.py apps/web-server/tests/test_questions_api.py`
(run the web-server file in its own command) → all pass.

## Rollback

Revert the commit. No data or schema change.

## Deviations

- Step 1: `clear_question_request` and `collect_question_request` also take the coder's working directory and
  open the spec dir below it one directory at a time, following no link. A linked spec dir is not offered the
  file. A budget file of the wrong shape refuses the request; it would have stopped the build.
- Step 1: a request is also refused when the spec dir path has a `..` part, or when `questions`, the run id file
  or the budget file is a link or a special file.
- Step 3: the request file is not collected when the worker's git metadata check failed.
- Step 2: the leftover file is deleted where the solo or subtask prompt is built, not before the prompt
  branches. A turn that goes to the parallel wave does not touch it.
- Step 2: the refusal reason is kept apart from `pending_recovery_block` and is left out when the next turn runs
  on Claude, so Claude prompts stay the same.
- Step 2: one extra test, a refused request is explained in the next prompt.
- Step 3: the fallback test makes the seed copy fail instead of leaving out `spec.md`. The copied
  `.question_run_id` alone counts as a seeded spec dir, so a missing `spec.md` does not cause the fallback in a
  real run. One extra test: a refused request fails the worker session.
- Step 3: written with conditional expressions, not `if` blocks, so the CI lint ratchet (PLR0912) does not regress.
- Step 4: the entry has its own `### Added` heading, as the released sections do.

## Evidence

- 1 red: `pytest tests/test_questions_store.py tests/test_ask_human_tool.py` → ImportError: cannot import name 'REQUEST_FILE' from 'agents.questions'
- 1: `pytest tests/test_questions_store.py tests/test_ask_human_tool.py` → 63 passed
- 2 red: `pytest tests/test_ask_human_pause.py tests/test_ask_human_tool.py` → 3 failed, 54 passed: the serial, solo and refused-request tests, the leftover request file is not cleared
- 2: `pytest tests/test_ask_human_pause.py tests/test_ask_human_tool.py` → 57 passed
- 3 red: `pytest tests/test_ask_human_tool.py` → 2 failed, 23 passed: KeyError 'question' (no question in the worker result), and the refused request left the session successful
- 3: `pytest tests/test_questions_store.py tests/test_ask_human_tool.py tests/test_ask_human_pause.py` → 101 passed
- 4: `git diff --stat CHANGELOG.md` → 1 file changed, 4 insertions
- O1: `pytest tests/test_questions_store.py tests/test_ask_human_tool.py tests/test_ask_human_pause.py` → 101 passed, with `test_codex_coder_asks_through_the_request_file` (serial and solo)
- O2: same run, `test_codex_worker_asks_through_the_request_file` passed
- O3: same run, the refusal tests in `test_questions_store.py` passed; `pytest -o asyncio_mode=auto apps/web-server/tests/test_questions_api.py` → 58 passed (without the option, 21 async tests fail from the repository root, also on the untouched branch HEAD: no async mode is set there)
- O4: same run, `test_requests_are_charged_to_run_and_task_budgets` and `test_worker_request_is_charged_to_the_parent` passed
- Claude prompts: sha256 of `ASK_HUMAN_RULE` and four `generate_subtask_prompt` outputs, HEAD against this change → equal
- Lint: `ruff check` and `ruff format --check` on the changed Python files → passed
- After codex-diff r1, red on the code before the fixes: the linked-directory (2), damaged-budget (3), following-Claude-prompt (1) and parallel-wave (1) cases failed
- After codex-diff r1: `pytest tests/test_questions_store.py tests/test_ask_human_tool.py tests/test_ask_human_pause.py` → 108 passed; `pytest -o asyncio_mode=auto apps/web-server/tests/test_questions_api.py` → 58 passed; `ruff check` and `ruff format --check` → passed; the Claude rule and four subtask prompts hash the same as HEAD
- After codex-diff r2, red on the code before the fixes: `pytest tests/test_questions_store.py tests/test_ask_human_tool.py` → 8 failed, 71 passed: the parent-part (1), plain-question-files (6) and changed-metadata (1) cases
- After codex-diff r2: `pytest tests/test_questions_store.py tests/test_ask_human_tool.py tests/test_ask_human_pause.py` → 116 passed; `pytest -o asyncio_mode=auto apps/web-server/tests/test_questions_api.py` → 58 passed; `ruff check` and `ruff format --check` → passed; no prompt text changed in this round

## Review triage

- codex-plan r1: 12 findings
- codex-plan r1 F1 a request without `question` could raise and stop the build => fixed (step 1, required key and `{}` test)
- codex-plan r1 F2 clear and collect ran for sessions that are not offered the file => fixed (steps 2 and 3, both gated on `file_ask`, with tests)
- codex-plan r1 F3 the planned O1 test could pass with the prompt wiring broken => fixed (step 2, real prompt builders)
- codex-plan r1 F4 O3 was worded wider than the plan proves => fixed (O3 narrowed to the answer API and the request file)
- codex-plan r1 F5 a separate lstat and read does not hold the file rules => fixed (step 1, open, fstat, bounded read)
- codex-plan r1 F6 a leftover that cannot be removed could be collected => fixed (step 1, `clear_question_request` returns a bool)
- codex-plan r1 F7 the parallel isolation text forbids writing the request file => fixed (step 3, one exception line)
- codex-plan r1 F8 the O4 proof did not cover the task limit or the shared budget => fixed (step 1, two tests)
- codex-plan r1 F9 asking depends on `is_tools_available()` => rejected: the Claude SDK is a backend dependency
- codex-plan r1 F10 fallback workers need their own channel => rejected: seeding failure only; O2 now states the exception
- codex-plan r1 F11 the file location or an early return could skip collection => rejected: checked by the reviewer, neither happens
- codex-plan r1 F12 not tried live that each runtime writes under `.aifactory` => rejected: coders of all providers already write `implementation_plan.json` in that spec dir (`solo.md`), and the CLI providers run with tool approval off; the live check is Post-merge item 1
- codex-diff r1: 3 findings, 1 more from the checking agent's own review
- codex-diff r1 F1 a linked spec directory led the runner to read and delete a request file outside the worktree => fixed (this change)
- codex-diff r1 F2 the leftover file was deleted on turns that go to the parallel wave => fixed (this change)
- codex-diff r1 F3 a refusal reason could reach the next Claude prompt => fixed (this change)
- codex-diff r1 F4 (own check) a budget file of the wrong shape stopped a serial build => fixed (this change)
- codex-diff r2: 4 findings
- codex-diff r2 F1 a spec dir path with a `..` part passed the worktree check => fixed (this change)
- codex-diff r2 F2 a linked `questions` directory redirected where the question is written => fixed (this change)
- codex-diff r2 F2 (second part) the question is written by path after the check => rejected: the shared question writers worked by path before this change; redesigning them is out of scope
- codex-diff r2 F3 a request read the run id and budget files without checking that they are regular files => fixed (this change)
- codex-diff r2 F4 a worker's question was charged although a failed metadata check kept it from being delivered => fixed (this change)
