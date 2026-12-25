"""Tests for the RFC-0001 completion-event emitter (AIFactory side, #342)."""

from __future__ import annotations

import json
import sys
import urllib.request
from pathlib import Path
from typing import Any

import pytest

_WS = Path(__file__).resolve().parents[1]
if str(_WS) not in sys.path:
    sys.path.insert(0, str(_WS))

from server.services import completion as _completion_mod  # noqa: E402
from server.services.completion import (  # noqa: E402
    SERVICE_NAME,
    build_completion_event,
    build_worker_event,
    build_worker_progress_event,
    correlation_key,
    emit_terminal_completion,
    emit_worker_completion,
    emit_worker_progress,
    mark_transcript_dispatch,
    notify_completion,
    read_contract_key,
    read_issue_number,
    read_issue_repo,
    read_usage,
)

# Post-#471 CloudEvents core: the legacy `updated_at` duplicate was dropped in
# favour of the canonical CloudEvents `time`.
_RFC_CORE = {"correlation_key", "service", "task_id", "status", "phase", "time"}


def _spec_with_issue(tmp_path: Path, issue=None, *, key="metadata") -> Path:
    spec = tmp_path / "spec"
    spec.mkdir(parents=True, exist_ok=True)
    reqs: dict = {}
    if issue is not None:
        if key == "metadata":
            reqs["metadata"] = {"githubIssueNumber": issue}
        else:
            reqs["githubIssue"] = {"number": issue}
    (spec / "requirements.json").write_text(json.dumps(reqs))
    return spec


# ── issue-number reading ─────────────────────────────────────────────────────


def test_read_issue_from_metadata(tmp_path):
    assert read_issue_number(_spec_with_issue(tmp_path, 412)) == 412


def test_read_issue_from_github_issue_block(tmp_path):
    assert read_issue_number(_spec_with_issue(tmp_path, 77, key="githubIssue")) == 77


def test_read_issue_absent_is_none(tmp_path):
    assert read_issue_number(_spec_with_issue(tmp_path)) is None
    assert read_issue_number(tmp_path / "nope") is None  # no requirements.json


# ── correlation key + envelope ───────────────────────────────────────────────


def test_correlation_key_issue_vs_synthetic() -> None:
    # Through the event builder: the key follows the event's task id, not its
    # spec id, and an issue number without a repo is still synthetic.
    for number in (412, None):
        ev = build_completion_event(
            task_id="proj:spec-9", spec_id="spec-9", status="done", issue_number=number
        )
        assert ev["correlation_key"] == "af-proj:spec-9"


def _spec_with(tmp_path: Path, name: str, requirements: dict[str, object]) -> Path:
    d = tmp_path / name
    d.mkdir()
    (d / "requirements.json").write_text(json.dumps(requirements))
    return d


def _contract(spec_dir: Path, key: object) -> None:
    context = spec_dir / "context"
    context.mkdir()
    (context / "task_contract.json").write_text(json.dumps({"correlation_key": key}))


@pytest.mark.parametrize("key", ["pf-337-x", "o/r#5"])
def test_read_contract_key_accepts_valid_keys(tmp_path: Path, key: str) -> None:
    spec = _spec_with(tmp_path, "s", {})
    _contract(spec, key)
    assert read_contract_key(spec) == key


@pytest.mark.parametrize(
    "value", [42, "42", "", "x" * 129, "bad key", "bad\nkey", "-bad"]
)
def test_read_contract_key_rejects_invalid_values(
    tmp_path: Path, value: object
) -> None:
    spec = _spec_with(tmp_path, "s", {})
    _contract(spec, value)
    assert read_contract_key(spec) is None


def test_read_contract_key_handles_missing_or_malformed_file(tmp_path: Path) -> None:
    spec = _spec_with(tmp_path, "s", {})
    assert read_contract_key(spec) is None
    context = spec / "context"
    context.mkdir()
    file = context / "task_contract.json"
    for content in ("{", "[]"):
        file.write_text(content)
        assert read_contract_key(spec) is None


def test_contract_key_precedence() -> None:
    assert correlation_key("p:s", 5, "o/r", "pf-337-x") == "o/r#5"
    assert correlation_key("p:s", None, contract_key="pf-337-x") == "pf-337-x"
    for invalid in (None, "42", "", "bad key", "-bad"):
        assert correlation_key("p:s", None, contract_key=invalid) == "af-p:s"


def test_builders_use_contract_key() -> None:
    common = {
        "task_id": "p:s",
        "spec_id": "s",
        "issue_number": None,
        "contract_key": "pf-337-x",
    }
    events = (
        build_completion_event(status="done", **common),
        build_worker_event(worker={"worker_id": "w"}, **common),
        build_worker_progress_event(worker={"worker_id": "w"}, **common),
    )
    assert [event["correlation_key"] for event in events] == ["pf-337-x"] * 3


def test_spec_emitters_use_contract_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = _spec_with(tmp_path, "s", {})
    _contract(spec, "pf-337-x")
    monkeypatch.setenv("AIFACTORY_WORKER_PROGRESS_INTERVAL_S", "0")
    common = {"task_id": "p:s", "spec_id": "s", "project_id": "p"}
    worker = {"worker_id": "contract-key-test", "total_tokens": 1}
    events = (
        emit_terminal_completion(spec, status="done", **common),
        emit_worker_completion(spec_dir=spec, worker=worker, **common),
        emit_worker_progress(spec_dir=spec, worker=worker, **common),
        _completion_mod.emit_usage_snapshot(
            spec, status="running", usage={"total_tokens": 1}, **common
        ),
    )
    assert all(
        event is not None and event["correlation_key"] == "pf-337-x" for event in events
    )


def test_key_is_scoped_to_the_repo(tmp_path: Path) -> None:
    keys: list[str] = []
    for name, repo in (("s1", "a/x"), ("s2", "b/y")):
        d = _spec_with(
            tmp_path,
            name,
            {"metadata": {"githubIssueNumber": 7}, "provenance": {"repo": repo}},
        )
        ev = build_completion_event(
            task_id="t",
            spec_id=name,
            status="done",
            issue_number=read_issue_number(d),
            repo=read_issue_repo(d),
        )
        keys.append(ev["correlation_key"])
        assert ev["correlation"]["repo"] is None  # no project record (#2364)
    assert keys == ["a/x#7", "b/y#7"]


def test_read_issue_repo_parses_the_issue_url_and_falls_back_to_synthetic(
    tmp_path: Path,
) -> None:
    d = _spec_with(
        tmp_path,
        "s1",
        {"githubIssue": {"number": 7, "url": "https://github.com/o/r/issues/7"}},
    )
    assert read_issue_repo(d) == "o/r"
    bare = _spec_with(tmp_path, "s2", {"githubIssue": {"number": 7}})
    assert read_issue_repo(bare) is None
    assert correlation_key("proj:s2", 7, read_issue_repo(bare)) == "af-proj:s2"


def test_envelope_has_rfc_core_fields():
    ev = build_completion_event(
        task_id="proj:spec-9",
        spec_id="spec-9",
        status="done",
        issue_number=412,
        updated_at="2026-06-04T16:00:00+00:00",
    )
    assert _RFC_CORE <= set(ev)
    assert ev["service"] == SERVICE_NAME == "aifactory"
    assert ev["correlation_key"] == "af-proj:spec-9"
    assert ev["task_id"] == "proj:spec-9"
    assert ev["correlation"]["issue_number"] == 412


def test_envelope_synthetic_key_when_no_issue():
    ev = build_completion_event(
        task_id="proj:spec-9",
        spec_id="spec-9",
        status="done",
        issue_number=None,
    )
    assert ev["correlation_key"] == "af-proj:spec-9"
    assert ev["correlation"]["issue_number"] is None


def test_synthetic_key_is_logged(caplog):
    """The fallback must announce itself (#1418).

    It is correct for a spec with no issue, but identical on the wire to a
    DROPPED issue number — and then this event's usage block lands on a key no
    rollup joins on. Silence is what made that take a live-pod dig to find.
    """
    with caplog.at_level("INFO", logger=_completion_mod.logger.name):
        build_completion_event(
            task_id="proj:spec-9", spec_id="spec-9", status="done", issue_number=None
        )
    assert any("af-proj:spec-9" in r.getMessage() for r in caplog.records), caplog.text


def test_real_issue_key_is_not_logged(caplog):
    """The correlated path stays quiet — this fires on every terminal event."""
    with caplog.at_level("INFO", logger=_completion_mod.logger.name):
        build_completion_event(
            task_id="proj:spec-9",
            spec_id="spec-9",
            status="done",
            issue_number=412,
            repo="o/r",
        )
    assert not any("synthetic key" in r.getMessage() for r in caplog.records)


def test_contract_key_has_no_synthetic_diagnostic(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level("INFO", logger=_completion_mod.logger.name):
        build_completion_event(
            task_id="p:s",
            spec_id="s",
            status="done",
            issue_number=None,
            contract_key="pf-337-x",
        )
    assert not any("synthetic key" in r.getMessage() for r in caplog.records)


def test_issue_without_repo_logs_the_synthetic_key(caplog):
    """An issue with no repo also falls back to af-<task_id> (#1960): say so."""
    with caplog.at_level("INFO", logger=_completion_mod.logger.name):
        build_completion_event(
            task_id="proj:spec-9", spec_id="spec-9", status="done", issue_number=412
        )
    assert any(
        "no issue repo" in r.getMessage() and "af-proj:spec-9" in r.getMessage()
        for r in caplog.records
    ), caplog.text


# ── transport (best-effort) ──────────────────────────────────────────────────


def test_webhook_posts_envelope(tmp_path, monkeypatch):
    monkeypatch.setenv("AIFACTORY_COMPLETION_WEBHOOK", "http://hook.test/c")
    monkeypatch.setenv("APP_API_TOKEN", "test-token")
    monkeypatch.delenv("AIFACTORY_COMPLETION_SENTINEL", raising=False)
    captured = {}

    class _Resp:
        def close(self):
            pass

    def _fake(req, timeout=None):
        captured["url"] = req.full_url
        captured["body"] = json.loads(req.data.decode())
        captured["authorization"] = req.get_header("Authorization")
        return _Resp()

    import urllib.request

    monkeypatch.setattr(urllib.request, "urlopen", _fake)

    ev = build_completion_event(task_id="t", spec_id="s", status="done", issue_number=1)
    notify_completion(ev)
    assert captured["url"] == "http://hook.test/c"
    assert captured["body"]["service"] == "aifactory"
    assert captured["authorization"] == "Bearer test-token"


def test_webhook_failure_is_swallowed(tmp_path, monkeypatch):
    monkeypatch.setenv("AIFACTORY_COMPLETION_WEBHOOK", "http://hook.test/c")

    def _boom(req, timeout=None):
        raise OSError("refused")

    import urllib.request

    monkeypatch.setattr(urllib.request, "urlopen", _boom)
    # Must not raise.
    notify_completion(
        build_completion_event(task_id="t", spec_id="s", status="done", issue_number=1)
    )


def test_sentinel_written_when_enabled(tmp_path, monkeypatch):
    monkeypatch.setenv("AIFACTORY_COMPLETION_SENTINEL", "1")
    monkeypatch.delenv("AIFACTORY_COMPLETION_WEBHOOK", raising=False)
    spec = tmp_path / "spec"
    ev = build_completion_event(task_id="t", spec_id="s", status="done", issue_number=1)
    notify_completion(ev, spec_dir=spec)
    assert (
        json.loads((spec / "COMPLETED.json").read_text())["correlation_key"] == "af-t"
    )


# ── end-to-end ───────────────────────────────────────────────────────────────


def test_failed_terminal_emits_failed_status(tmp_path, monkeypatch):
    """A failed build (never marked 'done') still emits a conformant event."""
    monkeypatch.delenv("AIFACTORY_COMPLETION_WEBHOOK", raising=False)
    monkeypatch.delenv("AIFACTORY_COMPLETION_SENTINEL", raising=False)
    spec = _spec_with_issue(tmp_path, 412)
    ev = emit_terminal_completion(
        spec,
        task_id="proj:spec-9",
        project_id="proj",
        spec_id="spec-9",
        status="failed",
    )
    assert _RFC_CORE <= set(ev)
    assert ev["service"] == "aifactory"
    assert ev["status"] == "failed"
    assert ev["correlation_key"] == "af-proj:spec-9"


def test_emit_fetches_the_jobs_gate_marker(tmp_path, monkeypatch):
    """#1550: the packed Job's gate-evidence marker is pulled before emitting."""
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "backend"))
    monkeypatch.delenv("AIFACTORY_COMPLETION_WEBHOOK", raising=False)
    monkeypatch.delenv("AIFACTORY_COMPLETION_SENTINEL", raising=False)
    calls = []
    monkeypatch.setattr(
        "core.workspace_fetch.maybe_fetch_gate_marker", lambda _d, s: calls.append(s)
    )
    spec = _spec_with_issue(tmp_path, 412)
    emit_terminal_completion(
        spec, task_id="proj:spec-9", project_id="proj", spec_id="spec-9", status="done"
    )
    assert calls == ["spec-9"]


def test_emit_terminal_completion_builds_from_spec(tmp_path, monkeypatch):
    monkeypatch.delenv("AIFACTORY_COMPLETION_WEBHOOK", raising=False)
    monkeypatch.delenv("AIFACTORY_COMPLETION_SENTINEL", raising=False)
    spec = _spec_with_issue(tmp_path, 412)
    ev = emit_terminal_completion(
        spec,
        task_id="proj:spec-9",
        project_id="proj",
        spec_id="spec-9",
        status="done",
    )
    assert ev["service"] == "aifactory"
    assert ev["correlation_key"] == "af-proj:spec-9"
    assert ev["status"] == "done"
    assert ev["task_id"] == "proj:spec-9"


# ── RFC-0001 v1.1 usage block ────────────────────────────────────────────────


def _write_usage(spec_dir: Path, **fields) -> None:
    (spec_dir / "token_usage.json").write_text(json.dumps(fields))


def test_read_usage_maps_token_attribution_fields(tmp_path):
    spec = tmp_path / "spec"
    spec.mkdir()
    _write_usage(
        spec,
        totalInputTokens=2400,
        outputTokens=100,
        totalTokens=2500,
        totalCostUsd=1.25,
        model="claude-sonnet-4-6",
    )
    assert read_usage(spec) == {
        "input_tokens": 2400,
        "output_tokens": 100,
        "total_tokens": 2500,
        "cost_usd": 1.25,
        "model": "claude-sonnet-4-6",
    }


def test_read_usage_carries_the_cache_split_when_reported(tmp_path):
    """#1398: the split rides along; every pre-existing key is unchanged."""
    spec = tmp_path / "spec"
    spec.mkdir()
    _write_usage(
        spec,
        totalInputTokens=2400,
        outputTokens=100,
        totalTokens=2500,
        totalCostUsd=1.25,
        model="claude-sonnet-4-6",
        cacheReadTokens=1800,
        cacheCreationTokens=200,
    )
    assert read_usage(spec) == {
        "input_tokens": 2400,
        "output_tokens": 100,
        "total_tokens": 2500,
        "cost_usd": 1.25,
        "model": "claude-sonnet-4-6",
        "cache_read_tokens": 1800,
        "cache_creation_tokens": 200,
    }


def test_read_usage_none_when_absent_or_empty(tmp_path):
    spec = tmp_path / "spec"
    spec.mkdir()
    assert read_usage(spec) is None  # no token_usage.json
    _write_usage(spec, totalInputTokens=0, outputTokens=0)
    assert read_usage(spec) is None  # zero tokens → omit the block


def test_read_usage_derives_total_when_missing(tmp_path):
    spec = tmp_path / "spec"
    spec.mkdir()
    _write_usage(spec, totalInputTokens=10, outputTokens=5)  # no totalTokens
    assert read_usage(spec)["total_tokens"] == 15


def test_envelope_includes_usage_when_supplied():
    ev = build_completion_event(
        task_id="t",
        spec_id="s",
        status="done",
        issue_number=1,
        usage={
            "input_tokens": 10,
            "output_tokens": 2,
            "total_tokens": 12,
            "cost_usd": 0.01,
            "model": "claude-sonnet-4-6",
        },
    )
    assert ev["usage"]["total_tokens"] == 12
    assert ev["specversion"] == "1.0"


def test_envelope_omits_usage_when_absent():
    ev = build_completion_event(task_id="t", spec_id="s", status="done", issue_number=1)
    assert "usage" not in ev  # additive — omitted when there's nothing to report


def test_emit_reads_usage_from_token_usage_json(tmp_path, monkeypatch):
    monkeypatch.delenv("AIFACTORY_COMPLETION_WEBHOOK", raising=False)
    monkeypatch.delenv("AIFACTORY_COMPLETION_SENTINEL", raising=False)
    spec = _spec_with_issue(tmp_path, 412)
    _write_usage(
        spec,
        totalInputTokens=2400,
        outputTokens=100,
        totalTokens=2500,
        totalCostUsd=1.25,
        model="claude-sonnet-4-6",
    )
    ev = emit_terminal_completion(
        spec,
        task_id="proj:spec-9",
        project_id="proj",
        spec_id="spec-9",
        status="done",
    )
    assert ev["usage"] == {
        "input_tokens": 2400,
        "output_tokens": 100,
        "total_tokens": 2500,
        "cost_usd": 1.25,
        "model": "claude-sonnet-4-6",
    }


# ── #466 additive envelope upgrade: id + CloudEvents-core + trace context ─────

import re  # noqa: E402

_UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
_TRACEPARENT_RE = re.compile(r"^[0-9a-f]{2}-[0-9a-f]{32}-[0-9a-f]{16}-[0-9a-f]{2}$")


def _base_event(**overrides):
    kw = {
        "task_id": "proj:spec-9",
        "spec_id": "spec-9",
        "status": "done",
        "issue_number": 412,
    }
    kw.update(overrides)
    return build_completion_event(**kw)


def test_471_cutover_dropped_legacy_duplicates():
    """The #471 CloudEvents cutover removed the legacy ``schema_version`` /
    ``event`` / ``updated_at`` duplicates. The bespoke correlation fields
    consumers still read remain, and ``time`` is the canonical occurrence time."""
    ev = _base_event(updated_at="2026-06-04T16:00:00+00:00")
    for kept in (
        "correlation_key",
        "service",
        "task_id",
        "status",
        "phase",
        "correlation",
    ):
        assert kept in ev, kept
    for dropped in ("updated_at", "schema_version", "event"):
        assert dropped not in ev, dropped
    assert ev["service"] == "aifactory"
    assert ev["time"] == "2026-06-04T16:00:00+00:00"


def test_envelope_has_idempotency_id():
    ev = _base_event()
    assert _UUID_RE.match(ev["id"]), ev["id"]


def test_event_id_unique_per_call_but_pinnable():
    # Distinct events get distinct ids…
    assert _base_event()["id"] != _base_event()["id"]
    # …but an explicit id makes a rebuild reproduce the same event (relay dedup).
    pinned = _base_event(event_id="11111111-1111-4111-8111-111111111111")
    again = _base_event(event_id="11111111-1111-4111-8111-111111111111")
    assert pinned["id"] == again["id"] == "11111111-1111-4111-8111-111111111111"


def test_envelope_has_cloudevents_core_fields(monkeypatch):
    monkeypatch.delenv("AIFACTORY_EVENT_SOURCE", raising=False)
    ev = _base_event(updated_at="2026-06-04T16:00:00+00:00")
    assert ev["specversion"] == "1.0"
    assert ev["type"] == "io.factory.aifactory.completion"
    assert ev["source"] == "/aifactory"
    # CloudEvents `time` mirrors the occurrence time.
    assert ev["time"] == "2026-06-04T16:00:00+00:00"


def test_source_overridable_by_env(monkeypatch):
    monkeypatch.setenv("AIFACTORY_EVENT_SOURCE", "/aifactory/prod-eu")
    assert _base_event()["source"] == "/aifactory/prod-eu"


def test_traceparent_is_valid_w3c_and_propagates():
    ev = _base_event()
    assert _TRACEPARENT_RE.match(ev["traceparent"]), ev["traceparent"]
    assert "tracestate" not in ev  # omitted unless supplied
    inbound = "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01"
    propagated = _base_event(traceparent=inbound, tracestate="rojo=00f067aa0ba902b7")
    assert propagated["traceparent"] == inbound
    assert propagated["tracestate"] == "rojo=00f067aa0ba902b7"


def test_envelope_validates_against_published_schema():
    """AC #466: the event validates against the published RFC-0001/CloudEvents
    schema (run in CI)."""
    jsonschema = __import__("pytest").importorskip("jsonschema")
    schema = json.loads(
        (_WS / "server" / "services" / "completion_event.schema.json").read_text()
    )
    ev = _base_event(
        updated_at="2026-06-04T16:00:00+00:00",
        usage={
            "input_tokens": 10,
            "output_tokens": 2,
            "total_tokens": 12,
            "cost_usd": 0.01,
            "model": "claude-sonnet-4-6",
        },
    )
    jsonschema.validate(ev, schema)  # raises on non-conformance


def test_synthetic_correlation_event_validates_against_schema():
    jsonschema = __import__("pytest").importorskip("jsonschema")
    schema = json.loads(
        (_WS / "server" / "services" / "completion_event.schema.json").read_text()
    )
    ev = build_completion_event(
        task_id="proj:spec-9",
        spec_id="spec-9",
        status="failed",
        issue_number=None,
    )
    jsonschema.validate(ev, schema)


# ── #45 P1: v1.3 per-worker usage (workers[] + by_provider/by_model) ──────────


def _worker(wid, provider, model, *, in_t, out_t, cost, dur=0):
    return {
        "worker_id": wid,
        "phase": "coding",
        "subtask_id": wid,
        "provider": provider,
        "model": model,
        "input_tokens": in_t,
        "output_tokens": out_t,
        "total_tokens": in_t + out_t,
        "cost_usd": cost,
        "duration_ms": dur,
    }


def test_read_usage_serial_back_compat_one_main_worker(tmp_path):
    """BACK-COMPAT: a serial single-model task still produces the same scalar
    usage block, plus a one-entry 'main' workers list."""
    spec = tmp_path / "spec"
    spec.mkdir()
    (spec / "token_usage.json").write_text(
        json.dumps(
            {
                "totalInputTokens": 1200,
                "outputTokens": 50,
                "totalTokens": 1250,
                "totalCostUsd": 0.5,
                "model": "claude-sonnet-4-6",
                "workers": {
                    "main": _worker(
                        "main",
                        "claude",
                        "claude-sonnet-4-6",
                        in_t=1200,
                        out_t=50,
                        cost=0.5,
                    ),
                },
            }
        )
    )
    usage = read_usage(spec)
    # Scalar block is exactly the pre-#45 shape.
    assert usage["input_tokens"] == 1200
    assert usage["output_tokens"] == 50
    assert usage["total_tokens"] == 1250
    assert usage["cost_usd"] == 0.5
    assert usage["model"] == "claude-sonnet-4-6"
    # Additive: one main worker + rollups.
    assert len(usage["workers"]) == 1
    assert usage["workers"][0]["worker_id"] == "main"
    assert usage["by_provider"]["claude"]["total_tokens"] == 1250
    assert usage["by_model"]["claude-sonnet-4-6"]["total_tokens"] == 1250


def test_read_usage_two_workers_rollups(tmp_path):
    """Two workers on two providers/models → workers[] + correct rollups."""
    spec = tmp_path / "spec"
    spec.mkdir()
    (spec / "token_usage.json").write_text(
        json.dumps(
            {
                "totalInputTokens": 800,
                "outputTokens": 100,
                "totalTokens": 900,
                "totalCostUsd": 0.30,
                "model": "ollama:llama3",  # scalar = last-writer
                "workers": {
                    "sub-A": _worker(
                        "sub-A",
                        "claude",
                        "claude-sonnet-4-6",
                        in_t=300,
                        out_t=40,
                        cost=0.30,
                        dur=1500,
                    ),
                    "sub-B": _worker(
                        "sub-B",
                        "ollama",
                        "ollama:llama3",
                        in_t=500,
                        out_t=60,
                        cost=0.0,
                        dur=2200,
                    ),
                },
            }
        )
    )
    usage = read_usage(spec)
    assert len(usage["workers"]) == 2
    # Deterministic order by worker_id.
    assert [w["worker_id"] for w in usage["workers"]] == ["sub-A", "sub-B"]

    bp = usage["by_provider"]
    assert set(bp) == {"claude", "ollama"}
    assert bp["claude"]["total_tokens"] == 340
    assert bp["claude"]["cost_usd"] == 0.30
    assert bp["ollama"]["total_tokens"] == 560
    assert bp["ollama"]["cost_usd"] == 0.0  # local → no cost
    assert bp["claude"]["workers"] == 1

    bm = usage["by_model"]
    assert set(bm) == {"claude-sonnet-4-6", "ollama:llama3"}
    assert bm["ollama:llama3"]["total_tokens"] == 560

    # Scalar fields preserved untouched.
    assert usage["input_tokens"] == 800
    assert usage["total_tokens"] == 900


def test_read_usage_echoes_routing_tier_when_stamped(tmp_path) -> None:
    """RFC-0014 (#803): a worker record carrying routing_tier surfaces it in the
    envelope's per-worker block, next to the actually-used model."""
    spec = tmp_path / "spec"
    spec.mkdir()
    rec = _worker("main", "claude", "claude-sonnet-4-6", in_t=100, out_t=10, cost=0.1)
    rec["routing_tier"] = "mid"
    (spec / "token_usage.json").write_text(
        json.dumps(
            {
                "totalInputTokens": 100,
                "outputTokens": 10,
                "workers": {"main": rec},
            }
        )
    )
    worker = read_usage(spec)["workers"][0]
    assert worker["routing_tier"] == "mid"
    assert worker["model"] == "claude-sonnet-4-6"


def test_read_usage_omits_routing_tier_when_absent(tmp_path) -> None:
    """No routing policy → no routing_tier key anywhere (byte-identical v1.3)."""
    spec = tmp_path / "spec"
    spec.mkdir()
    (spec / "token_usage.json").write_text(
        json.dumps(
            {
                "totalInputTokens": 100,
                "outputTokens": 10,
                "workers": {
                    "main": _worker(
                        "main",
                        "claude",
                        "claude-sonnet-4-6",
                        in_t=100,
                        out_t=10,
                        cost=0.1,
                    )
                },
            }
        )
    )
    assert "routing_tier" not in read_usage(spec)["workers"][0]


def test_read_usage_no_workers_map_omits_new_fields(tmp_path):
    """An old token_usage.json without a workers map → scalar block only, no
    workers[]/by_provider/by_model keys (additive omission)."""
    spec = tmp_path / "spec"
    spec.mkdir()
    (spec / "token_usage.json").write_text(
        json.dumps(
            {
                "totalInputTokens": 10,
                "outputTokens": 5,
                "totalTokens": 15,
                "totalCostUsd": 0.01,
                "model": "claude-sonnet-4-6",
            }
        )
    )
    usage = read_usage(spec)
    assert usage["total_tokens"] == 15
    assert "workers" not in usage
    assert "by_provider" not in usage
    assert "by_model" not in usage


def test_v13_usage_round_trips_through_build_completion_event(tmp_path):
    """The v1.3 usage block (workers[]/by_provider/by_model) survives
    build_completion_event and validates against the published schema."""
    jsonschema = __import__("pytest").importorskip("jsonschema")
    spec = tmp_path / "spec"
    spec.mkdir()
    (spec / "token_usage.json").write_text(
        json.dumps(
            {
                "totalInputTokens": 800,
                "outputTokens": 100,
                "totalTokens": 900,
                "totalCostUsd": 0.30,
                "model": "ollama:llama3",
                "workers": {
                    "sub-A": _worker(
                        "sub-A",
                        "claude",
                        "claude-sonnet-4-6",
                        in_t=300,
                        out_t=40,
                        cost=0.30,
                        dur=1500,
                    ),
                    "sub-B": _worker(
                        "sub-B",
                        "ollama",
                        "ollama:llama3",
                        in_t=500,
                        out_t=60,
                        cost=0.0,
                        dur=2200,
                    ),
                },
            }
        )
    )
    ev = build_completion_event(
        task_id="t",
        spec_id="s",
        status="done",
        issue_number=1,
        usage=read_usage(spec),
    )
    assert ev["specversion"] == "1.0"
    assert len(ev["usage"]["workers"]) == 2
    assert "claude" in ev["usage"]["by_provider"]
    assert "ollama:llama3" in ev["usage"]["by_model"]
    # Scalar usage fields still present for back-compat consumers.
    assert ev["usage"]["total_tokens"] == 900
    assert ev["usage"]["model"] == "ollama:llama3"

    schema = json.loads(
        (_WS / "server" / "services" / "completion_event.schema.json").read_text()
    )
    jsonschema.validate(ev, schema)  # additive fields must validate


def test_old_consumer_ignores_new_usage_fields_still_validates(tmp_path):
    """An old producer's event (scalar usage only, no workers) still validates
    against the v1.3 schema — the new fields are optional, not required."""
    jsonschema = __import__("pytest").importorskip("jsonschema")
    ev = build_completion_event(
        task_id="t",
        spec_id="s",
        status="done",
        issue_number=1,
        usage={
            "input_tokens": 10,
            "output_tokens": 2,
            "total_tokens": 12,
            "cost_usd": 0.01,
            "model": "claude-sonnet-4-6",
        },
    )
    schema = json.loads(
        (_WS / "server" / "services" / "completion_event.schema.json").read_text()
    )
    jsonschema.validate(ev, schema)


# ── #45 P1: LIVE per-worker sub-event (build_worker_event / emit_worker_*) ─────


def _sample_worker(**overrides: object) -> dict[str, object]:
    rec = {
        "worker_id": "sub-A",
        "subtask_id": "sub-A",
        "phase": "coding",  # token_usage.json names it `phase`
        "provider": "claude",
        "model": "claude-sonnet-4-6",
        "input_tokens": 300,
        "output_tokens": 40,
        "total_tokens": 340,
        "cost_usd": 0.30,
        "duration_ms": 1500,
    }
    rec.update(overrides)
    return rec


def test_build_worker_event_exact_shape():
    """The live sub-event matches the EXACT v1.3 worker contract CFactory is
    being built against (status/phase + the worker{} object fields)."""
    ev = build_worker_event(
        task_id="proj:spec-9",
        spec_id="spec-9",
        issue_number=412,
        project_id="proj",
        worker=_sample_worker(),
        updated_at="2026-06-13T12:00:00+00:00",
    )
    assert _RFC_CORE <= set(ev)
    assert ev["service"] == "aifactory"
    assert ev["correlation_key"] == "af-proj:spec-9"
    assert ev["task_id"] == "proj:spec-9"
    assert ev["specversion"] == "1.0"
    assert ev["status"] == "worker_done"
    assert ev["phase"] == "worker"
    assert ev["time"] == "2026-06-13T12:00:00+00:00"
    assert _UUID_RE.match(ev["id"])
    assert _TRACEPARENT_RE.match(ev["traceparent"])
    assert ev["worker"] == {
        "worker_id": "sub-A",
        "subtask_id": "sub-A",
        "agent_phase": "coding",
        "provider": "claude",
        "model": "claude-sonnet-4-6",
        "input_tokens": 300,
        "output_tokens": 40,
        "total_tokens": 340,
        "cost_usd": 0.30,
        "duration_ms": 1500,
    }


def test_build_worker_event_defaults_to_main_and_derives_total():
    ev = build_worker_event(
        task_id="proj:s",
        spec_id="s",
        issue_number=None,
        worker={"input_tokens": 10, "output_tokens": 5},  # no id, no total
    )
    assert ev["correlation_key"] == "af-proj:s"  # synthetic key when no issue
    assert ev["worker"]["worker_id"] == "main"
    assert ev["worker"]["total_tokens"] == 15  # derived
    assert ev["worker"]["cost_usd"] == 0.0


def test_build_worker_event_prefers_agent_phase_over_phase():
    ev = build_worker_event(
        task_id="proj:s",
        spec_id="s",
        issue_number=1,
        worker=_sample_worker(agent_phase="qa", phase="coding"),
    )
    assert ev["worker"]["agent_phase"] == "qa"


def test_worker_event_validates_against_published_schema():
    jsonschema = __import__("pytest").importorskip("jsonschema")
    schema = json.loads(
        (_WS / "server" / "services" / "completion_event.schema.json").read_text()
    )
    ev = build_worker_event(
        task_id="proj:spec-9",
        spec_id="spec-9",
        issue_number=412,
        project_id="proj",
        worker=_sample_worker(provider="ollama", cost_usd=0.0),
        updated_at="2026-06-13T12:00:00+00:00",
    )
    jsonschema.validate(ev, schema)  # phase:"worker" + worker{} must validate


def test_emit_worker_completion_posts_via_same_transport(tmp_path, monkeypatch):
    """The live sub-event uses the SAME webhook transport as the terminal event."""
    monkeypatch.setenv("AIFACTORY_COMPLETION_WEBHOOK", "http://hook.test/c")
    monkeypatch.setenv("APP_API_TOKEN", "test-token")
    monkeypatch.delenv("AIFACTORY_COMPLETION_SENTINEL", raising=False)
    captured = {}

    class _Resp:
        def close(self):
            pass

    def _fake(req, timeout=None):
        captured["url"] = req.full_url
        captured["body"] = json.loads(req.data.decode())
        captured["authorization"] = req.get_header("Authorization")
        return _Resp()

    import urllib.request

    monkeypatch.setattr(urllib.request, "urlopen", _fake)

    spec = _spec_with_issue(tmp_path, 412)
    ev = emit_worker_completion(
        spec_dir=spec,
        task_id="proj:spec-9",
        spec_id="spec-9",
        project_id="proj",
        worker=_sample_worker(),
    )
    assert captured["url"] == "http://hook.test/c"
    assert captured["body"]["status"] == "worker_done"
    assert captured["body"]["phase"] == "worker"
    assert captured["body"]["worker"]["worker_id"] == "sub-A"
    assert captured["authorization"] == "Bearer test-token"
    assert ev["worker"]["worker_id"] == "sub-A"


def test_emit_worker_completion_is_best_effort_on_raising_transport(
    tmp_path, monkeypatch
):
    """A raising transport MUST NOT propagate — emission is best-effort."""
    monkeypatch.setenv("AIFACTORY_COMPLETION_WEBHOOK", "http://hook.test/c")

    def _boom(req, timeout=None):
        raise OSError("refused")

    import urllib.request

    monkeypatch.setattr(urllib.request, "urlopen", _boom)
    spec = _spec_with_issue(tmp_path, 1)
    # Must not raise — returns the built event regardless of transport failure.
    ev = emit_worker_completion(
        spec_dir=spec,
        task_id="t",
        spec_id="s",
        project_id="p",
        worker=_sample_worker(),
    )
    assert ev["status"] == "worker_done"


def test_worker_sentinel_written_to_per_worker_file(tmp_path, monkeypatch):
    monkeypatch.setenv("AIFACTORY_COMPLETION_SENTINEL", "1")
    monkeypatch.delenv("AIFACTORY_COMPLETION_WEBHOOK", raising=False)
    spec = _spec_with_issue(tmp_path, 412)
    emit_worker_completion(
        spec_dir=spec,
        task_id="proj:spec-9",
        spec_id="spec-9",
        project_id="proj",
        worker=_sample_worker(worker_id="sub-A"),
    )
    # Per-worker sentinel — does NOT clobber the terminal COMPLETED.json.
    sentinel = spec / "WORKER.sub-A.json"
    assert sentinel.exists()
    assert json.loads(sentinel.read_text())["phase"] == "worker"
    assert not (spec / "COMPLETED.json").exists()


def test_terminal_event_unchanged_and_serial_main_worker_subevent_fires(
    tmp_path, monkeypatch
):
    """The terminal event still fires unchanged; the serial 'main' worker also
    gets a live sub-event on completion (different status/phase)."""
    monkeypatch.setenv("AIFACTORY_COMPLETION_WEBHOOK", "http://hook.test/c")
    monkeypatch.delenv("AIFACTORY_COMPLETION_SENTINEL", raising=False)
    posts = []

    class _Resp:
        def close(self):
            pass

    def _fake(req, timeout=None):
        posts.append(json.loads(req.data.decode()))
        return _Resp()

    import urllib.request

    monkeypatch.setattr(urllib.request, "urlopen", _fake)

    spec = _spec_with_issue(tmp_path, 412)
    (spec / "token_usage.json").write_text(
        json.dumps(
            {
                "totalInputTokens": 1200,
                "outputTokens": 50,
                "totalTokens": 1250,
                "totalCostUsd": 0.5,
                "model": "claude-sonnet-4-6",
                "workers": {
                    "main": _worker(
                        "main",
                        "claude",
                        "claude-sonnet-4-6",
                        in_t=1200,
                        out_t=50,
                        cost=0.5,
                    ),
                },
            }
        )
    )
    ev = emit_terminal_completion(
        spec,
        task_id="proj:spec-9",
        project_id="proj",
        spec_id="spec-9",
        status="completed",
    )
    # Terminal event itself is UNCHANGED: completion event, with usage rollups,
    # NOT a worker sub-event.
    assert ev["status"] == "completed"
    assert ev["phase"] == "act"
    assert "worker" not in ev
    assert ev["usage"]["total_tokens"] == 1250
    assert len(ev["usage"]["workers"]) == 1
    # Two POSTs landed: the live 'main' sub-event AND the terminal event.
    statuses = sorted(p["status"] for p in posts)
    assert statuses == ["completed", "worker_done"]
    worker_post = next(p for p in posts if p["status"] == "worker_done")
    assert worker_post["phase"] == "worker"
    assert worker_post["worker"]["worker_id"] == "main"
    assert worker_post["correlation_key"] == ev["correlation_key"] == "af-proj:spec-9"


def test_terminal_event_no_serial_subevent_for_multiple_workers(tmp_path, monkeypatch):
    """When >1 worker (parallel) is present, the terminal emit does NOT also fire
    a 'main' sub-event — parallel workers already emitted theirs live."""
    monkeypatch.setenv("AIFACTORY_COMPLETION_WEBHOOK", "http://hook.test/c")
    monkeypatch.delenv("AIFACTORY_COMPLETION_SENTINEL", raising=False)
    posts = []

    class _Resp:
        def close(self):
            pass

    def _fake(req, timeout=None):
        posts.append(json.loads(req.data.decode()))
        return _Resp()

    import urllib.request

    monkeypatch.setattr(urllib.request, "urlopen", _fake)

    spec = _spec_with_issue(tmp_path, 412)
    (spec / "token_usage.json").write_text(
        json.dumps(
            {
                "totalInputTokens": 800,
                "outputTokens": 100,
                "totalTokens": 900,
                "totalCostUsd": 0.30,
                "model": "ollama:llama3",
                "workers": {
                    "sub-A": _worker(
                        "sub-A",
                        "claude",
                        "claude-sonnet-4-6",
                        in_t=300,
                        out_t=40,
                        cost=0.30,
                    ),
                    "sub-B": _worker(
                        "sub-B", "ollama", "ollama:llama3", in_t=500, out_t=60, cost=0.0
                    ),
                },
            }
        )
    )
    emit_terminal_completion(
        spec,
        task_id="proj:spec-9",
        project_id="proj",
        spec_id="spec-9",
        status="completed",
    )
    # Only the terminal event — no extra worker sub-event from the terminal path.
    assert [p["status"] for p in posts] == ["completed"]


# ── #45 P2: soft budget alert (usage.budget; OBSERVE-ONLY, never aborts) ──────


def _write_budget(spec_dir: Path, budget) -> None:
    (spec_dir / "task_metadata.json").write_text(json.dumps({"budgetUsd": budget}))


def test_budget_block_exceeded_true_when_spent_over_limit(tmp_path):
    """Budget set + spent > limit → usage.budget.exceeded is true, EXACT shape."""
    spec = tmp_path / "spec"
    spec.mkdir()
    _write_budget(spec, 1.00)
    _write_usage(
        spec,
        totalInputTokens=2400,
        outputTokens=100,
        totalTokens=2500,
        totalCostUsd=1.25,
        model="claude-sonnet-4-6",
    )
    usage = read_usage(spec)
    assert usage["budget"] == {"limit_usd": 1.0, "spent_usd": 1.25, "exceeded": True}


def test_budget_block_exceeded_false_when_under_limit(tmp_path):
    """Budget set + under limit → exceeded false."""
    spec = tmp_path / "spec"
    spec.mkdir()
    _write_budget(spec, 5.00)
    _write_usage(
        spec,
        totalInputTokens=2400,
        outputTokens=100,
        totalTokens=2500,
        totalCostUsd=1.25,
        model="claude-sonnet-4-6",
    )
    usage = read_usage(spec)
    assert usage["budget"] == {"limit_usd": 5.0, "spent_usd": 1.25, "exceeded": False}


def test_no_budget_block_when_no_budget_set(tmp_path):
    """BACK-COMPAT: no budget set → no usage.budget block at all."""
    spec = tmp_path / "spec"
    spec.mkdir()
    # No task_metadata.json budgetUsd.
    _write_usage(
        spec,
        totalInputTokens=2400,
        outputTokens=100,
        totalTokens=2500,
        totalCostUsd=1.25,
        model="claude-sonnet-4-6",
    )
    assert "budget" not in read_usage(spec)
    # An empty/absent budgetUsd key also omits the block.
    (spec / "task_metadata.json").write_text(json.dumps({"model": "x"}))
    assert "budget" not in read_usage(spec)


def test_budget_block_exceeded_at_exactly_limit_is_false(tmp_path):
    """Spend exactly at the limit is NOT over budget (strict >)."""
    spec = tmp_path / "spec"
    spec.mkdir()
    _write_budget(spec, 1.25)
    _write_usage(
        spec,
        totalInputTokens=10,
        outputTokens=5,
        totalTokens=15,
        totalCostUsd=1.25,
        model="claude-sonnet-4-6",
    )
    assert read_usage(spec)["budget"]["exceeded"] is False


def test_budget_block_validates_against_schema(tmp_path):
    """The usage.budget block validates against the published v1.3 schema."""
    jsonschema = __import__("pytest").importorskip("jsonschema")
    spec = tmp_path / "spec"
    spec.mkdir()
    _write_budget(spec, 1.00)
    _write_usage(
        spec,
        totalInputTokens=2400,
        outputTokens=100,
        totalTokens=2500,
        totalCostUsd=1.25,
        model="claude-sonnet-4-6",
    )
    ev = build_completion_event(
        task_id="t",
        spec_id="s",
        status="done",
        issue_number=1,
        usage=read_usage(spec),
    )
    assert ev["usage"]["budget"]["exceeded"] is True
    schema = json.loads(
        (_WS / "server" / "services" / "completion_event.schema.json").read_text()
    )
    jsonschema.validate(ev, schema)


def test_budget_over_does_not_abort_build(tmp_path, monkeypatch):
    """OBSERVE-ONLY: a build whose spend exceeds budget still completes normally —
    the terminal event fires with status as given, carrying the warning block."""
    monkeypatch.delenv("AIFACTORY_COMPLETION_WEBHOOK", raising=False)
    monkeypatch.delenv("AIFACTORY_COMPLETION_SENTINEL", raising=False)
    spec = _spec_with_issue(tmp_path, 412)
    _write_budget(spec, 0.10)
    _write_usage(
        spec,
        totalInputTokens=2400,
        outputTokens=100,
        totalTokens=2500,
        totalCostUsd=1.25,
        model="claude-sonnet-4-6",
    )
    ev = emit_terminal_completion(
        spec,
        task_id="proj:spec-9",
        project_id="proj",
        spec_id="spec-9",
        status="completed",
    )
    # Build reached its natural terminal state; the event is the normal
    # completion event with the additive budget warning — NOT aborted/killed.
    assert ev["status"] == "completed"
    assert ev["phase"] == "act"
    assert ev["usage"]["budget"]["exceeded"] is True
    assert ev["usage"]["budget"]["limit_usd"] == 0.10


# ── #45 Tier 2: LIVE per-worker PROGRESS heartbeat (build/emit_worker_progress) ─


def _progress_worker(**overrides):
    rec = {
        "worker_id": "sub-A",
        "subtask_id": "sub-A",
        "agent_phase": "coding",
        "provider": "claude",
        "model": "claude-sonnet-4-6",
        "total_tokens": 340,
        "cost_usd": 0.30,
        "elapsed_ms": 4200,
    }
    rec.update(overrides)
    return rec


def _reset_progress_throttle():
    """Clear the module-level per-worker throttle map between tests."""
    _completion_mod._progress_last_emit.clear()


def test_build_worker_progress_event_exact_shape():
    """The progress heartbeat matches the EXACT Tier 2 contract a future CFactory
    consumer matches against (status/phase/type + the worker{} snapshot)."""
    ev = build_worker_progress_event(
        task_id="proj:spec-9",
        spec_id="spec-9",
        issue_number=412,
        project_id="proj",
        worker=_progress_worker(),
        updated_at="2026-06-13T12:00:00+00:00",
    )
    assert _RFC_CORE <= set(ev)
    assert ev["service"] == "aifactory"
    assert ev["correlation_key"] == "af-proj:spec-9"
    assert ev["task_id"] == "proj:spec-9"
    assert ev["specversion"] == "1.0"
    assert ev["status"] == "running"
    assert ev["phase"] == "worker_progress"
    assert ev["type"] == "io.factory.aifactory.worker_progress"
    assert ev["time"] == "2026-06-13T12:00:00+00:00"
    assert _UUID_RE.match(ev["id"])
    assert _TRACEPARENT_RE.match(ev["traceparent"])
    assert ev["worker"] == {
        "worker_id": "sub-A",
        "subtask_id": "sub-A",
        "agent_phase": "coding",
        "provider": "claude",
        "model": "claude-sonnet-4-6",
        "total_tokens": 340,
        "cost_usd": 0.30,
        "elapsed_ms": 4200,
    }


def test_build_worker_progress_event_defaults_and_derives_total():
    ev = build_worker_progress_event(
        task_id="proj:s",
        spec_id="s",
        issue_number=None,
        worker={"input_tokens": 10, "output_tokens": 5},  # no id, no total
    )
    assert ev["correlation_key"] == "af-proj:s"  # synthetic key when no issue
    assert ev["worker"]["worker_id"] == "main"
    assert ev["worker"]["total_tokens"] == 15  # derived from in+out
    assert ev["worker"]["cost_usd"] == 0.0
    assert ev["worker"]["elapsed_ms"] == 0


def test_worker_progress_event_validates_against_published_schema():
    jsonschema = __import__("pytest").importorskip("jsonschema")
    schema = json.loads(
        (_WS / "server" / "services" / "completion_event.schema.json").read_text()
    )
    ev = build_worker_progress_event(
        task_id="proj:spec-9",
        spec_id="spec-9",
        issue_number=412,
        project_id="proj",
        worker=_progress_worker(provider="ollama", cost_usd=0.0),
        updated_at="2026-06-13T12:00:00+00:00",
    )
    jsonschema.validate(ev, schema)  # phase:"worker_progress" + worker{} must validate


def test_progress_throttle_one_emit_per_window(tmp_path, monkeypatch):
    """Two calls within the window → exactly ONE emit; the second is skipped."""
    monkeypatch.delenv("AIFACTORY_COMPLETION_WEBHOOK", raising=False)
    monkeypatch.delenv("AIFACTORY_COMPLETION_SENTINEL", raising=False)
    _reset_progress_throttle()
    # Pin a 10s window and a controllable monotonic clock.
    monkeypatch.setenv("AIFACTORY_WORKER_PROGRESS_INTERVAL_S", "10")
    clock = {"t": 1000.0}
    monkeypatch.setattr(_completion_mod.time, "monotonic", lambda: clock["t"])
    spec = _spec_with_issue(tmp_path, 412)

    ev1 = emit_worker_progress(
        spec_dir=spec,
        task_id="proj:spec-9",
        spec_id="spec-9",
        project_id="proj",
        worker=_progress_worker(),
    )
    assert ev1 is not None and ev1["status"] == "running"
    # 5s later — still inside the 10s window → throttled (None).
    clock["t"] = 1005.0
    ev2 = emit_worker_progress(
        spec_dir=spec,
        task_id="proj:spec-9",
        spec_id="spec-9",
        project_id="proj",
        worker=_progress_worker(),
    )
    assert ev2 is None


def test_progress_throttle_emits_again_after_window(tmp_path, monkeypatch):
    """After the window elapses, the SAME worker emits again."""
    monkeypatch.delenv("AIFACTORY_COMPLETION_WEBHOOK", raising=False)
    monkeypatch.delenv("AIFACTORY_COMPLETION_SENTINEL", raising=False)
    _reset_progress_throttle()
    monkeypatch.setenv("AIFACTORY_WORKER_PROGRESS_INTERVAL_S", "10")
    clock = {"t": 2000.0}
    monkeypatch.setattr(_completion_mod.time, "monotonic", lambda: clock["t"])
    spec = _spec_with_issue(tmp_path, 412)

    assert (
        emit_worker_progress(
            spec_dir=spec,
            task_id="t",
            spec_id="spec-9",
            project_id="proj",
            worker=_progress_worker(),
        )
        is not None
    )
    # 11s later — past the 10s window → emits again.
    clock["t"] = 2011.0
    assert (
        emit_worker_progress(
            spec_dir=spec,
            task_id="t",
            spec_id="spec-9",
            project_id="proj",
            worker=_progress_worker(),
        )
        is not None
    )


def test_progress_throttle_independent_per_worker(tmp_path, monkeypatch):
    """The throttle is keyed per worker_id — a second worker emits immediately."""
    monkeypatch.delenv("AIFACTORY_COMPLETION_WEBHOOK", raising=False)
    monkeypatch.delenv("AIFACTORY_COMPLETION_SENTINEL", raising=False)
    _reset_progress_throttle()
    monkeypatch.setenv("AIFACTORY_WORKER_PROGRESS_INTERVAL_S", "10")
    monkeypatch.setattr(_completion_mod.time, "monotonic", lambda: 500.0)
    spec = _spec_with_issue(tmp_path, 412)

    assert (
        emit_worker_progress(
            spec_dir=spec,
            task_id="t",
            spec_id="spec-9",
            project_id="proj",
            worker=_progress_worker(worker_id="sub-A"),
        )
        is not None
    )
    # Different worker, same instant → NOT throttled.
    assert (
        emit_worker_progress(
            spec_dir=spec,
            task_id="t",
            spec_id="spec-9",
            project_id="proj",
            worker=_progress_worker(worker_id="sub-B"),
        )
        is not None
    )


def test_progress_emit_posts_via_same_transport(tmp_path, monkeypatch):
    """The heartbeat uses the SAME webhook transport as the other events."""
    _reset_progress_throttle()
    monkeypatch.setenv("AIFACTORY_COMPLETION_WEBHOOK", "http://hook.test/c")
    monkeypatch.setenv("APP_API_TOKEN", "test-token")
    monkeypatch.delenv("AIFACTORY_COMPLETION_SENTINEL", raising=False)
    captured = {}

    class _Resp:
        def close(self):
            pass

    def _fake(req, timeout=None):
        captured["url"] = req.full_url
        captured["body"] = json.loads(req.data.decode())
        captured["authorization"] = req.get_header("Authorization")
        return _Resp()

    import urllib.request

    monkeypatch.setattr(urllib.request, "urlopen", _fake)
    spec = _spec_with_issue(tmp_path, 412)
    emit_worker_progress(
        spec_dir=spec,
        task_id="proj:spec-9",
        spec_id="spec-9",
        project_id="proj",
        worker=_progress_worker(),
    )
    assert captured["url"] == "http://hook.test/c"
    assert captured["body"]["status"] == "running"
    assert captured["body"]["phase"] == "worker_progress"
    assert captured["body"]["worker"]["elapsed_ms"] == 4200
    assert captured["authorization"] == "Bearer test-token"


def test_progress_emit_best_effort_on_raising_transport(tmp_path, monkeypatch):
    """A raising transport MUST NOT propagate — the heartbeat is best-effort."""
    _reset_progress_throttle()
    monkeypatch.setenv("AIFACTORY_COMPLETION_WEBHOOK", "http://hook.test/c")
    monkeypatch.delenv("AIFACTORY_COMPLETION_SENTINEL", raising=False)

    def _boom(req, timeout=None):
        raise OSError("refused")

    import urllib.request

    monkeypatch.setattr(urllib.request, "urlopen", _boom)
    spec = _spec_with_issue(tmp_path, 1)
    # Must not raise — the slot was reserved and the transport error swallowed.
    ev = emit_worker_progress(
        spec_dir=spec,
        task_id="t",
        spec_id="s",
        project_id="p",
        worker=_progress_worker(),
    )
    # Built + returned despite the transport failure (best-effort).
    assert ev is not None and ev["status"] == "running"


def test_progress_sentinel_is_rolling_and_never_clobbers(tmp_path, monkeypatch):
    """The heartbeat sentinel is a rolling WORKER.<id>.progress.json — it does NOT
    clobber the worker's final WORKER.<id>.json or the terminal COMPLETED.json."""
    _reset_progress_throttle()
    monkeypatch.setenv("AIFACTORY_COMPLETION_SENTINEL", "1")
    monkeypatch.delenv("AIFACTORY_COMPLETION_WEBHOOK", raising=False)
    spec = _spec_with_issue(tmp_path, 412)
    # Pre-existing terminal + worker-done sentinels must survive.
    (spec / "COMPLETED.json").write_text(json.dumps({"keep": "terminal"}))
    (spec / "WORKER.sub-A.json").write_text(json.dumps({"keep": "worker_done"}))

    emit_worker_progress(
        spec_dir=spec,
        task_id="proj:spec-9",
        spec_id="spec-9",
        project_id="proj",
        worker=_progress_worker(worker_id="sub-A"),
    )
    progress = spec / "WORKER.sub-A.progress.json"
    assert progress.exists()
    assert json.loads(progress.read_text())["phase"] == "worker_progress"
    # The other sentinels are untouched.
    assert json.loads((spec / "COMPLETED.json").read_text()) == {"keep": "terminal"}
    assert json.loads((spec / "WORKER.sub-A.json").read_text()) == {
        "keep": "worker_done"
    }


@pytest.mark.parametrize(
    "requirements",
    [
        {"metadata": {"githubIssueNumber": 7}, "provenance": {"repo": "a/x"}},
        {"githubIssue": {"number": 7, "repo": "gitlab:g/p"}},
        {"githubIssue": {"number": 7, "url": "https://github.com/o/r/issues/7"}},
        {"githubIssue": {"number": 7}},
    ],
)
def test_tfactory_handoff_key_matches_the_event_key(
    tmp_path: Path, requirements: dict[str, object]
) -> None:
    # #1775: the TFactory handoff mirrors this module's key readers (it lives in
    # the backend and this module is stdlib-only); a drift splits the work item.
    backend = str(Path(__file__).resolve().parents[2] / "backend")
    if backend not in sys.path:
        sys.path.insert(0, backend)
    from pfactory.tfactory_client import _event_correlation_key  # noqa: PLC0415

    d = _spec_with(tmp_path, "s", requirements)
    expected = correlation_key("p:s", read_issue_number(d), read_issue_repo(d))
    assert _event_correlation_key(requirements, "p:s") == expected


def test_tfactory_handoff_sets_no_synthetic_key_without_task_id() -> None:
    # #1972: no task id -> no key (never a spec-only `af-<spec_id>`).
    backend = str(Path(__file__).resolve().parents[2] / "backend")
    if backend not in sys.path:
        sys.path.insert(0, backend)
    from pfactory.tfactory_client import _event_correlation_key  # noqa: PLC0415

    assert _event_correlation_key({"githubIssue": {"number": 7}}, None) is None


@pytest.mark.parametrize(
    "requirements", [{}, {"githubIssue": {"number": 5, "repo": "o/r"}}]
)
@pytest.mark.parametrize("contract_key", ["pf-337-x", "42", "", None, "bad key"])
def test_tfactory_thread_issue_matches_event_key(
    tmp_path: Path, requirements: dict[str, object], contract_key: str | None
) -> None:
    backend = str(Path(__file__).resolve().parents[2] / "backend")
    if backend not in sys.path:
        sys.path.insert(0, backend)
    from pfactory.tfactory_client import (  # noqa: PLC0415
        _event_correlation_key,
        _thread_issue,
    )

    spec = _spec_with(tmp_path, "s", requirements)
    _contract(spec, contract_key)
    expected = correlation_key(
        "p:s", read_issue_number(spec), read_issue_repo(spec), read_contract_key(spec)
    )
    threaded = _thread_issue({"correlation_key": contract_key}, requirements, "p:s")
    assert threaded is not None
    assert threaded["correlation_key"] == expected
    assert _event_correlation_key(requirements, "p:s", contract_key) == expected


def test_synthetic_key_differs_across_projects() -> None:
    # #1972: the same spec id in two projects must not share a key.
    keys = {
        build_completion_event(
            task_id=f"{pid}:003-x", spec_id="003-x", status="done", issue_number=None
        )["correlation_key"]
        for pid in ("p1", "p2")
    }
    assert keys == {"af-p1:003-x", "af-p2:003-x"}


def test_overlong_synthetic_key_is_none_with_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # #1972: over the 128-char column -> no key, never a truncated one.
    task_id = "p:" + "x" * 130
    with caplog.at_level("WARNING"):
        assert correlation_key(task_id, None) is None
    assert any("exceeds" in r.getMessage() for r in caplog.records)
    assert correlation_key(task_id, 5, "o/r") == "o/r#5"  # repo key unguarded
    backend = str(Path(__file__).resolve().parents[2] / "backend")
    if backend not in sys.path:
        sys.path.insert(0, backend)
    from pfactory.tfactory_client import _event_correlation_key  # noqa: PLC0415

    assert _event_correlation_key({"githubIssue": {"number": 7}}, task_id) is None


def test_keyless_events_are_skipped_not_sent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    # #1972: CFactory requires a key; a None key is dropped, not retried for a day.
    monkeypatch.setenv("AIFACTORY_COMPLETION_WEBHOOK", "http://hook.test/c")
    monkeypatch.delenv("AIFACTORY_COMPLETION_SENTINEL", raising=False)
    posts: list[object] = []
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **_k: posts.append(a))
    long_id = "p:" + "x" * 130
    spec = _spec_with_issue(tmp_path)

    with caplog.at_level("WARNING"):
        ev = build_completion_event(
            task_id=long_id, spec_id="s", status="done", issue_number=None
        )
        assert ev["correlation_key"] is None
        assert notify_completion(ev, spec_dir=spec) is True  # fire-once marker ok
        emit_worker_completion(
            spec_dir=spec,
            task_id=long_id,
            spec_id="s",
            project_id="p",
            worker=_sample_worker(),
        )
        emit_worker_progress(
            spec_dir=spec,
            task_id=long_id,
            spec_id="s",
            project_id="p",
            worker=_sample_worker(),
        )
    assert posts == []
    assert "no correlation key" in caplog.text


# ── #2034 run transcript link ────────────────────────────────────────────────


def _no_webhook(monkeypatch) -> None:
    monkeypatch.delenv("AIFACTORY_COMPLETION_WEBHOOK", raising=False)
    monkeypatch.delenv("AIFACTORY_COMPLETION_SENTINEL", raising=False)


def _emit(spec: Path) -> Any:
    return emit_terminal_completion(
        spec, task_id="proj:s", project_id="proj", spec_id="s", status="done"
    )


def test_event_and_task_record_link_the_transcript(tmp_path, monkeypatch):
    _no_webhook(monkeypatch)
    uris = ["s3://b/a.jsonl", "s3://b/z.jsonl"]
    seen: list[str] = []

    def _uris(key: str, since: str | None = None) -> list[str]:
        seen.append(key)
        assert since is None  # no dispatch marker: unchanged behaviour
        return uris

    monkeypatch.setattr("core.workspace_fetch.transcript_uris", _uris)
    spec = _spec_with_issue(tmp_path, 412)
    ev = _emit(spec)
    assert seen == ["proj:s"]  # project-qualified, not the bare spec id
    assert ev["transcript_uri"] == "s3://b/z.jsonl"
    meta = json.loads((spec / "task_metadata.json").read_text())
    assert meta["transcriptUris"] == uris


def test_no_transcript_leaves_event_and_record_unchanged(tmp_path, monkeypatch):
    _no_webhook(monkeypatch)
    monkeypatch.setattr(
        "core.workspace_fetch.transcript_uris", lambda _s, _since=None: []
    )
    spec = _spec_with_issue(tmp_path, 412)
    tm = spec / "task_metadata.json"
    before = tm.read_text() if tm.exists() else None
    ev = _emit(spec)
    assert "transcript_uri" not in ev
    assert (tm.read_text() if tm.exists() else None) == before


def test_metadata_write_failure_still_emits_the_uri(tmp_path, monkeypatch):
    _no_webhook(monkeypatch)
    monkeypatch.setattr(
        "core.workspace_fetch.transcript_uris",
        lambda _s, _since=None: ["s3://b/a.jsonl"],
    )
    spec = _spec_with_issue(tmp_path, 412)
    (spec / "task_metadata.json").write_text("{not json")
    ev = _emit(spec)
    assert ev["transcript_uri"] == "s3://b/a.jsonl"


def test_dispatch_marker_cutoff_reaches_the_lookup(tmp_path, monkeypatch):
    """#2059: completion lists only transcripts newer than the dispatch."""
    _no_webhook(monkeypatch)
    spec = _spec_with_issue(tmp_path, 412)
    mark_transcript_dispatch(spec)
    since = json.loads((spec / "transcript_dispatch.json").read_text())["since"]
    seen: list[str | None] = []

    def _uris(_key: str, cutoff: str | None = None) -> list[str]:
        seen.append(cutoff)
        return []

    monkeypatch.setattr("core.workspace_fetch.transcript_uris", _uris)
    _emit(spec)
    assert seen == [since] and len(since) == len("20261117T120000_000000Z")


def test_run_without_new_transcript_clears_stale_links(tmp_path, monkeypatch):
    _no_webhook(monkeypatch)
    monkeypatch.setattr(
        "core.workspace_fetch.transcript_uris", lambda _s, _since=None: []
    )
    spec = _spec_with_issue(tmp_path, 412)
    tm = spec / "task_metadata.json"
    tm.write_text(json.dumps({"keep": 1, "transcriptUris": ["s3://b/old.jsonl"]}))
    ev = _emit(spec)
    assert "transcript_uri" not in ev
    assert json.loads(tm.read_text()) == {"keep": 1}
