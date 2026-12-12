---
status: approved
issue: 2343
intent: intent/2026-12-12-2343-redrive-review-reason.md
---

# Spec: a stalled peer review shows a badge and its reason, and no merge review

## Design

This builds on #2341 (pull request #2346). That change adds `review_detail` to the API's `Task`, `reviewDetail` to `task_to_dict` and to the frontend `Task`, and a plain-text line in the task detail header for the reason `handback_refused`. Line numbers below are for `dev` after #2346 merges.

### `apps/web-server/server/services/task_control.py`, `write_control`

A new keyword argument `review_detail: str | None = None`, stored as `reviewDetail` in `task_control.json`. The detail belongs to the reason it was written with:

- a write that passes `review_reason` stores `review_detail` when given and removes `reviewDetail` when not;
- a write with `clear_review_reason=True` removes `reviewDetail`;
- a write that touches neither (status only) leaves both as they are, as it does for `reviewReason` today.

`CONTROL_FIELDS` is not changed: the read-time migration from an old `implementation_plan.json` has no detail to carry.

### `apps/backend/qa/review_redrive.py`

A module constant `REVIEW_STALLED = "review_stalled"`. The escalation strike calls `write_control(main_spec_dir, status="human_review", review_reason=REVIEW_STALLED, review_detail=<sentence>, updated_by="review_redrive")`. The sentence is the one `_escalation_reason` builds today, unchanged. The returned action record has `reviewReason: "review_stalled"` and a new `reviewDetail` with the sentence. `WriteControlFn`'s comment names the new argument.

### `apps/web-server/server/routes/task_service.py`, `load_spec_metadata`

In the control overlay, where #2341 sets `metadata["reviewDetail"] = None` when a control status replaces the derived one, take the control state's own detail instead: `control.get("reviewDetail")`. A control state without a detail still gives `None`, so #2341's rule ("a control decision hides the refusal's sentence") holds.

### Frontend (`apps/frontend-web`)

- `ReviewReason` gains `'review_stalled'`.
- `REVIEW_REASON_BADGES` gains its badge: label "Review stalled", warning variant, label key `reviewReason.reviewStalled` in the three locale files.
- `showsMergeReview` returns false for it: the peer review never ran, so the task is not ready to merge.
- The header line from #2341 is shown for both reasons that carry a sentence. The condition `reviewReason === 'handback_refused'` becomes a membership test in a small exported set, `REVIEW_REASONS_WITH_DETAIL` (`handback_refused`, `review_stalled`), next to the badge table.

## Alternatives rejected

- **Keep the sentence in `reviewReason` and teach the frontend to show unknown values.** The value is compared with fixed tokens in many places on both sides; a free sentence in it is what caused this defect.
- **A marker file like #2341's.** The escalation already goes through the control writer, which is the web server's own store; the detail belongs next to the status and reason it explains.
- **Leave `showsMergeReview` true for a stalled review.** The issue names this as the defect: the merge review is offered for work nobody reviewed.
- **Rewrite control files of tasks escalated before this change.** They keep the sentence in `reviewReason` until their next control write. A migration would need to recognise the sentence by its text; left out, and noted for the manager.
- **Let every status-only write clear the detail.** It would differ from how `reviewReason` behaves and would drop the sentence on unrelated writes, such as a checkpoint.

## Risks

- **Order with #2346.** Both changes edit the same union, badge table, `showsMergeReview` and header line. This one is implemented on top of #2346 after it merges; if #2346 changes in review, the line hints here move.
- **A detail that outlives its status.** A status-only write leaves reason and detail in the control file. The frontend shows the line only for `human_review` with a reason in the set, so a stale pair is not displayed for a running task.
- **Other writers.** Fourteen modules call `write_control`; none passes `review_detail`, so each of their reason writes removes a leftover detail. That is the intended rule (O4).
- **Tasks escalated earlier** still show no badge and still offer the merge review until their next control write.
- **Hosts.** No host-specific risk: no deploy or configuration change.

## Verification

- O1, O2: `tests/test_review_redrive.py` and `tests/test_kubejob_review_redrive.py`: after the escalation strike the control file has `reviewReason == "review_stalled"` and a `reviewDetail` naming the cycle; the action record carries both. A web-server test builds the task from that spec directory: `review_reason == "review_stalled"`, `review_detail` is the sentence, and `task_to_dict` emits both.
- O3: frontend tests: the reason has a "Review stalled" badge, `showsMergeReview` is false for it, the header shows the sentence for it and still for `handback_refused`, and not for `errors`.
- O4: `write_control` tests: a reason write without a detail removes a stored detail; `clear_review_reason` removes it; a status-only write keeps it.
- #2341's tests pass unchanged. Ruff and mypy ratchets, frontend type check, lint and tests pass.
