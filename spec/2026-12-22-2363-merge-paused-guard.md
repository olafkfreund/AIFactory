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

- `resolve-conflicts` and `resolve-uncommitted` refuse a paused task on entry;
- `resolve-conflicts` only writes to, or commits, a merge whose `MERGE_HEAD` is
  the requested task's branch head and no other branch's head (two tasks
  cannot be told apart there, so it fails closed; the merge route is not
  affected). It remembers the value it checked (or that there was none);
- after every AI await, before the result is written, before each `git add`
  that follows no await, and before every `git commit`, the task must still be
  unpaused, the same ownership test must hold and `MERGE_HEAD` must be
  unchanged. A stale answer is neither written nor committed;
- `resolve-conflicts` also checks the pause directly before it starts
  `git merge`;
- a refusal undoes nothing: a merge left in progress stays, and the existing
  `abort-merge` route clears it;
- `resolve-uncommitted` commits nothing, so the entry check is enough; the
  merge route checks again. It now takes its project from the qualified task
  id: with the same spec id in two projects it used the first one, and would
  have read the wrong control file;
- `resolve-git-merge` is not changed: it refuses every HTTP request today,
  because its id barrier rejects the qualified id that the access check
  requires. A test pins that; fixing it, with these checks, is a follow-up.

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
- Fix `resolve-git-merge`'s id parsing and guard it: it would switch on a commit
  path that does not work today, which the issue does not ask for.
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
- A task branch that moves after its merge started, or a commit that two
  branch names share, is refused by `resolve-conflicts`. `abort-merge` clears
  the merge; the merge route still merges such a branch.
- A `git commit` made in the project checkout by something other than these
  routes would still conclude a merge in progress.
- Merge paths outside `routes/worktree_merge.py` are not part of this task.

## Verification

- O1: route tests, three reasons: 409, no git, GitHub or branch lookup call.
- O2: tests that pause the task between entry and the write, on the PR path and
  on the local path: 409, base HEAD unchanged, `gh pr merge` not called.
- O3: entry tests for `resolve-conflicts` and `resolve-uncommitted`, including
  two projects sharing a spec id; late-pause tests before each commit (409,
  HEAD unchanged, merge left); two-task tests where task B's request does not
  commit task A's merge; the pinned refusal of `resolve-git-merge`.
- O4: unpaused local and PR merges succeed; the existing correction and
  question-guard tests pass unchanged.
