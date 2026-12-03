---
status: draft
issue: 2285
spec: spec/2026-12-03-2285-single-pr-runtime-build.md
coders:
  1: codex # Transfer required PR runtime verification without losing its context.
  2: codex # Remove the duplicate build while preserving gateway coverage.
tiers:
  1: "heavy — modifies a required security and acceptance check"
  2: "heavy — affects PR image gates and caching behavior"
  3: "heavy — manager verifies protected check registration and CI evidence"
reviewers:
  - claude (plan) # Verify the trigger matrix and required check context are preserved.
  - claude (diff) # Independently verify the workflow transfer and timing evidence.
files:
  - .github/workflows/ci.yml
  - .github/workflows/image-build.yml
  - .github/workflows/runtime-image.yml
  - plan/2026-12-03-2285-single-pr-runtime-build.md
dependencies: []
---

# Plan: Build the AIFactory PR runtime image once

Move the existing required Docker P0 job into a dedicated runtime workflow and remove the duplicate build. The runtime is built once for PR startup smoke, acceptance, Trivy and Syft. Preserve gateway coverage, branch protection and the separate release/deploy pipelines. No action or package version changes.

## Steps

1. Transfer the complete `docker-acceptance` job from `.github/workflows/ci.yml:924` into new `.github/workflows/runtime-image.yml`. Preserve the job's exact display name `docker (P0 acceptance)`, Github Actions source, runner, job and step timeouts, permissions `contents: read` and `packages: read`, `UV_HTTP_TIMEOUT: "120"`, pinned actions and independent same-ref cancellation. Trigger all pull requests with `pull_request: {}` and pushes to `dev`, `main`, `feat/**` and `release/**`. Keep the P0 build settings, `p0-acceptance` cache, daily UTC `SECURITY_REFRESH`, local `aifactory:p0-test` image and `AIFACTORY_P0_PREBUILT_IMAGE=1`. Port the existing Node-major guard from `image-build.yml:93` before the build and the existing image inspection and Python interpreter smoke from `image-build.yml:151` immediately after it, using the P0 tag. Leave Trivy, Syft, rule enforcement and acceptance intact. Check with `actionlint .github/workflows/{ci,image-build,runtime-image}.yml` and parsed workflow checks in step 3. Traps: a path filter or changing the check name can strand PRs; preserve the failure when either Node declaration is absent; workflow permissions and timeout env are not inherited on moving the job.
2. Remove only the original job from `ci.yml` and the redundant root-runtime job and its now-unused tag from `image-build.yml:61`. Keep the rest of CI, and keep the gateway job under the existing PR and push-to-dev triggers with its original cache, scope, job name, checks and pinned actions. Update workflow comments to match which workflow owns the runtime build. Check the gateway job and trigger definitions by comparing parsed YAML with the base and verify the old parent workflows no longer build `Dockerfile:runtime` in ordinary PR runs. Traps: the gateway deliberately builds its own different target and tests both healthy ready and misconfigured request behavior. Do not alter action versions or use release/deploy assets in the PR build.
3. The manager runs actionlint, a saved parsed assertions command and `git diff --check`. Prove the assertion sees two runtime builds on the baseline and one on the branch, with no gateway changes. On a representative dev-target PR, record actual workflow/jobs and verify Node alignment, startup smoke, acceptance, security scans, the exact required GitHub check on the PR, and the independent gateway check. On a main-target PR verify the runtime job and smoke are reported as well. Record comparable warm/cold build counts and elapsed step time alongside audit runs 46370229731 and 46419033502. If branch protection or push permissions block a representative test, stop at that publication or merge gate and report the missing evidence. Do not merge an unverified check move. Obtain the independent diff review before requesting publication.

## Tests

Run `actionlint .github/workflows/{ci,image-build,runtime-image}.yml`, `git diff --check`, and the artifact approval check for this slug. Assert the exact event matrix, one ordinary PR runtime build, preserved P0 check context, and an unchanged gateway job. Validate real runs for both dev and main targets and record baseline comparisons. Existing Docker tests must execute in normal Actions before merge.

## Rollback

Revert the workflow change as one unit, then confirm the original required check reports again. If the new workflow is still in flight, confirm its result and avoid treating the old and new status with the same name as independent approvals. No settings or credentials need changing.

## Deviations

None.

## Evidence

- 3 red: `audit source and Actions runs 46370229731 and 46419033502` → two separate runtime builds and a measured 24-minute standalone build or 32-minute cold P0 build.

## Review triage

Pending.
