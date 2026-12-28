---
status: approved
issue: 2557
author: olafkfreund
---

# Intent: an ignored assignment is not a hand-over (#2557)

## Problem

Checked on origin/dev with #2533 and #2545 applied: the issue is true, on both
hand-over paths.

- `dispatch-to-copilot` reads only the exit code of `gh api PATCH`. GitHub
  answers success and assigns nobody when Copilot is off. The task becomes
  `copilot_running`.
- Delegation reads nothing: `assign_to_user` returns None. The shared provider
  returns silently when Copilot is not a suggested actor, never reads the
  GraphQL answer, and swallows every Duo error answer. The task is recorded as
  delegated, and #2545 then blocks a local build for 59 minutes.

No agent works on such a task, and nothing says why.

## Proposed outcome

- **O1.** A hand-over counts only when the provider's answer shows it. An
  ignored or refused one records nothing and blocks nothing.
- **O2.** The task says why.
- **O3.** The task can be handed over again, or built here.

## Affected users and systems

AIFactory users of Copilot dispatch and of the delegation setting, on GitHub and
GitLab. The shared provider in the Factory hub (`shared/factory-github`), which
PFactory and TFactory also vendor.

## Constraints

- #2533 (merged, `5a7e319c`) and #2545 merge first.
- A paid agent is never started twice; a task is never stuck for good.
- Vendored provider files change only through the hub.
- No new setting, table, service or dependency.

## Open questions

None. Decided by the manager on the owner's pre-approval of 2026-12-23:

- The provider answers True, False or None. False is a refusal. None means it
  cannot tell (Duo 5xx) and counts as handed over, as today, so that no second
  agent is started. The 59 minutes end it.
- A refused task is not built automatically. Turning delegation off on the task
  builds it here.
