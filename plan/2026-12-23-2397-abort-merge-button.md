---
status: approved
issue: 2397
tiers:
  1: "standard - local UI logic with translations, with a new component test"
reviewers:
  - agy (plan)   # a second provider checks when the button shows and what the dialog promises
  - agy (diff)   # a second provider checks the diff against this plan
files:
  - apps/frontend-web/src/components/task-detail/task-review/WorkspaceStatus.tsx
  - apps/frontend-web/src/components/task-detail/task-review/WorkspaceStatus.test.tsx     # new
  - apps/frontend-web/src/components/task-detail/task-review/README.md
  - apps/frontend-web/src/shared/i18n/locales/en/taskReview.json
  - apps/frontend-web/src/shared/i18n/locales/fr/taskReview.json
  - apps/frontend-web/src/shared/i18n/locales/pt-BR/taskReview.json
  - plan/2026-12-23-2397-abort-merge-button.md
dependencies: []
---

# Plan: show the abort button when a merge is open

## Why

The "Abort Merge" button in `WorkspaceStatus.tsx` renders only while
`mergeStep` is not `idle` and there is an error. In `unifiedMerge`
(`useTaskDetail.ts`) every failure sets the error and then sets `mergeStep` back
to `idle` in the same update. So the button never shows after a merge stops
halfway. Only the API can abort.

Checked on `55f342c1`: still true. A test that renders the card with
`mergeInProgress: true` finds no abort button.

## Proposed outcome

- **O1.** When the merge preview says a merge is open, the review card shows an
  "Abort merge" button.
- **O2.** Abort runs only after a confirmation that says what it discards.
- **O3.** No button when no merge is open, or while this view's own merge runs.
- **O4.** The new text is translated in en, fr and pt-BR.

## Design

Frontend only. The app already has the flag:
`mergePreview.gitConflicts.mergeInProgress`. `unifiedMerge` reloads the preview
after a failed merge, so the flag is fresh then. The preview also loads when the
review opens, so a merge left open earlier is seen too.

In `WorkspaceStatus.tsx`:

- Show a warning box with the button when `onAbortMerge` is given, the flag is
  true, `mergeStep` is `idle` and `isMerging` is false.
- The button opens the existing `AlertDialog`. Confirming closes it (no
  `preventDefault`, unlike `DiscardDialog`). Its
  text says: abort ends the merge in the project checkout and any merge in the
  task's worktree; conflict resolutions and uncommitted merge results are
  discarded; the project merge may belong to another task or to the person;
  uncommitted "Stage only" changes are lost; the merge may still be running and
  abort discards its work; commits are kept.
- While `isAbortingMerge`, the button is disabled and shows a spinner.
- Remove the old button in the progress block. It cannot be reached.

`onAbortMerge` and `isAbortingMerge` are already passed by `TaskDetailModal` and
`MissionControl`. The hook and the API do not change.

Decided by the manager on the owner's pre-approval of 2026-12-23:

- Frontend only. The flag reports the project checkout only. A merge open only
  in the task's worktree shows no button. That would need a new preview field in
  `worktree_merge.py`, which #2373 is changing.
- Confirm with a dialog, not a tooltip: abort cannot be undone.
- The merge in the project checkout is shared by all tasks of the project, so
  the button shows on any of their review cards. The dialog says so.
- "Stage only" runs `git merge --no-commit` in the project checkout, so a
  diverged branch leaves a merge open on purpose. Other tasks' cards offer to
  abort it. The dialog names that loss.
- `isMerging` and `mergeStep` are local to one view. After the task is reopened,
  in another tab or session, or on another card, the button can show while a
  merge is still running. The dialog says so. Knowing it for certain would need
  a backend field.

Not changed: the card is hidden when the task has no worktree, and right after
"Stage only". The button is not added there.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 button shown for an open merge | `offers to abort an open merge, and aborts only after confirmation` | pre-merge |
| O2 confirmation first, and it names the loss | the same test | pre-merge |
| O3 no button otherwise | `no button when no merge is open`, `no button while a merge is running` (`mergeStep` and `isMerging`) | pre-merge |
| O4 three languages | `fr/pt-BR has every abort merge message` in `WorkspaceStatus.test.tsx` | pre-merge |

## Steps

1. All files in `files:`.
   - `WorkspaceStatus.tsx`: import `useTranslation` and the `AlertDialog` parts
     from `../../ui/alert-dialog`. Next to `hasGitConflicts` (line 209) add
     `const { t } = useTranslation('taskReview')` and `showAbortMerge`. Render
     the box after the workspace error block (lines 332-337). Delete the
     `{workspaceError && onAbortMerge && (...)}` block (lines 523-544).
   - The three `taskReview.json` files: add `merge.abort` with `notice`,
     `button`, `aborting`, `title`, `description`, `cancel`, `confirm`.
   - New `WorkspaceStatus.test.tsx`: the tests named above, plus
     `button is disabled while aborting`. The running-merge test also
     sets `workspaceError`, so it fails when the old button is still there.
   - `task-review/README.md`: a short "Abort merge" paragraph after the
     conditional rendering section.

   Verify by `npx vitest run src/components src/shared/i18n` and
   `npx tsc --noEmit` in `apps/frontend-web`.
   Deps: none
   Traps: `npm ci` belongs at the repo root (npm workspace), in the task
   worktree, not in the main checkout. Node's `NODE_ENV=production` breaks
   render tests; use `NODE_ENV=test`. ESLint warnings must not rise (35 on
   `WorkspaceStatus.tsx` before and after). No `CHANGELOG.md` entry: release
   commits write it.
   Skills: none

## Post-merge

None.

## Tests

`npx vitest run src/components src/shared/i18n` passes.
`npx tsc --noEmit` passes. `npx eslint` on the two `.tsx` files adds no warning.
Not tried in a browser.

## Rollback

Revert the commit. No data or settings change.

## Deviations

- Step 1: the running-merge test has one case per condition and also sets
  `filesChanged`. Without it the block that held the old button is not drawn.

## Evidence

- 1 red: `npx vitest run src/components/task-detail/task-review/WorkspaceStatus.test.tsx` on the old component → 3 failed, 4 passed
- 1: `npx vitest run src/components src/shared/i18n` → 36 files, 254 passed, 6 skipped
- 1: `npx tsc --noEmit` → exit 0
- 1: `npx eslint` on the two .tsx files → 0 errors, 35 warnings, as before
- O1: `npx vitest run src/components/task-detail/task-review/WorkspaceStatus.test.tsx -t "offers to abort"` → passed
- O2: `npx vitest run src/components/task-detail/task-review/WorkspaceStatus.test.tsx -t "offers to abort"` → passed
- O3: `npx vitest run src/components/task-detail/task-review/WorkspaceStatus.test.tsx -t "no button"` → passed
- O4: `npx vitest run src/components/task-detail/task-review/WorkspaceStatus.test.tsx -t "every abort merge message"` → passed

## Review triage

- agy-plan r1: 3 findings
- agy-plan r1 F1 wrong end line of the block to delete => fixed (630bfaed5f)
- agy-plan r1 F2 copying DiscardDialog would leave the dialog open => fixed (630bfaed5f)
- agy-plan r1 F3 the running-merge test needs a workspace error to fail => fixed (630bfaed5f)
- agy-diff r1: 2 findings
- agy-diff r1 F1 the running-merge test does not fail when the old button is left in place => fixed (8343aca40d)
- agy-diff r1 F2 the running-merge test renders the component twice in one test => fixed (8343aca40d)
