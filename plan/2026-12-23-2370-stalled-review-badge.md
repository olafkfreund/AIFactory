---
status: approved
issue: 2370
tiers:
  1: "standard — one new branch in the card's reason line, with a new regression test"
  2: "standard — both badges and translated labels in the task window, with regression tests"
reviewers:
  - agy (plan)  # one read-only review of the draft; not every step is light
  - agy (diff)  # another provider than the implementer
files:
  - plan/2026-12-23-2370-stalled-review-badge.md
  - apps/frontend-web/src/components/TaskCard.tsx
  - apps/frontend-web/src/components/TaskCard.review-stalled.test.tsx
  - apps/frontend-web/src/components/task-detail/TaskDetailModal.tsx
  - apps/frontend-web/src/components/task-detail/TaskDetailModal.test.tsx
  - apps/frontend-web/src/stores/__tests__/review-reason-locales.test.ts
dependencies: []
---

# Plan: a stalled review keeps its badge, translated, when nothing is completed (#2370)

Branch `fix/2370-stalled-review-badge`, based on `dev` (`55f342c1`). The PR says `Closes #2370`.

## Why

Both gaps are still in the code at `55f342c1`, and new tests fail on them.

- `isIncompleteHumanReview` (`stores/task-store.ts`) is true for a
  `review_stalled` task with no completed subtask. The task window then draws
  only "Incomplete". The card shows "Needs Resume" and the reason line
  "Incomplete". "Review stalled" appears in neither.
- `TaskDetailModal.tsx` draws `badge.label` (English) instead of
  `t(badge.labelKey)`. The card already translates.

## Proposed outcome

- **O1.** A stalled review with no completed subtask shows "Incomplete" and "Review stalled" on the card and in the task window, and Resume stays available.
- **O2.** The task window shows every review-reason badge in the chosen language, and every language file has every label.

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23: show both
badges; translate every review-reason badge in the task window; frontend only.

- `isIncompleteHumanReview` is not changed. Excluding `review_stalled` there
  would remove Resume.
- Card: `WorkCard` has one status badge (which stays "Needs Resume") and one
  reason line. The reason line becomes `Incomplete · Review stalled`, both
  translated. `WorkCard` is not changed.
- Window: the review badge is built once and drawn in both header branches. In
  the Incomplete branch it is drawn only for `review_stalled`.
- The window's memo returns `t(badge.labelKey)` and depends on `t`, so a
  language change updates it.
- The three `tasks.json` files already hold all eleven labels. No new key. A new
  test keeps it so.
- Kept apart from #2397: `WorkspaceStatus.tsx` and `useTaskDetail.ts` are not
  touched.
- Documentation: no guide or API description mentions this badge. `CHANGELOG.md`
  is written at release time from the merged PRs, so this PR adds no entry.

## Done when

| Outcome | When | Check |
| ------- | ---- | ----- |
| O1 both badges, Resume kept | pre-merge | `TaskCard.review-stalled.test.tsx` and `TaskDetailModal.test.tsx` pass |
| O2 translated in every language | pre-merge | `TaskDetailModal.test.tsx` (French) and `review-reason-locales.test.ts` pass |

## Steps

All commands run in `apps/frontend-web`. The worktree needs its own `npm ci` at
the repo root: the main checkout has no vitest.

1. **Card.** Add `components/TaskCard.review-stalled.test.tsx`, which imports
   `../shared/i18n` (the test setup does not start i18n): a
   `review_stalled` task with one pending subtask shows
   `Incomplete · Review stalled` and a Resume button. It fails. A second case,
   `errors` with a pending subtask, shows only `Incomplete`; it guards the
   `review_stalled` condition. Then in
   `components/TaskCard.tsx`, in the `reason` memo, replace the `isIncomplete`
   line:

   ```tsx
   if (isIncomplete) {
     // #2370: a stalled review says so next to "Incomplete", which keeps Resume.
     return task.reviewReason === 'review_stalled' && reviewReasonInfo
       ? `${t('labels.incomplete')} · ${reviewReasonInfo.label}`
       : t('labels.incomplete');
   }
   ```

   Add `task.reviewReason` to the memo's dependencies.
   Check: `npx vitest run TaskCard.review-stalled`.
2. **Task window.** In `components/task-detail/TaskDetailModal.test.tsx`, import
   `../../shared/i18n` (the test setup does not start i18n), and add three
   cases: both badges and "Resume Task" with a pending subtask; only
   "Incomplete", and no "Has Errors", for `errors` with a pending subtask;
   "Revue bloquée" with a completed and with a pending subtask, rendered in
   English and then switched to French inside `act` (an `afterEach` switches
   back to English), which guards the memo's
   `t` dependency. The window has two
   "Resume Task" buttons, so use `getAllByRole`. Add
   `stores/__tests__/review-reason-locales.test.ts`: each of `en`, `fr` and
   `pt-BR` has a label for every entry of `REVIEW_REASON_BADGES`. Then in
   `TaskDetailModal.tsx`:
   - the badge memo returns `t(badge.labelKey)`; dependencies
     `[task.reviewReason, t]`;
   - after it, `const reviewBadge = task.status === 'human_review' &&
     reviewBadgeVariant && reviewLabel && (<Badge ...>)`;
   - the status branch draws `{reviewBadge}` in place of the inline badge;
   - the Incomplete branch adds
     `{task.reviewReason === 'review_stalled' && reviewBadge}` after
     "Incomplete".

   Check: `npx vitest run TaskDetailModal review-reason`.

## Tests

- `npx vitest run TaskDetailModal TaskCard review-reason locale`: tried
  on a copy. Old code: 4 failed, 19 passed. Fixed code: 23 passed.
  Removing either `review_stalled` condition, or `t` from the memo, fails 2.
- `npx vitest run`: 462 passed, 6 skipped. `npx tsc --noEmit`: clean.
  `npx eslint` on the changed files: 0 errors.

## Rollback

Revert the PR. Display only: no data, API or setting changes.

## Deviations

## Evidence

- 1 red: `npx vitest run TaskDetailModal TaskCard.review-stalled review-reason` with both components from dev → 4 failed, 17 passed
- 1: `npx vitest run` → 54 files, 462 passed, 6 skipped
- 2: `npx vitest run` → 54 files, 462 passed, 6 skipped
- 2: `npx tsc --noEmit -p .` → exit 0
- 2: `npx eslint` on the four changed .tsx files → 0 errors, 28 warnings, as before
- O1: `npx vitest run TaskDetailModal TaskCard.review-stalled` → passed
- O2: `npx vitest run TaskDetailModal review-reason` → passed

## Review triage

- agy-plan r1: 2 findings
- agy-plan r1 F1 the card test must import i18n => fixed (fb96d3e4b4)
- agy-plan r1 F2 the French cases must switch back to English => fixed (fb96d3e4b4)
- agy-diff r1: 0 findings
