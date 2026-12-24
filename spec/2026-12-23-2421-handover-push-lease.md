---
status: draft
issue: 2421
intent: intent/2026-12-23-2421-handover-push-lease.md
---

# Spec: the hand-over to TFactory must not overwrite someone else's push

## Design

All in `apps/backend/pfactory/tfactory_client.py`, `_git_info_and_push`, the only
push the hand-over makes. Decided by the manager on the owner's pre-approval of
2026-12-23.

- Right before the push it reads the remote head (`_remote_tip`). `_remote_tip`
  now returns `None` when `ls-remote` fails and `""` when the branch is absent.
  On `None` nothing is pushed and no refusal is raised.
- Ordinary task: a non-empty remote head is accepted only when it is reachable
  from the commit being pushed or from a commit the local branch's reflog holds
  (`git rev-list --count <remote> --not <sha> <reflog shas>` prints `0`). An
  unknown object is a git error, prints nothing and is refused.
- Packed path: a later build Job can push past the control plane's older local
  ref. When the remote head is the recorded build commit (`build_sha`) and is
  not reachable as above, the local ref is fast-forwarded with
  `git fetch <url> <ref>:<ref>` and that commit is handed over. Git refuses a
  diverged or checked-out ref, and the refusal stays.
- Adopted pull request: the rule is unchanged (the approved head, or an ancestor
  of the commit being pushed).
- The push is `--force-with-lease=refs/heads/<branch>:<remote head read>` for
  every case. An empty value means "must not exist yet".
- A refusal raises `RemoteBranchMoved` (a `ValueError`) with a fixed `detail`
  that names the branch. An adopted pull request has its own text, which says
  not to delete the branch. So does a rejected push where the remote then holds
  neither the old nor the new commit, and the adopted packed path when origin no
  longer holds the recorded build commit (moved or deleted).
- The route answers 409 with `detail`. The automatic hand-over returns
  `{"sent": false, "reason": "remote_branch_moved", "detail": ...}` and leaves
  `tfactory_handoff.json` as it is.

Raising matters: returning `(url, None)` would not stop the hand-over, because
`build_ingest_payload` then falls back to the branch name and sends it anyway.

## Alternatives rejected

- Lease on the freshly read head only: protects a race of seconds, not the push
  made after the link was shown.
- Store the last pushed commit in a new file: only the packed build records one
  (`build_sha`). It is used only for the fast-forward above, never to push
  an older commit over it.
- Pass the head the caller was shown to the route: needs an API change and does
  nothing for the automatic hand-over.

## Risks

- A task whose local branch was deleted and created again (a discarded build,
  then a rebuild) has lost the reflog. If the old branch is still on origin, the
  hand-over now answers 409 where it used to overwrite. The text says to delete
  it on origin.
- A reflog entry expires after 90 days by default. The effect is a refusal,
  never an overwrite.
- A foreign commit that AIFactory once pulled into the local branch and then
  dropped counts as the task's own.
- A failed `ls-remote` keeps today's behaviour for a failed push: an ordinary
  task is handed over with the branch name and the local commit, although
  nothing was pushed; an adopted task ends in the existing unhandled error.

## Verification

- O1: `tests/test_handoff_push_lease.py`: moved remote (fetched or not), a push
  between read and push, adopted branch.
- O2: the same file: route 409, no send, no marker; automatic hand-over keeps the
  marker.
- O3: the same file: new branch, rebase, deleted remote branch.
- Packed path and unreadable remote: the same file (local bare repositories).
  The real Kubernetes Job path is not exercised.
- Existing tests under `tests/` that call the function still pass; two change
  their expected refusal from `(url, None)` to `RemoteBranchMoved`.
