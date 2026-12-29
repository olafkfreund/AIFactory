---
status: approved
issue: 2605
intent: intent/2026-12-29-2605-from-issue-contract.md
---

# Spec: a planned card's build gets the approved plan (#2605)

## Design

`FromIssueRequest` gets `contract: dict | None`. A new helper `_check_contract` runs right
after the project's access and repository checks:

- `verify_trusted_plan`: not ok → 422 with the reasons, as `from-plan`;
- `provenance.source_branch` set → 422: that plan belongs to a pull request, send it to `from-plan`;
- `baseline.repo` set → `_check_declared_repo`, so a plan for another repository is refused.

For a new spec the signed contract is put in `TrustedContractStore` before anything is
written; no record, no build (500). Then `_write_spec` writes `context/task_contract.json`,
the approval on the provenance, and the approved criteria under `## Approved plan` at the
end of the description and of `spec.md`. `implementation_plan.json` is not written and the
contract's `execution` block is not applied, so the planner runs with the tier's profile.

Both answers of `from-issue` build `correlation_key` with `read_contract_key`, as the events do.

An issue that already has a spec is answered with that spec, as today.

## Alternatives rejected

- A flag on `from-plan` to plan again: that route has no tier, no issue and no retry claim.
- The contract's tasks as the plan: they name no files and restate the criteria.
- Sending only the criteria as text: TFactory could not tell that they were approved.

## Risks

- A host that does not isolate builds holds every contract, and a held one stops the build
  at its start. `from-plan` does the same. Production uses isolated Jobs.
- A plan for an old commit is built on the newer one. AIFactory plans against the current
  code, so the drift check of `from-plan` is not repeated.

## Verification

- O1: route tests for each refusal; no spec directory afterwards.
- O2: a route test reads the record, the file and the spec text.
- O3: the same test reads `task_metadata.json` and finds no `implementation_plan.json`.
- O4: the answer's key equals the one `read_contract_key` gives the events.
- O5: the existing from-issue tests.
