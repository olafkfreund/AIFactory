#!/usr/bin/env python3
"""Tests for per-category token attribution (#262).

Covers:
- category attribution correctness (known segments -> expected split)
- exact reconciliation of per-category integers to the real SDK total
- cache writes -> system_instructions, cache reads -> cache_reads (#2234)
- %-of-window math
- atomic aggregation persistence across turns
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

_BACKEND = Path(__file__).parent.parent / "apps" / "backend"
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

from agents.token_attribution import (  # noqa: E402
    CHARS_PER_TOKEN,
    PromptSegments,
    TurnUsage,
    attribute_turn,
    context_tokens_of,
    context_window_for_model,
    estimate_tokens,
    read_breakdown,
    record_turn,
    render_breakdown,
    usage_file_path,
)


def _cat(breakdown: dict, key: str) -> dict:
    return next(c for c in breakdown["categories"] if c["key"] == key)


def test_estimate_tokens_uses_char_heuristic():
    text = "x" * 400
    assert estimate_tokens(text) == round(400 / CHARS_PER_TOKEN)
    assert estimate_tokens("") == 0


def test_cache_reads_and_writes_land_in_separate_categories():
    """#2234: cache writes fund system_instructions, cache reads cache_reads."""
    segments = PromptSegments(user_prompt="u" * 400)
    usage = TurnUsage(
        input_tokens=100,
        output_tokens=0,
        cache_read_tokens=5000,
        cache_creation_tokens=1000,
    )
    attr = attribute_turn(segments, usage)
    assert attr.categories["system_instructions"].tokens == 1000
    assert attr.categories["cache_reads"].tokens == 5000
    # The 100 fresh input tokens go to user_messages (only fresh segment).
    assert attr.categories["user_messages"].tokens == 100


def test_fresh_input_split_proportional_to_segments():
    """Fresh (non-cached) input splits by estimated segment weight."""
    # user weight 100 tok, coordination 100 tok, tool 200 tok -> 1:1:2
    segments = PromptSegments(
        user_prompt="u" * 400,  # ~100 tok
        coordination_context="c" * 400,  # ~100 tok
        tool_output_chars=800,  # ~200 tok
    )
    usage = TurnUsage(
        input_tokens=400,
        cache_read_tokens=1000,  # cache present -> system funded separately
    )
    attr = attribute_turn(segments, usage)
    assert attr.categories["cache_reads"].tokens == 1000
    assert attr.categories["system_instructions"].tokens == 0
    # 400 fresh split 1:1:2 -> 100 / 100 / 200
    assert attr.categories["user_messages"].tokens == 100
    assert attr.categories["coordination_context"].tokens == 100
    assert attr.categories["tool_outputs"].tokens == 200


def test_per_category_tokens_reconcile_to_real_total():
    """Largest-remainder apportionment: integers sum to the real input total
    regardless of awkward weights/rounding."""
    segments = PromptSegments(
        user_prompt="u" * 333,
        coordination_context="c" * 777,
        tool_output_chars=999,
    )
    usage = TurnUsage(input_tokens=1234, cache_read_tokens=4321, output_tokens=50)
    attr = attribute_turn(segments, usage)
    input_sum = sum(
        c.tokens for k, c in attr.categories.items() if k != "thinking_and_output"
    )
    assert input_sum == usage.total_input_tokens
    assert attr.categories["thinking_and_output"].tokens == 50


def test_no_cache_estimates_system_from_segment():
    """When no cache is reported, system prompt is estimated and carved out of
    the fresh input alongside the other categories."""
    segments = PromptSegments(
        system_prompt="s" * 800,  # ~200 tok
        user_prompt="u" * 800,  # ~200 tok
    )
    usage = TurnUsage(input_tokens=400)  # no cache
    attr = attribute_turn(segments, usage)
    # 400 split 1:1 between system and user
    assert attr.categories["system_instructions"].tokens == 200
    assert attr.categories["user_messages"].tokens == 200


def test_no_segments_assigns_fresh_input_to_user():
    segments = PromptSegments()
    usage = TurnUsage(input_tokens=500, cache_read_tokens=100)
    attr = attribute_turn(segments, usage)
    assert attr.categories["user_messages"].tokens == 500
    assert attr.categories["cache_reads"].tokens == 100
    assert attr.categories["system_instructions"].tokens == 0


def test_cost_apportioned_by_token_share():
    segments = PromptSegments(user_prompt="u" * 400)
    usage = TurnUsage(input_tokens=100, output_tokens=100, cost_usd=1.0)
    attr = attribute_turn(segments, usage)
    total_cost = sum(c.cost_usd for c in attr.categories.values())
    assert total_cost == pytest.approx(1.0, abs=1e-9)
    # 100 input (user) + 100 output -> each half the cost
    assert attr.categories["user_messages"].cost_usd == pytest.approx(0.5)
    assert attr.categories["thinking_and_output"].cost_usd == pytest.approx(0.5)


def test_cache_reads_cost_weighted_at_cache_rate():
    """#2234 D4: 1000 cache reads weigh like 100 base tokens in the cost split."""
    segments = PromptSegments(user_prompt="u" * 400)
    usage = TurnUsage(
        input_tokens=100, output_tokens=100, cache_read_tokens=1000, cost_usd=1.0
    )
    attr = attribute_turn(segments, usage)
    for key in ("user_messages", "cache_reads", "thinking_and_output"):
        assert attr.categories[key].cost_usd == pytest.approx(1 / 3)
    assert sum(c.cost_usd for c in attr.categories.values()) == pytest.approx(1.0)


def _window_agg(**extra) -> dict:
    return {
        "version": 1,
        "turns": 1,
        "totalInputTokens": 20_000,
        "outputTokens": 0,
        "totalCostUsd": 0.0,
        "categories": {
            "user_messages": {"tokens": 20_000, "costUsd": 0.0},
        },
        "model": "claude-sonnet-4-5",
        "maxTokens": 200_000,
        "updatedAt": None,
        **extra,
    }


def test_pct_of_window_math():
    attr_dict = render_breakdown(
        _window_agg(lastContextTokens=20_000, lastContextWindow=200_000)
    )
    # 20k / 200k = 10%
    assert attr_dict["pctOfWindow"] == pytest.approx(10.0)
    assert attr_dict["contextTokens"] == 20_000
    assert attr_dict["contextWindow"] == 200_000
    user = _cat(attr_dict, "user_messages")
    assert user["pctOfTotal"] == pytest.approx(100.0)
    assert "pctOfWindow" not in user

    # Not measured: no share at all, never the cumulative figure.
    unknown = render_breakdown(_window_agg())
    assert unknown["pctOfWindow"] is None
    assert unknown["contextTokens"] is None
    assert unknown["contextWindow"] is None
    # A bad stored value renders null and cannot raise.
    assert render_breakdown(_window_agg(lastContextTokens="x"))["pctOfWindow"] is None
    assert render_breakdown(_window_agg(lastContextTokens=True))["pctOfWindow"] is None

    # Capped at 100.
    over = render_breakdown(
        _window_agg(lastContextTokens=500_000, lastContextWindow=200_000)
    )
    assert over["pctOfWindow"] == pytest.approx(100.0)

    # The window stored with the count wins over a later turn's maxTokens.
    stored = render_breakdown(
        _window_agg(
            lastContextTokens=150_000, lastContextWindow=200_000, maxTokens=1_000_000
        )
    )
    assert stored["pctOfWindow"] == pytest.approx(75.0)
    # A count without a stored window falls back to maxTokens.
    assert render_breakdown(_window_agg(lastContextTokens=50_000))["contextWindow"] == (
        200_000
    )


def test_issue_2234_two_turn_incident(tmp_path: Path):
    """#2234: 2 turns reported pctOfWindow 988.05 and 1.97M 'system' tokens."""
    seg = PromptSegments(user_prompt="u" * 400)

    def turn(spec_dir: Path, model: str, context_tokens: int = 150_000) -> dict:
        usage = TurnUsage(
            input_tokens=40,
            output_tokens=500,
            cache_read_tokens=958_000,
            cache_creation_tokens=30_000,
            cost_usd=0.565,
            context_tokens=context_tokens,
        )
        return record_turn(spec_dir, seg, usage, model=model, duration_ms=1)

    incident = tmp_path / "incident"
    incident.mkdir()
    turn(incident, "claude-sonnet-4-5")
    b = turn(incident, "claude-sonnet-4-5")
    assert b["turns"] == 2
    assert b["totalInputTokens"] == 1_976_080
    assert b["pctOfWindow"] == pytest.approx(75.0)
    assert b["contextTokens"] == 150_000
    assert _cat(b, "cache_reads")["tokens"] == 1_916_000
    assert _cat(b, "system_instructions")["tokens"] == 60_000
    assert b["totalCostUsd"] == pytest.approx(1.13)
    assert sum(c["costUsd"] for c in b["categories"]) == pytest.approx(1.13, abs=1e-4)
    on_disk = json.loads(usage_file_path(incident).read_text())
    assert on_disk["lastContextTokens"] == 150_000

    # D1b: an unsuffixed catalogued model gets its catalog window (1M).
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    opus = turn(fresh, "claude-opus-5-5")
    assert opus["pctOfWindow"] == pytest.approx(15.0)
    assert opus["contextWindow"] == 1_000_000

    # An unmeasured later turn on a bigger window keeps the measured pair.
    later = turn(incident, "claude-opus-5-5", context_tokens=0)
    assert later["maxTokens"] == 1_000_000
    assert later["contextTokens"] == 150_000
    assert later["contextWindow"] == 200_000
    assert later["pctOfWindow"] == pytest.approx(75.0)


def test_context_window_for_model():
    assert context_window_for_model("claude-sonnet-4-5-20250929") == 200_000
    assert context_window_for_model("claude-opus-4-8[1m]") == 1_000_000
    assert context_window_for_model(None) == 200_000
    # #2234 D1b: the model catalog wins over the suffix rule.
    assert context_window_for_model("claude-opus-5-5") == 1_000_000
    assert context_window_for_model("claude-sonnet-5-5") == 1_000_000
    assert context_window_for_model("claude-haiku-4-5-20251001") == 200_000
    assert context_window_for_model("no-such-model") == 200_000


class _FakeAssistant:
    def __init__(self, usage, parent_tool_use_id=None):
        self.content = []
        self.usage = usage
        self.parent_tool_use_id = parent_tool_use_id


class _FakeResult:
    def __init__(self, usage):
        self.usage = usage
        self.total_cost_usd = 0.0
        self.session_id = "s"
        self.parent_tool_use_id = None


# context_tokens_of matches on the class name, as the session loop does.
_FakeAssistant.__name__ = "AssistantMessage"
_FakeResult.__name__ = "ResultMessage"


def test_context_tokens_of():
    usage = {
        "input_tokens": 5,
        "cache_read_input_tokens": 100,
        "cache_creation_input_tokens": 20,
    }
    assert context_tokens_of(_FakeAssistant(usage)) == 125
    assert context_tokens_of(_FakeAssistant(usage, parent_tool_use_id="t1")) == 0
    assert context_tokens_of(_FakeAssistant(None)) == 0
    assert context_tokens_of(_FakeResult(usage)) == 0
    assert context_tokens_of(MagicMock()) == 0
    for bad in ("unavailable", float("inf"), [1], -5):
        assert context_tokens_of(_FakeAssistant({"input_tokens": bad})) == 0


def test_record_turn_persists_and_aggregates(tmp_path: Path):
    spec_dir = tmp_path / "001-feature"
    spec_dir.mkdir()

    seg = PromptSegments(user_prompt="u" * 400, tool_output_chars=400)
    usage = TurnUsage(
        input_tokens=200, output_tokens=50, cache_read_tokens=1000, cost_usd=0.5
    )

    b1 = record_turn(spec_dir, seg, usage, model="claude-sonnet-4-5", duration_ms=900)
    assert b1["turns"] == 1
    assert usage_file_path(spec_dir).exists()

    # Second turn aggregates.
    b2 = record_turn(spec_dir, seg, usage, model="claude-sonnet-4-5", duration_ms=900)
    assert b2["turns"] == 2
    # Totals doubled.
    assert b2["totalInputTokens"] == 2 * b1["totalInputTokens"]
    assert b2["outputTokens"] == 100
    assert b2["totalCostUsd"] == pytest.approx(1.0)

    # Persisted file is valid JSON and matches read_breakdown.
    on_disk = json.loads(usage_file_path(spec_dir).read_text())
    assert on_disk["turns"] == 2
    assert read_breakdown(spec_dir)["turns"] == 2


def test_total_tokens_present_and_equals_input_plus_output(tmp_path: Path):
    """#288: ``totalTokens`` must be persisted to ``token_usage.json`` and the
    rendered breakdown, equal to ``totalInputTokens + outputTokens`` — so the
    #277 panel and raw-file consumers read a real value, not 0/missing."""
    spec_dir = tmp_path / "288-total-tokens"
    spec_dir.mkdir()

    # Known turn set: 200 fresh + 1000 cache read = 1200 input; 50 output.
    seg = PromptSegments(user_prompt="u" * 400)
    usage = TurnUsage(
        input_tokens=200, output_tokens=50, cache_read_tokens=1000, cost_usd=0.5
    )

    rendered = record_turn(
        spec_dir, seg, usage, model="claude-sonnet-4-5", duration_ms=900
    )

    # Rendered breakdown exposes the sum.
    assert rendered["totalInputTokens"] == 1200
    assert rendered["outputTokens"] == 50
    assert "totalTokens" in rendered
    assert rendered["totalTokens"] == 1200 + 50
    assert (
        rendered["totalTokens"]
        == rendered["totalInputTokens"] + rendered["outputTokens"]
    )

    # The persisted file carries the key (raw-file consumers don't go through
    # render_breakdown), and it reconciles to input + output.
    on_disk = json.loads(usage_file_path(spec_dir).read_text())
    assert "totalTokens" in on_disk
    assert (
        on_disk["totalTokens"] == on_disk["totalInputTokens"] + on_disk["outputTokens"]
    )
    assert on_disk["totalTokens"] == 1250

    # Aggregation keeps the invariant across turns.
    rendered2 = record_turn(
        spec_dir, seg, usage, model="claude-sonnet-4-5", duration_ms=900
    )
    on_disk2 = json.loads(usage_file_path(spec_dir).read_text())
    assert rendered2["totalTokens"] == 2 * 1250
    assert (
        on_disk2["totalTokens"]
        == on_disk2["totalInputTokens"] + on_disk2["outputTokens"]
    )


def test_empty_breakdown_exposes_total_tokens(tmp_path: Path):
    """An absent file still renders ``totalTokens`` (zero), never a missing key."""
    spec_dir = tmp_path / "288-empty"
    spec_dir.mkdir()
    b = read_breakdown(spec_dir)
    assert b["totalTokens"] == 0


def test_read_breakdown_empty_when_absent(tmp_path: Path):
    spec_dir = tmp_path / "002-empty"
    spec_dir.mkdir()
    b = read_breakdown(spec_dir)
    assert b["turns"] == 0
    assert b["totalInputTokens"] == 0
    # All canonical categories are present even when empty.
    keys = {c["key"] for c in b["categories"]}
    assert "system_instructions" in keys
    assert "tool_outputs" in keys


def test_record_turn_atomic_no_partial_file(tmp_path: Path):
    """A no-temp-file-left-behind check: only token_usage.json remains."""
    spec_dir = tmp_path / "003-atomic"
    spec_dir.mkdir()
    record_turn(
        spec_dir,
        PromptSegments(user_prompt="hi"),
        TurnUsage(input_tokens=10),
        duration_ms=900,
    )
    leftovers = [p.name for p in spec_dir.iterdir()]
    assert leftovers == ["token_usage.json"]


# ── per-worker attribution (#45 P1, additive) ────────────────────────────────


def test_serial_build_back_compat_scalar_unchanged(tmp_path: Path):
    """BACK-COMPAT: a single-model/serial task produces the SAME scalar
    aggregate as before AND a workers map with exactly one 'main' entry.

    The scalar fields (turns/totals/cost/model/categories) must match what a
    pre-#45 record_turn produced — the per-worker map is purely additive.
    """
    spec_dir = tmp_path / "001-serial"
    spec_dir.mkdir()
    seg = PromptSegments(user_prompt="u" * 400, tool_output_chars=400)
    usage = TurnUsage(
        input_tokens=200, output_tokens=50, cache_read_tokens=1000, cost_usd=0.5
    )
    # No worker_id passed → serial path → implicit "main" worker.
    rendered = record_turn(
        spec_dir, seg, usage, model="claude-sonnet-4-5", duration_ms=900
    )

    # Scalar aggregate is exactly as it was before the per-worker change.
    assert rendered["turns"] == 1
    assert rendered["totalInputTokens"] == 1200  # 200 fresh + 1000 cache
    assert rendered["outputTokens"] == 50
    assert rendered["totalTokens"] == 1250
    assert rendered["totalCostUsd"] == pytest.approx(0.5)
    assert rendered["model"] == "claude-sonnet-4-5"

    on_disk = json.loads(usage_file_path(spec_dir).read_text())
    # All legacy scalar keys still present and unchanged.
    assert on_disk["totalInputTokens"] == 1200
    assert on_disk["outputTokens"] == 50
    assert on_disk["totalTokens"] == 1250
    assert on_disk["totalCostUsd"] == pytest.approx(0.5)
    assert on_disk["model"] == "claude-sonnet-4-5"

    # Additive: exactly one implicit "main" worker.
    assert set(on_disk["workers"].keys()) == {"main"}
    main = on_disk["workers"]["main"]
    assert main["worker_id"] == "main"
    assert main["input_tokens"] == 1200
    assert main["output_tokens"] == 50
    assert main["total_tokens"] == 1250
    assert main["cost_usd"] == pytest.approx(0.5)


def test_two_workers_two_models_produce_two_records(tmp_path: Path):
    """Two workers on two providers/models → two worker records, each carrying
    its own provider/model/tokens/cost; the scalar aggregate still sums both."""
    spec_dir = tmp_path / "002-parallel"
    spec_dir.mkdir()

    # Worker A: Claude, with cost.
    record_turn(
        spec_dir,
        PromptSegments(user_prompt="a" * 400),
        TurnUsage(input_tokens=300, output_tokens=40, cost_usd=0.30),
        model="claude-sonnet-4-5",
        worker_id="sub-A",
        subtask_id="sub-A",
        provider="claude",
        phase="coding",
        duration_ms=1500,
    )
    # Worker B: local Ollama, cost_usd = 0 but tokens > 0.
    record_turn(
        spec_dir,
        PromptSegments(user_prompt="b" * 400),
        TurnUsage(input_tokens=500, output_tokens=60, cost_usd=0.0),
        model="ollama:llama3",
        worker_id="sub-B",
        subtask_id="sub-B",
        provider="ollama",
        phase="coding",
        duration_ms=2200,
    )

    on_disk = json.loads(usage_file_path(spec_dir).read_text())
    workers = on_disk["workers"]
    assert set(workers.keys()) == {"sub-A", "sub-B"}

    a = workers["sub-A"]
    assert a["provider"] == "claude"
    assert a["model"] == "claude-sonnet-4-5"
    assert a["input_tokens"] == 300
    assert a["output_tokens"] == 40
    assert a["total_tokens"] == 340
    assert a["cost_usd"] == pytest.approx(0.30)
    assert a["duration_ms"] == 1500

    b = workers["sub-B"]
    assert b["provider"] == "ollama"
    assert b["model"] == "ollama:llama3"
    assert b["cost_usd"] == 0.0  # local provider → no cost
    assert b["total_tokens"] == 560

    # Scalar aggregate sums both workers (back-compat invariant).
    assert on_disk["totalInputTokens"] == 800
    assert on_disk["outputTokens"] == 100
    assert on_disk["totalCostUsd"] == pytest.approx(0.30)
    assert on_disk["turns"] == 2


def test_same_worker_accumulates_across_turns(tmp_path: Path):
    """Multiple turns for one worker accumulate into a single record."""
    spec_dir = tmp_path / "003-accum"
    spec_dir.mkdir()
    for _ in range(2):
        record_turn(
            spec_dir,
            PromptSegments(user_prompt="x" * 400),
            TurnUsage(input_tokens=100, output_tokens=10, cost_usd=0.1),
            model="claude-sonnet-4-5",
            worker_id="sub-A",
            provider="claude",
            duration_ms=750,
        )
    rec = json.loads(usage_file_path(spec_dir).read_text())["workers"]["sub-A"]
    assert rec["input_tokens"] == 200
    assert rec["output_tokens"] == 20
    assert rec["total_tokens"] == 220
    assert rec["cost_usd"] == pytest.approx(0.2)
    # Wall-clock accumulates alongside the tokens (#1100).
    assert rec["duration_ms"] == 1500


# -- #1398: cache creation vs cache reads, kept apart -------------------------


def _split_turn(spec_dir: Path, read: int, creation: int, worker: str = "main"):
    seg = PromptSegments(user_prompt="u" * 400)
    usage = TurnUsage(
        input_tokens=100,
        output_tokens=10,
        cache_read_tokens=read,
        cache_creation_tokens=creation,
    )
    return record_turn(
        spec_dir, seg, usage, model="claude-sonnet-4-5", worker_id=worker, duration_ms=1
    )


def test_cache_split_is_stored_and_system_instructions_holds_only_writes(tmp_path):
    b = _split_turn(tmp_path, read=900, creation=100)
    assert (b["cacheReadTokens"], b["cacheCreationTokens"]) == (900, 100)
    assert b["cacheHitRate"] == pytest.approx(0.9)
    assert _cat(b, "system_instructions")["tokens"] == 100
    assert _cat(b, "cache_reads")["tokens"] == 900
    assert sum(c["tokens"] for c in b["categories"]) == b["totalInputTokens"] + 10
    on_disk = json.loads(usage_file_path(tmp_path).read_text())
    assert (on_disk["cacheReadTokens"], on_disk["cacheCreationTokens"]) == (900, 100)


def test_cache_split_accumulates_across_turns_and_per_worker(tmp_path):
    _split_turn(tmp_path, read=900, creation=100, worker="s1")
    b = _split_turn(tmp_path, read=50, creation=950, worker="s2")
    assert (b["cacheReadTokens"], b["cacheCreationTokens"]) == (950, 1050)
    workers = json.loads(usage_file_path(tmp_path).read_text())["workers"]
    assert (
        workers["s1"]["cache_read_tokens"],
        workers["s1"]["cache_creation_tokens"],
    ) == (
        900,
        100,
    )
    assert (
        workers["s2"]["cache_read_tokens"],
        workers["s2"]["cache_creation_tokens"],
    ) == (
        50,
        950,
    )


def test_legacy_file_without_the_split_loads_as_zero(tmp_path):
    legacy = {"version": 1, "turns": 3, "totalInputTokens": 10, "categories": {}}
    usage_file_path(tmp_path).write_text(json.dumps(legacy))
    b = read_breakdown(tmp_path)
    assert (b["cacheReadTokens"], b["cacheCreationTokens"]) == (0, 0)
    assert b["cacheHitRate"] is None
    assert b["pctOfWindow"] is None
    assert b["contextTokens"] is None
    assert b["contextWindow"] is None


def test_provider_without_cache_reports_zero_split_and_no_hit_rate(tmp_path):
    b = _split_turn(tmp_path, read=0, creation=0)
    assert (b["cacheReadTokens"], b["cacheCreationTokens"]) == (0, 0)
    assert b["cacheHitRate"] is None
    # The no-cache path still estimates system_instructions from its segment.
    assert "system_instructions" in {c["key"] for c in b["categories"]}


def test_read_breakdown_phase_models_and_qa_evidence(tmp_path):
    """#2233 D5: deduped/sorted phaseModels; qaEvidence null when file missing."""
    canonical = tmp_path / "main"
    canonical.mkdir()
    base = read_breakdown(tmp_path / "none", canonical)
    assert base["phaseModels"] == {} and base["qaEvidence"] is None
    (canonical / "model_identities.json").write_text(
        json.dumps([{"phase": "qa", "model": "z"}, {"phase": "qa", "model": "y"}] * 2)
    )
    (canonical / "qa_evidence.json").write_text(json.dumps({"k": 1}))
    out = read_breakdown(tmp_path / "none", canonical)
    assert out["phaseModels"] == {"qa": ["y", "z"]}
    assert out["qaEvidence"] == {"k": 1}
    # Internal render calls (record_turn) stay unchanged.
    assert "phaseModels" not in render_breakdown({})


def test_read_breakdown_ignores_malformed_readback(tmp_path):
    (tmp_path / "model_identities.json").write_text("broken")
    (tmp_path / "qa_evidence.json").write_text("broken")
    out = read_breakdown(tmp_path)
    assert out["phaseModels"] == {}
    assert out["qaEvidence"] is None
    (tmp_path / "model_identities.json").write_text(json.dumps([{"phase": "coding"}]))
    (tmp_path / "qa_evidence.json").write_text("[]")
    out = read_breakdown(tmp_path)
    assert out["phaseModels"] == {}
    assert out["qaEvidence"] is None


# -- #2234: the session carries the latest main-thread call's input ----------


async def test_session_payload_carries_last_main_thread_context(tmp_path, monkeypatch):
    """Drives the real session loop: last main-thread call wins, a subagent
    call and unusable usage are ignored, and nothing ends the session."""
    import agents.session as session  # noqa: PLC0415

    def usage(tokens):
        return {"input_tokens": tokens}

    messages = [
        _FakeAssistant(usage(1_000)),
        _FakeAssistant(usage(150_000)),
        _FakeAssistant(usage(9_000), parent_tool_use_id="t1"),
        _FakeAssistant(None),
        _FakeAssistant(usage("unavailable")),
        _FakeResult(
            {
                "input_tokens": 40,
                "output_tokens": 5,
                "cache_read_input_tokens": 958_000,
                "cache_creation_input_tokens": 30_000,
            }
        ),
    ]

    async def fake(_client, *, caller):  # noqa: ARG001
        for msg in messages:
            yield msg

    class _Client:
        async def query(self, _msg):
            return None

    monkeypatch.setattr(session, "safe_receive_messages", fake)
    status, _text, info = await session.run_agent_session(_Client(), "m", tmp_path)
    assert status != "error"
    assert info["usage"]["context_tokens"] == 150_000
    assert info["usage"]["cache_read_tokens"] == 958_000


def test_producers_pass_context_tokens():
    """Both record_turn producers hand the session's context_tokens on."""
    for name in ("coder.py", "parallel_integration.py"):
        src = (_BACKEND / "agents" / name).read_text(encoding="utf-8")
        assert '.get("context_tokens", 0)' in src, name
