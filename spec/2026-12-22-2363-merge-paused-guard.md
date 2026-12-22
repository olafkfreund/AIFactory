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

- all three refuse on entry;
- `resolve-conflicts` checks again before it starts `git merge`, and again
  after the AI step, before the commit. If that last check refuses a merge this
  same request started, the merge is aborted so nothing of the task stays in
  the project checkout; only AI output that can be produced again is lost. A
  merge that was already in progress on entry is left alone;
- `resolve-git-merge` checks again after the AI step, before the commit, and
  leaves the merge it found (it did not start it);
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
- One check on entry only: the PR lookup and AI resolution take long enough for
  a task to pause in between.
- Return `success: false` instead of raising: the body would differ from
  create-pr, and in `resolve-git-merge` the surrounding `except Exception`
  would report success.
- Guard `apply-correction` with `paused_reason`: see above.

## Risks

- A short window remains between the last check and the write made by `gh` or
  `git`. Closing it needs a lock shared by every control writer; not done here.
- `read_control` treats an unreadable control file as not paused. Unchanged;
  create-pr behaves the same.
- A merge that stops with failed files stays in progress, as today.
- Merge paths outside `routes/worktree_merge.py` are not part of this task.

## Verification

- O1: route tests, three reasons: 409, no git, GitHub or branch lookup call.
- O2: tests that pause the task between entry and the write, on the PR path and
  on the local path: 409, base HEAD unchanged, `gh pr merge` not called.
- O3: entry tests for the three routes; late-pause tests for
  `resolve-conflicts` (HEAD unchanged, no `MERGE_HEAD`) and
  `resolve-git-merge` (HEAD unchanged, merge left).
- O4: unpaused local and PR merges succeed; the existing correction and
  question-guard tests pass unchanged.
