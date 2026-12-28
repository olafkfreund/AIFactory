---
status: approved
issue: 2555
author: olafkfreund
---

# Intent: a planner that failed assigns no agent

## Problem

A delegated task is planned first, then the plan is posted on the issue and
Copilot or Duo is assigned. The assignment happens also when planning failed:

- the runner never reads the planner's exit code;
- after the 300 s limit it kills the planner and posts anyway;
- `run.py --stop-after-planning` exits 0 when the planner session fails;
- an empty plan, or no plan at all, is posted;
- a failed or expired planning Job on Kubernetes posts too;
- a planner waiting for a build slot posts before it has run.

The agent then works without a plan, and that can cost money.

## Proposed outcome

- **O1.** A planner that failed, was stopped, timed out, wrote no plan or an empty one, or has
  not run yet posts nothing and assigns nobody.
- **O2.** The task says why, and it can be started again.
- **O3.** A good planner run is still posted and assigned, and a second click
  starts no second planner.
- **O4.** A failed planner's plan is not reused: the next Start plans again.

## Affected users and systems

Users of delegation (GitHub Copilot, GitLab Duo): Start, Approve Plan, Auto-Fix,
spec creation, and both build backends.

## Constraints

Money is at stake. No new dependency, setting, table or service. Port the
TFactory#1951 change where it fits.

## Open questions

None. Decided by the manager on the owner's pre-approval of 2026-12-23.
