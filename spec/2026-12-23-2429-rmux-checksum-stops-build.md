---
status: approved
issue: 2429
intent: intent/2026-12-23-2429-rmux-checksum-stops-build.md
---

# Spec: a wrong rmux checksum stops the image build (#2429)

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23.

The rmux `RUN` (`Dockerfile:230`) starts with `set -eu;`, as the Antigravity
`RUN` does. Nothing else changes.

Each line of the block under `-e` and `-u`:

- Variables: `WITH_RMUX`, `RMUX_VERSION` and `RMUX_SHA256_AMD64` are `ARG`s with
  defaults. `arch` is assigned, and `target` and `sha` are assigned in the only
  `case` branch that goes on. Nothing is unset under `-u`.
- `case`: the other branch already runs `exit 1`.
- `curl`, `sha256sum -c -` (last in its pipe), `mkdir`, `tar`: a failure now
  stops the step.
- `find ... -exec install {} \;`: `find` returns 0 when nothing matched, and
  also when `install` failed. `set -e` does not see either. `rmux -V`, the last
  command, catches both: the image has no other `rmux`. Tried: the "no binary"
  case fails with the old code and with the new.
- `rm -rf`: fails only if it cannot remove, which should stop the build.
- `else` branch: one `echo`.

The pinned SHA-256 is the one `.github/workflows/ci.yml:673` already checks
under `set -euo pipefail`, so the new strictness does not rest on an untested
value.

### Other `RUN` blocks that join commands with `;` and have no `set -e`

`docker/base.Dockerfile` has none. In `Dockerfile`:

| Line | Block | Can a failure be hidden? |
|---|---|---|
| 88 | xmlsec soname link | No. The `;` are inside the error braces; the rest is `&&`. |
| 187 | Node major check | No. Same shape. |
| 196 | no apk nodejs | A failing `apk info` passes the guard. It is in an `if` condition and a pipe, so `set -e` would not change it. No download or install. |
| 577 | Playwright links | A failed `mkdir` or `ln` in an earlier loop turn, or a failed dry run, is not seen there. The two `test -L` at the end check both links. `set -e` alone would not change the pipe. |

No change to these.

## Alternatives rejected

- `&&` in place of every `;`: a larger diff, and easy to lose again.
- `SHELL` with `-e` for the whole file: changes every `RUN`.
- `find ... -exec ... +` or an explicit `test -x`: `rmux -V` already fails.
- `pipefail`: the only pipe in the block ends in `sha256sum`.

## Risks

- The `-rmux` release build now fails where it passed before, if a command in
  the block fails. That is the point. PR CI does not build the image with
  `WITH_RMUX=true`; the first real build is the next release.
- A failure in this step comes after the version tag, the GitHub release and
  the default image are published (`release.yml:132-205`). The later images,
  signing and SBOMs are then skipped. A plain rerun stops at the tag check, so
  fix the cause and release the next version. This is already so today when
  `rmux -V` fails.
- The test runs the block with the machine's `sh` and GNU tools, not the
  image's busybox. `set -eu` is POSIX.

## Seen, not changed

`Dockerfile` around line 380: `! find ... | grep .;` under `set -eux` never
fails the build, because `set -e` ignores a command that starts with `!`
(hadolint SC2251). A failed `rm` there still stops the build. It is a check, not
a download or install. It needs its own issue.

## Verification

All by `tests/test_base_image_pins.py`, which runs the Dockerfile's own block in
a temporary folder with a fake `curl`:

- O1: case "wrong checksum": non-zero exit and `tar` never ran.
- O2: case "failed download": non-zero exit and `tar` never ran.
- O3: case "no binary": non-zero exit.
- O4: case "good" with `true` installs, with `false` exits 0 and does nothing.
- O5: case "failed unpack": `tar` writes the binary and then exits 2; non-zero
  exit and nothing installed.
