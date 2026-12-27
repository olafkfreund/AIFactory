---
status: approved
issue: 2494
author: Olaf Krasicki-Freund
---

# Intent: Stop ends the run, whatever a detached process does

Decided by the manager on the owner's pre-approval of 2026-12-23.

## Problem

Confirmed by test on `dev` (d0d1580c) with a real shell process whose child
keeps the output pipe open. The result depends on the asyncio loop.

- Standard asyncio loop: `stop_task` sends SIGKILL and then waits with no
  limit. Stop hangs for as long as the child lives. Logs, plan status, clean-up,
  credential release and the job row all wait with it.
- uvloop, which the shipped server runs (`uvicorn[standard]`,
  `requirements.lock`): `wait()` returns at process exit, so Stop does not hang.
  But the output readers stay alive as long as the child, and a child in the
  build's own group that ignores SIGTERM is never killed.
- Both loops: the monitor of a stopped non-Claude build starts it again with
  the fallback model. A forced Recover does the same.
- Stop does not start the next queued build when the monitor drained while the
  stopped run still held its slot (a race; reproduced).
- A durable start that is cancelled half way leaves its job row `running`
  (reproduced). The row holds a slot and refuses a new Start until restart.

## Proposed outcome

- **O1.** Stop returns within a known time (at most about 10 s plus its own
  writes) and writes logs, plan status, clean-up, credential release and the job
  row, on both loops. A queued build then starts.
- **O2.** A stopped or recovered run starts no further step, and its monitor and output
  readers end with the Stop.
- **O3.** The other kill-then-wait sites with the same fault are bounded.
- **O4.** A cancelled durable start leaves no `running` row behind.

## Affected users and systems

Anyone who stops or recovers a task. The web server and the GitHub runner.

## Constraints

No new dependency, setting, table or service. Reuse the existing bounded-stop
and process-tree code. A second Start must stay safe.

## Open questions

None. Settled by the manager:

- A detached process is not hunted down. This includes the usual case: the
  build ends on SIGTERM, so a child in its own session is re-parented before we
  could find it, and it survives the Stop. Catching it needs a cgroup per
  session and stays out.
- A build that ends on its own while a detached process holds the pipes is not
  in this issue (no kill is involved).
