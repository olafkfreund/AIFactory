"""Tests for the intake-poller lifespan service config (RFC-0011 #636).

Covers env-gating and AIFACTORY_INTAKE_REPOS parsing — the pure config surface.
The agent SDK is pre-mocked by conftest; the route/provider seams are imported
lazily inside the loop, so importing the service module is cheap.
"""

from __future__ import annotations

import asyncio
import base64
import io
import logging
import os
import sqlite3
import sys
import threading
import time
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT / "apps" / "web-server"))
sys.path.insert(0, str(_ROOT / "apps" / "backend"))

from intake import processed_store  # noqa: E402
from intake.factory_yml import FactoryYmlError  # noqa: E402
from pfactory.tiers import Tier  # noqa: E402
from server import project_registry  # noqa: E402
from server.services import intake_poller as ip  # noqa: E402


def test_disabled_by_default(monkeypatch):
    monkeypatch.delenv("AIFACTORY_INTAKE_POLLER", raising=False)
    assert ip.poller_enabled() is False


def test_enabled_truthy(monkeypatch):
    for val in ("1", "true", "TRUE", "yes", "on"):
        monkeypatch.setenv("AIFACTORY_INTAKE_POLLER", val)
        assert ip.poller_enabled() is True


def test_interval_default_and_floor(monkeypatch):
    monkeypatch.delenv("AIFACTORY_INTAKE_INTERVAL_S", raising=False)
    assert ip.interval_s() == 30.0
    monkeypatch.setenv("AIFACTORY_INTAKE_INTERVAL_S", "1")
    assert ip.interval_s() == 5.0  # floored at 5s
    monkeypatch.setenv("AIFACTORY_INTAKE_INTERVAL_S", "bogus")
    assert ip.interval_s() == 30.0


def test_load_repo_configs_valid(monkeypatch):
    monkeypatch.setenv(
        "AIFACTORY_INTAKE_REPOS",
        '[{"provider":"gitlab","repo":"o/r","project_id":"p","change_mode":"migration"}]',
    )
    cfgs = ip.load_repo_configs()
    assert len(cfgs) == 1
    assert cfgs[0].provider == "gitlab"
    assert cfgs[0].repo == "o/r"
    assert cfgs[0].project_id == "p"
    assert cfgs[0].change_mode == "migration"


def test_load_repo_configs_defaults_provider_github(monkeypatch):
    monkeypatch.setenv("AIFACTORY_INTAKE_REPOS", '[{"repo":"o/r","project_id":"p"}]')
    cfgs = ip.load_repo_configs()
    assert cfgs[0].provider == "github"


def test_load_repo_configs_skips_incomplete(monkeypatch):
    monkeypatch.setenv(
        "AIFACTORY_INTAKE_REPOS",
        '[{"repo":"o/r"},{"project_id":"p"},{"repo":"x","project_id":"y"}]',
    )
    cfgs = ip.load_repo_configs()
    assert len(cfgs) == 1
    assert cfgs[0].repo == "x"


def test_load_repo_configs_base_branch(monkeypatch):
    """base_branch is parsed per repo entry and defaults to None (repos whose
    integration branch is not the default branch, e.g. the fleet's dev)."""
    monkeypatch.setenv(
        "AIFACTORY_INTAKE_REPOS",
        '[{"repo":"o/r","project_id":"p","base_branch":"dev"},'
        '{"repo":"o/s","project_id":"q"}]',
    )
    cfgs = ip.load_repo_configs()
    assert cfgs[0].base_branch == "dev"
    assert cfgs[1].base_branch is None


def test_route_low_medium_payload_carries_base_branch(monkeypatch):
    """The from-issue payload threads the repo's integration branch so the
    worktree AND the eventual auto-PR target it instead of main."""
    monkeypatch.setenv("AIFACTORY_URL", "https://aifactory.example")
    seen = {}

    def fake_post(url, payload, timeout=10.0, token=None):
        seen.update(url=url, payload=payload)

    monkeypatch.setattr(ip, "_post_json", fake_post)
    cfg = ip.RepoConfig(
        provider="github", repo="o/r", project_id="p", base_branch="dev"
    )
    issue = ip.IntakeIssue(number=7, labels=["factory:low"])
    ip._route_low_medium(cfg, issue, Tier.LOW)

    assert seen["url"] == "https://aifactory.example/api/tasks/from-issue"
    assert seen["payload"]["base_branch"] == "dev"
    assert seen["payload"]["issue_number"] == 7


def test_load_repo_configs_bad_json(monkeypatch):
    monkeypatch.setenv("AIFACTORY_INTAKE_REPOS", "not json")
    assert ip.load_repo_configs() == []


def test_load_repo_configs_empty(monkeypatch):
    monkeypatch.delenv("AIFACTORY_INTAKE_REPOS", raising=False)
    assert ip.load_repo_configs() == []


# --- #868: poller_loop liveness (heartbeat) + wedge-safety (per-poll timeout) ---


@pytest.mark.asyncio
async def test_idle_poll_logs_heartbeat(monkeypatch, caplog):
    """A healthy poll that routes nothing (all skipped-queued) must still emit an
    idle heartbeat — otherwise 'started but never polls' is invisible (#868)."""
    stop = asyncio.Event()

    def fake_poll_once(repos, deps, **_kw):
        stop.set()  # end the loop after this one tick
        return {"routed": 0, "failed": 0, "skipped-queued": 3}

    monkeypatch.setattr(ip, "poll_once", fake_poll_once)
    with caplog.at_level(logging.INFO):
        # interval=300 -> heartbeat_every == 1, so tick 1 heartbeats
        await ip.poller_loop(interval=300, stop=stop, deps=object(), repos=[object()])

    assert any("heartbeat" in r.getMessage() for r in caplog.records), (
        "an idle poll must log a heartbeat so the poller's liveness is visible"
    )


@pytest.mark.asyncio
async def test_hung_poll_is_abandoned_not_wedged(monkeypatch, caplog):
    """A poll that blocks past the timeout is abandoned and the loop continues —
    a hung provider/network call can no longer wedge intake forever (#868)."""
    stop = asyncio.Event()
    calls = {"n": 0}

    def maybe_hang(repos, deps, **_kw):
        calls["n"] += 1
        if calls["n"] == 1:
            time.sleep(0.5)  # first tick blocks past poll_timeout -> abandoned
        else:
            stop.set()  # a later tick still runs -> loop was NOT wedged
        return {"routed": 0, "failed": 0}

    monkeypatch.setattr(ip, "poll_once", maybe_hang)
    with caplog.at_level(logging.WARNING):
        await ip.poller_loop(
            interval=0.05, stop=stop, deps=object(), repos=[object()], poll_timeout=0.1
        )

    assert any("abandoned this tick" in r.getMessage() for r in caplog.records), (
        "a hung poll must log the timeout warning"
    )
    assert calls["n"] >= 2, "the loop must keep ticking after abandoning a hung poll"


# --- #861: intake creates its own missing factory:* label, then applies it ---


def test_apply_label_creates_missing_label_then_retries(monkeypatch):
    """A repo not yet seeded with factory:queued must not leave routed issues
    stuck at factory:low — the label is created on demand and re-applied."""
    events = []

    class FakeProvider:
        def __init__(self):
            self.applies = 0

        async def apply_labels(self, number, labels):
            self.applies += 1
            if self.applies == 1:  # gh: label doesn't exist yet
                raise RuntimeError("'factory:queued' not found")
            events.append(("apply", number, tuple(labels)))

        async def create_label(self, label):
            events.append(("create", label.name, label.color))

    monkeypatch.setattr(ip, "_provider_for", lambda cfg: FakeProvider())
    ip._apply_label(object(), 42, "factory:queued")

    assert ("create", "factory:queued", "0e8a16") in events, (
        "missing label must be created"
    )
    assert ("apply", 42, ("factory:queued",)) in events, "then applied on retry"


def test_apply_label_does_not_create_when_present(monkeypatch):
    """The common path (label already exists) applies once, never creates."""
    events = []

    class FakeProvider:
        async def apply_labels(self, number, labels):
            events.append("apply")

        async def create_label(self, label):
            events.append("create")

    monkeypatch.setattr(ip, "_provider_for", lambda cfg: FakeProvider())
    ip._apply_label(object(), 1, "factory:queued")

    assert events == ["apply"], "no label creation when the apply succeeds"


# --- #874: hard tier routes to PFactory when configured; refuses loudly if not ---


def _hard_args():
    """(cfg, issue, tier) for a factory:hard issue, as poll_once would pass them."""
    cfg = ip.RepoConfig(
        provider="github",
        repo="olafkfreund/AIFactory",
        project_id="aifactory",
        change_mode="existing",
    )
    issue = ip.IntakeIssue(
        number=874,
        labels=["factory:hard"],
        title="Refund flow",
        body="## Acceptance Criteria\n- A finance user can issue a refund\n",
    )
    return cfg, issue, Tier.HARD


def test_route_hard_refuses_loudly_and_actionably(monkeypatch):
    """With no PFACTORY_INGEST_URL a hard-tier issue must refuse with a
    maintainer-actionable message (which becomes the issue comment), not a silent
    drop — an unconfigured deployment degrades honestly (#843)."""
    monkeypatch.delenv("PFACTORY_INGEST_URL", raising=False)
    monkeypatch.setattr(
        ip, "_post_json", lambda *a, **k: pytest.fail("must not POST when unconfigured")
    )

    with pytest.raises(ip.TerminalIntakeError) as exc:
        ip._route_hard(*_hard_args())

    msg = str(exc.value).lower()
    assert "manually" in msg and "hard" in msg, (
        f"refusal must tell a maintainer what to do; got: {exc.value}"
    )


def test_route_hard_posts_the_pfactory_ingest_contract(monkeypatch):
    """The payload IS the contract PFactory's /from-issue endpoint accepts —
    notably issue_number, the RFC-0001 correlation key it plans against."""
    monkeypatch.setenv(
        "PFACTORY_INGEST_URL", "https://pfactory.example/api/plan/sessions/from-issue/"
    )
    monkeypatch.setenv("PFACTORY_TOKEN", "pf-tok")
    seen = {}

    def fake_post(url, payload, timeout=10.0, token=None):
        seen.update(url=url, payload=payload, token=token)

    monkeypatch.setattr(ip, "_post_json", fake_post)
    ip._route_hard(*_hard_args())

    # Trailing slash stripped, so the configured URL is used verbatim.
    assert seen["url"] == "https://pfactory.example/api/plan/sessions/from-issue"
    assert seen["payload"] == {
        "project_id": "aifactory",
        "base_branch": None,
        "repo": "olafkfreund/AIFactory",
        "provider": "github",
        "issue_number": 874,
        "title": "Refund flow",
        "body": "## Acceptance Criteria\n- A finance user can issue a refund\n",
        "labels": ["factory:hard"],
        "autonomy_tier": "hard",
        "change_mode": "existing",
    }
    # A sibling's API: authenticated, and never with AIFactory's own token.
    assert seen["token"] == "pf-tok"


def test_route_hard_authenticates_to_a_sibling_not_with_our_own_token(monkeypatch):
    """PFactory is a sibling service, so AIFACTORY_TOKEN cannot authenticate to
    it (#847's reasoning); prefer PFACTORY_TOKEN, else the shared APP_API_TOKEN."""
    monkeypatch.delenv("PFACTORY_TOKEN", raising=False)
    monkeypatch.delenv("APP_API_TOKEN", raising=False)
    monkeypatch.setenv("AIFACTORY_TOKEN", "aif-tok-must-not-be-used")
    assert ip._pfactory_token() is None

    monkeypatch.setenv("APP_API_TOKEN", "app-tok")
    assert ip._pfactory_token() == "app-tok", "falls back to the shared token"

    monkeypatch.setenv("PFACTORY_TOKEN", "pf-tok")
    assert ip._pfactory_token() == "pf-tok", "explicit PFACTORY_TOKEN wins"


def test_route_hard_4xx_surfaces_pfactorys_reason(monkeypatch):
    """A rejected issue must comment back WHY (e.g. no acceptance criteria), not
    a bare "HTTP 400" the human who filed it cannot act on."""
    import urllib.error

    monkeypatch.setenv("PFACTORY_INGEST_URL", "https://pfactory.example/ingest")

    def boom(req, timeout=None):
        raise urllib.error.HTTPError(
            "https://pfactory.example/ingest",
            400,
            "Bad Request",
            {},
            io.BytesIO(b'{"detail":"no acceptance criteria found"}'),
        )

    monkeypatch.setattr("urllib.request.urlopen", boom)

    with pytest.raises(ip.TerminalIntakeError) as exc:
        ip._route_hard(*_hard_args())

    assert "no acceptance criteria found" in str(exc.value)
    assert "400" in str(exc.value)


def test_post_json_5xx_stays_transient(monkeypatch):
    """A 5xx is the server's problem and may fix itself — must NOT go terminal
    (which would comment + give up on the issue)."""
    import urllib.error

    def boom(req, timeout=None):
        raise urllib.error.HTTPError(
            "https://x.example/i", 503, "Service Unavailable", {}, io.BytesIO(b"nope")
        )

    monkeypatch.setattr("urllib.request.urlopen", boom)

    with pytest.raises(RuntimeError) as exc:
        ip._post_json("https://x.example/i", {"a": 1})
    assert not isinstance(exc.value, ip.TerminalIntakeError)


def test_http_detail_never_masks_the_status():
    """An unreadable/empty body must degrade to "" rather than raise — the
    status code is the load-bearing part."""

    class _Unreadable:
        def read(self):
            raise OSError("connection reset")

    assert ip._http_detail(_Unreadable()) == ""

    class _Empty:
        def read(self):
            return b"   "

    assert ip._http_detail(_Empty()) == ""

    class _Plain:
        def read(self):
            return b"upstream exploded"

    assert ip._http_detail(_Plain()) == ": upstream exploded"


# --- #847: the API token never falls back to a GitHub PAT (guaranteed 401) ---


def test_api_token_ignores_github_pat(monkeypatch):
    """_post_json calls our OWN API; a GH PAT can only 401 there, so GH_TOKEN
    must not be used as a fallback (#847)."""
    monkeypatch.delenv("AIFACTORY_TOKEN", raising=False)
    monkeypatch.delenv("APP_API_TOKEN", raising=False)
    monkeypatch.setenv("GH_TOKEN", "ghp_should_be_ignored")
    assert ip._api_token() is None, "GH_TOKEN must not authenticate the AIFactory API"

    monkeypatch.setenv("APP_API_TOKEN", "app-tok")
    assert ip._api_token() == "app-tok", "falls back to the API's own token"

    monkeypatch.setenv("AIFACTORY_TOKEN", "aif-tok")
    assert ip._api_token() == "aif-tok", "explicit AIFACTORY_TOKEN wins"


# --- #2390: a watched repository whose project is missing -------------------


@pytest.fixture(autouse=True)
def _clean_intake_state():
    ip._watch_state.reset(())
    yield
    ip._watch_state.reset(())


def _run_ticks(monkeypatch, ticks, repos):
    """Run one loop pass per entry of ``ticks``; each is what the pass found."""
    stop = asyncio.Event()
    left = list(ticks)
    counts = []

    def fake_poll_once(_repos, _deps, *, project_found):
        counts.append(ip.intake_health()["missing_projects"])
        project_found.update(left.pop(0))
        if not left:
            stop.set()
        return {}

    monkeypatch.setattr(ip, "poll_once", fake_poll_once)
    asyncio.run(ip.poller_loop(interval=0.01, stop=stop, deps=object(), repos=repos))
    return counts


def _project_logs(caplog):
    return [
        (r.levelname, bool(r.exc_info))
        for r in caplog.records
        if "intake project" in r.getMessage()
    ]


def test_missing_project_is_logged_on_change_only(monkeypatch, caplog):
    repos = [ip.RepoConfig("github", "o/r", "gone")]
    with caplog.at_level(logging.INFO):
        counts = _run_ticks(
            monkeypatch,
            # missing twice, an unrelated error, back, missing again
            [{0: False}, {0: False}, {}, {0: True}, {0: False}],
            repos,
        )
    assert counts == [0, 1, 1, 1, 0]
    assert ip.intake_health()["missing_projects"] == 1
    assert _project_logs(caplog) == [
        ("WARNING", False),
        ("INFO", False),
        ("WARNING", False),
    ]


def test_logged_names_stay_on_one_line(monkeypatch, caplog):
    repos = [ip.RepoConfig("github", "o/r\nforged", "id\nforged")]
    with caplog.at_level(logging.INFO):
        _run_ticks(monkeypatch, [{0: False}, {0: True}], repos)
    logged = [r.getMessage() for r in caplog.records if "forged" in r.getMessage()]
    assert len(logged) == 2
    assert not any("\n" in line for line in logged)


def test_same_path_on_two_providers_counts_twice(monkeypatch):
    repos = [ip.RepoConfig(p, "o/r", "gone") for p in ("github", "gitlab")]
    _run_ticks(monkeypatch, [{0: False, 1: False}], repos)
    assert ip.intake_health()["missing_projects"] == 2
    assert ip.intake_health()["watched"] == 2


def test_an_abandoned_pass_cannot_overwrite_a_newer_one(monkeypatch, caplog):
    stop = asyncio.Event()
    release = threading.Event()
    late_done = threading.Event()
    calls = []

    def fake_poll_once(_repos, _deps, *, project_found):
        calls.append(1)
        if len(calls) == 1:
            release.wait(5)
            project_found[0] = False  # the old observation arrives last
            late_done.set()
        elif len(calls) == 2:
            project_found[0] = True
        else:
            release.set()
            assert late_done.wait(5)
            stop.set()
        return {}

    monkeypatch.setattr(ip, "poll_once", fake_poll_once)
    with caplog.at_level(logging.INFO):
        asyncio.run(
            ip.poller_loop(
                interval=0.01,
                stop=stop,
                deps=object(),
                repos=[ip.RepoConfig("github", "o/r", "p")],
                poll_timeout=0.2,
            )
        )
    assert ip.intake_health()["missing_projects"] == 0
    assert _project_logs(caplog) == []


def test_fetch_tells_a_missing_project_from_other_errors(monkeypatch):
    cfg = ip.RepoConfig("github", "o/r", "gone")
    monkeypatch.setattr("server.project_registry.load_projects", dict)
    with pytest.raises(ip.ProjectMissingError, match="Project gone not found"):
        ip._fetch_issues(cfg)

    def down():
        raise ValueError("registry unreadable")

    monkeypatch.setattr("server.project_registry.load_projects", down)
    with pytest.raises(ValueError, match="unreadable") as err:
        ip._fetch_issues(cfg)
    assert not isinstance(err.value, ip.ProjectMissingError)


def test_public_health_shows_counts_only(monkeypatch):
    from fastapi.testclient import TestClient
    from server.main import create_app

    monkeypatch.setenv("AIFACTORY_INTAKE_POLLER", "1")
    repos = [
        ip.RepoConfig("github", "secret-org/secret-repo", "secret-id"),
        ip.RepoConfig("github", "o/r", "p"),
    ]
    _run_ticks(monkeypatch, [{0: False, 1: True}], repos)
    resp = TestClient(create_app()).get("/api/health")  # no credentials

    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "healthy"
    assert {"version", "provider_auth"} <= body.keys()
    assert body["intake"] == {"enabled": True, "watched": 2, "missing_projects": 1}
    assert "secret" not in resp.text


@pytest.mark.parametrize(("watched", "warns"), [("p1", True), ("other", False)])
def test_removing_a_watched_project_warns(monkeypatch, caplog, watched, warns):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from server.routes import projects

    # Never re-read after the archive: an unreadable setting must not fail it.
    monkeypatch.setattr(ip, "load_repo_configs", None)
    ip._watch_state.reset([ip.RepoConfig("github", "o/r", watched)])
    monkeypatch.setattr(
        "server.services.agent_service.get_agent_service",
        lambda: SimpleNamespace(
            get_running_task_ids=list, admitted_task_ids=AsyncMock(return_value=set())
        ),
    )
    monkeypatch.setattr(projects, "_project_scope", lambda _access: None)
    archive = AsyncMock()
    monkeypatch.setattr(projects, "aarchive_project", archive)

    asyncio.run(projects.remove_project("p1", _access=None))

    archive.assert_awaited_once()
    logged = [r for r in caplog.records if "still watched" in r.getMessage()]
    assert len(logged) == int(warns)


# --- #2174: repo discovery by .factory.yml ---


def _yml(project="p"):
    return f"version: 1\nproject: {project}\nbase_branch: dev\nchange_mode: migration\n"


VALID_YML = _yml()
PRIMARY = {"repositories": [{"primary": True, "status": "ok"}]}
SHA = "a" * 40


@pytest.fixture(autouse=True)
def _fresh_discovery_state(monkeypatch):
    """Discovery keeps module-level state; no test may see another's."""
    monkeypatch.setattr(ip, "_discovery_warned", {})
    monkeypatch.setattr(ip, "_last_found", [])
    monkeypatch.setattr(ip, "_refresh_requested", threading.Event(), raising=False)


@pytest.fixture
def accept_all(monkeypatch):
    monkeypatch.setattr(ip, "_accepts", lambda cfg: True)


def _projects(**identities):
    return {pid: {"repo_identity": i} | PRIMARY for pid, i in identities.items()}


def _discovery_warnings(caplog):
    return [r.getMessage() for r in caplog.records if "intake discovery" in r.message]


def test_discover_valid_file_onboards_the_project():
    found = ip.discover_repo_configs(_projects(p="github.com/o/r"), lambda c: VALID_YML)
    assert found == [
        ip.RepoConfig(
            provider="github",
            repo="o/r",
            project_id="p",
            change_mode="migration",
            base_branch="dev",
        )
    ]


def test_discover_invalid_file_is_skipped_with_one_warning(caplog):
    projects = _projects(p="github.com/o/r")
    with caplog.at_level(logging.WARNING):
        assert (
            ip.discover_repo_configs(projects, lambda c: "version: 2\nproject: p\n")
            == []
        )
        assert (
            ip.discover_repo_configs(projects, lambda c: "version: 2\nproject: p\n")
            == []
        )
    warnings = _discovery_warnings(caplog)
    assert len(warnings) == 1
    assert "not onboarded" in warnings[0] and "o/r" in warnings[0]

    # A different message is a new fact and is logged again.
    with caplog.at_level(logging.WARNING):
        ip.discover_repo_configs(
            projects, lambda c: "version: 1\nproject: p\nnope: 1\n"
        )
    assert len(_discovery_warnings(caplog)) == 2


def test_discover_missing_file_drops_the_repo(caplog):
    previous = [ip.RepoConfig(provider="github", repo="o/r", project_id="p")]
    with caplog.at_level(logging.WARNING):
        found = ip.discover_repo_configs(
            _projects(p="github.com/o/r"), lambda c: None, previous
        )
    assert found == []
    assert _discovery_warnings(caplog) == []  # the usual case is silent


def test_discover_recursive_yaml_items_drop_the_repo(caplog):
    previous = [ip.RepoConfig(provider="github", repo="o/r", project_id="p")]
    text = "version: 1\nproject: p\napprovers: [&a [*a], &b [*b]]\n"
    found = ip.discover_repo_configs(
        _projects(p="github.com/o/r"), lambda c: text, previous
    )
    assert found == []
    assert "not onboarded" in _discovery_warnings(caplog)[0]


@pytest.mark.parametrize("spelled", ["o/r", "O/R", "github:O/R"])
def test_discover_read_error_keeps_the_previous_entry(spelled, caplog):
    def boom(cfg):
        raise RuntimeError("https://api.example/?token=hunter2")

    previous = [
        ip.RepoConfig(
            provider="github", repo=spelled, project_id="p", base_branch="dev"
        ),
        ip.RepoConfig(provider="github", repo="o/r", project_id="other"),
    ]
    with caplog.at_level(logging.WARNING):
        found = ip.discover_repo_configs(_projects(p="github.com/o/r"), boom, previous)
    assert found == [previous[0]]
    assert "hunter2" not in caplog.text  # the type name only, never str(exc)
    assert "RuntimeError" in caplog.text

    assert ip.discover_repo_configs(_projects(p="github.com/o/r"), boom) == []


def test_discover_one_bad_repo_never_stops_the_pass():
    def read(cfg):
        if cfg.project_id == "a":
            raise RuntimeError("network")
        if cfg.project_id == "b":
            raise FactoryYmlError("must be a regular file of at most 64 KiB")
        return _yml("c")

    projects = _projects(a="github.com/o/a", b="github.com/o/b", c="github.com/o/c")
    assert [c.project_id for c in ip.discover_repo_configs(projects, read)] == ["c"]


def test_discover_skips_projects_without_a_github_identity():
    def read(cfg):
        pytest.fail("the reader must not be called")

    projects = {
        "a": {"repo_identity": "gitlab.com/g/p"},
        "b": {"repo_identity": "github.com/"},
        "c": {"repo_identity": None},
        "d": {},
        "e": {"repo_identity": "ghe.example/github.com/o/r"},
    }
    projects = {pid: project | PRIMARY for pid, project in projects.items()}
    assert ip.discover_repo_configs(projects, read) == []


def test_discover_only_the_named_project_is_onboarded(caplog):
    projects = _projects(z="github.com/o/r", a="github.com/o/r")
    reads = []

    def read(cfg):
        reads.append(cfg.project_id)
        return _yml("z")

    found = ip.discover_repo_configs(projects, read)
    assert [(c.project_id, c.base_branch) for c in found] == [("z", "dev")]
    assert reads == ["a"]  # one decision per repository
    assert _discovery_warnings(caplog) == []


def test_discover_a_file_naming_an_unbound_project_onboards_nothing(caplog):
    projects = _projects(a="github.com/o/r", b="github.com/o/other")
    previous = [ip.RepoConfig(provider="github", repo="o/r", project_id="a")]

    def read(cfg):
        return _yml("b") if cfg.repo == "o/r" else None

    for _ in range(2):
        assert ip.discover_repo_configs(projects, read, previous) == []
    (warning,) = _discovery_warnings(caplog)
    assert "names a project that cannot take this repository" in warning


def test_discover_mixed_results_leave_one_owner(caplog):
    projects = _projects(a="github.com/o/r", z="github.com/o/r")
    previous = [ip.RepoConfig(provider="github", repo="o/r", project_id="a")]

    def only_z(cfg):
        if cfg.project_id == "a":
            raise error
        return _yml("z")

    error = RuntimeError("network")
    for _ in range(2):
        found = ip.discover_repo_configs(projects, only_z, previous)
        assert [c.project_id for c in found] == ["z"]
    assert len(_discovery_warnings(caplog)) == 1
    error = ip.RepoNotReadableError("404")
    assert ip.discover_repo_configs(projects, only_z, previous) == found

    def boom(cfg):
        raise RuntimeError("network")

    assert ip.discover_repo_configs(projects, boom, previous) == previous


@pytest.mark.parametrize(
    "rows", [None, [], [{"primary": True, "status": "conflict"}], [{"primary": False}]]
)
def test_discover_needs_a_primary_row(rows):
    def read(cfg):
        pytest.fail("the reader must not be called")

    projects = {"p": {"repo_identity": "github.com/o/r", "repositories": rows}}
    assert ip.discover_repo_configs(projects, read) == []


def test_accepts_rejects_a_repo_that_is_not_the_projects_own(
    monkeypatch, tmp_path, caplog
):
    project = {"path": str(tmp_path), "settings": {"gitRepo": "o/other"}}
    projects = {"p": project | _projects(p="github.com/o/r")["p"]}
    monkeypatch.setattr(project_registry, "load_projects", lambda: projects)
    cfg = ip.RepoConfig(provider="github", repo="o/r", project_id="p")
    assert ip._accepts(cfg) is False
    assert (
        ip.discover_repo_configs(projects, lambda c: VALID_YML, accepts=ip._accepts)
        == []
    )
    assert "not onboarded" in _discovery_warnings(caplog)[0]

    project["settings"]["gitRepo"] = "o/r"
    assert ip._accepts(cfg) is True
    gone = ip.RepoConfig(provider="github", repo="o/r", project_id="gone")
    assert ip._accepts(gone) is False


def test_discover_a_failed_check_counts_as_a_failed_read():
    def broken(cfg):
        raise OSError("git")

    previous = [ip.RepoConfig(provider="github", repo="o/r", project_id="p")]
    found = ip.discover_repo_configs(
        _projects(p="github.com/o/r"), lambda c: VALID_YML, previous, broken
    )
    assert found == previous


@pytest.mark.parametrize("error", ["connection reset", "gh api failed: HTTP 404"])
def test_read_error_is_warned_once(monkeypatch, caplog, error):
    monkeypatch.setattr(
        ip, "_provider_for", lambda cfg: _FakeGitHub(RuntimeError(error))
    )
    for _ in range(2):
        found = ip.discover_repo_configs(
            _projects(p="github.com/o/r"), ip._read_factory_yml
        )
        assert found == []
    assert len(_discovery_warnings(caplog)) == 1


def test_a_gh_read_error_is_warned_once(monkeypatch, caplog, tmp_path):
    """The gh client logs each failed command itself; discovery owns that log."""
    gh = tmp_path / "gh"
    gh.write_text("#!/bin/sh\necho 'gh: Not Found (HTTP 404)' >&2\nexit 1\n")
    gh.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    projects = _projects(p="github.com/o/r")
    projects["p"] |= {"path": str(tmp_path), "settings": {}}
    monkeypatch.setattr(project_registry, "load_projects", lambda: projects)

    for _ in range(2):
        assert ip.discover_repo_configs(projects, ip._read_factory_yml) == []
    warnings = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert len(warnings) == 1
    assert "repository not found or not readable" in warnings[0]

    caplog.clear()
    with pytest.raises(Exception, match="HTTP 404"):  # any other gh call still logs
        asyncio.run(ip._provider_for(CFG).api_get("/repos/o/r"))
    assert "gh api failed" in caplog.text


def test_merge_repo_configs():
    env_only = ip.RepoConfig(provider="gitlab", repo="g/p", project_id="envp")
    env_both = ip.RepoConfig(provider="github", repo="O/R", project_id="old")
    found = ip.RepoConfig(
        provider="github", repo="o/r", project_id="new", base_branch="dev"
    )
    merged = ip.merge_repo_configs([found], [env_both, env_only])
    # Discovery's binding wins; the env spelling (the claims' key) is kept.
    assert merged == [
        ip.RepoConfig(
            provider="github", repo="O/R", project_id="new", base_branch="dev"
        ),
        env_only,
    ]

    with_claim = ip.merge_repo_configs([found], [], spelling=lambda r: "github:O/R")
    assert [c.repo for c in with_claim] == ["github:O/R"]
    assert [c.repo for c in ip.merge_repo_configs([found], [])] == ["o/r"]


@pytest.mark.parametrize(
    "spelled", ["https://github.com/O/R", "https://github.com/O/R.git", "github: O/R"]
)
def test_merge_knows_every_spelling_of_a_repo(spelled):
    """An entry for another project must not stay beside the one the file names."""
    env = ip.RepoConfig(provider="github", repo=spelled, project_id="old")
    merged = ip.merge_repo_configs([CFG], [env])
    assert [(c.repo, c.project_id) for c in merged] == [(spelled, "p")]


def test_merge_preserves_all_undiscovered_env_bindings_in_order():
    first = ip.RepoConfig(provider="github", repo="O/R", project_id="first")
    middle = ip.RepoConfig(provider="github", repo="o/other", project_id="middle")
    last = ip.RepoConfig(provider="github", repo="github: o/r", project_id="last")
    env = [first, middle, last]
    assert ip.merge_repo_configs([], env) == env


class _FakeGitHub:
    """A provider with the gh-CLI ``api_get``; records how it was called."""

    repo = "o/r"

    def __init__(self, listing, blob=None):
        self.listing, self.blob, self.calls = listing, blob, []

    async def api_get(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        answer = self.listing if len(self.calls) == 1 else self.blob
        if isinstance(answer, Exception):
            raise answer
        return answer


def _entry(**over):
    return {"name": ".factory.yml", "type": "file", "size": 40, "sha": SHA} | over


def _blob(text=VALID_YML):
    return {"encoding": "base64", "content": base64.b64encode(text.encode()).decode()}


CFG = ip.RepoConfig(provider="github", repo="o/r", project_id="p")


def test_read_factory_yml_never_passes_a_ref(monkeypatch):
    """The file is trusted from the default branch only: two GETs, no ref."""
    provider = _FakeGitHub([{"name": "README.md", "type": "file"}, _entry()], _blob())
    monkeypatch.setattr(ip, "_provider_for", lambda cfg: provider)

    assert ip._read_factory_yml(CFG) == VALID_YML
    assert provider.calls == [
        (("/repos/o/r/contents",), {}),
        ((f"/repos/o/r/git/blobs/{SHA}",), {}),
    ]
    assert "ref" not in repr(provider.calls)


def test_read_factory_yml_without_the_entry_is_none(monkeypatch):
    provider = _FakeGitHub([{"name": "README.md", "type": "file"}])
    monkeypatch.setattr(ip, "_provider_for", lambda cfg: provider)
    assert ip._read_factory_yml(CFG) is None
    assert len(provider.calls) == 1


@pytest.mark.parametrize(
    "over",
    [
        {"type": "symlink"},
        {"type": "dir"},
        {"type": "submodule"},
        {"size": 64 * 1024 + 1},
        {"size": True},
        {"sha": "../x"},
        {"sha": None},
    ],
)
def test_read_factory_yml_rejects_what_is_not_a_small_regular_file(monkeypatch, over):
    provider = _FakeGitHub([_entry(**over)], _blob())
    monkeypatch.setattr(ip, "_provider_for", lambda cfg: provider)
    with pytest.raises(FactoryYmlError):
        ip._read_factory_yml(CFG)
    assert len(provider.calls) == 1  # the blob is never fetched


def test_read_factory_yml_rejects_a_blob_it_cannot_decode(monkeypatch):
    for blob in (
        {"encoding": "utf-8", "content": "version: 1"},
        {"encoding": "base64", "content": base64.b64encode(b"\xff\xfe").decode()},
        RuntimeError("gh api failed: HTTP 404: Not Found"),  # a submodule entry
    ):
        monkeypatch.setattr(
            ip, "_provider_for", lambda cfg, b=blob: _FakeGitHub([_entry()], b)
        )
        with pytest.raises(FactoryYmlError):
            ip._read_factory_yml(CFG)


def test_read_factory_yml_listing_404_is_not_onboarded(monkeypatch):
    class _HttpError(Exception):
        response = type("R", (), {"status_code": 404})()

    for exc in (_HttpError("boom"), RuntimeError("gh api failed: HTTP 404: Not Found")):
        monkeypatch.setattr(ip, "_provider_for", lambda cfg, e=exc: _FakeGitHub(e))
        with pytest.raises(ip.RepoNotReadableError):
            ip._read_factory_yml(CFG)


def test_read_factory_yml_other_listing_error_propagates(monkeypatch):
    class RateLimitExceeded(Exception):
        pass

    monkeypatch.setattr(
        ip, "_provider_for", lambda cfg: _FakeGitHub(RateLimitExceeded("HTTP 403"))
    )
    with pytest.raises(RateLimitExceeded):
        ip._read_factory_yml(CFG)


def test_api_getter_uses_the_http_providers_own_client(monkeypatch):
    """Pins the private ``_client()`` access until the hub offers ``api_get``."""
    import httpx
    from runners.github.providers.http_github_provider import HttpGitHubProvider

    seen = []

    def handler(request):
        seen.append((request.url.path, request.headers["Authorization"]))
        if request.url.path == "/repos/o/r/contents":
            return httpx.Response(200, json=[_entry()])
        if request.url.path == f"/repos/o/r/git/blobs/{SHA}":
            return httpx.Response(200, json=_blob())
        return httpx.Response(404, json={"message": "Not Found"})

    provider = HttpGitHubProvider(
        _repo="o/r", _token="t", _transport=httpx.MockTransport(handler)
    )
    monkeypatch.setattr(ip, "_provider_for", lambda cfg: provider)

    assert ip._read_factory_yml(CFG) == VALID_YML
    assert seen == [
        ("/repos/o/r/contents", "Bearer t"),
        (f"/repos/o/r/git/blobs/{SHA}", "Bearer t"),
    ]

    with pytest.raises(httpx.HTTPStatusError) as exc:
        asyncio.run(ip._api_getter(provider)("/repos/o/r/nope"))
    assert ip._is_not_found(exc.value)

    with pytest.raises(NotImplementedError):
        ip._api_getter(object())


@pytest.mark.usefixtures("accept_all")
def test_resolve_admits_one_pass_per_process(monkeypatch):
    entered, release = threading.Event(), threading.Event()

    def blocked(cfg):
        entered.set()
        release.wait(5)
        raise RuntimeError("read failed")

    monkeypatch.setattr(
        project_registry, "load_projects", lambda: _projects(p="github.com/o/r")
    )
    monkeypatch.setattr(ip, "_read_factory_yml", blocked)
    monkeypatch.setattr(processed_store, "repo_spelling", lambda repo: None)

    first = threading.Thread(target=ip.resolve_repo_configs, args=([],))
    first.start()
    try:
        assert entered.wait(5)
        with pytest.raises(RuntimeError, match="already running"):
            ip.resolve_repo_configs([])
    finally:
        release.set()
        first.join(5)
    assert ip.resolve_repo_configs([]) == []  # the lock was released

    # ... and it is released after a pass that raised, too.
    monkeypatch.setattr(project_registry, "load_projects", lambda: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        ip.resolve_repo_configs([])
    monkeypatch.setattr(project_registry, "load_projects", dict)
    assert ip.resolve_repo_configs([]) == []


@pytest.mark.usefixtures("accept_all")
def test_resolve_does_not_hide_a_store_error(monkeypatch):
    """An unreadable claim store must fail the pass, not respell the repo."""

    def broken(repo):
        raise sqlite3.OperationalError("unable to open database file")

    monkeypatch.setattr(
        project_registry, "load_projects", lambda: _projects(p="github.com/o/r")
    )
    monkeypatch.setattr(ip, "_read_factory_yml", lambda cfg: VALID_YML)
    monkeypatch.setattr(processed_store, "repo_spelling", broken)
    with pytest.raises(sqlite3.OperationalError):
        ip.resolve_repo_configs([])


@pytest.mark.usefixtures("accept_all")
def test_resolve_keeps_claims_after_the_env_variable_is_removed(monkeypatch, tmp_path):
    """Cutover: with AIFACTORY_INTAKE_REPOS gone, the claims are still found."""
    monkeypatch.setenv("AIFACTORY_INTAKE_DB", str(tmp_path / "claims.db"))
    assert processed_store.mark_processed("O/R", 7) is True
    monkeypatch.setattr(
        project_registry, "load_projects", lambda: _projects(p="github.com/o/r")
    )
    monkeypatch.setattr(ip, "_read_factory_yml", lambda cfg: VALID_YML)

    (cfg,) = ip.resolve_repo_configs([])
    assert cfg.repo == "O/R"
    assert processed_store.claimed_at(cfg.repo, 7) is not None
    assert processed_store.mark_processed(cfg.repo, 7) is False  # not routed twice


@pytest.mark.usefixtures("accept_all")
def test_resolve_keeps_only_what_a_file_onboarded(monkeypatch):
    """A failed read keeps the file's entry, and never collapses env entries."""
    env = [
        ip.RepoConfig(provider="github", repo="O/R", project_id="one"),
        ip.RepoConfig(provider="github", repo="o/r", project_id="p"),
    ]
    monkeypatch.setattr(
        project_registry, "load_projects", lambda: _projects(p="github.com/o/r")
    )
    monkeypatch.setattr(processed_store, "repo_spelling", lambda repo: None)

    def boom(cfg):
        raise RuntimeError("network")

    monkeypatch.setattr(ip, "_read_factory_yml", boom)
    for _ in range(2):
        assert ip.resolve_repo_configs(env) == env

    monkeypatch.setattr(ip, "_read_factory_yml", lambda cfg: VALID_YML)
    onboarded = ip.resolve_repo_configs(env)
    assert [(c.project_id, c.base_branch) for c in onboarded] == [("p", "dev")]
    monkeypatch.setattr(ip, "_read_factory_yml", boom)
    assert ip.resolve_repo_configs(env) == onboarded


# --- #2174 step 4: background discovery in poller_loop ---


def _loop_env(monkeypatch, *, until, seen=None):
    """Run-ready loop fixtures: no env repos, a poll_once that stops at `until`."""
    monkeypatch.delenv("AIFACTORY_INTAKE_REPOS", raising=False)
    stop, polls = asyncio.Event(), []

    def fake_poll_once(repos, deps, **_kw):
        polls.append(list(repos))
        if until(polls):
            stop.set()
        return {"routed": 0, "failed": 0}

    monkeypatch.setattr(ip, "poll_once", fake_poll_once)
    return stop, polls


def _run_loop(stop):
    return ip.poller_loop(interval=0.01, stop=stop, deps=object())


@pytest.mark.asyncio
@pytest.mark.usefixtures("accept_all")
async def test_loop_discovers_through_the_real_resolver(monkeypatch):
    stop, polls = _loop_env(monkeypatch, until=any)
    monkeypatch.setattr(
        project_registry, "load_projects", lambda: _projects(p="github.com/o/r")
    )
    fake = _FakeGitHub([_entry()], _blob())
    monkeypatch.setattr(ip, "_provider_for", lambda cfg: fake)
    monkeypatch.setattr(processed_store, "repo_spelling", lambda repo: None)
    await asyncio.wait_for(_run_loop(stop), 10)
    cfg = next(p for p in polls if p)[0]
    assert (cfg.provider, cfg.repo, cfg.change_mode, cfg.base_branch) == (
        "github",
        "o/r",
        "migration",
        "dev",
    )


@pytest.mark.asyncio
@pytest.mark.usefixtures("accept_all")
async def test_loop_onboards_a_repo_added_later(monkeypatch):
    stop, polls = _loop_env(monkeypatch, until=any)
    monkeypatch.setattr(ip, "_DISCOVERY_TTL_S", 0)
    calls = {"n": 0}

    def projects():
        calls["n"] += 1
        return {} if calls["n"] == 1 else _projects(p="github.com/o/r")

    monkeypatch.setattr(project_registry, "load_projects", projects)
    monkeypatch.setattr(ip, "_read_factory_yml", lambda cfg: VALID_YML)
    monkeypatch.setattr(processed_store, "repo_spelling", lambda repo: None)
    await asyncio.wait_for(_run_loop(stop), 10)
    assert polls[0] == [] and polls[-1][0].repo == "o/r"


@pytest.mark.asyncio
async def test_loop_request_refresh_starts_another_pass(monkeypatch):
    stop, polls = _loop_env(monkeypatch, until=lambda p: len(p) >= 6)
    runs = []
    monkeypatch.setattr(ip, "resolve_repo_configs", lambda env: runs.append(1) or [])
    task = asyncio.create_task(_run_loop(stop))
    while not runs:
        await asyncio.sleep(0.005)
    ip.request_refresh()
    await asyncio.wait_for(task, 10)
    assert len(runs) == 2 and not ip._refresh_requested.is_set()


@pytest.mark.asyncio
async def test_loop_runs_one_pass_at_a_time_and_keeps_polling(monkeypatch):
    stop, polls = _loop_env(monkeypatch, until=lambda p: len(p) >= 5)
    monkeypatch.setattr(ip, "_DISCOVERY_TTL_S", 0)
    gate, runs = threading.Event(), []

    def blocked(env):
        runs.append(1)
        gate.wait(10)
        return []

    monkeypatch.setattr(ip, "resolve_repo_configs", blocked)
    try:
        task = asyncio.create_task(_run_loop(stop))
        while len(polls) < 5:
            ip.request_refresh()
            await asyncio.sleep(0.005)
        await asyncio.wait_for(task, 10)
    finally:
        gate.set()
    assert len(runs) == 1 and len(polls) >= 5


@pytest.mark.asyncio
async def test_loop_keeps_the_previous_list_when_a_pass_fails(monkeypatch):
    stop, polls = _loop_env(monkeypatch, until=lambda p: len(p) >= 4)
    monkeypatch.setattr(ip, "_DISCOVERY_TTL_S", 0)
    keep = ip.RepoConfig(provider="github", repo="env/r", project_id="e")
    monkeypatch.setenv(
        "AIFACTORY_INTAKE_REPOS",
        '[{"provider":"github","repo":"env/r","project_id":"e"}]',
    )

    def boom(env):
        raise RuntimeError("down")

    monkeypatch.setattr(ip, "resolve_repo_configs", boom)
    await asyncio.wait_for(_run_loop(stop), 10)
    assert all(p == [keep] for p in polls)


@pytest.mark.asyncio
async def test_loop_polls_env_repos_from_the_first_tick_without_a_warning(
    monkeypatch, caplog
):
    stop, polls = _loop_env(monkeypatch, until=lambda p: len(p) >= 3)
    monkeypatch.setenv(
        "AIFACTORY_INTAKE_REPOS",
        '[{"provider":"github","repo":"env/r","project_id":"e"}]',
    )
    monkeypatch.setattr(ip, "_DISCOVERY_TTL_S", 0)
    monkeypatch.setattr(project_registry, "load_projects", dict)
    with caplog.at_level(logging.WARNING):
        await asyncio.wait_for(_run_loop(stop), 10)
    env = ip.RepoConfig(provider="github", repo="env/r", project_id="e")
    assert all(p == [env] for p in polls)
    assert [r for r in caplog.records if r.name == ip.logger.name] == []


@pytest.mark.asyncio
@pytest.mark.usefixtures("accept_all")
async def test_loop_watches_discovered_repos(monkeypatch):
    stop, _ = _loop_env(monkeypatch, until=any)
    monkeypatch.setattr(
        project_registry, "load_projects", lambda: _projects(p="github.com/o/r")
    )
    monkeypatch.setattr(ip, "_read_factory_yml", lambda cfg: VALID_YML)
    monkeypatch.setattr(processed_store, "repo_spelling", lambda repo: None)
    assert not ip.is_watched("p")
    await asyncio.wait_for(_run_loop(stop), 10)
    assert ip.is_watched("p")
    assert ip.intake_health()["watched"] == 1


@pytest.mark.asyncio
async def test_a_changed_list_keeps_the_missing_state(monkeypatch, caplog):
    monkeypatch.delenv("AIFACTORY_INTAKE_REPOS", raising=False)
    monkeypatch.setattr(ip, "_DISCOVERY_TTL_S", 0)
    gone = ip.RepoConfig(provider="github", repo="o/gone", project_id="gone")
    new = ip.RepoConfig(provider="github", repo="o/new", project_id="new")
    found, stop, after = [gone], asyncio.Event(), []
    monkeypatch.setattr(ip, "resolve_repo_configs", lambda env: list(found))

    def fake_poll_once(repos, deps, *, project_found):
        if ip.intake_health()["missing_projects"]:
            found[:] = [new, gone]  # the missing entry moves to another position
        if len(repos) == 2:
            after.append(ip.intake_health())
        if len(after) == 3:
            stop.set()
        project_found |= {i: cfg is not gone for i, cfg in enumerate(repos)}
        return {"routed": 0, "failed": 0}

    monkeypatch.setattr(ip, "poll_once", fake_poll_once)
    await asyncio.wait_for(_run_loop(stop), 10)
    assert [(h["watched"], h["missing_projects"]) for h in after] == [(2, 1)] * 3
    assert len(_project_logs(caplog)) == 1


@pytest.mark.asyncio
async def test_loop_with_injected_repos_never_discovers(monkeypatch):
    stop, polls = _loop_env(monkeypatch, until=lambda p: len(p) >= 2)

    def boom(*a):
        raise AssertionError("discovery must not run")

    monkeypatch.setattr(ip, "resolve_repo_configs", boom)
    sentinel = object()
    await ip.poller_loop(interval=0.01, stop=stop, deps=object(), repos=[sentinel])
    assert polls[0] == [sentinel]


@pytest.mark.asyncio
@pytest.mark.usefixtures("accept_all")
async def test_loop_restart_beside_a_blocked_pass(monkeypatch, caplog):
    gate, entered = threading.Event(), []

    def blocked(cfg):
        entered.append(1)
        gate.wait(10)
        return None

    monkeypatch.setattr(
        project_registry, "load_projects", lambda: _projects(p="github.com/o/r")
    )
    monkeypatch.setattr(ip, "_read_factory_yml", blocked)
    stop1, _ = _loop_env(monkeypatch, until=lambda p: False)
    try:
        t1 = asyncio.create_task(_run_loop(stop1))
        while not entered:
            await asyncio.sleep(0.005)
        t1.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t1
        stop2, polls2 = _loop_env(monkeypatch, until=lambda p: len(p) >= 2)
        with caplog.at_level(logging.WARNING):
            await asyncio.wait_for(_run_loop(stop2), 10)
    finally:
        gate.set()
    assert len(entered) == 1 and polls2
    assert sum("intake discovery failed" in r.getMessage() for r in caplog.records) == 1
