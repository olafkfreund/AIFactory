---
status: draft
issue: 2284
spec: spec/2026-12-03-2284-openssl-base-images.md
coders:
  2: codex # Manager makes the change in the single recipe file.
tiers:
  1: "heavy — baseline evidence for a security-sensitive dependency change"
  2: "heavy — package resolution affects four published base images"
  3: "heavy — smoke checks and review of the package publishing boundary"
reviewers:
  - claude (plan) # Cross-provider review of scope, verification, and the required CI gate.
  - claude (diff) # Fresh read-only review of the recipe and local build evidence.
files:
  - docker/base.Dockerfile
  - plan/2026-12-03-2284-openssl-base-images.md
dependencies:
  - docker/base.Dockerfile
---

# Plan: Require patched OpenSSL in AIFactory base images

Require OpenSSL 4.0.4 or a compatible newer revision in the existing signed Chainguard package installs. Cover the three independent base stages and verify the fourth stage after its inherited packages and Chromium install. Keep the upstream and application digests pinned and use the existing publisher.

## Steps

1. Record the failing baseline from [#2276 gateway Trivy](https://github.com/olafkfreund/AIFactory/actions/runs/47108051917/job/144259014500) and the local rebuild of `gateway`. Both packages were `4.0.3-r8` and the required minimum is `4.0.4-r0`. If reproducing locally, use the command below with the unmodified recipe and require the installed-version check to fail before the fix.
2. Update `docker/base.Dockerfile:2,10,60,91,94,100`. Add `openssl-4.0-libcrypto>=4.0.4-r0` and `openssl-4.0-libssl>=4.0.4-r0` to the existing `apk add` invocations for `py-build`, `runtime`, and `gateway`. Note CVE-2026-107494 and CVE-2026-124709 next to the floors. Preserve the existing OpenSSL 3 floors and repository configuration. `build-runtime` gets the floors from `runtime`. Check `git diff --check` and confirm the recipe is the only implementation file changed. Traps: the earlier `apk upgrade` kept the vulnerable packages installed; both libraries need explicit constraints.
3. Build and check all four amd64 stages locally using the tests below. Request the independent recipe review against the approved plan and record the build evidence. Before requesting permission to merge the recipe PR to `dev`, verify the current required checks and the applicant PR results. [The current P0 job](https://github.com/olafkfreund/AIFactory/actions/runs/47108051747/job/144259014946) builds from the application `Dockerfile`, which pins the old base images during this recipe-only change. `docker (P0 acceptance)` is currently required on `dev`. If it stays red for the old pins or other findings, stop at the merge gate and bring the sequencing problem back for a spec revision. The local recipe build can be reviewed while that decision is pending.

## Tests

From the repository root, use a disposable local tag prefix. Each build uses the same platform and refresh argument as the publisher.

```sh
set -eu
probe_prefix="aifactory-2284-local:probe-$$"
for target in py-build runtime build-runtime gateway; do
  tag="${probe_prefix}-${target}"
  docker build --platform linux/amd64 -f docker/base.Dockerfile \
    --target "$target" --build-arg "SECURITY_REFRESH=$(date -u +%F)" \
    -t "$tag" .
  docker run --rm --network none --entrypoint sh "$tag" -ec '
    for package in openssl-4.0-libcrypto openssl-4.0-libssl; do
      version=$(awk -v name="$package" '"'"'
        /^P:/ { package_name = substr($0, 3) }
        /^V:/ && package_name == name { print substr($0, 3); exit }
      '"'"' /lib/apk/db/installed)
      test -n "$version"
      printf "%s %s\n" "$package" "$version"
      test "$(apk version -t "$version" 4.0.4-r0)" != "<"
    done
  '
done
for target in gateway runtime; do
  docker run --rm --network none --entrypoint python "${probe_prefix}-${target}" \
    -c 'import ssl; ssl.create_default_context(); print(ssl.OPENSSL_VERSION)'
done
docker run --rm --network none --entrypoint python "${probe_prefix}-runtime" \
  -c 'from ctypes import CDLL; CDLL("libxml2.so.16"); CDLL("libxslt.so.1"); CDLL("libxmlsec1-openssl.so.1")'
docker run --rm --network none --entrypoint chromium "${probe_prefix}-build-runtime" --version
git diff --check
```

Capture each image ID and installed package version. Check the scope and run the artifact approval checker from the Factory hub. Remove only the locally created probe tags after capturing evidence.

## Post-merge

1. A separately authorized green recipe merge triggers [.github/workflows/base-image.yml](../.github/workflows/base-image.yml) on `dev`. Watch that exact push-triggered run through completion. Record the four published targets and their AMD64 image digest references. Identify the generated digest-update PR through the publisher run ID and attempt in its branch name.
2. On the digest-update PR, compare the four `Dockerfile` pins to the publisher output and confirm the pinned manifests resolve. Inspect each image by digest and verify both package versions. Watch the existing gateway startup, health and unconfigured-request smoke, runtime smoke and Docker P0 acceptance. Confirm both OpenSSL advisory IDs are absent from the gateway and runtime scans. Keep npm and frontend failures visible and preserve the separate owner-approved digest merge gate.
3. Once the remediation reaches the base of #2287, refresh that PR and run its existing checks again.

## Rollback

Before the recipe merge, revert the local recipe change. After publication, use the existing digest-pin rollback procedure and the captured previous pins if a rollout fails. If the recipe itself needs reverting, treat that merge to `dev` as another publishing action and verify its generated digest PR separately.

## Deviations

None.

## Evidence

- 1 red: `#2276 gateway Trivy job 144259014500 and local baseline gateway rebuild` → both installed OpenSSL 4 packages remained at 4.0.3-r8.

## Review triage

Pending.
