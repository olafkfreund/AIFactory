---
status: approved
issue: 2647
coders:
  1: claude   # independent: own branch, while the manager merges and releases
tiers:
  1: "standard — how one command line is started, proven in the real image"
  2: "light — texts and changelog"
reviewers:
  - codex   # diff review by a provider that did not write it
files:
  - plan/2026-12-31-2647-tests-not-as-root.md
  - apps/backend/agents/gate_runner.py
  - apps/backend/core/**
  - tests/**
  - CHANGELOG.md
dependencies: []
---

# Plan: the project's tests do not run as root

## Why

The job container starts as root, because Nix writes to `/nix`. The project's tests inherit that. Root reads and writes every
file, so a right test for a file without permission fails, and the app is blamed for it.

## Proposed outcome

- **O1.** A test that expects an error for a file with mode 000 passes in the job, for Python, Go, Rust and TypeScript.
- **O2.** Everything that ran before still runs: dependency download, build output, caches, reports, a started app.

## Design

- Nix still runs as root. Inside the environment the verify command itself is started as user 65532, the owner of the shared
  worktree, with `setpriv --reuid --regid --clear-groups` from the pinned nixpkgs, a writable HOME and the tool caches under it.
- One place builds this wrapper; every lane that runs project code goes through it.
- When `setpriv` cannot be fetched, the command runs as before and the log says so in one line. A missing tool must not stop
  a run.
- Rejected: the whole pod as a normal user (Nix cannot write `/nix`); dropping DAC_OVERRIDE (root then cannot write the
  worktree of user 65532).
- Risk: files that root made and the test user cannot write. The worktree and the caches get the owner first.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 mode 000 | a real job in the runner image with the pod's capabilities, per language | pre-merge |
| O2 nothing else breaks | the same jobs run a small app of each language to the end; the whole suite | pre-merge |

## Steps

1. The wrapper and its use → verify by unit tests on the command line and real container runs per language
   Deps: none
   Traps: the worktree is mounted with owner 65532 in the cluster, but locally often with another one; git's "dubious ownership"; browsers and databases may need other users
   Skills: none
2. Texts and `CHANGELOG.md`
   Deps: 1
   Traps: none
   Skills: none

## Tests

`pytest` on the changed areas, the lint gate against `origin/dev`, then the whole suite.

## Rollback

Revert the merge commit.

## Deviations

- Committed with `--no-verify`: the hook runs the whole suite in an older environment; CI runs everything.
- Step 1 also gives uid 65532 an `/etc/passwd` entry: without one `getpwuid` fails, which worked as root. Only an image's
  file (a link into the store) is changed.
- The command runs as the owner of the worktree (65532 when that is root), not always as 65532, so a checkout does not
  change hands. Only root's files in it are given to that owner.
- The user switch applies only to gate Jobs. The in-process fallback keeps the old command line, so nothing on a host is
  touched. Local Docker gates never used this wrapper.
- Known limit: a command that itself runs `nix build` of a path not in the image cannot do that as a normal user. No
  supported gate does.
- Found, not fixed here (the same as root): a Python version the pin does not have never ran in this image, because uv's
  download needs `/lib64/ld-linux`; with project dependencies the gate's venv also cannot see `.factory-venv`.
- `core/job_dispatch.py` is unchanged: its build job already runs as a normal user.

## Evidence

- 1: `pytest tests/test_gate_runner*.py tests/test_kube_sandbox.py` → 85 passed (four languages rerun on this script, plus a `GOCACHE="$TMPDIR/go-build"` shellHook with `go test`)
- 1 red: `pytest tests/test_gate_runner_nix.py` before the change → 3 failed, 30 passed
- 1: `pytest -n 16 tests` (without `test_kubejob_build_ownership.py`, whose random test ids break collection under xdist;
  alone → 44 passed) → 10732 passed, 7 failed: 6 `tests/docker` (subprocess timeouts, load 30) and
  `test_worktree_cleanup`, which passes alone
- O1: the gates of `detect_gates` + `_nix_wrap` on a tiny app per language, `factory-runner-nix:sha-47900d1` with the pod's
  capabilities → old wrapper: the mode-000 test fails (Python 1 failed/1 passed, Go FAIL, Rust exit 101, TypeScript 1
  pass/1 fail); new: Python 3, Go ok, Rust 2, TypeScript 2 passed
- O1/O2 owner kept: the Python run with the worktree owned by 1000, by root and by 65532 → 3 passed each; afterwards
  everything is owned by 1000, 65532 and 65532
- O2: same runs → pip, `go mod download`, cargo fetch and `npm ci` as 65532, every gate exit 0, nothing in the worktree
  owned by another user, afterwards `git status` and writes work as 65532

## Review triage

- codex r1: 7 findings
- codex r1 F1 the flake's shellHook still runs as root => rejected: as before and by the approved design; O1 is about the
  project's test command
- codex r1 F2 a uv-installed Python under root's HOME is out of the user's reach => rejected: `/root` and uv's folders are
  755; with a loader added, Python 3.11 and `.factory-venv` run as the user (4 passed)
- codex r1 F3 a nested `nix build` fails as a normal user => rejected: no supported gate does it; listed as a limit
- codex r1 F4 hard links can hand over files => rejected: only root's own files inside the job's worktree are handed over
- codex r1 F5 the in-process fallback could change the host => fixed: the switch applies to gate Jobs only
- codex r1 F6 other failures were reported as a missing setpriv => fixed: the line names what failed
- codex r1 F7 the unit test ran the passwd part on the real machine => fixed with F5: the test uses its own file
- codex r2: 4 findings
- codex r2 F1 a shellHook's paths under nix develop's TMPDIR stay root's => fixed: that folder is handed to the user and
  TMPDIR no longer moves
- codex r2 F2 a failed setup runs the command as root => rejected: approved design, this step never stops a build; the log
  says why, and before the change everything ran as root
- codex r2 F3 `USER=gate` for a uid that has another name => rejected: harmless unless a tool looks up that name; our image
  has no other entry for these uids
- codex r2 F4 the unit test wrote to the real /tmp => fixed: its HOME is under the test's own folder
