---
status: approved
issue: 2343
author: olafkfreund
---

# Intent: a stalled peer review shows a badge and its reason, and no merge review

## Problem

When a requested peer review is never started, `qa/review_redrive.py` escalates the task to a person: it writes the control status `human_review` and puts a whole sentence into `reviewReason` ("Peer review stalled: cycle 3 was requested but never started after 1 automated nudge(s). Escalated for human review.").

The frontend treats `reviewReason` as a closed set of values, so the sentence goes wrong in three places:

- `reviewReasonBadge()` returns nothing for a value outside the set, so the task shows no badge;
- no component shows `reviewReason` as text, so the sentence is never seen;
- `showsMergeReview()` is true for any unknown value, so the board and the task detail offer the merge review for a task whose review never happened.

## Proposed outcome

- **O1.** A task escalated for a stalled peer review has a fixed review reason, `review_stalled`, in the control state and in the task the API returns.
- **O2.** The sentence that explains the escalation is kept with the task and returned in the detail field that #2341 adds (`reviewDetail`).
- **O3.** The frontend shows a "Review stalled" badge for that reason, shows the sentence in the task detail header, and does not offer the merge review.
- **O4.** A later control write that sets another review reason, or clears it, also removes the sentence, so a detail never outlives the reason it explains.

## Affected users and systems

- AIFactory backend: `qa/review_redrive.py`.
- AIFactory web server: `services/task_control.py` (`write_control`), the task view (`routes/task_service.py`).
- AIFactory frontend: the review-reason set, its badge table, `showsMergeReview`, the task detail header.
- People who watch the board: a stalled review is visible and no longer looks ready to merge.

## Constraints

- Builds on #2341 (pull request #2346), which adds `review_detail` / `reviewDetail` and the header line. This task is implemented after #2346 merges and touches the same frontend switch.
- The backend does not import the web-server package; the control writer stays injected into `process_untouched_review`.
- Not in this task: tasks that were escalated before this change keep the sentence in `reviewReason` in their control file. They are not rewritten.
- No deploy, chart or secret change.

## Open questions

None.
