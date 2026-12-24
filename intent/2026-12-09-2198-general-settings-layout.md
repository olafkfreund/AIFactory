---
status: approved
issue: 2198
author: olafkfreund
---

# Intent: Project → General settings are grouped, short and honest

## Problem

AIFactory's Project → General settings page has two problems from the
browser UI test (#2198, Factory#3873).

- AIF-10: it has four notification switches (task complete, task failed,
  review needed, sound) that are saved but never read. Email notifications
  read only App settings → Notifications
  (`apps/web-server/server/services/notification_service.py:316-342`), and
  no frontend code reads the project values. A hint already admits the
  switches are "saved but not used yet".
- AIF-11: the agent and pull-request toggles (Remote Control, Copilot
  delegation, auto-open PR, auto-merge, pre-merge reviewer) each carry a
  long paragraph, so the page reads as a wall of text.

## Proposed outcome

- **O1.** Project → General no longer shows notification switches. One
  line says that notifications are set in Preferences → Notifications.
- **O2.** The toggles sit in two labelled groups, "Agents" and "Pull
  requests". Each has its label and a one-line description, and the
  existing long explanation sits in a collapsed "What this does" disclosure
  under it.
- **O3.** No setting changes behaviour: every switch and the reviewer
  select still read and write the same setting keys, and the frontend
  typecheck, lint and tests pass.

## Affected users and systems

AIFactory users who open Project → General. Frontend only:
`apps/frontend-web/src/components/project-settings/` and the `settings`
locale files.

## Constraints

- No backend change. Project `settings.notifications` stays in the data
  model, because the backend still fills defaults for it. Only the UI goes.
- New UI text goes through i18n in en, fr and pt-BR.
- Owner decisions (2026-12-09): remove the dead switches; group with short
  labels and "What this does" disclosures.

## Open questions

None.
