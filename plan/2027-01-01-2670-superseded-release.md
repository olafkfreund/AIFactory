---
status: approved
issue: 2670
spec: spec/2027-01-01-2670-superseded-release.md
tiers:
  1: "heavy — deployment: decides whether a release pushes images"
  2: "heavy — deployment: which release runs may overlap or wait"
  3: "light — one changelog entry"
reviewers:
  - codex (diff)   # a provider other than the implementer
files:
  - intent/2027-01-01-2670-superseded-release.md
  - spec/2027-01-01-2670-superseded-release.md
  - plan/2027-01-01-2670-superseded-release.md
  - .github/scripts/check-release-tag.sh
  - .github/workflows/release.yml
  - tests/test_release_scripts.py
  - CHANGELOG.md
dependencies: []
---

# Plan: refuse a superseded release before anything is pushed (AIFactory#2670)

Decisions (from the spec):

- The highest-tag comparison runs before the tag lookup, except with
  `--commit-only`. Only plain `x.y.z` versions pass. The order of the workflow
  does not change.
- One concurrency group, `release`.
- A half-made release: stopped before the tag, a rerun releases it while it is
  the newest. Tag but no release page, the same, keeping the tag. Release page
  but no images, a rerun is refused as today: bump the version. After a newer
  tag, every rerun is refused before anything is pushed.
- Runs created before this merge keep the old check.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 an older version is refused before any push | step 1 tests | pre-merge |
| O2 only plain x.y.z is released | step 1 tests | pre-merge |
| O3 one concurrency group | step 2 test | pre-merge |

## Steps

1. `.github/scripts/check-release-tag.sh`: take the script from PFactory#1368
   (version format check; superseded block moved above the tag lookup, guarded
   by `! commit_only`, accepting `highest == tag` and no tags). Tests in
   `tests/test_release_scripts.py`, red first: a free tag older than `v1.2.4`,
   `v1.2.20` or `v1.10.0` fails; newer than every tag passes; non-plain versions
   fail. `test_tag_absent_passes` pushes `v1.2.30` for a 1.2.3 release, which is
   now superseded: use `v1.2.2`.
   → verify by `pytest tests/test_release_scripts.py`
   Deps: none
   Traps: keep the script executable; a failed `git ls-remote` must still fail.
   Skills: none

2. `.github/workflows/release.yml` `concurrency.group`: `release`. Test that the
   group has no expression and `cancel-in-progress` is false.
   → verify by `pytest tests/test_release_scripts.py`
   Deps: 1
   Traps: change nothing else in the workflow.
   Skills: none

3. `CHANGELOG.md` under `## [Unreleased]`: one Fixed line.
   → verify by `git diff CHANGELOG.md`
   Deps: 2
   Traps: none
   Skills: none

## Tests

`pytest tests/test_release_scripts.py tests/test_runner_image_workflows.py` with
`HOME` and `TMPDIR` under `/dev/shm/ft`; `ruff check apps/backend apps/web-server scripts tests` and `ruff format --check tests/test_release_scripts.py`.

## Rollback

Revert the merge commit. Nothing is stored.

## Deviations

`tests/test_runner_image_workflows.py` does not exist in this repository. `tests/docker/test_p0_supply_chain.py` was run only for its workflow check (`-k test_release_workflow_signs_with_cosign` → passed): its other tests build the Docker image.

## Evidence

- 1 red: `pytest tests/test_release_scripts.py` with the new tests before the fix → 9 failed, 27 passed
- 1: `pytest tests/test_release_scripts.py` → 36 passed; the script is byte-equal to PFactory's at d6668627
- 2: `test_one_release_runs_at_a_time_in_the_whole_repository` → passed (in the 36)
- 3: `git diff CHANGELOG.md` → one Fixed entry

## Review triage
