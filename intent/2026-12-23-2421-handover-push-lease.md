---
status: approved
issue: 2421
author: Olaf Krasicki-Freund
---

# Intent: the hand-over to TFactory must not overwrite someone else's push

## Problem

Sending a build to TFactory pushes its branch to origin. For an ordinary task
on `aifactory/<spec>` the push is a plain `git push --force`
(`apps/backend/pfactory/tfactory_client.py`, `_git_info_and_push`). A commit
that someone else pushed to that branch, for example on the pull request after
the re-verify link of #2171 was shown, is removed without a message. A local
bare-repository test reproduces this on `4e42fba5`.

Two related faults in the same function:

- For another non-adopted branch name the push uses a bare
  `--force-with-lease` against a URL. A URL has no remote-tracking ref, so git
  has nothing to compare with.
- For an adopted pull request the push already uses an explicit lease, but a
  refusal ends in an unhandled error (HTTP 500), not in a reason.

## Proposed outcome

- **O1.** A commit on the origin branch that the task's local branch never held is still there after a hand-over, whether it arrived before the hand-over or during it.
- **O2.** A refused hand-over answers 409 with a fixed text that names the branch and says what to do; nothing is sent to TFactory and no hand-over record is written or changed.
- **O3.** A new branch, a rebase of the task's own commits and a deleted remote branch of an ordinary task are still pushed.
- **O4.** When the push fails, or the remote head cannot be read, nothing is sent to TFactory and the caller is told that the push failed.
- **O5.** A recorded build commit that origin holds is handed over as it is, whatever the older local branch looks like. Newer local work on top of it is pushed.

## Affected users and systems

`POST /api/tasks/{id}/handoff-tfactory`, the automatic hand-over after a build,
and the re-test after a PR endgame merge. The web frontend does not call the
route.

## Constraints

- An explicit `--force-with-lease=<branch>:<sha>`, never a bare lease.
- No exception text in an HTTP answer; no remote URL (it may carry a token) in
  an answer or a log.
- No new setting, table or service.

## Open questions

None. Decided by the manager on the owner's pre-approval of 2026-12-23: the
expected remote commit must be one the task itself had (in the commit being
pushed or in the local branch's reflog), not merely what the remote holds now.

Also decided the same way: a failed push stops the hand-over, because TFactory
tests what origin holds, which is then an older commit or nothing.
