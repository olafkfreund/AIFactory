---
status: approved
issue: 3873
spec: spec/2026-12-05-3873-tasks-poll-settings-put.md
coders:
  1: claude  # independent: no Deps, passes its own vitest file alone; this wave is Fable-only
  2: claude  # independent: no Deps, passes its own vitest file alone; this wave is Fable-only
  3: claude  # Deps 1 and 2 done; this wave is Fable-only
  4: claude  # Deps 1-3 done; this wave is Fable-only
tiers:
  1: "standard — local new async logic in one store function, with a new regression test"
  2: "light — two small edits in one file (about 10 lines), with a new vitest file as its check"
  3: "standard — splits one effect and gates another in App.tsx, with routing regression tests"
  4: "light — runs the existing suite, typecheck, lint and format check; no code"
reviewers:
  - codex    # plan review (team policy)
  - codex    # diff review: a provider other than the implementer, Claude (team policy)
files:
  - apps/frontend-web/src/stores/task-store.ts
  - apps/frontend-web/src/stores/task-store.shell.test.ts
  - apps/frontend-web/src/stores/settings-store.ts
  - apps/frontend-web/src/stores/settings-store.test.ts   # new
  - apps/frontend-web/src/App.tsx
  - apps/frontend-web/src/__tests__/project-routing.test.tsx
  - plan/2026-12-05-3873-tasks-poll-settings-put.md
dependencies: []
---

# Plan: one task-list request and no settings write on a page view

Tracks olafkfreund/Factory#3873 (umbrella; this PR says `Refs olafkfreund/Factory#3873`, never
`Closes`). Repo: olafkfreund/AIFactory, branch `fix/3873-tasks-poll-settings-put`, base
`origin/main` a71383e7. All code paths are under `apps/frontend-web/src/`. Line numbers are from
a71383e7; re-find by the quoted code if they moved.

## Approved decisions

**Problem.** Opening a project page sends about 9 `GET /api/projects/{id}/tasks` in 2 s, and any
page load sends `PUT /api/settings`.

**Task list (steps 1 and 3).**

- `loadTasks(projectId)` coalesces: while a load for the same project is running and still
  current, further calls send nothing, set a `rerun` flag and get the same promise. When the
  running GET settles with `rerun` set, one follow-up GET is sent. A call during the follow-up
  sets the flag again, so another follow-up runs after it. The shared promise resolves when a
  GET settles with the flag clear. So: the current load never has more than one task-list GET
  in flight; N calls before the first answer → 2 requests; a steady stream → back-to-back
  requests; and no caller gets an answer requested before its own call (needed
  by `stores/github/investigation-store.ts:117`, which reloads right after creating a task).
- The running record is cleared in the same synchronous step that ends the loop (not in a
  `.finally()`), so a call arriving right after the last GET starts a new load.
- "Current" means the load's request number equals `latestTasksRequest`. A call for another
  project, `loadFleetTasks` and `clearLoadedTasks` bump that counter as today; the old load's
  answer is dropped, it does not rerun, and a later call for its project starts fresh.
- The bound covers the current load only. A superseded request cannot be cancelled and may
  still be in flight when a new load for the same project starts (alpha → beta → alpha before
  any answer, or alpha → clear → alpha); its answer is dropped as today. `loadFleetTasks` calls
  `getTasks` directly and is not coalesced. Neither is changed by this plan.
- `loadTasks` still never rejects and still calls `useProjectStore.getState().clearSwitchingState()`
  after each GET.
- The App route effect is split: the project task load depends only on `[urlProjectId, inSync]`.
  View changes inside a project and a new `projects` array no longer reload the list.
- `lib/api-adapter.ts` is not changed.

**Settings (steps 2 and 3).**

- Main cause: the store starts with `onboardingCompleted: false`
  (`shared/constants/config.ts:27`) and `isLoading: true`; the App onboarding effect
  (`App.tsx:395-421`) runs before `GET /api/settings` answers, and for a user with CLI and token
  sends `PUT {onboardingCompleted: true}` on every page load.
- The App onboarding effect waits until the settings store's `isLoading` is false. It checks
  both the subscribed value and `useSettingsStore.getState().isLoading`: on a remount with a
  cached, loaded store the `loadSettings` effect (declared above it, so it runs first) has just
  set `isLoading` to true, but this render's subscribed value is still `false`.
- `migrateOnboardingCompleted` treats `null` like `undefined` (the backend returns `null` for an
  unset value).
- `loadSettings()` no longer saves. The migrated value lives in the store only. Writes stay in
  the App effect after the CLI/token check and in the onboarding wizard.

**Rejected:** sharing the promise with no follow-up (stale list after a create); debounce
(timer, slower first paint); dedupe in `api-adapter.ts`; removing the WebSocket refetch; keeping
save-on-load; changing the `onboardingCompleted` default; any backend change.

**Out of scope:** AIF-3/4/6/9/10/11/14 (AIFactory#2198), PF-5, TF-6, X-2, 390px (Factory#3876),
the `e2e-*` sweeper (Factory#3882). Do not fix anything else you see in these files.

## Setup (not a step)

The worktree has no `node_modules`. Run `npm ci` at the repo root once (CI does the same; Node
version from `.nvmrc`). Do not commit anything it changes. Single test file:
`npm -w apps/frontend-web run test -- src/stores/task-store.shell.test.ts`.

## Steps

1. `stores/task-store.ts:476-503` (`let latestTasksRequest` and `loadTasks`): coalesce
   concurrent loads → verify by `npm -w apps/frontend-web run test -- src/stores/task-store.shell.test.ts src/__tests__/project-routing.test.tsx`
   - Write the tests first, in `stores/task-store.shell.test.ts` (add `loadTasks` to the import
     from `./task-store`; reuse the `task()` helper and the `window.API = {...} as unknown as
     typeof window.API` pattern already in the file), and see them fail:
     - **coalesce:** `getTasks` is a `vi.fn` returning a new pending promise per call (keep the
       resolvers in an array). Call `loadTasks('alpha')` 5 times without awaiting. Expect
       `getTasks` called 1 time. Resolve call 1 with `[task('alpha')]`, flush
       (`await Promise.resolve()` a few times or `await vi.waitFor(...)`); expect 2 calls.
       Resolve call 2 with a list whose task has a different title; `await Promise.all` of the 5
       promises; expect exactly 2 calls and the store to hold the second list.
     - **no rerun without a second caller:** one `loadTasks('alpha')`, resolve → 1 call.
     - **caller during the follow-up:** two calls (1 request), resolve it (2 requests), call
       `loadTasks('alpha')` again while request 2 is pending and keep its promise; resolve
       request 2 → a 3rd request is sent and that promise is still pending (track with a
       `settled` flag); resolve request 3 → it settles; exactly 3 calls, store holds list 3.
     - **caller right after the last GET (every timing):** for `k` from 0 to 6: start one
       `loadTasks('alpha')`, resolve its GET, flush `k` microtasks (`await Promise.resolve()`
       `k` times), note `before = getTasks.mock.calls.length`, call `late = loadTasks('alpha')`,
       then resolve every pending GET until `late` settles. Expect
       `getTasks.mock.calls.length > before` for every `k`: no call may return without a request
       made at or after it. (With a `.finally()` clear this fails for some `k`.)
     - **project switch wins:** `loadTasks('alpha')` twice (pending, `rerun` set), then
       `await loadTasks('beta')` (beta resolves at once), then resolve alpha. Expect the store to
       hold beta's tasks and `getTasks` not called a second time for `'alpha'`.
     - **return to alpha:** `loadTasks('alpha')`, `loadTasks('beta')`, `loadTasks('alpha')`
       with all three GETs pending (3 requests: the first alpha one is superseded, this is
       expected). Resolve the first alpha GET with list A1, beta with B, the last alpha GET
       with A2, in that order; await all. Expect the store to hold A2 and `isLoading` false.
     - **fresh after settle:** after a load fully settles, a new `loadTasks('alpha')` sends a
       new request.
   - Then change the code. Shape (adapt names, keep the behaviour):
     ```ts
     let latestTasksRequest = 0;
     // The running load. Calls for the same project join it and ask for one follow-up GET,
     // so calls made during one GET share one follow-up and no caller gets an answer older than its call.
     let runningTasksLoad: { projectId: string; request: number; rerun: boolean; promise: Promise<void> } | null = null;

     export function loadTasks(projectId: string): Promise<void> {
       const running = runningTasksLoad;
       if (running && running.projectId === projectId && running.request === latestTasksRequest) {
         running.rerun = true;
         return running.promise;
       }
       const load = { projectId, request: 0, rerun: false, promise: Promise.resolve() };
       runningTasksLoad = load;
       load.promise = (async () => {
         do {
           load.rerun = false;
           load.request = ++latestTasksRequest;
           await fetchTasks(projectId, load.request);
         } while (load.rerun && load.request === latestTasksRequest);
         // Clear here, in the same synchronous step as the loop exit, not in .finally():
         // a caller arriving after the last GET must start a new load, not join a finished one.
         if (runningTasksLoad === load) runningTasksLoad = null;
       })();
       return load.promise;
     }
     ```
     `fetchTasks(projectId, request)` is today's body of `loadTasks` from `store.setLoading(true)`
     to the end of `finally`, unchanged, with `request` passed in instead of
     `const request = ++latestTasksRequest`. Take `useTaskStore.getState()` inside it.
   - Do not touch `loadFleetTasks` or `clearLoadedTasks`.
   Deps: none
   Traps: `fetchTasks` must never throw (keep its try/catch/finally), or the loop and the shared
   promise reject for every joined caller, and the record is never cleared. `runningTasksLoad = load`
   must be assigned before the async body runs (as in the shape), because the body runs
   synchronously up to its first `await`. Nothing may `await` between the `while` test and the
   line that clears `runningTasksLoad`. The `load.request === latestTasksRequest` check in the `while` is what stops a
   rerun after a project switch; do not drop it. `__tests__/project-routing.test.tsx:443-453`
   ("an old response for project A cannot overwrite project B tasks") must stay green
   unchanged. Module state leaks between tests: each new test must leave no pending load
   (resolve every promise it created and await the result). `eslint` runs with
   `--max-warnings 2039`: add no warnings.

2. `stores/settings-store.ts:301-343`: stop writing on load → verify by
   `npm -w apps/frontend-web run test -- src/stores/settings-store.test.ts`
   - Write the test first: new file `stores/settings-store.test.ts`, first line
     `/** @vitest-environment jsdom */`, same style as `task-store.shell.test.ts`. In
     `beforeEach` reset with `useSettingsStore.setState({ settings: DEFAULT_APP_SETTINGS, isLoading: true })`
     (`DEFAULT_APP_SETTINGS` from `../shared/constants`). Set
     `window.API = { getSettings, saveSettings } as unknown as typeof window.API` with `vi.fn`s.
     Cases, each `await loadSettings()` then assert:
     - GET `{ onboardingCompleted: null, globalClaudeOAuthToken: 'x' }` → `saveSettings` not
       called; store `onboardingCompleted === true`. (Cast the data: the TS type has no `null`.)
     - GET `{ onboardingCompleted: null }` → not called; store `false`.
     - GET `{}` (undefined) with `autoBuildPath: '/x'` → not called; store `true`.
     - GET `{ onboardingCompleted: true }` and `{ onboardingCompleted: false }` → not called;
       store keeps the value.
     - after every case `useSettingsStore.getState().isLoading === false`.
     The `undefined` cases fail before the change (save is called); the `null` cases fail on
     the store value.
   - `:303`: change `if (settings.onboardingCompleted !== undefined)` to
     `if (settings.onboardingCompleted != null)` and update the comment above it to say
     "undefined or null (the server sends null when unset)".
   - `:338-343`: delete the comment `// If migration changed the settings, persist them` and
     the whole `if (...) { await window.API.saveSettings({...}); }` block. Keep
     `store.setSettings(migratedSettings)`.
   Deps: none
   Traps: `!= null` is deliberate (covers both); if eslint `eqeqeq` rejects it, write
   `!== undefined && !== null` instead. Do not change `saveSettings()` (`:355`), the default in
   `shared/constants/config.ts`, or `shared/types/settings.ts`.

3. `App.tsx:109`, `:395-421`, `:430-442`: gate the onboarding effect and split the route effect
   → verify by `npm -w apps/frontend-web run test -- src/__tests__/project-routing.test.tsx src/__tests__/app-shell.test.tsx`
   - Write the tests first in `__tests__/project-routing.test.tsx` (uses `setApi`, `renderAt`,
     `nav`, `act` and the `tasksFor` fixtures already there; `setApi` builds `window.API` as a
     Proxy, so override single methods the way lines 435 and 426 do):
     - **one task request per project page:** replace `getTasks` with a `vi.fn` that returns
       `{ success: true, data: tasksFor[id] ?? [] }`; `renderAt('/p/alpha')`; wait until the
       alpha task is shown (as neighbouring tests do); expect `getTasks` called exactly once,
       with `'id-alpha'`.
     - **no reload on a view change:** then `act(() => { void nav('/p/alpha/insights'); })`
       (or another project view the file already navigates to); wait for the location probe;
       the call count is unchanged. Then `nav('/p/beta')` → one more call, with `'id-beta'`.
     - **no settings write for an onboarded user:** before rendering, reset
       `useSettingsStore.setState({ settings: DEFAULT_APP_SETTINGS, isLoading: true })`, set
       `saveSettings = vi.fn(() => Promise.resolve({ success: true }))`,
       `checkClaudeCodeVersion` → `{ success: true, data: { installed: '1.0.0' } }`,
       `getAuthStatus` → `{ success: true, data: { hasToken: true } }` (`setApi`'s
       `getSettings` already returns `onboardingCompleted: true`). `renderAt('/p/alpha')`, wait
       for the alpha task, flush once more; expect `saveSettings` not called. This fails before
       the change.
     - **set-up user with an unset value is saved once:** same mocks but `getSettings` →
       `{ success: true, data: { onboardingCompleted: null, theme: 'dark' } }`; expect
       `saveSettings` called exactly once with `{ onboardingCompleted: true }`. (No token in the
       settings data, so the migration gives `false` and the CLI/token check runs.)
     - **remount with a cached `false`:** set
       `useSettingsStore.setState({ settings: { ...DEFAULT_APP_SETTINGS, onboardingCompleted: false }, isLoading: false })`;
       `getSettings` returns a promise you resolve by hand; `checkClaudeCodeVersion` and
       `getAuthStatus` are `vi.fn`s returning installed / hasToken. `renderAt('/p/alpha')`, flush;
       expect `checkClaudeCodeVersion` not called yet. Resolve the GET with
       `onboardingCompleted: true`, flush; expect `checkClaudeCodeVersion` and `saveSettings`
       never called.
     - **new user sees the wizard:** first change the wizard mock at `:42` to expose `open`
       and keep the button (the test at `:367` clicks it):
       `OnboardingWizard: (p: { open: boolean; onOpenSettings: () => void }) => <button data-open={String(p.open)} onClick={p.onOpenSettings}>Onboarding settings</button>`.
       Store reset to defaults with `isLoading: true`; `getSettings` is a hand-resolved promise;
       `checkClaudeCodeVersion` / `getAuthStatus` return `{ success: false }` (the Proxy
       default). Render, flush; the button has `data-open="false"`. Resolve the GET with
       `{ onboardingCompleted: null, theme: 'dark' }`; `await waitFor` the button has
       `data-open="true"`; `saveSettings` not called.
   - `:109-110`: add `const settingsLoading = useSettingsStore((state) => state.isLoading);`.
   - `:395-396`: first line of the onboarding effect becomes
     `if (settingsLoading || useSettingsStore.getState().isLoading || settings.onboardingCompleted !== false) return;`
     with a one-line comment: "getState: on a remount loadSettings() above has just set
     isLoading, this render's value is stale". Deps (`:421`) become
     `[settingsLoading, settings.onboardingCompleted]`. Nothing else in the effect changes.
     The `loadSettings` effect (`:391-393`) must stay declared above this one.
   - `:430-442`: replace the one effect by two:
     ```tsx
     // Selection follows the URL; without a project, load the fleet list or clear.
     useEffect(() => {
       setSelectedTaskId(taskIdFromPath(pathname));
       setMissionControlId(null);
       if (urlProjectId) return;
       if ((pathname === '/tasks' || pathname === '/needs-input') && projectsLoaded && !projectError) void loadFleetTasks(projects.map((project) => project.id));
       else clearLoadedTasks();
     }, [urlProjectId, pathname, projectsLoaded, projectError, projects]);

     // Load a project's tasks when the project changes, not on every view change.
     useEffect(() => {
       if (urlProjectId && inSync) void loadTasks(urlProjectId);
     }, [urlProjectId, inSync]);
     ```
   Deps: 1, 2
   Traps: the settings store is module-global and earlier tests leave it loaded with
   `onboardingCompleted: true`; without the reset in the test, the "no settings write" test
   passes before the fix too. If the "one task request" test sees 2 calls, a second caller joined
   the load (rerun): find it (log the stack in the `vi.fn`), and record it under
   `## Deviations` instead of loosening the assertion silently. Do not add `pathname` back to
   the project-load effect. `App.tsx` may be edited by AIFactory#2198 teams in this wave: touch
   only these three places, and rebase rather than merge if `origin/main` moved. The existing
   test "clearing tasks invalidates a pending request on a route change" (`:432-440`) must stay
   green unchanged.

4. Whole-package checks → verify by, from the repo root:
   `npm -w apps/frontend-web run test && npm -w apps/frontend-web run typecheck && npm -w apps/frontend-web run lint && npm -w apps/frontend-web run format:check`
   All four pass. Fill `## Evidence`, open the PR.
   Deps: 1, 2, 3
   Traps: never skip hooks. The PR body says `Refs olafkfreund/Factory#3873`, links
   `intent/`, `spec/` and `plan/` for this slug, and says who did which step. Do not merge.
   `OnboardingWizard.test.tsx` and `AuthChoiceStep.test.tsx` must pass unchanged.

## Post-merge

1. After the next AIFactory release reaches prod (owner or release lead deploys; this plan does
   not): open `/p/<slug>` with the browser network panel. On a quiet page load (no task
   events, no project switch) expect 1 or 2 `GET …/tasks`, not overlapping, none on switching to `/p/<slug>/agent-tools`, and no `PUT /api/settings`. Then tick the
   two findings in the Factory#3873 follow-up comment. Leave #3873 open.

## Tests

- `npm -w apps/frontend-web run test` → all files pass, including the new cases in
  `task-store.shell.test.ts`, `settings-store.test.ts` and `project-routing.test.tsx`.
- `npm -w apps/frontend-web run typecheck`, `run lint`, `run format:check` → exit 0.
- Red before the fix: the coalesce case (5 calls → 5 requests), the `loadSettings` `undefined`
  case (save called), the "no settings write for an onboarded user" and "remount" cases.
- The 9-requests-in-2-s figure is from the owner's prod session and is not reproduced here; the
  tests prove the request paths, the post-merge step proves the count.

## Rollback

Revert the PR's code commit. No data, API, schema or deployment change; a `true` already saved
on the server stays valid.

## Draft review

Codex plan review (`codex exec --sandbox read-only`, reviewer contract), 2 rounds, 2026-12-05.
Review output is advice, not approval. Approved unseen under the owner's rule for this wave.

Round 1: NOT READY, 4 findings, all confirmed and fixed in this plan (and the spec):

1. A caller arriving between the loop exit and the `.finally()` clear joined a finished load
   and got no request. Fixed: the record is cleared in the same synchronous step as the loop
   exit; test "caller right after the last GET (every timing)".
2. "At most 2 requests" was not true for a caller arriving during the follow-up. Fixed: the
   rule is now "one GET in flight for the current load, callers during a GET share one
   follow-up"; test "caller during the follow-up".
3. On a remount with a cached, loaded store the onboarding effect saw a stale `isLoading`.
   Fixed: the guard also reads `useSettingsStore.getState().isLoading`; test "remount with a
   cached `false`".
4. No check that a new user still sees the wizard (the test mock ignored `open`). Fixed: the
   mock exposes `open`; test "new user sees the wizard".

Round 2: NOT READY, findings 1, 3 and 4 confirmed fixed; 1 new finding and 1 wording point,
both confirmed and fixed here without a third round (2-round cap):

5. alpha → beta → alpha (or alpha → clear → alpha) before any answer leaves two alpha GETs in
   flight, and `loadFleetTasks` is not coalesced, so "never more than one GET per project" was
   too strong. Decision: coalescing covers the current load only; superseded requests are not
   cancelled (same as today). Wording aligned in the decisions, the code comment and the
   post-merge check; test "return to alpha" asserts the result, not a request count.
6. The code comment and the post-merge check still said "at most two". Fixed.

Unverified by the reviewer and by the planner: the 9-requests-in-2-s figure from prod, and the
vitest results (no `node_modules` in the read-only worktree). The fix after round 2 was not
re-reviewed.

## Deviations

- Step 1: the loop is `for (;;) { request; await fetchTasks; if (!rerun || superseded) break; rerun = false; }`
  instead of the plan's `do { rerun = false; … } while (rerun && current)`. Same behaviour (the
  flag is reset in the same synchronous step that decides to rerun, before the next GET starts).
  Reason: with the `do/while` shape TypeScript narrows `load.rerun` to `false` across the
  `await`, and eslint `no-unnecessary-condition` added a warning; the plan allows none.
- Step 3, test "remount with a cached `false`": it does not assert that `checkClaudeCodeVersion`
  is never called, because `components/ClaudeCodeStatusBadge.tsx` calls it (and `getAuthStatus`)
  once on every mount. It asserts what only the App setup check does: before the GET answers the
  store still holds `onboardingCompleted: false` and `saveSettings` was not called; after it,
  `saveSettings` was never called. Red before the App change, green after.
- Step 3, tests "one task request per project page" and "no reload on a view change" are one
  test (the second continues from the first's state).
- Step 4: the implementer pushes the branch; the PR is opened by the team's PR step in this
  wave, not by the implementer.
- Step 2 (added after the plan): `loadSettings` shares one GET between concurrent callers
  (`settingsLoad` promise, cleared in `finally`). Reason: `App.tsx` and
  `components/settings/hooks/useSettings.ts` both call it on mount; a second, older answer could
  put back the pre-save onboarding flag and repeat the setup check's `PUT /api/settings`. Test
  "shares one GET between concurrent callers, then loads again" in `settings-store.test.ts`.
  Checks at this commit: the three touched vitest files (58 tests), `typecheck`, `lint` (0 errors,
  2004 warnings, unchanged) and `format:check`, all exit 0.
- Step 3 (after the diff review, findings 1 and 2): `loadSettings` clears the store `error` at
  the start and sets it when the GET answers without `success`/`data`; the App setup check also
  returns when `error` is set, and marks itself stale in the effect cleanup so an older check
  neither saves nor opens the wizard. Consequence: when the settings read fails, the wizard does
  not open until a later read succeeds (before, a failed read could save `true` or open it).
  Tests "does not save or open the wizard when the settings read fails" and "saves once when
  settings reload while the setup check is pending"; both red without the change.

## Evidence

Run 2026-12-05 in the worktree at b2056e09 (steps 1-3 committed), local Node v22.23.0 (`.nvmrc` says 24; CI runs 24), after `npm ci`:

| Command | Exit | Result |
| ------- | ---- | ------ |
| `npm -w apps/frontend-web run test` | 0 | 38 files passed; 360 tests passed, 6 skipped |
| `npm -w apps/frontend-web run typecheck` | 0 | `tsc --noEmit` clean |
| `npm -w apps/frontend-web run lint` | 0 | 0 errors, 2004 warnings (limit 2039); per-file counts for the touched files equal the base |
| `npm -w apps/frontend-web run format:check` | 0 | all matched files formatted |

Red before each change, green after:

- Step 1: coalesce, caller-during-follow-up and project-switch cases failed on the old `loadTasks`.
- Step 2: the two `null` cases failed on the store value, the `undefined` case on `saveSettings` called.
- Step 3: with the old `App.tsx`, 4 of the 5 new routing tests failed (2 task GETs on one page
  view; `saveSettings` called for an onboarded user; setup check on a remount; wizard open before
  the settings answer). "Saved once for a set-up user" passes before and after: it guards the
  write that must stay.

Not checked: the 9-requests-in-2-s figure from prod (post-merge step), and the
`OnboardingWizard`/`AuthChoiceStep` tests are in the 38 passing files, unchanged.

## Review triage

Codex diff review (`codex exec --sandbox read-only`, reviewer contract), 2026-12-05, at 21dcb036.
Advice, not approval.

Round 1: NOT READY, 3 findings.

1. A failed settings GET still triggered the setup check and a PUT. Confirmed (new test red),
   fixed: see Deviations, step 3.
2. A settings reload while the setup check was pending gave two PUTs. Confirmed (new test red),
   fixed: stale flag in the effect cleanup.
3. `intent/` and `spec/` are in the diff but not in the plan's file list. Refuted: the artifact
   workflow requires both files on the task branch.

Checks after the fixes, local Node v22.23.0: `npm -w apps/frontend-web run test` exit 0 (38
files; 363 passed, 6 skipped), `typecheck` exit 0, `lint` exit 0 (0 errors, 2004 warnings),
`format:check` exit 0.

Round 2 (final, 2-round cap), at fee0cb49: NOT READY, finding 1 confirmed fixed, 1 finding.

4. The old setup check could answer after a reload set `isLoading` but before React ran the
   effect cleanup, and save a second time (seen in the reviewer's own harness). Not reproduced
   here: a vitest case that resolves the check in the same tick as the reload start passed with
   and without a fix (React ran the cleanup first), so no test was added. Fixed defensively
   anyway: after its awaits the check also returns when the store says `isLoading`. This fix was
   not re-reviewed.

Checks at the final commit: the three touched vitest files, `typecheck`, `lint` (0 errors, 2004
warnings) and `format:check`, all exit 0. Still open: a PUT that the server receives after a
later GET was answered is outside this change.
