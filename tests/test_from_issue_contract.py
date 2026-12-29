"""``from-issue`` with an approved plan's signed contract (#2605)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from fastapi import HTTPException

_TESTS = Path(__file__).resolve().parent
sys.path[:0] = [str(_TESTS.parent / "apps" / "web-server"), str(_TESTS)]

from server.routes import from_issue  # noqa: E402
from server.routes.from_issue import (  # noqa: E402
    FromIssueRequest,
    create_from_issue,
)
from server.services.trusted_contract_store import spec_key_for_dir  # noqa: E402
from test_from_issue_route import project  # noqa: E402, F401 - fixture
from test_trusted_plan import KEY, _complete_plan, _signed  # noqa: E402

PLAN_KEY = "pf-session-1"


@pytest.fixture
def records(monkeypatch):
    monkeypatch.setenv("AIFACTORY_TRUSTED_PLAN_KEY_CFACTORY", KEY)
    stored: dict = {}

    class _Store:
        async def put(self, spec_key, spec_id, contract):
            stored[spec_key] = contract

    monkeypatch.setattr(from_issue, "TrustedContractStore", _Store)
    return stored


def _contract(**extra) -> dict:
    plan = {**_complete_plan(), "correlation_key": PLAN_KEY, **extra}
    plan["final_acceptance"] = ["GET /health answers 200"]
    return _signed(plan)


def _request(contract=None, **payload) -> FromIssueRequest:
    issue = {"title": "Roombook", "body": "The card.", "labels": ["factory:hard"]}
    return FromIssueRequest(
        project_id="p", payload={**issue, **payload}, contract=contract
    )


async def test_the_build_is_tied_to_the_contract_and_still_plans(project, records):  # noqa: F811
    root, started = project
    contract = _contract(execution={"skip_planning": True, "model": "old"})

    res = await create_from_issue(_request(contract))

    spec = root / ".aifactory" / "specs" / res["spec_id"]
    assert records == {spec_key_for_dir(spec): contract}
    assert json.loads((spec / "context" / "task_contract.json").read_text()) == contract
    requirements = json.loads((spec / "requirements.json").read_text())
    assert requirements["provenance"]["trusted_plan"] is True
    for text in (requirements["description"], (spec / "spec.md").read_text()):
        assert "The card." in text
        assert "- GET /health answers 200" in text
    metadata = json.loads((spec / "task_metadata.json").read_text())
    assert (metadata["skipPlanning"], metadata["model"]) == (False, "opus")
    assert not (spec / "implementation_plan.json").exists()
    assert started["execution"]["skip_planning"] is False
    assert res["correlation_key"] == PLAN_KEY


async def test_a_repeated_issue_names_the_same_key(project, records):  # noqa: F811
    first = await create_from_issue(_request(_contract(), number=4))
    again = await create_from_issue(_request(_contract(), number=4))
    assert again["deduplicated"] is True
    assert again["correlation_key"] == first["correlation_key"] == PLAN_KEY


def _tampered() -> dict:
    return {**_contract(), "feature": "Something else"}


def _of_a_pull_request() -> dict:
    return _contract(
        provenance={
            "source_branch": "factory/1-x",
            "approved_head_sha": "a" * 40,
            "repo": "a/x",
            "pr_number": 3,
        }
    )


@pytest.mark.parametrize(
    "contract",
    [
        {},
        _complete_plan(),
        _tampered(),
        _of_a_pull_request(),
        _contract(baseline={"repo": "other/repo"}),
        _contract(baseline={"repo": "https://other.example.com/a/x"}),
        _contract(provenance={"repo": "other/repo"}),
        {"provenance": "invalid"},
        _contract(provenance={"base_ref": "main"}),
    ],
    ids=[
        "empty",
        "unsigned",
        "tampered",
        "pull request",
        "other repository",
        "other host",
        "other repository in the provenance",
        "malformed",
        "other base branch",
    ],
)
async def test_a_bad_contract_is_refused_and_leaves_nothing(project, records, contract):  # noqa: F811
    root, started = project
    with pytest.raises(HTTPException) as err:
        request = _request(contract)
        request.base_branch = "dev"
        await create_from_issue(request)
    assert err.value.status_code == 422
    assert (records, started) == ({}, {})
    assert not (root / ".aifactory").exists()


async def test_a_plan_for_this_repository_is_taken(project, records):  # noqa: F811
    res = await create_from_issue(_request(_contract(baseline={"repo": "a/x"})))
    assert res["success"] is True


async def test_without_a_record_nothing_is_built(project, records, monkeypatch):  # noqa: F811
    root, started = project

    class _Broken:
        async def put(self, *_args):
            raise RuntimeError("no database")

    monkeypatch.setattr(from_issue, "TrustedContractStore", _Broken)
    with pytest.raises(HTTPException) as err:
        await create_from_issue(_request(_contract()))
    assert err.value.status_code == 500
    assert started == {}
    specs = root / ".aifactory" / "specs"
    assert not [d for d in specs.glob("*") if (d / "requirements.json").exists()]


async def test_the_signed_base_and_migration_steer_the_build(project, records):  # noqa: F811
    root, started = project
    contract = _contract(provenance={"base_ref": "dev"}, change_mode="migration")
    res = await create_from_issue(_request(contract, labels=[]))
    assert (res["tier"], started["base_branch"]) == ("hard", "dev")
    metadata = root / ".aifactory" / "specs" / res["spec_id"] / "task_metadata.json"
    assert json.loads(metadata.read_text())["base_branch"] == "dev"


async def test_the_answer_reads_the_key_as_the_events_do(project, records):  # noqa: F811
    url = "https://github.com/a/x/issues/4"
    first = await create_from_issue(_request(_contract(), number=4, url=url))
    again = await create_from_issue(_request(_contract(), number=4, url=url))
    assert first["correlation_key"] == again["correlation_key"] == "a/x#4"


async def test_a_stop_while_the_spec_is_written_leaves_nothing_to_retry(  # noqa: F811
    project, records, monkeypatch
):
    """A redelivery starts over; it never finds a spec without its contract."""
    root, started = project
    write = from_issue._write_spec

    def _stopped(*_args, **_kwargs):
        raise RuntimeError("server stopped")

    monkeypatch.setattr(from_issue, "_write_spec", _stopped)
    with pytest.raises(RuntimeError):
        await create_from_issue(_request(_contract(), number=4))
    monkeypatch.setattr(from_issue, "_write_spec", write)

    res = await create_from_issue(_request(_contract(), number=4))

    assert "deduplicated" not in res
    spec = root / ".aifactory" / "specs" / res["spec_id"]
    assert (spec / "context" / "task_contract.json").exists()
    assert spec_key_for_dir(spec) in records
