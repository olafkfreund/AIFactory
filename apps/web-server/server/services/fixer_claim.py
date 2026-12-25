"""One fixer per task, and no build beside it (#2489).

With the durable store the claim is a job-store row that expires unless its
holder renews it, so a dead replica blocks a task for ``TTL_SECONDS`` at most.
Without the store it is a set in this process and ends with it.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

_log = logging.getLogger(__name__)

TTL_SECONDS = 120.0
_RENEW_SECONDS = 30.0
# A fixer task still running after this is hung: cancel it, so the claim ends.
MAX_FIXER_SECONDS = 7200.0
# Strong references to running releases (#1484).
_RELEASES: set[asyncio.Task[None]] = set()


class FixerClaim:
    """A held claim. ``release`` it, or let a fixer task ``follow`` it."""

    def __init__(
        self,
        release: Callable[[], Awaitable[None]],
        renew: Callable[[], Awaitable[bool]] | None = None,
    ) -> None:
        self._release = release
        self._beat = asyncio.create_task(self._renew(renew)) if renew else None
        self.followed = False

    async def _renew(self, renew: Callable[[], Awaitable[bool]]) -> None:
        while True:
            await asyncio.sleep(_RENEW_SECONDS)
            try:
                if not await renew():
                    _log.warning("[fixer-claim] claim lost")
                    return
            except Exception:  # noqa: BLE001 - try again before it expires
                _log.warning("[fixer-claim] renew failed", exc_info=True)

    async def release(self) -> None:
        """End the claim, also when the caller is cancelled meanwhile."""
        if self._beat is not None:
            self._beat.cancel()
        await asyncio.shield(self._start_release())

    def _start_release(self) -> asyncio.Task[None]:
        release = asyncio.create_task(self._end())
        _RELEASES.add(release)
        release.add_done_callback(_RELEASES.discard)
        return release

    async def _end(self) -> None:
        try:
            await self._release()
        except Exception:  # noqa: BLE001 - the claim expires by itself
            _log.warning("[fixer-claim] release failed", exc_info=True)

    def follow(self, task: asyncio.Task[Any]) -> None:
        """Release when the fixer ``task`` ends; cancel it if it hangs."""
        self.followed = True
        hung = asyncio.get_running_loop().call_later(MAX_FIXER_SECONDS, task.cancel)

        def ended(_task: asyncio.Task[Any]) -> None:
            hung.cancel()
            if self._beat is not None:
                self._beat.cancel()
            self._start_release()

        task.add_done_callback(ended)
