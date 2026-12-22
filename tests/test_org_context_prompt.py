"""The org context pack in the agent system prompt (AIFACTORY_ORG_CONTEXT, #2331)."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "apps" / "backend"))

from core.client import _system_prompt  # noqa: E402

BASE = "BASE_MARK"


def _flags(monkeypatch: pytest.MonkeyPatch, *, pack: bool, claude_md: bool) -> None:
    for name, on in (("AIFACTORY_ORG_CONTEXT", pack), ("USE_CLAUDE_MD", claude_md)):
        if on:
            monkeypatch.setenv(name, "true")
        else:
            monkeypatch.delenv(name, raising=False)


def test_flag_off_is_base_only(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _flags(monkeypatch, pack=False, claude_md=False)
    (tmp_path / "CLAUDE.md").write_text("hello", encoding="utf-8")
    (tmp_path / "CONTRIBUTING.md").write_text("CONTRIB_MARK", encoding="utf-8")

    assert _system_prompt(BASE, tmp_path, None) == BASE


def test_flag_off_keeps_claude_md_injection(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _flags(monkeypatch, pack=False, claude_md=True)
    (tmp_path / "CLAUDE.md").write_text("hello", encoding="utf-8")
    (tmp_path / "CONTRIBUTING.md").write_text("CONTRIB_MARK", encoding="utf-8")

    assert (
        _system_prompt(BASE, tmp_path, None)
        == "# Project Instructions (from CLAUDE.md)\n\nhello\n\nBASE_MARK"
    )


def test_flag_on_includes_pack_before_base(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _flags(monkeypatch, pack=True, claude_md=False)
    (tmp_path / "CONTRIBUTING.md").write_text("CONTRIB_MARK", encoding="utf-8")
    (tmp_path / "CODEOWNERS").write_text("* @OWNERS_MARK", encoding="utf-8")

    result = _system_prompt(BASE, tmp_path, None)

    base_at = result.rindex(BASE)
    assert "<org-context>" in result
    assert 0 <= result.index("CONTRIB_MARK") < base_at
    assert 0 <= result.index("OWNERS_MARK") < base_at
    assert result.endswith(BASE)
    assert (
        capsys.readouterr().out == "   - Org context: 2 source(s) in system prompt\n\n"
    )


def test_flag_on_has_claude_md_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _flags(monkeypatch, pack=True, claude_md=True)
    (tmp_path / "CLAUDE.md").write_text("CLAUDE_MARK", encoding="utf-8")

    result = _system_prompt(BASE, tmp_path, None)

    assert result.count("CLAUDE_MARK") == 1
    assert "Project Instructions (from CLAUDE.md)" not in result


def test_flag_on_caps_claude_md(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _flags(monkeypatch, pack=True, claude_md=False)
    (tmp_path / "CLAUDE.md").write_text("x" * 20_000, encoding="utf-8")

    result = _system_prompt(BASE, tmp_path, None)

    assert "[truncated: CLAUDE.md cut at 16000 bytes]" in result.splitlines()


def test_flag_on_empty_repo_is_base_only(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _flags(monkeypatch, pack=True, claude_md=True)

    assert _system_prompt(BASE, tmp_path, None) == BASE
    assert capsys.readouterr().out == "   - Org context: no org files found\n\n"
