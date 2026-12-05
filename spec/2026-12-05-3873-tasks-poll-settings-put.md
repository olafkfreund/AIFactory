---
status: approved
issue: 3873
intent: intent/2026-12-05-3873-tasks-poll-settings-put.md
---

# Spec: one task-list request and no settings write on a page view

Tracks olafkfreund/Factory#3873. All paths are under `apps/frontend-web/src/`.

## Design

### 1. Task-list burst

Findings in the code (origin/main a71383e7):

- `stores/task-store.ts:482` `loadTasks(projectId)` sends a new `window.API.getTasks` on every
  call. `latestTasksRequest` only drops late answers; it does not stop the requests.
- Callers that can fire together on a project page: `App.tsx:440` (route effect),
  `lib/api-adapter.ts:1074` (a `task:*` WebSocket event for a task not in the store), `:1097`
  (socket reconnect), `:1118` (tab visible again), `pages/ConsoleGridPage.tsx:27`,
  `components/Insights.tsx:214/250`, `components/changelog/hooks/useChangelog.ts:241`,
  `stores/github/investigation-store.ts:117`,
  `components/github-issues/hooks/useGitHubInvestigation.ts:38`.
- `App.tsx:431-442`: the route effect depends on `pathname`, `projects` (array identity),
  `projectsLoaded` and `projectError`, so it calls `loadTasks` again on every view change inside
  a project and every time the project store replaces its array, although only `urlProjectId`
  and `inSync` decide what to load for a project.

Two changes:

**A. Coalesce in `loadTasks`.** Keep one module-level record of the running load: project id,
its `latestTasksRequest` number, its promise and a `rerun` flag.

- A call for the same project while that load is current (its request number is still
  `latestTasksRequest`) sets `rerun` and returns the same promise. It sends nothing.
- When the running GET settles and `rerun` is set and the load is still current, it sends one
  more GET and clears the flag. A call that arrives during that follow-up sets the flag again,
  so another follow-up runs after it. The shared promise resolves when a GET settles with the
  flag clear, so every caller gets an answer that was requested after its own call. This
  matters for `investigation-store.ts:117`, which reloads right after creating a task.
- The record is cleared in the same synchronous step that ends the loop, so a call arriving
  right after the last GET starts a new load instead of joining a finished one.
- A call for another project, `loadFleetTasks` and `clearLoadedTasks` bump
  `latestTasksRequest` as today. The old load then stops being current: its answer is dropped
  (existing guard), it does not rerun, and a later call for its project starts fresh.
- `loadTasks` still never rejects and still calls `clearSwitchingState()` when it finishes.

So the current load never has more than one task-list GET in flight. N calls made before
the first answer send 2 requests instead of N. A steady stream of calls sends requests back to
back, one at a time.

The bound covers the current load only. A request that was superseded (project switch,
`clearLoadedTasks`, `loadFleetTasks`) cannot be cancelled and may still be in flight when a new
load for the same project starts (alpha → beta → alpha before any answer); its answer is
dropped as today. `loadFleetTasks` calls `getTasks` directly and is not coalesced.

**B. Narrow the App effect.** Split `App.tsx:431-442` into two effects:

- Selection and fleet/clear, deps `[urlProjectId, pathname, projectsLoaded, projectError,
  projects]`: resets `selectedTaskId` / `missionControlId`; when there is no `urlProjectId` it
  loads fleet tasks on `/tasks` and `/needs-input`, else clears. Same code as today minus the
  project branch.
- Project load, deps `[urlProjectId, inSync]`: `if (urlProjectId && inSync) void loadTasks(urlProjectId)`.

The task list is then loaded when the project (or its sync state) changes, not on every view
change. Live updates keep arriving over `/ws/events`; reconnect and tab-visible refetches stay.

`lib/api-adapter.ts` is not changed: with A, its refetches join the running load.

### 2. Settings write on a page view

Findings:

- `shared/constants/config.ts:27`: the store starts with `onboardingCompleted: false`, and
  `stores/settings-store.ts:48` starts with `isLoading: true`.
- `App.tsx:395-421`: the onboarding effect runs on mount, before `GET /api/settings` answers.
  It sees the default `false`, checks CLI and token, and for a set-up user sends
  `PUT /api/settings {onboardingCompleted: true}` (`:411`). This happens on **every** page load,
  whatever the server has stored. This is the main cause.
- `stores/settings-store.ts:327-343`: `loadSettings()` migrates and saves when the server value
  is `undefined`. The backend returns `null` for an unset value
  (`apps/web-server/server/routes/settings.py:237`, `response_model=AppSettings` at `:612`), and
  `migrateOnboardingCompleted` (`:303`) only checks `!== undefined`. So `null` is stored as-is,
  the migration never runs, and after loading the App effect no longer fires for an unset
  value. Today's onboarding only works because of the pre-load run above.

Three changes:

- `App.tsx` onboarding effect: return while the settings store is loading, and add the
  subscribed `isLoading` to the deps. The guard also reads `useSettingsStore.getState().isLoading`
  directly: when the app remounts with a cached, already-loaded store, the `loadSettings` effect
  (declared just above, so it runs first) sets `isLoading` to true in the same commit, and the
  subscribed value in this render is still the old `false`. The effect then acts on a freshly
  loaded value only.
- `settings-store.ts` `migrateOnboardingCompleted`: treat `null` like `undefined` (`!= null`
  check), so an unset server value becomes `true` (token or `autoBuildPath` present) or `false`.
- `settings-store.ts` `loadSettings`: delete the save-on-load block (`:338-343`). The migrated
  value stays in the store. Persisting stays where the user state really changes: the App
  effect after the CLI/token check (`App.tsx:411`) and the wizard
  (`components/onboarding/OnboardingWizard.tsx:175/190`).

Resulting behaviour:

| Server value | Signs of an existing user | After load | Write |
| --- | --- | --- | --- |
| `true` | any | nothing | none |
| unset (`null`) | token or `autoBuildPath` | store `true` | none |
| unset or `false` | none, CLI + token found | store `true` | one PUT, then the server has `true` |
| unset or `false` | none, not set up | wizard opens | on wizard finish/skip |

## Alternatives rejected

- **Share the in-flight promise with no follow-up** (N calls, 1 request): smaller, but a caller
  that reloads after creating a task can get a list requested before the task existed.
- **Debounce or throttle `loadTasks`**: adds a timer and delays the first paint; the burst is
  concurrent calls, which coalescing removes without a delay.
- **Dedupe in `api-adapter.ts` `getTasks`**: `loadFleetTasks` and other direct callers would
  share answers too, and the stale-answer guard lives in the store.
- **Stop the WebSocket unknown-task refetch**: it is how tasks created elsewhere appear; with
  coalescing it costs at most one extra request per burst.
- **Keep save-on-load but treat `null` as unset** (one write, then none): still a write on a
  page view, and it would start persisting `false` for new users, which nothing needs.
- **Change the default `onboardingCompleted` to `undefined`**: touches a shared constant and
  every reader of it; waiting for `isLoading` fixes the same race in one place.
- **Backend change to omit `null`**: not needed and outside the three files.

## Risks

- A view that relied on the route effect to refresh the list on each view change now shows the
  list loaded at project entry plus WebSocket updates. Reconnect and tab-visible refetches
  remain. `ConsoleGridPage`, `Insights` and the changelog hook still load explicitly.
- A task that keeps sending `task:*` events but is never in the list keeps the WebSocket
  refetch going. Before: one GET per event, in parallel. Now: one at a time.
- Fast switching alpha → beta → alpha can still leave two alpha GETs in flight (one
  superseded). Same as today, rare, and the stale-answer guard keeps the result right.
- If `GET /api/settings` fails, the store keeps the default `false` after loading; the App
  effect then runs the CLI/token check as it does today. No new behaviour.
- A user with an unset value and a token no longer gets `true` written to the server by
  loading alone; the value is derived on every load instead. Same result for the UI.
- AIFactory#2198 teams may edit `App.tsx` in this wave; the two hunks are small and local.

## Verification

- New vitest cases in `stores/task-store.shell.test.ts`: 5 concurrent `loadTasks('alpha')`
  → `getTasks` called once while pending and twice in total, final tasks from the second answer;
  a call during the follow-up → a third request, and its promise resolves only after that one;
  a call right after a load settles → a new request;
  a `loadTasks('beta')` during a pending alpha load → beta's tasks stay, no alpha rerun;
  alpha → beta → alpha before any answer → the store ends with the newest alpha answer.
- New `stores/settings-store.test.ts`: `loadSettings()` with `onboardingCompleted` `null`,
  `undefined`, `true`, `false` never calls `saveSettings`; `null` + token → store `true`;
  `null` without token → store `false`.
- `__tests__/project-routing.test.tsx`: rendering `/p/alpha` calls `getTasks` once; navigating
  to another view of alpha adds none; an onboarded user's page load calls `saveSettings` zero
  times even with CLI and token present, also on a remount with a cached `false`; a new user
  (unset value, no CLI or token) gets the wizard opened, and only after the GET answered.
- `npm -w apps/frontend-web run test`, `typecheck`, `lint`, `format:check` all pass.
