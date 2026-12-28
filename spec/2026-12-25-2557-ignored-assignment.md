---
status: approved
issue: 2557
intent: intent/2026-12-25-2557-ignored-assignment.md
---

# Spec: an ignored assignment is not a hand-over (#2557)

Decided by the manager on the owner's pre-approval of 2026-12-23.

## Design

1. **Hub.** `assign_to_user` returns `bool | None`.
   - GitHub (`assign_actors`, both transports): False when there is nobody to
     assign, the Copilot bot is not suggested, the issue is not found, or the
     mutation answer lacks the bot in both `assignees` and `assignedActors`.
     The schema types `assignees` as Users only and Copilot is a Bot, so
     `assignees` alone would refuse real assignments. An answer without the
     issue in it is None.
   - GitLab: the Duo call gives True on any 2xx, False with no token or on 3xx
     or 4xx, None otherwise.
2. **Vendor** the hub at the merge commit and bump `HUB_SHA`.
3. **Delegation.** `_post_and_assign` treats `False` and `NotImplementedError`
   as refused: a task log line, then `HandOverRefusedError` (a
   `SpecRoutingError`, so 409, and auto-fix takes its queue item back). No
   record, no `delegated` status. The existing `run_delegation` parks the card.
   A resume after answered questions is retried by the checker on any start
   failure, with no end. So a refusal there ends the delivery: the answers are
   marked used, the card goes to the backlog, and nothing assigns again until
   someone presses Start.
4. **Dispatch.** `gh api PATCH` returns `.assignees[].login`. Without Copilot
   there, raise `AssignmentIgnoredError`: the route writes the task log and answers 502, or
   `fallback: true`, with that fixed text.
5. **Build here.** `PUT /api/tasks/{id}` accepts `metadata.enableDelegation`
   and writes it to both metadata files. `false` makes Start build locally.

## Alternatives rejected

- Re-read the issue in the web server, with no hub change: GitLab Duo assigns
  nobody, so a re-read shows nothing.
- Close delegation after a refusal, so the next Start builds here: a paid local
  build the user did not ask for, and no way to hand over again.
- Count only an explicit True: an unknown Duo answer would allow a second Duo
  workflow.

## Risks

- No live call was made. That `assignedActors` lists the bot rests on the
  published schema and on `gh` querying it. If neither field lists it, every
  delegation is refused while Copilot works, and turning delegation off then
  builds beside it. Check one real delegation right after the deploy.
- GitHub's Copilot documentation sends a `GraphQL-Features` header for agent
  options; this code sends none, as before. If assignment needs it, GitHub
  assigns nobody and the new check says so.
- A provider exception (timeout) after the provider accepted still records
  nothing. That is unchanged.
- Auto-fix does not retry a refused issue: the scan skips issues that already
  have a spec, and a refusal takes the queue item back. The task waits in the
  backlog until someone presses Start.
- After a planning Job (Kubernetes backend) the refusal is only in the task
  log, and the auto-fix queue item stays `planning`, as after any other
  failure there. Nothing is blocked; Start hands it over again.
- The answers of a refused resume stay in the task inbox, marked launched. A
  local build reads them; the next hand-over does not send them to the agent.
- No UI control for `enableDelegation` on an existing task; API only. The
  refusal text names the call.

## Verification

- **O1**: hub tests for each answer; `test_an_ignored_assignment_is_no_hand_over`,
  `test_an_unknown_answer_still_counts`,
  `test_dispatch_needs_copilot_among_the_assignees`.
- **O2**: the same tests check the 409 text and the task log.
- **O3**: the first test hands over a second time;
  `test_delegation_can_be_turned_off`.
- Also: `test_dispatch_route_says_why`, `test_auto_fix_takes_its_queue_item_back`,
  `test_a_refusal_after_the_planner_job_is_logged_once`,
  `test_a_refused_resume_is_not_retried`.
