---
status: approved
issue: 2436
author: olafkfreund
---

# Intent: a leftover foundry-local-sdk stops the image build (#2436)

## Problem

The image build removes `foundry-local-sdk`, a subtree of `@github/copilot`
with HIGH CVEs, and then checks that no copy is left. The check is
`! find ... | grep .;` in a `RUN set -eux`. `set -e` ignores the status of a
command that starts with `!`, so the check can never fail. A copy that is
still there is printed and the build goes on.

## Proposed outcome

- **O1.** The build step fails when a copy is left after the removal.
- **O2.** The build step fails when the search for copies itself fails.
- **O3.** The build step passes when no copy is left, as today.

## Affected

The release and dev image builds (`Dockerfile`).

## Constraints

- No new dependency. No change to what is removed or installed.
- Checked without building an image.

## Open questions

None. Decided by the manager on the owner's pre-approval of 2026-12-23: only
guards that do not stop the build are changed (see the spec).
