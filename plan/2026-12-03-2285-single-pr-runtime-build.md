---
status: approved
approved_digest: 57d1dd1497923a5b
spec_digest: a9f64307a2546d62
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

Move the existing required Docker P0 job into a dedicated runtime workflow and remove the duplicate build. The runtime is built once for PR startup smoke, acceptance, Trivy and Syft. Preserve gateway coverage, branch protection and the separate release/deploy pipelines. No action or package version changes. The manager is Codex. Claude covers both independent reviews because Antigravity is unavailable in this session.

## Steps

1. Transfer the complete `docker-acceptance` job from `.github/workflows/ci.yml:924` into new `.github/workflows/runtime-image.yml`. Preserve the job's exact display name `docker (P0 acceptance)`, GitHub Actions source, runner, job and step timeouts, permissions `contents: read` and `packages: read`, `UV_HTTP_TIMEOUT: "120"`, pinned actions and independent same-ref cancellation. Trigger all pull requests with `pull_request: {}` and pushes to `dev`, `main`, `feat/**` and `release/**`. Set `platforms: linux/amd64` explicitly as in the removed root job. Keep the P0 build settings, `p0-acceptance` cache, daily UTC `SECURITY_REFRESH`, local `aifactory:p0-test` image and `AIFACTORY_P0_PREBUILT_IMAGE=1`. Port the existing Node-major guard from `image-build.yml:93` before the build and the existing image inspection and Python interpreter smoke from `image-build.yml:151` immediately after it, using the P0 tag. Carry over Install Trivy, Assert Trivy is runnable, Install Syft, and Pytest docker acceptance with `-m docker`. Retain the pin and no-continue-on-error rationale. Check with the baseline-aware lint and parsed checks below. Traps: a path filter or changing the check name can strand PRs; preserve the failure when either Node declaration is absent; workflow permissions and timeout env are not inherited on moving the job.
2. Before removing the old job, record branch protection and effective rulesets for `dev` and `main` using the read-only API commands below. The reference check found Docker P0 required on dev, neither standalone image check required on either branch, and no effective ruleset-required contexts. Recheck before implementation. If any changed check has become required or its source has changed, stop for an owner-reviewed rules change. Remove only the original job from `ci.yml` and the redundant root-runtime job and its now-unused tag from `image-build.yml:61`. Keep the rest of CI, and keep the gateway job under the existing PR and push-to-dev triggers with its original cache, scope, job name, checks and pinned actions. Update workflow comments to match which workflow owns the runtime build. Check the gateway job and trigger definitions by comparing parsed YAML with the base and verify the old parent workflows no longer build `Dockerfile:runtime` in ordinary PR runs. Traps: the gateway deliberately builds its own different target and tests both healthy ready and misconfigured request behavior. Do not alter action versions or use release/deploy assets in the PR build.
3. The manager runs the commands below and `git diff --check`. Prove the assertion sees two runtime builds on the baseline and one on the branch, with no gateway changes. On a representative dev-target PR, record actual workflow/jobs and verify Node alignment, startup smoke, acceptance, security scans, the exact required GitHub check on the PR, and the independent gateway check. With separate owner approval, open a temporary draft from the approved workflow commits on the current main base to verify the main-target job and smoke. Close that draft without merging it. If authorized, verify the same checks on a dev-target PR and confirm the required context is active there. Any existing security rejection remains a blocker to merge. Record comparable warm/cold build counts and elapsed step time alongside audit runs 46370229731 and 46419033502. If branch protection or push permissions block a representative test, stop at that publication or merge gate and report the missing evidence. Do not merge an unverified check move. Obtain the independent diff review before requesting publication.

## Tests

Run the following locally from the repository root. The canonical approval checker, when the service does not vendor it, is `scripts/check_artifact_approvals.py` in a pinned Factory checkout, with `--root "$PWD" --slug 2026-12-03-2285-single-pr-runtime-build`.

```bash
set -euo pipefail
for branch in dev main; do
  gh api "repos/olafkfreund/AIFactory/branches/$branch/protection/required_status_checks" \
    --jq '{strict, contexts, checks}'
  gh api "repos/olafkfreund/AIFactory/rules/branches/$branch" \
    --jq '[.[] | select(.type == "required_status_checks") | .parameters.required_status_checks[]?]'
done
# The ci.yml lint exception is limited to the baseline SC2034 message in the unchanged OIDC/Keycloak step (old line 380).
actionlint .github/workflows/image-build.yml .github/workflows/runtime-image.yml
actionlint -ignore 'shellcheck reported issue in this script: SC2034:warning:9:1: i appears unused' .github/workflows/ci.yml
runtime=.github/workflows/runtime-image.yml
gateway=.github/workflows/image-build.yml
count=0
for file in .github/workflows/*.yml .github/workflows/*.yaml; do
  [[ -f $file ]] || continue
  if [[ $(yq '.on | has("pull_request")' "$file") == true ]]; then
    count=$((count + $(yq '[.jobs[].steps[]? | select(.with.target == "runtime")] | length' "$file")))
  fi
done
test "$count" -eq 1
test "$(yq -r '.jobs.docker-acceptance.name' "$runtime")" = 'docker (P0 acceptance)'
test "$(yq '.on | has("pull_request")' "$runtime")" = true
test "$(yq '.on.pull_request | length' "$runtime")" -eq 0
diff -u <(git show origin/dev:.github/workflows/ci.yml | yq '.on.push') <(yq '.on.push' "$runtime")
diff -u <(git show "origin/dev:$gateway" | yq '.on, .jobs.gateway') <(yq '.on, .jobs.gateway' "$gateway")
git diff --check
```

Run the raw lint separately to verify the unchanged Keycloak block’s unused loop variable is the only baseline exception. Run the parsed count against the base as well and confirm it is two. Confirm both target events in GitHub at the publication checkpoints described in Step 3. Verify the unfiltered P0 smoke and tests from actual jobs before merge.

## Rollback

Revert the workflow change as one unit, then confirm the original required check reports again. If the new workflow is still in flight, confirm its result and avoid treating the old and new status with the same name as independent approvals. No settings or credentials need changing.

## Deviations

None.

## Evidence

- 1 red: `git cat-file -e e69dd3f7:.github/workflows/runtime-image.yml` → dedicated workflow absent on the approved baseline.
- 1: `actionlint .github/workflows/runtime-image.yml` → passes. Parsed comparison confirms the original P0 job plus the Node guard, smoke, unfiltered PR trigger and explicit amd64.

- 3 red: `audit source and Actions runs 46370229731 and 46419033502` → two separate runtime builds and a measured 24-minute standalone build or 32-minute cold P0 build.

- 2 red: `count target:runtime across PR workflows on origin/dev` → two.
- 2: `bash aifactory-2285-checks.sh` → the exact commands in Tests found one PR runtime build and unchanged gateway triggers and job. Read-only branch protection and effective ruleset checks passed. CI lint had only the pre-existing Keycloak SC2034 warning.

## Review triage

- claude-plan r1: 7 findings
- claude-plan r1 F1 [blocker] Missing branch protection and ruleset checks before removing the duplicate build => fixed (Step 2)
- claude-plan r1 F2 [blocker] Raw actionlint already reports the unrelated Keycloak SC2034 warning => fixed (Tests)
- claude-plan r1 F3 Missing concrete parsed checks and checker location => fixed (Tests)
- claude-plan r1 F4 Architecture left to implicit runner default => fixed (Step 1)
- claude-plan r1 F5 Unclear runtime acceptance steps and retained rationale => fixed (Step 1)
- claude-plan r1 F6 Main-target CI publication needs a draft with explicit owner approval => fixed (Step 3)
- claude-plan r1 F7 Manager was unnamed => fixed (Design summary)
