---
status: approved
issue: 2275
author: olafkfreund
---

# Intent: AIFactory's LLM reviews follow the Factory reviewer contract

## Problem

AIFactory's LLM reviewers (the QA reviewer and the two GitHub PR
reviewers) are told what to review, not how far to trust what they are
given. A coder's "all tests pass" or a PR body's "no behaviour change" can
be repeated as fact, and "found nothing" reads as ready. Factory#3952 wrote
one reviewer contract for every agent review
(`standards/reviewer-contract.md`): claims are testimony, the verdict starts
at NOT READY, every finding names its cause. AIFactory's prompts do not
carry it.

## Outcome

The QA review prompt and the two default (parallel) GitHub PR review
prompts start with the contract, verbatim, from one vendored copy. The
legacy non-parallel GitHub routes (multi-pass review, `FollowupReviewer`,
used only when `use_parallel_orchestrator` is false) are a follow-up. A review given a false "tests pass" claim treats it
as a claim to check and does not return a ready verdict on it. Existing
output parsing keeps working.

## Affected

The QA reviewer (build QA loop), the parallel PR orchestrator review and
the parallel follow-up review. Users see stricter verdicts and claim
checks in reviews.

## Constraints

- Copy the contract verbatim; name its Factory source and commit.
- Do not change how outputs are parsed, beyond mapping the contract's
  NOT READY onto an existing negative state.
- No new dependency.

## Open questions

None.
