---
status: approved
issue: 2439
tiers:
  1: "standard - local logic in one frontend file, with regression tests"
  2: "light - one changelog entry"
reviewers:
  - agy (plan) # another provider reads the plan against the code
  - agy (diff) # another provider checks the diff against the plan
files:
  - apps/frontend-web/src/lib/project-route.ts
  - apps/frontend-web/src/lib/__tests__/project-route.test.ts
  - CHANGELOG.md
  - plan/2026-12-24-2439-server-slug-wins.md
dependencies: []
---

# Plan: a unique server slug wins over the browser's memory

## Why

The server gives every project a slug that is unique in its organisation. The
browser still keeps its own reservations in localStorage and applies them on
top. So the same link can open different projects in two browsers, or none.
`reservations()` also returns a plain object, so the slug `constructor` looks
reserved: `/p/constructor` finds nothing.

## Proposed outcome

- **O1.** When a project's server slug is unique in the list, a browser with old
  reservations and a fresh browser open the same project for a slug that a
  project holds now.
- **O2.** `/p/constructor` opens the project with that slug.
- **O3.** A link with a slug that no project holds now still opens the project
  this browser knew under it.

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23.

A slug counts as the server's when exactly one project has it and that project's
`slug` field is set. This is judged per slug, not for the whole list, so a
collision between two other projects changes nothing for this one. Then:

- `projectSlugs` records the present holder in the reservations, over an older
  entry or a collision mark. The rest of the function then gives that project its
  bare slug, as it does today for a first visit.
- `isBareSlugChooser` ignores the stored collision mark for such a slug.
- `findProjectByRef` is unchanged: it looks at the current slugs first and only
  then at the reservations.

A project without a slug, and a slug held by two projects (two organisations),
keep the present behaviour.

`reservations()` reads into an object without a prototype, as TFactory and
PFactory do.

Rejected: dropping the reservations. An old link would then stop working in the
browser that knows it after a slug changes.

Risk: after a slug moves to another project, an old link opens the new holder on
every device. That is what the address bar says, and what a fresh browser does
today.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 old and fresh browsers agree | vitest `server-stored slug beats browser history` (removed twin, old collision, and both again beside an unrelated collision) | pre-merge |
| O2 `/p/constructor` works | vitest `a project named constructor`, with a server slug and without one | pre-merge |
| O3 an old link still opens its project | vitest `an old slug nobody holds still opens its project` (a guard: it passes before the change too) | pre-merge |

## Steps

1. `apps/frontend-web/src/lib/project-route.ts:26-85`: add the tests to
   `src/lib/__tests__/project-route.test.ts` and see those of O1 and O2 fail, then make the
   change above. Verify by the test command below.
   Deps: none
   Traps: `projectSlugs` runs during render; it must not throw when storage is blocked.
   Skills: none
2. `CHANGELOG.md`, `## [Unreleased]` / `### Fixed`: one entry naming #2439.
   Verify by reading it.
   Deps: 1
   Traps: none
   Skills: none

## Post-merge

None.

## Tests

In `apps/frontend-web` with `NODE_ENV=test`: `npx vitest run src/lib/__tests__/project-route.test.ts`,
the whole `npx vitest run`, `npx tsc --noEmit -p .` and `npx eslint src/lib/project-route.ts`.

## Rollback

Revert the commit. Stored reservations keep their format.

## Deviations

None yet.

## Evidence

- 1 red: `npx vitest run src/lib/__tests__/project-route.test.ts` before the change → 5 failed, 7 passed
- 1: `npx vitest run src/lib/__tests__/project-route.test.ts` → 12 passed
- 1: `npx vitest run` → 479 passed, 6 skipped
- 1: `npx tsc --noEmit -p .` → exit 0, no errors
- 1: `npm run lint` → 0 errors, 2009 warnings (limit 2039)
- 2: CHANGELOG.md
- O1: `npx vitest run src/lib/__tests__/project-route.test.ts` → 12 passed, the four "server-stored slug" cases included
- O2: `npx vitest run src/lib/__tests__/project-route.test.ts` → 12 passed, "opens a project named constructor" included
- O3: `npx vitest run src/lib/__tests__/project-route.test.ts` → 12 passed, "an old slug nobody holds" included

## Review triage

- agy-plan r1: 4 findings
- agy-plan r1 F1 Medium plan/2026-12-24-2439-server-slug-wins.md:36-47: Whole-list `serverOwned(projects)` still lets stored localStorage reservations override a unique server slug whenev => fixed (4b8c043dfe)
- agy-plan r1 F2 Medium plan/2026-12-24-2439-server-slug-wins.md:62-65,69-71: Verification gaps in `Done when` and Step 1: => fixed (4b8c043dfe)
- agy-plan r1 F3 Low plan/2026-12-24-2439-server-slug-wins.md:39-40,49-50: Two implementation traps not noted in Step 1: => fixed (4b8c043dfe)
- agy-plan r1 F4 Low plan/2026-12-24-2439-server-slug-wins.md:39-44: Unlike the existing `used` set (`apps/frontend-web/src/lib/project-route.ts:50,58`), returning server slugs unchanged  => fixed (4b8c043dfe)
- agy-plan r2: 1 finding
- agy-plan r2 F1 Low [apps/frontend-web/src/lib/project-route.ts:28] / [plan/2026-12-24-2439-server-slug-wins.md:51,76]: `reservations()` currently returns `{}` in its `catch` branch (`pr => fixed (1eb1eff036)
- agy-diff r1: 2 findings
- agy-diff r1 F1 The type check was not recorded in the evidence => fixed (plan/2026-12-24-2439-server-slug-wins.md)
- agy-diff r1 F2 The old-link test passes without the change => rejected: it is a planned guard for O3, as the plan says
