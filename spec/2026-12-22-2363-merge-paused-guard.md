---
status: draft
issue: 2363
intent: intent/2026-12-22-2363-merge-paused-guard.md
---

# Spec: a paused task is not merged

## Design

One helper in `server/services/question_guards.py`:

```python
def require_unpaused(spec_dir: Path) -> None:
    if reason := paused_reason(read_control(spec_dir)):
        raise HTTPException(status_code=409, detail=f"task is paused: {reason}")
```

It is called at two kinds of point: on entry, before the route touches git or
GitHub, and again immediately before a write that follows slow work.

Merge route (`routes/worktree_merge.py`, `merge_worktree`):

- on entry, right after the spec directory is found, so no fetch, blocker-file
  removal or GitHub call happens for a paused task;
- pull request path: inside `services/approval.merge_pull_request`, after the
  PR lookup (network calls) and before `gh pr merge`. The same check covers
  the "already merged" answer, so a paused task is not marked `done`;
  `spec_dir` becomes a required argument (its one caller passes it);
- local path: directly before `git merge`.

Resolve routes, same module:

- all three refuse a paused task on entry;
- `resolve-conflicts` and `resolve-git-merge` can resume a merge they did not
  start: today they take any `MERGE_HEAD` in the project checkout, whichever
  task it came from. They now refuse (409) unless it is the requested task's
  branch head, and also when a branch with another name points at that commit
  (two tasks cannot be told apart there, so fail closed; `abort-merge` and a
  new `resolve-conflicts` recover). A request that starts its own merge is
  merging its own branch head, as the merge route would;
- both read `MERGE_HEAD` once, check ownership on that value and remember that
  same value (or that there was none). It is never read again as the baseline,
  so a merge swapped in after the check cannot become it.
  After every AI await, before the result is written, before each `git add`
  that follows no await, and directly before every `git commit`, the task must still be unpaused and `MERGE_HEAD` unchanged. This
  covers a pause, and a merge aborted or replaced while the AI was working, so a
  stale answer is neither written nor committed;
- `resolve-git-merge` may commit in the task's own checkout instead of the
  project checkout. The same pause and unchanged checks apply there; the
  ownership check does not;
- `resolve-conflicts` also checks the pause directly before it starts
  `git merge`;
- a refusal undoes nothing: a merge left in progress stays, no other task's
  request can commit it through these routes, and the existing `abort-merge`
  route clears it;
- `resolve-uncommitted` commits nothing, so the entry check is enough; the
  merge route checks again.

`apply-correction` gets no new guard:

- it merges nothing;
- routes that start an agent (start, recover, and this one) hold on
  `require_approval_clear`, which it already calls; `paused_reason` is used
  where work is published (create-pr, the merger);
- for `approval_rejected` a correction is the awaited action: a confirmed call
  closes the rejection and retries (#2178). A `paused_reason` guard would break
  that;
- the route and the in-pod fixer do not otherwise write control state, so a
  task in `needs_input` or `plan_review` stays paused and stays refused by
  merge.

## Alternatives rejected

- Guard only the merge route: `resolve-conflicts` would still merge and commit
  a paused task's branch.
- One check on entry only: the PR lookup, the branch fetch and AI resolution
  take long enough for a task to pause in between.
- Abort the merge when the late check refuses: while the AI step is awaited the
  merge in the checkout can be aborted and replaced, so the abort could destroy
  someone else's. Leaving it loses nothing.
- Return `success: false` instead of raising: the body would differ from
  create-pr, and in `resolve-git-merge` the surrounding `except Exception`
  would report success.
- Guard `apply-correction` with `paused_reason`: see above.

## Risks

- A short window remains between the last check and the write made by `gh` or
  `git`. Closing it needs a lock shared by every control writer; not done here.
- `read_control` treats an unreadable control file as not paused. Unchanged;
  create-pr behaves the same.
- A merge left in progress (failed files, as today, or a late refusal) blocks
  other local merges into the checkout until `abort-merge`.
- A task branch that moves after its merge started is refused by the ownership
  check; `abort-merge` and a new attempt clear it.
- A `git commit` made in the project checkout by something other than these
  routes would still conclude a merge in progress.
- Merge paths outside `routes/worktree_merge.py` are not part of this task.

## Verification

- O1: route tests, three reasons: 409, no git, GitHub or branch lookup call.
- O2: tests that pause the task between entry and the write, on the PR path and
  on the local path: 409, base HEAD unchanged, `gh pr merge` not called.
- O3: entry tests for the three routes; late-pause tests before each commit
  (409, HEAD unchanged, merge left); a two-task test where task B's request
  does not commit task A's merge.
- O4: unpaused local and PR merges succeed; the existing correction and
  question-guard tests pass unchanged.
