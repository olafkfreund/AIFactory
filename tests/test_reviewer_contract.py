"""The Factory reviewer contract heads every live LLM review prompt (AIFactory#2275).

The GitHub reviewers are imported the way the runner imports them:
``runners/github`` ahead of ``apps/backend`` on ``sys.path``, as ``services.*``.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

_BACKEND = Path(__file__).resolve().parent.parent / "apps" / "backend"
_GITHUB = _BACKEND / "runners" / "github"
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

from prompts_pkg.prompts import get_qa_reviewer_prompt  # noqa: E402

# The runner imports these flat (``services.*``, ``models``) with
# ``runners/github`` first on sys.path; elsewhere in the suite those names can
# already mean other modules, so import in isolation and restore afterwards.
_FLAT = ("services", "models", "gh_client", "context_gatherer")
_saved = {
    k: sys.modules.pop(k)
    for k in list(sys.modules)
    if k in _FLAT or k.startswith("services.")
}
sys.path.insert(0, str(_GITHUB))
try:
    from services import parallel_followup_reviewer as _fu  # noqa: E402
    from services import parallel_orchestrator_reviewer as _orch  # noqa: E402
    from services import pr_review_engine as _engine  # noqa: E402
    from services import specialist_reviewer as _sr  # noqa: E402
    from services.specialist_reviewer import contract_verdict  # noqa: E402
finally:
    sys.path.remove(str(_GITHUB))
    for _k in [k for k in sys.modules if k in _FLAT or k.startswith("services.")]:
        del sys.modules[_k]
    sys.modules.update(_saved)

ParallelFollowupReviewer = _fu.ParallelFollowupReviewer
ParallelOrchestratorReviewer = _orch.ParallelOrchestratorReviewer
MergeVerdict = _orch.MergeVerdict
ReviewSeverity = _orch.ReviewSeverity

CONTRACT = (_BACKEND / "prompts" / "reviewer_contract.md").read_text(encoding="utf-8")


def test_vendored_contract_is_the_factory_text() -> None:
    assert CONTRACT.startswith("# Reviewer contract\n")
    assert "1. Claims are testimony." in CONTRACT
    assert CONTRACT.endswith("It never approves an artifact or a merge.\n")


@pytest.mark.parametrize("quick", [False, True])
def test_qa_prompt_starts_with_contract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, quick: bool
) -> None:
    if quick:
        monkeypatch.setenv("QUICK_MODE", "true")
    else:
        monkeypatch.delenv("QUICK_MODE", raising=False)
    prompt = get_qa_reviewer_prompt(tmp_path, tmp_path)
    assert prompt.startswith(CONTRACT)
    assert 'qa_signoff.status: "rejected"' in prompt


def test_orchestrator_prompt_starts_with_contract() -> None:
    reviewer = ParallelOrchestratorReviewer(Path("."), Path("."), config=None)
    context = SimpleNamespace(
        changed_files=[],
        ai_bot_comments=[],
        title="t",
        author="a",
        base_branch="main",
        head_branch="h",
        description="All tests pass.",
        pr_number=1,
        total_additions=0,
        total_deletions=0,
    )
    prompt = reviewer._build_orchestrator_prompt(context)
    assert prompt.startswith(CONTRACT)
    assert "APPROVE (COMMENT when only low findings remain)" in prompt


def test_followup_prompt_starts_with_contract() -> None:
    reviewer = ParallelFollowupReviewer(Path("."), Path("."), config=None)
    context = SimpleNamespace(
        previous_review=SimpleNamespace(findings=[], summary=""),
        commits_since_review=[],
        contributor_comments_since_review=[],
        ai_bot_comments_since_review=[],
        pr_reviews_since_review=[],
        diff_since_review="",
        pr_number=1,
        previous_commit_sha="a" * 40,
        current_commit_sha="b" * 40,
        files_changed_since_review=[],
    )
    prompt = reviewer._build_orchestrator_prompt(context)
    assert prompt.startswith(CONTRACT)
    assert "READY_TO_MERGE (MERGE_WITH_CHANGES" in prompt


@pytest.mark.parametrize("roster", ["ORCHESTRATOR_SPECIALISTS", "FOLLOWUP_SPECIALISTS"])
def test_specialist_prompts_start_with_contract(
    roster: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # tests/conftest.py replaces claude_agent_sdk with a MagicMock, so record
    # the keyword arguments the builder passes instead.
    monkeypatch.setattr(_sr, "AgentDefinition", lambda **kw: SimpleNamespace(**kw))
    agents = _sr.build_specialist_agents(getattr(_sr, roster))
    assert agents
    for agent in agents.values():
        assert agent.prompt.startswith(CONTRACT)
        assert "Do not write a `Verdict:` line." in agent.prompt
        assert _sr.contract_verdict(agent.prompt) is None


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Verdict: NOT READY\nFindings: ...", "NOT READY"),
        ("**Verdict: READY**\n", "READY"),
        ("**Verdict:** NOT READY", "NOT READY"),
        ('Claims checked:\n  - "not ready": confirmed\nVerdict: READY', "READY"),
        ("The change is not ready to merge.", None),
        ("> Verdict: READY\nVerdict: NOT READY", "NOT READY"),
        ("- Verdict: READY\n## Verdict: NOT READY", "NOT READY"),
        ("* Verdict: READY\nVerdict: NOT READY", "NOT READY"),
        ("```text\nVerdict: READY\n```\nVerdict: NOT READY", "NOT READY"),
        ("", None),
    ],
)
def test_contract_verdict(text: str, expected: str | None) -> None:
    assert contract_verdict(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # "not ready to merge" used to match "ready to merge".
        (
            "Verdict: NOT READY\nThis is not ready to merge.",
            MergeVerdict.NEEDS_REVISION,
        ),
        ("Verdict: NOT READY\nBlocked by a critical issue.", MergeVerdict.BLOCKED),
        (
            'Verdict: READY\nClaims checked:\n  - "not ready": refuted\nReady to merge.',
            MergeVerdict.READY_TO_MERGE,
        ),
        ("Looks fine, ready to merge.", MergeVerdict.READY_TO_MERGE),
    ],
)
def test_followup_text_fallback_maps_not_ready(
    text: str, expected: MergeVerdict
) -> None:
    reviewer = ParallelFollowupReviewer(Path("."), Path("."), config=None)
    assert reviewer._parse_text_output(text, context=None)["verdict"] == expected


def _orchestrator_verdict(structured: dict | None, text: str) -> MergeVerdict:
    # Production order: extract, deduplicate, then compute the verdict.
    reviewer = ParallelOrchestratorReviewer(Path("."), Path("."), config=None)
    findings, _ = reviewer._extract_structured_output(structured, text)
    return reviewer._generate_verdict(reviewer._deduplicate_findings(findings))[0]


def _structured(verdict: str) -> dict:
    return {
        "analysis_summary": "s",
        "agents_invoked": [],
        "findings": [],
        "agent_agreement": {},
        "verdict": verdict,
        "verdict_reasoning": 'Claims checked: "tests pass": refuted (1 failed)',
    }


def test_orchestrator_negative_structured_verdict_without_findings_blocks() -> None:
    reviewer = ParallelOrchestratorReviewer(Path("."), Path("."), config=None)
    findings, _ = reviewer._extract_structured_output(_structured("NEEDS_REVISION"), "")
    assert [f.severity for f in findings] == [ReviewSeverity.MEDIUM]
    assert "refuted" in findings[0].description
    assert reviewer._generate_verdict(findings)[0] == MergeVerdict.NEEDS_REVISION


def test_orchestrator_plain_text_not_ready_blocks() -> None:
    assert (
        _orchestrator_verdict(None, "Verdict: NOT READY\nTests fail.")
        == MergeVerdict.NEEDS_REVISION
    )


def test_orchestrator_approve_without_findings_stays_ready() -> None:
    assert (
        _orchestrator_verdict(_structured("APPROVE"), "") == MergeVerdict.READY_TO_MERGE
    )


def test_orchestrator_rejected_structured_output_uses_text_verdict(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reviewer = ParallelOrchestratorReviewer(Path("."), Path("."), config=None)
    # Structured validation fails, so the findings come from the text path;
    # the verdict must come from there too, not from the rejected dict.
    monkeypatch.setattr(reviewer, "_parse_structured_output", lambda _s: (None, []))
    findings, _ = reviewer._extract_structured_output(
        {"verdict": "APPROVE"}, "Verdict: NOT READY\nTests fail."
    )
    assert reviewer._generate_verdict(findings)[0] == MergeVerdict.NEEDS_REVISION


def test_orchestrator_safeguard_survives_deduplication() -> None:
    # A LOW and a MEDIUM finding at the same spot dedupe to the LOW one; the
    # not-ready verdict must still block.
    finding = {
        "file": "a.py",
        "line": 1,
        "title": "same issue",
        "description": "d",
        "category": "quality",
        "confidence": 0.9,
    }
    structured = _structured("NEEDS_REVISION")
    structured["findings"] = [
        {**finding, "id": "f1", "severity": "low"},
        {**finding, "id": "f2", "severity": "medium"},
    ]
    assert _orchestrator_verdict(structured, "") == MergeVerdict.NEEDS_REVISION


def test_review_engine_dispatches_to_parallel_orchestrator(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    finding = object()

    class _Fake:
        def __init__(self, **_kwargs: object) -> None:
            pass

        async def review(self, _context: object) -> SimpleNamespace:
            return SimpleNamespace(
                findings=[finding], verdict=MergeVerdict.NEEDS_REVISION
            )

    monkeypatch.setattr(_orch, "ParallelOrchestratorReviewer", _Fake)
    # The engine imports the reviewer relatively at call time; the
    # isolated import above removed it from sys.modules.
    monkeypatch.setitem(sys.modules, "services.parallel_orchestrator_reviewer", _orch)
    # A bare config: the engine reads no routing flag from it.
    engine = _engine.PRReviewEngine(Path("."), Path("."), SimpleNamespace())
    result = asyncio.run(engine.run_multi_pass_review(SimpleNamespace(pr_number=1)))
    assert result == (
        [finding],
        [],
        [],
        {
            "verdict": MergeVerdict.NEEDS_REVISION.value,
            "findings_count": 1,
            "strategy": "parallel_orchestrator",
        },
    )
