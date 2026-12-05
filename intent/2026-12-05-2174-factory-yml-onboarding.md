---
status: approved
issue: 2174
author: Olaf Krasicki-Freund
---

# Intent: Onboard a repo with `.factory.yml`, not an environment variable

Part of olafkfreund/Factory#3864 (handover programme, W3, priority P6).

## Problem

The intake poller only watches the repos listed in the `AIFACTORY_INTAKE_REPOS` environment variable. That list lives in the deployment (factory-gitops), is read once when the web server starts, and names an AIFactory project id by hand.

So adding a repo to the factory takes a deployment change and a restart by the platform owner. The repo's own team cannot do it, and nothing in the repo says how the factory should treat it: which stages each tier needs, who approves, which verify lane runs, which secrets and documents a run may use.

## Proposed outcome

- A repo is onboarded by committing a `.factory.yml` to its default branch, once the repo is bound to an AIFactory project and the GitHub App can read it. No deployment change and no restart.
- `.factory.yml` holds the repo's policy: tiers and their required stages, approvers, verify lane, secret reference names, documents to load, and the two intake fields the environment variable carries today (`change_mode`, `base_branch`).
- A file with an unknown key or a wrong type does not onboard the repo. One log line says why.
- A GitHub webhook (App installed, repos added, a push that changes `.factory.yml` on the default branch) makes the poller look again right away. Without the webhook the poller still finds the repo by itself within minutes.
- `AIFACTORY_INTAKE_REPOS` keeps working for one more release and logs one deprecation warning at start.

## Affected users and systems

- AIFactory web server: the intake poller service, one new webhook route, the auth middleware's public path list.
- AIFactory backend: a new `.factory.yml` parser.
- Repo teams: they add the file. Platform owner: registers the App grant and the webhook, and later removes the variable from factory-gitops.
- PFactory and TFactory are not changed here. They will read the same policy later.

## Constraints

- Read `.factory.yml` only from the repo's default branch, never from a pull request or a feature branch: a contributor must not be able to change policy with an unmerged change.
- Secret references are names only. The file never holds a secret value, and the webhook secret is never logged.
- The webhook must not trust repo or project ids in its payload. It only asks for a new discovery pass.
- The webhook is off when its secret is not set.
- No new credential store. Reads use the provider and credentials the poller already uses.
- This run may not change factory-gitops, touch the live cluster or merge. The environment variable must therefore keep working.
- W2b (#2173, GitLab parity) is open and another team is in the GitLab provider. Keep out of it.

## Open questions

None for this slice. Three owner steps follow the merge and are listed in the plan: the GitHub App grant and webhook URL, the webhook secret, and removing `AIFACTORY_INTAKE_REPOS` from factory-gitops.
