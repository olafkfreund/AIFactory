---
status: draft
issue: 2428
tiers:
  1: "standard - a build change, outside the light size, with a regression test"
reviewers:
  - agy  # plan review, before approval
  - agy  # diff review; Claude implements
files:
  - plan/2026-12-23-2428-download-retry.md
  - Dockerfile
  - tests/test_base_image_pins.py
  - CHANGELOG.md
dependencies: []
---

# Plan: retry the image build's downloads after a temporary refusal (#2428)

## Why

The rmux and Antigravity downloads in `Dockerfile` use `curl -fsSL` with no
retry. One HTTP 429 or 5xx fails the whole docker job. This failed the CI of
#2424. Reproduced: the new test runs the Dockerfile's own flags against a local
server that answers 429 twice, and curl exits 22 on the first answer.

## Proposed outcome

- **O1.** A temporary refusal (HTTP 408, 429, 500, 502, 503, 504, 522 or 524)
  is tried again, with a pause.
- **O2.** A 404 still fails at once.
- **O3.** The checksum lines do not change.

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23:

- Both lines get `--retry 5 --retry-max-time 300`. Nothing else changes.
- From the curl manual (8.20.0 on this machine): `--retry` counts as temporary
  a timeout and HTTP 408, 429, 500, 502, 503, 504, 522 and 524. A 404 is not.
- A stalled transfer is not covered: neither line sets `--max-time` or
  `--speed-limit`, so it does not time out and is not tried again.
- The pause starts at 1 s and doubles (31 s for five retries). A
  `Retry-After` header replaces it.
- `--retry-max-time 300` stops new retries after 300 s. It does not cut a
  transfer that is running. No `--max-time`: there was none before.
- Not `--retry-all-errors`: with `-f` it also retries a 404 (tried: six
  requests, 31 s).
- Not `--retry-connrefused`: the issue is about a server that answers and
  refuses. A refused connection still fails at once.
- A connection lost part way (curl exit 18) is not retried, as before. Only
  `--retry-all-errors` would retry it.
- Partial output: both lines write with `-o` to a file, which curl empties
  before a new try. No download is piped. The checksum is checked after.
  Only Antigravity's checksum stops the build. The rmux result is ignored today
  (see "Seen, not changed").
- When `Retry-After` is longer than the 300 s limit, curl 8.20.0 does not wait:
  it prints the error, writes no file and exits 0. The checksum step then fails
  on the missing file (Antigravity, `set -eu`), or `rmux -V` fails at the end
  (rmux). The build still fails.

Documentation: the `CHANGELOG.md` entry. No guide or API description covers
these downloads.

TFactory (`Dockerfile:178`) and PFactory (`Dockerfile:171`) have the same rmux
line. Each gets the same flags in its own small change, later.

### Seen, not changed

Other downloads with no retry, all in CI:

- `.github/workflows/ci.yml:497` (kubeconform) and `:674` (rmux)
- `secret-scan.yml:79-80` (gitleaks and its checksums)
- `test-collection.yml:121`, `security-lint.yml:100`
- `cq-factory-common-drift.yml:163`, `agent-sandbox-drift.yml:86`,
  `factory-github-drift.yml:86`
- `agent-sandbox-drift.yml:69` and `:79`, `factory-github-drift.yml:69` and
  `:79`, `security-cleanup-gates.yml:81` (a loop), `workflow-duplication.yml:72`

`gvisor-smoke.yml:118` already retries. npm, pip and apk have their own.

The rmux `RUN` has no `set -e`, so a checksum mismatch does not stop the build:
the archive is installed anyway. This is older than this task and needs its
own issue.

## Done when

- The new test passes: the two 429 answers are followed by the file, a 404 gets
  exactly one request, and both lines carry `--retry-max-time`.

## Steps

1. Add `--retry 5 --retry-max-time 300` to the two `curl` lines in
   `Dockerfile`. In `tests/test_base_image_pins.py` add
   `test_downloads_retry_a_temporary_refusal_but_not_a_404`, which reads the
   `curl` commands from the Dockerfile and runs them against a server on
   `127.0.0.1`. Add the `CHANGELOG.md` entry under `## [Unreleased]`,
   `### Fixed`.
   -> verify: `pytest tests/test_base_image_pins.py --asyncio-mode=auto`; 1
   failed, 6 passed without the Dockerfile change, 7 passed with it.
   Deps: none
   Traps: the test expects exactly two build-time `curl` downloads, both with
   `-o`. A third one (also after `RUN` or `&&`) fails it: give it the same flags
   and update the count. It does not see `wget`.
   Skills: none

## Post-merge

None. The next image build uses the flags.

## Tests

With `--asyncio-mode=auto`: `tests/test_base_image_pins.py`. No download from
the internet and no `docker build`.

## Rollback

Revert the one commit.

## Deviations

## Evidence

## Review triage
