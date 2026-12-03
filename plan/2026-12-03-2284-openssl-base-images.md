---
status: approved
approved_digest: fa7bd447e1109453
spec_digest: 097c7ff2d045cdda
issue: 2284
spec: spec/2026-12-03-2284-openssl-base-images.md
coders:
  1: codex # Manager records the red control.
  2: codex # Worker changes the base recipe under the approved plan.
  3: codex # Manager verifies the recipe and handles the authorized registry operation.
  4: codex # Worker updates the four application pins from verified registry evidence.
  5: codex # Manager records review and CI evidence.
tiers:
  1: "heavy — document the vulnerable package versions before changing the recipe"
  2: "heavy — package resolution affects four published base images"
  3: "heavy — publishes security-sensitive images by digest"
  4: "heavy — application images consume the candidate digests"
  5: "heavy — verify required supply-chain checks on the exact PR head"
reviewers:
  - claude (plan) # Cross-provider review of candidate publishing and CI sequencing. The agy guard probe failed.
  - claude (diff) # Fresh read-only review of the recipe, pin changes, and evidence.
files:
  - docker/base.Dockerfile
  - Dockerfile
  - plan/2026-12-03-2284-openssl-base-images.md
dependencies:
  - docker/base.Dockerfile
  - Dockerfile
---

# Plan: Verify patched AIFactory bases before merging

Require OpenSSL 4.0.4 or a compatible newer revision in the existing signed Chainguard package installs. Build and test all four amd64 targets locally. Publish candidates from the verified recipe only after the owner authorizes that operation. Pin the four verified digests alongside the recipe change so the PR scans the candidate images under the current gates.

## Steps

1. Record the red baseline from [#2276 gateway Trivy](https://github.com/olafkfreund/AIFactory/actions/runs/47108051917/job/144259014500) and the local gateway rebuild. Both packages were installed at `4.0.3-r8`. If reproducing, run the gateway portion of Tests on the original recipe and record the version check rejecting the baseline.
2. In `docker/base.Dockerfile:7,60,100`, add the minimum versions `openssl-4.0-libcrypto>=4.0.4-r0` and `openssl-4.0-libssl>=4.0.4-r0` to the existing `apk add` lists for `py-build`, `runtime`, and `gateway`. Comment the two advisory IDs, CVE-2026-107494 and CVE-2026-124709. Preserve the OpenSSL 3 floors and signed Chainguard repository. Verify `git diff --check`. Trap: `build-runtime` inherits `runtime` and the final Chromium layer must preserve both constraints.
3. Run Tests on all four targets. The manager captures the results, reviews the recipe diff and commits the verified recipe. Obtain separate owner authorization for candidate GHCR publication before running Candidate publication. Pull each published candidate by digest on amd64 and repeat the package and base smoke checks against those exact references. Record the recipe SHA, refresh value, target, candidate tag, index or manifest digest, and amd64 resolution. A failed publish or verification stops pin updates until all four candidates are verified.
4. In `Dockerfile:82,139,470,500`, update only the `FROM` image references for `py-build`, `runtime`, `gateway`, and `build-runtime`. Use the corresponding verified candidate tag and immutable digest from step 3. Record the original pins for rollback. Verify the changed references with `python3 scripts/base_image_pins.py check` and check their digests against the step 3 metadata. The base recipe and all four application pins must be present on the same PR head.
5. Run `git diff --check`, the artifact approval checker, and the fresh independent diff review. Obtain permission for branch publication and the PR under the normal repo workflow. Verify `every pinned base-image digest still resolves`, gateway startup/health/unconfigured-POST smoke and Trivy, runtime image smoke and `docker (P0 acceptance)` on the exact PR head. Save Trivy evidence for both application targets and check that both OpenSSL advisory IDs are absent. If CI gives only a truncated findings list, collect complete Trivy JSON using the same scanner version and filters on images built from the exact PR head and pins. Record their image IDs and leave CI as the required gate. Require all required checks to pass before seeking merge approval, which triggers the existing publisher. If npm and frontend PRs block each other, bring the separate reviewed changes and remaining scan results to the owner for an integration decision.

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

Capture each image ID and installed package version. For step 3, replace the local tag assignments with the four verified candidate references and rerun the check containers without rebuilding. Check the scope and run the canonical checker from the Factory hub:

```sh
checker_dir=$(mktemp -d)
git -C /mnt/code/Source-home/GitHub/Factory archive origin/main \
  scripts/check_artifact_approvals.py scripts/selftest_report.py | tar -x -C "$checker_dir"
python3 -I "$checker_dir/scripts/check_artifact_approvals.py" --root . \
  --slug 2026-12-03-2284-openssl-base-images
``` Remove only the locally created probe tags after capturing evidence.

## Candidate publication

Run after the owner authorizes publication, from the clean, verified recipe commit, using the existing GHCR account and package access. Preserve the metadata in a private local evidence directory. Each candidate is identified by digest even though the unique tag also describes the build. Use and record a native amd64 Buildx builder with provenance support, such as a `docker-container` builder or a `docker` builder backed by the containerd image store. Check its driver and amd64 support with `docker buildx inspect --bootstrap` before publishing.

```sh
set -eu
test -z "$(git status --porcelain)"
recipe_sha=$(git rev-parse HEAD)
refresh=$(date -u +%F)
candidate_dir=$(mktemp -d)
stamp="$(date -u +%Y%m%dT%H%M%SZ)-$(git rev-parse --short HEAD)-$(basename "$candidate_dir" | sed 's/.*\.//' | tr '[:upper:]' '[:lower:]')"
image=ghcr.io/olafkfreund/aifactory-base
printf 'recipe=%s\nrefresh=%s\n' "$recipe_sha" "$refresh" | tee "$candidate_dir/source.txt"
for target in py-build runtime build-runtime gateway; do
  tag="$image:$target-candidate-$stamp"
  docker buildx build --platform linux/amd64 --push --provenance=mode=min \
    -f docker/base.Dockerfile --target "$target" \
    --build-arg "SECURITY_REFRESH=$refresh" \
    --metadata-file "$candidate_dir/$target.json" -t "$tag" .
  digest=$(jq -er '."containerimage.digest" | select(test("^sha256:[0-9a-f]{64}$"))' "$candidate_dir/$target.json")
  ref="$tag@$digest"
  docker buildx imagetools inspect "$ref"
  docker pull --platform linux/amd64 "$ref"
  test "$(docker image inspect --format '{{.Os}}/{{.Architecture}}' "$ref")" = linux/amd64
  printf '%s %s\n' "$target" "$ref" | tee -a "$candidate_dir/candidates.txt"
done
printf 'candidate evidence: %s\n' "$candidate_dir"
```

Use the exact references from the candidate list when rerunning Tests. Confirm the hosted digest liveness, gateway, and P0 jobs pull the candidates using their existing GHCR logins. A successful pull under the publisher's account alone does not establish hosted access. Use the existing package visibility and credentials. A newer candidate after any recipe change needs fresh verification and a corresponding pin update.

## Post-merge

1. Verify the existing publisher run on `dev` matches the authorized merge SHA. Compare its four resulting images to the candidate evidence.
2. If the publisher creates a digest-update PR, verify its four pins against that run's metadata, confirm the minimum package versions, and run the gateway and runtime checks again. Review it as a separate merge decision with its own CI.
3. Refresh #2287 and recheck its existing gates after its base includes the relevant remediation.

## Rollback

Before merge, restore the original recipe and all four original references together. After merge, use an owner-reviewed rollback PR with the captured previous pins if a rollout needs recovery. Treat any recipe rollback on `dev` as another publishing action and verify the resulting digest PR separately. Record candidate digests as superseded when they are replaced or the PR is abandoned. Keep tags while any PR, merged revision, or rollback still references them; use normal registry retention for retired candidates.

## Deviations

- Step 3: The XML smoke uses the first installed `/usr/lib/libxmlsec1-openssl.so.*` library, following the application Dockerfile's existing lookup. The literal `.so.1` filename was absent. The verified image loaded `libxmlsec1-openssl.so.10313` along with libxml2 and libxslt.
- Step 3: The Chromium `--dump-dom` probe stalled in the network-isolated test container. A bounded headless startup probe on the same build-runtime image confirmed that Chromium 149.0.7827.53 answered the local DevTools `/json/version` endpoint. Repeat this readiness check on the published build-runtime digest. The scripts and outputs are in the local implementation evidence.

## Evidence

- 1 red: `#2276 gateway Trivy job 144259014500 and local baseline gateway rebuild` → both installed OpenSSL 4 packages remained at 4.0.3-r8.
- The first draft's recipe-only merge could not pass required P0 while the app consumed the old pins. The approved spec now puts candidate digests in the recipe PR.

## Review triage

- claude-plan r2: 5 findings
- claude-plan r2 F1 The builder must support amd64 and provenance => fixed (Candidate publication)
- claude-plan r2 F2 Publisher credentials alone do not establish hosted pull access => fixed (hosted GHCR verification). Gateway already logs in at `.github/workflows/image-build.yml:175–179`.
- claude-plan r2 F3 Approval checker referenced a session-specific path => fixed (canonical Factory checker in Tests)
- claude-plan r2 F4 Candidate digest retirement was undefined => fixed (Rollback)
- claude-plan r2 F5 Candidate tag collision risk is negligible and digests are authoritative => rejected: no change required.
