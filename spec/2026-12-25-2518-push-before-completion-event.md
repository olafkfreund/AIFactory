---
status: draft
issue: 2518
intent: intent/2026-12-25-2518-push-before-completion-event.md
---

# Spec: push before the completion event, and name the build in it

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23.

1. Before the event, and only when it is terminal, completed and not yet sent,
   the server pushes the build branch if the task would push it anyway:
   - a TFactory hand-over is asked for and has not run yet; or
   - auto PR is on, the endgame has not run yet, the PR is not an adopted one,
     the provider is GitHub, and `qa_gate.check` passes for the head
     (the gate the endgame applies before it pushes). Only that branch and
     commit are pushed.
   A paused or held task (`held_reason`) is not pushed; it is read again right
   before the upload and the push. A build that wrote
   nothing is not completed, so it never gets here.
2. The push is the hand-over's own `_git_info_and_push`: it never overwrites a
   commit the task does not know (#2421), and it uploads LFS first. It refuses
   what the hand-over refuses, through one shared helper for the adopted-contract
   checks. A push the
   endgame stands behind runs under the project's org token, as the endgame does.
3. A build Job's push is read from its recorded SHA and named only while origin
   still holds it; nothing is pushed again.
4. `correlation` gains `branch`, `source_sha` (the hand-over payload's name)
   and, for an adopted pull request, `pr_number`. `source_sha` is also set at
   top level, where CFactory reads it. The local schema lists them.
5. The pre-push is best effort. Any error sends the event without the fields;
   the hand-over or the endgame then pushes again and reports as today.
6. The await sits before the marker check, so two concurrent completion calls
   still send one event.

## Alternatives rejected

- Send the event after the hand-over and endgame: the endgame can wait hours for
  a review, and a crash in it would lose the event.
- Send a second event when the PR opens: not asked; "when known" covers it.
- Push for every completed build: changes tasks that never publish.
- Push for auto PR without the QA gate: publishes a build that is not published
  today.

## Risks

- A new place that pushes. It is bounded by the conditions above and uses the
  existing lease.
- The event waits for the push (LFS can take 10 minutes). Today it is sent
  first.
- A web-server restart during that wait can lose the event of a local
  (subprocess) build: the task is already saved as finished, and no re-drive was
  found for that backend. Not bounded with a timeout, because the push thread
  would then run beside the hand-over's own push. For the owner to accept or
  send back.
- A repeated completion call after an undelivered event, once the hand-over or
  endgame has run, pushes nothing and sends the event without the fields (a
  Job's recorded push is still named).

## Verification

`tests/test_completion_names_pushed_branch.py`: real git against a local bare
remote. Six cases fail on the old code (they assert a push or the new fields);
the rest guard against pushing more than before.
