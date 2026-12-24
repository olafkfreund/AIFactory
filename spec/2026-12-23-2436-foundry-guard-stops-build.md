---
status: approved
issue: 2436
intent: intent/2026-12-23-2436-foundry-guard-stops-build.md
---

# Spec: a leftover foundry-local-sdk stops the image build (#2436)

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23.

In the `foundry-local-sdk` `RUN` in `Dockerfile` (near line 382) the check
becomes:

    left="$(find /home/nonroot/.npm-global -type d -name foundry-local-sdk)"; test -z "$left"; \

Under `set -e` a failed `find` stops at the assignment, and a non-empty result
stops at `test`. `set -x` prints the assignment, so the log names what is left.

All other uses of a leading `!` in Dockerfiles, workflows, shell scripts, git
hooks and the Justfile were checked:

- `docker/base.Dockerfile:95` and `:113`, `! apk info -e ...`: no change. The
  `!` commands end their `RUN`, so their status is the step's status and an
  installed package fails it.
- Workflows (`deploy.yml`, `release.yml`, `dependabot-digest-automerge.yml`):
  no change. Each `!` is inside an `if` condition.

## Alternatives rejected

- `if find ... | grep .; then exit 1; fi`: without `pipefail`, a failed `find`
  gives an empty pipe and passes.
- Changing the `apk info` lines too: they work today.

## Risks

A published image may have carried a copy all along, unseen. Then the next
build fails. That is the intended result, and the log names the path.

## Verification

A test runs the Dockerfile's own `RUN` with `sh` in a temporary folder:
nothing to remove, removed, left over, failed search, no npm folder.
