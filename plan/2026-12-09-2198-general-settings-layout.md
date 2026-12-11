---
status: approved
issue: 2198
spec: spec/2026-12-09-2198-general-settings-layout.md
tiers:
  1: "standard — one settings component regrouped, dead component removed, three i18n keys, new tests; no behaviour change"
reviewers:
  - agy (plan) # Codex out of quota until 2026-12-10 23:52; owner chose agy; the step is not light
  - agy (diff) # the manager (Claude) implements step 1
files:
  - apps/frontend-web/src/components/project-settings/GeneralSettings.tsx
  - apps/frontend-web/src/components/project-settings/GeneralSettings.test.tsx
  - apps/frontend-web/src/components/project-settings/NotificationsSection.tsx # deleted
  - apps/frontend-web/src/components/project-settings/index.ts
  - apps/frontend-web/src/components/project-settings/README.md
  - apps/frontend-web/src/shared/i18n/locales/en/settings.json
  - apps/frontend-web/src/shared/i18n/locales/fr/settings.json
  - apps/frontend-web/src/shared/i18n/locales/pt-BR/settings.json
  - intent/2026-12-09-2198-general-settings-layout.md
  - spec/2026-12-09-2198-general-settings-layout.md
  - plan/2026-12-09-2198-general-settings-layout.md
dependencies: []
---

# Plan: Project → General settings are grouped, short and honest

AIFactory, branch `fix/2198-general-settings-layout`, base `dev`. The
manager does the one step.

## Decisions carried from the spec

- **Notifications:** delete the four switch rows and the "Notifications"
  heading in `GeneralSettings.tsx` (the section around lines 273-333).
  Keep the hint `<p>` as the last item. Set `projectSections.general.notificationsHint`:
  - en: "Notifications are set in Preferences → Notifications."
  - fr: "Les notifications se règlent dans Préférences → Notifications."
  - pt-BR: "As notificações são configuradas em Preferências → Notificações."
  Delete `NotificationsSection.tsx`, its export at `index.ts:15` and its
  README entry ("#### NotificationsSection.tsx" through its
  "Responsibilities" list, plus the tree line).
- **Groups:** `h3` headings `t('projectSections.general.groups.agents')` over
  Use CLAUDE.md, Remote Control and Copilot delegation, and
  `t('projectSections.general.groups.pullRequests')` over auto-open PR,
  auto-merge and the reviewer select. Put a `Separator` only between the
  Auto-Build block, the two groups and the hint.
- **Rows:** keep each label and control as they are. The one-line
  descriptions, verbatim:
  - Remote Control: "Drive new tasks from claude.ai/code or the Claude mobile app."
  - Copilot delegation: "New GitHub tasks hand implementation to GitHub Copilot Coding Agent."
  - Auto-open PR: "Push the branch, open a PR and request a review, then wait for you."
  - Auto-merge: "Merge and re-test only after an approving review."
  - Pre-merge reviewer: "Who must approve before auto-merge."
  Then `<details className="text-xs text-muted-foreground"><summary className="cursor-pointer">{t('projectSections.general.whatThisDoes')}</summary>…</details>`,
  holding the current paragraph unchanged, except that the pre-merge
  reviewer's drops its first sentence ("Who must approve before auto-merge."). Use CLAUDE.md keeps its i18n
  description and gets no disclosure.
- **New keys** under `projectSections.general`: `groups.agents` (Agents /
  Agents / Agentes), `groups.pullRequests` (Pull requests / Pull requests /
  Pull requests), `whatThisDoes` (What this does / À quoi ça sert / O que
  isso faz).
- **Bindings:** `checked`/`value`, `disabled` and every `setSettings`
  payload stay byte-for-byte the same.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 No notification switches; one line points to Preferences → Notifications | GeneralSettings.test.tsx: the four switch labels are absent and the hint key renders | pre-merge |
| O2 Two labelled groups; one-line descriptions; long text in closed What this does disclosures | GeneralSettings.test.tsx: both group headings, five closed details elements, each holding its long text | pre-merge |
| O3 No behaviour change; frontend checks pass | GeneralSettings.test.tsx: each switch and the select call setSettings with the original key; typecheck, lint, format:check and vitest pass | pre-merge |

## Steps

1. Add the tests to `apps/frontend-web/src/components/project-settings/GeneralSettings.test.tsx`
   and run them red. Then change `GeneralSettings.tsx`, the three
   `settings.json` files, `index.ts` and `README.md`, and delete
   `NotificationsSection.tsx`.
   → verify by:
   ```bash
   cd apps/frontend-web
   npx vitest run src/components/project-settings/GeneralSettings.test.tsx
   npm run typecheck && npm run lint && npm run format:check && npm test
   npx prettier --check src/components/project-settings/GeneralSettings.tsx src/components/project-settings/GeneralSettings.test.tsx
   grep -rn "NotificationsSection" src || echo "no references left"
   ```
   Deps: none
   Traps:
   - Auto-merge and the reviewer select are disabled unless `autoPr` is
     true, so the binding tests render with `autoPr: true`.
   - The test file mocks `react-i18next`, so `t()` returns keys.
   - `locale-parity.test.ts` does not cover `projectSections.general`, so
     the test file asserts the three new keys and `notificationsHint` are
     non-empty in en, fr and pt-BR.
   - The switches and the select have no `id`/`htmlFor`, so query them by
     order (`getAllByRole('switch')`, `getByRole('combobox')`) or within each
     row. `useClaudeMd` defaults to true, so clicking it sends `false`.
   - `format:check` only covers two files; run
     `npx prettier --check` on the changed files as well.
   - `<details>` is closed by default: do not set `open`.

## Tests

The step 1 commands.

## Post-merge

1. Tick AIF-10 and AIF-11 on #2198.

## Rollback

Revert the squash commit on `dev`.

## Deviations

- Step 1: `prettier --write` reformatted all of `GeneralSettings.tsx`, so the plan's `prettier --check` passes; the file was not Prettier-clean before. Bindings are unchanged, and the binding test proves each key.

### Evidence

- 1: `npx vitest run src/components/project-settings/GeneralSettings.test.tsx` → 6 passed (6 failed before the change)
- 1: `npm run typecheck` → exit 0; `npm run lint` → 0 errors, 2006 warnings; `npm run format:check` and `npx prettier --check` on both changed files → clean; `npm test` → 47 files, 429 passed, 6 skipped
- 1: `grep -rn NotificationsSection src` → no references left
- O1: GeneralSettings.test.tsx "shows no project notification switches" → passed
- O2: GeneralSettings.test.tsx "groups the toggles ... closed disclosures" → passed
- O3: GeneralSettings.test.tsx "keeps every control bound" and the locale test → passed

### Review triage

- agy-plan r1: 5 findings
- agy-plan r1 F1 locale-parity test does not cover projectSections.general => fixed (plan trap; test asserts the keys)
- agy-plan r1 F2 controls lack labels for role queries; useClaudeMd defaults true => fixed (plan trap)
- agy-plan r1 F3 pt-BR "isto" should be "isso" => fixed (spec and plan)
- agy-plan r1 F4 reviewer disclosure repeats the one-line description => fixed (spec and plan drop the first sentence)
- agy-plan r1 F5 format:check does not cover the changed files => fixed (plan adds prettier --check)
- agy-diff r1: 0 findings
