---
status: draft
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

- **O1.** When the server's slugs are present and unique, a browser with old
  reservations and a fresh browser open the same project for a slug that a
  project holds now.
- **O2.** `/p/constructor` opens the project with that slug.
- **O3.** A link with a slug that no project holds now still opens the project
  this browser knew under it.

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23.

`serverOwned(projects)` is true when every project has a slug and all slugs
differ, without regard to case. Then:

- `projectSlugs` returns the server's slugs unchanged. It still records
  slug to id in localStorage, last one wins, for O3.
- `isBareSlugChooser` ignores the stored collision mark. A slug held by two
  projects cannot occur here.
- `findProjectByRef` is unchanged: it looks at the current slugs first and only
  then at the reservations. So the reservations cannot override a current slug.

In every other case (a slug missing, or the same slug in two organisations) the
present behaviour stays.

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
| O1 old and fresh browsers agree | vitest `server-stored slug beats browser history` (removed twin, old collision) | pre-merge |
| O2 `/p/constructor` works | vitest `a slug named constructor` | pre-merge |
| O3 an old link still opens its project | vitest `an old slug nobody holds still opens its project` | pre-merge |

## Steps

1. `apps/frontend-web/src/lib/project-route.ts:26-85`: add the tests to
   `src/lib/__tests__/project-route.test.ts` and see them fail, then make the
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

## Review triage
