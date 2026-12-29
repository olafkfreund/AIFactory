---
status: approved
issue: 2605
author: olafkfreund
---

# Intent: a planned card's build gets the approved plan (#2605)

## Problem

CFactory's card is planned and approved in PFactory. The build then gets the card's text
only, so AIFactory and TFactory never see what was approved (CFactory#764).
`/api/tasks/from-plan` takes the signed plan, but it skips AIFactory's own planning, and the
tasks in the contract are the criteria restated.

## Proposed outcome

- **O1.** `from-issue` takes the signed contract; a tampered, unsigned or incomplete one, one for another repository, or one bound to an existing pull request is refused, and nothing is created.
- **O2.** The build is tied to the contract as a `from-plan` build is, and the planner reads the approved criteria.
- **O3.** AIFactory still plans its own steps with the tier's models.
- **O4.** The answer names the key that the build's events carry.
- **O5.** Without a contract nothing changes.

## Affected users and systems

AIFactory's intake; CFactory's code stage, which will send the contract.

## Constraints

- The contract is trusted only after the existing checks, before a spec id is taken.
- No signing key and no weaker rule than `from-plan`.

## Open questions

None.
