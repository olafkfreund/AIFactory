---
status: approved
issue: 2421
intent: intent/2026-12-23-2421-handover-push-lease.md
---

# Spec: the hand-over to TFactory must not overwrite someone else's push

## Design

All in `apps/backend/pfactory/tfactory_client.py`, plus the route that maps the
two refusals. Decided by the manager on the owner's pre-approval of 2026-12-23.

**Recorded build commit** (`build_sha`, written by the build job). This step runs
first, for ordinary and adopted tasks. One `ls-remote`; no local fetch, no push.

| Head of the branch on origin | Ordinary task | Adopted pull request |
|---|---|---|
| is the recorded commit | hand it over (`source_sha` = it) | the same (as today) |
| is it, and the local branch has newer commits on top | push them (below) | hand over the recorded commit (as today) |
| is something else, or gone | push rules below | 409 |
| cannot be read | 502 | 502 |

Which wins: newer local work beats the record. It is the task's own later work,
for example a correction, and the recorded commit is its ancestor, so nothing
is lost. In every other case the record wins: the local branch is checked out,
older, diverged or absent. The local branch on the control plane is only a copy
there, and origin already holds the build.

**Push** (`_push_with_lease`).

- It reads the remote head right before the push. `_remote_tip` returns `None`
  when `ls-remote` fails or times out and `""` when the branch is absent.
- Ordinary task: a non-empty head is accepted only when it is reachable from the
  commit being pushed or from a commit the local branch's reflog holds
  (`git rev-list --count <remote> --not <sha> <reflog shas>` prints `0`). An
  unknown object is a git error, prints nothing and is refused.
- Adopted pull request: the rule is unchanged (the approved head, or an ancestor
  of the commit being pushed).
- The push is `--force-with-lease=refs/heads/<branch>:<head read>` in every case.
  An empty value means "must not exist yet".

**After the push** the head is read again.

| Head after the push | Result |
|---|---|
| the pushed commit | hand over |
| another commit, or gone although it existed | `RemoteBranchMoved` |
| unchanged, or still absent | `PushFailed` |
| unreadable, git reported success | `(url, None)`, as today |
| unreadable, git reported failure | `PushFailed` |

**Refusals.** Both are `ValueError`s with a fixed `detail` that names only the
branch. Raising matters: `(url, None)` would not stop the hand-over, because
`build_ingest_payload` then falls back to the branch name and sends it.

| Exception | Route | Automatic hand-over |
|---|---|---|
| `RemoteBranchMoved` (adopted has its own text: do not delete the branch) | 409 | `sent: false`, `remote_branch_moved` |
| `PushFailed` | 502, the code the route file already uses for upstream errors | `sent: false`, `push_failed` |

Neither writes or changes `tfactory_handoff.json`.

**Why a failed push stops.** TFactory fetches `source_branch` from origin
(`_add_spec_worktree` in its `task_control.py`) and its ingest does not pin the
checkout to `source_sha`. After a failed push it would test the older commit on
origin, or nothing. A project with no `origin` remote returns early and works as
before. There is no setting that switches this push off.

## Alternatives rejected

- Fast-forward the local branch to the recorded commit: `git fetch` by branch
  name could bring a foreign commit into the reflog, and it refuses a
  checked-out branch. Origin already has the commit, so no local ref is needed.
- Lease on the freshly read head only: protects a race of seconds, not the push
  made after the link was shown.
- Store the last pushed commit in a new file: only the job build records one.
- Pass the head the caller was shown to the route: needs an API change and does
  nothing for the automatic hand-over.
- Change `handover_commit` (the re-verify link of #2171): not needed. The link is
  offered only when the local commit equals the pull request head, and then that
  commit is what is sent. With an older local branch the link is not offered.

## Risks

- A task whose local branch was deleted and created again has lost the reflog.
  If the old branch is still on origin, the hand-over answers 409 where it used
  to overwrite. The text says to delete it on origin.
- A reflog entry expires after 90 days by default. The effect is a refusal.
- A foreign commit that AIFactory once pulled into the local branch and then
  dropped counts as the task's own.
- A local amend or rebase of the recorded commit is not a descendant of it. While
  origin still holds the record, the record is sent and the rewrite is not pushed.
- Ordinary job-built task with no local branch at all, and origin moved or gone:
  as before, the branch name is handed over and nothing is pushed or overwritten.
  TFactory then tests the head of the branch, which is what the pull request
  would merge. Refusing it would stop a second test after TFactory added its tests.
- The test run after a merge starts a hand-over too. If the branch still exists and
  GitHub (`gh pr update-branch`) or TFactory added a commit to it, that hand-over
  is now refused and only logged. Before, the added commit was overwritten.
- Ordinary task whose origin branch was deleted: the local branch is pushed again,
  even when it is older than the recorded build (today's behaviour).
- An LFS refusal still returns `(url, None)` (#1721, tested), so the branch name
  is handed over although this push did not happen.
- An adopted task with an unreadable origin answered 500; it now answers 502.
- A repository that is offline or refuses the token now gets no hand-over, where
  it got one that tested the wrong tree.

## Verification

- `apps/web-server/tests/test_handoff_push_lease.py`: 32 tests, local bare
  repositories only. The plan names them per outcome. On the old code 28 fail; the
  4 that pass guard behaviour that must not change.
- Every guard was removed one at a time on a copy; a test failed each time.
- The real Kubernetes job path is not exercised.
