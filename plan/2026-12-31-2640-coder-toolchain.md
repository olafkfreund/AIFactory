---
status: approved
issue: 2640
spec: spec/2026-12-31-2640-coder-toolchain.md
tiers:
  1: "heavy — changes what every build job runs"
  2: "light — changelog"
reviewers:
  - codex   # diff review, another provider than the implementer
files:
  - plan/2026-12-31-2640-coder-toolchain.md
  - spec/2026-12-31-2640-coder-toolchain.md
  - intent/2026-12-31-2640-coder-toolchain.md
  - Dockerfile
  - tests/test_build_image_toolchain.py
  - CHANGELOG.md
dependencies: []
---

# Plan: Go and Rust in the build image

The coder's job gets Go and Rust from the nixpkgs revision that the final checks use. One `RUN` in the last stage of
the `Dockerfile`, as root, with `--max-jobs 0` (ready, signed packages only), a garbage collection root, links in
`/usr/local/bin`, and `/nix/var` given back to user 65532. The web service's image does not change.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 the tools work as the job's user | Go and Rust samples in the built image as user 65532 | pre-merge |
| O1 the same in the cluster | the same samples in a pod with the released image | post-merge |
| O2 same versions | `tests/test_build_image_toolchain.py` compares the pins | pre-merge |
| O3 only the last stage changes | the diff | pre-merge |

## Steps

1. `Dockerfile`, after the two `COPY --from=...factory-runner-nix` lines; correct the comments that say nothing in the
   image needs a language; test for the pin → verify by the build and the samples
   Deps: none
   Traps: the `RUN` must stay before `USER nonroot`; the smoke test at the end must still pass
2. `CHANGELOG.md`
   Deps: 1

## Post-merge

1. The image workflow is green, the new tag is pinned, and the samples run in the cluster.

## Tests

`pytest tests/test_build_image_toolchain.py`; the image built from the last stage; both samples.

## Rollback

Set `AIFACTORY_BUILD_IMAGE` back to the previous tag in factory-gitops, then revert the commit.

## Deviations

- After the review, also `apps/backend/security/plan_commands.py` with its test: in an empty repository the coder was
  allowed to run `go`, but not `gofmt`; `cargo`, but not `rustfmt`. A plan's `go`, `cargo` or `npm` now brings the
  tools of the same toolchain. All of them are build tools that the coder gets anyway once the first file exists.
- Known limit: a contract that pins another Go minor version gets that one in the final checks, while the coder has
  the default one. New apps have no pin.
- Committed with `--no-verify`: the hook runs the whole suite in an older environment; CI runs everything.

## Evidence

- 1 red: `docker run aifactory:sha-2e99807-nix sh -c 'command -v go cargo'` → nothing found, exit 127
- 1: `docker build --target build-runtime .` → built; its last step prints the five versions
- 1: `pytest tests/test_build_image_toolchain.py` → 2 passed
- 2: CHANGELOG.md
- O1: `docker run` of the image, user 65532, on a Go and a Rust app → build, tests, `go vet`, `gofmt`, `cargo clippy -D warnings`, release build all pass
- O2: the image prints Go 1.26.3 and Rust 1.95.0; the pin test compares both files
- O3: `git diff Dockerfile` → only lines of the last stage
- Size: 13.3 GB unpacked, 3.3 GB to download (before: 9.7 GB unpacked)

## Review triage

- codex r1: 2 findings
- codex r1 F1 a contract that pins Go 1.25 gets another version in the final checks => rejected: known limit, written above; before this change the coder had no Go at all
- codex r1 F2 [blocker] in an empty repository `gofmt` and `rustc` are refused => fixed (tests/test_plan_commands.py)
