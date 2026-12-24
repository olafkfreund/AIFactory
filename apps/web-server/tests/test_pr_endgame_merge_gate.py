"""``decide_merge`` must actually gate the merge (#637), and fail closed.

``merge.merge_policy.decide_merge`` is the RFC-0011/RFC-0013 decision matrix: it
enforces the TFactory verdict, the RFC-0006 VAL floor and RFC-0009 CI parity on
top of the tier. Across every repo it appeared only in ``merge/__init__`` and in
its own tests -- the real merge path asked ``tier_permits_auto_merge``, which
checks the tier CEILING and nothing else. So a PR whose TFactory verdict was a
``handback`` auto-merged exactly like a clean one.

These tests assert through ``run_pr_endgame`` -- the seam every route into the
endgame passes through -- not on the pure function. A test proving
``decide_merge`` exists and returns the right string passes with the function
still unwired, which is the entire defect.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sys
import threading
import time as real_time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

_WS = Path(__file__).resolve().parents[1]
_BACKEND = _WS.parents[0] / "backend"
for _p in (str(_WS), str(_BACKEND)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import server.services.handback_receipt_store as hrs  # noqa: E402
import server.services.tf_writeback as wb  # noqa: E402
from merge import merge_policy  # noqa: E402
from server.database.models import Base  # noqa: E402
from server.services import pr_endgame as pe  # noqa: E402

# Captured before conftest's autouse stub replaces it (#1696).
_REAL_ON_RECORD = hrs.on_record


def test_writeback_verdict_uses_base_while_ci_uses_head(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    heads: dict[str, str] = {}
    monkeypatch.setattr(wb, "writeback_base", lambda _spec, _head: "verified-base")

    def verdict(_spec: Path, _id: str, *, head: str, vote: dict[str, Any]) -> str:  # noqa: ARG001 - matches tfactory_verdict's signature
        heads["verdict"] = head
        return "pass"

    def ci(_owner: str, _repo: str, head: str, **_kwargs: object) -> bool:
        heads["ci"] = head
        return True

    def disposition(_spec: Path, _tier: str | None, **kwargs: Any) -> str:
        kwargs["fetch_signals"]()
        return str(pe.AUTO_MERGE_DISPOSITION)

    monkeypatch.setattr("pfactory.tfactory_client.tfactory_verdict", verdict)
    monkeypatch.setattr(pe, "host_ci_green", ci)
    monkeypatch.setattr(pe, "required_checks_green", lambda *_a, **_k: True)
    monkeypatch.setattr(pe, "merge_disposition", disposition)
    monkeypatch.setattr(pe, "merge_gate_signals", lambda *_a, **_k: {})
    monkeypatch.setattr(pe, "write_verify_evidence", lambda *_a, **_k: True)

    def evidence(*_args: object, head: str, **_kwargs: object) -> str:
        heads["evidence"] = head
        return "evidence"

    monkeypatch.setattr(pe, "verify_evidence_block", evidence)
    gate = pe._build_merge_gate(
        tmp_path,
        "001-x",
        ("owner", "repo"),
        None,
        "auto",
        None,
        False,
        lambda *_a: pe.CmdResult(0, "", ""),
        "main",
        pr=42,
    )
    assert gate("writeback-head")
    assert heads == {
        "verdict": "verified-base",
        "ci": "writeback-head",
        "evidence": "verified-base",
    }


@pytest.fixture(autouse=True)
def _isolated_host(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests model a legacy task on an isolated host (#1667, D4-i)."""
    monkeypatch.setenv("AIFACTORY_BUILD_BACKEND", "kubejob")
    # kubejob counts as isolated only with the durable store (#1667).
    monkeypatch.setattr("server.services.job_state_store.store_enabled", lambda: True)
    # #1795: the project's settings are loaded, as on a running server.
    monkeypatch.setattr(
        "server.services.project_settings_store.is_loaded", lambda _p: True
    )
    # Matrix tests isolate the deterministic merge floor; QA freshness has its own test.
    monkeypatch.setattr("server.services.qa_gate.check", lambda *_a: None)


def _spec(tmp_path: Path, **meta: object) -> Path:
    spec = tmp_path / ".aifactory" / "specs" / "001-x"
    spec.mkdir(parents=True)
    if meta:
        (spec / "task_metadata.json").write_text(json.dumps(meta))
    return spec


async def _endgame_auto_merge(
    spec: Path,
    tier: str | None,
    monkeypatch: pytest.MonkeyPatch,
    *,
    both: bool = False,
) -> bool | tuple[bool, bool]:
    """Run the endgame far enough to capture the auto_merge it settled on.

    ``both`` also returns the ``human_approval_required`` handed to the watcher.
    """
    captured: dict[str, bool] = {}

    async def _fake_watch(**kwargs: object) -> dict[str, object]:
        captured["auto_merge"] = bool(kwargs["auto_merge"])
        captured["human_approval_required"] = bool(
            kwargs.get("human_approval_required")
        )
        return {"merged": False, "reason": "stub"}

    monkeypatch.setattr(pe, "watch_and_finish", _fake_watch)
    monkeypatch.setattr(pe, "create_pr", lambda **_k: 42)
    monkeypatch.setattr(pe, "request_copilot_review", lambda *_a, **_k: True)
    monkeypatch.setattr(pe, "_pr_title_body", lambda _d, _s: ("t", "b"))

    await pe.run_pr_endgame(
        spec_dir=spec,
        spec_id="001-x",
        worktree=spec,
        branch="aifactory/001-x",
        base="main",
        repo="owner/repo",
        auto_merge=True,
        review_tier=tier,
        reviewer="copilot",
        background=False,
        trusted=None,
    )
    if both:
        return captured["auto_merge"], captured["human_approval_required"]
    return captured["auto_merge"]


# --------------------------------------------------------------------------- #
# The headline: the decision matrix is consulted on the REAL path
# --------------------------------------------------------------------------- #


async def test_a_tfactory_handback_withholds_the_auto_merge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hole: an `auto` tier merged on the tier ceiling alone, so a build
    TFactory had HANDED BACK auto-merged like a verified one."""
    spec = _spec(tmp_path)
    (spec / "handback_received.json").write_text(
        json.dumps({"failing_test_count": 4, "correlation_key": "k"})
    )
    assert await _endgame_auto_merge(spec, "auto", monkeypatch) is False


async def test_the_same_task_without_the_handback_still_merges(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The control. Without it the test above passes on any change that simply
    switches auto-merge off."""
    spec = _spec(tmp_path)
    assert await _endgame_auto_merge(spec, "auto", monkeypatch) is True


async def test_a_recorded_failing_verdict_withholds_the_auto_merge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = _spec(tmp_path, tfactoryVerdict="fail")
    assert await _endgame_auto_merge(spec, "auto", monkeypatch) is False


async def test_an_achieved_val_below_the_floor_withholds_the_auto_merge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = _spec(tmp_path, achievedVal="VAL-1", valFloor="VAL-3")
    assert await _endgame_auto_merge(spec, "auto", monkeypatch) is False


async def test_a_declared_val_floor_with_nothing_achieved_withholds_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The unmeasured default is VAL-0, so a declared floor is never waived."""
    spec = _spec(tmp_path, valFloor="VAL-2")
    assert await _endgame_auto_merge(spec, "auto", monkeypatch) is False


async def test_a_recorded_ci_parity_failure_withholds_the_auto_merge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = _spec(tmp_path, ciParity=False)
    assert await _endgame_auto_merge(spec, "auto", monkeypatch) is False


async def test_the_tier_ceiling_still_applies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1158 must not regress: decide_merge subsumes the ceiling it replaced."""
    spec = _spec(tmp_path)
    assert await _endgame_auto_merge(spec, "blocking", monkeypatch) is False
    assert await _endgame_auto_merge(spec, "nonsense", monkeypatch) is False


# --------------------------------------------------------------------------- #
# Fail closed, not open
# --------------------------------------------------------------------------- #


def test_the_gate_fails_closed_when_the_policy_module_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It returned True ("no opinion") on ImportError, so the one failure that
    removes the gate also removed the gate's ability to say no."""
    monkeypatch.setitem(sys.modules, "merge.merge_policy", None)
    assert (
        pe.merge_disposition(tmp_path, "auto", trusted=None)
        == pe.HOLD_BLOCKING_DISPOSITION
    )
    assert (
        pe.merge_disposition(tmp_path, None, trusted=None)
        == pe.HOLD_BLOCKING_DISPOSITION
    )


def test_the_disposition_literals_track_the_policy_module() -> None:
    """The literals are duplicated so the comparison survives an ImportError;
    this is what stops that duplication from drifting into "never merge"."""
    assert pe.AUTO_MERGE_DISPOSITION == merge_policy.AUTO_MERGE
    assert pe.HOLD_BLOCKING_DISPOSITION == merge_policy.HOLD_BLOCKING


def test_the_path_risk_floor_fails_closed_when_the_policy_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An ImportError used to return the tier untouched -- "we did not look" is
    not "we looked and it was fine"."""
    monkeypatch.setenv(pe.PATH_RISK_FLOOR_ENV, "true")
    monkeypatch.setitem(sys.modules, "merge.merge_policy", None)
    spec = _spec(tmp_path, reviewTier="auto")

    tier, floor = pe.apply_path_risk_floor(
        tmp_path, spec, "001-x", "main", "auto", trusted=None
    )

    assert (tier, floor) == ("blocking", "blocking")
    assert (
        json.loads((spec / "task_metadata.json").read_text())["reviewTier"]
        == "blocking"
    )


def test_the_advisory_rollout_is_still_honoured_on_the_closed_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Failing closed must not switch the rollout flag on behind the operator."""
    monkeypatch.delenv(pe.PATH_RISK_FLOOR_ENV, raising=False)
    monkeypatch.setitem(sys.modules, "merge.merge_policy", None)
    spec = _spec(tmp_path, reviewTier="auto")

    tier, floor = pe.apply_path_risk_floor(
        tmp_path, spec, "001-x", "main", "auto", trusted=None
    )

    assert (tier, floor) == ("auto", "blocking")


# --------------------------------------------------------------------------- #
# A required gate has to be satisfiable, or the floor never lifts
# --------------------------------------------------------------------------- #


def test_recorded_approvals_do_not_lift_the_deployment_floor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Task metadata is agent-writable, so it is not gate evidence (#1663): the
    floor sees no evidence and a declared gate keeps the tier floored."""
    monkeypatch.setenv(pe.PATH_RISK_FLOOR_ENV, "true")
    spec = _spec(tmp_path, reviewTier="auto", satisfiedSystemGates=["human-approval"])
    # #1984: the contract comes from context/task_contract.json only.
    (spec / "context").mkdir()
    (spec / "context" / "task_contract.json").write_text(
        json.dumps(
            {
                "contract_version": "2",
                "deployment": {"system_gates": ["human-approval"]},
            }
        )
    )
    monkeypatch.setattr(pe, "task_repo_dir", lambda *_a, **_k: None)

    tier, _floor = pe.apply_path_risk_floor(
        tmp_path, spec, "001-x", "main", "auto", trusted=None
    )

    assert tier == "blocking"


def test_an_outstanding_gate_still_floors_the_tier(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The control for the test above."""
    monkeypatch.setenv(pe.PATH_RISK_FLOOR_ENV, "true")
    spec = _spec(tmp_path, reviewTier="auto")
    # #1984: the contract comes from context/task_contract.json only.
    (spec / "context").mkdir()
    (spec / "context" / "task_contract.json").write_text(
        json.dumps(
            {
                "contract_version": "2",
                "deployment": {"system_gates": ["human-approval"]},
            }
        )
    )
    monkeypatch.setattr(pe, "task_repo_dir", lambda *_a, **_k: None)

    tier, _floor = pe.apply_path_risk_floor(
        tmp_path, spec, "001-x", "main", "auto", trusted=None
    )

    assert tier == "blocking"


# --------------------------------------------------------------------------- #
# The RFC-0013 deployment overlay holds on the live merge path (#1658)
# --------------------------------------------------------------------------- #

_GREEN = {
    "tfactoryVerdict": "pass",
    "achievedVal": 2,
    "valFloor": 1,
    "ciParity": True,
    "hostCiGreen": True,
}


def _contracted(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    contract: object,
    **extra: object,
) -> Path:
    """A green-signal spec whose context/task_contract.json is ``contract``."""
    monkeypatch.delenv(pe.PATH_RISK_FLOOR_ENV, raising=False)
    spec = _spec(tmp_path, **_GREEN, **extra)
    (spec / "context").mkdir()
    text = contract if isinstance(contract, str) else json.dumps(contract)
    (spec / "context" / "task_contract.json").write_text(text)
    return spec


def _deployment(**dep: object) -> dict[str, object]:
    return {"contract_version": "2", "deployment": dep}


def test_a_production_deployment_holds_on_the_live_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = _contracted(
        tmp_path, monkeypatch, _deployment(production_classification="production")
    )
    assert (
        pe.merge_disposition(spec, "low", trusted=None) == pe.HOLD_BLOCKING_DISPOSITION
    )


def test_a_high_risk_deployment_holds_on_the_live_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = _contracted(tmp_path, monkeypatch, _deployment(risk_class="high"))
    assert (
        pe.merge_disposition(spec, "low", trusted=None) == pe.HOLD_BLOCKING_DISPOSITION
    )


def test_a_satisfied_system_gate_clears_only_its_own_hold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dep = _deployment(system_gates=["human-approval"])
    held = _contracted(tmp_path / "a", monkeypatch, dep)
    assert (
        pe.merge_disposition(held, "low", trusted=None) == pe.HOLD_BLOCKING_DISPOSITION
    )
    cleared = _contracted(tmp_path / "b", monkeypatch, dep)
    assert (
        pe.merge_disposition(
            cleared,
            "low",
            trusted=None,
            satisfied_gates=["human-approval"],
            fetch_signals=lambda: _PASS,
        )
        == pe.AUTO_MERGE_DISPOSITION
    )


def test_a_contract_cannot_satisfy_its_own_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = _contracted(
        tmp_path,
        monkeypatch,
        _deployment(
            system_gates=["human-approval"], satisfied_gates=["human-approval"]
        ),
    )
    assert (
        pe.merge_disposition(spec, "low", trusted=None) == pe.HOLD_BLOCKING_DISPOSITION
    )


def test_task_metadata_is_not_gate_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = _contracted(
        tmp_path,
        monkeypatch,
        _deployment(system_gates=["human-approval"]),
        satisfiedSystemGates=["human-approval"],
    )
    assert (
        pe.merge_disposition(spec, "low", trusted=None) == pe.HOLD_BLOCKING_DISPOSITION
    )


def test_merge_disposition_takes_explicit_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = _contracted(
        tmp_path, monkeypatch, _deployment(system_gates=["human-approval"])
    )
    assert (
        pe.merge_disposition(
            spec,
            "low",
            trusted=None,
            satisfied_gates=["human-approval"],
            fetch_signals=lambda: _PASS,
        )
        == pe.AUTO_MERGE_DISPOSITION
    )


def test_measured_ci_satisfies_ci_green(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = _contracted(tmp_path, monkeypatch, _deployment(system_gates=["ci-green"]))
    assert (
        pe.merge_disposition(spec, "low", trusted=None, fetch_signals=lambda: _PASS)
        == pe.AUTO_MERGE_DISPOSITION
    )


@pytest.mark.parametrize(
    ("ci", "gate", "fetch"),
    [
        (False, None, True),
        (None, None, True),
        (None, None, False),
        (False, "ci-green", True),
        (False, " CI-Green ", True),
        (None, "ci-green", True),
        (None, " CI-Green ", True),
    ],
)
def test_ci_green_requires_measured_green(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    ci: bool | None,
    gate: str | None,
    fetch: bool,
) -> None:
    spec = _contracted(tmp_path, monkeypatch, _deployment(system_gates=["ci-green"]))
    fetched = {"tfactory_verdict": "pass", "host_ci_green": ci}
    assert (
        pe.merge_disposition(
            spec,
            "low",
            trusted=None,
            satisfied_gates=[gate] if gate else [],
            fetch_signals=(lambda: fetched) if fetch else None,
        )
        == pe.HOLD_BLOCKING_DISPOSITION
    )


def test_recorded_red_ci_beats_measured_green(tmp_path: Path) -> None:
    spec = _spec(tmp_path, **{**_GREEN, "hostCiGreen": False})
    (spec / "context").mkdir()
    (spec / "context" / "task_contract.json").write_text(
        json.dumps(_deployment(system_gates=["ci-green"]))
    )
    assert (
        pe.merge_disposition(spec, "low", trusted=None, fetch_signals=lambda: _PASS)
        == pe.HOLD_BLOCKING_DISPOSITION
    )


def test_ci_green_does_not_clear_another_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = _contracted(
        tmp_path, monkeypatch, _deployment(system_gates=["ci-green", "security-scan"])
    )
    assert (
        pe.merge_disposition(spec, "low", trusted=None, fetch_signals=lambda: _PASS)
        == pe.HOLD_BLOCKING_DISPOSITION
    )


def test_human_approval_still_needs_caller_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = _contracted(
        tmp_path, monkeypatch, _deployment(system_gates=["ci-green", "human-approval"])
    )
    assert (
        pe.merge_disposition(spec, "low", trusted=None, fetch_signals=lambda: _PASS)
        == pe.HOLD_BLOCKING_DISPOSITION
    )
    assert (
        pe.merge_disposition(
            spec,
            "low",
            trusted=None,
            satisfied_gates=["human-approval"],
            fetch_signals=lambda: _PASS,
        )
        == pe.AUTO_MERGE_DISPOSITION
    )


def test_green_ci_does_not_clear_production(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = _contracted(
        tmp_path,
        monkeypatch,
        _deployment(system_gates=["ci-green"], production_classification="production"),
    )
    assert (
        pe.merge_disposition(spec, "low", trusted=None, fetch_signals=lambda: _PASS)
        == pe.HOLD_BLOCKING_DISPOSITION
    )


@pytest.mark.parametrize(
    ("gates", "expected"),
    [
        (["ci-green"], ("auto", None)),
        (["ci-green", "human-approval"], ("blocking", "blocking")),
    ],
)
def test_ci_green_does_not_floor_tier_before_pr_open(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    gates: list[str],
    expected: tuple[str, str | None],
) -> None:
    spec = _contracted(tmp_path, monkeypatch, _deployment(system_gates=gates))
    monkeypatch.setenv(pe.PATH_RISK_FLOOR_ENV, "true")
    monkeypatch.setattr(
        "cli.workspace_commands._get_changed_files_from_git",
        lambda *_a: ["wordfreq/cli.py"],
    )
    assert (
        pe.apply_path_risk_floor(tmp_path, spec, "001-x", "main", "auto", trusted=None)
        == expected
    )


@pytest.mark.parametrize(
    ("host_ci", "checks_green", "merges"),
    [(True, True, True), (None, True, False), (True, False, False)],
)
def test_ci_green_watcher_checks_head_before_merge(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    host_ci: bool | None,
    checks_green: bool,
    merges: bool,
) -> None:
    spec = _contracted(tmp_path, monkeypatch, _deployment(system_gates=["ci-green"]))
    merge_calls: list[object] = []
    ci_calls: list[tuple[object, ...]] = []
    check_calls: list[tuple[object, ...]] = []
    watched: list[object] = []

    def _merge(*_a: object, **kw: object) -> bool:
        merge_calls.append(kw.get("match_head"))
        return True

    monkeypatch.setattr(pe, "merge_pr", _merge)
    monkeypatch.setattr(pe, "create_pr", lambda **_k: 42)
    monkeypatch.setattr(pe, "_pr_title_body", lambda _d, _s: ("t", "b"))
    monkeypatch.setattr(pe, "write_verify_evidence", lambda *_a, **_k: True)
    monkeypatch.setattr(
        "pfactory.tfactory_client.tfactory_verdict", lambda *_a, **_k: "pass"
    )

    def _host_ci(*a: object, **_k: object) -> bool | None:
        ci_calls.append(a)
        return host_ci

    def _checks(*a: object, **_k: object) -> bool:
        check_calls.append(a)
        return checks_green

    monkeypatch.setattr(pe, "host_ci_green", _host_ci)
    monkeypatch.setattr(pe, "required_checks_green", _checks)
    monkeypatch.setattr(pe, "_pr_head", lambda *_a: "deadbeef")
    real = pe.watch_and_finish

    async def _watch(**kw: Any) -> dict[str, object]:
        watched.append(kw["auto_merge"])
        out: dict[str, object] = await real(**kw, poll_interval=0, max_minutes=1)
        return out

    monkeypatch.setattr(pe, "watch_and_finish", _watch)
    result = asyncio.run(
        pe.run_pr_endgame(
            spec_dir=spec,
            spec_id="001-x",
            worktree=spec,
            branch="aifactory/001-x",
            base="main",
            repo="owner/repo",
            auto_merge=True,
            review_tier="auto",
            reviewer="aifactory",
            review_fn=lambda: pe.ReviewState("approved"),
            background=False,
            trusted=None,
        )
    )
    assert watched == [True]
    # A held gate re-polls until the watcher times out, so compare what was probed.
    assert set(ci_calls) == {("owner", "repo", "deadbeef")}
    assert set(check_calls) == (
        {("owner", "repo", "main", "deadbeef")} if host_ci is True else set()
    )
    assert merge_calls == (["deadbeef"] if merges else [])
    assert result["merged"] is merges
    if not merges:
        assert result["reason"] == "merge_gate_timeout"


def test_ci_green_arms_watcher_at_pr_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = _contracted(tmp_path, monkeypatch, _deployment(system_gates=["ci-green"]))
    assert asyncio.run(_endgame_auto_merge(spec, "auto", monkeypatch)) is True


async def test_a_human_only_hold_keeps_the_watcher_armed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gated = _contracted(
        tmp_path / "a", monkeypatch, _deployment(system_gates=["human-approval"])
    )
    assert await _endgame_auto_merge(gated, "auto", monkeypatch, both=True) == (
        True,
        True,
    )
    prod = _contracted(
        tmp_path / "b",
        monkeypatch,
        _deployment(production_classification="production"),
    )
    assert await _endgame_auto_merge(prod, "auto", monkeypatch, both=True) == (
        False,
        False,
    )
    high = _contracted(
        tmp_path / "c",
        monkeypatch,
        _deployment(system_gates=["human-approval"], risk_class="high"),
    )
    assert await _endgame_auto_merge(high, "auto", monkeypatch, both=True) == (
        False,
        False,
    )


@pytest.mark.parametrize("text", ["{not json", "[]"])
def test_an_unreadable_contract_holds_on_the_live_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str
) -> None:
    spec = _contracted(tmp_path, monkeypatch, text)
    assert (
        pe.merge_disposition(spec, "low", trusted=None) == pe.HOLD_BLOCKING_DISPOSITION
    )


def test_a_satisfied_gate_never_clears_production(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = _contracted(
        tmp_path, monkeypatch, _deployment(production_classification="production")
    )
    assert (
        pe.merge_disposition(
            spec, "low", trusted=None, satisfied_gates=["human-approval"]
        )
        == pe.HOLD_BLOCKING_DISPOSITION
    )


# --------------------------------------------------------------------------- #
# The background watcher must survive the garbage collector
# --------------------------------------------------------------------------- #


async def test_the_background_watcher_is_strongly_referenced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """asyncio holds only a WEAK reference to a running task, so a bare
    create_task(coro) can be collected mid-flight -- no exception, no log --
    after the API has already answered {"ok": true, "watching": true}."""
    started = asyncio.Event()
    finished = asyncio.Event()

    async def _fake_watch(**_kwargs: object) -> dict[str, object]:
        started.set()
        await asyncio.sleep(0)
        finished.set()
        return {"merged": False}

    monkeypatch.setattr(pe, "watch_and_finish", _fake_watch)
    monkeypatch.setattr(pe, "create_pr", lambda **_k: 7)
    monkeypatch.setattr(pe, "request_copilot_review", lambda *_a, **_k: True)
    monkeypatch.setattr(pe, "_pr_title_body", lambda _d, _s: ("t", "b"))
    pe._BACKGROUND_TASKS.clear()

    res = await pe.run_pr_endgame(
        spec_dir=_spec(tmp_path),
        spec_id="001-x",
        worktree=tmp_path,
        branch="aifactory/001-x",
        base="main",
        repo="owner/repo",
        auto_merge=False,
        reviewer="copilot",
        background=True,
        trusted=None,
    )

    assert res["watching"] is True
    # The reference exists while the watcher runs...
    assert len(pe._BACKGROUND_TASKS) == 1
    await asyncio.wait_for(finished.wait(), timeout=5)
    await asyncio.sleep(0)
    # ...and is released when it completes, so the set cannot grow unbounded.
    assert not pe._BACKGROUND_TASKS
    assert started.is_set()


@pytest.mark.parametrize(
    "where",
    # #1984: implementation_plan.json is agent-written and never a contract source.
    [("context", "task_contract.json")],
)
def test_a_contract_that_raises_on_read_holds_instead(
    tmp_path: Path, where: tuple[str, ...]
) -> None:
    """#1658 review: a nested-past-the-recursion-limit or non-UTF-8 contract
    raised out of merge_disposition, aborting the endgame before the PR opened."""
    spec = _spec(tmp_path)
    target = spec.joinpath(*where)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("[" * 100_000)
    assert (
        pe.merge_disposition(spec, "low", trusted=None) == pe.HOLD_BLOCKING_DISPOSITION
    )
    target.write_bytes(b"\xff\xfe not utf-8")
    assert (
        pe.merge_disposition(spec, "low", trusted=None) == pe.HOLD_BLOCKING_DISPOSITION
    )


async def _watch_once(**kw: object) -> dict[str, Any]:
    result: dict[str, Any] = await pe.watch_and_finish(
        owner="o",
        repo="r",
        pr=7,
        auto_merge=True,
        review_fn=lambda: pe.ReviewState("changes_requested"),
        poll_interval=0,
        max_minutes=1,
        **kw,
    )
    return result


@pytest.mark.parametrize(
    ("configured", "required", "warns"),
    [(False, True, True), (True, True, False), (False, False, False)],
    ids=["human_gate_without_app_warns", "with_app_silent", "no_human_gate_silent"],
)
async def test_human_gate_warning(
    configured: bool,
    required: bool,
    warns: bool,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(pe.github_app, "configured", lambda: configured)
    with caplog.at_level(logging.WARNING, logger=pe.logger.name):
        await _watch_once(human_approval_required=required)
    hits = [r for r in caplog.records if "no GitHub App configured" in r.getMessage()]
    assert len(hits) == (1 if warns else 0)


# --------------------------------------------------------------------------- #
# #1695: fetched (trusted) signals; metadata can only tighten them
# --------------------------------------------------------------------------- #

_PASS = {"tfactory_verdict": "pass", "host_ci_green": True}


def test_1695_recorded_fail_tightens_a_fetched_pass(tmp_path: Path) -> None:
    spec = _spec(tmp_path, tfactoryVerdict="fail")
    assert pe.merge_gate_signals(spec, fetched=_PASS)["tfactory_verdict"] == "fail"


def test_1695_handback_receipt_beats_the_fetched_verdict(tmp_path: Path) -> None:
    spec = _spec(tmp_path, tfactoryVerdict="fail")
    (spec / pe._HANDBACK_RECEIPT).write_text("{}")
    out = pe.merge_gate_signals(spec, fetched=_PASS)
    assert out["tfactory_verdict"] == "handback"


def test_1695_recorded_pass_cannot_clear_a_fetched_fail(tmp_path: Path) -> None:
    spec = _spec(tmp_path, tfactoryVerdict="pass")
    fetched = {"tfactory_verdict": "fail", "host_ci_green": True}
    assert pe.merge_gate_signals(spec, fetched=fetched)["tfactory_verdict"] == "fail"


@pytest.mark.parametrize(
    "fetched", [{"tfactory_verdict": None, "host_ci_green": None}, {}]
)
def test_1695_missing_fetched_values_fail_closed(
    tmp_path: Path, fetched: dict[str, object]
) -> None:
    out = pe.merge_gate_signals(_spec(tmp_path), fetched=fetched)
    assert out["host_ci_green"] is False
    assert out["tfactory_verdict"] is None


def test_1695_recorded_host_ci_false_tightens(tmp_path: Path) -> None:
    spec = _spec(tmp_path, hostCiGreen=False)
    assert pe.merge_gate_signals(spec, fetched=_PASS)["host_ci_green"] is False


def test_1695_recorded_host_ci_true_cannot_clear_an_unknown(tmp_path: Path) -> None:
    spec = _spec(tmp_path, hostCiGreen=True)
    fetched = {"tfactory_verdict": "pass", "host_ci_green": None}
    assert pe.merge_gate_signals(spec, fetched=fetched)["host_ci_green"] is False


def test_1697_metadata_greens_do_not_loosen(tmp_path: Path) -> None:
    out = pe.merge_gate_signals(_spec(tmp_path, **_GREEN))
    assert out["tfactory_verdict"] is None
    assert out["host_ci_green"] is False


def test_1697_no_fetch_is_not_passed(tmp_path: Path) -> None:
    assert pe.merge_gate_signals(_spec(tmp_path)) == {
        "host_ci_green": False,
        "tfactory_verdict": None,
        "achieved_val": 0,
        "val_floor": None,
        "ci_parity": True,
    }


# --------------------------------------------------------------------------- #
# #1696: the DB receipt holds after the QA Fixer deletes the file
# --------------------------------------------------------------------------- #


async def _receipt_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'r.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    monkeypatch.setattr(
        "server.database.engine.async_session_factory",
        async_sessionmaker(engine, expire_on_commit=False),
    )
    monkeypatch.setattr(hrs, "on_record", _REAL_ON_RECORD)
    return engine


async def test_1696_deleted_receipt_file_still_holds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = await _receipt_db(tmp_path, monkeypatch)
    try:
        spec = _spec(tmp_path)
        receipt = spec / pe._HANDBACK_RECEIPT
        receipt.write_text("{}")
        await hrs.record(spec)
        receipt.unlink()  # what a QA Fixer on the control-plane spec dir can do
        assert await _endgame_auto_merge(spec, "auto", monkeypatch) is False
    finally:
        await engine.dispose()


async def test_1696_no_receipt_row_still_merges(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = await _receipt_db(tmp_path, monkeypatch)
    try:
        assert await _endgame_auto_merge(_spec(tmp_path), "auto", monkeypatch) is True
    finally:
        await engine.dispose()


@pytest.mark.parametrize(("held", "expected"), [(True, False), (False, True)])
async def test_1696_merge_time_gate_checks_the_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, held: bool, expected: bool
) -> None:
    async def _on_record(_spec_dir: object) -> bool:
        return held

    monkeypatch.setattr(hrs, "on_record", _on_record)
    gate = pe._with_receipt_veto(
        lambda _h: True, _spec(tmp_path), asyncio.get_running_loop()
    )
    assert await asyncio.to_thread(gate, "deadbeef") is expected


# --------------------------------------------------------------------------- #
# #1963: a passing verdict cannot merge past a red deterministic floor
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("host_ci", "late_meta", "merges"),
    [
        (False, None, False),
        (True, {"achievedVal": "VAL-1", "valFloor": "VAL-3"}, False),
        (True, {"ciParity": False}, False),
        (True, None, True),
    ],
    ids=["host_ci_red", "val_below_floor", "ci_parity_false", "all_green"],
)
async def test_1963_a_pass_verdict_cannot_merge_past_a_red_floor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    host_ci: bool,
    late_meta: dict[str, object] | None,
    merges: bool,
) -> None:
    """The permissive model verdict is evidence, and the floor decides (Factory#1963)."""
    spec = _spec(tmp_path)
    calls: list[object] = []

    def _merge(*_a: object, **k: object) -> bool:
        calls.append(k.get("match_head"))
        return True

    def _create_pr(**_k: object) -> int:
        if late_meta is not None:
            (spec / "task_metadata.json").write_text(json.dumps(late_meta))
        return 42

    monkeypatch.setattr(pe, "merge_pr", _merge)
    monkeypatch.setattr(pe, "create_pr", _create_pr)
    monkeypatch.setattr(pe, "_pr_title_body", lambda _d, _s: ("t", "b"))
    monkeypatch.setattr(
        "pfactory.tfactory_client.tfactory_verdict", lambda *_a, **_k: "pass"
    )
    monkeypatch.setattr(pe, "host_ci_green", lambda *_a, **_k: host_ci)
    monkeypatch.setattr(pe, "required_checks_green", lambda *_a, **_k: True)
    monkeypatch.setattr(pe, "_pr_head", lambda *_a: "deadbeef")
    real = pe.watch_and_finish

    async def _watch(**kw: Any) -> dict[str, object]:
        out: dict[str, object] = await real(**kw, poll_interval=0, max_minutes=1)
        return out

    monkeypatch.setattr(pe, "watch_and_finish", _watch)

    result = await pe.run_pr_endgame(
        spec_dir=spec,
        spec_id="001-x",
        worktree=spec,
        branch="aifactory/001-x",
        base="main",
        repo="owner/repo",
        auto_merge=True,
        review_tier="auto",
        reviewer="aifactory",
        review_fn=lambda: pe.ReviewState("approved"),
        background=False,
        trusted=None,
    )
    if merges:
        assert calls == ["deadbeef"]
        assert result["merged"] is True
    else:
        assert calls == []
        assert result["merged"] is False
        assert result["reason"] == "merge_gate_timeout"


def test_endgame_hands_the_canonical_trailer_block_to_the_watcher(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Factory#1960: the squash body comes from the canonical spec dir."""
    monkeypatch.setenv("AIFACTORY_AGENT_COMMIT_TRAILERS", "1")
    spec = _spec(tmp_path)
    (spec / "requirements.json").write_text(
        json.dumps({"agent_identity": "agent:aifactory/k1", "originator": "human:x"})
    )
    captured: dict[str, object] = {}

    async def _fake_watch(**kwargs: object) -> dict[str, object]:
        captured["merge_body"] = kwargs.get("merge_body")
        return {"merged": False, "reason": "stub"}

    monkeypatch.setattr(pe, "watch_and_finish", _fake_watch)
    monkeypatch.setattr(pe, "create_pr", lambda **_k: 42)
    monkeypatch.setattr(pe, "request_copilot_review", lambda *_a, **_k: True)
    monkeypatch.setattr(pe, "_pr_title_body", lambda _d, _s: ("t", "b"))
    asyncio.run(
        pe.run_pr_endgame(
            spec_dir=spec,
            spec_id="001-x",
            worktree=tmp_path / "wt",
            branch="aifactory/001-x",
            base="main",
            repo="owner/repo",
            auto_merge=True,
            reviewer="copilot",
            background=False,
            trusted=None,
        )
    )
    assert captured["merge_body"] == (
        "Agent-Identity: agent:aifactory/k1\nOriginator: human:x"
    )


# --- #2171: verification bound to the merged tree ---------------------------

_A, _B, _C, _D = "a" * 40, "b" * 40, "c" * 40, "d" * 40


def _gate_2171(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    at_verified: str | None = None,
    at_head: str | None = None,
    same: bool | None,
) -> tuple[Any, dict[str, Any]]:
    """A merge gate whose TFactory result is for ``_A``; the PR head is ``_B``."""
    seen: dict[str, Any] = {"sha_calls": 0}

    def verdict(_spec: Path, _id: str, *, head: str, vote: dict[str, Any]) -> Any:  # noqa: ARG001 - matches tfactory_verdict's signature
        return at_verified if head == _A else at_head

    def verified_sha(*_a: object, **_k: object) -> str:
        seen["sha_calls"] += 1
        return _A

    def disposition(_spec: Path, _tier: str | None, **kwargs: Any) -> str:
        fetched = kwargs["fetch_signals"]()
        return (
            str(pe.AUTO_MERGE_DISPOSITION)
            if fetched["tfactory_verdict"] == "pass"
            else str(pe.HOLD_BLOCKING_DISPOSITION)
        )

    def evidence(*_args: object, head: str, **kwargs: object) -> str:
        seen["evidence_head"] = head
        seen["stale"] = kwargs.get("stale")
        return "evidence"

    monkeypatch.setattr(wb, "writeback_base", lambda _spec, _head: None)
    monkeypatch.setattr("pfactory.tfactory_client.tfactory_verdict", verdict)
    monkeypatch.setattr("pfactory.tfactory_client.tfactory_verified_sha", verified_sha)
    monkeypatch.setattr(pe, "_same_tree", lambda *_a, **_k: same)
    monkeypatch.setattr(pe, "host_ci_green", lambda *_a, **_k: True)
    monkeypatch.setattr(pe, "required_checks_green", lambda *_a, **_k: True)
    monkeypatch.setattr(pe, "merge_disposition", disposition)
    monkeypatch.setattr(pe, "merge_gate_signals", lambda *_a, **_k: {})
    monkeypatch.setattr(pe, "write_verify_evidence", lambda *_a, **_k: True)
    monkeypatch.setattr(pe, "verify_evidence_block", evidence)
    gate = pe._build_merge_gate(
        tmp_path,
        "001-x",
        ("owner", "repo"),
        None,
        "auto",
        None,
        False,
        lambda *_a: pe.CmdResult(0, "", ""),
        "main",
        pr=42,
    )
    return gate, seen


def test_2171_a_pass_is_reused_for_an_identical_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate, seen = _gate_2171(tmp_path, monkeypatch, at_verified="pass", same=True)
    assert gate(_B) is True
    assert seen["evidence_head"] == _A


@pytest.mark.parametrize(
    ("at_verified", "same"), [("fail", True), ("pass", False), ("pass", None)]
)
def test_2171_nothing_else_is_reused(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    at_verified: str,
    same: bool | None,
) -> None:
    gate, seen = _gate_2171(tmp_path, monkeypatch, at_verified=at_verified, same=same)
    assert gate(_B) is False
    if same is None:  # an unknown comparison is not reported as stale
        assert seen["stale"] is None


def test_2171_a_pass_at_the_head_needs_no_comparison(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate, seen = _gate_2171(tmp_path, monkeypatch, at_head="pass", same=None)
    assert gate(_B) is True
    assert seen["sha_calls"] == 0


def _tree_runner(*outs: tuple[int, str]) -> tuple[Any, list[list[str]]]:
    calls: list[list[str]] = []
    answers = list(outs)

    def runner(argv: list[str], _cwd: str | None) -> pe.CmdResult:
        calls.append(argv)
        rc, out = answers[len(calls) - 1]
        return pe.CmdResult(rc, out, "")

    return runner, calls


@pytest.mark.parametrize(
    ("outs", "expected"),
    [
        (((0, _C + "\n"), (0, _C.upper())), True),
        (((0, _C), (0, _D)), False),
        (((1, _C), (0, _C)), None),
        (((0, ""), (0, _C)), None),
        (((0, _C), (0, "not-a-tree")), None),
    ],
)
def test_2171_same_tree_is_three_valued(
    outs: tuple[tuple[int, str], ...], expected: bool | None
) -> None:
    runner, calls = _tree_runner(*outs)
    assert pe._same_tree("owner", "repo", _A, _B, runner) is expected
    assert calls[0][:3] == ["gh", "api", f"/repos/owner/repo/git/commits/{_A}"]


@pytest.mark.parametrize(("a", "b"), [("a" * 12, _B), (_A, "b" * 12), (_A, "z" * 40)])
def test_2171_same_tree_needs_full_shas_before_any_request(a: str, b: str) -> None:
    runner, calls = _tree_runner()
    assert pe._same_tree("owner", "repo", a, b, runner) is None
    assert calls == []


def test_2171_same_tree_survives_a_raising_runner() -> None:
    def runner(_argv: list[str], _cwd: str | None) -> pe.CmdResult:
        raise RuntimeError("boom")

    assert pe._same_tree("owner", "repo", _A, _B, runner) is None


def _no_runner(_argv: list[str], _cwd: str | None) -> pe.CmdResult:
    raise AssertionError("no request expected")


@pytest.mark.parametrize(
    ("verified", "base", "same", "expected"),
    [
        (None, None, False, None),
        (_B, None, False, None),
        (_A, _A, False, None),
        (_A, None, True, None),
        (_A, None, False, "different"),
        (_A, None, None, "unknown"),
    ],
)
def test_2171_stale_verification(  # noqa: PLR0913 - one row per covered case
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    verified: str | None,
    base: str | None,
    same: bool | None,
    expected: str | None,
) -> None:
    monkeypatch.setattr(
        "pfactory.tfactory_client.tfactory_verified_sha", lambda *_a, **_k: verified
    )
    monkeypatch.setattr(wb, "writeback_base", lambda _spec, _head: base)
    monkeypatch.setattr(pe, "_same_tree", lambda *_a, **_k: same)
    out = pe.stale_verification(tmp_path, "001-x", _B, "owner", "repo", _no_runner)
    assert out == (
        expected and {"verified_sha": _A, "head_sha": _B, "compared": expected}
    )


def test_2171_stale_verification_short_head_is_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "pfactory.tfactory_client.tfactory_verified_sha", lambda *_a, **_k: _A
    )
    monkeypatch.setattr(wb, "writeback_base", lambda _spec, _head: None)
    out = pe.stale_verification(tmp_path, "001-x", "b" * 12, "o", "r", _no_runner)
    assert out is not None
    assert out["compared"] == "unknown"


def test_2171_stale_verification_never_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*_a: object, **_k: object) -> str:
        raise RuntimeError("boom")

    monkeypatch.setattr("pfactory.tfactory_client.tfactory_verified_sha", boom)
    assert pe.stale_verification(tmp_path, "001-x", _B, "o", "r", _no_runner) is None


@pytest.mark.parametrize(
    ("located", "project", "expected"),
    [
        (_B, "p1", "/api/tasks/p1:001-x/handoff-tfactory"),
        (_C, "p1", None),
        (None, "p1", None),
        (_B, None, None),
        ("raise", "p1", None),
    ],
)
def test_2171_reverify_only_when_aifactory_holds_the_head(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    located: str | None,
    project: str | None,
    expected: str | None,
) -> None:
    def locate(*_a: object) -> tuple[Path, str] | None:
        if located == "raise":
            raise RuntimeError("boom")
        return (tmp_path, located) if located else None

    monkeypatch.setattr("pfactory.tfactory_client._locate_build_commit", locate)
    assert pe._reverify_path(tmp_path, "001-x", project, _B) == expected


def _endgame_2171(  # noqa: PLR0913 - one knob per case
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    same: bool | None,
    verdict: str = "pass",
    qa: str | None = None,
    heads: Any = None,
    located: str = _B,
) -> tuple[dict[str, object], list[object], list[str]]:
    """Run the real endgame watcher against a head TFactory did not verify."""
    spec = _contracted(tmp_path, monkeypatch, _deployment(system_gates=["ci-green"]))
    merges: list[object] = []
    blocks: list[str] = []
    seq = iter(heads) if heads else None

    def head(*_a: object) -> str:
        return next(seq, _D) if seq else _B

    def merge(*_a: object, **kw: object) -> bool:
        merges.append(kw.get("match_head"))
        return True

    monkeypatch.setattr("server.services.qa_gate.check", lambda *_a: qa)
    monkeypatch.setattr(pe, "merge_pr", merge)
    monkeypatch.setattr(pe, "create_pr", lambda **_k: 42)
    monkeypatch.setattr(pe, "_pr_title_body", lambda _d, _s: ("t", "b"))
    monkeypatch.setattr(
        pe, "write_verify_evidence", lambda _o, _r, _n, b, **_k: blocks.append(b)
    )
    monkeypatch.setattr(
        "pfactory.tfactory_client.tfactory_verdict",
        lambda _s, _i, *, head, vote: verdict if head == _A else None,  # noqa: ARG005
    )
    monkeypatch.setattr(
        "pfactory.tfactory_client.tfactory_verified_sha", lambda *_a, **_k: _A
    )
    monkeypatch.setattr(
        "pfactory.tfactory_client._locate_build_commit",
        lambda *_a: (tmp_path, located),
    )
    monkeypatch.setattr(wb, "writeback_base", lambda _s, _h: None)
    monkeypatch.setattr(pe, "_same_tree", lambda *_a, **_k: same)
    monkeypatch.setattr(pe, "host_ci_green", lambda *_a, **_k: True)
    monkeypatch.setattr(pe, "required_checks_green", lambda *_a, **_k: True)
    monkeypatch.setattr(pe, "_pr_head", head)
    real = pe.watch_and_finish

    async def _watch(**kw: Any) -> dict[str, object]:
        out: dict[str, object] = await real(**kw, poll_interval=0, max_minutes=1)
        return out

    monkeypatch.setattr(pe, "watch_and_finish", _watch)
    result = asyncio.run(
        pe.run_pr_endgame(
            spec_dir=spec,
            spec_id="001-x",
            worktree=spec,
            branch="aifactory/001-x",
            base="main",
            repo="owner/repo",
            auto_merge=True,
            review_tier="auto",
            reviewer="aifactory",
            review_fn=lambda: pe.ReviewState("approved"),
            background=False,
            trusted=None,
            project_id="p1",
        )
    )
    return result, merges, blocks


@pytest.mark.parametrize(
    ("qa", "located", "reverify"),
    [
        ("qa_stale", _B, "/api/tasks/p1:001-x/handoff-tfactory"),
        ("qa_stale", _C, None),
        (None, _B, "/api/tasks/p1:001-x/handoff-tfactory"),
    ],
)
def test_2171_a_stale_head_ends_as_verification_stale(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    qa: str | None,
    located: str,
    reverify: str | None,
) -> None:
    result, merges, blocks = _endgame_2171(
        tmp_path, monkeypatch, same=False, qa=qa, located=located
    )
    assert merges == []
    assert result["merged"] is False
    assert result["reason"] == "verification_stale"
    assert (result["verified_sha"], result["head_sha"]) == (_A, _B)
    assert result["reverify"] == reverify
    assert result.get("detail") == (None if reverify else pe.REVERIFY_BLOCKED)
    if qa is None:
        assert any("Verification: stale (verified `aaaaaaaaaaaa`" in b for b in blocks)


def test_2171_the_same_tree_reuses_a_pass_when_qa_is_green(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result, merges, _ = _endgame_2171(tmp_path, monkeypatch, same=True)
    assert merges == [_B]
    assert result["merged"] is True


@pytest.mark.parametrize(
    ("same", "verdict", "qa"),
    [(True, "pass", "qa_stale"), (True, "fail", None), (None, "pass", None)],
)
def test_2171_everything_else_still_holds_as_a_timeout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    same: bool | None,
    verdict: str,
    qa: str | None,
) -> None:
    result, merges, blocks = _endgame_2171(
        tmp_path, monkeypatch, same=same, verdict=verdict, qa=qa
    )
    assert merges == []
    assert result["reason"] == "merge_gate_timeout"
    assert "verified_sha" not in result
    assert not any("Verification: stale" in b for b in blocks)


def test_2171_the_reason_follows_the_current_head(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result, merges, _ = _endgame_2171(tmp_path, monkeypatch, same=False, heads=[_B])
    assert merges == []
    assert (result["reason"], result["head_sha"]) == ("verification_stale", _D)


def test_2171_a_handback_after_a_stale_poll_still_reaches_the_veto(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[int] = []

    async def on_record(_spec: object) -> bool:
        calls.append(1)
        return len(calls) > 2  # the veto lets the first gate poll through

    monkeypatch.setattr(hrs, "on_record", on_record)
    result, merges, blocks = _endgame_2171(tmp_path, monkeypatch, same=False)
    assert merges == []
    assert result["merged"] is False
    assert (result["reason"], result["head_sha"]) == ("verification_stale", _B)
    assert len(calls) > 2
    assert any("Verification: stale" in b for b in blocks)  # a poll ran before the veto


_LINK = "/api/tasks/p1:001-x/handoff-tfactory"
_ADOPTED = {"source_branch": "feat/x", "approved_head_sha": _C, "pr_number": 7}


@pytest.mark.parametrize(
    ("meta", "recorded", "branch_sha", "expected"),
    [
        (_ADOPTED, _B, _C, _LINK),  # the hand-over sends the recorded commit
        (_ADOPTED, _C, _B, None),
        (_ADOPTED, "", _B, _LINK),
        (_ADOPTED, "", _C, None),  # it would push another commit than it reports
        ({"pr_number": 7}, "", _B, None),  # the hand-over refuses this metadata
    ],
)
def test_2171_reverify_follows_the_commit_the_handover_uses(  # noqa: PLR0913
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    meta: dict[str, object],
    recorded: str,
    branch_sha: str,
    expected: str | None,
) -> None:
    (tmp_path / "task_metadata.json").write_text(json.dumps(meta))
    tc = "pfactory.tfactory_client."
    monkeypatch.setattr(tc + "_locate_build_commit", lambda *_a: (tmp_path, _B))
    monkeypatch.setattr(tc + "_recorded_build_sha", lambda _i: recorded)
    monkeypatch.setattr(tc + "_project_dir", lambda _s: tmp_path)
    monkeypatch.setattr(tc + "_build_branch_commit", lambda *_a: branch_sha)
    assert pe._reverify_path(tmp_path, "001-x", "p1", _B) == expected


def _watch_2171(  # noqa: PLR0913 - one knob per case
    monkeypatch: pytest.MonkeyPatch,
    *,
    release: threading.Event | None = None,
    stale_fn: Any,
    poll_interval: int = 0,
    gate_ends_at: float | None = None,
    pause_after_first: bool = False,
) -> tuple[dict[str, Any], int, float]:
    """The real watcher, gate held, on a clock only its sleeps and gate move."""
    clock = [0.0]
    gates: list[str] = []

    async def sleep(seconds: float) -> None:
        clock[0] += max(0.0, seconds)

    def gate(head: str) -> bool:
        gates.append(head)
        if gate_ends_at is not None:
            clock[0] = gate_ends_at
        return False

    monkeypatch.setattr(pe, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(
        pe,
        "asyncio",
        SimpleNamespace(
            sleep=sleep, to_thread=asyncio.to_thread, wait_for=asyncio.wait_for
        ),
    )
    monkeypatch.setattr(pe, "_pr_head", lambda *_a: _B)
    monkeypatch.setattr(pe, "_paused", lambda _s: pause_after_first and bool(gates))

    async def run() -> tuple[dict[str, Any], float]:
        start = real_time.perf_counter()
        out: dict[str, Any] = await pe.watch_and_finish(
            owner="o",
            repo="r",
            pr=5,
            auto_merge=True,
            review_fn=lambda: pe.ReviewState("approved"),
            merge_gate=gate,
            stale_fn=stale_fn,
            poll_interval=poll_interval,
            max_minutes=1,
        )
        elapsed = real_time.perf_counter() - start
        if release is not None:
            release.set()  # or asyncio.run waits for the abandoned thread
        return out, elapsed

    result, elapsed = asyncio.run(run())
    return result, len(gates), elapsed


_STALE = {"verified_sha": _A, "head_sha": _B, "reverify": None}


def test_2171_polling_leaves_time_for_the_stale_lookup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result, polls, _ = _watch_2171(
        monkeypatch, stale_fn=lambda: dict(_STALE), poll_interval=30
    )
    assert (result["reason"], polls) == ("verification_stale", 2)


def test_2171_no_time_left_gives_the_plain_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[int] = []
    result, _, _ = _watch_2171(
        monkeypatch, stale_fn=lambda: calls.append(1), gate_ends_at=61.0
    )
    assert (result["reason"], calls) == ("merge_gate_timeout", [])


def test_2171_a_hanging_stale_lookup_is_cut_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(pe, "_STALE_MIN_SECONDS", 0.01)
    monkeypatch.setattr(pe, "_STALE_MAX_SECONDS", 0.05)
    release = threading.Event()

    def hang() -> dict[str, object]:
        release.wait(2)
        return dict(_STALE)

    result, _, elapsed = _watch_2171(monkeypatch, stale_fn=hang, release=release)
    assert result["reason"] == "merge_gate_timeout"
    assert elapsed < 1.5


def test_2171_the_stale_lookup_has_a_small_lower_bound(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def slow() -> dict[str, object]:
        real_time.sleep(0.05)
        return dict(_STALE)

    result, _, _ = _watch_2171(monkeypatch, stale_fn=slow, gate_ends_at=59.999)
    assert result["reason"] == "verification_stale"


def test_2171_a_paused_task_runs_no_stale_lookup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[int] = []
    result, _, _ = _watch_2171(
        monkeypatch, stale_fn=lambda: calls.append(1), pause_after_first=True
    )
    assert (result["reason"], calls) == ("paused_timeout", [])
