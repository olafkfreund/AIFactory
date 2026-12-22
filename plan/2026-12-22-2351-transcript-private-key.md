---
status: approved
approved_digest: f6465bb98b1f313e
spec_digest: 4bdbe037286cc3fd
issue: 2351
spec: spec/2026-12-22-2351-transcript-private-key.md
coders:
  1: claude # independent: AIFactory's own repository, pull request and checks
tiers:
  1: "heavy - secret redaction and the target of authenticated gh calls"
reviewers:
  - codex # plan review, taken together with the shared plan
  - codex (diff) # the owner's merge condition is a clean Codex diff review
files:
  - intent/2026-12-22-2351-transcript-private-key.md
  - spec/2026-12-22-2351-transcript-private-key.md
  - plan/2026-12-22-2351-transcript-private-key.md
  - apps/backend/factory_common/secrets.py
  - apps/backend/factory_common/.hub-sha
  - apps/web-server/factory_common/secrets.py
  - apps/web-server/factory_common/.hub-sha
  - apps/backend/runners/github/gh_client.py
  - apps/backend/runners/github/providers/github_provider.py
  - apps/backend/runners/github/providers/azure_devops_provider.py
  - apps/backend/runners/github/providers/gitlab_provider.py
  - apps/backend/runners/github/providers/http_github_provider.py
  - apps/backend/runners/github/providers/jira_provider.py
  - apps/backend/runners/github/providers/protocol.py
  - .github/workflows/factory-github-drift.yml
  - apps/backend/task_logger/transcript.py
  - apps/backend/task_logger/tool_input.py
  - apps/backend/task_logger/test_transcript.py
  - apps/backend/task_logger/test_tool_input.py
  - apps/web-server/tests/test_logsafe_vendored.py
dependencies:
  - apps/backend/factory_common/.hub-sha
  - apps/web-server/factory_common/.hub-sha
  - .github/workflows/factory-github-drift.yml
---

# Plan: task logs redact every shape of private key

The shared plan is `olafkfreund/Factory` `plan/2026-12-22-4023-revendor-redact-gh-repo.md`. Read it with
`git -C /mnt/code/Source-home/GitHub/Factory show origin/docs/revendor-4023-4029:plan/2026-12-22-4023-revendor-redact-gh-repo.md`
(from `origin/main` once merged). Use only a copy whose frontmatter says `status: approved`. It holds the decisions, the copy script, the exact tests and the traps. This file adds no second copy of them.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 a key with no footer and a header the hub rule covers is redacted in transcripts and tool descriptions | `test_cut_and_armored_private_keys_are_redacted` and `..._are_scrubbed` | pre-merge |
| O2 PGP armored keys are redacted in the same two places, comment lines holding an END line aside | the same two tests | pre-merge |
| O3 the task logger keeps no private-key pattern | `grep -nE "PRIVATE KEY" apps/backend/task_logger/transcript.py apps/backend/task_logger/tool_input.py` finds nothing | pre-merge |
| O4 everything redacted today is still redacted, except the malformed shapes in the shared spec's D7 | existing `task_logger` tests, `test_every_label_the_old_pattern_matched_is_still_scrubbed` and `test_value_masking_cannot_unmask_a_private_key`, `test_a_masked_value_holding_an_armored_key_is_masked_whole` and `test_a_token_next_to_a_key_cannot_unmask_it` | pre-merge |

## Steps

1. Do step 1 (a to d) of the shared plan on branch `fix/2351-transcript-private-key`: tests first, then the byte copy of `factory_common` (both copies) and factory-github, then remove the two local patterns. One pull request to `dev`, `Refs #2351` and `Refs olafkfreund/Factory#4023`, `#4024`, `#4027`, `#4029`, `#4033` (each with the repository name), no closing keyword.
   → verify as the shared plan's step 1 says.
   Deps: none
   Traps: as in the shared plan.
   Skills: none

## Tests

As in the shared plan's step 1.

## Rollback

Revert the pull request: files and pins return together, and so does the weaker redaction.

## Deviations

None yet.

## Evidence

None yet.

## Review triage

The shared plan's Review triage holds each round and finding; both plans were reviewed together.
