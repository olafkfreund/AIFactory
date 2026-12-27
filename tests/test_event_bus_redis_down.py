"""#2543: an unreachable Redis must not make every published event wait."""

import asyncio
import logging
import socket
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from redis.exceptions import MaxConnectionsError, ResponseError

_WEB_SERVER = Path(__file__).parent.parent / "apps" / "web-server"
if str(_WEB_SERVER) not in sys.path:
    sys.path.insert(0, str(_WEB_SERVER))

from server.config import get_settings
from server.websockets import event_bus

pytestmark = pytest.mark.asyncio


@pytest.fixture
def bus(monkeypatch):
    """Fresh bus state (the names do not exist before the fix)."""
    for name, value in (
        ("_redis_publisher", None),
        ("_redis", getattr(event_bus, "_RedisState", SimpleNamespace)()),
        ("_redis_subscriber_task", None),
        ("_clients", {}),
    ):
        monkeypatch.setattr(event_bus, name, value, raising=False)
    return event_bus


class _Page:
    def __init__(self):
        self.got = 0

    async def send_text(self, message):
        self.got += 1


class _Redis:
    """Redis stand-in: while down, a publish takes a while and then fails."""

    def __init__(self):
        self.down = True
        self.calls = 0
        self.sent = 0

    async def publish(self, channel, message):
        self.calls += 1
        if self.down:
            await asyncio.sleep(0.2)
            raise ConnectionError("unreachable")
        self.sent += 1


async def _publish(bus):
    started = time.monotonic()
    # bounded: old code awaits a hung publish for ever
    await asyncio.wait_for(bus.publish_event(bus.BroadcastScope(), "t", {}), 2)
    return time.monotonic() - started


async def test_black_hole_address_delays_only_the_first_event(bus, monkeypatch):
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(100)  # accepts, never answers
    port = listener.getsockname()[1]
    monkeypatch.setattr(
        get_settings(),
        "REDIS_URL",
        f"redis://127.0.0.1:{port}/0?socket_timeout=0.3&socket_connect_timeout=0.3",
    )
    page = _Page()
    bus.register_client(page, {})
    try:
        await _publish(bus)
        later = [await _publish(bus) for _ in range(5)]
    finally:
        await bus.stop_redis_subscriber()
        listener.close()

    assert max(later) < 0.1
    assert page.got == 6


async def test_outage_is_logged_once_and_recovery_once(bus, monkeypatch, caplog):
    redis = _Redis()
    monkeypatch.setattr(bus, "_get_redis_publisher", lambda: redis)
    monkeypatch.setattr(bus, "_REDIS_RETRY_PAUSE", 60.0, raising=False)
    page = _Page()
    bus.register_client(page, {})

    async def burst():
        assert max([await _publish(bus) for _ in range(4)]) < 0.1
        await asyncio.sleep(0.3)  # let any background attempt finish

    with caplog.at_level(logging.INFO, logger=bus.logger.name):
        await _publish(bus)  # fails, marks Redis down
        await burst()
        assert redis.calls == 1  # no attempt during the pause
        bus._redis.retry_at = 0.0  # the pause is over
        await burst()
        assert redis.calls == 2  # one attempt, not four; it fails too
        await burst()
        assert redis.calls == 2  # the failure started a new pause

        redis.down = False
        bus._redis.retry_at = 0.0
        await _publish(bus)  # carried by the background attempt
        await asyncio.sleep(0.3)
        await _publish(bus)  # back to publishing directly

    assert page.got == 15
    assert redis.sent == 2
    messages = [r.getMessage() for r in caplog.records]
    assert sum("Redis is unreachable" in m for m in messages) == 1
    assert sum("Redis is back" in m for m in messages) == 1


@pytest.mark.parametrize(
    "error",
    [ResponseError("NOPERM"), MaxConnectionsError("Too many connections")],
    ids=["refused", "pool full"],
)
async def test_a_refused_publish_does_not_stop_publishing(bus, monkeypatch, error):
    class Refuses:
        calls = 0

        async def publish(self, channel, message):
            self.calls += 1
            raise error

    redis = Refuses()
    monkeypatch.setattr(bus, "_get_redis_publisher", lambda: redis)
    await _publish(bus)
    await _publish(bus)

    assert redis.calls == 2
    assert not bus._redis.is_down


async def test_subscriber_failure_does_not_stop_publishing(bus, monkeypatch, caplog):
    attempts = []
    recovered = asyncio.Event()

    class PubSub:
        async def subscribe(self, channel):
            attempts.append(channel)
            if len(attempts) < 3 or not recovered.is_set():
                raise ConnectionError("dropped")

        async def listen(self):
            await asyncio.Event().wait()
            yield

    class Client:
        def pubsub(self):
            return PubSub()

    redis = _Redis()
    redis.down = False
    monkeypatch.setattr("redis.asyncio.from_url", lambda *a, **k: Client())
    monkeypatch.setattr(get_settings(), "REDIS_URL", "redis://stand-in")
    monkeypatch.setattr(bus, "_get_redis_publisher", lambda: redis)
    monkeypatch.setattr(bus, "_RECONNECT_BACKOFF_MIN", 0.01)
    monkeypatch.setattr(bus, "_RECONNECT_BACKOFF_MAX", 0.01)

    with caplog.at_level(logging.INFO, logger=bus.logger.name):
        await bus.start_redis_subscriber()
        await asyncio.sleep(0.1)  # several failed attempts
        await _publish(bus)
        assert redis.sent == 1
        recovered.set()
        await asyncio.sleep(0.1)
        redis_publisher_lines = [
            r.getMessage() for r in caplog.records if "Redis is " in r.getMessage()
        ]
        await bus.stop_redis_subscriber()

    assert len(attempts) > 2
    assert redis_publisher_lines == []
    messages = [r.getMessage() for r in caplog.records]
    assert sum("subscription lost" in m for m in messages) == 1
    assert sum("subscription restored" in m for m in messages) == 1


async def test_shutdown_cancels_the_background_attempt(bus, monkeypatch):
    class Hangs:
        async def publish(self, channel, message):
            await asyncio.Event().wait()

    monkeypatch.setattr(bus, "_get_redis_publisher", lambda: Hangs())
    bus._redis.is_down = True
    await _publish(bus)
    probe = bus._redis.probe
    await asyncio.sleep(0)
    await bus.stop_redis_subscriber()

    assert probe.cancelled()  # finished by the time stop returns
    assert not bus._redis.is_down


@pytest.mark.parametrize(
    ("error", "still_down"),
    [(ResponseError("NOPERM"), False), (MaxConnectionsError("full"), True)],
    ids=["refused", "pool full"],
)
async def test_an_answer_ends_the_outage_a_full_pool_does_not(
    bus, monkeypatch, error, still_down
):
    class Refuses:
        async def publish(self, channel, message):
            raise error

    monkeypatch.setattr(bus, "_get_redis_publisher", lambda: Refuses())
    bus._redis.is_down = True
    await _publish(bus)
    await bus._redis.probe
    assert bus._redis.is_down is still_down


async def test_an_event_during_shutdown_starts_no_new_attempt(bus, monkeypatch):
    started = []

    class Hangs:
        async def publish(self, channel, message):
            started.append(message)
            await asyncio.Event().wait()

    monkeypatch.setattr(bus, "_get_redis_publisher", lambda: Hangs())
    bus._redis.is_down = True
    await _publish(bus)
    await asyncio.sleep(0)
    probe = bus._redis.probe
    late = []
    # Runs after the attempt has ended and before stop goes on.
    probe.add_done_callback(
        lambda _t: late.append(asyncio.ensure_future(_publish(bus)))
    )
    await bus.stop_redis_subscriber()
    await late[0]
    await asyncio.sleep(0)
    assert len(started) == 1
