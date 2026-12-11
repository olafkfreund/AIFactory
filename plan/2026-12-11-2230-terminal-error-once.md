---
status: approved
issue: 2230
spec: spec/2026-12-11-2230-terminal-error-once.md
coders:
  1: agy # owner rule (2026-12-10): Codex and agy implement, Claude manages; Codex has no shell this session
tiers:
  1: "light — one hook and one new test file, under 40 changed lines of code, with a new check"
reviewers:
  - claude (diff) # a provider other than the implementer (agy); no plan review: the only step is light with a check
files:
  - apps/frontend-web/src/components/terminal/usePtyProcess.ts
  - apps/frontend-web/src/components/terminal/usePtyProcess.test.ts
  - plan/2026-12-11-2230-terminal-error-once.md
dependencies: []
---

# Plan: a refused terminal reports its error once

AIFactory, branch `fix/2230-terminal-admin-message` off `dev`. The server message shipped in #2298; this is the remaining UX part, so the PR says `Closes #2230`.

## Decisions carried from the spec

- `apps/frontend-web/src/components/terminal/usePtyProcess.ts`: `const failedRef = useRef(false);` next to the other refs; the create effect's first line becomes `if (isCreatingRef.current || isCreatedRef.current || failedRef.current) return;`; set `failedRef.current = true` in the four failure branches (restore `else`, restore `.catch`, create `else`, create `.catch`) before `onError`; in the `[cwd]` effect, inside `if (currentCwdRef.current !== cwd)`, add `failedRef.current = false;`; add `useEffect(() => { failedRef.current = false; }, [terminalId, projectPath]);` placed before the create effect so it runs first.
- One-line comment on `failedRef`: `// #2230: a refused create must not retry on every render or resize.`
- No change to `Terminal.tsx`, `TerminalGrid.tsx` or the server.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 A refused or failed create is requested once and reported once until cwd, id or project changes | new usePtyProcess.test.ts cases | pre-merge |
| O2 Success, restore and cwd re-create unchanged | new success and cwd cases, plus the existing frontend suite, typecheck and lint | pre-merge |

## Steps

1. Apply the decisions. New `apps/frontend-web/src/components/terminal/usePtyProcess.test.ts` with `renderHook` from `@testing-library/react` (see `src/hooks/__tests__/useVirtualizedTree.test.ts` for the house style), stubbing `window.API.createTerminal` / `restoreTerminalSession` with `vi.fn` and resetting the terminal store (`useTerminalStore`) between tests:
   - resolves `{success: false, error: "needs admin"}`; `rerender` twice with new `cols` and a fresh `onError` each time; after `await waitFor`, `createTerminal` called once, total `onError` calls across renders once;
   - the same with a rejected promise;
   - success: `onCreated` once, `createTerminal` once after rerenders;
   - failure, then rerender with a new `cwd`: `createTerminal` called twice.
   → verify by (from `apps/frontend-web`):
   ```bash
   npx vitest run src/components/terminal/usePtyProcess.test.ts
   npm run typecheck
   npx eslint src/components/terminal/usePtyProcess.ts src/components/terminal/usePtyProcess.test.ts
   npm test
   ```
   Red run: the first case before the hook change fails (`createTerminal` called more than once).
   Deps: none
   Traps:
   - The worktree may have no `node_modules`: run `npm ci` in `apps/frontend-web` first if `npx vitest` is missing.
   - Do not touch `src/components/factory-ui/` (vendored, drift-checked).

## Post-merge

None.

## Tests

The commands under step 1, all green.

## Rollback

Revert the merge commit.

## Deviations

- Step 1: `resetForRecreate` also clears `failedRef`, so a controlled re-create to the same working directory after a failure tries again (Claude diff review r1 F1). Same file; no new test.
- Branch: renamed to `fix/2230-terminal-error-once`, because `fix/2230-terminal-admin-message` is the merged #2298 branch on the remote.

## Evidence

- 1: `npx vitest run src/components/terminal/usePtyProcess.test.ts` → 4 passed (4)
- 1: `npm run typecheck` → exit 0; `npx eslint` on both files → 0 errors (11 pre-existing warnings in usePtyProcess.ts); `npm test` → 434 passed, 6 skipped
- 1 red: `npx vitest run src/components/terminal/usePtyProcess.test.ts` (before the hook change) → 2 failed: createTerminal expected to be called 1 times, but got 2 times
- O1: `npx vitest run src/components/terminal/usePtyProcess.test.ts` → the resolved-error and rejected cases pass
- O2: `npx vitest run src/components/terminal/usePtyProcess.test.ts` → the success and cwd cases pass; `npm test` → green

## Review triage

- claude-diff r1: 3 findings
- claude-diff r1 F1 resetForRecreate does not clear failedRef => fixed (this commit)
- claude-diff r1 F2 a create in flight across a cwd change can set failedRef for the new cwd => rejected: isCreatingRef blocks a create in that window; accepted limit
- claude-diff r1 F3 no restore-failure or id-reset test => rejected: not required by the plan; the restore path shares the guard
