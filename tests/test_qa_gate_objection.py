"""The QA loop checks a sign-off against the recorded gates (#2618).

The reviewer wrote ``approved`` into the plan file itself, so the refusal in
``update_qa_status`` never ran, and a build without one executed gate passed.
"""

import json
from unittest.mock import AsyncMock, MagicMock

import agents.gate_runner as gate_runner
import agents.tools_pkg.tools.qa as qa_tool
import pytest
from qa import loop


@pytest.fixture
def spec(tmp_path, monkeypatch):
    path = tmp_path / "spec"
    path.mkdir()
    (path / "implementation_plan.json").write_text("{}")
    client = MagicMock()
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=False)
    monkeypatch.setattr(loop, "MAX_QA_ITERATIONS", 2)
    monkeypatch.setattr(loop, "is_build_complete", lambda *_a: True)
    monkeypatch.setattr(loop, "get_task_logger", lambda *_a: None)
    monkeypatch.setattr(loop, "is_configured", lambda _m: True)
    monkeypatch.setattr(loop, "is_no_test_project", lambda *_a: False)
    monkeypatch.setattr(loop, "create_client", lambda *_a, **_k: client)
    monkeypatch.setattr(loop, "_create_qa_reviewer_provider", lambda *_a, **_k: client)
    monkeypatch.setattr(loop, "_write_evidence", lambda *_a, **_k: True)
    monkeypatch.setattr(loop, "check_git_metadata", lambda *_a: None)
    return path


async def _run(spec, monkeypatch, evidence):
    """Reviewer always approves in the plan file; returns (approved, fix requests)."""
    current = iter(evidence)
    state = {}

    async def review(*_a, **_k):
        state["evidence"] = next(current)
        plan = json.loads((spec / "implementation_plan.json").read_text())
        plan["qa_signoff"] = {"status": "approved"}
        (spec / "implementation_plan.json").write_text(json.dumps(plan))
        return "approved", "looks good"

    requests = []

    async def fix(*_a, **_k):
        requests.append((spec / "QA_FIX_REQUEST.md").read_text())
        return "fixed", "done"

    def recorded(*_a):
        return state["evidence"]

    monkeypatch.setattr(loop, "run_qa_agent_session", review)
    monkeypatch.setattr(loop, "run_qa_fixer_session", fix)
    monkeypatch.setattr(gate_runner, "trailing_gate_evidence", recorded)
    monkeypatch.setattr(qa_tool, "trailing_gate_evidence", recorded)
    monkeypatch.setattr(qa_tool, "_refresh_stale_gates", AsyncMock(), raising=False)
    gates = MagicMock(requires_review=False)
    gates.model.return_value = "claude-opus-4-5"
    gates.thinking_budget.return_value = None
    approved = await loop.run_qa_validation_loop(
        spec.parent, spec, "claude-opus-4-5", source_spec_dir=spec, gates=gates
    )
    return approved, requests


def _signoff(spec):
    return json.loads((spec / "implementation_plan.json").read_text())["qa_signoff"]


@pytest.mark.asyncio
async def test_a_failed_gate_goes_to_the_fixer_and_a_pass_is_accepted(
    spec, monkeypatch
):
    (spec / "GATE_FAILURES.md").write_text("fastapi has no version constraint")
    approved, requests = await _run(
        spec, monkeypatch, ["pytest: failed", "pytest: passed"]
    )
    assert approved is True
    assert len(requests) == 1
    assert "fastapi has no version constraint" in requests[0]
    assert _signoff(spec)["status"] == "approved"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "evidence", [None, "pytest: skipped", "no gates detected in /x"]
)
async def test_no_gate_result_goes_to_a_person(spec, monkeypatch, evidence):
    approved, requests = await _run(spec, monkeypatch, [evidence])
    assert (approved, requests) == (False, [])
    assert _signoff(spec)["status"] == "rejected"
    assert (spec / "QA_ESCALATION.md").is_file()
    # a leftover request would start the fixer on the next run
    assert not (spec / "QA_FIX_REQUEST.md").exists()


def test_different_failed_gates_are_different_issues(spec):
    titles = []
    for gate in ("pytest", "mypy"):
        loop._reject_signoff(spec, f"not all pass ({gate}: failed)", 1, fixable=True)
        titles.append(_signoff(spec)["issues_found"][0]["title"])
    assert titles == ["Final gates failed: pytest", "Final gates failed: mypy"]
