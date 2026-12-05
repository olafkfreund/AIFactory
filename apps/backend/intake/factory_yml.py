"""Parser for a repo's ``.factory.yml``, schema version 1 (#2174).

A repo is onboarded for label intake by a ``.factory.yml`` on its default
branch. This module only turns text into a validated :class:`FactoryYml`; it
does no file or network access. Anything outside the schema fails closed with a
:class:`FactoryYmlError` whose message names the key and never echoes a value
from the file, because the caller logs the message.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

import yaml
from pfactory.tiers import Tier

__all__ = ["MAX_BYTES", "FactoryYml", "FactoryYmlError", "parse"]

MAX_BYTES = 64 * 1024
_MAX_ITEMS = 50

_ALLOWED = frozenset(
    {
        "version",
        "change_mode",
        "base_branch",
        "tiers",
        "approvers",
        "verify_lane",
        "secret_refs",
        "docs",
    }
)
_TIERS = frozenset(t.value for t in Tier)
_STAGES = ("intent", "spec", "plan")

_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")
_BRANCH = re.compile(r"[A-Za-z0-9._/-]{1,255}")
_LOGIN = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}")
_SECRET_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}")


class FactoryYmlError(ValueError):
    """The file is not a valid version-1 ``.factory.yml``."""


@dataclass(frozen=True)
class FactoryYml:
    """A validated ``.factory.yml``. Missing optional keys keep the defaults."""

    change_mode: str | None = None
    base_branch: str | None = None
    tiers: dict[str, tuple[str, ...]] = field(default_factory=dict)
    approvers: tuple[str, ...] = ()
    verify_lane: str | None = None
    secret_refs: tuple[str, ...] = ()
    docs: tuple[str, ...] = ()


def _name(doc: dict[Any, Any], key: str) -> str | None:
    value = doc.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not _NAME.fullmatch(value):
        raise FactoryYmlError(f"{key} must be 1 to 64 letters, digits, '_' or '-'")
    return value


def _branch(doc: dict[Any, Any]) -> str | None:
    value = doc.get("base_branch")
    if value is None:
        return None
    if (
        not isinstance(value, str)
        or not _BRANCH.fullmatch(value)
        or value.startswith(("-", "/"))
        or ".." in value
    ):
        raise FactoryYmlError("base_branch is not a valid branch name")
    return value


def _items(value: object, key: str) -> list[Any]:
    """``value`` as a list of at most 50 distinct items (``None`` is empty)."""
    if value is None:
        return []
    if not isinstance(value, list):
        raise FactoryYmlError(f"{key} must be a list")
    if len(value) > _MAX_ITEMS:
        raise FactoryYmlError(f"{key} has more than {_MAX_ITEMS} items")
    for index, item in enumerate(value):
        if item in value[:index]:
            raise FactoryYmlError(f"{key} has a duplicate item")
    return value


def _strings(value: object, key: str, pattern: re.Pattern[str]) -> tuple[str, ...]:
    items = _items(value, key)
    for item in items:
        if not isinstance(item, str) or not pattern.fullmatch(item):
            raise FactoryYmlError(f"{key} has an item that is not a valid name")
    return tuple(items)


def _docs(value: object) -> tuple[str, ...]:
    items = _items(value, "docs")
    for item in items:
        if (
            not isinstance(item, str)
            or not 1 <= len(item) <= 512  # noqa: PLR2004 — the schema's path cap
            or item.startswith("/")
            or "\\" in item
            or ".." in item.split("/")
        ):
            raise FactoryYmlError("docs has an item that is not a relative path")
    return tuple(items)


def _tiers(value: object) -> dict[str, tuple[str, ...]]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise FactoryYmlError("tiers must be a mapping")
    out: dict[str, tuple[str, ...]] = {}
    for tier, stages in value.items():
        if not isinstance(tier, str) or tier not in _TIERS:
            raise FactoryYmlError("tiers has an unknown tier")
        items = _items(stages, "tiers")
        if any(not isinstance(s, str) or s not in _STAGES for s in items):
            raise FactoryYmlError("tiers has an unknown stage")
        out[tier] = tuple(items)
    return out


def parse(text: str) -> FactoryYml:
    """Validate ``text`` as a version-1 ``.factory.yml``.

    Raises :class:`FactoryYmlError`, and nothing else, on any breach.
    """
    if len(text.encode("utf-8", "surrogatepass")) > MAX_BYTES:
        raise FactoryYmlError("file is larger than 64 KiB")
    try:
        doc = yaml.safe_load(text)
    except Exception:  # noqa: BLE001 — PyYAML raises a bare ValueError for an impossible date
        # PyYAML's error text quotes the document; never pass it on.
        raise FactoryYmlError("not valid YAML") from None
    if not isinstance(doc, dict):
        raise FactoryYmlError("document must be a mapping")
    version = doc.get("version")
    if type(version) is not int or version != 1:  # bool is an int in Python
        raise FactoryYmlError("version must be the integer 1")
    unknown = [k for k in doc if not isinstance(k, str) or k not in _ALLOWED]
    if unknown:
        names = ", ".join(repr(k)[:40] for k in unknown[:5])
        raise FactoryYmlError(f"unknown key(s): {names}")
    return FactoryYml(
        change_mode=_name(doc, "change_mode"),
        base_branch=_branch(doc),
        tiers=_tiers(doc.get("tiers")),
        approvers=_strings(doc.get("approvers"), "approvers", _LOGIN),
        verify_lane=_name(doc, "verify_lane"),
        secret_refs=_strings(doc.get("secret_refs"), "secret_refs", _SECRET_NAME),
        docs=_docs(doc.get("docs")),
    )
