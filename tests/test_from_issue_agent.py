"""#2401: the optional ``agent`` field on POST /api/tasks/from-issue."""

from __future__ import annotations

import json
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT / "apps" / "web-server"))
sys.path.insert(0, str(_ROOT / "apps" / "backend"))

import qa.independence  # noqa: E402
from fastapi import HTTPException  # noqa: E402
from phase_config import get_phase_model, infer_provider_from_model  # noqa: E402
from pydantic import ValidationError  # noqa: E402
from run_gates import RunGates  # noqa: E402
from server.routes import from_issue  # noqa: E402
from server.routes.from_issue import FromIssueRequest, create_from_issue  # noqa: E402
from server.services import audit_service, build_backend  # noqa: E402

from tests.test_from_issue_route import _task_metadata, project  # noqa: E402, F401


@pytest.fixture(autouse=True)
def all_available(monkeypatch):
    monkeypatch.setenv("AIFACTORY_RUNTIMES", "codex,antigravity")
    monkeypatch.setattr(qa.independence, "is_configured", lambda _model: True)
    monkeypatch.delenv("AIFACTORY_BUILD_BACKEND", raising=False)
    monkeypatch.delenv("AIFACTORY_CLI_CREDS_SECRET", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "dummy")
    monkeypatch.setenv("GEMINI_API_KEY", "dummy")


def _request(label: str = "factory:hard", **kwargs) -> FromIssueRequest:
    payload = {"number": 1, "title": "t", "body": "b", "labels": [{"name": label}]}
    return FromIssueRequest(project_id="p", payload=payload, **kwargs)


@pytest.mark.parametrize(
    ("agent", "provider"),
    [("claude", "claude"), ("codex", "codex"), ("antigravity", "antigravity")],
)
async def test_agent_drives_planning_coding_and_fixer(project, agent, provider):
    tmp_path, _ = project
    out = await create_from_issue(_request(agent=agent))
    spec_dir = tmp_path / ".aifactory" / "specs" / out["spec_id"]

    for phase in ("planning", "coding", "qa_fixer"):
        assert infer_provider_from_model(get_phase_model(spec_dir, phase)) == provider
    assert infer_provider_from_model(get_phase_model(spec_dir, "qa")) == "claude"
    meta = _task_metadata(tmp_path, out["spec_id"])
    assert meta["requestedAgent"] == agent
    assert meta["model"] == "opus"  # hard tier: claude is not downgraded


async def test_absent_agent_changes_nothing(project):
    tmp_path, _ = project
    out = await create_from_issue(_request())
    meta = _task_metadata(tmp_path, out["spec_id"])
    assert meta["model"] == "opus"
    assert not {"phaseModels", "requestedAgent", "isAutoProfile"} & meta.keys()
    assert "phase_models" not in out["execution"]
    assert "agent" not in out
    again = await create_from_issue(_request())
    assert again["deduplicated"] is True
    assert "agent" not in again


@pytest.mark.parametrize("agent", ["claude", "codex", "antigravity"])
async def test_non_claude_tier_model_is_replaced(project, monkeypatch, agent):
    monkeypatch.setattr(
        from_issue,
        "build_execution_block",
        lambda *a, **k: {"model": "ollama:x", "skip_planning": True},
    )
    tmp_path, _ = project
    out = await create_from_issue(_request("factory:low", agent=agent))
    meta = _task_metadata(tmp_path, out["spec_id"])
    assert meta["model"] == "sonnet"
    coding = "sonnet" if agent == "claude" else agent
    assert meta["phaseModels"]["coding"] == coding


@pytest.mark.parametrize("bad", ["gemini", "opus", "codex:gpt-6.2", "Codex", ""])
def test_unknown_agent_is_refused(bad):
    with pytest.raises(ValidationError):
        _request(agent=bad)


@pytest.mark.parametrize("why", ["disabled", "no-login"])
async def test_unavailable_agent_creates_nothing(project, monkeypatch, why):
    if why == "disabled":
        monkeypatch.delenv("AIFACTORY_RUNTIMES")
    else:
        monkeypatch.setattr(qa.independence, "is_configured", lambda _model: False)
    tmp_path, started = project
    with pytest.raises(HTTPException) as exc:
        await create_from_issue(_request(agent="codex"))
    assert exc.value.status_code == 422
    assert exc.value.detail["error"] == "agent_unavailable"
    assert not started
    assert not (tmp_path / ".aifactory").exists()


async def test_audit_entry_names_the_agent(project, monkeypatch):
    rows = []

    async def _audit(*args, **kwargs):
        rows.append((args, kwargs))

    async def _allow(*args, **kwargs):
        return None

    monkeypatch.setattr(from_issue, "audit_task_action", _audit)
    monkeypatch.setattr(from_issue, "authorize_project_for_user", _allow)
    raw = SimpleNamespace(state=SimpleNamespace(user={"id": "u1"}), client=None)
    out = await create_from_issue(_request(agent="codex"), raw, db=object())
    args, kwargs = rows[0]
    assert args[1] == from_issue.ACTION_TASK_CREATE
    assert args[2] == out["task_id"]
    assert kwargs["details"] == {"agent": "codex"}


@pytest.mark.parametrize(
    ("agent", "subtask_model", "kept"),
    [
        ("codex", "haiku", None),
        ("antigravity", "sonnet", None),
        ("claude", "codex", None),
        ("claude", "haiku", "haiku"),
        (None, "haiku", "haiku"),
    ],
)
async def test_subtask_model_cannot_leave_the_agent(
    project, agent, subtask_model, kept
):
    tmp_path, _ = project
    out = await create_from_issue(_request(agent=agent))
    spec_dir = tmp_path / ".aifactory" / "specs" / out["spec_id"]
    gates = RunGates.capture(spec_dir, spec_dir, None)
    plan = {"phases": [{"subtasks": [{"id": "1", "model": subtask_model}]}]}

    # both the live plan and an approved-plan snapshot
    assert replace(gates, approved_plan=None).subtask_model("1", subtask_model) == kept
    assert replace(gates, approved_plan=plan).subtask_model("1", None) == kept


async def test_redelivery_returns_the_existing_task_and_its_agent(project, monkeypatch):
    first = await create_from_issue(_request(agent="codex"))
    assert first["agent"] == "codex"
    monkeypatch.delenv("AIFACTORY_RUNTIMES")  # codex is gone since
    for again in ("codex", "claude"):
        out = await create_from_issue(_request(agent=again))
        assert out["deduplicated"] is True
        assert (out["spec_id"], out["agent"]) == (first["spec_id"], "codex")
    assert "agent" not in await create_from_issue(_request())


@pytest.mark.parametrize("user", [{"id": "u1"}, None])
async def test_audit_row_is_written_with_or_without_a_user(project, monkeypatch, user):
    rows = []

    async def _log(**kwargs):
        rows.append(kwargs)

    async def _allow(*args, **kwargs):
        return None

    monkeypatch.setattr(audit_service, "log_audit_event_bg", _log)
    monkeypatch.setattr(from_issue, "authorize_project_for_user", _allow)
    raw = SimpleNamespace(state=SimpleNamespace(user=user), client=None)
    out = await create_from_issue(_request(agent="codex"), raw, db=object())
    assert [(r["resource_id"], r["details"]) for r in rows] == [
        (out["task_id"], {"agent": "codex"})
    ]
    assert rows[0]["user_id"] == (user or {}).get("id")


async def test_bad_runtimes_setting_is_a_refusal(project, monkeypatch):
    monkeypatch.setenv("AIFACTORY_RUNTIMES", "codex,typo")
    with pytest.raises(HTTPException) as exc:
        await create_from_issue(_request(agent="codex"))
    assert exc.value.status_code == 422


@pytest.mark.parametrize(
    ("agent", "env", "cred_file", "backend", "secret", "ok"),
    [
        # local build: it inherits the web server's env, checked by is_configured
        ("codex", "CODEX_API_KEY", None, "subprocess", "", True),
        # Job build: forwarded env names, or a file the cli-creds secret seeds
        ("codex", "CODEX_API_KEY", None, "kubejob", "s", False),
        ("codex", "OPENAI_API_KEY", None, "kubejob", "", True),
        ("codex", None, ".codex/auth.json", "kubejob", "", False),
        ("codex", None, ".codex/auth.json", "kubejob", "s", True),
        ("antigravity", None, ".gemini/oauth_creds.json", "kubejob", "", False),
        ("antigravity", None, ".gemini/oauth_creds.json", "kubejob", "s", True),
        ("antigravity", "GOOGLE_API_KEY", None, "kubejob", "", True),
        ("antigravity", None, None, "kubejob", "s", False),
    ],
)
async def test_login_must_reach_the_build(  # noqa: PLR0913
    project, monkeypatch, tmp_path, agent, env, cred_file, backend, secret, ok
):
    for name in (
        "OPENAI_API_KEY",
        "CODEX_API_KEY",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("AIFACTORY_BUILD_BACKEND", backend)
    monkeypatch.setenv("AIFACTORY_CLI_CREDS_SECRET", secret)
    if env:
        monkeypatch.setenv(env, "dummy")
    if cred_file:
        (home / cred_file).parent.mkdir(parents=True)
        (home / cred_file).write_text("{}")
    if ok:
        assert (await create_from_issue(_request(agent=agent)))["agent"] == agent
    else:
        with pytest.raises(HTTPException) as exc:
            await create_from_issue(_request(agent=agent))
        assert exc.value.detail["error"] == "agent_unavailable"


@pytest.mark.parametrize("agent", ["codex", "claude", None])
async def test_no_fallback_model_for_a_requested_agent(tmp_path, monkeypatch, agent):
    from server.services.agent_service import AgentService
    from server.specpath import spec_dir_for
    from server.websockets import events

    monkeypatch.delenv("AIFACTORY_MODEL_FALLBACK", raising=False)
    spec_dir = spec_dir_for(tmp_path, "001-x")
    spec_dir.mkdir(parents=True)
    meta = {"requestedAgent": agent} if agent else {}
    (spec_dir / "task_metadata.json").write_text(json.dumps(meta))
    spawned, sent = [], []

    async def _exec(*cmd, **kwargs):
        spawned.append(cmd)
        return object()

    async def _broadcast(event, data):
        sent.append(data["message"])

    monkeypatch.setattr("asyncio.create_subprocess_exec", _exec)
    monkeypatch.setattr(events, "broadcast_event", _broadcast)
    svc = AgentService()
    svc._task_profiles["t1"] = {"model": "codex", "attempt": 1}
    proc = await svc._retry_task_with_fallback_model(
        "t1", tmp_path, "001-x", ["run.py", "--model", "codex"], {}
    )
    if agent:
        assert proc is None
        assert not spawned
        assert f"Agent '{agent}' was requested" in sent[0]
    else:
        assert proc is not None
        assert spawned


def test_counted_login_names_are_forwarded_to_the_job():
    for names in build_backend._LOGIN_ENV.values():
        assert set(names) <= set(build_backend._PASSTHROUGH_BUILD_ENV)
