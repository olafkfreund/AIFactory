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

- Evidence is recorded here, not under `## Evidence`: this section is outside the plan's approval digest.
- Evidence, step 1 (2026-12-22, hub `a1a7707a`):
  - Before the copy: 3 failed, 16 passed in `apps/backend/task_logger`; the web-server URL test failed. After: 19 passed; the URL test passed.
  - Compare failed before Copy and passed after the commit. The `PRIVATE KEY` grep over the two task logger files finds nothing.
  - `apps/backend` 497 passed. `tests/ -m "not slow"` (split over 6 processes): 9 failures, explained below; the rest passed.
  - `apps/web-server/tests` (split over 6 processes, without the 3 files that do not import locally): 1 failed, 18 errors, explained below; the rest passed.
  - ruff and mypy ratchets against `origin/dev`: no regression. `ruff format --check` and `ruff check` clean. Security lint passed.
- Local failures that are the same on a clean `origin/dev` worktree: 3 web-server files fail to import and
  `test_service_keys_registry.py` errors (stale local `mcp` package); `test_e2e_workflows.py` onboarding test;
  8 `tests/rmux` tests (the temporary directory path is too long for a socket).
- One `tests/helm` test failed once in the split run and passed when its file was run alone (20 passed).
- The pre-commit hook needed the repository's pinned ruff 0.14.10 first on `PATH`; no hook was skipped.
- The CI secret scan flagged one fake key in a test as the shared plan writes it. The test now builds it at
  run time, and `.gitleaksignore` (not in `files:`) names that one finding in the earlier commit, as the
  repository did for #2151. History was not rewritten.

- Review triage, diff review round 1 (2026-12-22; recorded here because this section is outside the approval
  digest): in the `describe_tool_input` JSON fallback, a key with no footer also redacted the sibling fields
  after it, so `138c918c` made `_mask` scrub each string value before serializing. The same round's rule-order
  note on `redact()` stays with olafkfreund/Factory#4039, as the shared plan records.
- Review triage, diff review round 2 (2026-12-22): B1 confirmed. That per-value scrub removed a key's header
  before the final scrub saw the serialized JSON, so a body held in later array elements or fields stayed, which
  is weaker than `dev` (breaks O4). Fixed by reverting the per-string branch. C2 (`.gitleaksignore` is not in
  `files:`) is accepted, not blocking; see above.
- Accepted over-redaction: in the JSON fallback a key with no footer hides the fields after it in this short
  log description. Chosen as the fail-closed option.
- `test_a_cut_key_in_the_json_fallback_keeps_the_other_fields` is replaced by
  `test_a_key_split_across_json_fields_leaves_no_body` (array elements, two fields, no footer). It failed before
  the revert (1 failed, 19 passed in `apps/backend/task_logger`) and passes after it (20 passed).

## Evidence

None yet.

## Review triage

The shared plan's Review triage holds each round and finding; both plans were reviewed together.
