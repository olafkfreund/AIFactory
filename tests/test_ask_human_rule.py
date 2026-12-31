"""Every coder prompt has the same rule for when to ask a person (#2626)."""

from pathlib import Path

import pytest
from prompts_pkg.prompt_generator import (
    ASK_HUMAN_RULE,
    FINISHED_FILES_RULE,
    PERMISSION_RULE,
    ask_human_file_rule,
    generate_subtask_prompt,
)

PROMPTS = Path(__file__).parents[1] / "apps/backend/prompts"


@pytest.mark.parametrize("name", ["coder", "coder_quick", "solo"])
def test_the_prompt_files_have_the_exact_rule(name):
    # coder.py replaces the rule in solo.md by its exact text.
    assert (PROMPTS / f"{name}.md").read_text().count(ASK_HUMAN_RULE) == 1


@pytest.mark.parametrize("rule", [ASK_HUMAN_RULE, ask_human_file_rule("ask.json")])
def test_the_rule_keeps_its_reasons_to_ask(rule):
    for reason in (
        "ambiguous or contradictory",
        "files of the whole plan",
        "irreversible",
    ):
        assert reason in rule
    assert FINISHED_FILES_RULE in rule
    assert PERMISSION_RULE in rule


def test_permission_is_never_a_question_that_answers_itself():
    # The suggestion counts when nobody answers, but not with needs_approval (#2631).
    scope, answers_itself = PERMISSION_RULE.split("Any other question")
    assert "`needs_approval`" in scope
    assert "outside the files of the whole plan" in scope
    assert "destructive or irreversible" in scope
    assert "`default` when nobody answers" in answers_itself


def test_a_coder_that_cannot_ask_also_fixes_the_finished_file(tmp_path):
    spec_dir = tmp_path / "specs/001-x"
    prompt = generate_subtask_prompt(
        spec_dir, tmp_path, {"id": "4-1"}, {"name": "Tests"}
    )
    assert FINISHED_FILES_RULE in prompt
    assert "ask_human" not in prompt
