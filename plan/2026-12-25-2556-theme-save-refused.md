---
status: approved
issue: 2556
tiers:
  1: "standard - local new logic in the settings store and hook, with regression tests"
  2: "light - one changelog entry"
reviewers:
  - agy (plan) # another provider reads the plan against the code
  - agy (diff) # another provider checks the diff against the plan
files:
  - apps/frontend-web/src/stores/settings-store.ts
  - apps/frontend-web/src/components/settings/hooks/useSettings.ts
  - apps/frontend-web/src/components/settings/AppSettings.tsx
  - apps/frontend-web/src/components/settings/AppSettings.test.tsx
  - apps/frontend-web/src/__tests__/refused-theme-save.test.tsx
  - apps/frontend-web/src/__tests__/app-shell.test.tsx
  - CHANGELOG.md
  - plan/2026-12-25-2556-theme-save-refused.md
dependencies: []
---

# Plan: a theme that could not be saved does not stay on the screen

## Why

The claim is true on dev, reproduced with page tests (the five cases
for O1 to O4 fail).

- The theme is put into the store before it is saved: `ThemeSelector.tsx`
  (Preferences, live preview) and `App.tsx` `handleThemeChange` (top bar).
- `saveSettings` in `stores/settings-store.ts` changes nothing when the save
  fails, so the preview stays. After a reload the server's value is back.
- Preferences already shows "Failed to save settings", and every refused save
  already raises a toast with the reason. A server that does not answer ends the
  same way, because `apiRequest` returns `{ success: false }`. Only the revert
  is missing.
- Language on the same page changes at once in the same way. Color theme does
  too, but has one choice and is hidden. UI scale has no control.
- Leaving Preferences with an unsaved theme preview can show a theme that is
  not the saved one: `useSettings` records the "original" theme before the load
  ends (`system` on a direct load).

## Proposed outcome

- **O1.** A refused theme save, from Preferences or the top bar, puts the saved
  theme back and says that it was not saved.
- **O2.** A refused language save puts the saved language back.
- **O3.** A refused save on Preferences keeps the other unsaved edits.
- **O4.** Leaving Preferences with an unsaved theme preview puts the saved theme
  back.

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23.

- Fix it in `saveSettings`, which both paths use. The store keeps
  `savedSettings`: what the server has. It is set on load and merged on every
  successful save.
- On a failed save, `theme`, `colorTheme`, `uiScale` and `language` in the
  update go back to the saved value, only where the store still shows the
  refused value. A newer choice is left alone.
- `useSettings` today replaces the whole draft when the store changes, so the
  revert would drop the other unsaved edits. It merges only the changed keys.
  A key that the loaded settings do not have is removed from the draft, as
  today (not left as `undefined`), so Save does not send a client default for
  it and a refused save does not add one to the store.
- No new text. The existing alert and toast say that the save failed.
- `revertTheme` (leaving the page) reads `savedSettings`. `originalThemeRef`
  and `commitTheme` are removed.
- An unsaved language preview still stays after leaving the page. Not changed.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 | `refused-theme-save.test.tsx` (Preferences, top bar with its toast, last saved value) | pre-merge |
| O2 | `refused-theme-save.test.tsx` (language: store and text language, save throws) | pre-merge |
| O3 | `refused-theme-save.test.tsx` (notification switch after the refused save) | pre-merge |
| O4 | `refused-theme-save.test.tsx` (leave the page with a preview) | pre-merge |

## Steps

Paths are under `apps/frontend-web/src/`. Write the test first and see it fail.
The page lint limit is near: add no warning (no `!` in the test).

Before step 1, rebase the task branch on `origin/dev`. It has moved since this
branch point (682e8dee) and added `CHANGELOG.md` lines where step 2 writes, so
add that line by hand. The other files of this plan had not changed there at
0e7071c9.

1. Test `__tests__/refused-theme-save.test.tsx`: render `App` at `/preferences`
   with a `window.API` proxy (`on*` members return an unsubscribe function),
   `saveSettings` answering `{ success: false }`. The mock `getSettings` sends
   `theme`, `colorTheme`, `uiScale` and `language`, as the server always does.
   Seven cases: Preferences theme with a notification switch changed first;
   language through the store, where the save throws and `i18n.language` goes
   back; top-bar theme with the toast; a failure after one successful save;
   leaving Preferences with an unsaved preview; a theme chosen while a refused
   save is pending stays, and that refusal makes no store update; Save after a
   direct load from a server that sends no `colorTheme` sends no key the server
   did not send (not even as `undefined`), and its refusal adds none to the
   store. The last two guard the design rules and pass on old code.
   `stores/settings-store.ts`:
   - `SettingsState` and the initial state get `savedSettings: AppSettings`
     (initial `DEFAULT_APP_SETTINGS`).
   - `setSettings` sets both `settings` and `savedSettings` (only
     `fetchSettings` calls it).
   - Above `saveSettings` (about line 359):

     ```ts
     // These are on the screen before they are saved (#2556).
     const PREVIEWED = ['theme', 'colorTheme', 'uiScale', 'language'] as const;

     function showSaved(updates: Partial<AppSettings>): void {
       const { settings, savedSettings, updateSettings } = useSettingsStore.getState();
       // Only where the refused value is still shown.
       const back = PREVIEWED.filter((key) => key in updates && settings[key] === updates[key]);
       if (back.length === 0) return;
       updateSettings(Object.fromEntries(back.map((key) => [key, savedSettings[key] ?? DEFAULT_APP_SETTINGS[key]])));
     }
     ```

   - In `saveSettings`: on success also merge `updates` into `savedSettings`;
     call `showSaved(updates)` on a refused answer and in the `catch`.

   `components/settings/hooks/useSettings.ts`, the "Sync with store" effect:

   ```ts
   const syncedRef = useRef(currentSettings);
   useEffect(() => {
     const before = syncedRef.current;
     syncedRef.current = currentSettings;
     setSettings((draft) => {
       const next: Partial<AppSettings> = { ...draft };
       for (const key of Object.keys({ ...before, ...currentSettings }) as (keyof AppSettings)[]) {
         if (before[key] === currentSettings[key]) continue;
         // A key the loaded settings do not have is removed, so Save does not send a client default.
         if (key in currentSettings) Object.assign(next, { [key]: currentSettings[key] });
         else delete next[key];
       }
       return next as AppSettings;
     });
   }, [currentSettings]);
   ```

   Same file: `revertTheme` puts `theme`, `colorTheme` and `uiScale` back from
   `useSettingsStore.getState().savedSettings`. Remove `originalThemeRef` (also
   from the mount effect) and `commitTheme`. Remove the `commitTheme` call in
   `components/settings/AppSettings.tsx` and its mock in `AppSettings.test.tsx`.

   `__tests__/app-shell.test.tsx`: add
   `saveSettings: () => Promise.resolve({ success: true })` to `apiTarget`. The
   test "keeps a top-bar theme choice saved" had no save mock, so its save was
   refused. `refused-actions.test.tsx` "settings save: shows the reason, store
   unchanged" must pass unchanged.
   Check: `npm test`, `npm run typecheck`, `npm run lint` (warning count not
   above the base).
2. `CHANGELOG.md`, first line under `## [Unreleased]` `### Fixed`: "A theme or
   language that could not be saved no longer stays on the screen (#2556). When
   the server refuses the save or does not answer, the page goes back to the
   saved value and says so. Other unsaved edits on Preferences are kept.
   Leaving Preferences with an unsaved theme preview puts the saved theme back."
   No guide or API description describes this behaviour.
   Check: the line is there.

## Tests

`cd apps/frontend-web && npx vitest run refused-theme-save` (five cases red before
step 1, all green after), then `npm test`, `npm run typecheck`, `npm run lint`,
`npm run build`.

## Rollback

Revert the commit. Page code only; nothing is stored or migrated.

## Evidence

- 1 red: `npx vitest run refused-theme-save` with the new test on dev's code → 5 failed, 2 passed
- 1: `npm test` in apps/frontend-web → 589 passed, 6 skipped
- 1: `npm run typecheck`, `npm run build` → exit 0
- 1: `npm run lint` → 0 errors, 2031 warnings (limit 2039)
- 2: CHANGELOG.md
- O1: `npx vitest run refused-theme-save` → passed in the run above
- O2: `npx vitest run refused-theme-save` → passed in the run above
- O3: `npx vitest run refused-theme-save` → passed in the run above
- O4: `npx vitest run refused-theme-save` → passed in the run above

Not checked: the page in a real browser.

## Review triage

## Deviations

- agy-plan r1: 3 findings
- agy-plan r1 F1 sync effect leaves absent keys as undefined => fixed (apps/frontend-web/src/components/settings/hooks/useSettings.ts removes them; the direct-load case in apps/frontend-web/src/__tests__/refused-theme-save.test.tsx failed on the previous patch and passes now)
- agy-plan r1 F2 refused save updates the store with nothing to put back => fixed (apps/frontend-web/src/stores/settings-store.ts returns early; the newer-choice case failed on the previous patch and passes now)
- agy-plan r1 F3 no toast when saveSettings rejects => rejected: not reachable in the app. The only window.API.saveSettings is apps/frontend-web/src/lib/api-adapter.ts:708 (put, then apiRequest). apiRequest in apps/frontend-web/src/lib/api-client.ts wraps header setup, JSON.stringify, fetch and response parsing in try/catch and returns { success: false, error }, which takes the toast path. Only a throwing mock reaches the catch, as the review itself says.
- agy-diff r1: 0 findings
