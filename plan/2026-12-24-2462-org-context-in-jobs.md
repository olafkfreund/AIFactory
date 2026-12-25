---
status: approved
issue: 2462
tiers:
  1: "light — one name in an existing list, one small test, one document line"
reviewers:
  - agy (diff)
files:
  - plan/2026-12-24-2462-org-context-in-jobs.md
  - apps/web-server/server/services/build_backend.py
  - tests/test_build_backend_kubejob.py
  - docs/docs/environment-reference.md
  - CHANGELOG.md
dependencies: []
---

# Plan: the org context setting reaches the Jobs (#2462)

Decided by the manager on the owner's pre-approval of 2026-12-23.

## Why

Agents run in Kubernetes Jobs. A Job only gets the environment names in
`_PASSTHROUGH_BUILD_ENV`. `AIFACTORY_ORG_CONTEXT` is not among them, so with the setting on in the Deployment the
sessions in a Job run without the org context pack, and nothing says so.

## Proposed outcome

- **O1.** A Job gets `AIFACTORY_ORG_CONTEXT` when the control plane has it, and does not get it
  when it is unset.

## Design

One more name in `_PASSTHROUGH_BUILD_ENV`, which `build_job_env` (build, spec and correction Jobs) already reads. The value is not a secret.
Rejected: forwarding every `AIFACTORY_*` name, which would also hand over
control-plane settings.

Risk: a deployment that already has the setting on gets the pack in its Jobs from
the next release on. That is what the setting says it does.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 A Job gets the setting only when it is set | `pytest tests/test_build_backend_kubejob.py -k org_context` | pre-merge |

## Steps

1. `apps/web-server/server/services/build_backend.py`: add the name to `_PASSTHROUGH_BUILD_ENV`; `tests/test_build_backend_kubejob.py`: the test; `docs/docs/environment-reference.md`: say that Jobs get it;
   `CHANGELOG.md`: one line. → verify by `pytest tests/test_build_backend_kubejob.py -k org_context`
   Deps: none
   Traps: the pinned list of credentials in the same test file must not change.
   Skills: none

## Post-merge

1. Nothing to run. The setting is off by default.

## Tests

`pytest tests/test_build_backend_kubejob.py -k org_context`, then the whole test file.

## Rollback

Revert the commit.

## Deviations

None yet.

## Evidence

- 1 red: `pytest tests/test_build_backend_kubejob.py -k org_context` with the code of dev → 1 failed
- 1: 3918a529
- 1: `pytest tests/test_build_backend_kubejob.py` → 130 passed
- O1: `pytest tests/test_build_backend_kubejob.py -k org_context` → 1 passed

## Review triage

- agy-diff r1: 2 findings
- agy-diff r1 F1 low docs/docs/environment-reference.md:244, CHANGELOG.md:15: Both say "build, spec and correction Jobs" get `AIFACTORY_ORG_CONTEXT`, omitting that `dispatch_pr_review` (` => fixed (98a800729e)
- agy-diff r1 F2 info tests/test_build_backend_kubejob.py:2593-2599: The test exercises `build_job_env` directly rather than full rendered manifests for spec/correction Jobs, and does not => rejected: all Jobs use this one function, and its existing test covers empty values
