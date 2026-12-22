---
status: approved
issue: 2343
spec: spec/2026-12-12-2343-redrive-review-reason.md
tiers:
  1: "standard — one argument in the control writer, one call in the redrive and one line in the task view, with regression tests; four code files"
  2: "standard — a new union member, badge row, helper branch, exported set and header condition across seven frontend files, with new regression tests; more than the light size limit"
reviewers:
  - claude (plan) # no step is light; a fresh Claude agent reviews the plan (reviewed READY on 2026-12-12)
  - claude (diff) # a fresh Claude agent reviews the diff against this plan
files:
  - intent/2026-12-12-2343-redrive-review-reason.md
  - spec/2026-12-12-2343-redrive-review-reason.md
  - plan/2026-12-12-2343-redrive-review-reason.md
  - apps/web-server/server/services/task_control.py
  - apps/backend/qa/review_redrive.py
  - apps/web-server/server/routes/task_service.py
  - tests/test_task_control_plane.py
  - tests/test_review_redrive.py
  - tests/test_kubejob_review_redrive.py
  - apps/web-server/tests/test_task_refused_handback.py # one new case next to #2341's task-view cases
  - apps/frontend-web/src/shared/types/task.ts
  - apps/frontend-web/src/shared/constants/task.ts
  - apps/frontend-web/src/shared/i18n/locales/en/tasks.json
  - apps/frontend-web/src/shared/i18n/locales/fr/tasks.json
  - apps/frontend-web/src/shared/i18n/locales/pt-BR/tasks.json
  - apps/frontend-web/src/components/task-detail/TaskHeader.tsx
  - apps/frontend-web/src/stores/__tests__/review-reason.test.ts
  - apps/frontend-web/src/components/task-detail/TaskHeader.test.tsx
  - apps/frontend-web/src/components/task-detail/TaskDetailModal.tsx # deviation, see below
  - apps/frontend-web/src/components/task-detail/TaskDetailModal.test.tsx # deviation, see below
dependencies:
  - "AIFactory#2346 merged (#2341): it adds review_detail / reviewDetail, the header line and the tests this plan extends"
---

# Plan: a stalled peer review shows a badge and its reason, and no merge review

AIFactory, branch `fix/2343-redrive-review-reason`, created off `dev` (`876b46ee`). The PR says `Closes #2343`. The team lead implements both steps itself, in order, so there is no `coders:` entry.

**This branch rebases onto `dev` after #2346 merges, before step 1 starts.** Both changes edit the same frontend union, badge table, `showsMergeReview` and header line, and step 1 edits the overlay line #2346 adds. Until then the branch holds only the three artifacts.

## Decisions carried from the spec

- **D1** `apps/web-server/server/services/task_control.py`, `write_control` (about line 111): new keyword argument `review_detail: str | None = None`, documented in the docstring. In the body: under `if clear_review_reason:` also `current.pop("reviewDetail", None)`; under `elif review_reason is not None:` set `current["reviewDetail"] = review_detail` when it is not `None`, else `current.pop("reviewDetail", None)`. A status-only write changes neither. `CONTROL_FIELDS` is not changed.
- **D2** `apps/backend/qa/review_redrive.py`: module constant `REVIEW_STALLED = "review_stalled"`, exported in `__all__`. In the escalation strike (about lines 173-189): `write_control(main_spec_dir, status="human_review", review_reason=REVIEW_STALLED, review_detail=reason, updated_by="review_redrive")`, where `reason` is still `_escalation_reason(...)`. The returned record has `"reviewReason": REVIEW_STALLED` and a new `"reviewDetail": reason`. The `WriteControlFn` comment (about line 70) names `review_detail`.
- **D3** `apps/web-server/server/routes/task_service.py`, `load_spec_metadata`, control overlay: the line #2346 adds, `metadata["reviewDetail"] = None`, becomes `metadata["reviewDetail"] = control.get("reviewDetail")`.
- **D4** `apps/frontend-web/src/shared/types/task.ts`: `ReviewReason` gains `'review_stalled'` with a comment line. `shared/constants/task.ts`: `REVIEW_REASON_BADGES.review_stalled = { label: 'Review stalled', labelKey: 'reviewReason.reviewStalled', variant: 'warning' }`; `showsMergeReview` also returns false for `'review_stalled'`; a new export `REVIEW_REASONS_WITH_DETAIL: ReadonlySet<ReviewReason> = new Set(['handback_refused', 'review_stalled'])`. The three `tasks.json` locale files gain `reviewReason.reviewStalled` ("Review stalled"; fr "Revue bloquée"; pt-BR "Revisão parada").
- **D5** `components/task-detail/TaskHeader.tsx`: in the detail line's condition, `task.reviewReason === 'handback_refused'` becomes `task.reviewReason !== undefined && REVIEW_REASONS_WITH_DETAIL.has(task.reviewReason)`. The rest of the condition (`status === 'human_review'`, detail set) and the plain-text rendering stay.
- **Other portals (checked 2026-12-19):** no component in AIFactory, PFactory, TFactory or CFactory `origin/dev` renders `reviewReason` as raw text, and only AIFactory has `review_redrive`; PFactory and TFactory never receive the sentence. No change outside AIFactory.
- **Not done:** no rewrite of control files of tasks escalated before this change; no change to the other `write_control` callers; no websocket change; no card tooltip.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 A task escalated for a stalled peer review has the fixed review reason review_stalled in the control state and in the task the API returns | tests/test_review_redrive.py, tests/test_kubejob_review_redrive.py, apps/web-server/tests/test_task_refused_handback.py: stalled-review case | pre-merge |
| O2 The sentence that explains the escalation is kept with the task and returned in reviewDetail | the same three tests | pre-merge |
| O3 The frontend shows a "Review stalled" badge, shows the sentence in the task detail header, and does not offer the merge review | review-reason.test.ts and TaskHeader.test.tsx | pre-merge |
| O4 A later control write that sets another review reason, or clears it, also removes the sentence | tests/test_task_control_plane.py: detail cases | pre-merge |

## Steps

1. Server side: tests first, then D1-D3.
   - `tests/test_task_control_plane.py`: three typed cases on a temp spec directory. (a) `write_control(d, status="human_review", review_reason="review_stalled", review_detail="why")` stores `reviewDetail == "why"`. (b) After (a), `write_control(d, review_reason="completed")` removes `reviewDetail`; and after (a), `write_control(d, clear_review_reason=True)` removes it. (c) After (a), `write_control(d, status="in_progress")` keeps `reviewReason` and `reviewDetail`.
   - `tests/test_review_redrive.py` (about lines 215-222): the escalation record has `r2["reviewReason"] == "review_stalled"` and the cycle id in `r2["reviewDetail"]`; the control file has `reviewReason == "review_stalled"` and "stalled" in `reviewDetail.lower()`. Check the other escalation test in that file (`test_escalate_after_zero_strikes_when_configured`) and align any assertion on the sentence the same way.
   - `tests/test_kubejob_review_redrive.py` (about line 133): `control["reviewReason"] == "review_stalled"` and "stalled" in `control["reviewDetail"].lower()`.
   - `apps/web-server/tests/test_task_refused_handback.py`: one new case (d): a spec directory with a control state written through `task_control.write_control(spec_dir, status="human_review", review_reason="review_stalled", review_detail="Peer review stalled: cycle 3 …")` and no refusal file; `load_spec_metadata` gives `human_review`, `review_stalled` and that detail, and `task_to_dict(spec_to_task(...))` emits `reviewReason` and `reviewDetail` with the same values.
   - Run before the code change and record the red result: (a), (b) (as a `TypeError` on the unknown argument), (c), the changed redrive assertions and (d) fail.
   - Apply D1-D3.

   → verify by:
   ```bash
   cd /tmp/claude-1000/s/284146946909/scratchpad/teams/aif2343/AIFactory || exit 1
   export HOME=/tmp/claude-1000/s/284146946909/scratchpad/teams/aif2343/home && mkdir -p "$HOME"
   V=/mnt/code/Source-home/GitHub/AIFactory/apps/backend/.venv/bin
   env -u PYTHONPATH PYTHONPATH=apps/backend:apps/web-server $V/python -m pytest -q -p no:cacheprovider tests/test_task_control_plane.py tests/test_review_redrive.py tests/test_kubejob_review_redrive.py apps/web-server/tests/test_task_refused_handback.py
   env -u PYTHONPATH PYTHONPATH=apps/backend:apps/web-server $V/python -m pytest -q -p no:cacheprovider $(git grep -l -E 'write_control|review_redrive' -- tests apps/web-server/tests)
   $V/python scripts/cq_ratchet.py --base origin/dev --ruff $V/ruff --config standards/ruff.toml --paths 'apps/backend/*.py' 'apps/web-server/*.py' 'scripts/*.py'
   $V/python scripts/cq_ratchet.py --tool mypy --base origin/dev --mypy $V/mypy --config standards/mypy.ini --paths 'apps/backend/*.py' 'apps/web-server/*.py' 'scripts/*.py'
   ```
   Expected: all pass; both ratchets report 0 regressed.
   Red run: the first command's new and changed cases before D1-D3.
   Deps: #2346 merged and this branch rebased onto it
   Traps:
   - Before editing, search `apps` for code that reads the redrive's returned `reviewReason` or matches the text "Peer review stalled" (the redrive service, the kubejob reconciler, websocket emits). If one of them forwards the reason to the frontend, it now forwards the token, which is the intent; if one of them parses the sentence, stop and report.
   - Fakes of `write_control` in tests take keyword arguments; a fake with a fixed signature fails on `review_detail`. Fix the fake, not the call.
   - The ratchets compare committed `HEAD` with `origin/dev`: commit first, then run them.
   - `git commit --no-verify`; CI gates.

2. Frontend: tests first, then D4-D5.
   - `apps/frontend-web/src/stores/__tests__/review-reason.test.ts`: `showsMergeReview('review_stalled')` is false, and `reviewReasonBadge('review_stalled')` has label `Review stalled` and variant `warning`.
   - `apps/frontend-web/src/components/task-detail/TaskHeader.test.tsx` (added by #2346): a task with `reviewReason: 'review_stalled'` and a `reviewDetail` renders the badge and the sentence as text; the existing `handback_refused`, `errors` and `in_progress` cases are unchanged.
   - Run before the code change and record the red result: the new cases fail, and `tsc` reports the unknown union member.
   - Apply D4-D5.

   → verify by:
   ```bash
   cd /tmp/claude-1000/s/284146946909/scratchpad/teams/aif2343/AIFactory/apps/frontend-web || exit 1
   export HOME=/tmp/claude-1000/s/284146946909/scratchpad/teams/aif2343/home && mkdir -p "$HOME"
   npm run typecheck
   npx vitest run src/stores/__tests__/review-reason.test.ts src/components/task-detail/TaskHeader.test.tsx
   npx vitest run
   npm run lint
   ```
   Expected: the type check passes, the tests pass, lint reports 0 errors and stays within its warning limit.
   Red run: the two test files before D4-D5.
   Deps: 1
   Traps:
   - The worktree has no `node_modules`, and the main checkout has no frontend dev dependencies. Do not symlink from the main checkout. Run `npm ci --ignore-scripts` at this worktree's root (ignored by git). `git status` must show nothing new from it.
   - `REVIEW_REASON_BADGES` is a `Record` over the union: the type check fails until the badge exists. Fix every place `tsc` names; do not cast.
   - `git fetch origin` before the last checks; if `origin/dev` moved, rebase the unpushed branch and rerun both steps' commands.

## Post-merge

1. Released with the next AIFactory image. Nothing else.

## Tests

The commands of steps 1 and 2: all pass, both ratchets report 0 regressed, the frontend type check and lint pass. Red runs before each fix as listed in the steps.

## Rollback

Revert the merge commit. A `reviewDetail` left in a `task_control.json` is then ignored, and a `review_stalled` reason shows no badge, as the sentence did before.

## Deviations

- #2346 was still open (CI queued) on 2026-12-19, so the branch carries `fix/2341-refused-handback` (head 08f52c38, merged in) instead of being rebased onto `dev`, and the PR is stacked on that branch. Retarget to `dev` once #2346 merges.
- `write_control` now has six parameters, so `# noqa: PLR0913` (house style, as in `agent_sandbox/env.py`) keeps the ruff ratchet at 0 regressed.
- Ratchet base for the checks is `origin/fix/2341-refused-handback`, not `origin/dev`.
- A write with `clear_review_reason=True` and a `review_detail` drops the detail (the clear wins); covered in `test_review_detail_is_stored_with_the_reason_and_dropped_with_it`.
- Wider server run: `test_question_checker`, `test_question_guards`, `test_questions_mcp`, `test_project_tenant_check` fail at collection on the stale `mcp` in the shared venv (`Server.__init__() ... on_list_tools`), unrelated to this change.
- 2026-12-22 retarget: #2346 was squash-merged into `dev` (`86cb60a0`) and the PR's base is now `dev`. `origin/dev` was merged in (not rebased), with `08f52c38` as the merge base for resolution; the diff against `dev` matches the earlier diff against `08f52c38` (same 18 files, same hunks). The ratchet base is `origin/dev` again.
- 2026-12-22 diff review (Codex): D5 names `TaskHeader.tsx`, which the app never mounts; `App.tsx` opens `TaskDetailModal`, which builds its own header. O3 needs the sentence there, so `TaskDetailModal.tsx` shows it under the header badges (same condition), covered by the new `TaskDetailModal.test.tsx`. This also shows #2341's `handback_refused` sentence there. The `TaskHeader` change stays.

## Evidence

## Review triage

- diff-codex r1: 3 findings
- diff-codex r1 F1 [blocker] the mounted task detail modal never shows the sentence => fixed, see Deviations
- diff-codex r1 F2 a stalled task with no completed subtasks shows Incomplete, not Review stalled => deferred: predates this change, and exempting it removes Resume Task, which the spec did not decide
- diff-codex r1 F3 the modal header badge is not translated => deferred: the modal shows every reason's English label
- diff-codex r2: 2 findings (F1 confirmed fixed; verdict NOT READY)
- diff-codex r2 F1 a stalled task with no completed subtasks shows Incomplete and no Review stalled badge (suggested: render the reason badge beside Incomplete) => deferred: same as r1 F2, round limit reached, for the owner
- diff-codex r2 F2 the modal badge uses the English label (suggested: t(badge.labelKey)) => deferred: same as r1 F3, for the owner
