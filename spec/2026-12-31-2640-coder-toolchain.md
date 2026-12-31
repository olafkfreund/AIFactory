---
status: approved
issue: 2640
intent: intent/2026-12-31-2640-coder-toolchain.md
---

# Spec: Go and Rust from the pinned nixpkgs in the build image

## Design

The last stage of the `Dockerfile` (`build-runtime`, only published as `-nix`, only run by build jobs) already has Nix
and its store. One `RUN` as root fetches `go`, `rustc`, `cargo`, `clippy` and `rustfmt` from the pinned nixpkgs,
registers them as a garbage collection root and links their programs into `/usr/local/bin`.

- The pin is the one in `core/nix_provisioner.py` (`DEFAULT_NIXPKGS`). A test fails when the two differ, so the coder
  and the final checks keep the same versions.
- `--max-jobs 0`: only ready packages from the official cache, whose signatures Nix checks. Nothing is compiled.
- `/nix/var` is given back to the job's user, as it is now.

Tried on the released image: Go 1.26.3, Rust 1.95.0; a Go program and a Rust program with `clap` and `serde` were
built, tested and linted as user 65532.

## Alternatives rejected

- Run every coder command inside the task's Nix environment: the store is read-only for that user, so a first start
  would have to download into a second store in each job. Slower, and a new way to fail.
- Wolfi packages (as before #674): other versions than the final checks.
- Mounting the shared store: ties every build job to one node (Factory RFC-0017).

## Risks

- The image grows from 9.7 to about 13 GB unpacked. The CI machine may run out of disk; the first pull on each node
  takes longer. Seen before the merge by building the stage, and after it in the workflow run.
- More programs in an image where generated code runs. It already has gcc, Node and Python, so this opens nothing new.

## Verification

- O1: build the stage and run a Go and a Rust sample as user 65532; after the deploy, the same in a job of the cluster
- O2: test that compares the pins; versions printed by the image
- O3: the diff touches only the last stage
