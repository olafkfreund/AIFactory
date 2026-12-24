---
status: approved
issue: 2429
author: olafkfreund
---

# Intent: a wrong rmux checksum stops the image build (#2429)

## Problem

With `WITH_RMUX=true` the image build downloads the rmux archive and checks its
SHA-256. The `RUN` has no `set -e` and joins commands with `;`. A wrong
checksum prints an error and the build goes on: the archive is unpacked and
installed. If it holds an `rmux` that answers `-V`, the build passes. Release
images are built with `WITH_RMUX=true` (`.github/workflows/release.yml:205`).

Confirmed on the current code: the Dockerfile's own block, run with `sh` and a
fake download, unpacks an archive with a wrong checksum and exits 0.

## Proposed outcome

- **O1.** A wrong checksum stops the step before the archive is unpacked.
- **O2.** A failed download stops the step before the archive is unpacked.
- **O3.** An archive with no `rmux` binary fails the step.
- **O4.** A right archive installs `rmux`, and `WITH_RMUX=false` does nothing.
- **O5.** A failed unpack fails the step.

## Affected

The release build of the `-rmux` image. The default image runs no command of
the changed branch.

## Constraints

- After #2428 (branch `fix/2428-download-retry`): it changes the `curl` line of
  the same block and adds tests to `tests/test_base_image_pins.py`.
- No new dependency. The test needs no docker and no internet.
- TFactory and PFactory have the same block and get their own change later.

## Open questions

None. Settled: Decided by the manager on the owner's pre-approval of 2026-12-23:

- Fix only the rmux block. The other blocks without `set -e` hide no download,
  checksum or install that `set -e` would reveal (see the spec).
