---
status: draft
issue: 2284
spec: spec/2026-12-03-2284-openssl-base-images.md
coders:
  1: codex # Manager records the red baseline.
  2: codex # Manager makes the change in the single recipe file.
  3: codex # Manager records the build evidence and review findings.
tiers:
  1: "heavy — baseline evidence for a security-sensitive dependency change"
  2: "heavy — package resolution affects four published base images"
  3: "heavy — smoke checks and review of the package publishing boundary"
reviewers:
  - claude (plan) # Cross-provider review of scope and CI sequencing. The agy guard probe failed.
  - claude (diff) # Fresh read-only review of the recipe and local build evidence.
files:
  - docker/base.Dockerfile
  - plan/2026-12-03-2284-openssl-base-images.md
dependencies:
  - docker/base.Dockerfile
---

# Plan: Require patched OpenSSL in AIFactory base images

Require OpenSSL 4.0.4 or a compatible newer revision in the existing signed Chainguard package installs. Cover the three independent base stages and verify the fourth stage after its inherited packages and Chromium install. Keep the upstream and application digests pinned and use the existing publisher.

## Blocking sequencing decision

The current recipe-only PR still builds and scans the old application image digests. The required P0 check therefore blocks the merge that would trigger publication. The separate gateway job fails on the same OpenSSL version. Resolve the publishing order in the spec before approving this plan.

## Steps

1. Record the failing baseline from [#2276 gateway Trivy](https://github.com/olafkfreund/AIFactory/actions/runs/47108051917/job/144259014500) and the local rebuild of `gateway`. Both packages were `4.0.3-r8` and the required minimum is `4.0.4-r0`. If reproducing locally, use the command below with the unmodified recipe and require the installed-version check to fail before the fix.
2. Update `docker/base.Dockerfile:7,60,100`. Add `openssl-4.0-libcrypto>=4.0.4-r0` and `openssl-4.0-libssl>=4.0.4-r0` to the existing `apk add` invocations for `py-build`, `runtime`, and `gateway`. Note CVE-2026-107494 and CVE-2026-124709 next to the floors. Preserve the existing OpenSSL 3 floors and repository configuration. `build-runtime` gets the floors from `runtime`. Check `git diff --check` and confirm the recipe is the only implementation file changed. Traps: the earlier `apk upgrade` kept the vulnerable packages installed; both libraries need explicit constraints.
3. Build and check all four amd64 stages locally using the tests below. Request the independent recipe review against the approved plan and record the build evidence. Before requesting permission to merge the recipe PR to `dev`, verify the current required checks and the recipe PR results. [The current P0 job](https://github.com/olafkfreund/AIFactory/actions/runs/47108051747/job/144259014946) builds from the application `Dockerfile`, which pins the old base images during this recipe-only change. `docker (P0 acceptance)` is required on `dev`. The separate `Build gateway image` check is also red for the old pins. It is optional under the current branch protection. Resolve this sequencing in the spec before further publication work.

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
      case "$(apk version -t "$version" 4.0.4-r0)" in
        "="|">") ;;
        *) exit 1 ;;
      esac
    done
  '
done
for target in gateway runtime; do
  docker run --rm --network none --entrypoint python "${probe_prefix}-${target}" \
    -c 'import ssl; ssl.create_default_context(); print(ssl.OPENSSL_VERSION)'
done
docker run --rm --network none --entrypoint python "${probe_prefix}-runtime" \
  -c 'from ctypes import CDLL; CDLL("libxml2.so.16"); CDLL("libxslt.so.1"); CDLL("libxmlsec1-openssl.so.1")'
page=$(docker run --rm --network none --user 65532:65532 --entrypoint chromium \
  "${probe_prefix}-build-runtime" --headless --no-sandbox --disable-dev-shm-usage \
  --user-data-dir=/tmp/chromium-probe --dump-dom 'data:text/html,<p>openssl-probe</p>')
printf '%s\n' "$page" | grep -F '<p>openssl-probe</p>'
git diff --check
```

Capture each image ID and installed package version. Check the scope and run `python3 -I /tmp/factory-history-audit.Dt1lPmEG/code/scripts/check_artifact_approvals.py --root . --slug 2026-12-03-2284-openssl-base-images`. Remove only the locally created probe tags after capturing evidence.

## Post-merge

1. A separately authorized green recipe merge triggers [.github/workflows/base-image.yml](../.github/workflows/base-image.yml) on `dev`. Confirm the push-triggered run's head SHA is the recipe merge commit and watch it through completion. Record the four published targets and their AMD64 image digest references. Identify the generated digest-update PR through the publisher run ID and attempt in its branch name.
2. On the digest-update PR, compare the four `Dockerfile` pins to the publisher output and confirm the pinned manifests resolve. Inspect each image by digest and verify both package versions. Watch the existing gateway startup, health and unconfigured-request smoke, runtime smoke and Docker P0 acceptance. Save the gateway and runtime Trivy reports for the verified image digests and check that both OpenSSL advisory IDs are absent from each report, even if other advisories fail the job. A red digest-update PR stays open for owner review with the remaining findings reported.
3. Once the remediation reaches the base of #2287, refresh that PR and run its existing checks again.

## Rollback

Before the recipe merge, revert the local recipe change. After publication, restore the captured previous pins via an owner-reviewed PR if a rollout fails. If the recipe itself needs reverting, treat that merge to `dev` as another publishing action and verify its generated digest PR separately.

## Deviations

None.

## Evidence

- 1 red: `#2276 gateway Trivy job 144259014500 and local baseline gateway rebuild` → both installed OpenSSL 4 packages remained at 4.0.3-r8.

## Review triage

- claude-plan r1: 7 findings
- claude-plan r1 F1 [blocker] Recipe merge requires P0, which still scans the old application digests => spec revision required before plan approval.
- claude-plan r1 F2 Gateway scan and branch-protection status were missing => fixed (step 3)
- claude-plan r1 F3 Digest-update PR needs separate CVE evidence and an explicit stop on red => fixed (post-merge step 2)
- claude-plan r1 F4 Recipe anchors included unrelated FROM instructions => fixed (step 2)
- claude-plan r1 F5 Evidence owners and independent reviewer fallback were unclear => fixed (frontmatter)
- claude-plan r1 F6 Approval check and rollback procedure were underspecified => fixed (Tests and Rollback)
- claude-plan r1 F7 Publisher run must match the recipe merge SHA => fixed (post-merge step 1)
