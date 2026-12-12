---
status: draft
issue: 2341
spec: spec/2026-12-12-2341-refused-handback.md
tiers:
  1: "heavy — the response body crosses a secret redaction boundary into a log and a file; file write and removal under a lock"
  2: "standard — one read in the task view and one model field, with regression tests"
  3: "standard — one union member, one badge, one helper branch and one rendered line, with type check and tests"
reviewers:
  - claude (plan) # a step is heavy; a fresh Opus agent reviews the plan (round 2 after r1)
  - claude (diff) # a fresh Opus agent reviews the diff against this plan
files:
  - intent/2026-12-12-2341-refused-handback.md
  - spec/2026-12-12-2341-refused-handback.md
  - plan/2026-12-12-2341-refused-handback.md
  - apps/backend/pfactory/tfactory_client.py
  - apps/backend/qa/correction.py
  - apps/web-server/server/routes/task_service.py
  - apps/web-server/server/routes/task_models.py
  - apps/frontend-web/src/shared/types/task.ts
  - apps/frontend-web/src/shared/constants/task.ts
  - apps/frontend-web/src/shared/i18n/locales/en/tasks.json
  - apps/frontend-web/src/shared/i18n/locales/fr/tasks.json
  - apps/frontend-web/src/shared/i18n/locales/pt-BR/tasks.json
  - apps/frontend-web/src/components/task-detail/TaskHeader.tsx
  - apps/frontend-web/src/components/TaskCard.tsx
  - tests/test_handback_refused.py # new: sender and apply_correction cases
  - apps/web-server/tests/test_task_refused_handback.py # new: task view cases
  - apps/frontend-web/src/stores/__tests__/review-reason.test.ts # new cases for the reason
  - apps/frontend-web/src/components/task-detail/TaskHeader.test.tsx # new: the detail line
dependencies: []
---

# Plan: a fix that TFactory refuses is logged and shown on the task

AIFactory, branch `fix/2341-refused-handback` off `dev` (`461f061c`). The PR says `Closes #2341`. The team lead implements the three steps itself, in order, so there is no `coders:` entry.

## Decisions carried from the spec

- **D1 Clean the body.** `apps/backend/pfactory/tfactory_client.py`: a helper `_clean_refusal_text(text: object, secrets: Iterable[str], limit: int) -> str` that, in this order, (1) replaces every occurrence of each non-empty value in `secrets` with `factory_common.secrets.PLACEHOLDER`, longest value first; (2) runs `factory_common.secrets.redact`; (3) runs `sanitize_log(..., max_length=None)`; (4) cuts to `limit`. In `send_fix_completed` the secrets are the token that was sent plus `TFACTORY_HANDBACK_SECRET`, `APP_INBOUND_HANDBACK_SECRET` and `config["token"]`.
- **D2 Full body from the poster.** `_httpx_poster` returns `resp.text` uncut (`"body": resp.text`); the cut moves into D1. `send_handoff` and `send_pr_attach` do not read `body`, so nothing else changes. Check that with a search before the edit.
- **D3 Log.** When the poster's result is not ok, one `_log.warning`. With a status: TFactory task id, head commit, status (each through `sanitize_log`) and the body through D1 with limit 2,000. Without a status (transport error): the same line without status and body.
- **D4 Classify.** A module constant `_RETRYABLE_4XX = frozenset({408, 425, 429})`; a refusal is `isinstance(status, int) and 400 <= status < 500 and status not in _RETRYABLE_4XX`. Everything else that fails stays retryable.
- **D5 Record.** A module constant `_HANDBACK_REFUSED = "handback_refused.json"` and a helper `_refusal_reason(body: object) -> str`: if the body parses as a JSON object whose `detail` is an object with a string `reason`, that string; if `detail` is a string, that string; otherwise the body text. The result goes through D1 with limit 500. On a refusal write `spec_dir / _HANDBACK_REFUSED` with `head_sha`, `status`, `reason` and `at` (ISO time, UTC). An `OSError` on that write is logged and does not change the return value.
- **D6 Clear.** When the result is ok and the file exists: remove it if its `head_sha` equals the accepted head, or if `git merge-base --is-ancestor <file head> <accepted head>` succeeds in the repository `_locate_build_commit(spec_dir, spec_id)` returns. If there is no repository, or the file is unreadable, remove it only for an equal head (an unreadable file is removed: it cannot be shown anyway).
- **D7 Lock.** D5's write and D6's removal run inside the second `with lock_path.open("a+") as lock:` block of `send_fix_completed` (about line 1247), after `sent_path.write_text(...)`.
- **D8 Return.** The failure dict gains `"refused": True` only for a refusal. `sent`, `reason` and `status` are unchanged. No caller changes; `handback_pushed.json` and the `.pushed` receipt are kept as today.
- **D9 New cycle.** `apps/backend/qa/correction.py`, `apply_correction` (about line 649): next to `(spec / "handback_pushed.json").unlink(missing_ok=True)` add the same for `handback_refused.json`.
- **D10 Task view.** `apps/web-server/server/routes/task_service.py`, `load_spec_metadata` (starts about line 501): add `"reviewDetail": None` to the initial metadata (next to `"reviewReason": None`, about line 513). Directly before the `task_control.read_control` overlay (about line 903), read `spec_dir / "handback_refused.json"`. If it parses to an object: `status = "human_review"`, `reviewReason = "handback_refused"`, and `reviewDetail` = `TFactory rejected the handback (<status>): <reason>` when the status is 401, 403 or 404, otherwise `TFactory refused the fix (<status>): <reason>`. An unreadable or non-object file is ignored. In the overlay, when `control.get("status")` replaces the status, also set `reviewDetail` to `None`.
- **D11 Model.** `apps/web-server/server/routes/task_models.py`, `Task`: `review_detail: str | None = Field(None, description="One sentence explaining review_reason, when there is one")` after `review_reason`. `spec_to_task` (about line 1058) passes `review_detail=metadata.get("reviewDetail")`.
- **D12 Frontend type and badge.** `apps/frontend-web/src/shared/types/task.ts`: `ReviewReason` gains `'handback_refused'` with a comment line; `Task` gains `reviewDetail?: string` next to `reviewReason` (about line 307). `shared/constants/task.ts`: `REVIEW_REASON_BADGES.handback_refused = { label: 'TFactory refused', labelKey: 'reviewReason.handbackRefused', variant: 'destructive' }`; `showsMergeReview` also returns false for `'handback_refused'`. The three `tasks.json` locale files gain `reviewReason.handbackRefused` ("TFactory refused"; fr "Refusé par TFactory"; pt-BR "Recusado pelo TFactory").
- **D13 Frontend detail.** `reviewDetail` is carried from the API response to the `Task` object at the same place `reviewReason` is. `components/task-detail/TaskHeader.tsx` renders `task.reviewDetail`, when set, as one plain-text line under the badge row. `components/TaskCard.tsx` sets it as the `title` of the review-reason badge.
- **D14 First refusal, not a count.** There is no retry loop, so a count of N may never be reached; a 4xx for the same commit is deterministic.
- **Not done:** no retry loop, no alert channel, no write to `task_control.json` from the backend, no change to the worktree sync allowlist (`agent_worktree_sync.py` must not carry this file), no TFactory change, no change to the sentence `qa/review_redrive.py` writes into `reviewReason` (tracked separately by the manager).

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 A non-2xx answer to a fix report is logged once with its status and body, secrets redacted and control characters escaped | tests/test_handback_refused.py: cases (a), (b), (c) and (d) | pre-merge |
| O2 A status that will be refused again is recorded for the task, and the task list shows the task as needing a person with TFactory's status and reason | tests/test_handback_refused.py: cases (e) and (f); apps/web-server/tests/test_task_refused_handback.py; review-reason.test.ts and TaskHeader.test.tsx | pre-merge |
| O3 A 5xx, a 408, 425 or 429, or a transport error does not mark the task; delivery stays retryable | tests/test_handback_refused.py: case (g) | pre-merge |
| O4 A later accepted report, or a new handback for the task, clears the record and the task no longer shows the refusal | tests/test_handback_refused.py: cases (h), (i) and (j); apps/web-server/tests/test_task_refused_handback.py: no-file case | pre-merge |

## Steps

1. Sender: tests first, then D1-D9.
   - Create `tests/test_handback_refused.py`. Every test is typed (`-> None`, typed arguments). A helper builds a spec directory that `send_fix_completed` accepts, as scenario 4 of `apps/web-server/tests/test_w2_approved_branch_handoff.py` does (about lines 355-500): `handback_received.json` with `tfactory_task_id`, `task_metadata.json`, `TFACTORY_BASE_URL` in the environment, `TFACTORY_HANDBACK_SECRET` set to an opaque value with no recognised shape (`hb-opaque-0123456789abcdef`), and an explicit 40-hex `head_sha` so no git repository is needed. Each test passes its own `poster`. `_GHP = "ghp_" + "a1B2" * 9` (a GitHub-token shape: `ghp_` plus 36 alphanumerics).
     - (a) Log, JSON body: the poster answers 409 with `{"detail": {"action": "checkout_failed", "reason": "no base clone for project 'demo'\n" + _GHP}}`. With `caplog` at WARNING on `pfactory.tfactory_client`: exactly one record; its message holds `409`, `no base clone` and the placeholder; it holds neither `_GHP` nor a raw newline.
     - (b) Log, non-JSON body: the body is `"bad\nthing\x1b[31m"`. The record holds `bad\\nthing\\x1b` and no raw `\n` or `\x1b`; the file's `reason` is escaped the same way.
     - (c) Echoed token: the poster answers 401 with a body that contains the configured `TFACTORY_HANDBACK_SECRET` value twice. That value appears in neither the log record nor `handback_refused.json`. Repeated with the value in `APP_INBOUND_HANDBACK_SECRET` only, and in the config token only.
     - (d) Cut after cleaning: a 409 body of 1,990 filler characters followed by `_GHP` followed by more filler. The record holds no prefix of `_GHP` longer than `ghp_`, and is at most 2,000 characters plus the truncation marker, if D1 adds one.
     - (e) Record: the call of (a) returns `sent False`, `reason "http_error"`, `status 409`, `refused True`; `handback_refused.json` holds the head commit, `409` and a `reason` that starts with `no base clone`. Also: a string `detail` is used as the reason, and a non-JSON body of 3,000 characters is stored cut to 500.
     - (f) Parametrised over 401, 403, 404 and 422: `refused True` and the file exists.
     - (g) Parametrised over 500, 503, 408, 425, 429 and a poster that raises: no `handback_refused.json`, no `refused` key, and `reason` as today (`http_error` or `error`).
     - (h) Clear, same commit: a refusal, then a second call for the same head with an ok poster: `sent True` and the file is gone.
     - (i) Keep, unrelated commit: a refusal for head A, then an accepted report for a different head B with no repository: the file for A is still there.
     - (j) New cycle: with the setup of `test_duplicate_handoff_does_not_rerun_fixer` in `tests/test_handback_contract.py` (about line 396), a spec directory that holds `handback_refused.json` gets a new, valid `apply_correction` call; afterwards the file is gone.
     - (k) Ancestor: in a two-commit repository (as `_two_commit_repo` in `tests/test_handback_contract.py`, about line 486) with `_locate_build_commit` patched to return it, a refusal for the first commit followed by an accepted report for the second removes the file.
   - Run the tests before the code change and record the red result: (a)-(f), (h), (j) and (k) fail; (g) and (i) pass already.
   - Apply D1-D9.

   → verify by:
   ```bash
   cd /tmp/claude-1000/s/923992629301/scratchpad/wt/aif2341 || exit 1
   V=/mnt/code/Source-home/GitHub/AIFactory/apps/backend/.venv/bin
   env -u PYTHONPATH PYTHONPATH=apps/backend:apps/web-server $V/python -m pytest -q -p no:cacheprovider tests/test_handback_refused.py tests/test_handback_contract.py tests/test_pfactory_tfactory_client.py apps/web-server/tests/test_w2_approved_branch_handoff.py
   $V/python scripts/cq_ratchet.py --base origin/dev --ruff $V/ruff --config standards/ruff.toml --paths 'apps/backend/*.py' 'apps/web-server/*.py' 'scripts/*.py'
   ```
   Expected: all pass; the ratchet reports no regression.
   Red run: the first command's new tests before D1-D9, as listed above.
   Deps: none
   Traps:
   - Order in D1 is fixed: token values, then `redact`, then `sanitize_log`, then the cut. Never cut first.
   - Do not log or store the request headers: they hold the handback token.
   - An empty string in the secrets list must be skipped: `"x".replace("", ...)` would insert the placeholder between every character.
   - `git merge-base` in D6 runs inside the lock; give it the same short timeout and `child_env()` the other git calls in this module use, and treat any error as "not an ancestor".
   - The ratchet compares committed `HEAD` with `origin/dev`: commit first, then run it. `send_fix_completed` already carries `noqa` for branch and statement counts; keep the added code in helpers so no count rises.
   - If the web-server test file cannot be collected together with `tests/` in one pytest run, run it as a second command and record that under Deviations.
   - `git commit --no-verify`; CI gates.

2. Task view: tests first, then D10-D11.
   - Create `apps/web-server/tests/test_task_refused_handback.py`, typed. A helper makes a minimal spec directory (a `spec.md`, as the other `load_spec_metadata` tests do; see `tests/test_corrupt_plan_status.py`).
     - (l) With `handback_refused.json` `{"head_sha": ..., "status": 409, "reason": "no base clone for project 'demo'"}`: `load_spec_metadata` returns `status == "human_review"`, `reviewReason == "handback_refused"` and `reviewDetail == "TFactory refused the fix (409): no base clone for project 'demo'"`.
     - (m) Parametrised over 401, 403 and 404: `reviewDetail` starts with `TFactory rejected the handback (<status>): `.
     - (n) Without the file: status and `reviewReason` equal what the same directory gave before the file was written, and `reviewDetail` is `None`.
     - (o) With the file and a `task_control.json` written through `task_control.write_control(spec_dir, status="in_progress")`: the status is `in_progress`, `reviewReason` is not `handback_refused` and `reviewDetail` is `None`.
     - (p) With the file holding invalid JSON, and holding a JSON list: no change to the status, no exception.
     - (q) `spec_to_task` on the directory of (l) returns a `Task` whose `review_detail` is the sentence.
   - Run before the code change and record the red result: (l), (m) and (q) fail; (n), (o) and (p) pass already, apart from the `reviewDetail` key.
   - Apply D10-D11.

   → verify by:
   ```bash
   cd /tmp/claude-1000/s/923992629301/scratchpad/wt/aif2341 || exit 1
   V=/mnt/code/Source-home/GitHub/AIFactory/apps/backend/.venv/bin
   env -u PYTHONPATH PYTHONPATH=apps/backend:apps/web-server $V/python -m pytest -q -p no:cacheprovider apps/web-server/tests/test_task_refused_handback.py apps/web-server/tests/test_overlay_durable_status.py apps/web-server/tests/test_task_branch.py tests/test_corrupt_plan_status.py
   $V/python scripts/cq_ratchet.py --base origin/dev --ruff $V/ruff --config standards/ruff.toml --paths 'apps/backend/*.py' 'apps/web-server/*.py' 'scripts/*.py'
   ```
   Expected: all pass; the ratchet reports no regression.
   Red run: (l), (m) and (q) before D10-D11.
   Deps: 1
   Traps:
   - Put the read before the control overlay, not after it.
   - Search `apps/web-server/server` for other code that compares `reviewReason` or `review_reason` with fixed values (for example the merge gate and `tasks.py`), and confirm `handback_refused` takes the same path as `errors` there. If one of them would treat it as mergeable, stop and report.

3. Frontend: tests first, then D12-D13.
   - First trace how the API's `review_reason` becomes `task.reviewReason` (a search for `review_reason` in `apps/frontend-web/src` finds only the questions API, so one generic conversion is expected). Carry `review_detail` the same way. If there is no single conversion point, stop and report before editing.
   - `apps/frontend-web/src/stores/__tests__/review-reason.test.ts`: add that `reviewReasonBadge('handback_refused')?.label` is `TFactory refused` with variant `destructive`, and that `showsMergeReview('handback_refused')` is false.
   - Create `apps/frontend-web/src/components/task-detail/TaskHeader.test.tsx` (model it on `TaskMetadata.test.tsx` in the same folder): a task with `reviewReason: 'handback_refused'` and `reviewDetail: "TFactory refused the fix (409): <b>x</b>"` renders the badge and the sentence as text (no `b` element); a task without `reviewDetail` renders no such line.
   - Run before the code change and record the red result: the new cases fail (the first as a type error in `tsc`).
   - Apply D12-D13.

   → verify by:
   ```bash
   cd /tmp/claude-1000/s/923992629301/scratchpad/wt/aif2341/apps/frontend-web || exit 1
   npm run typecheck
   npx vitest run src/stores/__tests__/review-reason.test.ts src/components/task-detail/TaskHeader.test.tsx src/components/task-detail/TaskMetadata.test.tsx
   npm run lint
   ```
   Expected: the type check passes, the tests pass, lint stays within its warning limit.
   Red run: the two test files before D12-D13.
   Deps: 2
   Traps:
   - The worktree has no `node_modules`. Link the main checkout's (`ln -s /mnt/code/Source-home/GitHub/AIFactory/apps/frontend-web/node_modules node_modules`); it is ignored by git. Check `git status` shows nothing new before committing.
   - `REVIEW_REASON_BADGES` is a `Record` over the union: the type check fails until the badge exists. Fix every place `tsc` names; do not cast.
   - Render `reviewDetail` as a text node only. No `dangerouslySetInnerHTML`.
   - `git fetch origin` before the last checks; if `origin/dev` moved, rebase the unpushed branch first and rerun all three steps' commands.

## Post-merge

1. Released with the next AIFactory image. Nothing else.

## Tests

The commands of steps 1 to 3: all pass, the ratchet reports no regression, the frontend type check and lint pass. Red runs before each fix as listed in the steps.

## Rollback

Revert the merge commit. A `handback_refused.json` left in a spec directory is then ignored.

## Deviations

None yet.

## Evidence

## Review triage

- claude-plan r1: 7 findings
- claude-plan r1 F1 [major] an opaque handback token echoed in the body passes pattern redaction => fixed (plan): D1 replaces the configured token values first, then redact, sanitize and cut; test (c) covers the three sources; test (a) names the token shape
- claude-plan r1 F2 [major] a sentence in reviewReason breaks the frontend's closed union (no badge, merge review offered) => fixed (plan): fixed value handback_refused with a badge, showsMergeReview false, the sentence in a separate reviewDetail field; frontend files and tests added (step 3)
- claude-plan r1 F3 [major] step 1 crosses a secret redaction boundary and was graded standard => fixed (plan): step 1 is heavy, with a red line
- claude-plan r1 F4 the poster cut the body at 2,000 characters before redaction, so a split secret could pass => fixed (plan): D2 returns the full body and D1 cuts last; test (d)
- claude-plan r1 F5 the marker was written and removed outside the lock, and a late success for an older commit could erase a newer refusal => fixed (plan): D7 moves both into the second lock block; D6 removes only for the same or a newer commit; tests (h), (i), (k)
- claude-plan r1 F6 no test proved the escaping of a raw newline and escape character => fixed (plan): test (b)
- claude-plan r1 F7 for 401, 403 and 404 the fix was not judged, the request was rejected => fixed (plan): D10 wording "TFactory rejected the handback"; test (m); the token-rotation case is under Risks in the spec
