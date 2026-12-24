---
status: approved
issue: 2171
author: olafkfreund
---

# Intent: Block a merge on stale TFactory verification, with a reason and a re-verify link

## Problem

A TFactory verdict belongs to one commit (`source_sha`). When the pull request head moves after a green run (update-branch, an extra commit, a rebase), two things go wrong:

- The automatic merge path does hold, but for the wrong stated reason. `tfactory_verdict` returns no verdict for the new head, the watcher polls until it gives up and reports `merge_gate_timeout`. Nothing tells the operator that verification is stale or how to renew it.
- The manual merge (`POST /api/tasks/{task_id}/worktree/merge`) does not look at TFactory at all. It merges the pull request whatever commit was verified.

The opposite case is also handled badly: when the head is a different commit with exactly the same tree as the verified commit (for example a reworded or re-created commit), the pass is thrown away and the merge waits for a verification that would test identical files.

## Proposed outcome

- A merge of a pull request whose head tree differs from the tree TFactory verified is refused on both the automatic and the manual path. The refusal names the reason `verification_stale`, the verified commit and the head commit. It names the re-verify endpoint `POST /api/tasks/{task_id}/handoff-tfactory` only when following it would verify the pull request's present head. Otherwise it says that the branch and the pull request differ and what to do first, with no link. Decided by the manager on the owner's pre-approval of 2026-12-23.
- The pull request's verify-evidence section shows one fixed line saying verification is stale.
- A head that is a different commit with the same tree as the verified commit reuses a recorded pass and merges. A fail or a handback is never reused.
- Tests prove each of these.

## Affected users and systems

- AIFactory web-server: `services/pr_endgame.py` (merge gate and watcher), `services/approval.py` and `routes/worktree_merge.py` (manual merge), and `pfactory/tfactory_client.py` in the backend.
- Operators who merge from CFactory or the cockpit: a stale manual merge now answers HTTP 409 instead of merging.
- No TFactory, CFactory, chart or database change.

## Constraints

- Every new check fails closed: an unreadable task, SHA or tree never produces a pass.
- `tfactory_verdict` keeps its return contract (`"pass"`, `"fail"` or `None`).
- Nothing fetched from TFactory is echoed into the pull request body or logs; only fixed labels and validated SHAs.
- Tasks that have no TFactory task behave exactly as today on the manual path.
- Re-implement the idea from the external review; copy no code from it.
- Other teams edit `pr_endgame.py` in the same wave: keep the hunks small.

## Open questions

None. Out of scope and left as follow-ups: a TFactory receipt carrying test-bundle, plan, lockfile and environment digests; the CFactory "verification stale" card status; automatic re-handoff when stale; the admin `POST /prs/{n}/merge` route, which is not bound to a task.
