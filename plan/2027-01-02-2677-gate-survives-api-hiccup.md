---
status: approved
issue: 2677
tiers:
  1: "standard, retry around existing calls with regression tests"
files:
  - apps/backend/core/kube_sandbox.py
  - tests/test_kube_sandbox.py
  - plan/2027-01-02-2677-gate-survives-api-hiccup.md
  - CHANGELOG.md
dependencies: []
reviewers:
  - codex   # diff review, default of agent-team mode
---

# A gate Job survives a short outage of the cluster's API server

## Why
A gate Job makes one attempt at each call to the API server. One server error fails the gate, although the command was
fine. TFactory had the same flaw and hit it (TFactory#2086); this is the same fix.

## Proposed outcome
- **O1.** A gate whose create, read, list or log call fails for a short time gives the same result as without the failure.
- **O2.** An outage that lasts, or a refusal (4xx), is still reported, as now.

## Design
One helper in `kube_sandbox.py` runs a call and tries again on a server error, `429` or a lost connection, for about half
a minute. A create that is repeated and finds the Job already there (`409`) has succeeded: the name is random and its own.
The delete at the end stays one attempt; the Job's time-to-live removes it anyway.

Rejected: a retry around the whole gate (runs the command again); the client
library's own retry (would report the repeated create as a conflict).

Risk: a gate takes up to half a minute longer per failing call before it reports an outage.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 a short outage changes nothing | new tests, each call failing twice | pre-merge |
| O2 lasting outage and refusals reported | new tests | pre-merge |

## Steps
1. Tests (red), then the helper and its use for create, read, list and log. Check: `tests/test_kube_sandbox.py`, the suite.
   Deps: none

## Tests
`tests/test_kube_sandbox.py`, then the whole suite.

## Rollback
Revert the commit.

## Deviations

## Evidence

- 1 red: `pytest tests/test_kube_sandbox.py` → 15 failed, 24 passed in 2.38s
- 1: `pytest tests/test_kube_sandbox.py` → 40 passed

## Review triage

- codex r1: 3 findings
- codex r1 F1 the tests replace the production waits => fixed (tests/test_kube_sandbox.py)
- codex r1 F2 a local credential file error is retried as an outage => fixed (apps/backend/core/kube_sandbox.py)
- codex r1 F3 no test for an outage at the last status read => fixed (tests/test_kube_sandbox.py)
