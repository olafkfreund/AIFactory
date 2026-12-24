---
status: approved
issue: 2436
spec: spec/2026-12-23-2436-foundry-guard-stops-build.md
tiers:
  1: "heavy - security: a guard against vulnerable code in the release image build"
reviewers:
  - agy (plan)  # security change, before approval
  - agy (diff)  # diff review; Claude implements
files:
  - intent/2026-12-23-2436-foundry-guard-stops-build.md
  - spec/2026-12-23-2436-foundry-guard-stops-build.md
  - plan/2026-12-23-2436-foundry-guard-stops-build.md
  - Dockerfile
  - tests/test_base_image_pins.py
  - CHANGELOG.md
dependencies: []
---

# Plan: a leftover foundry-local-sdk stops the image build (#2436)

`Dockerfile` removes `foundry-local-sdk` (HIGH npm CVEs) and checks with
`! find ... | grep .;` under `set -eux`. `set -e` ignores a command that starts
with `!`, so the check never fails.

## Decisions

Decided by the manager on the owner's pre-approval of 2026-12-23:

- The check becomes `left="$(find ...)"; test -z "$left";`. It fails on a
  leftover and on a failed `find`. `if find | grep .` is rejected: it passes
  when `find` fails.
- `docker/base.Dockerfile:95` and `:113` (`! apk info -e`) stay: they end their
  `RUN`, so they do fail it. The workflow uses of `!` are `if` conditions.
- Documentation: the `CHANGELOG.md` entry. No guide or API description covers
  this step.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 A leftover copy fails the step | test case "left over" | pre-merge |
| O2 A failed search fails the step | test case "failed check" | pre-merge |
| O3 A clean result passes | test cases "nothing to remove" and "removed" | pre-merge |

## Steps

1. One commit:
   - `Dockerfile` (near line 382): replace
     `    ! find /home/nonroot/.npm-global -type d -name foundry-local-sdk | grep .; \`
     with
     `    left="$(find /home/nonroot/.npm-global -type d -name foundry-local-sdk)"; test -z "$left"; \`.
   - `tests/test_base_image_pins.py`: add one line to the module docstring and
     append `test_a_foundry_copy_left_behind_stops_the_build`. It takes the
     `RUN` from `_dockerfile_text()`, moves `/home/nonroot` into `tmp_path`,
     and runs it with `sh -c` for five cases: "nothing to remove", "removed",
     "left over" (a fake `rm` that removes nothing), "failed check" (a fake
     `find` that works only with `-exec`), "no npm folder".
   - `CHANGELOG.md`: one line under Unreleased, Fixed.

   Write the test first: on the old line "left over" and "failed check" fail.
   Verify: `pytest tests/test_base_image_pins.py --asyncio-mode=auto` passes.
   Deps: none
   Traps: the test must write only under `tmp_path`; no `shell=True`. Run
   tests with a temporary `HOME`. Do not build an image for this.
   Skills: none

## Post-merge

1. Check that the next image build is green. If this step fails, read the
   trace: other commands in the same `RUN` can fail too. A non-empty `left=`
   line means a copy is left and names it. Open an issue for it.

## Tests

`pytest tests/test_base_image_pins.py tests/test_security_refresh.py
tests/test_deploy_trigger_covers_baked_files.py tests/test_dockerignore_scope.py
--asyncio-mode=auto` passes.

## Rollback

Revert the commit.

## Deviations

None yet.

## Evidence

- 1 red: `pytest tests/test_base_image_pins.py` with the Dockerfile of origin/dev → 2 failed, 16 passed ("left over", "failed check")
- 1: `pytest tests/test_base_image_pins.py` → 18 passed
- 1: `pytest --asyncio-mode=auto` on the four files of `## Tests` → 27 passed
- O1: `pytest tests/test_base_image_pins.py` → 18 passed, case "left over" included
- O2: `pytest tests/test_base_image_pins.py` → 18 passed, case "failed check" included
- O3: `pytest tests/test_base_image_pins.py` → 18 passed, cases "nothing to remove" and "removed" included

## Review triage

- agy-plan r1: 0 findings
- agy-diff r1: 1 finding
- agy-diff r1 F1 low [plan/2026-12-23-2436-foundry-guard-stops-build.md:71-75] vs [plan/2026-12-23-2436-foundry-guard-stops-build.md:85-91]: `## Tests` requires running four test files wi => fixed (9f71aded40)
