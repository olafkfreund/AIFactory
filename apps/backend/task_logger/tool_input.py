"""One redacted, short description of a tool call's input for the task log."""

import json

from factory_common.secrets import SECRET_PATTERNS, redact

MAX_LEN = 100
_SECRET_KEYS = ("password", "token", "secret", "key", "authorization", "credential")
_PREFERRED = ("command", "pattern", "file_path", "path", "url", "query")
# The hub's rule, run first: other masking can damage a key's header.
_PRIVATE_KEY = next(p.regex for p in SECRET_PATTERNS if p.name == "private-key-block")


def scrub(text: str | None) -> str | None:
    """Remove known secret shapes, private keys first."""
    if text is None:
        return None
    return str(redact(_PRIVATE_KEY.sub("***REDACTED***", text)))


def _mask(value: object) -> object:
    if isinstance(value, dict):
        return {
            k: "***REDACTED***"
            if any(word in str(k).lower() for word in _SECRET_KEYS)
            else _mask(v)
            for k, v in value.items()
        }
    if isinstance(value, list | tuple):
        return [_mask(item) for item in value]
    if isinstance(value, str):
        # Per value: a cut key must not take the sibling fields with it.
        return scrub(value)
    return value


def describe_tool_input(inp: object) -> str | None:
    """Describe *inp* in at most MAX_LEN chars, secrets removed first."""
    if not isinstance(inp, dict) or not inp:
        return None
    text = None
    tail = False
    for key in _PREFERRED:
        value = inp.get(key)
        if isinstance(value, str) and value:
            text = f"pattern: {value}" if key == "pattern" else value
            tail = key == "file_path"
            break
    if text is None:
        text = json.dumps(_mask(inp), default=str, separators=(",", ":"))
    text = scrub(text) or ""
    if len(text) > MAX_LEN:
        # A long path is most useful by its tail.
        text = "..." + text[-(MAX_LEN - 3) :] if tail else text[: MAX_LEN - 3] + "..."
    return text
