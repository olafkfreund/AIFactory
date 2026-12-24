---
status: approved
issue: 2230
intent: intent/2026-12-11-2230-terminal-error-once.md
---

# Spec: a refused terminal reports its error once

## Design

In `usePtyProcess` add `const failedRef = useRef(false);`. The create effect returns early when `failedRef.current` is true. Every failure branch (restore not successful, restore rejected, create not successful, create rejected) sets `failedRef.current = true` before calling `onError`. The working-directory effect resets `failedRef.current = false` when `cwd` changes (a new directory is a new attempt). A changed `terminalId` or `projectPath` mounts a different terminal in practice; to be safe, a small effect on `[terminalId, projectPath]` resets `failedRef` too.

## Alternatives rejected

- Memoise `onError` in `Terminal.tsx`: stops re-renders from retrying but not resizes (`cols`/`rows` are dependencies), and the hook would stay fragile for every caller.
- Disable the button by role: the frontend has no project role today.

## Risks

A transient network error now needs a working-directory change or a new terminal to retry. Acceptable: before this, the retry loop flooded the server and the screen.

## Verification

- O1: vitest `renderHook` test: `window.API.createTerminal` resolves `{success: false, error: "needs admin"}`; rerender with new `cols` and a new `onError`; `createTerminal` was called once and `onError` once. Same for a rejected promise.
- O2: a successful create calls `onCreated` once and no retry; a `cwd` change after a failure tries again once. Existing frontend tests, typecheck and lint pass.
