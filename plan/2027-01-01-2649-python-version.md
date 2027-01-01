---
status: approved
issue: 2649
tiers:
  1: "standard — flake generation for one language, regression tests"
  2: "standard — gate script, regression test"
  3: "standard — early refusal in the coder, regression test"
  4: "light — changelog line"
reviewers:
  - codex (diff)
files:
  - .github/workflows/verification-core-drift.yml
  - apps/backend/core/nix_env.py
  - apps/backend/cli/build_commands.py
  - plan/2027-01-01-2649-python-version.md
  - apps/backend/core/nix_provisioner.py
  - apps/backend/agents/gate_runner.py
  - apps/backend/agents/coder.py
  - tests/test_gate_runner_nix.py
  - tests/test_nix_env_inference.py
  - CHANGELOG.md
dependencies: []
---

# Plan: a Python version runs from the pin, or the build says why not

## Why

- The version is `environment.toolchain.python` from the contract (inferred
  environments set none and get 3.13). `_PY_ATTR` has 3.12, 3.13, 3.14
  (`core/nix_provisioner.py:129-133`); any other value goes to
  `_installed_python_hook` (559-577), where `uv` downloads an interpreter that
  cannot start in the runner image.
- A failing shellHook does not stop `nix develop`, so the gate then runs with
  another Python.
- `coder.py:1810` swallows `ProvisionError` and runs the gates without the flake.
- The gate venv (`gate_runner.py:669`) does not see `.factory-venv`.
- When `pip install -e .` fails (for example on `requires-python`), the gate
  installs the dependencies alone (`_python_install`) and tests on that Python.

The pin `567a49d1` has python311 3.11.15, 312 3.12.13, 313 3.13.13,
314 3.14.4, 315 3.15.0b2; no 310 or 39. 3.11 was left out of `_PY_ATTR` only
because some of its nixpkgs libraries do not build (#1020).

## Proposed outcome

- **O1.** A 3.11 project's final checks run on Python 3.11, with dependencies.
- **O2.** A patch pin whose minor is in the pin (3.12.4) runs the pinned 3.12.13, and the log and the gate evidence name both.
- **O3.** Another minor (3.9, 3.10, 3.15) or a malformed value fails before coding, naming 3.11, 3.12, 3.13, 3.14.
- **O4.** The checks never run on another Python without saying so, including one outside `requires-python`.

## Design

**Hub first:** `nix_provisioner.py` changes in the Factory hub (Factory #4106, which
holds the version rules), then is copied here byte for byte. The copy also brings the
hub's committed-flake code (#4091) if it is not here yet.

- Ranges: `toolchain.python: ">=3.11"` is malformed and refused. A `requires-python`
  range in `pyproject.toml` does not choose the interpreter (contract, else 3.13); the
  gate checks the interpreter against it (`pip._vendor.packaging`) before installing,
  and fails naming both.
- Patch pin: `coder.py` prints `python_version_note(env)` and records it in the gate
  results.
- Gate venv: when `VIRTUAL_ENV` is set, write its site-packages into a `.pth`
  file of the new venv.
- `coder.py`: at run start, for a nix `environment` in `gates.approved_plan`,
  call `generate_flake`; on `ProvisionError` end the run with the message.
  At gate time (1810) `ProvisionError` is a failed check, not a skip.

Risks: on 3.11 a wheel needing `libstdc++` or `libz` (numpy) may fail to import,
with a clear error. A project whose `requires-python` excludes 3.13 and that names no
version now fails its checks instead of passing on the wrong Python.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 3.11 runs | `nix develop` of a generated 3.11 flake with a dependency, through the gate script | pre-merge |
| O2 patch pin named | test: note in the log and the gate results | pre-merge |
| O3 clear early refusal | test of the coder check | pre-merge |
| O4 never another Python unsaid | tests: `requires-python` mismatch and gate-time error fail | pre-merge |

## Steps

1. Copy `core/nix_provisioner.py` from the hub after Factory #4106 merges -> verify by `cmp` with the hub file and `pytest tests/test_gate_runner_nix.py tests/test_nix_env_inference.py`.
   Deps: none
   Traps: byte-identical; no local edits.
   Skills: none
2. `agents/gate_runner.py:628-683`: `.pth` for `VIRTUAL_ENV` and the `requires-python` check -> verify by tests running the script against temp venvs, red first.
   Deps: none
   Traps: the script works on a temp copy, never the build.
   Skills: none
3. `agents/coder.py` (about 556-596 and 1774-1885): early check, no skip on `ProvisionError`, the note -> verify by tests, red first.
   Deps: 1
   Traps: complexity limits.
   Skills: none
4. `CHANGELOG.md` line under Unreleased.
   Deps: 1
   Traps: none
   Skills: none

## Tests

`pytest tests/test_gate_runner_nix.py tests/test_nix_env_inference.py`, ruff, and the O1 `nix develop` run.

## Rollback

Revert here and in the hub.

## Deviations

- The note and the refusal come from one helper, `python_stand_in` in `gate_runner.py`.
- No caller passes a nixpkgs revision: the flake and `python_version_note` both use the default pin.
- A `ProvisionError` for anything else (an unknown language, say) is now refused the same way.
- Codex round 1 fixes also change `cli/build_commands.py` (not in `files:`): it exits 1 on the
  new `environment_refused` result.
- The early check reads the plan's environment, not the approval snapshot, and runs again when
  a fresh build's planning ends.
- Limit: a fresh solo build plans and codes in one session, so its version is not known before
  it. The run then ends as failed (`environment_refused`) after the session.
- Limit: a generated flake that the build has committed counts as the repository's own and is
  not written again.
- `core/nix_env.py` also changes: it recognises our own untracked generated flake.

## Evidence

- 1: `cmp apps/backend/core/nix_provisioner.py <hub main 5e2c402b scripts/nix_provisioner.py>` → identical
- 2 red: `pytest tests/test_gate_runner_nix.py tests/test_nix_env_inference.py` → 6 failed, 109 passed (with the other gate test files)
- 2: `pytest tests/test_gate_runner_nix.py tests/test_nix_env_inference.py` → 115 passed (with the other gate test files)
- 3: `pytest tests/test_gate_runner_nix.py tests/test_nix_env_inference.py` → 115 passed
- 4: CHANGELOG.md
- O1: `nix develop` of a generated 3.11 flake, then the gate script with `requests` and `requires-python <3.12` → 3.11.15, 1 passed
- O2: `pytest tests/test_gate_runner_nix.py tests/test_nix_env_inference.py` → 115 passed
- O3: `pytest tests/test_gate_runner_nix.py tests/test_nix_env_inference.py` → 115 passed
- O4: `pytest tests/test_gate_runner_nix.py tests/test_nix_env_inference.py` → 115 passed

## Review triage

- codex-diff r1: 5 findings
- codex-diff r1 F1 [blocker] the note changed the outcome tokens => fixed (`pytest tests/test_gate_runner_nix.py` with the other gate test files → 122 passed)
- codex-diff r1 F2 [blocker] no early refusal without review => fixed (same run)
- codex-diff r1 F3 [blocker] a refusal did not fail the build => fixed (same run)
- codex-diff r1 F4 [blocker] a host build could be refused for Nix => fixed (same run)
- codex-diff r1 F5 [blocker] a cached result ignored the environment => fixed (same run)
- codex-diff r2: 4 findings
- codex-diff r2 F1 [blocker] a fresh solo build is refused late => rejected (limit: the version is not known before the session; `pytest tests/test_gate_runner_nix.py` shows the run still fails)
- codex-diff r2 F2 [blocker] a cached result ignored Nix or host => fixed (`pytest tests/test_gate_runner_nix.py` → 128 passed)
- codex-diff r2 F3 [blocker] the marker read the plan after the gates => fixed (same run)
- codex-diff r2 F4 [blocker] our own earlier flake was taken for the repository's => fixed (same run)
