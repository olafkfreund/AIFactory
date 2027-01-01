"""A stated requirement that was seen broken is rejected, in every reviewer path (#2663)."""

import asyncio
from pathlib import Path

import pytest
from qa import reviewer

PROMPTS = Path(__file__).resolve().parents[1] / "apps" / "backend" / "prompts"


@pytest.mark.parametrize("name", ["qa_reviewer.md", "qa_reviewer_quick.md"])
def test_a_requirement_seen_broken_is_critical(name: str) -> None:
    text = " ".join((PROMPTS / name).read_text(encoding="utf-8").split())
    rule = text[text.index("What blocks sign-off") :][:1400]
    assert "anywhere in `spec.md`" in rule
    assert "not only in the numbered acceptance criteria" in rule
    assert "is **Critical**: reject" in rule
    assert "or an approved plan replaces it" in rule
    assert "ideas that the spec does not ask for never block." in rule


def test_the_verdict_writer_gets_the_end_of_a_long_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[str] = []

    class Provider:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

        async def query(self, prompt: str) -> None:
            sent.append(prompt)

        async def receive_response(self):
            for message in ():
                yield message

    monkeypatch.setattr(reviewer, "get_provider", lambda *_a, **_k: Provider())
    monkeypatch.setattr("qa.independence.is_configured", lambda _m: True)
    monkeypatch.setattr(
        reviewer, "get_qa_signoff_status", lambda _d: {"status": "rejected"}
    )
    report = "START " + "all criteria pass. " * 5000 + "SIGN-OFF: REJECTED"
    asyncio.run(reviewer._run_tool_fallback(report, tmp_path, tmp_path, 1, None))
    assert "START" in sent[0]
    assert "SIGN-OFF: REJECTED" in sent[0]
    assert "[part of the report left out]" in sent[0]
    assert len(sent[0]) < 45_000
    assert "Record the reviewer's own verdict" in sent[0]
