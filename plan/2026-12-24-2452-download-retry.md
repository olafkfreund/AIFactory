---
status: approved
issue: 2452
tiers:
  1: "light: the same flags on four lines in two workflow files, checked by a grep and by the CI run itself"
reviewers:
  - agy (diff)   # flags on the right command, no check weakened
files:
  - plan/2026-12-24-2452-download-retry.md
  - .github/workflows/ci.yml
  - .github/workflows/secret-scan.yml
dependencies: []
---

# Plan: retry the tool downloads in CI

## Why

`ci.yml` downloads kubeconform and rmux, and `secret-scan.yml` downloads gitleaks
and its checksums, each with one `curl` and no retry. One short GitHub failure
fails the job.

## Proposed outcome

- **O1.** All four downloads retry up to five times before the step fails.

## Design

Add `--retry 5 --retry-all-errors --retry-delay 5`, as `gvisor-smoke.yml` does.
`-f` stays, so a lasting error still fails the step, and the checksum checks stay
as they are.

Not included: the downloads of hub check scripts in the drift workflows. The
issue does not name them.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 four downloads retry | the grep in Tests prints nothing | pre-merge |

## Steps

1. `.github/workflows/ci.yml` (kubeconform, rmux) and
   `.github/workflows/secret-scan.yml` (two lines): add the three flags.
   Check: the grep in Tests, and the jobs in the pull request's CI run.
   Deps: none
   Traps: keep `-f` and the checksum lines.
   Skills: none

## Post-merge

1. Nothing.

## Tests

`grep -n 'curl -fsSL -o' .github/workflows/ci.yml .github/workflows/secret-scan.yml`
prints nothing.

## Rollback

Revert the commit.

## Deviations

None yet.

## Evidence

- 1: 25f454e1c0
- 1: `grep -c 'curl -fsSL -o' .github/workflows/ci.yml .github/workflows/secret-scan.yml` → 0 and 0, before the change 2 and 2
- O1: `grep -c 'curl -fsSL -o' .github/workflows/ci.yml .github/workflows/secret-scan.yml` → 0 and 0, before the change 2 and 2

## Review triage

- agy-diff r1: 2 findings
- agy-diff r1 F1 low plan/2026-12-24-2452-download-retry.md:44 (.github/workflows/secret-scan.yml:40-41): Step 1 relies on "the jobs in the pull request's CI run" as a check, but `full-hi => rejected: true, so the pull request says that the weekly scan runs these two lines first
- agy-diff r1 F2 low plan/2026-12-24-2452-download-retry.md:57: The `Tests` check (`grep -n 'curl -fsSL -o' .github/workflows/ci.yml .github/workflows/secret-scan.yml`) fails without the  => rejected: the diff shows the four full lines, and two of them run in CI
