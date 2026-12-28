---
status: approved
issue: 2589
intent: intent/2026-12-28-2589-ticked-delegate.md
---

# Spec: a ticked delegate box does not start a paid local run (#2589)

Decided by the manager on the owner's pre-approval of 2026-12-23.

## Design

- The one rule, `delegation_issue()`, raises `DelegationImpossibleError` (409, a
  subclass of `HandOverRefusedError`) instead of answering `None` when the box
  is ticked and there is no usable issue or no coding agent. A declined or
  closed delegation is still answered with `None` first.
- The texts share the "how to go on" sentence with `_REFUSED`.

Every call of `start_task_execution` and `start_spec_creation` (and the
automatic paths that hand over):

| Caller | What happens |
|---|---|
| Start (`start_task`, both calls) | asks the rule before anything is written: 409 |
| Recover with restart | raises before the reset: 409 (unchanged code). Without restart the rule is not asked |
| Approve with restart | raises before the approval is written: 409 (unchanged code) |
| Spec creation spawn | raises before the process is spawned (only reachable if the box is ticked between Start's check and the spawn); the task claim is released |
| End of spec creation (exit monitor), stopped after the spec | log the text, park the task, build nothing |
| End of spec creation, a chained process that built already | nothing is parked: the task goes on as built here, and the log says delegation was turned on too late |
| End of a planning Job | the delegation mark is already taken, so once: log the text, park |
| Resume after an answer | the delivery is finished as for a refused hand-over, so no retry: log, park |
| `from-issue`, retried or adopted spec (`_start_build`) | asks the rule after the "already started" checks: 409. An adopted card is rewritten by then, keeps its tick and is refused again on a redelivery |
| `from-issue`, new spec | the box cannot be ticked; same guard, no effect |
| Auto-Fix (manual start, poll round) | ticked and no coding agent: the queue item becomes `failed` with the text, the spec is not marked `startFailed` (intake does not build it), the round goes on. A round skips existing specs, so it does not retry |
| create-and-run, from-plan | a new spec, cannot be ticked; unchanged |
| Planner run of a hand-over (`_plan_first`) | the rule has already answered; unchanged |
| Exit monitor's restarts, queue drain, Job backend | run what was already accepted; unchanged |

The page already shows the `detail` of a refused Start, Approve and Recover; no
page change.

## Alternatives rejected

- A check in each caller: callers would drift, as before #2399.
- One guard inside `start_task_execution`: the hand-over's planner run, the
  restarts of running builds and the queue drain pass through it too.
- Unticking the box by itself: it changes what the person asked for.
- Linking or creating an issue: not part of the issue.

## Risks

- A ticked task without an issue cannot be approved, or recovered with a
  restart (the page always asks for one), until the box is unticked through the
  API: the portal has no control for it.
- Auto-Fix built a ticked Azure DevOps task locally on purpose, with tests
  saying so; it now refuses. A manual Auto-Fix start of such a task that is
  already running also marks its queue item `failed`.
- A ticked task **with** a linked issue that `from-issue` adopts or retries (an
  import with delegate-by-default) is still built locally, as before; this
  change only refuses what cannot be handed over.
- A task queued before this change still builds locally.
- Intake's orphan check sees a refused `from-issue` spec as a lost start, so it
  delivers it again and is refused again (no run, one refusal per check).

## Verification

Tests on the real routes, answer delivery, planning-Job continuation, exit
monitor, Auto-Fix round and `from-issue`; only the provider, the process and the live page are faked.
