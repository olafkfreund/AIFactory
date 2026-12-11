---
status: approved
approved_digest: a9f64307a2546d62
intent_digest: 77067d8c13ca5aa2
issue: 2285
intent: intent/2026-12-03-2285-single-pr-runtime-build.md
---

# Spec: Build the AIFactory PR runtime image once

## Design

Make one workflow own the PR `Dockerfile:runtime` build. Move the existing `docker (P0 acceptance)` job out of `.github/workflows/ci.yml` into a dedicated runtime-image workflow. Preserve its exact check name, GitHub Actions check source, runner, permissions, Python dependency timeout, and branch-specific push coverage. Trigger it for all pull requests, covering the union of the old root-image and P0 PR triggers. Remove the standalone root-runtime job from `.github/workflows/image-build.yml`. Leave the gateway job, its workflow triggers, and its separate cache, startup and CVE checks intact.

In the surviving runtime job, run the existing `.nvmrc` versus Dockerfile Node-major check before building. Build and load the amd64 `runtime` target once using the existing P0 `aifactory:p0-test` tag, daily UTC security refresh input, pinned actions, and `p0-acceptance` layer cache. Run the existing image-existence and interpreter smoke against that tag. The P0 test fixture still receives `AIFACTORY_P0_PREBUILT_IMAGE=1` and uses the same local image for acceptance tests, Trivy and Syft. Keep fail-closed behavior and keep the existing push events that warm the P0 cache. Jobs need no shared image archive or PR image push. Release and deploy remain separate work.

## Alternatives rejected

- Sharing a layer cache between two jobs leaves two build invocations and two local image loads.
- Keeping the consolidated job in `ci.yml` with its existing PR branch filters loses the broad coverage of the standalone root-image check. Expanding all of CI's PR triggers instead would start unrelated jobs on additional branches.
- Applying path filters to the runtime workflow can leave the required check missing. The current workflows explicitly document that failure mode.
- Moving the gateway check into P0 would couple two distinct images and change its independent reporting. Its behavior was specified in #1959.

## Risks

GitHub branch protection keys on the check context and source. On a same-repository dev-target PR, verify that GitHub still recognizes `docker (P0 acceptance)` as the required check after the workflow move. Other PR bases must still receive the runtime smoke, and the existing gateway job must still run on every event it handled before. Keep current cache behavior so a cold run remains bounded by the existing timeout.

## Verification

- Run `actionlint` over the affected workflows. Verify the trigger matrix, the exact required job name, and one `target: runtime` build across the PR workflows. Confirm the gateway job, triggers and scan still match their prior behavior.
- Run a representative dev-target PR. Confirm a single runtime build invocation, then a passing Node alignment check, startup smoke, Docker acceptance, Trivy and Syft. Verify the required check resolves and the gateway check runs independently. Verify a main-target PR reports the runtime job and smoke.
- Record build-step and workflow elapsed time beside runs 46370229731 and 46419033502. Note cache state and distinguish the reduced invocation count from a change in wall-clock latency. Use draft CI or test PRs before merging workflow changes.
