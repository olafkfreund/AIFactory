"""Best-effort, redacted JSONL transcript for one process run."""

import json
import math
import os
import re
import threading
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import ClassVar

from factory_common.secrets import SECRET_PATTERNS, redact

MAX_BYTES = 64 * 1024 * 1024
MIN_SECRET_LENGTH = 8
_SECRET_NAMES = ("TOKEN", "KEY", "SECRET", "PASSWORD")
# The hub's rule; no private-key pattern of our own.
_PRIVATE_KEY = next(p.regex for p in SECRET_PATTERNS if p.name == "private-key-block")
# #2054: Anthropic-style keys; the hub secrets table does not cover them yet.
_ANTHROPIC_KEY = re.compile(r"sk-ant-[A-Za-z0-9_-]{10,}")
_LOCK = threading.RLock()


class _State:
    path: Path | None = None
    stopped = False
    tools: ClassVar[dict[str, str]] = {}


def _mask_spans(text: str, secrets: list[str]) -> str:
    """Mask keys and secret values, every match read from the original text.

    Masking one first can damage what another has to match.
    """
    patterns = [_PRIVATE_KEY, _ANTHROPIC_KEY]
    patterns += [re.compile(re.escape(secret)) for secret in secrets]
    out, end = [], 0
    for start, stop in sorted(m.span() for p in patterns for m in p.finditer(text)):
        if start >= end:
            out += [text[end:start], "***REDACTED***"]
        end = max(end, stop)
    return "".join(out) + text[end:]


def _clean(value: object, secrets: list[str]) -> object:
    if isinstance(value, str):
        return redact(_mask_spans(value, secrets))
    if value is None or isinstance(value, bool | int):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, dict):
        return {_clean(str(k), secrets): _clean(v, secrets) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_clean(item, secrets) for item in value]
    return _clean(str(value), secrets)


def start(spec_dir: Path) -> None:
    """Fix this run's path without creating a file."""
    with suppress(Exception), _LOCK:
        name = f"{datetime.now(UTC):%Y%m%dT%H%M%S_%fZ}-{os.getpid():07d}.jsonl"
        _State.path = Path(spec_dir) / "transcripts" / name
        _State.stopped = False
        _State.tools.clear()


def record(kind: str, tool: str | None, payload: object, **meta: object) -> None:
    """Append one redacted event, stopping at the size cap."""
    with suppress(Exception), _LOCK:
        if _State.path is None or _State.stopped:
            return
        secrets = sorted(
            {
                value
                for name, value in os.environ.items()
                if any(word in name.upper() for word in _SECRET_NAMES)
                and len(value) >= MIN_SECRET_LENGTH
            },
            key=len,
            reverse=True,
        )
        now = datetime.now(UTC).isoformat()
        entry = {
            "ts": now,
            "kind": kind,
            "tool": tool,
            "tool_use_id": meta.get("tool_use_id"),
            "phase": meta.get("phase"),
            "subtask_id": meta.get("subtask_id"),
            "session": meta.get("session"),
            "success": meta.get("success"),
            "payload": payload,
        }
        clean = _clean(entry, secrets)
        line = (json.dumps(clean, ensure_ascii=False) + "\n").encode("utf-8")
        marker_entry = _clean({**entry, "kind": "truncated", "payload": None}, secrets)
        marker = (json.dumps(marker_entry, ensure_ascii=False) + "\n").encode("utf-8")
        size = _State.path.stat().st_size if _State.path.exists() else 0
        _State.path.parent.mkdir(parents=True, exist_ok=True)
        with _State.path.open("ab") as output:
            if size + len(line) + len(marker) > MAX_BYTES:
                if size + len(marker) <= MAX_BYTES:
                    output.write(marker)
                _State.stopped = True
            else:
                output.write(line)


def tool_start(name: str, payload: object, tool_use_id: str, **meta: object) -> None:
    """Remember the tool name for its result."""
    with suppress(Exception), _LOCK:
        if _State.path is None or _State.stopped:
            return
        _State.tools[tool_use_id] = name
        record("tool_start", name, payload, tool_use_id=tool_use_id, **meta)


def tool_end(tool_use_id: str, payload: object, is_error: bool, **meta: object) -> None:
    """Record the result with the matching tool name."""
    with suppress(Exception), _LOCK:
        if _State.path is None or _State.stopped:
            return
        name = _State.tools.pop(tool_use_id, None)
        record(
            "tool_end",
            name,
            payload,
            tool_use_id=tool_use_id,
            success=not is_error,
            **meta,
        )


def written_files() -> list[Path]:
    """Return the transcript only after at least one line was written."""
    with suppress(Exception), _LOCK:
        path = _State.path
        return [path] if path is not None and path.is_file() else []
    return []


def reset() -> None:
    """Clear process state for tests."""
    with suppress(Exception), _LOCK:
        _State.path = None
        _State.stopped = False
        _State.tools.clear()
