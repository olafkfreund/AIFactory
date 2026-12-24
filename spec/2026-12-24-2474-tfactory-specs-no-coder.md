---
status: approved
issue: 2474
intent: intent/2026-12-24-2474-tfactory-specs-no-coder.md
---

# Spec: no path starts the coder on a TFactory spec (#2474)

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23.

1. New `services/tfactory_route.py`: `tfactory_route(spec_dir)` is the only
   reader of the labels (it uses `classify_requirements` and `routing_target`).
   `start_task` uses it instead of its inline read. When `githubIssue` and
   `metadata` give no label result it reads `issue.labels`, where Auto-Fix
   writes them. Changing `classify_requirements` or the writer would also move
   governance of other specs, and a writer change would miss old imports.
2. `AgentService.start_task_execution` calls `refuse_tfactory_spec` first and
   raises `SpecRoutingError` (an `HTTPException`, 409). It covers TFactory specs
   and unreadable labels. Every queue admission and every start through the
   service passes here. The two retry functions that start `run.py` directly
   (model fallback, profile failover) check too and give up. Existing `except HTTPException: raise` clauses pass it through.
   `_start_build_unit` calls it too, because both queue drains go straight
   there: this stops builds queued before the deploy and specs relabelled
   while queued. A refused card that reads `queued` is set to `backlog`.
3. Recover reports the refusal text in `autoRestartError`, plan approval in its
   `message`. Auto-Fix's `_queued` takes its queue item back on the refusal. A
   refused auto-start after spec creation sets `backlog`, not completed.
4. Answers: `routed_to: tfactory` with `transport.sent` true delivers the
   answer. `write_handoff_record` gives every write a new `record_id`; the claim
   keeps the one it saw. `_admitted` also accepts a record with `sent: true` and
   another `record_id`, on a spec that belongs to TFactory, so a lost receipt
   (crash, write error) does not send again. A record without `record_id` is
   not proof. File times are not used.

A failed send (`sent: false`, including `not_configured`) leaves the answer
`inboxed`. The claim is dropped and the checker retries with its doubling
delay up to its cap, with no attempt limit, as for any failed start.

### Who starts the coder

| Path | TFactory spec today | After |
|---|---|---|
| Start, MCP start (`start_task`) | no, hands over | same |
| Answered question (through `start_task`) | no, but sends again at every retry | one hand-over |
| Recover with auto-restart | yes | refused, `autoRestartError` says why |
| Plan approval resume | yes | refused, `message` says why, task parked, approval kept |
| Model or profile retry of a running build | yes (spec relabelled mid-run) | refused, not retried |
| Auto-continuation after a round | yes (spec relabelled mid-run) | refused, logged |
| Auto-start after spec creation | yes (spec relabelled mid-run) | refused, card `backlog` |
| from-issue | yes | 409; spec stays; Start hands over |
| from-plan | yes, but it writes no labels | unchanged |
| Auto-Fix | yes | refused; queue item removed; reported in the poll errors |
| Delegation planning (`_plan_first`) | yes (planner) | refused |
| Queue drain, memory and durable | yes, what was queued | refused, build dropped, card `backlog`; a durable row is marked failed |
| spec_runner chain into run.py | only via Start (routed first) or create-and-run (writes no labels) | unchanged |
| Apply correction and its retry (QA fixer) | does not start the coder | unchanged |
| Send to TFactory (`handoff-tfactory`), verify | does not start the coder | unchanged |

## Alternatives rejected

- A check in each caller: the next caller would miss it.
- A check only at spawn: a new build would be queued, and would fail later.
- Every caller hands over itself: more senders, so more ways to send twice.
- File time of `tfactory_handoff.json` against the claim time: needs a slack
  window, and a send just before the claim would pass.
- A per-answer idempotency key sent to TFactory: needs a TFactory change.

## Risks

- The hand-over payload carries no answer text. A delivered answer on a
  TFactory spec stays in the spec's inbox and TFactory does not see it. It was
  not sent before this change either. Sending it needs a follow-up.
- A send that reached TFactory but returned an error is sent again, as Start
  does today.
- A crash between the send and the write of `tfactory_handoff.json` can send
  once more.
- After a delivered answer the card reads `in_progress` although AIFactory runs
  nothing. Not changed here.
- Delegation with an existing plan can still assign Copilot to such a spec.
  That is not the AIFactory coder and is not changed here.
- A spec with unreadable labels can no longer be auto-started by any path.

## Verification

`apps/web-server/tests/test_tfactory_never_coder.py`, the new tests in
`test_questions_api.py` and the changed tests named in the plan, plus the test
files of every changed module, compared with origin/dev.
