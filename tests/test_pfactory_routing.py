"""Tests for PFactory taxonomy → scheduling/routing (epic #327, #331).

Covers the pure decisions in ``pfactory.routing`` plus the two wired behaviours:
priority-ordered task listing and TFactory routing at task start.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from pfactory.routing import CODER, TFACTORY, priority_rank, routing_target
from pfactory.taxonomy import classify_labels

# The wired behaviours live in the web-server package.
_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT / "apps" / "web-server"))
sys.path.insert(0, str(_ROOT / "apps" / "backend"))


# ── priority_rank (pure) ───────────────────────────────────────────────────


@pytest.fixture(autouse=True)
def _empty_build_queue(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests queue nothing: do not read a real queue store (#2442)."""
    from server.services.agent_service import AgentService  # noqa: PLC0415

    monkeypatch.setattr(
        AgentService, "is_queued_anywhere", AsyncMock(return_value=False)
    )
    monkeypatch.setattr(AgentService, "fixer_works", AsyncMock(return_value=False))


def test_priority_rank_orders_p0_first():
    assert (
        priority_rank("p0")
        < priority_rank("p1")
        < priority_rank("p2")
        < priority_rank("p3")
    )


def test_priority_rank_unknown_sorts_last():
    assert priority_rank(None) == 99
    assert priority_rank("") == 99
    assert priority_rank("urgent") == 99
    assert priority_rank("P0") == priority_rank("p0")  # case-insensitive


# ── routing_target (pure) ──────────────────────────────────────────────────


def test_routing_handoff_tfactory_goes_to_tfactory():
    c = classify_labels(["pfactory", "handoff:tfactory", "type:testing"])
    assert routing_target(c) == TFACTORY


def test_routing_handoff_aifactory_goes_to_coder_even_with_testing():
    # Explicit AIFactory handoff is authoritative over a type:testing label.
    c = classify_labels(["pfactory", "handoff:aifactory", "type:testing"])
    assert routing_target(c) == CODER


def test_routing_type_testing_without_handoff_goes_to_tfactory():
    c = classify_labels(["type:testing"])
    assert routing_target(c) == TFACTORY


def test_routing_plain_work_goes_to_coder():
    c = classify_labels(["pfactory", "handoff:aifactory", "type:software"])
    assert routing_target(c) == CODER
    assert routing_target(classify_labels(["bug"])) == CODER


# ── priority scheduling: list_tasks ordering ───────────────────────────────


def _write_spec(project: Path, name: str, labels: list[str]) -> None:
    spec_dir = project / ".aifactory" / "specs" / name
    spec_dir.mkdir(parents=True, exist_ok=True)
    (spec_dir / "requirements.json").write_text(
        json.dumps(
            {
                "title": name,
                "description": "x",
                "githubIssue": {"number": 1, "labels": labels},
            }
        )
    )


async def test_list_tasks_orders_p0_ahead_of_p2(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from server.routes import tasks as tasks_mod
    from sqlalchemy.ext.asyncio import AsyncSession

    project = tmp_path / "proj"
    # p2 spec created first; p0 spec created second — priority must beat recency.
    _write_spec(project, "001-low", ["pfactory", "handoff:aifactory", "priority:p2"])
    _write_spec(project, "002-crit", ["pfactory", "handoff:aifactory", "priority:p0"])

    monkeypatch.setattr(
        tasks_mod, "load_projects", lambda: {"p": {"path": str(project)}}
    )

    async def allow(*_args):
        return None

    monkeypatch.setattr(tasks_mod, "require_project_role", allow)

    async with AsyncSession() as db:
        result = await tasks_mod.list_tasks(
            project_id="p",
            status=None,
            request=SimpleNamespace(state=SimpleNamespace(user={"id": "test"})),
            db=db,
        )
    ordered = [t.spec_id for t in result.tasks]
    assert ordered.index("002-crit") < ordered.index("001-low")


async def test_list_tasks_unprioritised_sorts_after_prioritised(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from server.routes import tasks as tasks_mod
    from sqlalchemy.ext.asyncio import AsyncSession

    project = tmp_path / "proj"
    _write_spec(project, "001-plain", ["bug"])  # no pfactory priority → rank 99
    _write_spec(project, "002-crit", ["pfactory", "handoff:aifactory", "priority:p1"])

    monkeypatch.setattr(
        tasks_mod, "load_projects", lambda: {"p": {"path": str(project)}}
    )

    async def allow(*_args):
        return None

    monkeypatch.setattr(tasks_mod, "require_project_role", allow)

    async with AsyncSession() as db:
        result = await tasks_mod.list_tasks(
            project_id="p",
            status=None,
            request=SimpleNamespace(state=SimpleNamespace(user={"id": "test"})),
            db=db,
        )
    ordered = [t.spec_id for t in result.tasks]
    assert ordered.index("002-crit") < ordered.index("001-plain")


# ── TFactory routing at task start ─────────────────────────────────────────


async def _no_record(_spec_dir):
    return None


async def test_start_task_routes_tfactory_child_away_from_coder(tmp_path, monkeypatch):
    from server.routes import execution as exec_mod
    from server.routes.execution import StartTaskRequest

    project = tmp_path / "proj"
    _write_spec(project, "001-tests", ["pfactory", "handoff:tfactory", "type:testing"])

    monkeypatch.setattr(
        exec_mod, "load_projects", lambda: {"p": {"path": str(project)}}
    )
    monkeypatch.setattr(exec_mod, "lookup", _no_record)

    response = await exec_mod.start_task("p:001-tests", StartTaskRequest(), None)
    # Nothing was sent, so Start is refused (#2497).
    assert response.status_code == 409
    result = json.loads(response.body)
    assert result["routed_to"] == "tfactory"
    # Handoff marker written; the coder was never dispatched.
    assert (
        project / ".aifactory" / "specs" / "001-tests" / "TFACTORY_HANDOFF.md"
    ).exists()
    # Outbound transport ran; unconfigured in the test env → graceful no-op.
    assert result["transport"]["sent"] is False
    assert result["transport"]["reason"] == "not_configured"


async def test_start_task_tfactory_sends_when_configured(tmp_path, monkeypatch):
    from pfactory import tfactory_client
    from server.routes import execution as exec_mod
    from server.routes.execution import StartTaskRequest

    project = tmp_path / "proj"
    _write_spec(project, "001-tests", ["pfactory", "handoff:tfactory", "type:testing"])
    monkeypatch.setattr(
        exec_mod, "load_projects", lambda: {"p": {"path": str(project)}}
    )
    monkeypatch.setattr(exec_mod, "lookup", _no_record)

    # Configure transport + inject a poster so no network is hit. The route
    # imports send_handoff from the module at call time, so patching the env +
    # the module's default poster is enough.
    sent = {}

    async def fake_poster(url, payload, headers):
        sent["payload"] = payload
        return {"status": 202, "ok": True, "body": "queued"}

    monkeypatch.setenv("TFACTORY_BASE_URL", "https://tf.example")
    monkeypatch.setattr(tfactory_client, "_httpx_poster", fake_poster)

    result = await exec_mod.start_task("p:001-tests", StartTaskRequest(), None)
    assert result["routed_to"] == "tfactory"
    assert result["transport"]["sent"] is True
    assert sent["payload"]["spec_id"] == "001-tests"
    assert sent["payload"]["handoff"] == "tfactory"


async def _run_tfactory(tmp_path, monkeypatch, contract, plan):
    from pfactory import tfactory_client
    from server.routes import execution as exec_mod
    from server.routes.execution import StartTaskRequest

    project = tmp_path / "proj"
    _write_spec(project, "001-tests", ["pfactory", "handoff:tfactory", "type:testing"])
    spec = project / ".aifactory" / "specs" / "001-tests"
    (spec / "context").mkdir(parents=True, exist_ok=True)
    (spec / "context" / "task_contract.json").write_text(json.dumps(contract))
    if plan is not None:
        (spec / "implementation_plan.json").write_text(json.dumps(plan))
    monkeypatch.setattr(
        exec_mod, "load_projects", lambda: {"p": {"path": str(project)}}
    )
    monkeypatch.setattr(exec_mod, "lookup", _no_record)
    sent = {}

    async def fake_poster(url, payload, headers):
        sent["payload"] = payload
        return {"status": 202, "ok": True, "body": "queued"}

    monkeypatch.setenv("TFACTORY_BASE_URL", "https://tf.example")
    monkeypatch.setattr(tfactory_client, "_httpx_poster", fake_poster)
    result = await exec_mod.start_task("p:001-tests", StartTaskRequest(), None)
    return result, sent


async def test_start_task_tfactory_hold_withholds_edited_profile(
    tmp_path, monkeypatch, caplog
):
    result, sent = await _run_tfactory(
        tmp_path,
        monkeypatch,
        {"approval": {"by": "pfactory"}, "tfactory": {"lanes": ["unit"]}},
        {"tfactory": {"lanes": ["forged"]}},
    )
    assert result["routed_to"] == "tfactory"
    assert result["transport"]["sent"] is True
    assert sent["payload"]["tfactory"] == {}
    assert (
        sum(
            r.levelname == "WARNING" and "withheld" in r.getMessage()
            for r in caplog.records
        )
        == 1
    )
    assert not any("forged" in r.getMessage() for r in caplog.records)


async def test_start_task_tfactory_legacy_reads_task_contract(tmp_path, monkeypatch):
    _, sent = await _run_tfactory(
        tmp_path,
        monkeypatch,
        {"contract_version": 2, "tfactory": {"lanes": ["unit"]}},
        None,
    )
    assert sent["payload"]["tfactory"] == {"lanes": ["unit"]}


async def test_start_task_does_not_reroute_aifactory_child(tmp_path, monkeypatch):
    from server.routes import execution as exec_mod
    from server.routes.execution import StartTaskRequest

    project = tmp_path / "proj"
    _write_spec(project, "001-feat", ["pfactory", "handoff:aifactory", "type:software"])

    monkeypatch.setattr(
        exec_mod, "load_projects", lambda: {"p": {"path": str(project)}}
    )

    # No implementation_plan.json and no requirements for spec creation beyond
    # what we wrote — the AIFactory path raises (needs spec creation), which
    # proves we did NOT short-circuit to TFactory. A tfactory route would have
    # returned a dict before reaching that point.
    routed_to_tfactory = False
    try:
        result = await exec_mod.start_task("p:001-feat", StartTaskRequest(), None)
        routed_to_tfactory = (
            isinstance(result, dict) and result.get("routed_to") == "tfactory"
        )
    except Exception:
        routed_to_tfactory = False
    assert routed_to_tfactory is False
    assert not (
        project / ".aifactory" / "specs" / "001-feat" / "TFACTORY_HANDOFF.md"
    ).exists()
