---
status: approved
issue: 2365
tiers:
  1: "standard — major version override of parse5, checked by a before/after site build"
  2: "standard — trial of two more major overrides with the same check"
reviewers:
  - codex (diff) # The manager writes the code, so another provider reviews it.
files:
  - docs/package.json
  - docs/package-lock.json
  - plan/2026-12-22-2365-docs-dependency-alerts.md
dependencies:
  - docs/package.json
  - docs/package-lock.json
---

# Plan: clear the docs site dependency alerts

## Why

`docs/package-lock.json` locks parse5 7.3.0 and http-cache-semantics 4.2.0
(both high), css-what 6.2.2 and uuid 8.3.2 (medium). semver is PR #2359.

## Proposed outcome

- **O1.** The lockfile has no parse5 below 8.1.1 and no http-cache-semantics below 4.3.0.
- **O2.** The site builds and the generated pages are unchanged in content.
- **O3.** css-what and uuid are either fixed with the same proof, or left out with the reason on #2365.

## Design

npm `overrides` in `docs/package.json`, lockfile regenerated with npm 11.19.1
(npm 10 strips the `libc` fields). parse5 8 is ESM-only and its callers are
CommonJS or declare `^7`, so the build comparison is the gate. Rejected:
dismissing the alerts. Risk: a parse5 8 change in raw HTML handling; a Node
below 20.19 cannot `require()` it (CI uses `.nvmrc`).

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 fixed versions locked | `npm ls` and `npm audit` in docs/ | pre-merge |
| O2 site unchanged | `npm ci && npm run build` before and after, compare `build/` | pre-merge |
| O3 css-what and uuid decided | trial build, comment on #2365 | pre-merge |

## Steps

1. docs/package.json `overrides`: add parse5 `^8.1.1` and http-cache-semantics `^4.3.0`; regenerate the lockfile → verify by the build comparison
   Deps: none
   Traps: lockfile must keep `libc` fields; only intended packages and their direct needs change
   Skills: none
2. Same for css-what `^8.1.0` and uuid `^11.1.1`; keep each only if the build is the same and its callers load → otherwise revert it
   Deps: 1
   Traps: uuid is only used by sockjs (dev server), which the build does not run
   Skills: none

## Tests

`npm ci && npm run build` in docs/, comparison of `build/`, `npm audit`, pre-commit.

## Rollback

Revert the commit.

## Deviations

- Codex diff review r1: parse5 8.1.1 under hast-util-raw 9.1.0 throws on
  Markdown such as `<div>Hello world` / blank / `More text.` / blank / `</div>`.
  Added override hast-util-raw `^9.2.2`, which depends on parse5 `^8.1.0`.
  Regression check: that input through remark-parse, remark-rehype, rehype-raw.
- `engines.node` narrowed to `^20.19.0 || >=22.12.0`: the ESM-only packages
  need `require(esm)`.

## Evidence

- 1: `npm ci && npm run build` in docs/, compared with dev → 381 files each, identical after normalising asset hashes and feed dates
- 2: same comparison with css-what and uuid added → identical; 66 selector, parser, svgo and sockjs cases give the same results as on dev
- O1: `npm ls parse5 http-cache-semantics css-what uuid` → 8.1.1, 4.3.0, 8.1.0, 11.1.1; `npm audit` → only semver (PR #2359)
- O2: `npm ci && npm run build` → success before and after, same content
- O3: css-what and uuid kept, see step 2
- 1 red: `remark-parse -> remark-rehype -> rehype-raw` on the input above, hast-util-raw 9.1.0 + parse5 8.1.1 → TypeError reading 'chars'
- 1: same command with hast-util-raw 9.2.2 → parses; `npm run build` → same content as dev

## Review triage

- codex-diff r1: 2 findings
- codex-diff r1 F1 [blocker] parse5 8 breaks rehype-raw on raw HTML across blank lines => fixed (docs/package.json)
- codex-diff r1 F2 engines allows Node versions without require(esm) => fixed (docs/package.json)
- codex-diff r2: 0 findings
