---
status: approved
issue: 2173
author: olafkfreund
---

# Intent: GitLab parity for the PR endgame (handover P5, W2b)

Part of olafkfreund/Factory#3864 (handover programme, priority P5).

## Problem

A task whose repository is on GitLab stops at the end of the build. The PR
endgame (`apps/web-server/server/services/pr_endgame.py`, `run_pr_endgame`)
refuses every host that is not GitHub with `provider_not_github`, because all
of its steps shell out to `gh`. The branch is pushed, but:

- no merge request is opened (a person has to open it by hand, or use the
  manual route in `routes/pr.py`);
- an adopted draft merge request (a signed handoff that names an MR) is never
  verified and never marked ready;
- the issue never gets `factory:verifying`, `factory:done` or
  `factory:needs-human`;
- the MR carries no verify evidence and no pipeline status.

Separately, the shared GitLab provider answers "what access does this user
have" (`check_permissions`) from the FIRST result of a fuzzy member search. A
lookup for `ann` can return the access level of `annabel`. Approvals by MR
note depend on this answer being about the exact user.

## Proposed outcome

- A GitLab task that finishes its build gets a draft merge request (or keeps
  its adopted one). When the verify verdict passes on the exact MR head, the
  MR is marked ready and the issue is labelled `factory:done`; otherwise the
  MR stays a draft and the issue is labelled `factory:needs-human`.
- The MR shows the verify evidence and the head pipeline status.
- The factory never merges a GitLab merge request, and never runs `gh`
  against a GitLab project.
- Azure DevOps and any other non-GitHub host are still refused with
  `provider_not_github`.
- GitLab nested groups (`group/sub/project`) work.
- `check_permissions("ann")` returns `none` when only `annabel` is a member.
- The GitHub endgame behaves exactly as before.

## Affected users and systems

- AIFactory web server: `pr_endgame.py` and its tests.
- Factory hub: `shared/factory-github/providers/gitlab_provider.py` (canonical
  provider layer, vendored into AIFactory under
  `apps/backend/runners/github/providers/` and guarded by the
  `factory-github drift` check).
- GitLab tenants of the factory. GitHub tenants must see no change.

## Constraints

- Must not merge, must not call `gh`, for a GitLab task.
- Must not edit the vendored provider copy before the hub canonical changes;
  the drift check pins a hub commit that must be on hub `main`.
- Must keep the diff to this issue: other teams edit related code in the same
  wave.
- No cluster changes, no secrets read, no factory-gitops changes.
- Out of scope, other repositories, no issue yet (list as follow-ups in the
  PR): TFactory verdict posting and checkout for GitLab (`specs.py:177`), and
  PFactory `/approve` MR-note handling (`plan/stage_policy.py`).

## Open questions

None. (Owner chose approve-unseen for this wave, 2026-12-05.)
