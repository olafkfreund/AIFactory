---
status: approved
issue: 2668
tiers:
  1: "standard — local change of a cleanup path, with a regression test"
  2: "light — one test fixture, the parallel run is its check"
reviewers:
  - codex (diff)
files:
  - apps/web-server/server/rmux/session.py
  - tests/rmux/test_session.py
  - tests/helm/conftest.py
  - CHANGELOG.md
  - plan/2027-01-01-2668-session-cleanup.md
dependencies: []
---

# Plan: a closed terminal session leaves no process behind

## Why

A session's output goes through a named pipe. When nobody watched the session, its writer still waits for a reader
when the pipe is deleted, and waits for ever. TFactory#2073 fixed the same code.

Every pytest worker also runs `helm dep update` on the same chart folder, so `helm template` in another worker fails
while the folder is being replaced.
## Proposed outcome

- **O1.** After `reap_for_task`, no writer of the session's pipe is left.
- **O2.** The helm tests pass in a parallel run; the dependencies are fetched once per run.

## Design

Open the pipe for reading without blocking before the unlink and close it after it: a waiting writer gets through, finds
its input closed and ends. A missing pipe is ignored. Rejected: killing the writer by process id, which can hit another process.

The first worker fetches the chart dependencies under a file lock and writes the result to a marker of this test run; the
others wait and read it. Rejected: a fixed order of workers, which makes the run slower.
## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 no writer is left | `tests/rmux/test_session.py` | pre-merge |
| O2 helm tests pass in parallel | `pytest tests/helm -n 20`, three times | pre-merge |

## Steps

1. `apps/web-server/server/rmux/session.py` (`reap_for_task`): reader around the unlink → test with a waiting writer.
   Deps: none. Traps: cleanup never raises. Skills: none
2. `tests/helm/conftest.py` (`_chart_deps_pulled`): lock and marker → parallel run.
   Deps: none. Traps: a run without xdist works as before. Skills: none

## Tests

`pytest tests/rmux tests/helm`, then the full suite.

## Rollback

Revert the commit.

## Deviations

- `tests/test_worktree_cleanup.py` is changed too: it replaced `shutil.rmtree` for everybody, so it failed when an earlier
  test had left a GitHub token in the environment.

## Evidence

- 1: `pytest tests/rmux/test_session.py` → 13 passed
- 1 red: same command before the fix → 1 failed, the writer was still there
- O1: same test
- 2: `pytest tests/helm -n 20` → 241 passed, three times
- 2 red: same command before the fix → 10 failed, then 1 failed
- O2: same runs

## Review triage

- codex-diff r1: 4 findings
- codex-diff r1 F1 [blocker] a writer that starts after the unlink makes a regular file => rejected: it does so today as well; it ends by itself and leaves an empty file
- codex-diff r1 F2 [blocker] a helm test that does not use the fixture can still render too early => fixed (tests/helm/conftest.py)
- codex-diff r1 F3 the process check needs /proc => rejected: the service and its tests run on Linux only
- codex-diff r1 F4 fcntl is missing on Windows => rejected: the service and its tests run on Linux only
