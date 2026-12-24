---
status: approved
issue: 2444
tiers:
  1: "standard: a byte copy of hub code that was designed, reviewed and tested as heavy work in Factory#4056; over 40 lines, the drift gate checks it"
  2: "light: one documentation line"
reviewers:
  - agy (plan)   # is a copy enough, or does this repo use the old behaviour somewhere
  - agy (diff)   # the callers in this repo
files:
  - plan/2026-12-24-2444-gitlab-exact-member-copy.md
  - apps/backend/runners/github/providers/gitlab_provider.py
  - .github/workflows/factory-github-drift.yml
  - CHANGELOG.md
dependencies: []
---

# Plan: take over the exact GitLab member check from the hub

## Why

`check_permissions` in this repo's copy of the GitLab provider asks GitLab for
members that match a search text and trusts the first hit. That hit can be
another person with a similar name. The hub fixed this in Factory#4056: it looks
up the exact user name, then that user's membership by id, and answers `none`
for anything unclear, inactive or expired.

## Proposed outcome

- **O1.** The copy is byte-identical to the hub's file at the pinned commit.
- **O2.** The existing provider tests of this repo pass with it.

## Design

Copy the hub file at `2b8c9b8446f5bedc74081f08b4c3bd145d8891ac` and move
`HUB_SHA` to that commit. No line is written here by hand: the drift gate
refuses a changed copy. The behaviour is tested in the hub
(`tests/test_gitlab_check_permissions.py`), so no test is
copied.

Rejected: a local fix. The drift gate would fail, and four repos would differ.

Between the old and the new pin only this file changed in
`shared/factory-github`. The new pin is on hub `main`, as the gate demands.
The changelog line is the one addition to what the issue names: users notice
this fix.

Risk: a GitLab token that may not read `/api/v4/users` now gets `none` where it
got a role before. That is the safe side; the log says "GitLab user lookup".

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 The copy is byte-identical to the hub's file | `python3 check_factory_github_drift.py --canonical <hub tree> --service apps/backend/runners/github`, the drift gate | pre-merge |
| O2 The provider tests pass | `pytest tests/test_git_providers_assign.py tests/test_git_provider_base_url_guard.py tests/test_github_tenant_token_provider.py tests/test_provider_enable_auto_merge.py` and, in `apps/web-server`, `pytest tests/test_pause_publish_guard.py` (a regression check) | pre-merge |

## Steps

1. `apps/backend/runners/github/providers/gitlab_provider.py`: replace with the
   hub's file. `.github/workflows/factory-github-drift.yml`: `HUB_SHA` to
   `2b8c9b8446f5bedc74081f08b4c3bd145d8891ac`. Check: the drift checker.
   Deps: none
   Traps: never edit the copy; fix the hub first.
   Skills: none
2. `CHANGELOG.md`: one line under the unreleased fixes.
   Deps: 1
   Traps: none
   Skills: none

## Post-merge

1. Nothing beyond the next normal release.

## Tests

The hub's drift checker, and `pytest tests/test_git_providers_assign.py tests/test_git_provider_base_url_guard.py tests/test_github_tenant_token_provider.py tests/test_provider_enable_auto_merge.py` and, in `apps/web-server`, `pytest tests/test_pause_publish_guard.py`. 

## Rollback

Revert the commit.

## Deviations

None yet.

## Evidence

- 1: 6aa258fdd6
- 1: `python3 check_factory_github_drift.py --canonical <hub tree> --service apps/backend/runners/github` → OK: apps/backend/runners/github matches the canonical layer at hub commit 2b8c9b8446f5bedc74081f08b4c3bd145d8891ac
- 2: CHANGELOG.md
- O1: `python3 check_factory_github_drift.py --canonical <hub tree> --service apps/backend/runners/github` → OK: apps/backend/runners/github matches the canonical layer at hub commit 2b8c9b8446f5bedc74081f08b4c3bd145d8891ac
- O2: `pytest tests/test_git_providers_assign.py tests/test_git_provider_base_url_guard.py tests/test_github_tenant_token_provider.py tests/test_provider_enable_auto_merge.py` → 39 passed
- O2: `pytest tests/test_pause_publish_guard.py` in apps/web-server → 74 passed, 1 skipped, 1 warning

## Review triage

- agy-plan r1: 3 findings
- agy-plan r1 F1 [blocker] high [plan/2026-12-24-2444-gitlab-exact-member-copy.md:48-49,70]: Verification steps are underspecified and do not prove both outcomes or cover `HUB_SHA`. O2 names no con => fixed (222d5488f7)
- agy-plan r1 F2 medium [plan/2026-12-24-2444-gitlab-exact-member-copy.md:13,61-64,78]: Scope contradiction with the issue and missing check for Step 2. Issue #2444 states "Wanted: the co => fixed (222d5488f7)
- agy-plan r1 F3 medium [plan/2026-12-24-2444-gitlab-exact-member-copy.md:10-14,53-60]: `files:` matches the planned steps, but completeness cannot be confirmed until two assumptions are  => fixed (222d5488f7)
- agy-diff r1: 2 findings
- agy-diff r1 F1 [blocker] high plan/2026-12-24-2444-gitlab-exact-member-copy.md:54-56,88-94: Required pre-merge checks for Step 1 (O1 drift check + `HUB_SHA` on hub `main`) and O2 (`pytest` suites => fixed (87ffe69e6a)
- agy-diff r1 F2 low tests/test_git_providers_assign.py:1-314, tests/test_git_provider_base_url_guard.py:1-366, tests/test_github_tenant_token_provider.py:1-170, tests/test_provider_enabl => rejected: O2 is a regression check by design; the behaviour is tested in the hub
