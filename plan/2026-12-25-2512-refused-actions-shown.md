---
status: approved
issue: 2512
spec: spec/2026-12-25-2512-refused-actions-shown.md
tiers:
  1: "heavy - changes what the env auto-save sends, including the git token (secrets)"
  2: "standard - adapter return values, their readers, one background log"
  3: "heavy - the git token field and its env mirror (secrets)"
  4: "light - changelog line"
reviewers:
  - agy (plan) # another provider reads the plan against the code
  - agy (diff) # another provider checks the diff against the plan
files:
  - apps/frontend-web/src/stores/settings-store.ts
  - apps/frontend-web/src/stores/project-store.ts
  - apps/frontend-web/src/stores/insights-store.ts
  - apps/frontend-web/src/stores/github/pr-review-store.ts
  - apps/frontend-web/src/components/project-settings/hooks/useProjectSettings.ts
  - apps/frontend-web/src/components/settings/integrations/GitHubIntegration.tsx
  - apps/frontend-web/src/components/onboarding/OpenAICompatSetupStep.tsx
  - apps/frontend-web/src/components/github-issues/components/AutoFixButton.tsx
  - apps/frontend-web/src/lib/api-adapter.ts
  - apps/frontend-web/src/components/github-issues/hooks/useAutoFix.ts
  - apps/frontend-web/src/shared/types/ipc.ts
  - apps/frontend-web/src/shared/types/github-api.ts
  - apps/frontend-web/src/shared/i18n/locales/en/common.json
  - apps/frontend-web/src/shared/i18n/locales/fr/common.json
  - apps/frontend-web/src/shared/i18n/locales/pt-BR/common.json
  - apps/frontend-web/src/__tests__/refused-actions.test.tsx
  - apps/frontend-web/src/components/__tests__/ChatHistorySidebar.test.tsx # mock must return a promise
  - apps/frontend-web/src/pages/NeedsInputPage.test.tsx # its i18n mock must keep initReactI18next
  - CHANGELOG.md
  - intent/2026-12-25-2512-refused-actions-shown.md
  - spec/2026-12-25-2512-refused-actions-shown.md
  - plan/2026-12-25-2512-refused-actions-shown.md
dependencies: []
---

# Plan: show the server's refusal for the other portal actions

## Why

The API client answers `{ success: false, error }`; it does not throw. #2505
fixed the agent tools page and changelog generation. These still drop the answer
(checked on `dev` at 19405b04, 21 of 24 new tests fail there):

- Settings save and project settings save lose the reason.
- The env auto-save writes to the console only, then shows the refused value.
- The git provider fields and default branch keep the refused value.
- A refused PR review or follow-up spins forever.
- A refused Insights message stays on "thinking". A refused stop shows "idle"
  while the reply still runs.
- The onboarding LLM endpoint step moves on as if it had saved.
- A refused Auto Fix click spins forever. Refused tab state saves are silent.

Three names in the issue need no change:

- `resumeClaudeInTerminal` and `saveTerminalBuffer` have no caller.
- `startCLILoginTerminal`: `CLIAccountCard` already shows the refusal.
  `handleCLIStartLogin` in `LLMAccountsSettings` is never run, because the card
  does not call `onStartLogin`.

## Proposed outcome

- **O1.** An action a person started shows the server's reason when refused.
- **O2.** The page does not keep a refused switch, branch or git field, or show
  a review, stop or auto-fix that did not happen. A typed or cleared env field,
  including the GitHub token and repo inputs, keeps the new value, with the
  reason.
- **O3.** A refused background call is logged and not shown.
- **O4.** A token can still be typed one character at a time.

## Design

The design, alternatives and risks are in `spec/2026-12-25-2512-refused-actions-shown.md`. In short:

- Read the answer and toast, as #2505 does. No new helper.
- `updateProjectSettings` and `updateEnvConfig` take `background = false`.
  Background callers: the CLI auth auto-detect and the default-branch
  auto-detect in `GitHubIntegration`.
- The env auto-save sends only the changed fields and does not send a
  `githubToken` of 1 to 9 characters. A refused typed or cleared value stays in
  the field; a refused switch (boolean) does not change.
- GitLab and Azure DevOps git fields go back to the project store's value, and
  their env mirror is written only after the settings save is accepted. Same
  for the branch. The GitHub token and repo inputs write the env themselves and
  are not mirrored.
- `AddProjectModal`'s branch detection and the onboarding completion flag are
  background calls the API client already logs. No change.
- Changelog preferences and the theme toggle go through `saveSettings`, so they
  toast. A person started them.
- Unused `resumeClaudeInTerminal`, `saveTerminalBuffer` and `onStartLogin` code
  is left in place.
- The branch is behind `dev`: #2505, #2506 and #2504 landed and touch
  `api-adapter.ts`, `ipc.ts` and `CHANGELOG.md`. Merge `dev` before step 1.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 reason shown | `refused-actions.test.tsx` | pre-merge |
| O2 no false state | `refused-actions.test.tsx` | pre-merge |
| O3 background logged | `refused-actions.test.tsx` | pre-merge |
| O4 token can be typed | `refused-actions.test.tsx` | pre-merge |

## Steps

1. Stores and hook. `saveSettings` (settings-store) and `updateProjectSettings`
   (project-store): toast before `return false`. `useProjectSettings.updateEnvConfig`:
   send `updates` only; apply them with a functional `setEnvConfig`; apply a
   1 to 9 character `githubToken` without sending; on refusal toast (log when
   `background`) and return without applying if a value is a boolean.
   `updateProjectSettings` gets the same `background` flag.
   `stopMessage` (insights-store): replace the `try` with a `result.success`
   check; on refusal toast and return before finalizing. Add `errors.requestRefused`
   to the three `common.json` files. Add `refused-actions.test.tsx`.
   → verify by `npx vitest run src/__tests__/refused-actions.test.tsx`
   Deps: none
   Traps: locale parity test
   Skills: none
2. Calls that returned nothing. `api-adapter.ts`: `runPRReview`,
   `runFollowupReview`, `sendInsightsMessage` return the `post` promise;
   `startAutoFix` returns the promise too and logs `result.error` with
   `log.warn`. `AutoFixButton` shows the reason and stops processing. Change the types in
   `ipc.ts` and `github-api.ts`; `useAutoFix` marks its two polling calls
   `void` (lint). `sendMessage`: on refusal
   `setStatus({ phase: 'error', error })`; if `selectedProjectId` or the session
   changed since the send, set `idle` and toast instead. pr-review-store: keep the entry from
   before the start; one `undoIfRefused(key, before, request)` for both starts
   toasts and puts it back, or removes the key, unless progress has arrived. project-store tab state save:
   `console.error` when `!result.success`. In `ChatHistorySidebar.test.tsx`
   make `sendInsightsMessage` resolve `{ success: true }`; in
   `NeedsInputPage.test.tsx` spread `importOriginal()` into the
   `react-i18next` mock (the project store now loads the i18n setup).
   → verify by `npx vitest run` and `npx tsc --noEmit`
   Deps: 1
   Traps: none
   Skills: none
3. Components. `GitHubIntegration`: `restoreSaved(fields)` copies those fields
   from `useProjectStore` back into `setSettings`; use it when the git field
   save fails and when `handleBranchChange` (now async, awaits the save) fails,
   then return. Mirror git fields to the env only after the save is accepted.
   `handleSettingsChange` takes `mirrorEnv = true`; the GitHub token and repo
   handlers pass `false`.
   Auto-detect callers pass `background`. `OpenAICompatSetupStep.handleContinue`:
   call `onNext` only on success, else toast.
   → verify by `npx vitest run src/__tests__/refused-actions.test.tsx`
   Deps: 1
   Traps: none
   Skills: none
4. `CHANGELOG.md`, `[Unreleased]`, `Fixed`: one line for #2512. No guide or API
   description covers these messages.
   → verify by `git diff CHANGELOG.md`
   Deps: 1, 2, 3
   Traps: none
   Skills: none

## Post-merge

None. The change ships with the next frontend release.

## Tests

In `apps/frontend-web`, with a temporary `HOME`:

- `npx vitest run` → all pass (trial on `dev` 19405b04: 569 passed, 6 skipped).
- `npx tsc --noEmit` → no errors.
- `npx eslint . --max-warnings 2039` → pass (trial: 2035 warnings; `dev` alone
  has 2039, so no new warning fits).

Trial on unfixed code: `refused-actions.test.tsx` → 22 failed, 3 passed. On
fixed code → 24 passed. The GitHub repo typing test fails with `owe/eoioy` if
the GitHub handlers mirror again.

## Rollback

Revert the commit. No data or API change.

## Deviations

- `components/settings/sections/SectionRouter.tsx`: its prop type gains the
  `background` parameter (plan review F2). The file is not in `files:`.

## Evidence

- 1 red: `vitest run src/__tests__/refused-actions.test.tsx` on dev → 22 failed, 3 passed
- 1: `vitest run` → 549 passed, 6 skipped
- 2: `vitest run` → 549 passed, 6 skipped
- 3: `vitest run` → 549 passed, 6 skipped
- 3: `tsc`, `eslint` and `vite build` → no errors, 2025 warnings of 2039 allowed
- 4: CHANGELOG.md
- O1: `vitest run src/__tests__/refused-actions.test.tsx` → passed within the 549
- O2: `vitest run src/__tests__/refused-actions.test.tsx` → passed within the 549
- O3: `vitest run src/__tests__/refused-actions.test.tsx` → passed within the 549
- O4: `vitest run src/__tests__/refused-actions.test.tsx` → passed within the 549

## Review triage

First round (design, operations, proof reviewers):

- Token field could not be typed into => fixed (refused strings stay; short
  token not sent; test types it key by key).
- One bad stored value froze every env field => fixed (only changes are sent).
- Sticky token toast on GitLab and Azure typing => fixed (short mirror not sent).
- Env mirror wrote a refused git value => fixed (mirror after accept, test).
- Restoring `gitToken` blanks the field after reload => not changed: the field
  is already empty after a reload, because the store never holds the token.
- Undo could hide a running review => fixed (progress guard, test).
- Tiers understated the token path => fixed (steps 1 and 3 heavy; intent and
  spec added).
- Auto-detect saves showed toasts => fixed (`background`, test).
- Changelog named CLI login => fixed.
- Onboarding refusal under the test-failed heading => fixed (toast).
- Auto Fix button spun forever => fixed (test).
- Refused branch had no test => fixed (test).
- `return` in the env `catch` untested => removed; `dev`'s behaviour kept.

Second round (fresh and suites reviewers):

- Late env mirror overwrote typing in the GitHub token and repo fields =>
  fixed (`mirrorEnv`, typing test).
- Restore-and-mirror claim not true for GitHub => text narrowed, refused GitHub
  case tested.
- Refused nested or cleared env field snapped back => fixed (only booleans are
  held back, test).
- Late Insights refusal on another project's page => fixed (test).
- Plan out of date on #2505 => fixed; merge `dev` before step 1.

- agy-plan r1: 2 findings
- agy-plan r1 F1 a refused theme change keeps the new theme on the page => rejected: the reason is shown and the theme is only how this page looks; the plan limits undoing to values that would mislead
- agy-plan r1 F2 the updateEnvConfig prop type lacks the background parameter => fixed (apps/frontend-web/src/components/settings/sections/SectionRouter.tsx)
- agy-diff r1: 5 findings
- agy-diff r1 F1 the background test does not check that the refusal is logged => fixed (apps/frontend-web/src/__tests__/refused-actions.test.tsx)
- agy-diff r1 F2 the first typed characters replace the stored token => fixed (apps/frontend-web/src/components/settings/integrations/GitHubIntegration.tsx)
- agy-diff r1 F3 a refused message can mark another chat as failed => fixed (apps/frontend-web/src/stores/insights-store.ts)
- agy-diff r1 F4 SectionRouter.tsx is not in the file list => rejected: recorded under Deviations
- agy-diff r1 F5 three tests pass without the change => rejected: they guard the normal case, as the plan says
