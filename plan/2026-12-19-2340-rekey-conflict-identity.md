---
status: approved
issue: 2340
tiers:
  1: "light — one assertion added to an existing test, no behaviour change"
  2: "light — one code comment, checked by the existing store tests"
reviewers:
  - claude (diff) # one fresh Claude reviewer on the diff; no plan review, every step is light and has a check
files:
  - apps/web-server/server/project_store.py
  - apps/web-server/tests/test_project_repositories_store.py
  - plan/2026-12-19-2340-rekey-conflict-identity.md
dependencies: []
---

# Plan: a project left with only conflict rows keeps its repo_identity

AIFactory, branch `fix/2340-rekey-conflict-identity` off `dev`. The PR says `Closes #2340`. Both steps are done by the team lead in one session; no step is handed off (`coders:` none).

## Why

The diff review of #2338 found that the startup re-key (`_rekey_project`, `apps/web-server/server/project_store.py:1366`) leaves `project.repo_identity` naming a repository the project lost when all its rows end in `conflict`. Reactivation does the same, by the approved #2194 rule (`plan/2026-11-23-2194-project-repositories.md:141-145`: "a project whose repos are all `conflict` keeps the value it had"). #2338's S1 clears the value when the primary is removed explicitly (`_remove_repository`, line 1205). The issue asks which rule wins.

## Proposed outcome

- **O1.** A test states that a project the re-key leaves with only `conflict` rows keeps the `repo_identity` it had.
- **O2.** The code says, at the place a reader would ask, that this is the #2194 rule and that explicit removal of the primary (S1) is the only exception.

## Design

Decision: option 1 of the issue, keep the #2194 rule. It is the recommendation recorded on the issue, taken under the owner's instruction of 2026-12-19 to use the recommendations.

- Nothing reads `repo_identity` to route work or decide access. It leaves the server only as `repoIdentity` in the project response (`routes/projects.py:470`). A `conflict` row holds no claim. The other factories do not read it. The cost of keeping it is display only: two projects can show the same value.
- Reactivation and re-key already behave the same way, so no behaviour changes. Re-key has no test that says so; reactivation has one (`test_reactivation_with_every_repo_taken_leaves_no_primary`). This plan adds the missing assertion and a comment.
- S1 stays: an explicit removal is the user saying the project no longer has that repository; a conflict is the system declining a claim, which a later reclaim can resolve.

Rejected: option 2, clear the value on every path. It amends an approved #2194 decision, changes reactivation and re-key, and inverts an existing test, for a cosmetic gain.

Risk: none for runtime (a test assertion and a comment).

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 a test states that a project the re-key leaves with only conflict rows keeps its repo_identity | `pytest apps/web-server/tests/test_project_repositories_store.py -k rekey_leaves_a_repository_with_its_holder` passes with the new assertion | pre-merge |
| O2 the code names the #2194 rule and the S1 exception | the comment above `project_store.py:1401` is in the diff | pre-merge |

## Steps

1. `apps/web-server/tests/test_project_repositories_store.py:567-575` (`test_rekey_leaves_a_repository_with_its_holder`): read `project_registry.load_projects()["b"]["repo_identity"]` before `_rekey()`, and assert after it that the value is unchanged and not None (project `b` ends with one `conflict` row). Keep the read and the assert on separate lines → verify by `cd apps/web-server && python -m pytest tests/test_project_repositories_store.py -k rekey -q`
   Deps: none
   Traps: CodeQL flags an `assert` whose expression has side effects: assign the call result to a name first, then assert on the name. If the value before the re-key is None, stop and record a deviation: the premise of the issue would not hold in this fixture.
   Skills: none
2. `apps/web-server/server/project_store.py:1401-1403` (`_rekey_project`): add a comment of at most two lines above `primary = next(...)`: with no primary left (every row in `conflict`) the project keeps the value it had (#2194 rule, same as reactivation); only an explicit removal of the primary clears it (`_remove_repository`). No code change → verify by `cd apps/web-server && python -m pytest tests/test_project_repositories_store.py -q` and `ruff check apps/web-server/server/project_store.py`
   Deps: none
   Traps: none
   Skills: none

## Post-merge

None. Nothing to deploy for a test and a comment.

## Tests

- `cd apps/web-server && python -m pytest tests/test_project_repositories_store.py -q` → all pass.
- `ruff check apps/web-server/server/project_store.py apps/web-server/tests/test_project_repositories_store.py` → clean.

## Rollback

Revert the PR's commit. No data or behaviour is involved.

## Deviations

None yet.

## Evidence

## Review triage
