---
status: approved
issue: 2277
author: olafkfreund
---

# Intent: report when a build changes files or dependencies its plan does not declare

## Problem

An AIFactory build is approved against a plan, but nothing compares what the build actually changed
with what the plan said it would change. Each subtask of `implementation_plan.json` carries
`files_to_create` and `files_to_modify`, and a task that came from an approved branch can carry a
`plan/<slug>.md` with `files:` and `dependencies:` lists. Today those lists are used only to
schedule parallel waves (`apps/backend/trusted_plan.py`) and to pick a review tier. A build that
edits an undeclared file, bumps a lockfile or repins a workflow action opens its pull request with
no signal to the reviewer.

Factory already has this check (`scripts/artifact_scope.py`, Factory#3950) and blocks on it. Factory
flipped to blocking after one day with no judged findings (0 of 0), so there is no evidence about
the false-positive rate. AIFactory's file lists are written by a planner model, not by hand, so the
rate here is unknown and probably higher.

## Proposed outcome

This issue is done in slices. This intent covers the first: the check runs and reports, and halts
nothing.

- Before AIFactory opens a pull request for a build, it compares the build's changed paths with the
  declared scope and produces Factory's three findings: `out-of-plan`, `undeclared-dependency`,
  `bad-scope-entry`.
- Every run is recorded on the task (`task_metadata.json`), including runs with no findings and
  runs where no scope was declared, so the false-positive rate has a numerator and a denominator.
- Findings are listed in the pull request body for the human reviewer and counted in the log.
- The check only reports. It has no policy setting. It never fails a build, never withholds a pull
  request and does not delay one noticeably: one check gets at most 30 s. Blocking is a later decision, after measured numbers.
  (Decided by the manager on the owner's pre-approval of 2026-12-23. This replaces the `AIFACTORY_SCOPE_POLICY` / `block` option approved on 2026-12-05.)
- A task that declares no file list at all is not checked, as in Factory.

## Affected users and systems

- AIFactory web server: the pre-PR path (`apps/web-server/server/services/pr_endgame.py`), used by
  the build-completion endgame and by the merger sweep.
- AIFactory backend: a new pure module, `apps/backend/artifact_scope.py`.
- Reviewers of AIFactory auto-PRs, who see a new section in the PR body when there are findings.
- The owner, who reads the recorded results to decide when to block.
- Not affected: the frontend, PFactory signing and the plan contract, TFactory, per-subtask
  execution, the cluster configuration (the default needs no new setting).

## Constraints

- Must not fail, delay or change the outcome of any build at all. A check
  that cannot be measured (git error, unreadable plan) is recorded as not measured and nothing else
  happens.
- Must keep Factory's rules and test cases as they are, so the two checkers agree on the same
  input. The approval checker is not ported.
- Must not echo file content, and must not put unescaped changed-path text into the log or the PR
  body: paths come from the build and are untrusted.
- Must not add a blocking mode, and must not change frontend, PFactory or per-subtask code.
- No new dependency: standard library only.

## Open questions

The issue lists three open decisions. Under this wave's approve-unseen rule the proposals below are
taken as the working answers for report mode. Each can be changed before blocking is added.

1. Where the check runs. Proposal: once, before the pull request is created, over the whole diff
   against the base branch. Not after each subtask: a file one subtask leaves for a later subtask
   would be a false finding, and the per-subtask path is being edited by other work.
2. What a halt does. Not decided here. This slice has no halt. Whether a later one withholds the
   pull request or hands the build back to the planner is an owner decision and a follow-up issue.
3. What the declared scope is. Proposal: the union of every subtask's `files_to_create` and
   `files_to_modify`, plus `files:` (and deviation `files:`) from the task's `plan/<slug>.md` when
   the task has one. `dependencies:` can only come from `plan/<slug>.md`.
4. New question: a task with subtask file lists but no `plan/<slug>.md` has nowhere to declare a
   dependency. Proposal: for such a task the dependency rule is not applied (recorded as not
   applied), instead of flagging every manifest change. The owner may prefer the strict reading.
5. New question: which copy of `plan/<slug>.md` counts. Proposal: the one at the approved commit
   (`provenance.approved_head_sha`) when the task has one, otherwise the one on the build branch,
   with the choice recorded. Before blocking, the owner should decide whether a plan read from the
   build's own branch is acceptable, since the build can edit it.
6. Follow-up, not in this slice: whether to add blocking, and on what measured rate.
