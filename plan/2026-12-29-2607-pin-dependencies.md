---
status: approved
issue: 2607
tiers:
  1: "light — one sentence in two prompts, with an existing test file"
files:
  - plan/2026-12-29-2607-pin-dependencies.md
  - apps/backend/prompts/coder.md
  - apps/backend/prompts/coder_story_enhanced.md
  - tests/test_coder_dep_declaration_prompt.py
  - CHANGELOG.md
dependencies: []
---

# Plan: tell the builder that a new dependency needs a version

## Why

TFactory's dependency review fails a build that adds a Python or npm package without a version
constraint. The builder is told to declare every package and not that it needs a version, so the
proof run got four findings for a rule it did not know.

## Proposed outcome

- **O1.** Both coder prompts ask for a version constraint on each package they add.

## Design

One sentence next to the existing rule about declaring packages, with an example. The version comes
from what is installed and tested in the build, not from memory. Rejected: a check in AIFactory that
adds the versions, because TFactory already checks them.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 both prompts ask for a version | `tests/test_coder_dep_declaration_prompt.py` | pre-merge |

## Steps

1. The two prompts and their test → verify by `pytest tests/test_coder_dep_declaration_prompt.py`
   Deps: none
   Traps: a constraint that TFactory accepts: any specifier, but not `*` or `latest`.
   Skills: none

## Tests

The command of the step.

## Rollback

Revert the commit.

## Deviations

None yet.

## Evidence

- 1: `pytest tests/test_coder_dep_declaration_prompt.py` → 2 passed
- 1 red: `pytest tests/test_coder_dep_declaration_prompt.py before the prompt change` → 2 failed
- O1: tests/test_coder_dep_declaration_prompt.py
