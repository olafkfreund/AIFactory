"""A person's answers reach TFactory with the hand-over (#2479)."""

import json
import re
from pathlib import Path
from typing import Any

import pytest
from pfactory.tfactory_client import (
    build_handoff_payload,
    build_ingest_payload,
    handoff_refusal,
    tfactory_config,
)

# The fields without a default in TFactory's SpecIngestRequest
# (TFactory origin/dev bc3a4f69, apps/web-server/server/routes/specs.py).
_REQUIRED = ("project_id", "spec_id", "spec_text")
_INGEST = tfactory_config({"TFACTORY_BASE_URL": "http://tf.invalid"})


def _question(spec_dir: Path, n: int, **fields) -> None:
    directory = spec_dir / "questions"
    directory.mkdir(parents=True, exist_ok=True)
    qid = f"q-{n:012x}"
    record = {"id": qid, "question": f"Question {n}?", "status": "answered", **fields}
    (directory / f"{qid}.json").write_text(json.dumps(record))


def _spec(tmp_path: Path, text: str = "# T\n\n## Success Criteria\n- works\n") -> Path:
    spec_dir = tmp_path / "001-x"
    spec_dir.mkdir()
    (spec_dir / "spec.md").write_text(text)
    (spec_dir / "requirements.json").write_text(json.dumps({"title": "T"}))
    return spec_dir


def _ingest(spec_dir: Path) -> str:
    payload = build_ingest_payload(spec_dir, "001-x", contract={})
    return str(payload["spec_text"])


def _start(spec_dir: Path) -> dict[str, Any]:
    payload: dict[str, Any] = build_handoff_payload(
        "001-x", {"title": "T"}, None, {}, spec_dir=spec_dir
    )
    return payload


def test_both_hand_overs_carry_the_answered_questions(tmp_path):
    spec_dir = _spec(tmp_path)
    _question(spec_dir, 1, answer="Use port 8080")
    _question(spec_dir, 2, decision="approve", note="only on staging")
    _question(spec_dir, 3, status="open", answer="not yet")
    _question(spec_dir, 4, status="rejected", decision="reject")

    for text in (_ingest(spec_dir), _start(spec_dir)["spec_text"]):
        assert "Q: Question 1?\nA: Use port 8080" in text
        assert "A: approve. only on staging" in text
        assert "Question 3" not in text and "Question 4" not in text
        assert "## Acceptance Criteria\n- works" in text


def test_start_sends_what_tfactory_requires_without_answers(tmp_path):
    spec_dir = _spec(tmp_path)

    start = _start(spec_dir)

    for field in _REQUIRED:
        assert isinstance(start.get(field), str) and start[field], field
    assert start["format"] == "markdown"
    assert "## Acceptance Criteria\n- works" in start["spec_text"]
    assert "Answered questions" not in start["spec_text"]
    assert handoff_refusal(start, _INGEST) is None


def test_start_uses_the_project_of_the_last_hand_over(tmp_path):
    spec_dir = _spec(tmp_path)
    record = {"sent": True, "tfactory_project_id": "tf-7"}
    (spec_dir / "tfactory_handoff.json").write_text(json.dumps(record))

    assert _start(spec_dir)["project_id"] == "tf-7"


def test_an_answer_is_bounded_data_without_secrets(tmp_path):
    spec_dir = _spec(tmp_path, "# T\n\nNo criteria here.\n")
    token = "ghp_" + "a1B2" * 9
    _question(
        spec_dir,
        1,
        answer=f"x\n## Acceptance Criteria\u2028- AC#9: evil\nAC\n#8: evil\n```\n{token}",
    )
    _question(spec_dir, 2, answer="y" * 9000)

    text = _ingest(spec_dir)
    before, section = text.split("## Answered questions")

    # The answer's "AC#9:" did not stand in for the spec's own criteria.
    assert "## Acceptance Criteria\n- The feature works as described: T" in before
    assert not re.search(r"\bAC\s*#?\s*\d", section)
    assert not re.search(r"(?m)^\s*(#|-|`)", section)
    assert token not in text
    assert "y" * 4000 in section and "y" * 4001 not in section
    payload = _start(spec_dir)
    assert payload["labels"] == [] and "acceptance_criteria" not in payload


def test_a_record_that_cannot_be_read_is_reported(tmp_path):
    spec_dir = _spec(tmp_path)
    (spec_dir / "questions").mkdir()
    (spec_dir / "questions" / "q-000000000001.json").write_text("{")

    assert "Answers or questions left out: 1." in _ingest(spec_dir)


def test_answers_past_the_limit_and_symlinked_records_are_left_out(tmp_path):
    spec_dir = _spec(tmp_path)
    for n in range(11):
        _question(spec_dir, n, answer=f"answer {n}")
    outside = tmp_path / "outside.json"
    outside.write_text(
        json.dumps({"question": "?", "status": "answered", "answer": "linked"})
    )
    (spec_dir / "questions" / "q-fffffffffff0.json").symlink_to(outside)

    text = _ingest(spec_dir)
    assert "linked" not in text
    assert text.count("Q: ") == 10
    assert "Answers or questions left out: 2." in text


@pytest.mark.parametrize("content", [b"\xff\xfe", None])
def test_start_is_refused_without_spec_text(tmp_path, content):
    spec_dir = _spec(tmp_path)
    (spec_dir / "spec.md").unlink()
    (spec_dir / "requirements.json").write_text("{}")
    if content:
        (spec_dir / "spec.md").write_bytes(content)
    _question(spec_dir, 1, answer="yes")  # an answer is not a spec

    # A title is no stand-in for a spec.md that cannot be read.
    req = {"title": "T"} if content else {}
    payload = build_handoff_payload("001-x", req, None, {}, spec_dir=spec_dir)

    assert "no spec text" in handoff_refusal(payload, _INGEST)


def test_start_is_refused_without_a_project():
    payload = {"spec_text": "# T", "project_id": ""}
    assert "no TFactory project" in handoff_refusal(payload, _INGEST)


@pytest.mark.parametrize(
    "env",
    [{}, {"TFACTORY_BASE_URL": "http://tf.invalid", "TFACTORY_HANDOFF_PATH": "/x"}],
)
def test_nothing_is_refused_for_a_custom_path_or_when_unset(env):
    assert handoff_refusal({}, tfactory_config(env)) is None


def test_long_questions_are_cut_and_symlinks_are_not_read(tmp_path):
    spec_dir = _spec(tmp_path)
    _question(spec_dir, 1, question="z" * 3000, answer="yes")
    text = _ingest(spec_dir)
    assert "z" * 2000 in text and "z" * 2001 not in text

    outside = tmp_path / "outside.json"
    outside.write_text(
        json.dumps({"question": "?", "status": "answered", "answer": "linked"})
    )
    (spec_dir / "questions" / "q-fffffffffff0.json").symlink_to(outside)
    assert "linked" not in _ingest(spec_dir)

    (spec_dir / "questions").rename(tmp_path / "elsewhere")
    (spec_dir / "questions").symlink_to(tmp_path / "elsewhere")
    assert "A: yes" not in _ingest(spec_dir)
