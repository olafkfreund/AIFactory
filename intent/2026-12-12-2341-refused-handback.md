---
status: approved
issue: 2341
author: olafkfreund
---

# Intent: a fix that TFactory refuses is logged and shown on the task

## Problem

After a correction is pushed, `send_fix_completed` (`apps/backend/pfactory/tfactory_client.py`) reports the new commit to TFactory. When TFactory answers with a non-2xx status, such as 409 `checkout_failed`, AIFactory returns `sent: False, reason: http_error` and keeps `handback_pushed.json`. Nothing else happens:

- the response body, which holds TFactory's reason, is dropped and never logged;
- the delivery is retried only if a later `publish_correction` or a duplicate receipt happens to trigger one;
- the task shows nothing, so a fix that TFactory will never accept goes unnoticed while the TFactory task stays `triaged`.

TFactory#1803 adds more 409 refusals (no base clone), so this case becomes more common.

## Proposed outcome

- **O1.** A non-2xx answer to a fix report is logged once with its status and body. Secret-shaped text in the body is redacted and control characters are escaped.
- **O2.** When the status means the same report will be refused again (a 4xx other than 408, 425 and 429), the refusal is recorded for the task, and the task list shows the task as needing a person, with TFactory's status and reason.
- **O3.** A 5xx, a 408, 425 or 429, or a transport error does not mark the task; delivery stays retryable as today.
- **O4.** A later report that TFactory accepts, or a new handback for the task, clears the record, and the task no longer shows the refusal.

## Affected users and systems

- AIFactory backend: `pfactory/tfactory_client.py` (`send_fix_completed`) and its three call sites in `qa/correction.py`.
- AIFactory web server: the task view (`server/routes/task_service.py`).
- People who watch the AIFactory board: a refused fix shows up as a task in human review.

## Constraints

- The backend must not import the web-server package, and only the web server writes `task_control.json`. The backend can only leave a file in the spec directory for the web server to read.
- A person's own control decision on the task keeps priority over anything derived from files.
- No new retry loop, no alerting channel and no TFactory change in this task.
- No deploy, chart or secret change.

## Open questions

None.
