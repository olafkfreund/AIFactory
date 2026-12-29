---
status: approved
issue: 2605
spec: spec/2026-12-29-2605-from-issue-contract.md
tiers:
  1: "heavy - a trust boundary: what a build accepts as approved"
reviewers:
  - codex (diff)   # another provider than the implementer
files:
  - intent/2026-12-29-2605-from-issue-contract.md
  - spec/2026-12-29-2605-from-issue-contract.md
  - plan/2026-12-29-2605-from-issue-contract.md
  - apps/web-server/server/routes/from_issue.py
  - apps/backend/trusted_plan.py
  - tests/test_from_issue_contract.py
dependencies: []
---

# Plan: a planned card's build gets the approved plan (#2605)

`from-issue` takes an optional signed `contract`. It is checked before a spec id is taken:
signature and completeness, not bound to a pull request, this project's repository. The
signed copy goes into `TrustedContractStore` first, then into `context/task_contract.json`.
The approved criteria are added to the description and `spec.md`. AIFactory plans its own
steps with the tier's profile: no `implementation_plan.json`, no `execution` block. Both
answers name the events' key. Without a contract nothing changes.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 a bad contract is refused and leaves nothing | `tests/test_from_issue_contract.py` | pre-merge |
| O2 the build is tied to the contract | `tests/test_from_issue_contract.py` | pre-merge |
| O3 AIFactory still plans | `tests/test_from_issue_contract.py` | pre-merge |
| O4 the answer names the events' key | `tests/test_from_issue_contract.py` | pre-merge |
| O5 nothing changes without a contract | `tests/test_from_issue_route.py` | pre-merge |

## Steps

1. `routes/from_issue.py` (`FromIssueRequest`, `_check_contract`, `_ingest_issue`,
   `_write_spec`) and `trusted_plan.py` (one function for the build-safe copy, used by
   `ingest_trusted_plan` too) → verify by `pytest tests/test_from_issue_contract.py`
   Deps: none
   Traps: the record is written before the spec, or a retry finds a held contract; an
   imported card keeps its own text, so the criteria are added after that merge.
   Skills: none

## Tests

`pytest tests/test_from_issue_contract.py tests/test_from_issue_route.py tests/test_from_issue_retry.py tests/test_from_issue_repo_binding.py tests/test_trusted_plan.py tests/test_from_plan_route.py`

## Rollback

Revert the commit. A CFactory that sends `contract` is then ignored, not refused.

## Deviations

- The contract's copy is written before the spec, and the approval with it, so that a stop in
  between leaves nothing a retry could start without its contract (review r1 F2).
- A signed base branch and a signed migration steer the build; another base branch in the
  request is refused (review r1 F3, F4).
- `apps/web-server/openapi.yaml` and `openapi-optin.yaml` are regenerated for the new field.

## Evidence

- 1: `pytest tests/test_from_issue_contract.py tests/test_from_issue_route.py tests/test_from_issue_retry.py tests/test_from_issue_agent.py` → passed
- 1 red: `pytest tests/test_from_issue_contract.py` with the old `from_issue.py` → 9 errors: the route has no `TrustedContractStore`
- O1: `test_a_bad_contract_is_refused_and_leaves_nothing` → 9 passed
- O2: `test_the_build_is_tied_to_the_contract_and_still_plans` → passed
- O3: `test_the_build_is_tied_to_the_contract_and_still_plans` → passed
- O4: `test_a_repeated_issue_names_the_same_key` → passed
- O5: `tests/test_from_issue_route.py` → passed

## Review triage

- codex-diff r1: 7 findings
- codex-diff r1 F1 [blocker] the host and `provenance.repo` were not compared => fixed (tests/test_from_issue_contract.py)
- codex-diff r1 F2 [blocker] a stop between the spec and the contract left a spec without it => fixed (tests/test_from_issue_contract.py)
- codex-diff r1 F3 [blocker] the signed base branch was ignored => fixed (tests/test_from_issue_contract.py)
- codex-diff r1 F4 [blocker] a signed migration got the label's tier => fixed (tests/test_from_issue_contract.py)
- codex-diff r1 F5 a plan without a signed review tier is held at the merge => rejected: `from-plan` does the same, PFactory always signs one, and holding is the safe side
- codex-diff r1 F6 the answer's key could differ from the events' => fixed (tests/test_from_issue_contract.py)
- codex-diff r1 F7 a malformed contract gave 500 => fixed (tests/test_from_issue_contract.py)
- codex-diff r2: 5 findings
- codex-diff r2 F1 [blocker] an unprefixed signed repository took the project's provider => fixed (apps/web-server/server/routes/from_issue.py)
- codex-diff r2 F2 [blocker] a retry could lose the signed base branch => fixed (apps/web-server/server/routes/from_issue.py)
- codex-diff r2 F3 the first answer did not read the stored repository => fixed (tests/test_from_issue_contract.py)
- codex-diff r2 F4 a list as a subtask id gives 500 => rejected: the shared verifier does so for `from-plan` too, and nothing is created
- codex-diff r2 F5 a stop between two writes leaves an empty task => rejected: it is visible, builds nothing and costs nothing
