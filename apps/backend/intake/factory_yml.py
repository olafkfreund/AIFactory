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
        "project",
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

    project: str  # the AIFactory project id this repo's issues go to
    change_mode: str | None = None
    base_branch: str | None = None
    tiers: dict[str, tuple[str, ...]] = field(default_factory=dict)
    approvers: tuple[str, ...] = ()
    verify_lane: str | None = None
    secret_refs: tuple[str, ...] = ()
    docs: tuple[str, ...] = ()


class _Loader(yaml.SafeLoader):  # type: ignore[misc]  # PyYAML has no types
    """Safe loading without merge keys and repeated keys.

    Nested merges copy their entries at every level, so a small file could fill
    the memory; of a repeated key PyYAML silently keeps the last value.
    """

    def flatten_mapping(self, node: yaml.MappingNode) -> None:
        # Called for every mapping before any of its entries is built.
        keys = [key for key, _ in node.value if isinstance(key, yaml.ScalarNode)]
        if any(key.tag == "tag:yaml.org,2002:merge" for key in keys):
            raise FactoryYmlError("merge keys are not allowed")
        if len({key.value for key in keys}) != len(keys):
            raise FactoryYmlError("a key is repeated")


def _name(doc: dict[Any, Any], key: str) -> str | None:
    if key not in doc:
        return None
    value = doc[key]
    if not isinstance(value, str) or not _NAME.fullmatch(value):
        raise FactoryYmlError(f"{key} must be 1 to 64 letters, digits, '_' or '-'")
    return value


def _branch(doc: dict[Any, Any]) -> str | None:
    if "base_branch" not in doc:
        return None
    value = doc["base_branch"]
    if (
        not isinstance(value, str)
        or not _BRANCH.fullmatch(value)
        or value.startswith("-")
        or value.endswith(".")
        or value == "HEAD"
        or ".." in value
        # git check-ref-format, for the characters _BRANCH allows
        or any(
            not part or part.startswith(".") or part.endswith(".lock")
            for part in value.split("/")
        )
    ):
        raise FactoryYmlError("base_branch is not a valid branch name")
    return value


def _items(value: object, key: str) -> list[str]:
    """``value`` as a list of at most 50 distinct strings."""
    if not isinstance(value, list):
        raise FactoryYmlError(f"{key} must be a list")
    if len(value) > _MAX_ITEMS:
        raise FactoryYmlError(f"{key} has more than {_MAX_ITEMS} items")
    if any(not isinstance(item, str) for item in value):
        raise FactoryYmlError(f"{key} must contain strings")
    if len(set(value)) != len(value):
        raise FactoryYmlError(f"{key} has a duplicate item")
    return value


def _strings(value: object, key: str, pattern: re.Pattern[str]) -> tuple[str, ...]:
    items = _items(value, key)
    for item in items:
        if not pattern.fullmatch(item):
            raise FactoryYmlError(f"{key} has an item that is not a valid name")
    return tuple(items)


def _docs(value: object) -> tuple[str, ...]:
    items = _items(value, "docs")
    for item in items:
        if (
            not 1 <= len(item) <= 512  # noqa: PLR2004 — the schema's path cap
            or item.startswith("/")
            or "\\" in item
            or ".." in item.split("/")
        ):
            raise FactoryYmlError("docs has an item that is not a relative path")
    return tuple(items)


def _tiers(value: object) -> dict[str, tuple[str, ...]]:
    if not isinstance(value, dict):
        raise FactoryYmlError("tiers must be a mapping")
    out: dict[str, tuple[str, ...]] = {}
    for tier, stages in value.items():
        if not isinstance(tier, str) or tier not in _TIERS:
            raise FactoryYmlError("tiers has an unknown tier")
        items = _items(stages, "tiers")
        if any(s not in _STAGES for s in items):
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
        doc = _Loader(text).get_single_data()
    except FactoryYmlError:
        raise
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
    project = _name(doc, "project")
    if project is None:
        raise FactoryYmlError("project is required")
    return FactoryYml(
        project=project,
        change_mode=_name(doc, "change_mode"),
        base_branch=_branch(doc),
        tiers=_tiers(doc.get("tiers", {})),
        approvers=_strings(doc.get("approvers", []), "approvers", _LOGIN),
        verify_lane=_name(doc, "verify_lane"),
        secret_refs=_strings(doc.get("secret_refs", []), "secret_refs", _SECRET_NAME),
        docs=_docs(doc.get("docs", [])),
    )
