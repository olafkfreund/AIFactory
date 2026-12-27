---
status: approved
issue: 2514
author: olafkfreund
---

# Intent: a Stop during an automatic retry ends the retry too

## Problem

A run that fails can be retried by the server itself, with a fallback model
or with another profile. A Stop that arrives while that retry is starting
stops the old process. The retry then starts a new one and records it as the
running task. The agent keeps working on a task the person has stopped, and
keeps spending. Reproduced on `dev` and on `dev` plus #2494 with short local
processes, for both kinds of retry. #2494 only checks before the retry is
called, so a Stop that arrives inside the retry is still missed.

The profile retry also never closes its end of the pseudo-terminal, so each
such retry leaves one file descriptor open in the web server.

## Proposed outcome

- **O1.** After a Stop no retry process of that run is started.
- **O2.** A retry process that was starting when Stop arrived is ended, and
  the task is not listed as running.
- **O3.** A retry leaves no file descriptor open in the web server.
- **O4.** A spec creation stopped during its retry does not chain into a
  build.

## Affected users and systems

People who press Stop (or Recover) on a task. The web server's process
monitor and its two retry functions.

## Constraints

- Lands after #2494, which changes the same code and adds the
  `stopped_by_user` mark this change reads.
- A run that was not stopped is retried as today.
- No new setting, table, service or dependency.

## Open questions

None. Decided by the manager on the owner's pre-approval of 2026-12-23:

- The two first-start paths (`agent_service.py`, `agent_spec_creation.py`)
  also never close the terminal's master end. This is not the retry path, so
  it is left for a follow-up issue.
- Not covered: the monitor's two chained starts (the build after spec
  creation, and auto-continuation). Both take the task out of
  `running_tasks` before `start_task_execution`, so a Stop during that call
  finds nothing to stop and the next process still starts. These are not
  retries and the code is older than this change. Found by reading, not
  reproduced. Left for the same follow-up issue or its own.
