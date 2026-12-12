---
status: draft
issue: 2341
spec: spec/2026-12-12-2341-refused-handback.md
tiers:
  1: "standard — local logic in one function plus one cleanup line, with regression tests; redaction reuses the existing helper"
  2: "standard — one read in the task view with regression tests; no security, concurrency or deploy change"
reviewers:
  - claude (plan) # the steps are not light; a fresh Opus agent reviews the plan
  - claude (diff) # a fresh Opus agent reviews the diff against this plan
files:
  - intent/2026-12-12-2341-refused-handback.md
  - spec/2026-12-12-2341-refused-handback.md
  - plan/2026-12-12-2341-refused-handback.md
  - apps/backend/pfactory/tfactory_client.py
  - apps/backend/qa/correction.py
  - apps/web-server/server/routes/task_service.py
  - tests/test_handback_refused.py # new: sender and apply_correction cases
  - apps/web-server/tests/test_task_refused_handback.py # new: task view cases
dependencies: []
---

# Plan: a fix that TFactory refuses is logged and shown on the task

AIFactory, branch `fix/2341-refused-handback` off `dev` (`461f061c`). The PR says `Closes #2341`. The team lead implements both steps itself, in order, so there is no `coders:` entry.

## Decisions carried from the spec

- **D1 Log.** `apps/backend/pfactory/tfactory_client.py`, `send_fix_completed` (about lines 1137-1275): when the poster's result is not ok, log one `_log.warning`. With a status: TFactory task id, head commit, status and body, each through `sanitize_log`; the body first through `factory_common.secrets.redact`. Without a status (transport error): the same line without status and body. Import `redact` at module top next to `sanitize_log`.
- **D2 Classify.** A module constant `_RETRYABLE_4XX = frozenset({408, 425, 429})` and a refusal test: `isinstance(status, int) and 400 <= status < 500 and status not in _RETRYABLE_4XX`. Everything else that fails stays retryable.
- **D3 Record.** A module constant `_HANDBACK_REFUSED = "handback_refused.json"` and a small helper `_refusal_reason(body: object) -> str`: if the body parses as a JSON object whose `detail` is an object with a string `reason`, use that; if `detail` is a string, use that; otherwise the raw body text. The result goes through `redact` and is cut to 500 characters. On a refusal write `spec_dir / _HANDBACK_REFUSED` with `head_sha`, `status`, `reason` and `at` (ISO time, UTC). An `OSError` on that write is logged and does not change the return value.
- **D4 Clear.** When the result is ok, `(spec_dir / _HANDBACK_REFUSED).unlink(missing_ok=True)`.
- **D5 Return.** The failure dict gains `"refused": True` only for a refusal. `sent`, `reason` and `status` are unchanged. No caller changes; `handback_pushed.json` and the `.pushed` receipt are kept as today.
- **D6 New cycle.** `apps/backend/qa/correction.py`, `apply_correction` (about line 649): next to `(spec / "handback_pushed.json").unlink(missing_ok=True)` add the same for `handback_refused.json`.
- **D7 Task view.** `apps/web-server/server/routes/task_service.py`, `load_spec_metadata` (starts about line 501): directly before the `task_control.read_control` overlay (about line 903), read `spec_dir / "handback_refused.json"`. If it parses to an object, set `metadata["status"] = "human_review"` and `metadata["reviewReason"] = f"TFactory refused the fix ({status}): {reason}"`. An unreadable or non-object file is ignored. The control overlay stays last, so a control decision wins.
- **D8 First refusal, not a count.** There is no retry loop, so a count of N may never be reached; a 4xx for the same commit is deterministic.
- **Not done:** no retry loop, no alert channel, no write to `task_control.json` from the backend, no change to the worktree sync allowlist (`agent_worktree_sync.py`, which must not carry this file), no TFactory change, no change to `send_handoff` or `send_pr_attach`.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 A non-2xx answer to a fix report is logged once with its status and body, secrets redacted and control characters escaped | tests/test_handback_refused.py: log case | pre-merge |
| O2 A status that will be refused again is recorded for the task, and the task list shows the task as needing a person with TFactory's status and reason | tests/test_handback_refused.py: record case; apps/web-server/tests/test_task_refused_handback.py: task view cases | pre-merge |
| O3 A 5xx, a 408, 425 or 429, or a transport error does not mark the task; delivery stays retryable | tests/test_handback_refused.py: retryable cases | pre-merge |
| O4 A later accepted report, or a new handback for the task, clears the record and the task no longer shows the refusal | tests/test_handback_refused.py: clear cases; apps/web-server/tests/test_task_refused_handback.py: no-file case | pre-merge |

## Steps

1. Sender: tests first, then D1-D6.
   - Create `tests/test_handback_refused.py`. Every test is typed (`-> None`, typed arguments). A helper builds a spec directory that `send_fix_completed` accepts, as scenario 4 of `apps/web-server/tests/test_w2_approved_branch_handoff.py` does (about lines 355-500): `handback_received.json` with `tfactory_task_id`, `task_metadata.json`, `TFACTORY_BASE_URL` and a handback token in the environment, and an explicit 40-hex `head_sha` so no git repository is needed. Each test passes its own `poster`.
     - (a) Log: the poster answers `{"ok": False, "status": 409, "body": <JSON detail with reason "no base clone for project 'demo'\nBearer <secret-shaped token>">}`. With `caplog` at WARNING on `pfactory.tfactory_client`: exactly one record; its message holds `409`, `no base clone`, the redaction placeholder and an escaped newline; it holds neither the raw token nor a raw newline.
     - (b) Record: the same call returns `sent False`, `reason "http_error"`, `status 409`, `refused True`; `handback_refused.json` holds the head commit, `409` and a `reason` that starts with `no base clone` and has no raw token. Also: a string `detail` is used as the reason, and a non-JSON body of 3,000 characters is stored cut to 500.
     - (c) Parametrised over 401, 403, 404 and 422: `refused True` and the file exists.
     - (d) Parametrised over 500, 503, 408, 425, 429 and a poster that raises: no `handback_refused.json`, no `refused` key, and `reason` as today (`http_error` or `error`).
     - (e) Clear on success: a refusal, then a second call with a different head commit and an ok poster: `sent True` and the file is gone.
     - (f) New cycle: with the setup of `test_duplicate_handoff_does_not_rerun_fixer` in `tests/test_handback_contract.py` (about line 396), a spec directory that holds `handback_refused.json` gets a new, valid `apply_correction` call; afterwards the file is gone.
   - Run the tests before the code change and record the red result: (a), (b), (c), (e) and (f) fail; (d) passes already.
   - Apply D1-D6.

   → verify by:
   ```bash
   cd /tmp/claude-1000/s/923992629301/scratchpad/wt/aif2341 || exit 1
   V=/mnt/code/Source-home/GitHub/AIFactory/apps/backend/.venv/bin
   env -u PYTHONPATH PYTHONPATH=apps/backend:apps/web-server $V/python -m pytest -q -p no:cacheprovider tests/test_handback_refused.py tests/test_handback_contract.py tests/test_pfactory_tfactory_client.py apps/web-server/tests/test_w2_approved_branch_handoff.py
   $V/python scripts/cq_ratchet.py --base origin/dev --ruff $V/ruff --config standards/ruff.toml --paths 'apps/backend/*.py' 'apps/web-server/*.py' 'scripts/*.py'
   ```
   Expected: all pass; the ratchet reports no regression.
   Red run: the first command's new tests before D1-D6, as listed above.
   Deps: none
   Traps:
   - The ratchet compares committed `HEAD` with `origin/dev`: commit first, then run it. `send_fix_completed` already carries `noqa` for branch and statement counts; keep the added code in helpers (`_refusal_reason`, a `_record_refusal`) so no count rises.
   - Write the file outside the `handback_sent.lock` block; nothing else reads it under that lock.
   - Do not log or store the request headers: they hold the handback token.
   - If the web-server test file cannot be collected together with `tests/` in one pytest run, run it as a second command and record that under Deviations.
   - `git commit --no-verify`; CI gates.

2. Task view: tests first, then D7.
   - Create `apps/web-server/tests/test_task_refused_handback.py`, typed. A helper makes a minimal spec directory (a `spec.md`, as the other `load_spec_metadata` tests do; see `tests/test_corrupt_plan_status.py`).
     - (g) With `handback_refused.json` `{"head_sha": ..., "status": 409, "reason": "no base clone for project 'demo'"}`: `load_spec_metadata` returns `status == "human_review"` and a `reviewReason` containing `409` and `no base clone`.
     - (h) Without the file: the status and `reviewReason` are what the same directory gives on `dev` (compare with a call made before the file is written).
     - (i) With the file and a `task_control.json` written through `task_control.write_control(spec_dir, status="in_progress")`: the status is `in_progress`.
     - (j) With the file holding invalid JSON, and holding a JSON list: no change to the status, no exception.
   - Run before the code change and record the red result: (g) fails; (h), (i) and (j) pass already.
   - Apply D7.

   → verify by:
   ```bash
   cd /tmp/claude-1000/s/923992629301/scratchpad/wt/aif2341 || exit 1
   V=/mnt/code/Source-home/GitHub/AIFactory/apps/backend/.venv/bin
   env -u PYTHONPATH PYTHONPATH=apps/backend:apps/web-server $V/python -m pytest -q -p no:cacheprovider apps/web-server/tests/test_task_refused_handback.py apps/web-server/tests/test_overlay_durable_status.py apps/web-server/tests/test_task_branch.py tests/test_corrupt_plan_status.py
   $V/python scripts/cq_ratchet.py --base origin/dev --ruff $V/ruff --config standards/ruff.toml --paths 'apps/backend/*.py' 'apps/web-server/*.py' 'scripts/*.py'
   ```
   Expected: all pass; the ratchet reports no regression.
   Red run: (g) before D7.
   Deps: 1
   Traps:
   - Put the read before the control overlay, not after it.
   - `reviewReason` values are also matched as fixed tokens elsewhere (`errors`, `completed`, `plan_review`, `qa_rejected`). Search the web server and the UI for code that switches on `review_reason` and confirm an unknown sentence falls through to a plain display, as the `review_redrive` sentence does. If it does not, stop and report.
   - `git fetch origin` before the last ratchet run; if `origin/dev` moved, rebase the unpushed branch first.

## Post-merge

1. Released with the next AIFactory image. Nothing else.

## Tests

The step 1 and step 2 commands: all pass, the ratchet reports no regression. Red runs before each fix as listed in the steps.

## Rollback

Revert the merge commit. A `handback_refused.json` left in a spec directory is then ignored.

## Deviations

None yet.

## Evidence

## Review triage
