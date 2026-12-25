---
status: approved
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
   A paused or held task (`held_reason`) is not pushed, on either path; it is
   read again right before the upload and the push, and an unreadable control
   file pushes nothing. A build that wrote nothing is not completed, so it never
   gets here.
2. Each path uses the push that would run anyway, so it can publish nothing new:
   - hand-over: `_git_info_and_push` (lease, #2421; LFS first), after the same
     refusals as the hand-over, the held-contract one included, through shared
     helpers;
   - auto PR: the push of `create_pr`, taken out into `push_branch`: safe branch
     names, never forced, `pause_checked` on every command, and the checked
     commit must be on origin afterwards. It also needs the repository the
     endgame needs, and runs under the project's org token.
3. A build Job's push is read from its recorded SHA and named only while origin
   still holds it; nothing is pushed again. The read runs under the project's org
   token. The hand-over push keeps the token it uses today.
4. `correlation` gains `branch`, `source_sha` (the hand-over payload's name)
   and, for an adopted pull request, `pr_number`. `source_sha` is also set at
   top level, where CFactory reads it. The local schema lists them.
5. The pre-push is best effort. An error in the auto PR push still runs step 3;
   any other error sends the event without the branch fields. The hand-over or
   the endgame then pushes again and reports as today.
6. The await sits before the marker check, so two concurrent completion calls
   still send one event. Both may push; it is the same commit, so no lock.
7. When the server pushes nothing (a held QA gate or a failed auto PR push included, as on a packed build
   whose QA evidence is fetched only when the event is sent), step 3 still runs.

## Alternatives rejected

- Send the event after the hand-over and endgame: the endgame can wait hours for
  a review, and a crash in it would lose the event.
- Send a second event when the PR opens: not asked; "when known" covers it.
- Push for every completed build: changes tasks that never publish.
- Push for auto PR without the QA gate: publishes a build that is not published
  today.
- Push for auto PR with the hand-over's lease push: it can rewrite the remote
  branch when the fetch before the gate failed, which `create_pr` never does.

## Risks

- A new place that pushes. It is bounded by the conditions above and uses the
  push each path already has.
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
remote. The cases that assert a push or the new fields fail on the old code; the
rest guard against pushing more than before.
