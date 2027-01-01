"""Both reviewer prompts reject an app that breaks a stated requirement (#2663)."""

from pathlib import Path

import pytest

PROMPTS = Path(__file__).resolve().parents[1] / "apps" / "backend" / "prompts"


@pytest.mark.parametrize("name", ["qa_reviewer.md", "qa_reviewer_quick.md"])
def test_a_requirement_seen_broken_is_critical(name: str) -> None:
    text = " ".join((PROMPTS / name).read_text(encoding="utf-8").split())
    rule = text[text.index("What blocks sign-off") :][:1400]
    assert "anywhere in `spec.md`" in rule
    assert "not only in the numbered acceptance criteria" in rule
    assert "is **Critical**: reject" in rule
    assert "Style, preferences" in rule
