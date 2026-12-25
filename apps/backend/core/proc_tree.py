"""Kill an agent subprocess together with everything it started (#2491)."""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
from pathlib import Path

_REAP_SECONDS = 5.0


def kill_descendants(proc: asyncio.subprocess.Process) -> None:
    """SIGKILL ``proc`` and its descendants while ``proc`` still runs.

    By parent id, not a new process group: a build stop signals the build's own
    group and must keep reaching these processes.
    """
    # shortcut: /proc only, and a process whose parent already exited is not
    # found; a cgroup per agent session is the upgrade.
    pid = proc.pid
    if proc.returncode is not None or not isinstance(pid, int) or pid <= 1:
        return
    found: set[int] = set()
    new = {pid}
    while new:  # stopped first, so nothing forks between the scan and the kill
        _signal(new, signal.SIGSTOP)
        found |= new
        new = {child for child, parent in _parents().items() if parent in found} - found
    _signal(found, signal.SIGKILL)


def _signal(pids: set[int], sig: signal.Signals) -> None:
    for pid in pids:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.kill(pid, sig)


def _parents() -> dict[int, int]:
    parents: dict[int, int] = {}
    for stat in Path("/proc").glob("[0-9]*/stat"):
        with contextlib.suppress(OSError, ValueError, IndexError):
            parents[int(stat.parent.name)] = int(
                stat.read_text().rsplit(")", 1)[1].split()[1]
            )
    return parents


async def kill_tree(proc: asyncio.subprocess.Process) -> None:
    """``kill_descendants``, then reap ``proc``.

    The wait is bounded: a process that was not found may hold the pipes open.
    """
    kill_descendants(proc)
    with contextlib.suppress(ProcessLookupError):
        proc.kill()
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(proc.wait(), _REAP_SECONDS)
