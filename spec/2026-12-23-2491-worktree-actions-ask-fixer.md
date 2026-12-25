---
status: approved
issue: 2491
intent: intent/2026-12-23-2491-worktree-actions-ask-fixer.md
---

# Spec: actions on a task's worktree ask whether an agent works in it (#2491)

Decided by the manager on the owner's pre-approval of 2026-12-23.

## Design

One helper next to `refuse_while_fixing` in `routes/task_service.py`:
`hold_worktree(task_id, agent_service, late)`, an async context manager that
takes #2489's claim and answers 409 when it gets none (build queued or running,
a fixer, or a store failure). `holds_worktree` is its decorator form. Two rules:

- **Hold the claim** where the action writes or removes and awaits or can race
  another replica: merge, discard, delete, resolve-conflicts,
  resolve-uncommitted, resolve-git-merge, Start's spec creation. The claim also
  refuses a running build, which merge, discard and resolve did not before.
- **Ask only** (`fixer_works` / `refuse_while_fixing`) where nothing in the
  worktree is removed: archive (metadata, reversible), TFactory hand-over (reads
  and pushes commits), Copilot dispatch (Copilot works on its own branch; a
  hand-over while the planner runs stays allowed), and abort-merge (it already
  refuses a running build and awaits nothing after the check).

Order: merge claims after `keeps_queued_place`, so merging a queued task still
dequeues it. Delete claims after its dequeue and running check. Dispatch asks
before `keeps_queued_place`.

### Every path

| Path (route; MCP) | Refused a running build before | Now |
|---|---|---|
| merge (`/worktree/merge`; `aifactory.merge_pr`, stdio proxy) | no | claim |
| discard | no | claim |
| delete task | yes | also claim |
| resolve-conflicts, -uncommitted, -git-merge | no | claim |
| Start's spec creation | yes (early) | claim around the spawn |
| abort-merge | yes | asks fixer |
| archive, also bulk (route; stdio proxy) | yes | asks fixer |
| handoff-tfactory | no | asks fixer |
| dispatch-to-copilot | no (kept) | asks fixer |
| Start, Recover, plan approval, correction | yes | already ask (#2489) |
| delegation (Start, approval, monitor) | planner goes through admission | unchanged |
| create-and-run, spec ingest | new spec id | unchanged |
| create-pr | no | unchanged: pushes commits only |
| PUT/PATCH task status | n/a | unchanged: moves the card, no folder |
| delete project | refuses running or queued | unchanged: keeps all files |
| files.py delete, terminal and git worktrees | n/a | unchanged: not task-scoped |
| merger sweep, watcher merge (`pr_endgame.merge_pr`) | n/a | unchanged: removes no worktree |

### Hung watcher fixer

The watcher runs its fixer with `asyncio.run` inside a worker thread. The thread
cannot be cancelled, but the coroutine inside it can. Both closures in
`completion_orchestration.py` run `_run_fixer_bg` under
`asyncio.wait_for(..., MAX_FIXER_SECONDS)` (7200, the in-pod fixer's limit). The
timeout cancels the session, its `async with` closes the client, the thread
returns, and only then is the claim released. `fix_fn` returns False, so nothing
is pushed and the watch ends with `fix_failed`.

The CLI providers (codex, antigravity, antigravity_agentic, copilot_agentic,
opencode_agentic) killed only their own process, and only on their own timeout.
The bash tool of the ollama and OpenAI-compatible providers
(`tools/executor.py`) killed nothing. All of them now kill the process and its
descendants on cancel and on timeout (`core/proc_tree.py`), and on cancel await
it, so the release does not leave it writing. codex_agentic does the same when
its session ends with an exception. `_exec_grep` only reads and is unchanged.

## Alternatives rejected

- Ask everywhere: leaves a gap between check and delete or merge.
- A claim for archive and hand-overs: a new refusal of running builds that the
  issue does not ask for, and it breaks handing a planning task to Copilot.
- A thread watchdog that releases the claim: the thread may still write.
- Process isolation for the watcher's fixer: large.

## Risks

- A broken job store now also answers 409 on merge, discard, resolve and the two
  hand-overs (a failed read counts as a working fixer). Stop is unchanged.
- A fixer blocked in synchronous code cannot be cancelled; it keeps its claim
  until a restart. That is safe, not solved.
- The kill finds processes by parent id (`/proc`, Linux only). A process whose
  parent already exited (`cmd &` and the shell returned) is not found and can still write
  after the release. The wait for the killed process ends after 5 seconds,
  because such a process may hold its pipes: waiting for ever would hang every
  ordinary command timeout. The tree is stopped (SIGSTOP) before it is killed,
  so nothing can fork between the scan and the kill. Follow-up: a cgroup per agent
  session. No new process group: a build stop kills the build's own group and
  must keep reaching these processes.
- The Claude SDK client's handling of a cancel was not checked. Follow-up.
- A bash tool call that times out now also kills what it started; before, it
  was left running.
- Spec creation writes no job-state row, so the claim sees it only on its own
  replica. Another replica can merge, discard or delete while the spec is being
  written; the claim covers only the spawn. Follow-up, not solved here.
- abort-merge and the ask-only paths have a small gap across replicas.
- The 409 for a store failure says "a build or a fixer is working".

## Verification

`tests/test_worktree_actions_ask_fixer.py`, memory and SQLite store, fake work.

- O1: fixer-held refusals, `test_merge_is_refused_while_a_build_runs`,
  `test_start_spec_creation_is_409_when_the_claim_is_refused`.
- O2: the archive, abort-merge, hand-over and dispatch cases.
- O3: `test_a_hung_watcher_fixer_is_cancelled`,
  `test_a_cancelled_cli_session_kills_its_subprocess` (antigravity only, with a
  child process), `test_a_stopped_bash_tool_writes_nothing_afterwards`.
- Held, not just asked: `test_the_claim_is_held_while_the_action_runs` (delete,
  discard, merge, Start's spec creation).
- O4: `test_delete_of_a_queued_task_still_works_and_frees_the_claim`,
  `test_status_edit_queued.py`, `test_stop_queued_task.py`, `test_pr_endgame.py`.
