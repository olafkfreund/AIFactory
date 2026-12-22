---
status: approved
issue: 2361
tiers:
  1: "light - one-line version cap, covered by the existing OIDC tests"
  2: "standard - lockfile change to a new major of a transitive package, covered by build, tests and the Trivy lockfile gate"
  3: "standard - one more package in the existing, version-asserted npm override loop, covered by the Trivy image gate"
reviewers:
  - codex (diff) # The manager writes the code, so another provider reviews it.
files:
  - plan/2026-12-22-2361-npm-advisories.md
  - apps/web-server/requirements.txt
  - package.json
  - package-lock.json
  - Dockerfile
  - apps/frontend-web/src/components/ui/MarkdownBody.test.tsx # new
dependencies:
  - apps/web-server/requirements.txt # authlib upper bound
  - package.json # parse5 override
  - package-lock.json # parse5 8.1.1, entities 9
  - Dockerfile # http-cache-semantics 4.3.0 inside npm
---

# Plan: Clear the authlib, parse5 and http-cache-semantics failures on AIFactory dev

## Why

`dev` fails two required checks, so no PR can merge:

- `backend (ruff + pytest)`: authlib 1.10.0 (released 2026-12-21) makes the 9 tests in `test_oidc_id_token_hardening.py` fail with `MismatchingStateError`. The requirement has no upper bound.
- `docker (P0 acceptance)`: Trivy reports two HIGH findings, CVE-2026-133245 (parse5 7.3.0 in the frontend lockfile, fixed in 8.1.1) and CVE-2026-93750 (http-cache-semantics 4.2.0, bundled inside the image's npm, fixed in 4.3.0).

Either fix alone still leaves the other check red, so they ship in one PR.

## Proposed outcome

- **O1.** The OIDC ID-token tests pass in CI with authlib 1.9.x.
- **O2.** The Trivy lockfile and image checks report no fixable HIGH or CRITICAL finding.
- **O3.** The frontend builds and its tests pass, and the image's npm still works.

## Design

- Cap authlib at `<1.10`. Every published advisory is fixed by 1.9.1. Moving to 1.10 needs test changes and a check of real logins, so it is separate work.
- Force parse5 to exactly `8.1.1` with a root `overrides` entry. `hast-util-raw` asks for `^7.0.0`, so this crosses a major version. A trial in a throwaway copy built the frontend and passed the frontend tests.
- Add `http-cache-semantics@4.3.0` to the Dockerfile loop that already replaces npm's bundled brace-expansion and undici.

Rejected: a Trivy ignore entry, because fixed versions exist and the vulnerable code would stay in the image. A newer base npm, because it would replace the reviewed tar compatibility patch.

The pinned Node 24 image, after the Dockerfile's npm 11.19.1 install, holds one copy of http-cache-semantics (4.2.0), at `npm/node_modules/http-cache-semantics`, and npm's `make-fetch-happen` resolves that copy. Checked in the image on 2026-12-22.

Risks: `hast-util-raw` runs on parse5 8 just before sanitizing, and `MarkdownBody` had no test, so step 2 adds one.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 The OIDC ID-token tests pass in CI with authlib 1.9.x | `backend (ruff + pytest)` on the PR head | pre-merge |
| O2 The Trivy lockfile and image checks report no fixable HIGH or CRITICAL finding | `docker (P0 acceptance)` on the PR head | pre-merge |
| O3 The frontend builds and its tests pass, and the image's npm still works | frontend build and tests, and the npm checks in `tests/docker` | pre-merge |

## Steps

1. `apps/web-server/requirements.txt`: `authlib>=1.9.1,<1.10` → verify by `pytest tests/test_oidc_id_token_hardening.py`
   Deps: none
   Traps: already committed on this branch as an exempt one-line change.
   Skills: none
2. `package.json` `overrides`: add `"parse5": "8.1.1"`, then regenerate `package-lock.json` with npm 11.19.1. Add `MarkdownBody.test.tsx`: `<details><summary>` survives, and `<script>`, `onerror` and `javascript:` links are stripped. Run the test on the old lockfile first, so any difference comes from parse5 → verify by `npm ci`, the frontend build, typecheck and tests, and only parse5 8.1.1 in the lockfile
   Deps: none
   Traps: use npm 11.19.1. npm 10 strips the `libc` fields from the lockfile. The lockfile diff may touch only parse5 and entities.
   Skills: none
3. `Dockerfile`, both loops over the replaced packages (install at 165, version assertion at 179), lines 165, 179: add `http-cache-semantics@4.3.0` to the package loop and to its version assertion, and name the CVE in the comment above → verify by building the runtime image and running `pytest tests/docker/ -m docker -v`
   Deps: none
   Traps: keep the version assertion, because the loop does not fail by itself. Do not touch the tar compatibility step.
   Skills: none

## Post-merge

None.

## Tests

- `pytest tests/test_oidc_id_token_hardening.py`: 9 passed
- `npm ci`, then in `apps/frontend-web`: `npm run build`, `npm run typecheck`, `npm test -- --run`: all pass
- `CI=true pytest tests/docker/ -m docker -v`: all pass, and `test_trivy_no_high_critical` and `test_frontend_lockfile_no_high_critical` ran. Without `CI=true` both are skipped. Baseline: both fail in the dev CI run of 2026-12-22 11:57

## Rollback

Revert the PR. No data or configuration changes.

## Deviations

None yet.

## Evidence

- 1: `pytest tests/test_oidc_id_token_hardening.py` with authlib 1.9.12 → 9 passed
- 1 red: `backend (ruff + pytest)` in the dev CI run of 2026-12-22 with authlib 1.10.0 → 9 failed
- 2: `npm ci, typecheck, build, vitest` in the pinned Node 24 image → all exit 0, 434 passed; the lockfile changed only parse5 and entities versions
- 2: `vitest run MarkdownBody.test.tsx` on the old lockfile → 2 passed, so the rendering is the same before and after
- 2 red: `test_frontend_lockfile_no_high_critical` in the CI run of d0d7cf7c → CVE-2026-133245
- 3 red: `test_trivy_no_high_critical` in the same run → CVE-2026-93750

## Review triage

No separate plan review: this is the plan reviewed by Codex for TFactory#1822 and PFactory#1221, with its confirmed findings already folded in. The owner approved it on 2026-12-22 on the same terms, as a one-time exception to the heavy path.
