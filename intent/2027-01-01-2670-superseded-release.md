---
status: approved
issue: 2670
author: olafkfreund
---

# Intent: refuse a superseded release before anything is pushed

## Problem

`.github/scripts/check-release-tag.sh` refuses an older version only when its tag
already exists. A rerun of an old run that stopped before the tag passes, then
makes the tag and release and pushes its images over `latest`, `latest-rmux`, `latest-nix` and `latest-gateway`.

## Proposed outcome

- **O1.** A version older than the newest `vX.Y.Z` tag is refused before a tag,
  release page or image is pushed, whether its own tag exists or not.
- **O2.** Only a plain `x.y.z` version is released.
- **O3.** All Release runs of the repository are in one concurrency group.

## Affected users and systems

The Release workflow and whoever pulls the `latest` images.

## Constraints

- The order stays: check, tag, release page, images.
- Nothing is released, tagged or rerun to test this.

## Open questions

- A rerun uses the workflow and scripts of its own commit. Runs made before this
  fix keep the old check for as long as GitHub allows a rerun. Decided by the
  manager: accept this limit; no run history is deleted.
