---
status: approved
issue: 2174
author: olafkfreund
---

# Intent: onboard a repository by `.factory.yml`, on today's dev

Part of olafkfreund/Factory#3864 (W3, P6). Follows
`2026-12-05-2174-factory-yml-onboarding` on PR #2306, which was reviewed but
never merged.

## Problem

The intake poller watches only the repositories in `AIFACTORY_INTAKE_REPOS`
(`load_repo_configs`, `services/intake_poller.py:159`, read once at
`poller_loop`, line 566). Nothing on dev reads `.factory.yml`. Adding a
repository still takes a deployment change and a restart.

PR #2306 solves this, but is 224 commits behind dev. The poller has changed
since (#2390 missing projects, #2541 start limit and Auto-Fix handover), so it
does not merge.

## Proposed outcome

- **O1.** A GitHub repository bound to a project is watched after a
  `.factory.yml` naming that project is committed to its default branch. No
  deployment change, no restart.
- **O2.** For repositories without the file, polling is as today:
  `AIFACTORY_INTAKE_REPOS` keeps working. A bound repository that discovery
  cannot read at all may get one warning.
- **O3.** Label intake sends the repository's issues only to the project named
  in the file.
- **O4.** A file that breaks the schema does not onboard the repository, and
  one log line says why.
- **O5.** A signed GitHub webhook makes the poller look again early. It is off
  until its secret is set.

## Not covered

These parts of #2174 stay open: GitHub App install discovery, a GitLab group
webhook, any use of `tiers`, `approvers`, `verify_lane`, `secret_refs` and
`docs` (parsed only), and retiring `AIFACTORY_INTAKE_REPOS`.

## Affected users and systems

The AIFactory web server (poller, one public route), the backend parser,
repository teams, the platform owner.

## Constraints

- Read the file from the default branch only.
- The vendored provider tree (`apps/backend/runners/github/`) is not edited.
- `AIFACTORY_INTAKE_REPOS` is not deprecated or removed here. The PR says
  `Refs #2174`.
- No chart, gitops or cluster change.

## Open questions

One, for the approver. This draft adds a required `project:` key to the schema
that was approved on 2026-12-05. A project record alone does not show that the
repository's owners want that project to build their issues; the file on the
default branch does. It also replaces the old rule "two projects on one
repository: the lowest id wins". Approving the spec approves the key.
