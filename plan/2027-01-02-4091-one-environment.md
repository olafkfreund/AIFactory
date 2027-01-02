---
status: approved
issue: olafkfreund/Factory#4091
tiers:
  1: "standard, CI uses the existing lock as a limit, with the existing CI checks"
  2: "standard, the developer shell, with a check by hand in a real shell"
  3: "light, two patterns of the secret scanner, with tests for both sides"
files:
  - flake.nix
  - flake.lock
  - shell.nix
  - devenv.lock    # removed
  - .envrc.example
  - .gitignore
  - .github/codeql/VALIDATION.md
  - .github/workflows/ci.yml
  - .github/workflows/runtime-image.yml
  - requirements.lock
  - CONTRIBUTING.md
  - CHANGELOG.md
  - tests/test_one_environment.py
  - apps/backend/security/scan_secrets.py
  - tests/test_scan_secrets.py
  - plan/2027-01-02-4091-one-environment.md
dependencies:
  - flake.lock
  - requirements.lock
  - devenv.lock
reviewers:
  - codex   # diff review, default of agent-team mode
---

# One Python, one Node and one package list for shell, CI and image

## Why
Part B of Factory#4091. AIFactory's image already installs `requirements.lock`. But CI tests with the newest packages of
the day, and the developer shell takes whatever nixpkgs the computer has, with Python 3.12 instead of 3.15. So a test can
pass with other packages than the ones that ship. `devenv.lock` is used by nothing.

## Proposed outcome
- **O1.** The CI jobs on Python 3.15 test with the package versions of `requirements.lock`.
- **O2.** `nix develop` gives the Python and Node versions of the image, with those packages, on every computer the same.
- **O3.** `nix-shell` and an existing `.envrc` with `use nix` still work and give the same shell.
- **O4.** An agent can commit a lock file with hashes, and a real key in such a file is still found.

## Design
- `UV_CONSTRAINT: requirements.lock` for the whole workflow: every `uv pip install` keeps to the versions of the lock.
  Installing the lock itself is not possible in CI: `xmlsec` and `real_ladybug` have no package for Python 3.15.
- `lxml` in the lock moves from 6.1.1 to 6.2.1, the version CI tests with today, because 6.1.1 has no package for 3.15
  either. The image builds it from source as before.
- The job on Python 3.12 stays without the limit: it proves the oldest version a user can run. The job that compares the
  lock with the requirements is without it too, or it would compare the lock with itself.
- A `flake.nix` with lock, as in the other portals. `bootstrap-venv` installs the packages. `shell.nix` becomes one line
  that gives the flake's shell. CodeQL, which is not free software, moves to `nix develop .#codeql`.

- The secret scanner takes part of a package hash for a Twilio key (`AC` or `SK` and 32 hex digits) and refuses the
  commit. Every Python lock with hashes has such places. A boundary on both sides ends that.

Rejected: skipping lock files in the scanner (a key in one would pass). Removing `shell.nix` as in PFactory (the example `.envrc` says `use nix`, so existing checkouts would break).

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 CI on the lock | a dry run that lists the same versions; the CI run | pre-merge |
| O2 the shell | `nix develop` with both versions, `bootstrap-venv` and the suite in it | pre-merge |
| O3 the old ways in | `nix-shell` gives the same versions | pre-merge |
| O4 lock files pass the scanner, keys in them do not | `tests/test_scan_secrets.py` | pre-merge |

## Steps
1. CI and lock, test. Check: `tests/test_one_environment.py`, dry run.
   Deps: none
2. Flake, `shell.nix`, documents. Check: the shell by hand.
   Deps: 1
3. `apps/backend/security/scan_secrets.py`: a Twilio key only counts when no letter or digit touches it.
   Check: `tests/test_scan_secrets.py`, red first.
   Deps: none

## Tests
The suites in the new shell, and CI with the image check.

## Rollback
Revert the commit.

## Deviations

- `xmlsec` in the lock moves from 1.3.17 to 1.3.18, like `lxml`: the version CI tests with today, and the first with a
  package for Python 3.15.
- The boundary in the scanner is only for hex digits before and after an account number (`AC`): `SK` cannot be part of a
  hash, and `curl -uAC…` must still be found.
- `tests/secrets/test_p2_rotation_all_places.py` has 3 failures in the Nix shell on NixOS: it starts Python with an empty
  environment, so the shell's path to the C++ library is missing. It passes in CI.
- `ladybug-install` was not run with docker. The package it copies was taken from the running image by hand and worked in
  the shell (database opened, query answered).

## Evidence

- 1 red: `pytest tests/test_one_environment.py` → 2 failed
- 1: `uv pip install --dry-run` of both requirements with the limit, on 3.15 → exactly the lock, without real-ladybug
- 2: `nix develop`, `bootstrap-venv` in a fresh copy → 3.15.3, v24.24.0, `import xmlsec` and the SAML package work, 2 s with a filled uv cache
- 2: a `.venv` of Python 3.12 → refused with what to do, on entry and in `bootstrap-venv`
- 2: the suites in the shell → 10926, 44, 535 and 3157 passed; failures see Deviations
- 3 red: `pytest tests/test_scan_secrets.py` → test_part_of_a_hash_is_no_twilio_key failed
- 3: `pytest tests/test_scan_secrets.py` → passed
- O1: tests/test_one_environment.py
- O2: `bootstrap-venv`, then the suites in the shell → see Deviations
- O3: `nix-shell --run 'python --version; node --version'` → the same versions
- O4: tests/test_scan_secrets.py

## Review triage

- codex-diff r1: 8 findings
- codex-diff r1 F1 [blocker] the lock's `xmlsec` has no package for 3.15 and would be built against another libxml2 => fixed (requirements.lock)
- codex-diff r1 F2 [blocker] a key right after `curl -u` was no longer found => fixed (apps/backend/security/scan_secrets.py)
- codex-diff r1 F3 three tests fail in the shell on NixOS => rejected: so did the old shell, which set the same search path; they pass in CI
- codex-diff r1 F4 `ladybug-install` takes any version => fixed (flake.nix)
- codex-diff r1 F5 `python` is not the new environment after `bootstrap-venv` => fixed (flake.nix)
- codex-diff r1 F6 an old `.venv` of Python 3.12 is activated => fixed (flake.nix)
- codex-diff r1 F7 the two commands are missing in a direnv shell => fixed (flake.nix)
- codex-diff r1 F8 the CodeQL guide names another version => fixed (.github/codeql/VALIDATION.md)
