---
status: approved
issue: 2198
intent: intent/2026-12-09-2198-general-settings-layout.md
---

# Spec: Project → General settings are grouped, short and honest

## Design

All in `apps/frontend-web/src/components/project-settings/GeneralSettings.tsx`, apart from
the dead-code removal and locale keys.

1. **Notifications (AIF-10).** Delete the section's four `Switch` rows and its
   "Notifications" heading. Keep the `<p>` with
   `t('projectSections.general.notificationsHint')` as the last item on the
   page. Change that key's value in each locale to say where notifications
   live:
   - en: "Notifications are set in Preferences → Notifications."
   - fr: "Les notifications se règlent dans Préférences → Notifications."
   - pt-BR: "As notificações são configuradas em Preferências → Notificações."
   Delete the unused `NotificationsSection.tsx`, its export in
   `project-settings/index.ts` and its README entry. No file imports it.
2. **Groups (AIF-11).** Below the Auto-Build block, two sections with `h3`
   headings from new keys:
   - `projectSections.general.groups.agents` ("Agents"): Use CLAUDE.md,
     Remote Control by default, Copilot delegation by default.
   - `projectSections.general.groups.pullRequests` ("Pull requests"):
     auto-open PR, auto-merge, pre-merge reviewer.
   There is a `Separator` between groups only, not between every toggle.
3. **Rows.** Each toggle keeps its current label and control. Its long
   paragraph becomes:
   - a one-line description (`text-xs text-muted-foreground`, hard-coded
     English like the existing labels):
     - Remote Control: "Drive new tasks from claude.ai/code or the Claude mobile app."
     - Copilot delegation: "New GitHub tasks hand implementation to GitHub Copilot Coding Agent."
     - Auto-open PR: "Push the branch, open a PR and request a review, then wait for you."
     - Auto-merge: "Merge and re-test only after an approving review."
     - Pre-merge reviewer: "Who must approve before auto-merge."
   - then a native `<details>` (closed by default) whose `<summary>` is
     `t('projectSections.general.whatThisDoes')` ("What this does") and whose
     body is the current paragraph, unchanged (except that the pre-merge reviewer's
     drops its first sentence, which the one-line description now says), with its links, `code` and
     `strong` elements and the ruleset help text.
   Use CLAUDE.md keeps its existing one-line i18n description and gets no
   disclosure.
4. New keys (en / fr / pt-BR):
   - `groups.agents`: Agents / Agents / Agentes
   - `groups.pullRequests`: Pull requests / Pull requests / Pull requests
   - `whatThisDoes`: What this does / À quoi ça sert / O que isso faz

`<details>`/`<summary>` gives keyboard and screen-reader disclosure with no
script. Controls, `checked`/`value` bindings, the `disabled` rules on
auto-merge and reviewer, and every `setSettings` call stay byte-for-byte
the same.

## Alternatives rejected

- **Wire the project switches as per-project overrides.** That's new
  behaviour with backend work; the owner chose removal.
- **Settings tabs.** A bigger navigation change; the owner chose grouping.
- **Translate every existing hard-coded label now.** Wider than the
  finding; new text uses i18n and old text stays as it is.

## Risks

- Removing `NotificationsSection.tsx` breaks an importer. Search found none
  outside `index.ts`; typecheck proves it.
- A row loses its binding during the move. The tests toggle each control
  and assert the `setSettings` payload key.

## Verification

- O1: test: no "On Task Complete", "On Task Failed", "On Review Needed" or
  "Sound" switch renders; the hint key renders. The existing parity test
  over the three locales keeps passing.
- O2: test: headings `groups.agents` and `groups.pullRequests` render; five
  `details` elements render, all closed; each contains its long text (for
  example "claude.ai/code" inside the Remote Control disclosure).
- O3: test: clicking each switch calls `setSettings` with its original key
  (`useClaudeMd`, `remoteControlByDefault`, `delegateByDefault`, `autoPr`,
  `autoMerge`), and changing the select sets `prReviewer`. `npm run typecheck`,
  `npm run lint` (0 errors), `npm run format:check` and `npm test` pass.
