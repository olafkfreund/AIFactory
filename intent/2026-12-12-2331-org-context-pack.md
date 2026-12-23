---
status: approved
issue: 2331
author: olafkfreund
---

# Intent: the coder prompt can carry the repository's org context pack

## Problem

An AIFactory agent that starts in a customer repository sees, at most, that repository's `CLAUDE.md` (opt-in through `USE_CLAUDE_MD`, `apps/backend/core/client.py`). It does not see `CONTRIBUTING`, `CODEOWNERS`, `AGENTS.md`, the pull request and issue templates or the ADRs, so it works without the rules a human contributor would read first.

The hub ships a builder for exactly this (`factory_common.org_context.build_org_context`, Factory#3866, merged in Factory#4002): one bounded, redacted prompt section with a digest. AIFactory's two vendored `factory_common` copies are pinned to a hub commit older than that module, and nothing calls it.

## Proposed outcome

- **O1.** With the new flag unset, the agent's system prompt is byte-identical to today's, with `USE_CLAUDE_MD` on and off.
- **O2.** With `AIFACTORY_ORG_CONTEXT=true` and a repository holding `CONTRIBUTING.md` and `CODEOWNERS`, the system prompt holds the pack's section with both files in it.
- **O3.** With the flag on, `CLAUDE.md` text appears in the system prompt exactly once (inside the pack), also when `USE_CLAUDE_MD=true`.
- **O4.** With the flag on and a repository holding none of the pack's files, the system prompt is the base instructions alone and client creation does not fail.
- **O5.** Both vendored `factory_common` copies hold `org_context.py`, byte-identical to the hub at one shared pin on hub `main`.

## Affected users and systems

- AIFactory backend: `create_client` in `apps/backend/core/client.py` (every agent type that builds its prompt there).
- The vendored `apps/backend/factory_common` and `apps/web-server/factory_common`, and their drift gate (`.github/workflows/cq-factory-common-drift.yml`).
- Operators who set agent environment variables. No user sees a change until the flag is set.

## Constraints

- Off by default. No deploy, chart or secret change is needed to merge.
- The pack informs the agent only. Approvals, CI choice and secret bindings stay enforced in code.
- The vendored module is a byte copy; AIFactory does not edit it.
- Not in this task: branch rules in the pack (`branch_rules`), a per-project settings toggle, the `.factory.yml` "docs to load" override (#2174), PFactory and TFactory adoption.

## Open questions

None. Factory#3866's plan left one choice to this issue: whether the `CLAUDE.md` injection is switched off when the pack is on. This intent takes "yes" (O3), because the pack already holds `CLAUDE.md` and both on would inject it twice.
