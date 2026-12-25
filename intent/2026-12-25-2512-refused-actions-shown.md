---
status: approved
issue: 2512
author: olafkfreund
---

# Intent: show the server's refusal for the other portal actions (#2512)

Decided by the manager on the owner's pre-approval of 2026-12-23.

## Problem

The API client answers `{ success: false, error }`; it does not throw. #2505
fixed two pages. Settings saves, the env auto-save, the git provider fields, the
default branch, PR reviews, Insights, the onboarding LLM step and the Auto Fix
button still drop the answer. Some keep the refused value or spin forever.

## Outcome

An action a person started shows the reason and leaves no wrong value on the
page. Background saves only log. Typing a token still works.

## Affected

Portal users without the needed project role, and anyone whose save the server
refuses.

## Constraints

Frontend only. Reuse the #2505 pattern. Lint limit 2039 warnings.

## Open questions

None.
