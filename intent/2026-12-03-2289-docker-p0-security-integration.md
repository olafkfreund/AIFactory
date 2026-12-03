---
status: approved
approved_digest: 9748d8c4f31e61f2
issue: 2289
author: Olaf Krasicki-Freund
---

# Intent: Clear the AIFactory Docker P0 security gate

## Problem

The [Docker P0 run on #2288](https://github.com/olafkfreund/AIFactory/actions/runs/47133249927/job/144348392692) passed both image build and runtime health, but failed its two vulnerability scans. The full runtime scan confirmed that both OpenSSL advisories from [#2284](https://github.com/olafkfreund/AIFactory/issues/2284) were absent and all 19 remaining runtime findings came from npm's bundled `tar` 7.5.22. The frontend lockfile had three React Router findings. The lockfile from [#2280](https://github.com/olafkfreund/AIFactory/pull/2280) cleared all three, but that PR's runtime scan also failed.

## Proposed outcome

One integration PR against `dev` combines the known-good OpenSSL base recipe and pins from [#2288](https://github.com/olafkfreund/AIFactory/pull/2288), the matched frontend manifest and lockfile update from #2280, and a compatible npm runtime update that clears all 19 `tar` findings. The integration head passes Docker P0, pinned-image resolution, and the hosted gateway and runtime smoke checks. npm must still install dependencies and pack a local package on the built runtime.

## Affected users and systems

AIFactory contributors, runtime jobs that use the bundled npm CLI, the shipped frontend router, the amd64 application runtime and gateway images, and the PR security checks.

## Constraints

- Reuse the four already verified and published OpenSSL candidate digests and their source recipe.
- The npm change must address the finding that requires `tar` 8.0.2. Use the [TFactory remediation](https://github.com/olafkfreund/TFactory/issues/1738) as compatibility evidence and verify the actual AIFactory runtime independently.
- Keep the existing severity thresholds, scan coverage, and required checks.
- Repository publication and merge follow separate owner authorization. Verify the scan and smoke results against the exact integration head.

## Open questions

None.
