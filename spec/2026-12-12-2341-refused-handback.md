---
status: approved
issue: 2341
intent: intent/2026-12-12-2341-refused-handback.md
---

# Spec: a fix that TFactory refuses is logged and shown on the task

## Design

### `apps/backend/pfactory/tfactory_client.py`, `send_fix_completed`

All three call sites (two in `publish_correction`, one in the duplicate-receipt replay in `apply_correction`) go through this function, so the change is made once, here.

- **Clean the body first.** One helper turns the response body into safe text, in this order:
  1. replace every occurrence of the handback token that was sent, and of each secret it can come from (`TFACTORY_HANDBACK_SECRET`, `APP_INBOUND_HANDBACK_SECRET`, the configured TFactory token), with the redaction placeholder. These are opaque strings that no pattern recognises, and a server may echo one in a 401 body;
  2. `factory_common.secrets.redact` (the existing redaction helper) for secret-shaped text;
  3. `sanitize_log` for control characters;
  4. cut to length.
  The poster keeps up to 2,000 characters of the body today. It cuts after cleaning is impossible there, because the poster does not know the token, so `_httpx_poster` raises its cut to 64 KiB, kept only as a bound on memory, and the helper cuts to the short lengths after cleaning. A secret is then not split by the short cut and cannot slip past the patterns.
- **Log.** When the poster's result is not ok and carries a status, log one warning: the TFactory task id, the head commit, the status and the cleaned body (cut to 2,000 characters). A transport error (no status) is logged without a body.
- **Classify.** A refusal is a status from 400 to 499 other than 408, 425 and 429. The same payload and the same commit get the same answer for these, so waiting does not help. Everything else that fails (5xx, 408, 425, 429, transport error) stays retryable and is only logged.
- **Record.** On a refusal, write `handback_refused.json` in the spec directory: `head_sha`, `status`, `reason`, `at`. `reason` is the cleaned text cut to 500 characters. When the body is JSON with a `detail.reason` or a string `detail` (TFactory's 409 shape is `{"detail": {"action", "reason", "task_id"}}`), that text is cleaned and used instead of the whole body.
- **Clear.** When a report is accepted, remove `handback_refused.json` if it names the same commit as the accepted report, or a commit that is an ancestor of it. A late success for an older commit must not erase the refusal of a newer one. If the ancestry cannot be decided (no repository at hand, a git error or a timeout), the file is removed only for the same commit.
- **Lock.** The write and the removal happen inside the second `handback_sent.lock` block, where the delivery result is already recorded, so two concurrent reports cannot interleave a write and a removal. The ancestry question is answered before the lock is taken (it runs git, with a 10-second limit), so the lock is never held across a git call. Under the lock the file is read again and removed only if it still names the commit the answer was for.
- **Return.** The failure result gains `refused: True` for a refusal. `sent`, `reason` and `status` are unchanged, so no caller changes.
- `handback_pushed.json` and the `.pushed` receipt are kept as today, so the existing replay paths can still deliver later.

### `apps/backend/qa/correction.py`, `apply_correction`

Where a new handback removes `handback_pushed.json` (after the receipt reservation, about line 649), also remove `handback_refused.json`: a new cycle starts clean.

### `apps/web-server/server/routes/task_service.py` and `task_models.py`

In `load_spec_metadata`, at the `task_control` overlay (about line 903): if `handback_refused.json` is readable, is an object and is newer than the control state (rule below), set `status` to `human_review`, `reviewReason` to the fixed value `handback_refused`, and a new metadata key `reviewDetail` to one sentence:

- for 401, 403 and 404: `TFactory rejected the handback (<status>): <reason>`. The request never reached a decision about the fix; the credentials or the task are wrong;
- for every other refusal: `TFactory refused the fix (<status>): <reason>`.

**Which wins, the refusal or the control state.** The control store is not only a person's decision: the build writes a control status at every checkpoint (`_update_plan_status`), so most tasks have one, and "control always wins" would hide nearly every refusal. The rule is by time: the refusal is shown when its `at` is later than the control state's `updatedAt`, or when the control state has no status or no readable `updatedAt`. A control decision written after the refusal wins, and `reviewDetail` is then empty. Both timestamps are written as UTC ISO strings by the same kind of clock call; a refusal whose `at` cannot be read is ignored.

`Task` gains `review_detail: str | None`, filled from `reviewDetail` where `review_reason` is filled today, and `task_to_dict` (the one place the API's task is turned into the frontend's camelCase shape) emits `reviewDetail` next to `reviewReason`.

### Frontend (`apps/frontend-web`)

`reviewReason` is a closed union there, and several views switch on it; a free sentence in it would show no badge and offer the merge review. So:

- `ReviewReason` gains `'handback_refused'`.
- `REVIEW_REASON_BADGES` gains its badge: label "TFactory refused", destructive variant, with the label key in the three locale files.
- `showsMergeReview` returns false for it: the fix was not accepted, so there is nothing to merge.
- `Task` gains `reviewDetail?: string`. The server already sends camelCase (`task_to_dict`), so the frontend needs no conversion.
- The task detail header shows `reviewDetail` as a line under the badges, and the task card shows it as the badge's tooltip, only when the status is `human_review` and the reason is `handback_refused`. It is rendered as plain text.

### Why the first refusal and not a count

The issue allows either "after N refusals" or "a non-retryable reason". A count needs retries, and there is no retry loop: a second attempt happens only if another correction or a duplicate receipt arrives. A count of N would therefore often never be reached, which is the reported defect again. A 4xx for the same commit is deterministic, so the first one is enough.

## Alternatives rejected

- **A sentence in `reviewReason`.** The frontend treats it as a closed union: no badge, and the merge review would be offered for a refused fix. (`qa/review_redrive.py` writes a sentence there today; that gap is tracked separately and is not changed here.)
- **Write `task_control.json` from the backend.** Only the web server writes it, and the backend cannot import the web-server package.
- **Inject a control writer into `publish_correction` and `apply_correction`.** Three call paths and two modules would grow a parameter; a file the web server reads needs none.
- **Add `handback_refused.json` to the worktree sync allowlist.** The file is written in the main spec directory by the control plane. Syncing it from the worktree would let the agent forge or erase it.
- **Delete `handback_pushed.json` on a refusal.** It would stop the replay that could still succeed after someone repairs TFactory (for example registers the project).
- **A new retry loop or an alert channel.** Out of scope; the task state is the alert.
- **Treat only 409 as a refusal.** 401, 403, 404 and 422 are just as permanent for the same request.
- **Rely on pattern redaction alone.** The handback token is an opaque string; no pattern matches it.

## Risks

- **Secrets in the body.** This is the security boundary of the change: TFactory's error text is logged, stored in a file and shown in the UI. The configured tokens are replaced by value before pattern redaction, and the cut comes last. A secret of some other system that has no recognised shape and is echoed by TFactory would still pass; TFactory's own error bodies do not carry such values.
- **A token rotated after a 401.** Fixing the credentials does not clear the record by itself: nothing re-sends the report until a replay (a new correction or a duplicate receipt). The task keeps showing the rejection until then, or until a person moves it.
- **A 4xx that is transient after all.** If TFactory answers 409 for a state that clears by itself, the task shows human review although a later replay would work. The record clears on the next accepted report, and nothing is deleted, so the cost is a task flagged early.
- **A control write just after the refusal hides it.** Any control status written after the refusal wins, including a checkpoint write from a build that is still running. A handback refusal comes after the fix run has ended, so this needs a new run, which is a new state anyway.
- **Clock comparison.** The refusal's time and the control store's time are both taken in the web-server process on the same host, so they are comparable.
- **No live update.** No websocket event is sent for a refusal. The board shows it on its next fetch of the task list.
- **Stale record.** If the spec directory is reused without a new handback, the record stays until the next accepted report. It names the commit it belongs to.
- **Frontend.** A new union member makes the badge table a compile error until its badge is added; the type check catches a missed place.
- **Hosts.** No host-specific risk: no deploy or configuration change.

## Verification

- O1: a test posts through an injected poster that answers 409 with a body containing a GitHub-token-shaped value (`ghp_` plus 36 alphanumerics) and a newline; the captured log record has the status, the reason, the redaction placeholder and no raw token or raw newline. A second test answers with a non-JSON body holding a raw newline and an escape character and finds both escaped. A third answers 401 with a body that echoes the configured opaque handback token: the token appears in none of the log, the file and the task's `reviewDetail`. A fourth puts a token-shaped value across the 2,000-character boundary of a long body and finds it redacted.
- O2: the 409 call leaves `handback_refused.json` with the commit, status 409 and TFactory's `detail.reason`, returns `refused: True`, and keeps `sent: False`, `reason: http_error`. A web-server test builds a task from a spec directory holding that file and gets `human_review`, `handback_refused` and a detail naming the status and reason; 401, 403 and 404 give the "rejected the handback" wording; with a `task_control.json` status written before the refusal, the refusal is shown; with one written after it, the control status wins and no detail is shown. `task_to_dict` emits `reviewDetail`. Frontend tests: the new reason has a badge, `showsMergeReview` is false for it, and the header renders the detail for a refused handback and not for another reason or status.
- O3: parametrised over 500, 503, 408, 425, 429 and a raising poster: no `handback_refused.json`, no `refused` key.
- O4: a refusal followed by an accepted report for the same commit removes the file; an accepted report for a different, unrelated commit leaves it, as does a git timeout; `apply_correction` with a new receipt removes it.
- The existing `send_fix_completed` and handback tests pass unchanged; ruff and the code-quality ratchet pass; the frontend type check, lint and tests pass.
