"""Tests for the ``.factory.yml`` version-1 parser (#2174)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT / "apps" / "web-server"))
sys.path.insert(0, str(_ROOT / "apps" / "backend"))

from intake.factory_yml import (  # noqa: E402
    MAX_BYTES,
    FactoryYml,
    FactoryYmlError,
    parse,
)

FULL = """\
version: 1
change_mode: migration
base_branch: dev
tiers:
  low: [plan]
  medium: [spec, plan]
  hard: [intent, spec, plan]
approvers: [alice, bob]
verify_lane: unit
secret_refs: [NPM_TOKEN]
docs: [docs/README.md]
"""


def test_full_file_round_trips():
    assert parse(FULL) == FactoryYml(
        change_mode="migration",
        base_branch="dev",
        tiers={
            "low": ("plan",),
            "medium": ("spec", "plan"),
            "hard": ("intent", "spec", "plan"),
        },
        approvers=("alice", "bob"),
        verify_lane="unit",
        secret_refs=("NPM_TOKEN",),
        docs=("docs/README.md",),
    )


def test_minimal_file_gives_the_defaults():
    assert parse("version: 1\n") == FactoryYml()


@pytest.mark.parametrize(
    "text",
    [
        "version: 1\nsurprise: 1\n",  # unknown top-level key
        "version: 1\n1: x\n",  # a non-string key is an unknown key
        "version: 1\ntiers: {extreme: [plan]}\n",  # unknown tier
        "version: 1\ntiers: {low: [deploy]}\n",  # unknown stage
        "version: 1\ntiers: [low]\n",  # tiers is not a mapping
        "version: true\n",
        "version: 2\n",
        "version: '1'\n",
        "change_mode: migration\n",  # missing version
        "- version: 1\n",  # not a mapping
        "",  # empty document
        "version: 1\napprovers: alice\n",  # string where a list is expected
        "version: 1\napprovers: [-alice]\n",
        "version: 1\nchange_mode: 'two words'\n",
        "version: 1\nverify_lane: [unit]\n",
        "version: 1\nbase_branch: ../x\n",
        "version: 1\nbase_branch: /x\n",
        "version: 1\nbase_branch: -x\n",
        'version: 1\nbase_branch: "dev\\n"\n',  # trailing newline
        "version: 1\ndocs: [/etc/passwd]\n",
        "version: 1\ndocs: [a/../b]\n",
        "version: 1\ndocs: ['a\\\\b']\n",
        "version: 1\ndocs: ['']\n",
        'version: 1\nsecret_refs: ["ghp_abc-123!"]\n',
        f"version: 1\napprovers: [{', '.join(f'u{i}' for i in range(51))}]\n",
        "version: 1\napprovers: [alice, alice]\n",  # duplicate item
        "version: 1\n# " + "x" * MAX_BYTES + "\n",  # oversize text
        "version: 1\ntiers: {low: [plan\n",  # broken YAML
        # PyYAML raises a bare ValueError, not a YAMLError, for these dates.
        "version: 1\nx: 2001-99-99\n",
        "version: 1\na: 2001-13-45T00:00:00Z\n",
    ],
)
def test_invalid_file_fails_closed(text):
    with pytest.raises(FactoryYmlError):
        parse(text)


def test_fifty_items_are_allowed():
    names = ", ".join(f"u{i}" for i in range(50))
    assert len(parse(f"version: 1\napprovers: [{names}]\n").approvers) == 50


def test_error_never_echoes_a_value():
    """The caller logs the message; a pasted token must not reach the log."""
    with pytest.raises(FactoryYmlError) as exc:
        parse('version: 1\nsecret_refs: ["ghp_abc-123!"]\n')
    assert "ghp_abc" not in str(exc.value)
    assert "secret_refs" in str(exc.value)

    with pytest.raises(FactoryYmlError) as exc:
        parse("version: 1\ntiers: {low: [plan\nsecret: hunter2\n")
    assert "hunter2" not in str(exc.value)


def test_unknown_key_message_is_bounded():
    keys = "".join(f"{'k' * 60}{i}: 1\n" for i in range(8))
    with pytest.raises(FactoryYmlError) as exc:
        parse("version: 1\n" + keys)
    assert len(str(exc.value)) < 300  # five keys, 40 characters each


@pytest.mark.parametrize(
    "line",
    [
        "change_mode: null",
        "base_branch: null",
        "verify_lane: null",
        "approvers: null",
        "secret_refs: null",
        "docs: null",
        "tiers: null",
        "tiers: {low: null}",
    ],
)
def test_explicit_null_fails_closed(line):
    with pytest.raises(FactoryYmlError):
        parse(f"version: 1\n{line}\n")
