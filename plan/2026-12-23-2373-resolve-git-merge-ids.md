---
status: approved
issue: 2373
spec: spec/2026-12-23-2373-resolve-git-merge-ids.md
tiers:         # every implementation step
  1: "heavy - concurrency: moves the guarded writes and commit of resolve-conflicts"
  2: "heavy - concurrency and data loss: writes and commits in the project checkout"
  3: "light - generated description of one route"
reviewers:
  - agy     # plan review: heavy steps, a provider other than the writer
  - agy     # diff review: heavy steps, a provider other than the implementer
files:
  - apps/web-server/server/routes/worktree_merge.py
  - apps/web-server/tests/test_resolve_git_merge.py      # new
  - apps/web-server/tests/test_merge_paused_guard.py
  - apps/web-server/tests/test_keep_local_work.py
  - apps/web-server/openapi.yaml
  - intent/2026-12-23-2373-resolve-git-merge-ids.md
  - spec/2026-12-23-2373-resolve-git-merge-ids.md
  - plan/2026-12-23-2373-resolve-git-merge-ids.md
dependencies: []
---

# Plan: resolve-git-merge finishes only this task's own conflicted merge

`POST /{task_id}/worktree/resolve-git-merge` refuses every `project_id:spec_id`,
because it checks the whole id as a spec id. The code behind that check reads no
pause and no ownership, so the parsing is not fixed alone.

Decided by the manager under the owner's delegation of 2026-12-23: the route
finishes only a merge whose `MERGE_HEAD` is the current tip of this task's
branch, in the project checkout, and that still has unmerged files. Anything
else is refused with 409 and no file, index or commit is changed. Bare ids are refused, as in
`resolve-conflicts`.

Also: reuse the guards of `resolve-conflicts` (#2363). No new state, setting or
lock. Do not discard a person's edits or their merge. No frontend change. No
changelog line: entries are written at release.

Also in the shared loop: when a file is left over or the final commit fails,
the answer is 409 with the reason, not success. The web app goes on to `/merge`
on a success.

Accepted limits, not fixed here: a refused request can still run
`git fetch`; a merge of the local tip is accepted although origin has newer
work; a moved task branch means the person aborts; a person's own
conflicted merge of this branch is finished, with what they staged in it.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 A qualified task id is accepted and the named project is used | `test_a_qualified_id_resolves_and_commits`, `test_the_named_project_is_used`, `test_a_bare_id_is_refused` | pre-merge |
| O2 A conflicted merge of this task's branch is resolved and committed | `test_a_qualified_id_resolves_and_commits`, `test_a_linked_project_checkout_resolves`, `test_the_pushed_tip_is_accepted_too`, `test_an_earlier_token_is_replaced` | pre-merge |
| O3 A paused task answers 409 and no file, index or commit is changed, also when the pause lands during the AI step | `test_a_paused_task_is_refused_on_entry`, `test_a_pause_during_the_ai_step_stops_the_writes`, `test_an_unreadable_control_file_is_refused` | pre-merge |
| O4 Another merge, or one with no unmerged files, is refused and a replaced merge is not written to | `test_another_branch_is_refused`, `test_an_old_tip_of_the_branch_is_refused`, `test_a_clean_uncommitted_merge_is_refused`, `test_a_merge_resolved_by_hand_is_refused`, `test_a_merge_replaced_during_the_ai_step_is_left_alone`, `test_a_merge_replaced_during_the_branch_lookup_is_refused` | pre-merge |
| O5 With no merge open the route answers 409 and changes no file, index or commit | `test_no_merge_writes_nothing` | pre-merge |
| O6 A conflict without markers never drops one side; a non-ASCII name resolves | `test_a_conflict_without_markers_is_left_to_the_person`, `test_a_hand_edit_without_markers_is_staged`, `test_a_non_ascii_name_resolves` | pre-merge |
| O7 The answer is a success only if the merge is committed | `test_a_partly_resolved_merge_is_not_a_success`, `test_a_failed_commit_is_not_a_success` | pre-merge |

## Steps

Line numbers are at `64266cb2`. Paths are under `apps/web-server/`. Do not touch
the preview (`MERGE_HEAD` near line 338) or `abort-merge` (from line 2007):
#2372 owns those lines.

1. `server/routes/worktree_merge.py`: move two parts of
   `resolve_worktree_conflicts` (648-1123) into helpers above it, with no change
   in behaviour.
   - `_task_paths(task_id)`: the id parsing and path block (671-708). Returns
     `(project_path, spec_dir, worktree_path)` or the refusal dict.
   - `async _finish_own_merge(spec_dir, project_path, pins, token,
     worktree_branch, task_id)`: everything from `# Get list of conflicted
     files` (880) to the end of the function, moved verbatim. It gets its own
     `logger`. The `useAI` check above it stays in the route.
   → verify by `tests/test_merge_paused_guard.py` and
   `tests/test_keep_local_work.py` passing unchanged.
   Deps: none
   Traps: `_require_own_merge` must stay before every `git add`, file write and
   commit. ruff needs `# noqa: PLR0913` on the new signature.
   Skills: none
2. Same file, `resolve_git_merge_conflicts` (1658-1980): replace the whole body,
   keeping the two decorators and `require_task_access("member")`. In order:
   - `paths = _task_paths(task_id)`; return it if it is a dict. No spec folder:
     `{"success": False, "error": "Task <id> not found"}`.
   - `require_unpaused(spec_dir)`.
   - `pins = merge_driver_pins(project_path)`; `RuntimeError` returns `Could not
     read merge drivers (#1761)`.
   - `resolve_work_ref(..., spec_id=spec_dir.name,
     base_branch=current_branch(project_path))`; no branch is 409.
   - Only now, because the lookup can fetch and the merge can change meanwhile:
     `_git_path(project_path, "MERGE_HEAD").read_text().split()`;
     `FileNotFoundError` is 409 `no merge is in progress in the project
     checkout`.
   - `tips`: `[_commit_id(project_path, ref)]` for `refs/heads/<branch>` and
     `refs/remotes/origin/<branch>`, skipping `CalledProcessError`. If
     `MERGE_HEAD` (as a list) is not in `tips`: 409 `the merge in progress is
     not of this task's current branch; abort it first`.
   - If `_git_bytes(project_path, *pins, "ls-files", "--unmerged", "-z")` is
     empty: 409 `the merge has no unmerged files; commit or abort it yourself`.
   - `token = uuid.uuid4().hex`; read `MERGE_MSG` (`errors="surrogateescape"`,
     empty if missing); on the first line remove ` ?\[resolve [0-9a-f]{32}\]`;
     `require_unpaused(spec_dir)`; write the line back with
     ` [resolve <token>]` added, then the rest.
   - `return await _finish_own_merge(spec_dir, project_path, pins, token,
     branch, task_id)`.
   New docstring, which step 3 copies:
   "Finish a conflicted merge of this task's branch in the project checkout." /
   "Acts only when a merge is open there, MERGE_HEAD is the current tip of the
   task's branch and files are still unmerged. It resolves them with AI and
   commits. Anything else answers 409 and changes no file, index or commit."
   Add `import re` at the top and drop the local one in
   `_clean_conflict_markers`.
   Then, in `_finish_own_merge` (changes `resolve-conflicts` too):
   - list the conflicted files with `--name-only -z`, split on NUL,
     `errors="replace"`, so a non-ASCII name is not quoted;
   - `git --literal-pathspecs add -- <file>` in both places, so a name with a
     glob or a leading dash stages only itself;
   - files left over, a commit that exits non-zero, and an exception from it:
     `"success": False` with an `error` that says the merge is NOT committed;
   - in the no-marker branch, before `git add`, report the file as failed
     ("resolve this conflict by hand and run git add") if `ls-files -u` lacks stage 2 or 3, or
     `hash-object` of the working file equals the stage 2 blob
     (`_untouched_conflict`). Another hand edit is still staged.
   Tests, written first:
   - New `tests/test_resolve_git_merge.py`, reusing the fixtures of
     `test_merge_paused_guard.py`, with the tests named under Done when,
     plus `test_an_octopus_merge_is_refused` and
     `test_a_pause_before_the_merge_is_adopted_writes_nothing`.
   - `tests/test_merge_paused_guard.py`: delete
     `test_resolve_git_merge_still_refuses_qualified_ids` and its heading; add
     `resolve-git-merge` to the routes of
     `test_an_unreadable_control_file_is_refused`.
   - `tests/test_keep_local_work.py` (318-320): drop the bare-id URL override.
   → verify by the command under Tests.
   Deps: 1
   Traps: keep every check before the `MERGE_MSG` write. Never read
   `.git/MERGE_HEAD` as a literal path. Tests use a temporary `HOME`.
   Skills: none
3. `openapi.yaml`, `/api/tasks/{task_id}/worktree/resolve-git-merge`: run
   `APP_DISABLE_AUTH=true python scripts/generate-openapi-spec.py` with a
   temporary `HOME`; only this description may change.
   → verify by `git diff --stat apps/web-server/openapi.yaml`: one hunk.
   Deps: 2
   Traps: CI does not regenerate this file.
   Skills: none

## Tests

From `apps/web-server`, with a temporary `HOME`:

`python -m pytest --asyncio-mode=auto tests/test_resolve_git_merge.py tests/test_merge_paused_guard.py tests/test_keep_local_work.py tests/test_merger.py tests/test_merger_routes.py tests/test_task_branch.py tests/test_resolve_conflicts_reads_the_commit.py tests/test_refused_merge_is_not_http_200.py tests/test_resolve_uncommitted_keeps_changes.py tests/test_worktree_tools_extraction.py tests/test_openapi_root_route.py tests/test_approve_existing_pr.py tests/test_approve_fetches_branch.py tests/test_discard_message_matches_fields.py tests/test_merge_worktree_logger.py tests/test_no_worktree_head_as_branch.py tests/test_route_refusals_are_not_http_200.py tests/test_semantic_conflicts_read_the_pushed_work.py tests/test_spec_id_path_traversal.py tests/test_task_status_writer.py tests/test_worktree_branch_as_truth.py`

Expected: all pass. `ruff check` and `ruff format --check` pass on the changed
files.

## Rollback

Revert the commit. No data or setting changes; the route refuses every
qualified id again.

## Deviations

- Step 1: `_finish_own_merge` has no `task_id` argument; nothing used it.
- Step 2: a missing `MERGE_MSG` is refused with 409, not read as empty: it means
  the merge was aborted or committed since the checks. Test:
  `test_a_merge_aborted_before_it_is_adopted_writes_nothing`.

## Evidence

- 1: `pytest` test_merge_paused_guard.py and test_keep_local_work.py → passed
- 2 red: `pytest apps/web-server/tests/test_resolve_git_merge.py` with the two changed guard files on the old route → 30 failed, 120 passed
- 2 red: `pytest apps/web-server/tests/test_resolve_git_merge.py -k "branch_lookup or partly or failed_commit"` on the version before the agy review → 3 failed
- 2: `pytest` over the 21 files named under Tests → 402 passed
- 3: apps/web-server/openapi.yaml
- O1: `pytest apps/web-server/tests/test_resolve_git_merge.py -k "qualified_id or named_project or bare_id"` → passed
- O2: `pytest apps/web-server/tests/test_resolve_git_merge.py -k "linked_project or pushed_tip or earlier_token"` → passed
- O3: `pytest apps/web-server/tests/test_resolve_git_merge.py -k "paused or pause_during"` → passed
- O4: `pytest apps/web-server/tests/test_resolve_git_merge.py -k "another_branch or old_tip or clean_uncommitted or by_hand or replaced"` → passed
- O5: `pytest apps/web-server/tests/test_resolve_git_merge.py -k test_no_merge_writes_nothing` → passed
- O6: `pytest apps/web-server/tests/test_resolve_git_merge.py -k "without_markers or non_ascii"` → passed
- O7: `pytest apps/web-server/tests/test_resolve_git_merge.py -k "partly_resolved or failed_commit"` → passed

## Review triage

Two read-only reviewers in the planning workflow, not the agy review:

- Binary conflict committed with our side, task change lost: fixed (step 2).
- Modify/delete staged silently: fixed by the same guard.
- Non-ASCII name never resolves: fixed with `-z`.
- Octopus check and second pause check untested: two tests added; each fails
  when its guard is removed.
- Ten related test files missing from Tests: added.
- "Nothing is written" untrue because of `git fetch`: reworded.

- agy-plan r1: 6 findings
- agy-plan r1 F1 [blocker] a merge replaced during the branch lookup is adopted => fixed (a6e552e0)
- agy-plan r1 F2 file name and MERGE_MSG encoding => rejected: MERGE_MSG is already written back with surrogateescape; a name that is not UTF-8, or one from the fallback listing, is reported as not found and nothing is committed
- agy-plan r1 F3 a partly resolved merge answers success => fixed (a6e552e0)
- agy-plan r1 F4 pathspec edge cases and the wording of the refusal => fixed (a6e552e0)
- agy-plan r1 F5 a stale local branch is accepted => rejected: /merge opens merges from the local tip, so refusing it would block them; now a listed limit
- agy-plan r1 F6 a line number slip => rejected: line numbers are at a fixed commit and the block is named
- agy-diff r1: 2 findings
- agy-diff r1 F1 a merge aborted just before it is adopted gets a new MERGE_MSG => fixed (apps/web-server/tests/test_resolve_git_merge.py)
- agy-diff r1 F2 the spec lists the MERGE_HEAD read before the lookup => rejected: the approved plan and the spec's risks have the right order, and the spec is locked
