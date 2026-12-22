---
status: approved
issue: 2341
spec: spec/2026-12-12-2341-refused-handback.md
tiers:
  1: "heavy — the response body crosses a secret redaction boundary into a log and a file; file write and removal under a lock"
  2: "standard — one read in the task view and one model field, with regression tests"
  3: "standard — one union member, one badge, one helper branch and one rendered line, with type check and tests"
reviewers:
  - claude (plan) # a step is heavy; a fresh Opus agent reviews the plan (round 3 after r1 and r2)
  - claude (diff) # a fresh Opus agent reviews the diff against this plan
files:
  - intent/2026-12-12-2341-refused-handback.md
  - spec/2026-12-12-2341-refused-handback.md
  - plan/2026-12-12-2341-refused-handback.md
  - apps/backend/pfactory/tfactory_client.py
  - apps/backend/qa/correction.py
  - apps/backend/pfactory/test_tfactory_verdict.py # the poster's body bound changes
  - apps/web-server/server/routes/task_service.py
  - apps/web-server/server/routes/task_models.py
  - apps/frontend-web/src/shared/types/task.ts
  - apps/frontend-web/src/shared/constants/task.ts
  - apps/frontend-web/src/shared/i18n/locales/en/tasks.json
  - apps/frontend-web/src/shared/i18n/locales/fr/tasks.json
  - apps/frontend-web/src/shared/i18n/locales/pt-BR/tasks.json
  - apps/frontend-web/src/components/task-detail/TaskHeader.tsx
  - tests/test_handback_refused.py # new: sender and apply_correction cases
  - apps/web-server/tests/test_task_refused_handback.py # new: task view cases
  - apps/frontend-web/src/stores/__tests__/review-reason.test.ts # new cases for the reason
  - apps/frontend-web/src/components/task-detail/TaskHeader.test.tsx # new: the detail line
dependencies: []
---

# Plan: a fix that TFactory refuses is logged and shown on the task

AIFactory, branch `fix/2341-refused-handback` off `dev` (`461f061c`, rebased onto `876b46ee`). The PR says `Closes #2341`. The team lead implements the three steps itself, in order, so there is no `coders:` entry.

## Decisions carried from the spec

- **D1 Clean the body.** `apps/backend/pfactory/tfactory_client.py`: a helper `_clean_refusal_text(text: object, secrets: Iterable[str], limit: int) -> str` that, in this order, (1) replaces every occurrence of each non-empty value in `secrets` with `factory_common.secrets.PLACEHOLDER`, longest value first; (2) runs `factory_common.secrets.redact`; (3) runs `sanitize_log(..., max_length=None)`; (4) cuts to `limit`. In `send_fix_completed` the secrets are the token that was sent plus `TFACTORY_HANDBACK_SECRET`, `APP_INBOUND_HANDBACK_SECRET` and `config["token"]`.
- **D2 Body bound in the poster.** `_httpx_poster` keeps a cut, raised from 2,000 characters to a module constant `_MAX_BODY_CHARS = 65536` (a bound on memory only); the short cuts happen in D1, after cleaning. `send_handoff` and `send_pr_attach` do not read `body`; check that with a search before the edit. `apps/backend/pfactory/test_tfactory_verdict.py::test_poster_project_id_only_on_json_success` asserts the old bound (`text = "x" * 2001`, body `"x" * 2000`): change it to `_MAX_BODY_CHARS + 1` and `_MAX_BODY_CHARS`.
- **D3 Log.** When the poster's result is not ok, one `_log.warning`. With a status: TFactory task id, head commit, status (each through `sanitize_log`) and the body through D1 with limit 2,000. Without a status (transport error): the same line without status and body.
- **D4 Classify.** A module constant `_RETRYABLE_4XX = frozenset({408, 425, 429})`; a refusal is `isinstance(status, int) and 400 <= status < 500 and status not in _RETRYABLE_4XX`. Everything else that fails stays retryable.
- **D5 Record.** A module constant `_HANDBACK_REFUSED = "handback_refused.json"` and a helper `_refusal_reason(body: object) -> str`: if the body parses as a JSON object whose `detail` is an object with a string `reason`, that string; if `detail` is a string, that string; otherwise the body text. The result goes through D1 with limit 500. On a refusal write `spec_dir / _HANDBACK_REFUSED` with `head_sha`, `status`, `reason` and `at` (ISO time, UTC). An `OSError` on that write is logged and does not change the return value.
- **D6 Clear.** When the result is ok, a helper `_refusal_cleared_by(spec_dir, spec_id, head) -> str | None` runs before the second lock is taken. It reads the file and returns the file's `head_sha` when that commit is cleared by the accepted head: equal to it, or `git merge-base --is-ancestor <file head> <accepted head>` returns 0 in the repository `_locate_build_commit(spec_dir, spec_id)` gives. The git call uses `subprocess.run(..., check=False, timeout=10, env=child_env())`; only return code 0 means ancestor; `subprocess.TimeoutExpired`, `OSError`, no repository and a file head that is not 40 hex characters all mean "not cleared" unless the heads are equal. No file, or an unreadable one, returns `None` (an unreadable file is left; D10 ignores it).
- **D7 Lock.** D5's write and D6's removal run inside the second `with lock_path.open("a+") as lock:` block of `send_fix_completed` (about line 1247), after `sent_path.write_text(...)`. For the removal, read the file again under the lock and unlink it only if its `head_sha` still equals the value D6 returned. No git call runs under the lock.
- **D8 Return.** The failure dict gains `"refused": True` only for a refusal. `sent`, `reason` and `status` are unchanged. No caller changes; `handback_pushed.json` and the `.pushed` receipt are kept as today.
- **D9 New cycle.** `apps/backend/qa/correction.py`, `apply_correction` (about line 649): next to `(spec / "handback_pushed.json").unlink(missing_ok=True)` add the same for `handback_refused.json`.
- **D10 Task view.** `apps/web-server/server/routes/task_service.py`, `load_spec_metadata` (starts about line 501): add `"reviewDetail": None` to the initial metadata (next to `"reviewReason": None`, about line 513). At the `task_control.read_control` overlay (about line 903): apply the overlay as today, also setting `reviewDetail` to `None` when `control.get("status")` replaces the status. Then read `spec_dir / "handback_refused.json"`. If it parses to an object, its `at` parses with `datetime.fromisoformat`, and the refusal is newer than the control state (control has no `status`, or no `updatedAt` that parses, or `at > updatedAt`): `status = "human_review"`, `reviewReason = "handback_refused"`, and `reviewDetail` = `TFactory rejected the handback (<status>): <reason>` when the status is 401, 403 or 404, otherwise `TFactory refused the fix (<status>): <reason>`. An unreadable or non-object file, or one without a readable `at`, is ignored. Reason for the time rule: `_update_plan_status` writes a control status at every build checkpoint, so "control always wins" would hide nearly every refusal; a control decision made after the refusal still wins. A time is readable only if the value is a string that `datetime.fromisoformat` parses to a datetime with a timezone (`tzinfo is not None`); a naive or non-string `at` means the refusal is ignored, and a naive or non-string `updatedAt` counts as missing, so a hand-edited file can never raise in the task list. Known limit: any later control write moves `updatedAt`, even one that leaves the status alone, and so hides the refusal; no writer does that on the handback path.
- **D11 Model.** `apps/web-server/server/routes/task_models.py`, `Task`: `review_detail: str | None = Field(None, description="One sentence explaining review_reason, when there is one")` after `review_reason`. `spec_to_task` (about line 1058) passes `review_detail=metadata.get("reviewDetail")`. `task_to_dict` (about line 1368) emits `"reviewDetail": task.review_detail` next to `"reviewReason"`; this is the one place the API task becomes the frontend's camelCase shape.
- **D12 Frontend type and badge.** `apps/frontend-web/src/shared/types/task.ts`: `ReviewReason` gains `'handback_refused'` with a comment line; `Task` gains `reviewDetail?: string` next to `reviewReason` (about line 307). `shared/constants/task.ts`: `REVIEW_REASON_BADGES.handback_refused = { label: 'TFactory refused', labelKey: 'reviewReason.handbackRefused', variant: 'destructive' }`; `showsMergeReview` also returns false for `'handback_refused'`. The three `tasks.json` locale files gain `reviewReason.handbackRefused` ("TFactory refused"; fr "Refusé par TFactory"; pt-BR "Recusado pelo TFactory").
- **D13 Frontend detail.** The server sends `reviewDetail` in camelCase (D11), so there is no frontend conversion. `components/task-detail/TaskHeader.tsx` renders `task.reviewDetail` as one plain-text line under the badge row, and `components/TaskCard.tsx` sets it as the `title` of the review-reason badge, both only when `task.status === 'human_review' && task.reviewReason === 'handback_refused'` and the detail is set.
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
     - (i) Keep, unrelated commit: a refusal for head A, then an accepted report for a different head B with no repository: the file for A is still there. The same with a repository and `subprocess.run` patched to raise `subprocess.TimeoutExpired` for `merge-base`.
     - (i2) Changed under the lock: `_refusal_cleared_by` is patched to return head A while the file on disk names head C: the file is kept.
     - (j) New cycle: with the setup of `test_duplicate_handoff_does_not_rerun_fixer` in `tests/test_handback_contract.py` (about line 396), a spec directory that holds `handback_refused.json` gets a new, valid `apply_correction` call; afterwards the file is gone.
     - (k) Ancestor: in a two-commit repository (as `_two_commit_repo` in `tests/test_handback_contract.py`, about line 486) with `_locate_build_commit` patched to return it, a refusal for the first commit followed by an accepted report for the second removes the file.
   - In `apps/backend/pfactory/test_tfactory_verdict.py`, change `test_poster_project_id_only_on_json_success` to the new bound (D2).
   - Run the tests before the code change and record the red result: (a)-(f), (h), (j), (k) and the changed poster test fail; (g), (i) and (i2) pass already or fail only on the missing helper.
   - Apply D1-D9.

   → verify by:
   ```bash
   cd /tmp/claude-1000/s/923992629301/scratchpad/wt/aif2341 || exit 1
   V=/mnt/code/Source-home/GitHub/AIFactory/apps/backend/.venv/bin
   env -u PYTHONPATH PYTHONPATH=apps/backend:apps/web-server $V/python -m pytest -q -p no:cacheprovider tests/test_handback_refused.py tests/test_handback_contract.py tests/test_pfactory_tfactory_client.py apps/web-server/tests/test_w2_approved_branch_handoff.py
   env -u PYTHONPATH PYTHONPATH=apps/backend:apps/web-server $V/python -m pytest -q -p no:cacheprovider apps/backend/pfactory/test_tfactory_verdict.py
   $V/python scripts/cq_ratchet.py --base origin/dev --ruff $V/ruff --config standards/ruff.toml --paths 'apps/backend/*.py' 'apps/web-server/*.py' 'scripts/*.py'
   ```
   Expected: all pass; the ratchet reports no regression.
   Red run: the first command's new tests before D1-D9, as listed above.
   Deps: none
   Traps:
   - Order in D1 is fixed: token values, then `redact`, then `sanitize_log`, then the cut. Never cut first.
   - Do not log or store the request headers: they hold the handback token.
   - An empty string in the secrets list must be skipped: `"x".replace("", ...)` would insert the placeholder between every character.
   - `git merge-base` and `_locate_build_commit` in D6 run before the lock, never under it. Only return code 0 is "ancestor".
   - The ratchet compares committed `HEAD` with `origin/dev`: commit first, then run it. `send_fix_completed` already carries `noqa` for branch and statement counts; keep the added code in helpers so no count rises.
   - If the web-server test file cannot be collected together with `tests/` in one pytest run, run it as a second command and record that under Deviations.
   - `git commit --no-verify`; CI gates.

2. Task view: tests first, then D10-D11.
   - Create `apps/web-server/tests/test_task_refused_handback.py`, typed. A helper makes a minimal spec directory (a `spec.md`, as the other `load_spec_metadata` tests do; see `tests/test_corrupt_plan_status.py`).
     - (l) With `handback_refused.json` `{"head_sha": ..., "status": 409, "reason": "no base clone for project 'demo'"}`: `load_spec_metadata` returns `status == "human_review"`, `reviewReason == "handback_refused"` and `reviewDetail == "TFactory refused the fix (409): no base clone for project 'demo'"`.
     - (m) Parametrised over 401, 403 and 404: `reviewDetail` starts with `TFactory rejected the handback (<status>): `.
     - (n) Without the file: status and `reviewReason` equal what the same directory gave before the file was written, and `reviewDetail` is `None`.
     - (o1) Control older: `task_control.write_control(spec_dir, status="in_progress")` first, then the file with a later `at`: `human_review`, `handback_refused` and the sentence.
     - (o2) Control newer: the file first, then `write_control(spec_dir, status="in_progress")` with a later `updatedAt`: the status is `in_progress`, `reviewReason` is not `handback_refused` and `reviewDetail` is `None`. Set the two times explicitly in the files; do not rely on the clock between two calls.
     - (o3) A control file with a status and no `updatedAt`: the refusal is shown. A refusal file with no `at`, an `at` that does not parse, a naive `at` (no timezone) or a non-string `at` (a number): ignored, no exception. A control file whose `updatedAt` is naive or a number: counts as missing, the refusal is shown, no exception.
     - (p) With the file holding invalid JSON, and holding a JSON list: no change to the status, no exception.
     - (q) `spec_to_task` on the directory of (l) returns a `Task` whose `review_detail` is the sentence, and `task_to_dict` of that task has `reviewDetail` equal to it (see the `task_to_dict` calls in `apps/web-server/tests/test_contract_correlation_key.py` for the arguments).
   - Run before the code change and record the red result: (l), (m), (o1), (o3) first half and (q) fail; (n), (o2) and (p) pass already, apart from the `reviewDetail` key.
   - Apply D10-D11.

   → verify by:
   ```bash
   cd /tmp/claude-1000/s/923992629301/scratchpad/wt/aif2341 || exit 1
   V=/mnt/code/Source-home/GitHub/AIFactory/apps/backend/.venv/bin
   env -u PYTHONPATH PYTHONPATH=apps/backend:apps/web-server $V/python -m pytest -q -p no:cacheprovider apps/web-server/tests/test_task_refused_handback.py apps/web-server/tests/test_overlay_durable_status.py apps/web-server/tests/test_task_branch.py tests/test_corrupt_plan_status.py
   $V/python scripts/cq_ratchet.py --base origin/dev --ruff $V/ruff --config standards/ruff.toml --paths 'apps/backend/*.py' 'apps/web-server/*.py' 'scripts/*.py'
   ```
   Expected: all pass; the ratchet reports no regression.
   Red run: (l), (m), (o1) and (q) before D10-D11.
   Deps: 1
   Traps:
   - Compare parsed datetimes, not strings. Both writers use `datetime.now(UTC).isoformat()`.
   - Search `apps/web-server/server` for other code that compares `reviewReason` or `review_reason` with fixed values (for example the merge gate and `tasks.py`), and confirm `handback_refused` takes the same path as `errors` there. If one of them would treat it as mergeable, stop and report.

3. Frontend: tests first, then D12-D13.
   - There is no frontend conversion to trace: the server's `task_to_dict` already sends `reviewDetail` (D11, tested in step 2).
   - `apps/frontend-web/src/stores/__tests__/review-reason.test.ts`: add that `reviewReasonBadge('handback_refused')?.label` is `TFactory refused` with variant `destructive`, and that `showsMergeReview('handback_refused')` is false.
   - Create `apps/frontend-web/src/components/task-detail/TaskHeader.test.tsx` (model it on `TaskMetadata.test.tsx` in the same folder): a task with `reviewReason: 'handback_refused'` and `reviewDetail: "TFactory refused the fix (409): <b>x</b>"` and status `human_review` renders the badge and the sentence as text (no `b` element); a task without `reviewDetail` renders no such line; a task with `reviewDetail` set but reason `errors`, or status `in_progress`, renders no such line.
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

- Step 3, D13: the task card got no tooltip. `TaskCard.tsx` has no review-reason badge element; it passes the label on as status text. The sentence is shown in the task detail header only.
- Step 3, tooling: the main checkout has no frontend dev dependencies installed, so the trap's symlink does not work. `npm ci --ignore-scripts` was run inside the scratch worktree instead (ignored by git, nothing committed).
- Step 3, red run: the first red attempt failed on that tooling, and the change was applied before a clean red run. The red result was then taken by reversing the production part of the change, running the tests, and applying it again.
- Step 1, type fixes: three mypy errors in the new helpers were fixed and folded into the step 1 commit with `git rebase --autosquash`. The repository's rebase setting stashed and restored the uncommitted step 2 work automatically while doing so.
- Step 1: `_refusal_reason` returns the raw value and `_clean_refusal_text` does the cleaning, so D5's "through D1 with limit 500" happens at the call site.
- The mypy ratchet (`cq_ratchet.py --tool mypy`, as CI runs it) was run in addition to the ruff ratchet the plan names.
- Rebased onto `origin/dev` `876b46ee` (#2334 merged; it touches none of these files). All commands below were run again on the rebased branch.
- Diff review F1: `handback_refused` was added to `isTaskFailed` in `apps/frontend-web/src/components/TaskCard.tsx` (the pipeline board uses the same function), with a rendered board test in `apps/frontend-web/src/components/pipeline/PipelineStages.test.tsx`. Both files are outside the plan's `files:`.
- Diff review F2: `_clean_refusal_text` also replaces the JSON-escaped spelling of each configured token, with a test.
- After merging `origin/dev` `15f2be63`: `apps/web-server/openapi.yaml` and `openapi-optin.yaml` were regenerated for the new `review_detail` field (both outside the plan's `files:`). `docs/dependencies.md` was not regenerated: its stale `authlib` line comes from `dev` (#2360), so `refresh-and-validate` stays red.

## Evidence

- 1 red: `env -u PYTHONPATH PYTHONPATH=apps/backend:apps/web-server /mnt/code/Source-home/GitHub/AIFactory/apps/backend/.venv/bin/python -m pytest -q -p no:cacheprovider tests/test_handback_refused.py` → 17 failed, 7 passed before D1-D9 (the passing ones are the retryable cases and the newer-commit case, which had no record to clear).
- 1: `env -u PYTHONPATH PYTHONPATH=apps/backend:apps/web-server /mnt/code/Source-home/GitHub/AIFactory/apps/backend/.venv/bin/python -m pytest -q -p no:cacheprovider tests/test_handback_refused.py tests/test_handback_contract.py tests/test_pfactory_tfactory_client.py apps/web-server/tests/test_w2_approved_branch_handoff.py` → 77 passed.
- 1: `env -u PYTHONPATH PYTHONPATH=apps/backend:apps/web-server /mnt/code/Source-home/GitHub/AIFactory/apps/backend/.venv/bin/python -m pytest -q -p no:cacheprovider apps/backend/pfactory/test_tfactory_verdict.py` → 55 passed.
- 2 red: `env -u PYTHONPATH PYTHONPATH=apps/backend:apps/web-server /mnt/code/Source-home/GitHub/AIFactory/apps/backend/.venv/bin/python -m pytest -q -p no:cacheprovider apps/web-server/tests/test_task_refused_handback.py` → 17 failed before D10-D11.
- 2: `env -u PYTHONPATH PYTHONPATH=apps/backend:apps/web-server /mnt/code/Source-home/GitHub/AIFactory/apps/backend/.venv/bin/python -m pytest -q -p no:cacheprovider apps/web-server/tests/test_task_refused_handback.py apps/web-server/tests/test_overlay_durable_status.py apps/web-server/tests/test_task_branch.py tests/test_corrupt_plan_status.py` → 42 passed.
- 3 red: `npx vitest run src/stores/__tests__/review-reason.test.ts src/components/task-detail/TaskHeader.test.tsx` → 2 failed, 12 passed, and `npm run typecheck` → 3 errors, without D12-D13.
- 3: `npx vitest run src/stores/__tests__/review-reason.test.ts src/components/task-detail/TaskHeader.test.tsx src/components/task-detail/TaskMetadata.test.tsx` → 21 passed; `npx vitest run` → 437 passed, 6 skipped; `npm run typecheck` → exit 0; `npm run lint` → 0 errors, 2006 warnings (limit 2039).
- 1, 2: `scripts/cq_ratchet.py --base origin/dev --ruff … --config standards/ruff.toml` → 6 changed files, 0 regressed; `scripts/cq_ratchet.py --tool mypy … --config standards/mypy.ini` → 6 changed files, 0 regressed.
- O1: tests/test_handback_refused.py
- O2: tests/test_handback_refused.py, apps/web-server/tests/test_task_refused_handback.py, apps/frontend-web/src/stores/__tests__/review-reason.test.ts, apps/frontend-web/src/components/task-detail/TaskHeader.test.tsx
- O3: tests/test_handback_refused.py
- O4: tests/test_handback_refused.py, apps/web-server/tests/test_task_refused_handback.py

## Review triage

- claude-plan r1: 7 findings
- claude-plan r1 F1 [major] an opaque handback token echoed in the body passes pattern redaction => fixed (plan): D1 replaces the configured token values first, then redact, sanitize and cut; test (c) covers the three sources; test (a) names the token shape
- claude-plan r1 F2 [major] a sentence in reviewReason breaks the frontend's closed union (no badge, merge review offered) => fixed (plan): fixed value handback_refused with a badge, showsMergeReview false, the sentence in a separate reviewDetail field; frontend files and tests added (step 3)
- claude-plan r1 F3 [major] step 1 crosses a secret redaction boundary and was graded standard => fixed (plan): step 1 is heavy, with a red line
- claude-plan r1 F4 the poster cut the body at 2,000 characters before redaction, so a split secret could pass => fixed (plan): D2 returns the full body and D1 cuts last; test (d)
- claude-plan r1 F5 the marker was written and removed outside the lock, and a late success for an older commit could erase a newer refusal => fixed (plan): D7 moves both into the second lock block; D6 removes only for the same or a newer commit; tests (h), (i), (k)
- claude-plan r1 F6 no test proved the escaping of a raw newline and escape character => fixed (plan): test (b)
- claude-plan r1 F7 for 401, 403 and 404 the fix was not judged, the request was rejected => fixed (plan): D10 wording "TFactory rejected the handback"; test (m); the token-rotation case is under Risks in the spec
- claude-plan r2: 6 findings
- claude-plan r2 B1 [blocker] _update_plan_status writes a control status at every checkpoint, so "control always wins" hides the refusal => fixed (plan): D10 shows the refusal when its `at` is later than the control store's `updatedAt`; a newer control decision wins and clears reviewDetail; tests (o1), (o2), (o3); spec revised and re-approved
- claude-plan r2 M1 the snake-to-camel conversion is server-side in task_to_dict, not in the frontend => fixed (plan): D11 emits reviewDetail there, test (q) covers it, step 3's trace note is replaced
- claude-plan r2 M2 apps/backend/pfactory/test_tfactory_verdict.py asserts the poster's 2,000-character bound => fixed (plan): file added to files and to the step 1 verify; the test moves to the new bound
- claude-plan r2 N1 an uncut body is unbounded => fixed (plan): D2 keeps a 64 KiB cut in the poster
- claude-plan r2 N2 git ran under the lock => fixed (plan): D6 runs _locate_build_commit and merge-base before the lock with a 10 s timeout and check=False, only rc 0 is ancestor; D7 re-reads the marker under the lock; tests (i), (i2)
- claude-plan r2 N3 the detail could render for another reason or status => fixed (plan): D13 renders it only for human_review with handback_refused; the missing websocket event is under Risks in the spec
- claude-plan r3: 2 findings
- claude-plan r3 N1 a naive or non-string `at` or `updatedAt` would raise on comparison and fail the whole task list => fixed (plan): D10 treats both as unreadable; cases added to (o3)
- claude-plan r3 N2 any later control write moves updatedAt and hides the refusal, even without a status change => fixed (plan): recorded as a known limit under D10
- claude-diff r1: 5 findings
- claude-diff r1 F1 a refused task with a complete phase could get the success tone on the card and the pipeline board => fixed: handback_refused added to isTaskFailed; rendered board test added
- claude-diff r1 F2 a token echoed in its JSON-escaped spelling passed the by-value replacement => fixed: the escaped spelling is replaced too; test added
- claude-diff r1 F3 a control write between the refusal and the next read can hide the refusal briefly => rejected: a small window, and the next checkpoint heals it
- claude-diff r1 F4 the task view can read the marker while it is being written => rejected: a half-written file is ignored, so it is harmless
- claude-diff r1 F5 pattern redaction misses secret shapes the shared library does not know => rejected: a limit of the shared library, outside this PR
