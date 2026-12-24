---
status: draft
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
commit pushed by someone else is lost. Decided by the manager on the owner's
pre-approval of 2026-12-23:

- The hand-over reads the remote head right before the push. An ordinary task
  accepts it only when it is reachable from the commit being pushed or from the
  local branch's reflog. An adopted pull request keeps its rule (approved head,
  or an ancestor of the commit being pushed).
- The push always names that value: `--force-with-lease=refs/heads/<branch>:<sha>`
  (empty value: the branch must not exist). Never a bare lease.
- A refusal raises an exception. It must not return `(url, None)`:
  `build_ingest_payload` then falls back to the branch name and hands over anyway.
- Callers: the route answers 409; the automatic hand-over after a build and the
  PR endgame re-test (both `maybe_auto_handoff_tfactory`) return
  `sent: false` and leave `tfactory_handoff.json` as it is. Corrections and
  `send_fix_completed` do not use this push.
- The frontend does not call the route, so nothing changes there.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 a foreign commit survives the hand-over | moved-remote, between-read-and-push and adopted tests | pre-merge |
| O2 409 with a fixed text, nothing sent, record unchanged | route and automatic hand-over tests | pre-merge |
| O3 new branch, own rebase and deleted branch still push | the three push tests | pre-merge |

## Steps

1. `apps/backend/pfactory/tfactory_client.py` and
   `apps/web-server/tests/test_handoff_push_lease.py` (new). Write the tests
   first (local bare repositories only) and see 13 of 16 fail. Then:
   - `_remote_tip` (line 320): run `ls-remote` itself and return `None` when it
     fails, `""` when the branch is absent.
   - Before `handover_commit` (line 371) add `class RemoteBranchMoved(ValueError)`
     with `.detail`: "Not pushed: origin/<branch> is not where this task left it.
     Bring the commits of origin/<branch> into the task's local branch, or delete
     it on origin if it is an old attempt, then send to TFactory again." With `adopted=True` the text is: "Not pushed: origin/<branch>,
     the branch of this pull request, is no longer at the approved commit (changed
     or deleted). Do not delete it. Restore it if it was deleted, or have the task
     approved again on the pull request's present head."
   - Add `_task_had_commit(repo, branch, commit, sha)`: true when `commit == sha`;
     else reflog with
     `git log -g --format=%H refs/heads/<branch> --`, then
     `git rev-list --count <commit> --not <sha> <reflog> --` equals `"0"`.
   - `_git_info_and_push` (line 406): adopted recorded-build path (about line
     432): a tip that was read (moved or deleted) and differs from the recorded commit
     raises.
   - Around line 491: always read `remote_before`; on `None` log and return
     `(url, None)` without pushing; apply the adopted or the ordinary rule and
     raise. Ordinary rule only: when `remote_before` is the recorded build commit,
     first try `git fetch --no-tags -- <url> refs/heads/<b>:refs/heads/<b>` (fast-
     forward only); on success set `sha = remote_before`. Push with
     `--force-with-lease=refs/heads/{build_branch}:{remote_before}` (this replaces
     both `--force` and the bare lease).
   - After the push: a non-empty `remote_tip` that is neither `sha` nor
     `remote_before` raises.
   - `except RemoteBranchMoved` before the broad `except` (line 541): log the
     branch name only and re-raise.
   - `maybe_auto_handoff_tfactory` (line 1617): catch it before the broad
     `except` and return `sent: false`, `reason: remote_branch_moved`, `detail`;
     write no marker.
   - `tests/test_tfactory_handoff_gitinfo.py`: the two refusal assertions now
     expect `RemoteBranchMoved` (contract change: a refusal no longer returns
     `(url, None)`). `tests/test_lfs_push_sites.py`: the push is now two calls
     after the LFS upload, because the remote head is read in between.
   → verify by the tests in `## Tests`.
   Deps: none
   Traps: never log or return the push URL; `_git_stdout` returns "" on a git
   error, so the reachability test must compare with "0".
   Skills: none
2. `apps/web-server/server/routes/execution.py:985-1041`: catch
   `RemoteBranchMoved` around `build_ingest_payload` and raise
   `HTTPException(409, detail=moved.detail) from None`; say so in the docstring.
   Regenerate `apps/web-server/openapi.yaml` with
   `APP_DISABLE_AUTH=true python scripts/generate-openapi-spec.py` → verify that
   the diff is the description of this route only.
   Deps: 1
   Traps: no `str(exc)` in an HTTP answer (banned constructs gate).
   Skills: none
3. `CHANGELOG.md`, Unreleased, Fixed: one line for the hand-over, including the
   recreated-branch case → verify by reading it.
   Deps: 2
   Traps: none
   Skills: none

## Post-merge

None.

## Tests

From `apps/web-server`, with a temporary HOME:
`pytest tests/test_handoff_push_lease.py tests/test_handoff_tfactory_route.py tests/test_w2_approved_branch_handoff.py tests/test_trusted_contract_merge.py tests/test_tenancy.py tests/test_pr_endgame_merge_gate.py ../backend/pfactory --asyncio-mode=auto`
→ all pass (320 in the trial).

From the repository root:
`pytest tests/test_tfactory_handoff_gitinfo.py tests/test_lfs_push_sites.py tests/test_git_argv_credential_backend.py tests/test_tfactory_auto_handoff.py tests/test_subtask_queue_agreement.py tests/audit/test_task_action_audit.py --asyncio-mode=auto`
→ all pass (82 in the trial).

`ruff check` and `ruff format --check` clean.

## Rollback

Revert the commit. No data or setting changes.

## Deviations

None yet.

## Evidence

## Review triage
