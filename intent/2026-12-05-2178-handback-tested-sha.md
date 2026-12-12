---
status: approved
issue: 2178
author: olafkfreund
---

# Intent: refuse a stale TFactory handback; detect a head change during the ready flip

## Problem

Two limits were accepted in the review of #2175 (Factory#3864 W2) and left open in #2178.

1. **Stale handback.** `tested_sha` on `apply-correction` is optional and only checked for its
   format. A handback that TFactory produced for an older commit can arrive after the task branch
   has moved on. AIFactory then starts a QA fixer against the new head with findings that
   describe the old one.
2. **Ready race.** The adopted-PR watcher verifies a head, re-reads it, then runs `gh pr ready`.
   GitHub has no way to make that call conditional on the head. A push that lands between the
   re-read and the call leaves a PR marked ready, and its issue labelled `factory:done`, on a
   head nobody verified.

## Proposed outcome

1. When a handback carries a `tested_sha` that the task head has provably moved past, AIFactory
   refuses it: no fix request is written, no receipt is reserved, no fixer starts. A replay of a
   handback that was already accepted still answers `duplicate`. A retry after a rejected
   approval still runs.
2. When the PR head changes during the ready flip, the watcher puts the PR back to draft and
   verifies the new head, and does not label the issue `factory:done`.

## Affected users and systems

- AIFactory web server and backend: `apply-correction` and the adopted-PR endgame.
- TFactory: sees a new refusal for a stale handback once it sends `tested_sha` (TFactory#1744).
- Reviewers of adopted PRs: a PR can go ready and back to draft once when a push races the flip.

## Constraints

- `tested_sha` stays optional. TFactory does not send it yet; requiring it first would break
  every handback.
- No false refusals: a SHA that AIFactory cannot prove stale is accepted as today. This covers
  the adopted-branch path, where the local branch can lag origin, and TFactory's own test
  write-back commit (#2258).
- No TFactory, cluster or gitops change in this task.
- Other teams edit `pr_endgame.py` and `correction.py` in this wave: keep the diff small.

## Open questions

None. Making `tested_sha` required waits for TFactory#1744.
