---
status: draft
issue: 2505
tiers:
  1: "standard - error handling of five save handlers, with regression tests"
  2: "standard - one adapter return value and the store that reads it, with regression tests"
  3: "light - two changelog entries"
reviewers:
  - agy (plan) # another provider reads the plan against the code
  - agy (diff) # another provider checks the diff against the plan
files:
  - apps/frontend-web/src/components/AgentTools.tsx
  - apps/frontend-web/src/lib/api-adapter.ts
  - apps/frontend-web/src/shared/types/ipc.ts
  - apps/frontend-web/src/stores/changelog-store.ts
  - apps/frontend-web/src/components/changelog/hooks/useChangelog.ts
  - apps/frontend-web/src/shared/i18n/locales/en/settings.json
  - apps/frontend-web/src/shared/i18n/locales/fr/settings.json
  - apps/frontend-web/src/shared/i18n/locales/pt-BR/settings.json
  - apps/frontend-web/src/__tests__/refused-agent-tools.test.tsx
  - apps/frontend-web/src/__tests__/refused-changelog.test.ts
  - CHANGELOG.md
  - plan/2026-12-25-2505-refused-saves-show-error.md
dependencies: []
---

# Plan: a refused save or generate is shown, not hidden

## Why

Both points of the issue are true on dev, reproduced with tests.

The shared cause: the API client (`lib/api-client.ts`, `apiRequest`) never
throws. A refusal (403, 409, 422, network error) comes back as
`{ success: false, error }`. A caller that only has a `catch`, or that drops
the answer, never learns of it.

- `AgentTools.tsx`: all five save handlers update the screen first and revert
  only in `catch`, which never runs. `PATCH /projects/{id}/env` needs the
  admin role.
- `lib/api-adapter.ts` `generateChangelog` drops the answer. The store has set
  `isGenerating`, and only a WebSocket event clears it. Some refusals send none:
  a role refusal (403), "Generation already in progress" (409, the route has
  `@honest_status`) and a network error.

Other refusals do send one. When the service refuses to start (in-pod agents
disabled, runner not found, spawn error), it broadcasts `changelog:error` with
the specific reason and then answers 409 "Failed to start generation". The
screen already shows that reason; the generic answer must not replace it.

## Proposed outcome

- **O1.** A refused save on the MCP servers page shows an error, and the page
  shows the server's settings again.
- **O2.** A refused changelog generation stops the spinner and shows the
  server's reason. A specific reason already shown by `changelog:error` stays.

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23.

- `AgentTools.tsx`: one `saveEnv(patch)` helper used by all five handlers. It
  applies the patch on screen, saves, and on `success: false` shows a
  destructive toast (`settings:mcp.saveFailed`, description = server error) and
  loads `GET /env` again. If that load also fails it restores the previous
  values. It does nothing to the screen if the selected project changed.
- `generateChangelog` in the adapter returns the `IPCResult`. The store clears
  `isGenerating` and the progress and sets its existing `error`, which
  `ConfigurationPanel` already shows. It does nothing if `isGenerating` is
  already false: the `changelog:error` handler got there first. If the answer
  arrives first, the later event overwrites the generic text. The store is
  shared by all projects, so the text is set only if the project that asked is
  still selected (the spinner is cleared either way). `useChangelog` clears that error when a
  result arrives, so "already in progress" does not stay beside a finished
  changelog.
- No server route or permission changes.

Rejected:

- Making `apiRequest` throw: every caller of the adapter reads `success`.
- One shared handler in the adapter for all dropped answers: each screen has
  its own error channel, so it is not small. The other callers are listed below.
- Reverting to the previous values only: with two quick toggles the older
  snapshot can show a value the server refused.

Risks and limits:

- Clicking Generate while a run is already going shows "already in progress"
  and no progress bar. The first run's result still arrives on the page.
- After a refusal, a second save still in flight may not yet be in the reloaded
  settings. It shows on the next load.

Same pattern elsewhere, not changed here (for a follow-up issue):

- A settings save that looks saved: `updateEnvConfig` in
  `project-settings/hooks/useProjectSettings.ts` (`PATCH /env`) only logs a
  refusal and then applies the new values on screen.
- `GitHubIntegration.tsx` calls `updateProjectSettings` for the git fields
  (only debug-logs a failure) and for `mainBranch` (ignores the result).
- Adapter methods that drop the answer: `startAutoFix`, `runPRReview`,
  `runFollowupReview`, `resumeClaudeInTerminal`, `sendInsightsMessage` (the
  Insights page keeps "Processing your message..." after a refusal),
  `saveTerminalBuffer`. `resizeTerminal` and `invokeClaudeInTerminal` have a
  `.catch` that never runs.
- Callers that await and do not read the answer: `updateProjectSettings` in
  `AddProjectModal.tsx`, `saveSettings` in `OpenAICompatSetupStep.tsx`,
  `saveTabState` in `project-store.ts`, `stopInsightsMessage` in
  `insights-store.ts`, `startCLILoginTerminal` in `LLMAccountsSettings.tsx`.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 refused save is shown (context7 toggle and custom server delete; agent add, agent remove and custom save share `saveEnv` and have no test of their own) | `refused-agent-tools.test.tsx` | pre-merge |
| O2 refused generate is shown | `refused-changelog.test.ts` | pre-merge |

## Steps

Paths are under `apps/frontend-web/src/`. Write the two tests first and see
them fail.

1. `components/AgentTools.tsx`: import `toast` from `../hooks/use-toast`. Add
   `saveEnv` before `updateMcpServer` (about line 643):

   ```ts
   const saveEnv = useCallback(async (patch: Partial<ProjectEnvConfig>) => {
     if (!selectedProjectId || !envConfig) return;
     setEnvConfig((prev) => prev ? { ...prev, ...patch } : null);
     const result = await window.API.updateProjectEnv(selectedProjectId, patch);
     if (result.success) return;
     toast({ variant: 'destructive', title: t('settings:mcp.saveFailed'), description: result.error });
     const server = await window.API.getProjectEnv(selectedProjectId);
     if (useProjectStore.getState().selectedProjectId !== selectedProjectId) return;
     setEnvConfig(server.success && server.data ? server.data : envConfig);
   }, [selectedProjectId, envConfig, t]);
   ```

   In `updateMcpServer`, `handleAddMcp`, `handleRemoveMcp`,
   `handleSaveCustomServer` and `handleDeleteCustomServer`, replace the
   optimistic update and the `try`/`catch` with `await saveEnv({...})` and put
   `saveEnv` in the dependency list. Add `settings.json` key `mcp.saveFailed`
   in `en` ("Settings not saved"), `fr` ("Paramètres non enregistrés") and
   `pt-BR` ("Configurações não salvas"), inside the top-level `"mcp"` object
   (there is a second, nested `"mcp"` object).
   Check: `refused-agent-tools.test.tsx`, and `locale-parity.test.ts`.
2. `lib/api-adapter.ts` (about line 873): `generateChangelog` returns the
   `post(...)`. `shared/types/ipc.ts` (line 582): return type
   `Promise<IPCResult>`. `stores/changelog-store.ts` `generateChangelog`: add
   `send(request)` that awaits the answer and returns if `result.success` or if
   `useChangelogStore.getState().isGenerating` is already false. Otherwise it
   calls `setIsGenerating(false)`, `setGenerationProgress(null)` and
   `setError(result.error || 'Generation failed')`, the latter only if
   `useProjectStore.getState().selectedProjectId` still equals the request's
   `projectId`. Use it for all three source
   modes. `components/changelog/hooks/useChangelog.ts`: `setError(null)` in the
   success branch of the complete event.
   Check: `refused-changelog.test.ts`, `npx tsc --noEmit -p .`.
3. `CHANGELOG.md`, `[Unreleased]`, `### Fixed`: one entry each for O1 and O2.
   Check: `git diff CHANGELOG.md`.

## Tests

From `apps/frontend-web`, with `NODE_ENV=test`:

- `npx vitest run src/__tests__/refused-agent-tools.test.tsx src/__tests__/refused-changelog.test.ts`
- `npx vitest run`, `npx tsc --noEmit -p .`, `npm run lint`

The agent-tools reload returns a value that differs from the old and the
clicked state; the delete test makes the reload fail. The changelog test covers
all three source modes, the event-first reason, a project switch, an accepted
request and, by rendering `useChangelog`, the error cleared by a result.

Planner's trial: on the old code 7 of the 9 new tests fail (the event-first and
accepted tests pass there by design). With the fix 9 of 9 pass. Full run: 533
passed, 6 skipped. `tsc` clean. Lint: 0 errors.

The toast store is shared between tests in one file, so the delete test checks
the list, not the toast text.

## Rollback

Revert the merge commit. Frontend only, no stored data.

## Deviations

## Evidence

## Review triage
