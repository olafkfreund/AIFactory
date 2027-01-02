---
status: approved
issue: 2642
author: olafkfreund
---

# Intent: a late registry or a half-made release no longer stops a release

## Problem

- The release of 3.30.4 did not go live: `cosign verify` ran three seconds after `cosign sign` and got "no signatures found" (AIFactory#2642). The registry can show a new signature a few seconds late, and one successful read does not mean the next
  one succeeds. `.github/scripts/assert-signature-location.sh` and every `cosign verify` self-test read exactly once.
- The Release workflow cannot be run again once it has pushed the tag: `.github/workflows/release.yml` refuses any existing
  tag. AIFactory has no issue of its own for the rerun; the need is PFactory#1364.

## Proposed outcome

- **O1.** A signature that appears within about a minute passes both kinds of check.
- **O2.** A signature that never appears, is at the wrong location, or is from the wrong identity still fails the run.
- **O3.** The Release workflow can be rerun when the tag is on the same commit and there is no release yet.
- **O4.** A tag on another commit, an existing release, or an unanswered question to GitHub still fails the run.

## Affected users and systems

Deploy, release and image workflows of this repository. No running service changes.

## Constraints

- The checks are as strict as today: same commands, same identity, same expected tag.
- `assert-signature-location.sh` stays byte-identical in AIFactory, TFactory, PFactory and CFactory.

## Open questions

- A failure *after* the release page exists (for example at signing) still cannot be rerun. It is not part of this
  task; say if it should be.
