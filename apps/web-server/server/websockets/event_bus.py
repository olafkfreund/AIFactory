"""Cross-replica event bus for the WebSocket layer (Epic #35 #40 PR-1).

Wraps the in-process client registry + delivery loop with an optional
Redis pub/sub bridge so events fired on one replica reach WebSocket
clients connected to any other replica.

## Optional Redis

When ``settings.REDIS_URL`` is empty the bus is a thin in-process
shim: ``publish_event`` directly calls ``deliver_local``. This is the
laptop / dev / single-replica default.

When ``settings.REDIS_URL`` is set, ``publish_event`` ALSO publishes a
JSON envelope to ``settings.REDIS_CHANNEL``. A background subscriber
task on each replica receives those envelopes and dispatches them
into the local delivery loop — except for envelopes it published
itself (echo-suppressed by ``source_replica_id``).

Local delivery is **synchronous and independent of Redis**: own
replica's clients always receive own-replica events even during a
Redis outage. The cost is that other replicas' clients miss events
fired during the outage (at-most-once, no replay) — matches WS
semantics already.

After a publish that cannot reach Redis, ``publish_event`` stops waiting
for it: it tries again in a background task, at most one at a time and
after a pause, until Redis answers. The subscriber does not affect this.

## Module surface (used by ``events.py`` + ``main.py``)

- ``self_replica_id`` — UUID generated once at import, used for echo
  suppression and logged at startup so operators can correlate Redis
  traffic to specific pod instances
- ``Scope`` — tagged union of ``BroadcastScope`` / ``UserScope`` /
  ``OrgScope``; mirrors the three existing public functions in
  ``events.py``
- ``register_client`` / ``unregister_client`` / ``update_client_orgs``
  — connection registry, moved from ``events.py``
- ``ConnectedClient`` / ``_clients`` / ``active_connections`` —
  registry storage, also moved
- ``publish_event(scope, type, payload)`` — hot path
- ``deliver_local(scope, type, payload)`` — local-only delivery
- ``start_redis_subscriber()`` / ``stop_redis_subscriber()`` —
  lifecycle hooks called by ``main.py`` ``lifespan``
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from fastapi import WebSocket

from server.tenancy import current_request_tenant, multi_tenant_enabled, tenant_matches
from server.websockets.task_access import _project_authorized

from ..config import get_settings

logger = logging.getLogger(__name__)

# One UUID per app-instance. Stable for the process lifetime; new on
# every pod restart. Logged at startup by the lifespan hook.
self_replica_id: str = str(uuid.uuid4())

# Envelope wire-format version. Bump when adding fields that older
# readers shouldn't silently ignore. Older readers logged a warning
# and skip on mismatch.
ENVELOPE_VERSION = 1
PROJECT_TENANT_FIELD = "_project_tenant_id"

# ---------------------------------------------------------------------------
# Client registry (moved from events.py — unchanged shape)
# ---------------------------------------------------------------------------


@dataclass
class ConnectedClient:
    """A connected WebSocket client with optional identity."""

    websocket: WebSocket
    user_id: str | None = None
    org_ids: set[str] = field(default_factory=set)
    key_org_id: str | None = None
    principal: dict[str, Any] | None = None
    tenant_id: str | None = None


_clients: dict[WebSocket, ConnectedClient] = {}

# Legacy set kept for backward compat with any code that imported
# ``active_connections`` directly from events.py before this refactor.
active_connections: set[WebSocket] = set()


def register_client(ws: WebSocket, user_info: dict | None) -> ConnectedClient:
    """Register a new client connection.

    Called by the WS endpoint after authentication. ``user_info`` is
    the dict returned by ``authenticate_websocket`` (None for legacy
    bearer-token connections).
    """
    client = ConnectedClient(
        websocket=ws,
        user_id=user_info["id"] if user_info else None,
        key_org_id=(user_info or {}).get("org_id"),
        principal=user_info,
        tenant_id=current_request_tenant(),
    )
    _clients[ws] = client
    active_connections.add(ws)
    return client


def unregister_client(ws: WebSocket) -> None:
    """Remove a client connection."""
    _clients.pop(ws, None)
    active_connections.discard(ws)


def update_client_orgs(user_id: str, org_ids: set[str]) -> None:
    """Update the org memberships for all connections of a given user.

    Call this after the user's org memberships change so routing
    reflects the new state.
    """
    for client in _clients.values():
        if client.user_id == user_id:
            client.org_ids = org_ids


# ---------------------------------------------------------------------------
# Scope tagged union (mirrors the three public functions in events.py)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class BroadcastScope:
    """Legacy envelope scope, delivered only to service clients."""


@dataclass(frozen=True)
class UserScope:
    """Send only to clients matching ``user_id``. Mirrors
    ``send_to_user``."""

    user_id: str


@dataclass(frozen=True)
class OrgScope:
    """Send to org members, org-bound keys, and service clients."""

    org_id: str


Scope = BroadcastScope | UserScope | OrgScope


def _payload_org(payload: dict[str, Any]) -> str | None:
    org: str | None = payload.get("org_id")
    data = payload.get("data")
    nested: str | None = data.get("org_id") if isinstance(data, dict) else None
    return org or nested


def event_project_id(payload: dict[str, Any]) -> str | None:
    # Task notifications carry the project in their data object.
    candidates = (
        (payload, payload.get("data")) if multi_tenant_enabled() else (payload,)
    )
    for candidate in candidates:
        if not isinstance(candidate, dict):
            continue
        project_id = candidate.get("projectId") or candidate.get("project_id")
        if isinstance(project_id, str) and project_id:
            return project_id
        task_id = candidate.get("taskId") or candidate.get("task_id")
        if isinstance(task_id, str) and ":" in task_id:
            return task_id.partition(":")[0] or None
    return None


def _may_receive(
    client: ConnectedClient, scope: Scope, payload: dict[str, Any], tenant_scoped: bool
) -> bool:
    if tenant_scoped and (
        PROJECT_TENANT_FIELD not in payload
        or not tenant_matches(payload[PROJECT_TENANT_FIELD], client.tenant_id)
    ):
        return False
    if isinstance(scope, UserScope):
        return client.user_id == scope.user_id and (
            client.key_org_id is None or _may_receive_org(client, _payload_org(payload))
        )
    if isinstance(scope, OrgScope):
        return _may_receive_org(client, scope.org_id or None)
    return isinstance(scope, BroadcastScope) and _may_receive_org(client, None)


def _may_receive_org(client: ConnectedClient, org: str | None) -> bool:
    if (
        client.principal
        and client.principal.get("is_legacy_shared_token")
        and get_settings().LEGACY_SHARED_TOKEN_FULL_ACCESS
    ):
        return True
    # Key rule first: an org-bound key with no owner must not pass as a service client.
    if client.key_org_id is not None:
        # Also needs live membership: a failed lookup or a removed owner gets nothing.
        return org is not None and org == client.key_org_id and org in client.org_ids
    if client.user_id is None:
        return True
    return org is not None and org in client.org_ids


# ---------------------------------------------------------------------------
# Envelope serialization
# ---------------------------------------------------------------------------


def _serialize_envelope(scope: Scope, event_type: str, payload: dict) -> str:
    """Build the JSON envelope published to Redis."""
    if isinstance(scope, BroadcastScope):
        scope_obj: dict = {"kind": "broadcast"}
    elif isinstance(scope, UserScope):
        scope_obj = {"kind": "user", "user_id": scope.user_id}
    elif isinstance(scope, OrgScope):
        scope_obj = {"kind": "org", "org_id": scope.org_id}
    else:
        raise TypeError(f"Unknown scope type: {type(scope)!r}")

    envelope: dict = {
        "v": ENVELOPE_VERSION,
        "source": self_replica_id,
        "scope": scope_obj,
        "type": event_type,
        "payload": payload,
    }

    # Additive trace context (Epic #35 #42 PR-1). Older subscribers
    # ignore this field; OTel-aware subscribers extract it to create
    # a child ``event_bus.deliver`` span on the receiving replica.
    # Backward-compatible — no envelope version bump.
    _tp = _try_traceparent()
    if _tp:
        envelope["trace"] = {"traceparent": _tp, "tracestate": ""}

    return json.dumps(envelope)


def _try_traceparent() -> str | None:
    """Pull the W3C traceparent for the current span. Failure-safe:
    OTel-not-installed or no-active-span → None."""
    try:
        from ..observability.tracing import get_current_traceparent

        return get_current_traceparent()
    except Exception:
        return None


def _parse_envelope(raw: bytes | str) -> tuple[str, Scope, str, dict] | None:
    """Parse a Redis envelope, returning ``(source, scope, type, payload)``.

    Returns ``None`` for envelopes that should be skipped (wrong version,
    malformed JSON, unknown scope kind). The caller has already decoded
    Redis' message-type framing.
    """
    try:
        obj = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        logger.warning(
            "Dropped malformed event-bus envelope (first 200B): %r",
            (raw[:200] if isinstance(raw, (bytes, str)) else raw),
        )
        return None

    if not isinstance(obj, dict):
        logger.warning("Dropped non-object event-bus envelope: %r", obj)
        return None

    version = obj.get("v")
    if version != ENVELOPE_VERSION:
        logger.warning(
            "Dropped event-bus envelope with unknown version %r (expected %d)",
            version,
            ENVELOPE_VERSION,
        )
        return None

    source = obj.get("source")
    scope_raw = obj.get("scope")
    event_type = obj.get("type")
    payload = obj.get("payload", {})

    if not isinstance(source, str) or not isinstance(event_type, str):
        logger.warning("Dropped event-bus envelope missing source/type: %r", obj)
        return None

    if not isinstance(scope_raw, dict):
        logger.warning("Dropped event-bus envelope with non-object scope: %r", obj)
        return None

    kind = scope_raw.get("kind")
    if kind == "broadcast":
        scope: Scope = BroadcastScope()
    elif kind == "user" and isinstance(scope_raw.get("user_id"), str):
        scope = UserScope(user_id=scope_raw["user_id"])
    elif kind == "org" and isinstance(scope_raw.get("org_id"), str):
        scope = OrgScope(org_id=scope_raw["org_id"])
    else:
        logger.warning(
            "Dropped event-bus envelope with unknown scope kind: %r", scope_raw
        )
        return None

    return source, scope, event_type, payload


# ---------------------------------------------------------------------------
# Local delivery (the in-process loop — runs in BOTH modes)
# ---------------------------------------------------------------------------


async def deliver_local(scope: Scope, event_type: str, payload: dict) -> None:
    """Deliver an event to local clients matching ``scope``.

    Project events enforce the socket's tenant before scope or role checks.
    """
    project_id = event_project_id(payload)
    tenant_scoped = project_id is not None and multi_tenant_enabled()
    public_payload = {
        key: value for key, value in payload.items() if key != PROJECT_TENANT_FIELD
    }
    message = json.dumps({"type": event_type, "payload": public_payload})
    disconnected: list[WebSocket] = []

    targets = [
        (ws, client)
        for ws, client in list(_clients.items())
        if _may_receive(client, scope, payload, tenant_scoped)
    ]

    task_id = payload.get("taskId") or payload.get("task_id")
    if not project_id and isinstance(task_id, str):
        project_id = task_id.partition(":")[0]
    for ws, client in targets:
        if project_id:
            if not client.principal and not get_settings().DISABLE_AUTH:
                continue
            if client.principal and not await _project_authorized(
                client.principal,
                project_id,
                tenant=client.tenant_id if tenant_scoped else None,
            ):
                continue
        try:
            await ws.send_text(message)
        except Exception:
            disconnected.append(ws)

    for ws in disconnected:
        unregister_client(ws)


# ---------------------------------------------------------------------------
# Publish (the hot path called from events.py shims)
# ---------------------------------------------------------------------------


async def publish_event(scope: Scope, event_type: str, payload: dict) -> None:
    """Deliver to local clients immediately, then publish to Redis if configured.

    Local delivery happens FIRST and synchronously. A Redis outage
    only affects cross-replica delivery, never own-replica delivery —
    that's the whole point of the layered model.

    Redis publishes are wrapped in try/except so a transient Redis
    hiccup never raises into the caller. While Redis is marked down the
    caller does not wait for it: after a pause one background task
    publishes, and its success marks Redis up again (#2543).
    """
    global _redis_probe
    await deliver_local(scope, event_type, payload)

    try:
        # Inside the try: a URL without a scheme raises here, not on publish.
        redis_client = _get_redis_publisher()
        if redis_client is None:
            return  # in-process-only mode
        settings = get_settings()
        envelope = _serialize_envelope(scope, event_type, payload)
        if not _redis_is_down:
            await _send_to_redis(redis_client, settings.REDIS_CHANNEL, envelope)
        elif time.monotonic() >= _redis_retry_at and (
            _redis_probe is None or _redis_probe.done()
        ):
            _redis_probe = asyncio.create_task(
                _send_to_redis(redis_client, settings.REDIS_CHANNEL, envelope)
            )
    except Exception:
        logger.debug("Failed to publish event %r to Redis", event_type, exc_info=True)


async def _send_to_redis(redis_client: Any, channel: str, envelope: str) -> None:
    # Imported here like the other redis imports: only needed with a Redis URL.
    from redis.exceptions import MaxConnectionsError, ResponseError

    try:
        await redis_client.publish(channel, envelope)
    except MaxConnectionsError:  # our own pool is full: says nothing about Redis
        logger.debug("No free Redis connection for a publish", exc_info=True)
        return
    except ResponseError:  # Redis answered: reachable, only this event is lost
        logger.debug("Redis refused a publish", exc_info=True)
    except Exception:  # noqa: BLE001 - fan-out is best-effort
        _mark_redis_down()
        return
    _mark_redis_up()


def _mark_redis_down() -> None:
    """Call from an ``except`` block. Warns only on the change to down."""
    global _redis_is_down, _redis_retry_at
    _redis_retry_at = time.monotonic() + _REDIS_RETRY_PAUSE
    if _redis_is_down:
        logger.debug("Redis is still unreachable", exc_info=True)
        return
    _redis_is_down = True
    logger.warning(
        "Redis is unreachable: events reach only this replica's clients until it is back",
        exc_info=True,
    )


def _mark_redis_up() -> None:
    global _redis_is_down
    if _redis_is_down:
        _redis_is_down = False
        logger.info("Redis is back: reachable again")


# ---------------------------------------------------------------------------
# Redis lifecycle (subscriber + publisher)
# ---------------------------------------------------------------------------

_redis_publisher = None  # type: ignore[assignment]
_redis_subscriber_task: asyncio.Task | None = None
_RECONNECT_BACKOFF_MIN = 1.0
_RECONNECT_BACKOFF_MAX = 30.0
_REDIS_RETRY_PAUSE = 5.0
_redis_is_down = False
_redis_retry_at = 0.0
_redis_probe: asyncio.Task[None] | None = None
_redis_subscription_lost = False  # logging only; never gates publishing


def _get_redis_publisher():
    """Return the cached publisher connection, or None when not configured.

    The publisher is created lazily on first publish so unit tests that
    don't exercise Redis don't need to mock anything.
    """
    global _redis_publisher
    settings = get_settings()
    if not settings.REDIS_URL:
        return None
    if _redis_publisher is None:
        import redis.asyncio as redis_asyncio

        _redis_publisher = redis_asyncio.from_url(
            settings.REDIS_URL, decode_responses=True
        )
    return _redis_publisher


async def start_redis_subscriber() -> None:
    """Start the background subscriber task.

    Called from ``main.py`` app lifespan when ``REDIS_URL`` is set.
    Safe to call when ``REDIS_URL`` is unset — becomes a no-op so
    callers don't have to gate on the setting themselves.
    """
    global _redis_subscriber_task
    settings = get_settings()
    if not settings.REDIS_URL:
        return
    if _redis_subscriber_task is not None and not _redis_subscriber_task.done():
        return  # already running
    _redis_subscriber_task = asyncio.create_task(
        _subscriber_loop(), name="event-bus-redis-subscriber"
    )
    logger.info(
        "Redis pub/sub subscriber started — replica %s on channel %r",
        self_replica_id,
        settings.REDIS_CHANNEL,
    )


async def stop_redis_subscriber() -> None:
    """Stop the subscriber task and close the publisher connection."""
    global _redis_subscriber_task, _redis_publisher, _redis_probe, _redis_is_down
    global _redis_subscription_lost
    if _redis_probe is not None:
        _redis_probe.cancel()
        await asyncio.wait([_redis_probe])  # finished before the client closes
        _redis_probe = None
    _redis_is_down = False
    _redis_subscription_lost = False
    if _redis_subscriber_task is not None:
        _redis_subscriber_task.cancel()
        try:
            await _redis_subscriber_task
        except (asyncio.CancelledError, Exception) as exc:  # noqa: BLE001 - best-effort shutdown; log and degrade
            logger.debug("Redis subscriber task teardown raised %s", exc, exc_info=True)
        _redis_subscriber_task = None
    if _redis_publisher is not None:
        try:
            await _redis_publisher.close()
        except Exception:  # noqa: BLE001 - best-effort shutdown; log and degrade
            logger.debug("Redis publisher close failed during shutdown", exc_info=True)
        _redis_publisher = None


async def _subscriber_loop() -> None:
    """Long-running subscriber task with reconnect-with-backoff.

    Same backoff policy on startup-unreachable and mid-session drops:
    1s → 30s, capped. Each successful connection resets the backoff.
    """
    global _redis_subscription_lost
    import redis.asyncio as redis_asyncio

    settings = get_settings()
    backoff = _RECONNECT_BACKOFF_MIN

    while True:
        try:
            client = redis_asyncio.from_url(settings.REDIS_URL, decode_responses=True)
            pubsub = client.pubsub()
            await pubsub.subscribe(settings.REDIS_CHANNEL)
            backoff = _RECONNECT_BACKOFF_MIN  # reset after a healthy connect
            logger.info("Subscribed to Redis channel %r", settings.REDIS_CHANNEL)
            if _redis_subscription_lost:
                _redis_subscription_lost = False
                logger.info("Redis subscription restored")

            async for message in pubsub.listen():
                if message.get("type") != "message":
                    continue
                await _dispatch_envelope(message.get("data"))

        except asyncio.CancelledError:
            raise
        except Exception:
            if not _redis_subscription_lost:
                _redis_subscription_lost = True
                logger.warning(
                    "Redis subscription lost: events from other replicas are "
                    "not received until it is restored",
                    exc_info=True,
                )
            logger.debug("Redis subscriber reconnecting in %.1fs", backoff)
            try:
                await asyncio.sleep(backoff)
            except asyncio.CancelledError:
                raise
            backoff = min(backoff * 2, _RECONNECT_BACKOFF_MAX)


async def _dispatch_envelope(raw: bytes | str | None) -> None:
    """Parse an envelope and dispatch to local delivery if it's not ours.

    When the envelope carries a ``trace.traceparent`` (Epic #35 #42 PR-1),
    open a child ``event_bus.deliver`` span linked to the publisher's
    span so the cross-replica delivery shows up in the parent trace.
    """
    if raw is None:
        return
    parsed = _parse_envelope(raw)
    if parsed is None:
        return
    source, scope, event_type, payload = parsed
    if source == self_replica_id:
        return  # echo from our own publish; deliver_local already ran

    traceparent = _extract_traceparent_from_raw(raw)
    if traceparent:
        await _dispatch_with_trace_context(
            traceparent,
            scope,
            event_type,
            payload,
        )
    else:
        await deliver_local(scope, event_type, payload)


def _extract_traceparent_from_raw(raw: bytes | str) -> str | None:
    """Pull ``trace.traceparent`` out of the envelope without disturbing
    the existing ``_parse_envelope`` contract.

    Older envelopes (without trace) → None. Malformed envelopes are
    already rejected upstream by ``_parse_envelope``; this is a cheap
    re-parse of an already-validated payload.
    """
    try:
        obj = json.loads(raw)
        trace = obj.get("trace")
        if isinstance(trace, dict):
            tp = trace.get("traceparent")
            if isinstance(tp, str) and tp:
                return tp
    except Exception:  # noqa: BLE001 - malformed frame; trace extraction is best-effort
        logger.debug("Failed to extract traceparent from event frame", exc_info=True)
    return None


async def _dispatch_with_trace_context(
    traceparent: str,
    scope: Scope,
    event_type: str,
    payload: dict,
) -> None:
    """Open a child ``event_bus.deliver`` span linked to the
    publisher's span via the W3C TraceContext propagator, then run
    local delivery inside that span.

    Failure-safe: if OTel isn't installed or propagation fails,
    falls back to plain ``deliver_local`` so cross-replica delivery
    never breaks just because tracing is misconfigured.
    """
    try:
        from opentelemetry import context as otel_context
        from opentelemetry import trace
        from opentelemetry.propagators.textmap import DefaultGetter
        from opentelemetry.trace.propagation.tracecontext import (
            TraceContextTextMapPropagator,
        )

        propagator = TraceContextTextMapPropagator()
        carrier = {"traceparent": traceparent}
        ctx = propagator.extract(carrier, getter=DefaultGetter())

        token = otel_context.attach(ctx)
        try:
            tracer = trace.get_tracer("aifactory.event_bus")
            with tracer.start_as_current_span("event_bus.deliver") as span:
                span.set_attribute("event_bus.type", event_type)
                span.set_attribute("event_bus.scope", type(scope).__name__)
                await deliver_local(scope, event_type, payload)
        finally:
            otel_context.detach(token)
    except Exception:
        # Tracing must never break delivery.
        await deliver_local(scope, event_type, payload)
