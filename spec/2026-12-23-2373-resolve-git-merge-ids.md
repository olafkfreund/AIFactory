---
status: draft
issue: 2373
intent: intent/2026-12-23-2373-resolve-git-merge-ids.md
---

# Spec: resolve-git-merge finishes only this task's own conflicted merge

## Design

All code is in `apps/web-server/server/routes/worktree_merge.py`.

Two helpers come out of `resolve-conflicts`, unchanged in behaviour:

- `_task_paths(task_id)`: splits `project_id:spec_id`, checks the spec id and
  returns the project, spec and worktree paths, or the refusal body.
- `_finish_own_merge(...)`: resolves the unmerged files and commits, with
  `_require_own_merge` (pause and token) before every write.

`resolve-git-merge` is then, in this order:

1. `_task_paths`. A missing spec folder answers "not found".
2. `require_unpaused`.
3. Read `MERGE_HEAD` through `_git_path`. None: 409.
4. Read the merge driver pins (#1761).
5. Find the task branch with `resolve_work_ref`. `MERGE_HEAD` must be exactly
   the local tip (`refs/heads/<branch>`, what `/merge` merges) or the pushed tip
   (`refs/remotes/origin/<branch>`, what `resolve-conflicts` merges). Else 409.
6. `git ls-files --unmerged` must list something. Else 409. This leaves a
   stage-only merge, or one resolved by hand, for the person to commit.
7. Adopt the merge: `require_unpaused` again, then put a fresh
   `[resolve <token>]` on the first line of `MERGE_MSG`, replacing any older
   one. An earlier request then stops at its next write. A partly failed
   `resolve-conflicts` leaves its token behind, and this route is the retry.
8. `_finish_own_merge`.

The route's own loop, its task-worktree branch and its marker scan are deleted.
No new state, setting or lock. The frontend needs no change. `openapi.yaml`
changes only in this route's description, which comes from the docstring.

Decided by the manager under the owner's delegation of 2026-12-23: the
ownership rule (tip of this task's branch, project checkout, unmerged files
present) and the refusal of bare ids.

## Alternatives rejected

- Fix only the id parsing: switches on a route with no pause or ownership guard.
- Delete the route and ask the person to abort: loses resolutions already made,
  and the issue asks for the route to work.
- Resolve any open merge in the checkout: commits other people's merges.
- Finish any merge of this branch, unmerged or not: commits a stage-only merge
  the person kept open, with whatever they staged since.
- Compare with `resolve_work_ref`'s ref only: it prefers `origin/<branch>`, so
  it would refuse a merge that `/merge` itself opened from the local tip.
- Keep a second resolve loop: its guards would have to be copied and kept equal.

## Risks

- A conflicted merge of this branch that a person started by hand is finished
  and committed, with anything they staged in it. The request is explicit.
- A file edited by hand but not yet `git add`ed has no markers. It is staged as
  it is and committed. This keeps the edit.
- Changed here, in the loop both routes share: a conflicted file with no marker
  is no longer staged when one side is missing (modify/delete) or when it is
  still byte for byte our version (binary, `-merge`). It is reported as failed,
  so the person resolves it. Before, one side's change was dropped and the
  answer was success (reproduced). `resolve-conflicts` changes the same way.
  The `-merge` attribute case is not tested.
- A person who kept our version by editing, without `git add`, is also refused
  and has to `git add` it.
- When other files resolve and one is refused, nothing is committed but the
  answer says success with a `failed` list (existing). The web app then calls
  `/merge`. Read from the code: git refuses it while files are unmerged. Not run.
- A refused request can still run `git fetch`, through `resolve_work_ref`. That
  updates remote-tracking refs only.
- Inherited: if the final commit fails (for example a hook), the answer is
  still success with "commit failed" in the message. The files are then staged,
  so a retry answers "no unmerged files" and the person commits.
- If the task branch moved since the merge was opened, the route refuses it and
  the person has to abort.
- A person changing the checkout in a terminal between the checks and the write
  of `MERGE_MSG` is not locked out. The next guard reads the message again.
- Behaviour change: bare ids are refused.
- A repository with no conflicts left but a merge open now shows a 409 message
  in the web app instead of `Invalid task ID format`.

## Verification

- O1: `test_a_qualified_id_resolves_and_commits`, `test_the_named_project_is_used`,
  `test_a_bare_id_is_refused`.
- O2: `test_a_qualified_id_resolves_and_commits`,
  `test_a_linked_project_checkout_resolves`, `test_the_pushed_tip_is_accepted_too`,
  `test_an_earlier_token_is_replaced`.
- O3: `test_a_paused_task_is_refused_on_entry`,
  `test_a_pause_during_the_ai_step_stops_the_writes`, the `resolve-git-merge`
  cases of `test_an_unreadable_control_file_is_refused`.
- O4: `test_another_branch_is_refused`, `test_an_old_tip_of_the_branch_is_refused`,
  `test_a_clean_uncommitted_merge_is_refused`,
  `test_a_merge_resolved_by_hand_is_refused`,
  `test_a_merge_replaced_during_the_ai_step_is_left_alone`.
- O5: `test_no_merge_writes_nothing`.

- Markerless and non-ASCII cases:
  `test_a_conflict_without_markers_is_left_to_the_person`,
  `test_a_hand_edit_without_markers_is_staged`, `test_a_non_ascii_name_resolves`.
- Guards: `test_an_octopus_merge_is_refused`,
  `test_a_pause_before_the_merge_is_adopted_writes_nothing`.

Trial on a copy of `64266cb2`: the 21 files in the plan's Tests command passed,
398 tests. With the old route and the new test files, 26 failed and 120 passed.
