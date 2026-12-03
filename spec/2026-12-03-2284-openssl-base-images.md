---
status: approved
approved_digest: 097c7ff2d045cdda
intent_digest: e2b088083db945ab
issue: 2284
intent: intent/2026-12-03-2284-openssl-base-images.md
---

# Spec: Require patched OpenSSL in AIFactory base images

## Design

Use the existing package installs in [docker/base.Dockerfile](../docker/base.Dockerfile) to require both `openssl-4.0-libcrypto>=4.0.4-r0` and `openssl-4.0-libssl>=4.0.4-r0` from the existing signed Chainguard repository. Set the floor in `py-build`, `runtime`, and `gateway`, which start independently from the upstream Python image. The `build-runtime` stage inherits the constraint from `runtime`. Verify it after the Chromium install too. Preserve the OpenSSL 3 package constraints and record both advisory IDs beside the floors.

Build and verify all four amd64 targets locally from the reviewed recipe commit. With separate owner authorization, publish candidate tags to the existing `ghcr.io/olafkfreund/aifactory-base` package from an owner-controlled builder with existing write access. Use the same Buildx platform and provenance settings as [.github/workflows/base-image.yml](../.github/workflows/base-image.yml). Give each candidate a unique tag and record its recipe commit, security refresh value, and registry digest from the Buildx metadata. Pull and verify the exact published digests because the local test builds and the publishing builds can resolve at different times.

Pin the four candidate digests in [Dockerfile](../Dockerfile) in the same PR as the recipe change. Run the existing digest liveness, gateway smoke and Trivy, runtime smoke, and Docker P0 checks on that PR. Both OpenSSL advisories must clear. The npm and frontend findings remain subject to the same gates. If the separate dependency PRs are blocked on each other's fixes, seek approval for an integration PR that combines the separately reviewed changes and runs all required checks on the combined head.

A separately authorized merge to `dev` triggers the existing publisher. Compare that run's images against the verified candidates. If it opens a generated digest-update PR, review the four new digests and require the relevant checks on that PR before a separate merge decision.

## Alternatives rejected

- Merge the recipe before publishing its first usable digests. The required P0 check builds the application against the old digests, so the same OpenSSL findings block that merge.
- Rerun the existing publisher without a recipe change. The local gateway rebuild and #2276 both still installed `4.0.3-r8`.
- Add a second publishing workflow. The owner-controlled builder can produce the candidate images with the existing Buildx and GHCR configuration.
- Change only the gateway or pin an exact OpenSSL version. The runtime also reports the advisories, and the established APK-floor pattern allows later compatible package revisions.
- Change scan policy. The existing signed repository provides the fixed packages, and the gates can verify their use on the actual PR.

## Risks

The APK resolver moves related libraries together. A constraint conflict can break Python SSL, XML libraries, or Chromium. Verify all four targets after their final layers.

Registry access is required before the PR can use candidate digests. Use the existing package and access configuration. If authorization or a verified digest is unavailable, stop before changing the application pins. Capture the old pins before changing them so a later rollback can restore them through the existing PR process.

## Verification

1. Record the failing gateway baseline with both packages at `4.0.3-r8`.
2. Build the four amd64 targets locally. Confirm both packages are at `4.0.4-r0` or newer, Python loads SSL in gateway and runtime, the XML libraries load in runtime, and Chromium starts in `build-runtime`.
3. After candidate publication is authorized, record the four registry digests and verify the same package versions and smoke checks on the actual candidates. Confirm the four PR pins resolve to those digests.
4. Run the existing application gateway and runtime gates on the PR head. Save the Trivy results and confirm CVE-2026-107494 and CVE-2026-124709 are absent. Record other blocking findings and require all required checks to pass before requesting merge.
5. After a separately authorized merge, verify the automatic publisher run corresponds to the merge SHA. If it creates a digest-update PR, verify the new pins and checks before its merge. Refresh and recheck #2287 when its base includes the relevant remediation.
