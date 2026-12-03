---
status: approved
approved_digest: 655a70f443900692
spec_digest: d748737332ec04c2
issue: 2289
spec: spec/2026-12-03-2289-docker-p0-security-integration.md
tiers:
  1: "heavy — four security-sensitive image pins and their publishing recipe"
  2: "heavy — frontend dependency security and lockfile consistency"
  3: "heavy — npm's archive parsers and integrity behavior in both runtime variants"
  4: "heavy — exact-image supply-chain and hosted merge gates"
reviewers:
  - claude (plan) # Check that the plan preserves the approved verification and package integrity.
  - claude (diff) # Independently inspect the imported changes and npm compatibility on the final diff.
files:
  - docker/base.Dockerfile
  - Dockerfile
  - apps/frontend-web/package.json
  - package-lock.json
  - docs/dependencies.md
  - docker/npm-tar-compat.cjs
  - tests/docker/test_p0_supply_chain.py
  - plan/2026-12-03-2289-docker-p0-security-integration.md
dependencies:
  - Dockerfile
  - docker/base.Dockerfile
  - apps/frontend-web/package.json
  - package-lock.json
---

# Plan: Clear the AIFactory Docker P0 security gate

Integrate the verified OpenSSL recipe and four pins, the matched React Router manifest and lockfile, and the npm tar 8.0.2 compatibility fix on one AIFactory branch from `dev`. The Codex manager implements the steps in this worktree and verifies the combined head. The existing security gates define the permitted merge.

## Steps

1. In `docker/base.Dockerfile` and the four external base stages in `Dockerfile`, apply the two-file changes from [#2288 at 0c2b76f6](https://github.com/olafkfreund/AIFactory/pull/2288/commits/0c2b76f6244070a501efe31d1a55e729561f0151). Preserve the signed Chainguard package source, the existing OpenSSL 3 floors, and both `openssl-4.0-*` floors at `4.0.4-r0` in the py-build, runtime and gateway recipes. The base build-runtime inherits runtime. Apply the verified digest pins for py-build, runtime, gateway and build-runtime as one unit with the recipe. Run `python3 scripts/base_image_pins.py check` and compare both files against the source diff before editing npm. Use the earlier vulnerable package version and failed OpenSSL scan linked in #2284 as the red evidence.
   Deps: none.
   Traps: The repository already has the exact compatible candidate images in GHCR. Use those four digests. The merge triggers the existing base publisher.

2. Apply the matched changes to `apps/frontend-web/package.json`, `package-lock.json` and `docs/dependencies.md` from [#2280 at 72bf93b6](https://github.com/olafkfreund/AIFactory/pull/2280/commits/72bf93b6bdeb499fe4d5fac53cd8179b76867c26). Check React Router's `^8.5.1` manifest and 8.5.1 lockfile resolution, and compare the complete three-file change to the reviewed PR diff. From the workspace root run `npm ci`, `npm -w apps/frontend-web run typecheck` and `npm -w apps/frontend-web run test` using the repository's Node major. The red control is the three findings on the unpatched lockfile. Scan the updated lockfile with the command in Tests.
   Deps: none.
   Traps: Apply the lockfile together with its manifest. If the base has changed, preserve unrelated upstream edits and recheck the resulting resolution.

3. In the npm setup near `Dockerfile:149`, use BuildKit to bind-mount the original npm tree from the pinned `node-runtime` stage and the `docker/npm-tar-compat.cjs` helper from the build context. Copy the npm tree and create the npm and npx symlinks in one RUN layer. In that same layer, set `npm_config_cache` to a disposable directory for every npm invocation, install npm 11.19.1 globally, and apply the existing `brace-expansion` 5.0.12 and `undici` 6.29.1 overrides. Use the installed npm 11.19.1 to pack `tar@8.0.2` with lifecycle scripts disabled. Verify its SHA-512 against the [TFactory #1739](https://github.com/olafkfreund/TFactory/pull/1739) pin at merge `fc80b7c9ffa3e8e03daa7aec1b0cbe3ddf7d967b`. Run that merge's compatibility helper on the installed npm tree before replacing its bundled tar, so the helper can check npm 11.19.1, tar 7.5.22 and the exact caller hashes it expects. A mismatch stops the build. Replace the bundled tar only after both integrity checks pass, assert all three override versions, run `npm --version`, then remove the disposable npm cache and temporary archives before the layer commits. The command must fail if any integrity, version, archive, or copy operation fails. Confirm that app build-runtime still copies the resulting `/usr/local` tree from runtime. In `tests/docker/test_p0_supply_chain.py` port the npm archive regression assertions from #1739 as `test_runtime_npm_archives` using the existing `built_image` fixture. Run the built image's CLI as its default nonroot user with network disabled. Cover pack, install and clean install, diff, staged archive reading, local and streamed native header install, and rejection of invalid archives, wrong integrity and header checksums, and missing or unreadable packed files. Use the original bundled tar 7.5.22 and the 19-finding scan as the red control and prove the new archive test passes on the rebuilt runtime.
   Deps: 1.
   Traps: The initial npm copy and global install must leave no separate vulnerable npm tree layer. The tar 8 API is different from tar 7. Preserve the compatibility helper's fail-closed identity and source checks and preserve error propagation in the test. Use ordinary local fixtures and stub only the stage and header network responses.

4. Build and scan the resulting images using Tests. Check the complete image and lockfile JSON and record the exact head, image IDs, base digest mapping, scan counts, and positive and negative npm results. Run `git diff --check`, artifact checks, and fresh read-only diff review against the approved scope. After owner authorizes publication, push the integration branch and open a PR against `dev` with the three artifacts and links to #2288 and #2280. Verify the digest job, gateway smoke and Trivy, runtime smoke, Docker P0, frontend jobs and all other required checks on the exact hosted head. Required checks must be green before requesting merge approval. Treat any new scan finding as a blocker and record it without changing scan policy.
   Deps: 1, 2, 3.
   Traps: Hosted P0 truncates image findings. Retain full local Trivy JSON and verify it examined packages before claiming a pass. Use #2288's failed P0 run for the pre-integration red evidence. Existing PRs stay open pending the integration result.

## Tests

- For each local image use an isolated tag, record the build input and inspect its image ID. Build from the clean integration head with `docker build --platform linux/amd64 --target <runtime-or-gateway> -t <tag> .`. The app stages use digest pins. The base recipe consumes `SECURITY_REFRESH` when it is built separately. Verify gateway health returns 200 and an unconfigured POST returns 503. Verify runtime startup and exercise its health endpoint through the existing Docker acceptance suite.
- Run `python3 -m pytest tests/docker/test_p0_supply_chain.py -m docker -k runtime_npm_archives` in the repo test environment. For the acceptance run, use the just-built linux/amd64 runtime in an isolated Docker environment with tag `aifactory:p0-test` and `AIFACTORY_P0_PREBUILT_IMAGE=1`. Assert the image platform and ID before invoking pytest. The default fixture builds without an explicit platform.
- With Trivy 0.73.0 run `trivy image --severity HIGH,CRITICAL --ignore-unfixed --format json <tag>` for runtime and gateway and `trivy fs --scanners vuln --severity HIGH,CRITICAL --ignore-unfixed --format json package-lock.json`. Preserve each report and require that it contains scanned packages and zero fixable high or critical findings. Compare the OpenSSL, tar and React Router reports to their original findings.
- Run the artifact checker from the Factory hub and check the exact integration and staged diffs with `git diff --check`. Record the independent review findings in Review triage.

## Post-merge

If approved separately and merged, confirm the base publisher's run uses the merged recipe and verify its generated digest PR before any further merge.

## Rollback

Before merge, keep the integration PR open for repair or close it with owner approval. After merge, any rollback needs a reviewed, tested corrective PR that preserves a passing security gate. Record the previous and replacement pins so the owner can apply the appropriate release rollback if runtime behavior regresses.

## Deviations

None yet.

## Evidence

## Review triage

- claude-plan r1: 7 findings
- claude-plan r1 F1 The compatibility helper requires the exact installed npm 11.19.1 source and original tar 7.5.22 => fixed (step 3 orders install, verification, helper, then tar replacement)
- claude-plan r1 F2 The disposable cache must apply to every npm invocation => fixed (step 3 sets npm_config_cache before the first npm call and removes it within the layer)
- claude-plan r1 F3 The plan omitted how the helper enters the build step => fixed (step 3 bind-mounts the helper from the Docker build context)
- claude-plan r1 F4 SECURITY_REFRESH is not consumed by the application Dockerfile => fixed (Tests omit the unused build argument for application builds)
- claude-plan r1 F5 The fixture does not select amd64 => fixed (Tests require the explicit amd64 build and verification of the image platform and ID before fixture reuse)
- claude-plan r1 F6 The reviewer questioned the dependencies field and the choice of Claude for both reviews => rejected: the owner-provided plan template specifies dependencies, and the Codex manager names Claude for independent plan and diff review per the current Team policy
- claude-plan r1 F7 The ported test and Node 24 behavior require a build => fixed (step 3 names the archive test, and Tests require running it on the exact amd64 image)
