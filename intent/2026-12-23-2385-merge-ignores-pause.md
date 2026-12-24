---
status: approved
issue: 2385
author: olafkfreund
---

# Intent: a paused task is not merged, pushed or given a pull request

## Problem

A task paused for a person (`needs_input`, `plan_review`, `approval_rejected`,
or a pause state that cannot be read) can still have its work published or
merged. Each case below was reproduced with a throwaway test that runs the
real route or service against a local git repository and a fake GitHub. None
was run against a live service.

- The automatic merge reads no pause. It merged a task paused before it
  started, and one paused while it waited for the review.
- When GitHub refuses that merge, the automatic path resolves the conflicts
  and force-pushes the branch, also for a paused task.
- Merging a pull request by its number merged the paused task's pull request,
  also when the pause state was unreadable.
- Create-pr checks the pause once. A pause set while it fetched or pushed did
  not stop the pull request being opened.
- The merger (run when a build completes, and by its sweep) also checks once.
  A pause set during its push did not stop the pull request being opened.

Read from code, not reproduced: the automatic path opens its pull request
with no pause check, pushes review fixes without one, and marks an adopted
draft pull request ready without one.

Separately, Recover accepts a readable `needs_input` or `plan_review` pause,
clears it and tries to restart the build (reproduced). See Open questions.

## Proposed outcome

- **O1.** The automatic path does not merge a task that is paused, including
  one paused after the pull request was opened or while GitHub credentials
  were prepared. The pull request stays open.
- **O2.** The automatic path and the merger do not push, open a pull request
  or mark one ready for a paused task. They skip and log the reason.
- **O3.** Merging by number answers 409 when the pull request belongs to a
  paused task, including one paused while credentials were prepared. This
  holds for every git provider the route serves.
- **O4.** Create-pr answers 409 and opens no pull request for a task paused at
  any time before the command that opens it, including during the push. A
  branch already pushed stays pushed.
- **O5.** An unreadable pause state counts as paused in O1 to O4.
- **O6.** Tasks that are not paused, and pull requests that belong to no task,
  behave as before.

## Affected users and systems

AIFactory web server: portal users who merge or create pull requests, MCP
clients (their create-pr and merge tools call these routes), and the
background completion, automatic merge and merger sweep.

## Constraints

- Keep the set of pause reasons and the existing 409 shape, as in #2363 and
  #2376.
- A refusal discards no work: branch, worktree and pull request stay.
- A background service skips and logs; it does not crash.
- No change to roles or access rules, no migration, no new setting.
- A pause set after the GitHub command has started cannot be stopped.

## Open questions

The owner accepted every recommendation below on 2026-12-23.

1. A pull request number is not stored with its task. It can only be matched
   through the pull request's head branch. What should merge by number do when
   it matches no task, several, or cannot be looked up?
   Recommendation: no task: merge as today. Several: refuse if any of them is
   paused. Lookup fails: refuse, because the pause cannot be ruled out.
2. When a task is paused while the automatic merge watches its pull request,
   should the watcher stop, or wait?
   Recommendation: wait, as for an unmet merge gate. Merge if the pause is
   lifted in time, otherwise leave the pull request for a person.
3. Should Recover refuse a readable `needs_input` or `plan_review` pause?
   Recommendation: no, keep today's behaviour and leave it out. A person
   presses Recover on purpose, and #2376 already kept it.
4. Should the command line (`run.py --merge`), run by a person in their own
   checkout, honour the pause? Not reproduced.
   Recommendation: no, out of scope.
5. Should the push of a finished build branch (the TFactory handoff and the
   build's own pushes) honour the pause? Not reproduced.
   Recommendation: no, out of scope. These deliver the build's branch for
   review; they neither merge nor open a pull request.
