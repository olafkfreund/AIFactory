---
status: approved
issue: 2512
intent: intent/2026-12-25-2512-refused-actions-shown.md
---

# Spec: show the server's refusal for the other portal actions (#2512)

Decided by the manager on the owner's pre-approval of 2026-12-23.

## Design

Same pattern as #2505: read the answer and toast `common:errors.requestRefused`
with `result.error`. The toast sits in the shared store function or hook.
Background callers pass `background = true` to `updateProjectSettings` and
`updateEnvConfig`: a refusal is logged only.

The env auto-save (`useProjectSettings.updateEnvConfig`):

- It sends only the changed fields. `PATCH /env` takes partial updates. One bad
  stored value no longer makes every other save fail.
- On a refusal, a typed or cleared field keeps the new value, including the
  nested Graphiti provider fields, so typing works. A switch (boolean) stays as
  it was.
- A `githubToken` of 1 to 9 characters is not sent. The server refuses it, and
  it is a token still being typed. The explicit Save button still sends it and
  shows the server's reason.

Git provider fields for GitLab and Azure DevOps: a refused settings save puts
back the value in the project store and writes nothing to the env; an accepted
one is then mirrored to the env. The store never holds `gitToken` after a
reload, so the field goes back to empty, as the page showed it.

The GitHub token and repo inputs are env fields. They write the env themselves,
so the settings save does not mirror them: a late mirror would put an older
value over newer typing. On a refusal the typed text stays and the reason is
shown.

Insights message: a refusal sets the error status. If the selected project or
the session changed meanwhile, the status goes idle and only the toast shows the
reason, because the status is shared.

PR review: put the earlier store entry back and toast. If progress has already
arrived, a review is running (409), so the entry stays.

Auto Fix: `startAutoFix` returns the answer and still logs. The button shows the
reason with its Retry state. Polling callers ignore the answer.

Onboarding LLM step: stay on the step and toast. The connection test result
stays.

## Alternatives rejected

- The API client throws or toasts: changes every caller and toasts background
  calls.
- Keep dev's full-config env save: one short stored token blocks every save.
- Never update the field on a refusal: the token field cannot be typed into.

## Risks

- This touches how the token is sent. The server's validation and storage do
  not change. No token is logged: only `result.error`, which names the field.
- A refused text value stays in an env field until reload. The toast says it was
  not saved.
- The settings PATCH has no length check, so it still saves a half-typed token
  on each key, as on `dev`. Out of scope (backend).
- A text field that saves on each key shows a toast per key. The toast list
  holds one.

## Verification

`refused-actions.test.tsx`, full vitest, `tsc`, lint at most 2039 warnings.
