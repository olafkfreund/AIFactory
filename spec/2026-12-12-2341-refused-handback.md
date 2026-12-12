---
status: approved
issue: 2341
intent: intent/2026-12-12-2341-refused-handback.md
---

# Spec: a fix that TFactory refuses is logged and shown on the task

## Design

### `apps/backend/pfactory/tfactory_client.py`, `send_fix_completed`

All three call sites (two in `publish_correction`, one in the duplicate-receipt replay in `apply_correction`) go through this function, so the change is made once, here.

- **Log.** When the poster's result is not ok and carries a status, log one warning: the TFactory task id, the head commit, the status and the body. The body goes through `factory_common.secrets.redact` (the existing redaction helper) and then `sanitize_log`, as the other values do. A transport error (no status) is logged without a body.
- **Classify.** A refusal is a status from 400 to 499 other than 408, 425 and 429. The same payload and the same commit get the same answer for these, so waiting does not help. Everything else that fails (5xx, 408, 425, 429, transport error) stays retryable and is only logged.
- **Record.** On a refusal, write `handback_refused.json` in the spec directory: `head_sha`, `status`, `reason`, `at`. `reason` is the redacted body, cut to 500 characters; when the body is JSON with a `detail.reason` or a string `detail` (TFactory's 409 shape is `{"detail": {"action", "reason", "task_id"}}`), that text is used instead of the raw body.
- **Clear.** When a report is accepted, remove `handback_refused.json`.
- **Return.** The failure result gains `refused: True` for a refusal. `sent`, `reason` and `status` are unchanged, so no caller changes.
- `handback_pushed.json` and the `.pushed` receipt are kept as today, so the existing replay paths can still deliver later.

### `apps/backend/qa/correction.py`, `apply_correction`

Where a new handback removes `handback_pushed.json` (after the receipt reservation, about line 649), also remove `handback_refused.json`: a new cycle starts clean.

### `apps/web-server/server/routes/task_service.py`

In the function that builds a task's metadata from the spec directory, directly before the `task_control` overlay (about line 903): if `handback_refused.json` is readable and is an object, set `status` to `human_review` and `reviewReason` to `TFactory refused the fix (<status>): <reason>`. The control overlay still runs after it, so a person's or the system's own control decision wins, as for every other file-derived status.

`reviewReason` already carries free text: `qa/review_redrive.py` writes a sentence there.

### Why the first refusal and not a count

The issue allows either "after N refusals" or "a non-retryable reason". A count needs retries, and there is no retry loop: a second attempt happens only if another correction or a duplicate receipt arrives. A count of N would therefore often never be reached, which is the reported defect again. A 4xx for the same commit is deterministic, so the first one is enough.

## Alternatives rejected

- **Write `task_control.json` from the backend.** Only the web server writes it, and the backend cannot import the web-server package.
- **Inject a control writer into `publish_correction` and `apply_correction`.** Three call paths and two modules would grow a parameter; a file the web server reads needs none.
- **Add `handback_refused.json` to the worktree sync allowlist.** The file is written in the main spec directory by the control plane. Syncing it from the worktree would let the agent forge or erase it.
- **Delete `handback_pushed.json` on a refusal.** It would stop the replay that could still succeed after someone repairs TFactory (for example registers the project).
- **A new retry loop or an alert channel.** Out of scope; the task state is the alert.
- **Treat only 409 as a refusal.** 401, 403, 404 and 422 are just as permanent for the same request.

## Risks

- **A 4xx that is transient after all.** If TFactory answers 409 for a state that clears by itself, the task shows human review although a later replay would work. The record clears on the next accepted report, and nothing is deleted, so the cost is a task flagged early.
- **The task shows human review while a person has set another status.** The control overlay wins, so the refusal is then hidden. Accepted: it is the existing priority rule.
- **Secrets in the body.** The body is TFactory's error text. It is redacted before it is logged or stored, and cut to 500 characters in the file.
- **Stale record.** If the spec directory is reused without a new handback, the record stays until the next accepted report. It names the commit it belongs to.
- **Hosts.** No host-specific risk: no deploy or configuration change.

## Verification

- O1: a test posts through an injected poster that answers 409 with a body containing a secret-shaped token and a newline; the captured log record has the status, the reason, a redaction placeholder and no raw token or raw newline.
- O2: the same call leaves `handback_refused.json` with the commit, status 409 and TFactory's `detail.reason`, returns `refused: True`, and keeps `handback_pushed.json` semantics (`sent: False`, `reason: http_error`). A web-server test builds a task from a spec directory holding that file and gets `human_review` with a review reason naming the status and reason; with a `task_control.json` status present, the control status wins.
- O3: parametrised over 500, 503, 408, 425, 429 and a raising poster: no `handback_refused.json`, no `refused` key.
- O4: a refusal followed by an accepted report removes the file; `apply_correction` with a new receipt removes it.
- The existing `send_fix_completed` and handback tests pass unchanged; ruff and the code-quality ratchet pass.
