---
status: approved
issue: 2640
author: olafkfreund
---

# Intent: the coder can build and test Go and Rust

## Problem

The job in which the coder works has no Go and no Rust tools. The coder cannot compile or test what it writes, cannot
create `go.sum` or `Cargo.lock`, and its claim that the tests pass rests on nothing.

## Proposed outcome

- **O1.** In the coder's job, `go`, `cargo`, `rustc`, `cargo clippy` and `cargo fmt` work as the job's own user.
- **O2.** They have the same versions as in the final checks.
- **O3.** The web service's own image does not change.

## Affected users and systems

AIFactory's build image (`-nix` tag), the build jobs in namespace `factory`, the image build in CI.

## Constraints

The web service's image must stay thin (#674). No new source of software: only the pinned nixpkgs already in use.

## Open questions

None.
