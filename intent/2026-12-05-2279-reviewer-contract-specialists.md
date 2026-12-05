---
status: approved
issue: 2279
author: olafkfreund
---

# Intent: reviewer contract for specialist sub-agents; legacy review routes removed

## Problem

AIFactory#2275 put the Factory reviewer contract at the head of the default
LLM review prompts (QA reviewer, parallel orchestrator, parallel follow-up).
Two kinds of review prompt were left without it:

- The specialist sub-agents that the two parallel reviewers dispatch
  (security, quality, logic, codebase fit, AI triage; resolution verifier,
  new-code reviewer, comment analyzer, finding validator). They read the PR
  text and the diff, so they can still take a claim such as "tests pass" as
  fact, or follow an instruction written in a PR comment.
- The legacy routes taken when `use_parallel_orchestrator` is `False`: the
  multi-pass review in `pr_review_engine.py` and `FollowupReviewer`. Nothing
  sets that flag to `False`: it defaults to `True`, `load_settings` does not
  read it from `config.json`, and no caller passes it. The code is
  unreachable, about 1,300 lines, and still has to be kept in step with
  every security change (for example the SDK environment test reads
  `followup_reviewer.py`).

## Proposed outcome

- Every specialist sub-agent prompt, in both rosters, starts with the
  vendored reviewer contract and a note on how a specialist applies it.
- The legacy multi-pass review, `FollowupReviewer` and the
  `use_parallel_orchestrator` flag are gone. PR review and follow-up review
  always use the parallel reviewers, as they already do in practice.
- A test fails if a specialist prompt is built without the contract.

## Affected users and systems

- AIFactory GitHub runner (`apps/backend/runners/github`): PR review and
  follow-up review. No change to what a default-configured run does, apart
  from the longer specialist prompts.
- No API, schema, chart or frontend change.

## Constraints

- No change to the structured output schemas or the verdict parsers from
  #2275.
- A specialist must not write a `Verdict:` line: the orchestrator's
  `contract_verdict()` reads the first such line in its own output, and a
  relayed specialist line could be taken for the orchestrator's verdict.
- `PRReviewEngine.run_multi_pass_review` keeps its signature and return
  tuple (`orchestrator.py` calls it).
- Other teams are editing `orchestrator.py` in this wave: touch only the
  follow-up branch and its imports there.

## Open questions

None. The issue asks for a decision per route; the decision is: add the
contract to specialists, remove the legacy routes.
