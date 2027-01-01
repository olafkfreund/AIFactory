"""Try a git command again when the connection to the server failed (#2653, TFactory#2062)."""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable
from typing import Protocol, TypeVar

_log = logging.getLogger(__name__)
_WAITS = (2, 5)  # seconds before the second and the third try
_BUDGET = 30  # no new try later than this: callers hold a request open

# Only what the network or an overloaded server says. No access (401, 403), an
# unknown repository or branch and a refused push are answers, not failures.
_NETWORK_RE = re.compile(
    r"could not resolve (?:host|proxy)|failed to connect|couldn't connect"
    r"|connection (?:refused|reset|timed out|was reset|closed by)"
    r"|operation timed out"
    r"|temporary failure in name resolution|network is unreachable|no route to host"
    r"|requested url returned error: (?:429|5\d\d)|early eof|empty reply from server"
    r"|gnutls_handshake\(\) failed|gnutls recv error|ssl_error_syscall"
    r"|broken pipe|transfer closed with outstanding read data"
    r"|unexpected eof while reading|http/2 stream \d+ was not closed cleanly",
    re.IGNORECASE,
)


class _Result(Protocol):
    @property
    def returncode(self) -> int:
        """The exit code."""

    @property
    def stderr(self) -> str:
        """What git said."""


_R = TypeVar("_R", bound=_Result)


def is_network_error(text: str) -> bool:
    """True when git's message says that the connection failed."""
    return bool(_NETWORK_RE.search(text))


def retry_network(run: Callable[[], _R]) -> _R:
    """``run()``, at most three times while it fails on the network; the last result."""
    start = time.monotonic()
    result = run()
    for wait in _WAITS:
        stderr = result.stderr or ""
        if result.returncode == 0 or not is_network_error(stderr):
            break
        if time.monotonic() - start > _BUDGET:
            break
        # The address may hold a credential, so the message itself is not logged.
        _log.warning("git: the connection failed; trying again in %d s", wait)
        time.sleep(wait)
        result = run()
    return result
