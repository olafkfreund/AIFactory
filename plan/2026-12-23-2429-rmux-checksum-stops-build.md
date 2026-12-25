---
status: approved
issue: 2429
spec: spec/2026-12-23-2429-rmux-checksum-stops-build.md
tiers:
  1: "heavy - security: a checksum check in a release image build"
reviewers:
  - agy (plan)  # security change, before approval
  - agy (diff)  # diff review; Claude implements
files:
  - intent/2026-12-23-2429-rmux-checksum-stops-build.md
  - spec/2026-12-23-2429-rmux-checksum-stops-build.md
  - plan/2026-12-23-2429-rmux-checksum-stops-build.md
  - Dockerfile
  - tests/test_base_image_pins.py
  - CHANGELOG.md
dependencies: []
---

# Plan: a wrong rmux checksum stops the image build (#2429)

After #2428. That branch (`fix/2428-download-retry`) changes the `curl` line of
the same block and extends the same test file. Start from `dev` once it is
merged, or stack on it.

## Decisions

Decided by the manager on the owner's pre-approval of 2026-12-23:

- The rmux `RUN` starts with `set -eu;`. Nothing else in it changes.
- No unset variable: the three `ARG`s have defaults; `arch`, `target` and `sha`
  are assigned before use.
- `find -exec install` returns 0 when nothing matched or `install` failed.
  `rmux -V` at the end catches both, so no extra check.
- No other `RUN` changes. `Dockerfile` lines 88, 187, 196 and 577 join with `;`
  and have no `set -e`; none hides a download, checksum or install that
  `set -e` would reveal (the last is covered by its `test -L` checks).
  `docker/base.Dockerfile` has none.
- Seen, not changed: the `! find | grep .` line near `Dockerfile:380` never
  fails under `set -e`. It needs its own issue.
- Documentation: the `CHANGELOG.md` entry. No guide or API description covers
  this step. TFactory and PFactory get their own change later.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 A wrong checksum stops the step before the archive is unpacked | test case "wrong checksum" | pre-merge |
| O2 A failed download stops the step before the archive is unpacked | test case "failed download" | pre-merge |
| O3 An archive with no rmux binary fails the step | test case "no binary" | pre-merge |
| O4 A right archive installs rmux, and WITH_RMUX=false does nothing | the two "good" test cases | pre-merge |
| O5 A failed unpack fails the step and installs nothing | test case "failed unpack" | pre-merge |

## Steps

1. One commit:
   - `Dockerfile:230`: `RUN if [ "$WITH_RMUX" = "true" ]; then \` becomes
     `RUN set -eu; \` and `    if [ "$WITH_RMUX" = "true" ]; then \`.
   - `tests/test_base_image_pins.py`: add `_dockerfile_text()` (comment lines
     dropped, continuations joined) and use it in `_download_commands()`. Add
     `test_the_rmux_step_stops_at_the_first_failure`: it takes the block's text,
     moves `/usr/local/bin` and `/tmp/rmux` into `tmp_path` (and asserts they
     are gone), puts fake `curl`, `uname` and a logging `tar` on `PATH`, and
     runs `["sh", "-c", script]` for the six cases.
   - `CHANGELOG.md`: one line under Unreleased, Fixed.

   Write the test first: on the old block "wrong checksum", "failed download"
   and "failed unpack" fail.
   Verify: `pytest tests/test_base_image_pins.py --asyncio-mode=auto` passes.
   Deps: none
   Traps: the test must write only under `tmp_path`; no `shell=True`
   (`python3 security-lint/security_lint.py .`).
   Skills: none

## Post-merge

1. At the next release, check that the `-rmux` image build step is green. If
   it fails, the tag, the GitHub release and the default image are already
   published, and the later images, signing and SBOMs are skipped. A plain
   rerun stops at the tag check: fix the cause and release the next version.

## Tests

- `pytest tests/test_base_image_pins.py tests/test_security_refresh.py tests/test_dockerignore_scope.py tests/test_deploy_trigger_covers_baked_files.py --asyncio-mode=auto`
- `python3 security-lint/security_lint.py .`
- `ruff check tests/test_base_image_pins.py`
- `ruff format --check tests/test_base_image_pins.py`

No docker build and no internet.

## Rollback

Revert the commit. Nothing is stored.

## Deviations

## Evidence

- 1 red: `pytest tests/test_base_image_pins.py` with the old Dockerfile → 3 failed, 10 passed
- 1: `pytest tests/test_base_image_pins.py tests/test_security_refresh.py tests/test_dockerignore_scope.py tests/test_deploy_trigger_covers_baked_files.py` → 22 passed
- 1: `ruff check tests; ruff format --check tests; python3 security-lint/security_lint.py .` → clean
- O1: `pytest tests/test_base_image_pins.py -k "wrong checksum"` → passed, failed before the fix
- O2: `pytest tests/test_base_image_pins.py -k "failed download"` → passed, failed before the fix
- O3: `pytest tests/test_base_image_pins.py -k rmux_step` → the case without a binary passed, before the fix too
- O4: `pytest tests/test_base_image_pins.py -k rmux_step` → both good cases passed, before the fix too
- O5: `pytest tests/test_base_image_pins.py -k "failed unpack"` → passed, failed before the fix

## Review triage

- agy-plan r1: 0 findings
- agy-diff r1: 0 findings
