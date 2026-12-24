---
status: approved
issue: 2421
spec: spec/2026-12-23-2421-handover-push-lease.md
tiers:
  1: "heavy — guards a force push against concurrent pushes; a mistake loses commits"
  2: "standard — route error mapping and its API description"
  3: "light — one changelog line"
reviewers:
  - agy (plan) # a step is heavy; Codex is paused
  - agy (diff) # the finished branch; Codex is paused
files:
  - apps/backend/pfactory/tfactory_client.py
  - apps/web-server/server/routes/execution.py
  - apps/web-server/openapi.yaml
  - apps/web-server/tests/test_handoff_push_lease.py
  - tests/test_tfactory_handoff_gitinfo.py
  - tests/test_lfs_push_sites.py
  - CHANGELOG.md
  - intent/2026-12-23-2421-handover-push-lease.md
  - spec/2026-12-23-2421-handover-push-lease.md
  - plan/2026-12-23-2421-handover-push-lease.md
dependencies: []
---

# Plan: the hand-over to TFactory must not overwrite someone else's push

Today the hand-over pushes `aifactory/<spec>` with `git push --force`, so a
commit pushed by someone else is lost. TFactory tests what origin holds, so a
push that fails must also stop the hand-over.

Decided by the manager on the owner's pre-approval of 2026-12-23:

- If the head of the branch on origin equals the recorded build commit
  (`build_sha`), hand over exactly that commit. No fetch, no push.
- Exception: an ordinary task whose local branch has newer commits on top of that
  commit pushes them. Newer own work wins; an older, diverged, checked-out or
  absent local branch loses to the record.
- An adopted pull request with a record never pushes (as today).
- Otherwise read the remote head right before the push. An ordinary task accepts
  it only when it is reachable from the pushed commit or from the local branch's
  reflog. An adopted pull request keeps its rule (approved head, or an ancestor).
- The push always names that value: `--force-with-lease=refs/heads/<branch>:<sha>`
  (empty value: the branch must not exist). Never a bare lease.
- After the push, a branch that is gone or at another commit than before and than
  ours raises `RemoteBranchMoved` (409). A failed push or an unreadable head
  raises `PushFailed` (502). Both send nothing and write no marker.
- A project with no `origin` remote behaves as today. An LFS refusal behaves as
  today (#1721).
- Callers: the route maps the two exceptions; the automatic hand-over after a
  build and the PR endgame re-test (both `maybe_auto_handoff_tfactory`) return
  `sent: false`. The frontend does not call the route.

## Done when

All tests are in `apps/web-server/tests/test_handoff_push_lease.py`.

| Outcome | Proven by | When |
|---|---|---|
| O1 a foreign commit survives the hand-over | `test_route_answers_409_when_the_remote_moved`, `test_push_between_the_read_and_the_push_is_refused`, `test_branch_deleted_between_the_read_and_the_push_is_refused`, `test_adopted_branch_that_moved_is_refused_as_moved`, `test_foreign_commit_on_the_recorded_build_is_refused` | pre-merge |
| O2 409 with a fixed text, nothing sent, record unchanged | `test_route_answers_409_when_the_remote_moved`, `test_auto_handoff_reports_the_refusal_and_keeps_the_marker` | pre-merge |
| O3 new branch, own rebase and deleted branch still push | `test_new_branch_is_pushed_and_can_be_pushed_again`, `test_rebase_of_own_commits_is_pushed`, `test_deleted_remote_branch_is_created_again` | pre-merge |
| O4 a failed push sends nothing | `test_route_answers_502_when_the_push_fails`, `test_auto_handoff_reports_a_failed_push_and_keeps_the_marker`, `test_unreadable_remote_sends_nothing`, `test_timeout_sends_nothing`, `test_push_that_cannot_be_read_back`, `test_remote_tip_tells_a_failed_read_from_no_branch` | pre-merge |
| O5 the recorded commit is handed over; newer local work is pushed | `test_recorded_build_on_origin_is_handed_over_as_it_is`, `test_newer_local_work_on_the_recorded_build_is_pushed` | pre-merge |

## Steps

1. `apps/backend/pfactory/tfactory_client.py` and
   `apps/web-server/tests/test_handoff_push_lease.py` (new). Write the tests
   first (local bare repositories only; see Done when) and see 28 of 32 fail.
   Then:
   - `_remote_tip`: run `ls-remote` itself. Return `None` when it fails or times
     out, `""` when the branch is absent.
   - Before `handover_commit` add:
     - `RemoteBranchMoved(ValueError)` with `.detail`: "Not pushed: origin/<branch>
       is not where this task left it. Bring the commits of origin/<branch> into
       the task's local branch, or delete it on origin if it is an old attempt,
       then send to TFactory again." With `adopted=True`: "Not pushed:
       origin/<branch>, the branch of this pull request, is no longer at the
       approved commit (changed or deleted). Do not delete it. Restore it if it
       was deleted, or have the task approved again on the pull request's present
       head."
     - `_task_had_commit(repo, branch, commit, sha)`: true when `commit == sha`;
       else read `git log -g --format=%H refs/heads/<branch> --` and require
       `git rev-list --count <commit> --not <sha> <reflog> --` to print `0`.
     - `PushFailed(ValueError)` with `.detail`: "Not sent: the push of <branch> to
       origin failed, or origin could not be read. Check the access to the
       repository and the network, then send to TFactory again."
     - `_is_ancestor(repo, old, new, env=None)`: `git merge-base --is-ancestor`.
     - `_recorded_hand_over(spec_dir, spec_id, adopted)`: returns
       `(url, branch, sha)` or `None` ("push the local branch"), per the first
       table in the spec. No record: `None`. No origin URL: `(None, None, "")`
       for adopted, else `None`. Unreadable head: raise `PushFailed`. Another
       head: adopted raises `RemoteBranchMoved`, ordinary returns `None`. Head
       equal: ordinary returns `None` when the local commit differs and has the
       record as ancestor; else `(url, branch, record)`.
     - `_push_with_lease(repo, (push_url, env), branch, sha, adopted)`: read the
       head (`None`: `PushFailed`), apply the adopted or ordinary rule, push with
       the explicit lease (a push timeout counts as failure), read the head
       again, and follow the second table in the spec. Returns False only for
       "git succeeded, head unreadable".
   - `_git_info_and_push`: add `handed: list[str] | None = None`. Replace the
     adopted recorded block with `_recorded_hand_over`; append its commit to
     `handed` when a branch is returned. Replace the push and the check after it
     with `_push_with_lease`. Re-raise both exceptions before the broad `except`.
     Update the docstring. The helpers keep it inside the ruff limits.
   - `build_ingest_payload`: its two plain `ValueError`s for an adopted branch that is
     not confirmed become `PushFailed` (not confirmed, or unreadable) and
     `RemoteBranchMoved` (elsewhere or gone). Set `source_sha` from `handed` after the
     local branch set it. Always pass `adopted` and a `handed` list. When the
     list is filled, set `payload["source_sha"]` from it.
   - `maybe_auto_handoff_tfactory`: catch both before the broad `except`; return
     `sent: false`, `reason` (`remote_branch_moved` or `push_failed`), `detail`;
     write no marker.
   - `tests/test_tfactory_handoff_gitinfo.py`: the two refusal assertions expect
     `RemoteBranchMoved`. Two tests with a fake `github.com` remote patch
     `_push_with_lease` to return True; they are about the branch name, and a
     failed push now raises.
   - `tests/test_lfs_push_sites.py`: the push is now two calls after the LFS
     upload, because the remote head is read in between.
   red: `pytest apps/web-server/tests/test_handoff_push_lease.py --asyncio-mode=auto`
   → 28 failed, 4 passed before the change; 32 passed after it.
   Deps: none
   Traps: never log or return the push URL; `_git_stdout` returns "" on a git
   error, so the reachability test compares with "0". Set
   `GIT_ALLOW_PROTOCOL=file` when running tests, so none reaches the network.
   Skills: none
2. `apps/web-server/server/routes/execution.py`, `handoff_to_tfactory`: catch
   `RemoteBranchMoved` around `build_ingest_payload` and raise 409, catch
   `PushFailed` and raise 502, both with `detail=<exception>.detail` and
   `from None`. Say both in the docstring. Renew the generated files:
   - `apps/web-server/openapi.yaml`:
     `APP_DISABLE_AUTH=true python scripts/generate-openapi-spec.py` with a
     temporary HOME. The diff is this route's description only.
   - Autonomy matrix (it cites file line numbers):
     `python scripts/gen_autonomy_matrix.py --check`. If it reports stale output,
     run it without `--check`, commit what it wrote and add those files to
     `files:`. In the trial it was current.
   → verify by `test_route_answers_409_when_the_remote_moved`,
   `test_route_answers_502_when_the_push_fails` and both checks above.
   Deps: 1
   Traps: no `str(exc)` in an HTTP answer (banned constructs gate).
   Skills: none
3. `CHANGELOG.md`, Unreleased, Fixed: one entry covering 409, the recreated
   branch, 502 / `push_failed` and the recorded commit → verify by reading it.
   Deps: 2
   Traps: none
   Skills: none

## Post-merge

None.

## Tests

Use a temporary HOME and `GIT_ALLOW_PROTOCOL=file`. Run each group by itself.

- From the repository root, the web-server tests that touch this code:
  `pytest $(grep -rlE "tfactory_client|handoff_to_tfactory|maybe_auto_handoff|lfs_upload" apps/web-server/tests --include=test_*.py) --asyncio-mode=auto`
  → 630 passed, 1 skipped (old code without the new file: 598 passed, 1 skipped).
- The same for `tests/` → 302 passed (old code: 302 passed).
- From `apps/backend`: the same for `pfactory/` → 91 passed (old code: 91).
- `ruff check` and `ruff format --check` on the changed Python files → clean.

## Rollback

Revert the commit. No data or setting changes.

## Deviations

- Step 1: the new test file is `tests/test_handoff_push_lease.py`, not
  `apps/web-server/tests/test_handoff_push_lease.py`. The strict ratchet counts
  every finding in new files under `apps/web-server`, tests included; it does not
  cover `tests/`.
- Files added: `tests/test_handoff_push_lease.py`.

## Evidence

- 1 red: `pytest tests/test_handoff_push_lease.py` with the old handoff code → 28 failed, 4 passed
- 1: `pytest tests/test_handoff_push_lease.py tests/test_tfactory_handoff_gitinfo.py tests/test_lfs_push_sites.py` → 53 passed
- 1: `pytest` on the 40 root test files about the hand-over → 728 passed
- 1: `each of 20 guards removed alone, on a copy` → at least one test fails for each
- 2 red: `pytest tests/test_handoff_push_lease.py -k route` with the old route → failed
- 2: `pytest` on the 30 web server test files about the hand-over → 1034 passed, 1 skipped
- 3: CHANGELOG.md
- O1: `pytest tests/test_handoff_push_lease.py -k "moved or refused"` → passed within the 53
- O2: `pytest tests/test_handoff_push_lease.py -k "409 or marker"` → passed within the 53
- O3: `pytest tests/test_handoff_push_lease.py -k "new_branch or rebase or deleted_remote"` → passed within the 53
- O4: `pytest tests/test_handoff_push_lease.py -k "502 or failed_push or sends_nothing or read_back"` → passed within the 53
- O5: `pytest tests/test_handoff_push_lease.py -k recorded` → passed within the 53

## Review triage

- agy-plan r1: 5 findings
- agy-plan r1 F1 [blocker] The fetch by branch name can take in a foreign commit => fixed (e78c395fb3)
- agy-plan r1 F2 [blocker] A branch deleted between read and push still looks sent => fixed (e78c395fb3)
- agy-plan r1 F3 Builds of a separate job are refused when the branch is checked out or diverged => fixed (e78c395fb3)
- agy-plan r1 F4 The tests are not named per outcome => fixed (e78c395fb3)
- agy-plan r1 F5 The fetch does not name the authenticated URL => fixed (e78c395fb3)
- agy-plan r2: 5 findings
- agy-plan r2 F1 With no local branch and origin moved, the branch name is still handed over => rejected: today's behaviour; nothing is overwritten, TFactory tests the head the pull request would merge, and a refusal would stop a second test after TFactory added its tests (named in the spec)
- agy-plan r2 F2 Adopted pull requests still end in a plain ValueError => fixed (e78c395f)
- agy-plan r2 F3 The test run after a merge can now be refused => fixed (e78c395f)
- agy-plan r2 F4 The order in which source_sha is set => fixed (e78c395f)
- agy-plan r2 F5 A refusal by the LFS check still hands over the branch name => rejected: behaviour of #1721 with its own test, named under Risks
- agy-diff r1: 2 findings
- agy-diff r1 F1 One test accepts either refusal => fixed (4f27dd89)
- agy-diff r1 F2 Some refusals are not logged => fixed (4f27dd89)
