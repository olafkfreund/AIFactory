---
status: approved
issue: 2173
author: olafkfreund
---

# Intent: GitLab co-mounted builds get their merge request

Refs #2173. Follows `intent/2026-12-05-2173-gitlab-endgame-parity.md`, merged as #2441.

## Problem

The GitLab PR endgame never pushes (D1 of the earlier spec). A build that runs
in a co-mounted worktree, without `WORKSPACE_URI` and without a TFactory
handoff, leaves its branch only on the control plane. GitLab then refuses the
merge request and the endgame returns `create_pr_error`. On GitHub the same
build is pushed and gets its pull request.

Reproduced on `origin/dev` at `d0d1580c`: a test with a real checkout and a
bare remote ends with no branch on the remote and no merge request.

## Proposed outcome

- **O1.** With a project GitLab token, a branch that exists only in the worktree
  is pushed and its draft merge request is opened.
- **O2.** The token pushes only to the project's configured GitLab host and
  `gitRepo`, only the task's own branch, and the worktree's git configuration
  cannot redirect it.
- **O3.** The push never forces, and it sends the verified commit when one is known.
- **O4.** Where a push is unsafe or not needed, behaviour is what it is today.

## Affected users and systems

GitLab projects with `AIFACTORY_AUTO_PR` on. GitHub projects are not touched.

## Constraints

- AIFactory only. No vendored hub file changes. No new setting or dependency.
- GitLab is mocked; no live host.

## Open questions

None. Decided by the manager on the owner's pre-approval of 2026-12-23: this is
the next slice of #2173; approval by merge request note is not built, because
the GitLab path never merges, so an approval would have nothing to release.
