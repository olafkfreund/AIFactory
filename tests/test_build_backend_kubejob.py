"""RFC-0016 #671 — control/execution split (run.py as a k8s Job) tests.

Unit-level, no real cluster: the k8s client is a fake (``_FakeBatch``) and the
durable job-state store is the real one backed by a SQLite file DB (the same
pattern as ``test_agent_service_durable_admission.py``). These cover the four
properties the RFC calls out:

* the Job manifest is built correctly (nix-base image, run.py command, worktree
  + warm-store mounts, SA, no-retry);
* the backend selects subprocess vs kubejob by env;
* reconcile-by-poll marks terminal from a job-state row; and
* the reaper marks a vanished Job failed.
"""

from __future__ import annotations

import ast
import asyncio
import json
import logging
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

# Backend core (vendored job_dispatch) + web-server server packages on path.
_REPO = Path(__file__).resolve().parents[1]
for _p in (_REPO / "apps" / "web-server", _REPO / "apps" / "backend"):
    if str(_p) not in sys.path:
        sys.path.append(str(_p))

import phase_config  # noqa: E402
from core import mcp_credentials  # noqa: E402
from core.job_dispatch import DEFAULT_NIX_IMAGE  # noqa: E402
from server.database.models import Base  # noqa: E402
from server.services import build_backend as bb  # noqa: E402
from server.services.job_state_store import (  # noqa: E402
    JobStateStore,
    SpawnArgs,
)
from server.services.task_branch import record_branch  # noqa: E402


@pytest.fixture(autouse=True)
def _empty_project_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """No DB here: the project has no stored settings (#1795)."""

    async def _empty(*_args: Any, **_kwargs: Any) -> dict[str, str]:
        return {}

    monkeypatch.setattr("server.services.project_settings_store.get_settings", _empty)


_DATA_ROOT = "/home/nonroot/.aifactory"


# --------------------------------------------------------------------------- #
# Fakes
# --------------------------------------------------------------------------- #


class _ApiError(Exception):
    def __init__(self, status: int) -> None:
        super().__init__(f"api {status}")
        self.status = status


class _FakeBatch:
    """Minimal kubernetes_asyncio BatchV1Api stand-in."""

    def __init__(
        self,
        existing: set[str] | None = None,
        statuses: dict[str, tuple[int, int]] | None = None,
        owners: dict[str, str] | None = None,
    ) -> None:
        self.created: list[tuple[str, dict]] = []
        self.deleted: list[tuple[str, str]] = []
        # job_names that "exist" in the cluster (for read/reap).
        self._existing: set[str] = set(existing or ())
        # #857: job_name -> (succeeded, failed) counts, as the kubelet reports
        # them on .status. Absent -> a Job with no status (still running), which
        # is what a bare object() modelled before.
        self._statuses: dict[str, tuple[int, int]] = dict(statuses or {})
        self._owners = dict(owners or {})
        self.api_client = None

    async def create_namespaced_job(self, namespace: str, manifest: dict) -> None:
        self.created.append((namespace, manifest))
        self._existing.add(manifest["metadata"]["name"])

    async def read_namespaced_job(self, name: str, namespace: str) -> Any:
        if name in self._existing:
            succeeded, failed = self._statuses.get(name, (0, 0))
            return SimpleNamespace(
                metadata=SimpleNamespace(
                    annotations={"factory.io/job-id-full": self._owners.get(name)}
                ),
                status=SimpleNamespace(
                    succeeded=succeeded or None, failed=failed or None
                ),
            )
        raise _ApiError(404)

    async def delete_namespaced_job(
        self, name: str, namespace: str, **_kw: Any
    ) -> None:
        self.deleted.append((namespace, name))
        self._existing.discard(name)


_ENGINES: list = []


@pytest.fixture(autouse=True)
async def _dispose_engines():
    yield
    while _ENGINES:
        await _ENGINES.pop().dispose()


async def _make_store(db_path: Path) -> JobStateStore:
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    _ENGINES.append(engine)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    return JobStateStore(session_factory=factory)


def _spawn_args(spec_id: str) -> SpawnArgs:
    return SpawnArgs(project_path="/data/p", spec_id=spec_id)


# --------------------------------------------------------------------------- #
# 1. Manifest correctness
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("build_sa", "job_sa", "expected"),
    [
        (" build-sa ", None, "build-sa"),
        (" build-sa ", " job-sa ", "build-sa"),
        (None, None, "aifactory-sandbox"),
        ("   ", " job-sa ", "aifactory-sandbox"),
    ],
)
def test_build_job_service_account(
    monkeypatch: pytest.MonkeyPatch,
    build_sa: str | None,
    job_sa: str | None,
    expected: str,
) -> None:
    for name, value in (("AIFACTORY_BUILD_SA", build_sa), ("AIFACTORY_JOB_SA", job_sa)):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    manifest = bb.build_run_py_job_manifest(
        task_id="p:s", project_path=Path(_DATA_ROOT), spec_id="s"
    )
    assert manifest["spec"]["template"]["spec"]["serviceAccountName"] == expected


def test_manifest_runs_run_py_on_build_image_with_mounts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Worktree under the data root so it gets co-mounted; store PVC set to prove
    # the build ignores it (#1736).
    # The build image defaults to the running aifactory image (AIFACTORY_IMAGE,
    # chart-injected) — NOT the thin nix gate substrate (#671 fix).
    monkeypatch.setenv("AIFACTORY_SANDBOX_REPO_PVC", "aifactory-data")
    monkeypatch.setenv("AIFACTORY_NIX_STORE_PVC", "aifactory-nix-store")
    monkeypatch.setenv("AIFACTORY_DATA_ROOT", _DATA_ROOT)
    monkeypatch.delenv("AIFACTORY_BUILD_IMAGE", raising=False)
    monkeypatch.setenv("AIFACTORY_IMAGE", "ghcr.io/dataseeek/aifactory:1.2.3")
    # Even if the gate substrate var is set, the build must NOT pick it up.
    monkeypatch.setenv("AIFACTORY_SANDBOX_IMAGE", DEFAULT_NIX_IMAGE)
    # Unset so run.py resolves to the image-default backend path deterministically.
    monkeypatch.delenv("APP_BACKEND_PATH", raising=False)

    project_path = Path(_DATA_ROOT) / "workspaces" / "proj-1"
    m = bb.build_run_py_job_manifest(
        task_id="proj-1:042-go-hello",
        project_path=project_path,
        spec_id="042-go-hello",
        correlation_key=482,
    )

    assert m["kind"] == "Job"
    assert m["spec"]["backoffLimit"] == 0  # no silent retries
    assert m["metadata"]["name"].startswith("factory-aifactory-")

    pod = m["spec"]["template"]["spec"]
    assert pod["serviceAccountName"] == "aifactory-sandbox"
    assert pod["automountServiceAccountToken"] is False

    c = pod["containers"][0]
    # The build runs on the aifactory runtime image (python-capable), NOT the
    # thin nix gate image — that was the #671 StartError defect.
    assert c["image"] == "ghcr.io/dataseeek/aifactory:1.2.3"
    assert c["image"] != DEFAULT_NIX_IMAGE
    cmd = c["command"][2]
    # The entrypoint is a plain interpreter invocation that only works on a
    # python-capable image: bash -c "python <abs>/run.py …", NOT
    # nix-develop-wrapped.
    assert c["command"][:2] == ["bash", "-c"]
    # run.py is referenced by its ABSOLUTE image path (default image layout
    # here, since APP_BACKEND_PATH is unset) — NOT a bare ``run.py`` that would
    # resolve against the /work worktree (the #671 ``can't open file
    # '/work/run.py'`` defect). The build still operates on /work via
    # --project-dir.
    assert "python /home/projects/MagesticAI/apps/backend/run.py" in cmd
    assert "python run.py " not in cmd  # never a bare run.py against /work
    assert "--spec 042-go-hello" in cmd
    assert "--project-dir /work" in cmd
    assert "nix develop" not in cmd

    mount_paths = {mt["mountPath"] for mt in c["volumeMounts"]}
    # #1621: the install-clis initContainer and its /clis emptyDir are gone —
    # the provider CLIs are baked into the image (Dockerfile), as the control
    # plane already assumed under #791. #1736: only the worktree remains.
    assert mount_paths == {"/work"}
    # /work subPath is the data-root-relative BUILD CLONE dir — deliberately not
    # worktrees/tasks/<spec>, which belongs to the linked task worktree (#1467).
    work_mt = next(mt for mt in c["volumeMounts"] if mt["mountPath"] == "/work")
    assert work_mt["subPath"] == (
        "workspaces/proj-1/.aifactory/worktrees/builds/042-go-hello"
    )

    env_names = {e["name"] for e in c["env"]}
    assert {"JOB_ID", "CORRELATION_KEY", "FACTORY_SERVICE"} <= env_names


def test_manifest_build_image_override_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    # AIFACTORY_BUILD_IMAGE is the explicit build-only override and beats both
    # the downward-API AIFACTORY_IMAGE and the gate AIFACTORY_SANDBOX_IMAGE.
    monkeypatch.setenv("AIFACTORY_BUILD_IMAGE", "ghcr.io/acme/custom:tag")
    monkeypatch.setenv("AIFACTORY_IMAGE", "ghcr.io/dataseeek/aifactory:1.2.3")
    monkeypatch.setenv("AIFACTORY_SANDBOX_IMAGE", DEFAULT_NIX_IMAGE)
    monkeypatch.setenv("AIFACTORY_DATA_ROOT", _DATA_ROOT)
    m = bb.build_run_py_job_manifest(
        task_id="p:s",
        project_path=Path(_DATA_ROOT),
        spec_id="s",
    )
    assert m["spec"]["template"]["spec"]["containers"][0]["image"] == (
        "ghcr.io/acme/custom:tag"
    )


def test_manifest_ignores_sandbox_image(monkeypatch: pytest.MonkeyPatch) -> None:
    # The build Job must NEVER use AIFACTORY_SANDBOX_IMAGE (the shared thin nix
    # gate substrate) — that is the #671 defect. With only the gate var set and
    # no build/running image, it falls back to DEFAULT_NIX_IMAGE *via the logged
    # fallback*, not by consulting the sandbox var.
    monkeypatch.delenv("AIFACTORY_BUILD_IMAGE", raising=False)
    monkeypatch.delenv("AIFACTORY_IMAGE", raising=False)
    monkeypatch.setenv("AIFACTORY_SANDBOX_IMAGE", "ghcr.io/acme/should-not-leak:tag")
    monkeypatch.setenv("AIFACTORY_DATA_ROOT", _DATA_ROOT)
    m = bb.build_run_py_job_manifest(
        task_id="p:s",
        project_path=Path(_DATA_ROOT),
        spec_id="s",
    )
    image = m["spec"]["template"]["spec"]["containers"][0]["image"]
    assert image != "ghcr.io/acme/should-not-leak:tag"
    assert image == DEFAULT_NIX_IMAGE  # safe fallback, never the gate image


def test_resolve_build_image_precedence(monkeypatch: pytest.MonkeyPatch) -> None:
    # Direct unit coverage of the resolver precedence + safe fallback.
    monkeypatch.delenv("AIFACTORY_BUILD_IMAGE", raising=False)
    monkeypatch.delenv("AIFACTORY_IMAGE", raising=False)
    # 3) neither set -> logged fallback to the given default.
    assert bb._resolve_build_image("fallback:img") == "fallback:img"
    # 2) AIFACTORY_IMAGE (downward-API) wins over the fallback.
    monkeypatch.setenv("AIFACTORY_IMAGE", "running:img")
    assert bb._resolve_build_image("fallback:img") == "running:img"
    # 1) AIFACTORY_BUILD_IMAGE (explicit override) wins over everything.
    monkeypatch.setenv("AIFACTORY_BUILD_IMAGE", "build:img")
    assert bb._resolve_build_image("fallback:img") == "build:img"


def test_resolve_run_py_path_is_absolute(monkeypatch: pytest.MonkeyPatch) -> None:
    # run.py must be referenced by its ABSOLUTE image path (#671): a bare
    # ``run.py`` resolved against the /work worktree died with ``can't open file
    # '/work/run.py'`` because run.py lives in the image backend dir, not /work.
    # Unset → the image-default backend layout (Dockerfile APP_BACKEND_PATH).
    monkeypatch.delenv("APP_BACKEND_PATH", raising=False)
    assert bb._resolve_run_py_path() == "/home/projects/MagesticAI/apps/backend/run.py"
    # APP_BACKEND_PATH (the SAME var the in-pod path resolves) is honored, and a
    # trailing slash never doubles up.
    monkeypatch.setenv("APP_BACKEND_PATH", "/opt/backend/")
    assert bb._resolve_run_py_path() == "/opt/backend/run.py"
    monkeypatch.setenv("APP_BACKEND_PATH", "/opt/backend")
    assert bb._resolve_run_py_path() == "/opt/backend/run.py"


def test_manifest_run_py_path_honours_backend_path_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The Job entrypoint uses the resolved absolute run.py path, NOT a bare
    # ``run.py`` against /work, while keeping --project-dir /work.
    monkeypatch.setenv("AIFACTORY_DATA_ROOT", _DATA_ROOT)
    monkeypatch.setenv("AIFACTORY_IMAGE", "ghcr.io/dataseeek/aifactory:1.2.3")
    monkeypatch.setenv("APP_BACKEND_PATH", "/opt/backend")
    m = bb.build_run_py_job_manifest(
        task_id="p:s",
        project_path=Path(_DATA_ROOT),
        spec_id="s",
    )
    cmd = m["spec"]["template"]["spec"]["containers"][0]["command"][2]
    assert "python /opt/backend/run.py " in cmd
    assert "python run.py " not in cmd  # never bare against /work
    assert "--project-dir /work" in cmd


def test_manifest_outside_data_root_has_no_worktree_mount(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A project outside the PVC root (e.g. a laptop) → no worktree co-mount.
    monkeypatch.setenv("AIFACTORY_SANDBOX_REPO_PVC", "aifactory-data")
    monkeypatch.delenv("AIFACTORY_NIX_STORE_PVC", raising=False)
    monkeypatch.setenv("AIFACTORY_DATA_ROOT", _DATA_ROOT)
    m = bb.build_run_py_job_manifest(
        task_id="p:s",
        project_path=Path("/home/dev/myproj"),
        spec_id="s",
    )
    pod = m["spec"]["template"]["spec"]
    # No worktree / warm-store volume, and since #1621 no /clis emptyDir either.
    vol_names = {v["name"] for v in pod.get("volumes", [])}
    assert vol_names == set()


# --------------------------------------------------------------------------- #
# 1b. Build Job env (#671 OAuth-env defect)
# --------------------------------------------------------------------------- #


@pytest.fixture(autouse=True)
def _isolate_build_github_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mcp_credentials, "_load_operator_config", lambda: {})
    for name in (
        "GITHUB_TOKEN",
        "GH_TOKEN",
        "GITHUB_PERSONAL_ACCESS_TOKEN",
        "AIFACTORY_AGENT_GITHUB_TOKEN",
    ):
        monkeypatch.delenv(name, raising=False)


def test_build_job_env_injects_oauth_token_and_fixed_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The load-bearing fix: a fresh Job pod has no credential source, so the
    # pooled OAuth token MUST be injected (else run.py dies 'No OAuth token
    # found'). The fixed non-interactive build env mirrors the in-pod overrides.
    for var in bb._PASSTHROUGH_BUILD_ENV:
        monkeypatch.delenv(var, raising=False)
    env = bb.build_job_env("oauth-tok-123")
    assert env["CLAUDE_CODE_OAUTH_TOKEN"] == "oauth-tok-123"
    assert env["CLAUDE_CODE_ENTRYPOINT"] == "cli"
    assert env["CI"] == "true"
    assert env["PYTHONUNBUFFERED"] == "1"
    assert env["PYTHONIOENCODING"] == "utf-8"
    assert "GITHUB_TOKEN" not in env
    assert "GH_TOKEN" not in env


def test_build_job_env_uses_narrow_agent_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "cp-a")
    monkeypatch.setenv("GH_TOKEN", "cp-b")
    monkeypatch.setenv("GITHUB_PERSONAL_ACCESS_TOKEN", "cp-c")
    monkeypatch.setenv("AIFACTORY_AGENT_GITHUB_TOKEN", "agent-x")
    env = bb.build_job_env(None)
    assert env["GITHUB_TOKEN"] == env["GH_TOKEN"] == "agent-x"  # noqa: S105
    assert env["GITHUB_PERSONAL_ACCESS_TOKEN"] == "agent-x"  # noqa: S105
    assert "AIFACTORY_AGENT_GITHUB_TOKEN" not in env
    assert not any(value in env.values() for value in ("cp-a", "cp-b", "cp-c"))


def test_build_job_env_uses_only_bound_org(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from server import project_registry
    from server.services import github_app

    project = tmp_path / "acme"
    other = tmp_path / "other"
    project_registry.save_projects(
        {
            "a": {"path": str(project), "name": "a", "org_id": "acme"},
            "b": {"path": str(other), "name": "b", "org_id": "other"},
        }
    )
    monkeypatch.setattr(github_app, "multi_installation", lambda: True)
    seen: list[tuple[str | None, int]] = []

    def token_for_org(org: str | None, *, min_ttl: int = 900) -> str | None:
        seen.append((org, min_ttl))
        return "ghs_acme_1700" if org == "acme" else None

    monkeypatch.setattr(github_app, "token_for_org", token_for_org)
    for name in ("GITHUB_TOKEN", "GH_TOKEN", "GITHUB_PERSONAL_ACCESS_TOKEN"):
        monkeypatch.setenv(name, f"ambient-{name}")
    monkeypatch.setenv("AIFACTORY_AGENT_GITHUB_TOKEN", "agent-secret-1700")
    bound = bb.build_job_env("oauth", project)
    assert bound["GITHUB_TOKEN"] == bound["GH_TOKEN"] == "ghs_acme_1700"
    assert "GITHUB_PERSONAL_ACCESS_TOKEN" not in bound
    assert not any(
        "ambient-" in value or "agent-secret-1700" in value for value in bound.values()
    )
    for path in (other, tmp_path / "unknown", None):
        env = bb.build_job_env("oauth", path)
        assert all(
            name not in env
            for name in ("GITHUB_TOKEN", "GH_TOKEN", "GITHUB_PERSONAL_ACCESS_TOKEN")
        )
    assert seen == [("acme", 3300), ("other", 3300), (None, 3300), (None, 3300)]


def test_job_dispatch_builds_env_in_thread_with_project_path() -> None:
    source = Path(bb.__file__).read_text()
    tree = ast.parse(source)
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "to_thread"
        and node.args
        and isinstance(node.args[0], ast.Name)
        and node.args[0].id == "build_job_env"
    ]
    assert len(calls) == 1
    assert [arg.id for arg in calls[0].args[1:]] == ["oauth_token", "project_path"]
    assert any(
        isinstance(node, ast.Await) and node.value is calls[0]
        for node in ast.walk(tree)
    )


def test_build_job_env_propagates_present_provider_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Provider/runtime SDK env mirrors core/auth.py's agent-keep allowlist, but
    # ONLY when present on the control plane (no empty placeholders), plus
    # GITHUB_TOKEN for run.py's base fetch and branch push.
    for var in bb._PASSTHROUGH_BUILD_ENV:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://gw.example/v1")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "proxy-tok")
    monkeypatch.setenv("GITHUB_TOKEN", "gh-tok")
    monkeypatch.setenv("ANTHROPIC_MODEL", "claude-x")
    env = bb.build_job_env("oauth-tok-123")
    assert env["ANTHROPIC_BASE_URL"] == "https://gw.example/v1"
    assert env["ANTHROPIC_AUTH_TOKEN"] == "proxy-tok"
    assert env["GITHUB_TOKEN"] == "gh-tok"
    assert env["ANTHROPIC_MODEL"] == "claude-x"
    # Unset passthrough vars are omitted, not blanked.
    assert "GH_TOKEN" not in env
    assert "NO_PROXY" not in env


def test_build_job_env_forwards_both_nix_store_vars(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#1736: forward AIFACTORY_PACKED_NIX_IN_IMAGE and AIFACTORY_NIX_STORE_PVC
    together into the build Job or the #253 node pin returns."""
    for var in bb._PASSTHROUGH_BUILD_ENV:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("AIFACTORY_PACKED_NIX_IN_IMAGE", "1")
    monkeypatch.setenv("AIFACTORY_NIX_STORE_PVC", "aifactory-nix-store")
    env = bb.build_job_env("t")
    assert env["AIFACTORY_PACKED_NIX_IN_IMAGE"] == "1"
    assert env["AIFACTORY_NIX_STORE_PVC"] == "aifactory-nix-store"


def test_build_job_env_forwards_gate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """#1796: gates in the build Job read the timeout and sandbox network. The
    data root is not forwarded: the Job does not mount the data PVC there."""
    for var in bb._PASSTHROUGH_BUILD_ENV:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("AIFACTORY_GATE_TIMEOUT_SECONDS", "900")
    monkeypatch.setenv("AIFACTORY_SANDBOX_NETWORK", "bridge")
    monkeypatch.setenv("AIFACTORY_DATA_ROOT", "/data")
    env = bb.build_job_env("t")
    assert env["AIFACTORY_GATE_TIMEOUT_SECONDS"] == "900"
    assert env["AIFACTORY_SANDBOX_NETWORK"] == "bridge"
    assert "AIFACTORY_DATA_ROOT" not in env


def test_build_job_env_forwards_commit_trailers_flag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Factory#1960: the safety-net and wave commits run in the Job and read the flag."""
    for var in bb._PASSTHROUGH_BUILD_ENV:
        monkeypatch.delenv(var, raising=False)
    assert "AIFACTORY_AGENT_COMMIT_TRAILERS" not in bb.build_job_env("t")
    monkeypatch.setenv("AIFACTORY_AGENT_COMMIT_TRAILERS", "1")
    assert bb.build_job_env("t")["AIFACTORY_AGENT_COMMIT_TRAILERS"] == "1"


def test_build_job_env_forwards_the_app_workflow_setting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Factory#4091: the build in the Job decides on the app's workflow file."""
    for var in bb._PASSTHROUGH_BUILD_ENV:
        monkeypatch.delenv(var, raising=False)
    assert "AIFACTORY_APP_CI" not in bb.build_job_env("t")
    monkeypatch.setenv("AIFACTORY_APP_CI", "1")
    assert bb.build_job_env("t")["AIFACTORY_APP_CI"] == "1"


def test_build_job_env_propagates_non_claude_provider_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # #689: a non-Claude-routed build needs its provider credential + config env
    # in the Job — forwarded only when present, in env (never argv).
    for var in bb._PASSTHROUGH_BUILD_ENV:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai")
    monkeypatch.setenv("GEMINI_API_KEY", "g-key")
    monkeypatch.setenv("OPENAI_COMPATIBLE_BASE_URL", "https://ollama.com")
    monkeypatch.setenv("OPENAI_COMPATIBLE_API_KEY", "oc-key")
    env = bb.build_job_env("oauth-tok-123")
    assert env["OPENAI_API_KEY"] == "sk-openai"
    assert env["GEMINI_API_KEY"] == "g-key"
    assert env["OPENAI_COMPATIBLE_BASE_URL"] == "https://ollama.com"
    assert env["OPENAI_COMPATIBLE_API_KEY"] == "oc-key"
    # Provider vars not set on the control plane are omitted (no empty placeholder).
    assert "GOOGLE_API_KEY" not in env
    assert "OLLAMA_API_KEY" not in env
    assert "GEMINI_CLI_TRUST_WORKSPACE" not in env


@pytest.fixture(autouse=True)
def _clear_gateway_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in (
        "AIFACTORY_MODEL_GATEWAY_URL",
        "AIFACTORY_MODEL_GATEWAY_TOKEN",
        "AIFACTORY_PHASE_ROUTES",
        "LITELLM_GATEWAY_URL",
    ):
        monkeypatch.delenv(var, raising=False)


def _direct_provider_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in bb._PASSTHROUGH_BUILD_ENV:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai")
    monkeypatch.setenv("OPENAI_COMPATIBLE_BASE_URL", "https://ollama.com")
    monkeypatch.setenv("OPENAI_COMPATIBLE_API_KEY", "oc-key")
    monkeypatch.setenv("OLLAMA_API_KEY", "ol-key")
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://ollama:11434")


def test_build_job_env_gateway_swaps_direct_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Factory#1959 stage 4: the Job gets the gateway origin and token, no direct key.
    _direct_provider_env(monkeypatch)
    monkeypatch.setenv("AIFACTORY_MODEL_GATEWAY_URL", " http://gw:8080/ ")
    monkeypatch.setenv("AIFACTORY_MODEL_GATEWAY_TOKEN", " gw-tok ")
    env = bb.build_job_env("oauth")
    assert env["AIFACTORY_MODEL_GATEWAY_URL"] == "http://gw:8080"
    assert env["OPENAI_COMPATIBLE_BASE_URL"] == "http://gw:8080"
    assert env["OPENAI_COMPATIBLE_API_KEY"] == "gw-tok"
    assert "OLLAMA_API_KEY" not in env
    assert "oc-key" not in env.values()
    assert env["OPENAI_API_KEY"] == "sk-openai"  # plane C stays
    assert env["OLLAMA_BASE_URL"] == "http://ollama:11434"


@pytest.mark.parametrize("token", [None, "", "   "])
def test_build_job_env_gateway_without_token_never_uses_direct_key(
    monkeypatch: pytest.MonkeyPatch, token: str | None
) -> None:
    _direct_provider_env(monkeypatch)
    monkeypatch.setenv("AIFACTORY_MODEL_GATEWAY_URL", "http://gw:8080")
    if token is not None:
        monkeypatch.setenv("AIFACTORY_MODEL_GATEWAY_TOKEN", token)
    env = bb.build_job_env(None)
    assert env["OPENAI_COMPATIBLE_API_KEY"] == "gateway-token-not-configured"
    assert "oc-key" not in env.values()


@pytest.mark.parametrize("url", [None, "", "  "])
def test_build_job_env_gateway_flag_off_keeps_direct_keys(
    monkeypatch: pytest.MonkeyPatch, url: str | None
) -> None:
    _direct_provider_env(monkeypatch)
    monkeypatch.setenv("AIFACTORY_MODEL_GATEWAY_TOKEN", "gw-tok")
    if url is not None:
        monkeypatch.setenv("AIFACTORY_MODEL_GATEWAY_URL", url)
    env = bb.build_job_env(None)
    assert "AIFACTORY_MODEL_GATEWAY_URL" not in env
    assert env["OPENAI_COMPATIBLE_API_KEY"] == "oc-key"
    assert env["OPENAI_COMPATIBLE_BASE_URL"] == "https://ollama.com"
    assert env["OLLAMA_API_KEY"] == "ol-key"


@pytest.mark.parametrize("flag", [None, "", "on"])
@pytest.mark.parametrize("litellm", [None, " ", "http://litellm:4000"])
def test_build_job_env_forwards_phase_routes_only_without_litellm(
    monkeypatch: pytest.MonkeyPatch, flag: str | None, litellm: str | None
) -> None:
    if flag is not None:
        monkeypatch.setenv("AIFACTORY_PHASE_ROUTES", flag)
    if litellm is not None:
        monkeypatch.setenv("LITELLM_GATEWAY_URL", litellm)
    env = bb.build_job_env(None)
    if flag and litellm != "http://litellm:4000":
        assert env["AIFACTORY_PHASE_ROUTES"] == flag
    else:
        assert "AIFACTORY_PHASE_ROUTES" not in env


def test_build_job_env_litellm_guard_applies_in_job(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AIFACTORY_MODEL_GATEWAY_URL", "http://gw:8080")
    monkeypatch.setenv("AIFACTORY_PHASE_ROUTES", "on")
    monkeypatch.setenv("LITELLM_GATEWAY_URL", "http://litellm:4000")
    job_env = bb.build_job_env(None)
    assert job_env["AIFACTORY_MODEL_GATEWAY_URL"] == "http://gw:8080"
    assert "AIFACTORY_PHASE_ROUTES" not in job_env
    monkeypatch.setattr(os, "environ", job_env)
    assert (
        phase_config.phase_route_model("coding", {"phaseRoutes": {"coding": "cheap"}})
        is None
    )


def test_build_job_env_propagates_artifact_store_s3_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # RFC-0017 #190: a packed-workspace Job unpacks /work from object storage via
    # core/artifact_store, which reads the S3_* namespace. Those vars must reach the
    # Job env (when present on the control plane) or the unpack dies fail-loud.
    for var in bb._PASSTHROUGH_BUILD_ENV:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("S3_ENDPOINT", "http://minio.factory.svc.cluster.local:9000")
    monkeypatch.setenv("S3_BUCKET", "factory-artifacts")
    monkeypatch.setenv("S3_ACCESS_KEY", "minio-access")
    monkeypatch.setenv("S3_SECRET_KEY", "minio-secret")
    monkeypatch.setenv("S3_REGION", "us-east-1")
    env = bb.build_job_env("oauth-tok-123")
    assert env["S3_ENDPOINT"] == "http://minio.factory.svc.cluster.local:9000"
    assert env["S3_BUCKET"] == "factory-artifacts"
    assert env["S3_ACCESS_KEY"] == "minio-access"
    assert env["S3_SECRET_KEY"] == "minio-secret"
    assert env["S3_REGION"] == "us-east-1"


def test_build_job_env_omits_s3_env_when_unset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Default (S3 not configured / pack flag off): no S3_* placeholders leak into
    # the Job env — the single-node co-mount path is unchanged.
    for var in bb._PASSTHROUGH_BUILD_ENV:
        monkeypatch.delenv(var, raising=False)
    env = bb.build_job_env("oauth-tok-123")
    assert "S3_ENDPOINT" not in env
    assert "S3_ACCESS_KEY" not in env
    assert "S3_SECRET_KEY" not in env


def test_build_job_env_propagates_graphify_flag_when_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # #804: core/client.py's coder block reads AIFACTORY_GRAPHIFY_ENABLED at build
    # time. In a kubejob build the coder runs in a fresh Job pod, so the flag only
    # reaches it via the passthrough. Forwarded when present, omitted when unset.
    for var in bb._PASSTHROUGH_BUILD_ENV:
        monkeypatch.delenv(var, raising=False)
    env_unset = bb.build_job_env("oauth-tok-123")
    assert "AIFACTORY_GRAPHIFY_ENABLED" not in env_unset
    monkeypatch.setenv("AIFACTORY_GRAPHIFY_ENABLED", "true")
    env_set = bb.build_job_env("oauth-tok-123")
    assert env_set["AIFACTORY_GRAPHIFY_ENABLED"] == "true"


def test_build_job_env_never_includes_anthropic_api_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # OAuth-only policy: ANTHROPIC_API_KEY must NEVER reach the build Job (it
    # would silently bill the direct-API account). It is not in the passthrough
    # allowlist, so even when set on the control plane it is dropped.
    for var in bb._PASSTHROUGH_BUILD_ENV:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-should-not-leak")
    monkeypatch.setenv("DATABASE_URL", "postgres://secret/should-not-leak")
    env = bb.build_job_env("oauth-tok-123")
    assert "ANTHROPIC_API_KEY" not in env
    # Control-plane secrets run.py doesn't use are scoped out too.
    assert "DATABASE_URL" not in env


def test_build_job_env_without_token_omits_oauth_var(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # No token resolved → no CLAUDE_CODE_OAUTH_TOKEN key (rather than an empty
    # one that would mask the 'no token' condition). Fixed env still present.
    for var in bb._PASSTHROUGH_BUILD_ENV:
        monkeypatch.delenv(var, raising=False)
    env = bb.build_job_env(None)
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in env
    assert env["CI"] == "true"


def test_manifest_carries_oauth_env_in_container_not_argv(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # SECURITY (#599 class): the OAuth token + provider env must land in the
    # container `env` list, NEVER in `command`/argv (ps-visible). The manifest
    # builder threads extra_env through the shared job_dispatch builder.
    for var in bb._PASSTHROUGH_BUILD_ENV:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("AIFACTORY_DATA_ROOT", _DATA_ROOT)
    monkeypatch.setenv("AIFACTORY_IMAGE", "ghcr.io/dataseeek/aifactory:1.2.3")
    monkeypatch.setenv("GITHUB_TOKEN", "gh-tok")
    extra_env = bb.build_job_env("oauth-tok-xyz")
    m = bb.build_run_py_job_manifest(
        task_id="p:s",
        project_path=Path(_DATA_ROOT),
        spec_id="s",
        extra_env=extra_env,
    )
    c = m["spec"]["template"]["spec"]["containers"][0]
    env_by_name = {e["name"]: e["value"] for e in c["env"]}
    assert env_by_name["CLAUDE_CODE_OAUTH_TOKEN"] == "oauth-tok-xyz"
    assert env_by_name["GITHUB_TOKEN"] == "gh-tok"
    assert env_by_name["CI"] == "true"
    # The token must NOT appear anywhere in the argv (command).
    argv = " ".join(c["command"])
    assert "oauth-tok-xyz" not in argv
    assert "gh-tok" not in argv
    # Every env entry is a {name,value} pair (literal env), none via argv.
    assert all("name" in e and "value" in e for e in c["env"])


# --------------------------------------------------------------------------- #
# 2. Backend selection by env
# --------------------------------------------------------------------------- #


def test_backend_defaults_to_subprocess(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AIFACTORY_BUILD_BACKEND", raising=False)
    assert bb.selected_backend() == bb.BACKEND_SUBPROCESS
    assert bb.kubejob_enabled() is False


def test_backend_kubejob_when_set(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AIFACTORY_BUILD_BACKEND", "kubejob")
    assert bb.selected_backend() == bb.BACKEND_KUBEJOB
    assert bb.kubejob_enabled() is True


def test_backend_unknown_falls_back_to_subprocess(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AIFACTORY_BUILD_BACKEND", "lambda")
    assert bb.selected_backend() == bb.BACKEND_SUBPROCESS
    assert bb.kubejob_enabled() is False


@pytest.mark.parametrize(
    ("value", "store", "expected"),
    [
        (None, False, None),
        ("", False, None),
        ("subprocess", False, None),
        ("kubejob", True, None),
        ("kubejob", False, "DATABASE_URL"),
        ("lambda", True, "unknown AIFACTORY_BUILD_BACKEND value"),
    ],
)
def test_backend_config_error(
    monkeypatch: pytest.MonkeyPatch,
    value: str | None,
    store: bool,
    expected: str | None,
) -> None:
    if value is None:
        monkeypatch.delenv("AIFACTORY_BUILD_BACKEND", raising=False)
    else:
        monkeypatch.setenv("AIFACTORY_BUILD_BACKEND", value)
    msg = bb.backend_config_error(store)
    if expected is None:
        assert msg is None
    else:
        assert msg is not None
        assert expected in msg
        assert "lambda" not in msg  # never echo the raw value (#1943)


def test_log_backend_config(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    log = logging.getLogger("test_log_backend_config")
    monkeypatch.delenv("KUBERNETES_SERVICE_HOST", raising=False)
    monkeypatch.setenv("AIFACTORY_BUILD_BACKEND", "kubejob")
    with caplog.at_level(logging.INFO, logger=log.name):
        bb.log_backend_config(log, False)
    assert [r.levelno for r in caplog.records] == [logging.ERROR]
    assert "DATABASE_URL" in caplog.text

    caplog.clear()
    monkeypatch.setenv("AIFACTORY_BUILD_BACKEND", "subprocess")
    with caplog.at_level(logging.INFO, logger=log.name):
        bb.log_backend_config(log, False)
    assert caplog.records == []

    monkeypatch.setenv("KUBERNETES_SERVICE_HOST", "10.0.0.1")
    with caplog.at_level(logging.INFO, logger=log.name):
        bb.log_backend_config(log, False)
    assert [r.levelno for r in caplog.records] == [logging.WARNING]
    assert "#1932" in caplog.text


# --------------------------------------------------------------------------- #
# 3. Dispatch records the k8s-job worker_ref
# --------------------------------------------------------------------------- #


async def test_packed_dispatch_shares_qa_run_id(tmp_path, monkeypatch):
    project = tmp_path / "project"
    spec = project / ".aifactory" / "specs" / "s1"
    spec.mkdir(parents=True)
    monkeypatch.setattr(bb, "populate_build_worktree", lambda *_a, **_k: tmp_path)
    monkeypatch.setattr(
        bb, "_maybe_pack_workspace", lambda *_a, **_k: "s3://packed/workspace"
    )
    store = await _make_store(tmp_path / "qa-run.db")
    await store.admit("p:s1", _spawn_args("s1"), cap=2)
    fake = _FakeBatch()

    await bb.KubeJobBuildBackend(store).dispatch(
        task_id="p:s1", project_path=project, spec_id="s1", batch=fake
    )

    env = fake.created[0][1]["spec"]["template"]["spec"]["containers"][0]["env"]
    run_id = {entry["name"]: entry["value"] for entry in env}["AIFACTORY_QA_RUN_ID"]
    assert len(run_id) == 32
    assert (spec / ".qa_evidence_run").read_text() == run_id


async def _packed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, Path, bb.KubeJobBuildBackend, JobStateStore]:
    """A project with a spec whose work folder is packed for the Job."""
    project = _git_init_project(tmp_path)
    origin = tmp_path / "origin.git"
    _sp.run(["git", "init", "-q", "--bare", str(origin)], check=True)  # noqa: S603, S607
    _sp.run(  # noqa: S603
        ["git", "remote", "set-url", "origin", str(origin)],  # noqa: S607
        cwd=project,
        check=True,
    )
    spec = project / ".aifactory" / "specs" / "s1"
    spec.mkdir(parents=True)
    record_branch(project, "s1", "aifactory/s1")
    monkeypatch.setattr(bb, "populate_build_worktree", lambda *_a, **_k: str(project))
    monkeypatch.setattr(bb, "_maybe_pack_workspace", lambda *_a, **_k: "s3://b/k")
    monkeypatch.setattr(bb, "resolve_project_path", lambda _id: project)
    store = await _make_store(tmp_path / "packed.db")
    await store.admit("p:s1", _spawn_args("s1"), cap=2)
    return project, spec, bb.KubeJobBuildBackend(store), store


async def test_dispatch_records_the_run_to_deliver(tmp_path, monkeypatch):
    """#2666: the run id and start commit, and no reason of an earlier run."""
    project, spec, backend, _ = await _packed(tmp_path, monkeypatch)
    (spec / "build_push_failed.json").write_text("{}")
    await backend.dispatch(
        task_id="p:s1", project_path=project, spec_id="s1", batch=_FakeBatch()
    )
    head = _sp.check_output(["git", "rev-parse", "HEAD"], cwd=project, text=True)  # noqa: S607
    assert json.loads((spec / "build_delivery.json").read_text()) == {
        "state": "building",
        "run_id": (spec / ".qa_evidence_run").read_text(),
        "start_sha": head.strip(),
        "origin_tip": "",
    }
    assert not (spec / "build_push_failed.json").exists()


async def test_planning_only_dispatch_records_no_run(tmp_path, monkeypatch):
    project, spec, backend, _ = await _packed(tmp_path, monkeypatch)
    (spec / "build_delivery.json").write_text('{"state": "failed"}')
    await backend.dispatch(
        task_id="p:s1",
        project_path=project,
        spec_id="s1",
        batch=_FakeBatch(),
        stop_after_planning=True,
    )
    assert not (spec / "build_delivery.json").exists()


@pytest.mark.parametrize("planning", [False, True])
@pytest.mark.parametrize(("status", "kept"), [(403, True), (500, False)])
async def test_refused_job_keeps_the_previous_run(
    tmp_path, monkeypatch, status, kept, planning
):
    """No Job for sure (403): the earlier build's kept branch stays reachable."""
    project, spec, backend, _ = await _packed(tmp_path, monkeypatch)
    old = '{"state": "failed", "run_id": "old"}'
    (spec / "build_delivery.json").write_text(old)
    batch = _FakeBatch()

    async def refuse(*_a: Any) -> None:
        raise _ApiError(status)

    monkeypatch.setattr(batch, "create_namespaced_job", refuse)
    with pytest.raises(_ApiError):
        await backend.dispatch(
            task_id="p:s1",
            project_path=project,
            spec_id="s1",
            batch=batch,
            stop_after_planning=planning,
        )
    record = spec / "build_delivery.json"
    assert (record.is_file() and record.read_text() == old) is kept


async def test_done_is_settling_before_the_row_is_done(tmp_path, monkeypatch):
    """#2666: a server that stops between the two still has the build to finish."""
    _, spec, backend, store = await _packed(tmp_path, monkeypatch)
    (spec / "build_delivery.json").write_text('{"state": "building", "run_id": "r"}')
    seen: list[str] = []
    real = store.mark_terminal

    async def mark(*a: Any, **k: Any) -> None:
        seen.append(json.loads((spec / "build_delivery.json").read_text())["state"])
        await real(*a, **k)

    monkeypatch.setattr(store, "mark_terminal", mark)
    await backend._done("p:s1")
    assert seen == ["settling"]


async def test_rolled_back_job_keeps_the_previous_run(tmp_path, monkeypatch):
    project, spec, backend, store = await _packed(tmp_path, monkeypatch)
    old = '{"state": "failed", "run_id": "old"}'
    (spec / "build_delivery.json").write_text(old)

    async def down(*_a: Any) -> None:
        raise RuntimeError("database is down")

    monkeypatch.setattr(store, "set_worker_ref", down)
    batch = _FakeBatch()
    with pytest.raises(RuntimeError, match="database is down"):
        await backend.dispatch(
            task_id="p:s1", project_path=project, spec_id="s1", batch=batch
        )
    assert batch.deleted
    assert (spec / "build_delivery.json").read_text() == old


async def test_slow_server_does_not_end_the_next_run(tmp_path, monkeypatch):
    """#2666: another server ended the run, and a new start took the row."""
    _, spec, backend, store = await _packed(tmp_path, monkeypatch)
    (spec / "build_delivery.json").write_text('{"state": "building", "run_id": "old"}')
    done: list[tuple[str, ...]] = []

    async def on_done(*args: str) -> None:
        done.append(args)

    backend._on_done = on_done
    ref = {"kind": "k8s-job", "namespace": "factory", "job_name": "j"}
    await store.set_worker_ref("p:s1", {**ref, "run_id": "new"})
    await backend._done("p:s1", "old")
    assert (await store.get_state("p:s1"))["lifecycle_state"] == "running"
    assert done == []
    await store.set_worker_ref("p:s1", {**ref, "run_id": "old"})
    await backend._done("p:s1", "old")
    assert (await store.get_state("p:s1"))["lifecycle_state"] == "done"
    await backend._done("p:s1", "old")  # a second server, a moment later
    assert done == [("p:s1", "old")]


async def test_end_of_another_runs_job_leaves_the_row(tmp_path, monkeypatch):
    """#2666: an earlier Job of this task, seen after a new start was recorded."""
    _, spec, backend, store = await _packed(tmp_path, monkeypatch)
    (spec / "build_delivery.json").write_text('{"state": "building", "run_id": "new"}')
    name = bb._reconstructed_ref("p:s1")[0]
    batch = _FakeBatch(existing={name}, statuses={name: (1, 0)}, owners={name: "p:s1"})
    read = batch.read_namespaced_job
    run = ["old"]

    async def with_env(job_name: str, namespace: str) -> Any:
        job = await read(job_name, namespace)
        env = [SimpleNamespace(name="AIFACTORY_QA_RUN_ID", value=run[0])]
        pod = SimpleNamespace(containers=[SimpleNamespace(env=env)])
        job.spec = SimpleNamespace(template=SimpleNamespace(spec=pod))
        return job

    monkeypatch.setattr(batch, "read_namespaced_job", with_env)
    await store.set_worker_ref(
        "p:s1", {"kind": "k8s-job", "namespace": "factory", "job_name": name}
    )
    for run[0], state, recorded in (
        ("old", "running", "building"),
        ("new", "done", "settling"),
    ):
        await backend.reap_vanished_jobs(batch=batch)
        assert (await store.get_state("p:s1"))["lifecycle_state"] == state
        rec = json.loads((spec / "build_delivery.json").read_text())
        assert rec["state"] == recorded


async def test_resume_refuses_a_branch_without_the_checkpoint(tmp_path, monkeypatch):
    project, spec, backend, _ = await _packed(tmp_path, monkeypatch)

    def git(*args: str) -> str:
        return _sp.check_output(["git", *args], cwd=project, text=True).strip()  # noqa: S603, S607

    old = git("rev-parse", "HEAD")
    git("commit", "--allow-empty", "-m", "checkpoint")
    record = {
        "state": "delivered",
        "run_id": "r",
        "checkpoint": True,
        "sha": git("rev-parse", "HEAD"),
    }
    (spec / "build_delivery.json").write_text(json.dumps(record))
    git("update-ref", "refs/remotes/origin/aifactory/s1", old)
    batch = _FakeBatch()
    args = {"task_id": "p:s1", "project_path": project, "spec_id": "s1"}
    with pytest.raises(bb.BuildBackendUnavailableError, match="lacks the paused"):
        await backend.dispatch(**args, batch=batch)
    assert not batch.created
    git("update-ref", "refs/remotes/origin/aifactory/s1", record["sha"])
    await backend.dispatch(**args, batch=batch)
    assert batch.created


async def test_dispatch_records_worker_ref(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AIFACTORY_DATA_ROOT", _DATA_ROOT)
    # This test exercises worker_ref recording, not worktree population; stub the
    # pre-dispatch population (covered by its own tests below) so it doesn't try to
    # run real git / import the backend workspace package.
    monkeypatch.setattr(bb, "populate_build_worktree", lambda *_a, **_k: None)
    store = await _make_store(tmp_path / "d.db")
    # Reserve the slot first (admit makes the row running w/ subprocess ref).
    await store.admit("p:s1", _spawn_args("s1"), cap=2, correlation_key="9")

    backend = bb.KubeJobBuildBackend(store)
    fake = _FakeBatch()
    job_name = await backend.dispatch(
        task_id="p:s1",
        project_path=Path(_DATA_ROOT) / "workspaces" / "p",
        spec_id="s1",
        correlation_key="9",
        batch=fake,
    )

    assert fake.created and fake.created[0][1]["metadata"]["name"] == job_name
    state = await store.get_state("p:s1")
    assert state is not None
    assert state["worker_ref"] == {
        "kind": "k8s-job",
        "namespace": "factory",
        "job_name": job_name,
    }
    assert fake.deleted == []


def test_sigterm_upload_bound_reaches_jobs(monkeypatch: pytest.MonkeyPatch) -> None:
    """#2059: the server's setting must reach the Job that consumes it."""
    monkeypatch.setenv("AIFACTORY_TRANSCRIPT_SIGTERM_SECONDS", "7")
    assert (
        bb.build_job_env(None, Path(_DATA_ROOT))["AIFACTORY_TRANSCRIPT_SIGTERM_SECONDS"]
        == "7"
    )


async def test_dispatch_marks_the_transcript_cutoff(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#2059: dispatch stamps the time completion filters earlier transcripts by."""
    monkeypatch.setenv("AIFACTORY_DATA_ROOT", _DATA_ROOT)
    monkeypatch.setattr(bb, "populate_build_worktree", lambda *_a, **_k: None)
    marked: list[object] = []
    monkeypatch.setattr(
        "server.services.completion.mark_transcript_dispatch", marked.append
    )
    store = await _make_store(tmp_path / "d.db")
    await store.admit("p:s1", _spawn_args("s1"), cap=2, correlation_key="9")
    await bb.KubeJobBuildBackend(store).dispatch(
        task_id="p:s1",
        project_path=Path(_DATA_ROOT) / "workspaces" / "p",
        spec_id="s1",
        correlation_key="9",
        batch=_FakeBatch(),
    )
    assert marked == [bb.spec_dir_for(Path(_DATA_ROOT) / "workspaces" / "p", "s1")]


async def test_scoped_s3_swaps_root_key_and_fails_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#2023: flag on, the Job env holds STS creds scoped to this task, not the root key."""
    from server.services import job_s3_scope as scope  # noqa: PLC0415

    monkeypatch.setenv("AIFACTORY_DATA_ROOT", _DATA_ROOT)
    monkeypatch.setattr(bb, "populate_build_worktree", lambda *_a, **_k: None)
    monkeypatch.setenv("AIFACTORY_SCOPED_JOB_S3", "true")
    monkeypatch.setenv("S3_ACCESS_KEY", "root")
    monkeypatch.setenv("S3_SECRET_KEY", "rootsecret")
    seen: list[str] = []

    def assume(policy: str) -> dict[str, str]:
        seen.append(policy)
        return {"AccessKeyId": "a", "SecretAccessKey": "s", "SessionToken": "t"}

    monkeypatch.setattr(scope, "_assume", assume)
    store = await _make_store(tmp_path / "d.db")
    await store.admit("p:s1", _spawn_args("s1"), cap=2, correlation_key="9")
    fake = _FakeBatch()
    await bb.KubeJobBuildBackend(store).dispatch(
        task_id="p:s1",
        project_path=Path(_DATA_ROOT) / "workspaces" / "p",
        spec_id="s1",
        correlation_key="9",
        batch=fake,
    )
    container = fake.created[0][1]["spec"]["template"]["spec"]["containers"][0]
    env = {e["name"]: e.get("value") for e in container["env"]}
    assert "S3_ACCESS_KEY" not in env and "S3_SECRET_KEY" not in env
    assert env["AWS_SESSION_TOKEN"] == "t"
    assert "rootsecret" not in str(fake.created)
    assert json.loads(seen[0])["Statement"][0]["Resource"] == [
        "arn:aws:s3:::factory-artifacts/aifactory/9/p:s1/*",
        "arn:aws:s3:::factory-artifacts/aifactory/_/gate-s1/*",
        "arn:aws:s3:::factory-artifacts/aifactory/_/s1/*",
    ]

    def boom(_policy: str) -> dict[str, str]:
        raise OSError("sts down")

    monkeypatch.setattr(scope, "_assume", boom)
    await store.admit("p:s2", _spawn_args("s2"), cap=2, correlation_key="9")
    fake2 = _FakeBatch()
    with pytest.raises(bb.BuildBackendUnavailableError):
        await bb.KubeJobBuildBackend(store).dispatch(
            task_id="p:s2",
            project_path=Path(_DATA_ROOT) / "workspaces" / "p",
            spec_id="s2",
            correlation_key="9",
            batch=fake2,
        )
    assert fake2.created == []


async def _dispatch_with_failing_ref(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    err: BaseException,
    fake: _FakeBatch,
) -> None:
    """Dispatch with a set_worker_ref that raises ``err`` (#1677)."""
    monkeypatch.setenv("AIFACTORY_DATA_ROOT", _DATA_ROOT)
    monkeypatch.setattr(bb, "populate_build_worktree", lambda *_a, **_k: None)
    store = await _make_store(tmp_path / "d.db")
    await store.admit("p:s1", _spawn_args("s1"), cap=2, correlation_key="9")

    async def _boom(*_a: Any, **_k: Any) -> None:
        raise err

    monkeypatch.setattr(store, "set_worker_ref", _boom)
    await bb.KubeJobBuildBackend(store).dispatch(
        task_id="p:s1",
        project_path=Path(_DATA_ROOT) / "workspaces" / "p",
        spec_id="s1",
        correlation_key="9",
        batch=fake,
    )


async def test_dispatch_deletes_job_when_worker_ref_write_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _KwBatch(_FakeBatch):
        kw: dict[str, Any] = {}

        async def delete_namespaced_job(
            self, name: str, namespace: str, **_kw: Any
        ) -> None:
            self.kw = _kw
            await super().delete_namespaced_job(name, namespace, **_kw)

    err = RuntimeError("db down")
    fake = _KwBatch()
    with pytest.raises(RuntimeError) as exc:
        await _dispatch_with_failing_ref(tmp_path, monkeypatch, err, fake)
    assert exc.value is err
    name = fake.created[0][1]["metadata"]["name"]
    assert fake.deleted == [("factory", name)]
    assert fake.kw == {"propagation_policy": "Background"}


async def test_dispatch_reraises_original_error_when_rollback_delete_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    class _FailDelete(_FakeBatch):
        async def delete_namespaced_job(
            self, name: str, namespace: str, **_kw: Any
        ) -> None:
            raise _ApiError(500)

    err = RuntimeError("db down")
    fake = _FailDelete()
    with caplog.at_level(logging.ERROR, logger=bb.__name__):
        with pytest.raises(RuntimeError) as exc:
            await _dispatch_with_failing_ref(tmp_path, monkeypatch, err, fake)
    assert exc.value is err
    name = fake.created[0][1]["metadata"]["name"]
    recs = [
        r
        for r in caplog.records
        if r.levelno == logging.ERROR and name in r.getMessage()
    ]
    assert recs
    assert recs[0].exc_info is not None
    assert isinstance(recs[0].exc_info[1], _ApiError)


async def test_dispatch_deletes_job_when_cancelled_during_worker_ref_write(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _FakeBatch()
    with pytest.raises(asyncio.CancelledError):
        await _dispatch_with_failing_ref(
            tmp_path, monkeypatch, asyncio.CancelledError(), fake
        )
    name = fake.created[0][1]["metadata"]["name"]
    assert fake.deleted == [("factory", name)]


async def test_dispatch_injects_oauth_token_into_job_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # #671 OAuth-env defect: the token the caller resolved from the pool must
    # land in the created Job's container env (not argv) so run.py finds it.
    monkeypatch.setenv("AIFACTORY_DATA_ROOT", _DATA_ROOT)
    for var in bb._PASSTHROUGH_BUILD_ENV:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(bb, "populate_build_worktree", lambda *_a, **_k: None)
    store = await _make_store(tmp_path / "d.db")
    await store.admit("p:s1", _spawn_args("s1"), cap=2, correlation_key="9")

    backend = bb.KubeJobBuildBackend(store)
    fake = _FakeBatch()
    await backend.dispatch(
        task_id="p:s1",
        project_path=Path(_DATA_ROOT) / "workspaces" / "p",
        spec_id="s1",
        correlation_key="9",
        oauth_token="pooled-token-abc",
        batch=fake,
    )

    manifest = fake.created[0][1]
    c = manifest["spec"]["template"]["spec"]["containers"][0]
    env_by_name = {e["name"]: e["value"] for e in c["env"]}
    assert env_by_name["CLAUDE_CODE_OAUTH_TOKEN"] == "pooled-token-abc"
    # Never in argv (security #599 class).
    assert "pooled-token-abc" not in " ".join(c["command"])


# --------------------------------------------------------------------------- #
# 4. Reconcile-by-poll marks terminal from a job-state row
# --------------------------------------------------------------------------- #


async def test_reconcile_by_poll_returns_terminal(
    tmp_path: Path,
) -> None:
    store = await _make_store(tmp_path / "r.db")
    await store.admit("p:s2", _spawn_args("s2"), cap=2)
    await store.set_worker_ref(
        "p:s2", {"kind": "k8s-job", "namespace": "factory", "job_name": "j2"}
    )
    backend = bb.KubeJobBuildBackend(store)

    # Still running → None.
    assert await backend.reconcile_by_poll("p:s2") is None

    # The Job writes its terminal state into the row (what the pod does).
    await store.mark_terminal("p:s2", "done", result={"pr": "url"})
    assert await backend.reconcile_by_poll("p:s2") == "done"


# --------------------------------------------------------------------------- #
# 5. Reaper marks a vanished Job failed
# --------------------------------------------------------------------------- #


async def test_reaper_fails_vanished_job(tmp_path: Path) -> None:
    store = await _make_store(tmp_path / "x.db")
    await store.admit("p:s3", _spawn_args("s3"), cap=2)
    await store.set_worker_ref(
        "p:s3", {"kind": "k8s-job", "namespace": "factory", "job_name": "gone"}
    )
    backend = bb.KubeJobBuildBackend(store)

    # The cluster has no such Job → reaper fails it.
    fake = _FakeBatch(existing=set())
    reaped = await backend.reap_vanished_jobs(batch=fake)
    assert reaped == ["p:s3"]

    state = await store.get_state("p:s3")
    assert state is not None
    assert state["lifecycle_state"] == "failed"
    assert "disappeared" in (state["error"] or "")


async def test_succeeded_job_is_marked_done_not_reaped(tmp_path: Path) -> None:
    """#857: the whole bug.

    The Job CANNOT write its own job-state row — ``mark_terminal`` exists only in
    the control plane and ``run.py`` has no job-state write. So a successful build
    sat "running" until ttlSecondsAfterFinished (300s) GC'd the Job, and the next
    reaper tick marked it FAILED -> human_review. Proven live on
    aifactory-demo#320/#322: correct patch, branch pushed, task escalated ~300s
    after the Job finished — exactly the TTL.

    The kubelet's verdict was already in hand on every 15s tick (the reaper reads
    the Job object) and was thrown away. Take it.
    """
    store = await _make_store(tmp_path / "done.db")
    await store.admit("p:ok", _spawn_args("ok"), cap=2)
    await store.set_worker_ref(
        "p:ok", {"kind": "k8s-job", "namespace": "factory", "job_name": "winner"}
    )
    backend = bb.KubeJobBuildBackend(store)

    # Job present AND succeeded — the state a finished build sits in for its TTL.
    fake = _FakeBatch(
        existing={"winner"}, statuses={"winner": (1, 0)}, owners={"winner": "p:ok"}
    )
    reaped = await backend.reap_vanished_jobs(batch=fake)

    assert reaped == [], "a succeeded build must not be reaped"
    state = await store.get_state("p:ok")
    assert state is not None
    assert state["lifecycle_state"] == "done", (
        "a k8s Job reporting .status.succeeded must mark the build done; leaving "
        "it running means the TTL GCs the Job and the reaper fails a GREEN build "
        f"(#857). Got: {state['lifecycle_state']}"
    )


async def test_done_build_fires_on_done_hook_once(tmp_path: Path) -> None:
    """#852: reaching ``done`` invokes the injected completion hook (once).

    The reaper's ``_done`` only writes the row. The AgentService layer injects
    ``on_done`` to release the pooled credential, drain the queue, and emit the
    completion event + TFactory handoff — without it a green packed build leaks
    its credential, stalls the queue, and never reports to CFactory/TFactory.
    Fires exactly once: ``mark_terminal`` moves the row out of ``running`` so the
    reaper never revisits it.
    """
    store = await _make_store(tmp_path / "hook.db")
    await store.admit("p:hook", _spawn_args("hook"), cap=2)
    await store.set_worker_ref(
        "p:hook", {"kind": "k8s-job", "namespace": "factory", "job_name": "winner"}
    )
    fired: list[str] = []

    async def _on_done(job_id: str) -> None:
        fired.append(job_id)

    backend = bb.KubeJobBuildBackend(store, on_done=_on_done)
    fake = _FakeBatch(
        existing={"winner"}, statuses={"winner": (1, 0)}, owners={"winner": "p:hook"}
    )
    await backend.reap_vanished_jobs(batch=fake)

    assert fired == ["p:hook"], (
        "a build reaching done must fire on_done exactly once so the credential "
        f"is released, the queue drained, and completion emitted. Got: {fired}"
    )


async def test_failed_job_is_marked_failed_from_its_own_status(tmp_path: Path) -> None:
    """#857: a Job that reports failed is failed now, not after the TTL.

    backoffLimit=0 -> one attempt, so .status.failed is unambiguous.
    """
    store = await _make_store(tmp_path / "failed.db")
    await store.admit("p:bad", _spawn_args("bad"), cap=2)
    await store.set_worker_ref(
        "p:bad", {"kind": "k8s-job", "namespace": "factory", "job_name": "loser"}
    )
    backend = bb.KubeJobBuildBackend(store)

    fake = _FakeBatch(
        existing={"loser"}, statuses={"loser": (0, 1)}, owners={"loser": "p:bad"}
    )
    reaped = await backend.reap_vanished_jobs(batch=fake)

    assert reaped == ["p:bad"]
    state = await store.get_state("p:bad")
    assert state is not None and state["lifecycle_state"] == "failed"
    assert "reported failed" in (state["error"] or "")


async def test_reaper_leaves_present_job_running(tmp_path: Path) -> None:
    store = await _make_store(tmp_path / "y.db")
    await store.admit("p:s4", _spawn_args("s4"), cap=2)
    await store.set_worker_ref(
        "p:s4", {"kind": "k8s-job", "namespace": "factory", "job_name": "live"}
    )
    backend = bb.KubeJobBuildBackend(store)

    fake = _FakeBatch(existing={"live"}, owners={"live": "p:s4"})  # Job still exists
    reaped = await backend.reap_vanished_jobs(batch=fake)
    assert reaped == []
    state = await store.get_state("p:s4")
    assert state is not None
    assert state["lifecycle_state"] == "running"


async def test_reaper_fails_present_job_past_deadline(tmp_path: Path) -> None:
    store = await _make_store(tmp_path / "z.db")
    await store.admit("p:s5", _spawn_args("s5"), cap=2)
    await store.set_worker_ref(
        "p:s5", {"kind": "k8s-job", "namespace": "factory", "job_name": "wedged"}
    )
    backend = bb.KubeJobBuildBackend(store)

    fake = _FakeBatch(
        existing={"wedged"}, owners={"wedged": "p:s5"}
    )  # present but wedged
    # now far in the future relative to updated_at → past the deadline.
    reaped = await backend.reap_vanished_jobs(
        batch=fake, now=10**12, deadline_seconds=1
    )
    assert reaped == ["p:s5"]
    state = await store.get_state("p:s5")
    assert state is not None
    assert state["lifecycle_state"] == "failed"
    assert "deadline" in (state["error"] or "")


async def test_delete_job_issues_delete(tmp_path: Path) -> None:
    store = await _make_store(tmp_path / "del.db")
    await store.admit("p:s6", _spawn_args("s6"), cap=2)
    await store.set_worker_ref(
        "p:s6", {"kind": "k8s-job", "namespace": "factory", "job_name": "k6"}
    )
    backend = bb.KubeJobBuildBackend(store)
    fake = _FakeBatch(existing={"k6"})
    assert await backend.delete_job("p:s6", batch=fake) is True
    assert fake.deleted == [("factory", "k6")]


# --------------------------------------------------------------------------- #
# 6. Pre-dispatch worktree population (#671 build-worktree defect)
# --------------------------------------------------------------------------- #
#
# The build Job co-mounts the data-PVC worktree subPath at /work, but that subPath
# was never populated — the Job saw an empty stub and run.py exited
# ``Spec '<id>' not found``. The control plane (sharing the same single-node data
# PVC) must create + populate the worktree (git worktree + the materialized spec,
# reusing the in-pod path) BEFORE the Job is created. These tests use a FAKE
# ``core.workspace`` module so no real git runs.


class _FakeWorkspaceModule:
    """Stand-in for the backend ``core.workspace`` package.

    Records the ``setup_workspace`` call and (faithfully to the real ISOLATED
    path) creates the worktree dir + copies the spec into it on disk, so a test
    can assert the populated path matches the Job's /work subPath.
    """

    class WorkspaceMode:
        ISOLATED = "isolated"
        DIRECT = "direct"

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def setup_workspace(
        self,
        project_dir: Path,
        spec_name: str,
        mode: str,
        source_spec_dir: Path | None = None,
    ) -> tuple[Path, Any, Path | None]:
        self.calls.append(
            {
                "project_dir": Path(project_dir),
                "spec_name": spec_name,
                "mode": mode,
                "source_spec_dir": source_spec_dir,
            }
        )
        # Mirror create_worktree's path layout + copy_spec_to_worktree's effect.
        worktree = Path(project_dir) / ".aifactory" / "worktrees" / "tasks" / spec_name
        localized = worktree / ".aifactory" / "specs" / spec_name
        localized.mkdir(parents=True, exist_ok=True)
        if source_spec_dir is not None and Path(source_spec_dir).exists():
            (localized / "spec.md").write_text(
                (Path(source_spec_dir) / "spec.md").read_text()
            )
        return worktree, object(), localized


def _install_fake_workspace(monkeypatch: pytest.MonkeyPatch) -> _FakeWorkspaceModule:
    fake = _FakeWorkspaceModule()
    monkeypatch.setitem(sys.modules, "core.workspace", fake)
    return fake


def _author_spec(project_path: Path, spec_id: str) -> Path:
    spec_dir = project_path / ".aifactory" / "specs" / spec_id
    spec_dir.mkdir(parents=True, exist_ok=True)
    (spec_dir / "spec.md").write_text("# spec\n")
    return spec_dir


# (test_populate_build_worktree_materializes_spec_via_inpod_path removed: the
# in-pod setup_workspace path was replaced by the self-contained clone (#671) —
# spec materialization is now covered by test_populate_builds_self_contained_repo.)


def test_populated_worktree_matches_job_work_subpath(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The path the control plane populates MUST equal the subPath the Job mounts
    # at /work — otherwise the Job still sees an empty /work.
    monkeypatch.setenv("AIFACTORY_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("AIFACTORY_SANDBOX_REPO_PVC", "aifactory-data")
    monkeypatch.setenv("AIFACTORY_IMAGE", "ghcr.io/dataseeek/aifactory:1.2.3")
    proj = _git_init_project(tmp_path)
    spec_dir = proj / ".aifactory" / "specs" / "088-feat"
    spec_dir.mkdir(parents=True)
    (spec_dir / "spec.md").write_text("# spec\n")

    populated = bb.populate_build_worktree(proj, "088-feat")
    assert populated is not None

    m = bb.build_run_py_job_manifest(
        task_id="proj-1:088-feat",
        project_path=proj,
        spec_id="088-feat",
    )
    c = m["spec"]["template"]["spec"]["containers"][0]
    work_mt = next(mt for mt in c["volumeMounts"] if mt["mountPath"] == "/work")
    # PVC subPath is data-root-relative; the populated worktree is absolute. The
    # Job mounts <data_root>/<subPath> at /work, which must be the populated path.
    assert str(tmp_path / work_mt["subPath"]) == populated


def test_populate_skips_when_outside_data_root(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A project outside the PVC root → the Job has no /work co-mount, so there is
    # nothing (and no shared PVC) to populate; population is a no-op.
    monkeypatch.setenv("AIFACTORY_DATA_ROOT", "/home/nonroot/.aifactory")
    monkeypatch.setenv("AIFACTORY_SANDBOX_REPO_PVC", "aifactory-data")
    fake = _install_fake_workspace(monkeypatch)

    project_path = tmp_path / "laptop" / "myproj"
    _author_spec(project_path, "099-feat")

    assert bb.populate_build_worktree(project_path, "099-feat") is None
    assert fake.calls == []  # never touched the in-pod path


def test_populate_raises_when_spec_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # No authored spec under the project → fail loudly BEFORE dispatch rather than
    # launch a Job that will hit the very "Spec not found" this fix prevents.
    monkeypatch.setenv("AIFACTORY_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("AIFACTORY_SANDBOX_REPO_PVC", "aifactory-data")
    _install_fake_workspace(monkeypatch)

    project_path = tmp_path / "workspaces" / "proj-9"
    project_path.mkdir(parents=True, exist_ok=True)  # no spec dir

    with pytest.raises(FileNotFoundError):
        bb.populate_build_worktree(project_path, "100-missing")


async def test_dispatch_populates_worktree_before_job_created(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # End-to-end ordering: dispatch() populates the worktree (spec present) BEFORE
    # create_namespaced_job is called. A batch fake records when the Job is created
    # and asserts the spec already exists on disk at that moment.
    monkeypatch.setenv("AIFACTORY_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("AIFACTORY_SANDBOX_REPO_PVC", "aifactory-data")
    proj = _git_init_project(tmp_path)
    spec_dir = proj / ".aifactory" / "specs" / "110-feat"
    spec_dir.mkdir(parents=True)
    (spec_dir / "spec.md").write_text("# spec\n")

    spec_in_worktree = (
        proj
        / ".aifactory"
        / "worktrees"
        / "builds"  # the build clone, not the task worktree (#1467)
        / "110-feat"
        / ".aifactory"
        / "specs"
        / "110-feat"
        / "spec.md"
    )

    class _OrderingBatch(_FakeBatch):
        def __init__(self) -> None:
            super().__init__()
            self.spec_present_at_create: bool | None = None

        async def create_namespaced_job(self, namespace: str, manifest: dict) -> None:
            # The worktree MUST already be populated by the time the Job is born.
            self.spec_present_at_create = spec_in_worktree.exists()
            await super().create_namespaced_job(namespace, manifest)

    store = await _make_store(tmp_path / "ord.db")
    await store.admit("proj-1:110-feat", _spawn_args("110-feat"), cap=2)
    backend = bb.KubeJobBuildBackend(store)
    fake = _OrderingBatch()

    await backend.dispatch(
        task_id="proj-1:110-feat",
        project_path=proj,
        spec_id="110-feat",
        batch=fake,
    )

    assert fake.spec_present_at_create is True
    assert spec_in_worktree.exists()


# --------------------------------------------------------------------------- #
# 5. File-auth CLI credential seeding (#690)
# --------------------------------------------------------------------------- #


def _seed_env(monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("AIFACTORY_DATA_ROOT", _DATA_ROOT)
    monkeypatch.setenv("AIFACTORY_IMAGE", "ghcr.io/dataseeek/aifactory:1.2.3")
    monkeypatch.delenv("AIFACTORY_BUILD_IMAGE", raising=False)
    return Path(_DATA_ROOT) / "workspaces" / "proj-1"


def test_seed_creds_off_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    # No AIFACTORY_CLI_CREDS_SECRET → env-auth-only path unchanged: no seed-creds
    # initContainer, no cc-* volumes. Since #1621 there is no install-clis
    # initContainer either, so the pod has none at all.
    monkeypatch.delenv("AIFACTORY_CLI_CREDS_SECRET", raising=False)
    project_path = _seed_env(monkeypatch)
    m = bb.build_run_py_job_manifest(
        task_id="proj-1:s", project_path=project_path, spec_id="s"
    )
    pod = m["spec"]["template"]["spec"]
    init_names = {c["name"] for c in pod.get("initContainers", [])}
    assert init_names == set()
    vol_names = {v["name"] for v in pod.get("volumes", [])}
    assert "cli-creds" not in vol_names
    assert "cc-claude" not in vol_names


def test_seed_creds_injected_when_secret_configured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AIFACTORY_CLI_CREDS_SECRET", "factory-cli-creds")
    project_path = _seed_env(monkeypatch)
    m = bb.build_run_py_job_manifest(
        task_id="proj-1:s", project_path=project_path, spec_id="s"
    )
    pod = m["spec"]["template"]["spec"]

    # seed-creds initContainer present, busybox, mounts the secret at /seed.
    init = next(c for c in pod["initContainers"] if c["name"] == "seed-creds")
    assert init["image"].startswith("busybox")
    seed_mount = next(mt for mt in init["volumeMounts"] if mt["name"] == "cli-creds")
    assert seed_mount["mountPath"] == "/seed"
    assert seed_mount.get("readOnly") is True
    # cp's the run's provider file into HOME (default phases: claude only,
    # #2025), tolerant of a partial secret.
    script = init["args"][0]
    assert "/seed/claude-credentials.json" in script
    assert "|| true" in script  # never aborts on a missing provider file

    # cli-creds secret volume points at the configured secret.
    cli = next(v for v in pod["volumes"] if v["name"] == "cli-creds")
    assert cli["secret"]["secretName"] == "factory-cli-creds"

    # The build container mounts the seeded home dirs (so the CLIs find creds).
    build_mounts = {mt["mountPath"] for mt in pod["containers"][0]["volumeMounts"]}
    assert {
        "/home/nonroot/.claude",
        "/home/nonroot/.codex",
        "/home/nonroot/.gemini",
        "/home/nonroot/.config",
    } <= build_mounts


_ALL_CRED_KEYS = {
    "claude": "claude-credentials.json",
    "codex": "codex-auth.json",
    "copilot": "copilot-apps.json",
    "antigravity": "gemini-oauth_creds.json",
}


@pytest.mark.parametrize(
    ("phase_models", "expected"),
    [
        (None, {"claude"}),  # defaults: opus/sonnet
        ({"coding": "gpt-5.3-codex"}, {"claude", "codex"}),
        ({"coding": "copilot:gpt-5"}, {"claude", "copilot"}),
        ({"coding": "gemini-3-pro"}, {"claude", "antigravity"}),
        (
            dict.fromkeys(
                ("spec", "planning", "coding", "qa", "qa_fixer"), "ollama:qwen3:14b"
            ),
            {"claude"},  # #2047: claude is always an enabled failover target
        ),
        (
            {
                "spec": "codex",
                "planning": "codex",
                "coding": "gemini-3-pro",
                "qa": "copilot:gpt-5",
                "qa_fixer": "ollama:x",
            },
            {"claude", "codex", "antigravity", "copilot"},
        ),
    ],
)
def test_build_job_seeds_only_logins_for_the_runs_providers(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    phase_models: dict[str, str] | None,
    expected: set[str],
) -> None:
    # #2025: the Job gets only the CLI logins its phase models resolve to.
    monkeypatch.setenv("AIFACTORY_CLI_CREDS_SECRET", "factory-cli-creds")
    monkeypatch.delenv("AIFACTORY_FALLBACK_MODEL", raising=False)
    _seed_env(monkeypatch)
    spec_dir = bb.spec_dir_for(tmp_path, "s")
    spec_dir.mkdir(parents=True)
    if phase_models:
        (spec_dir / "task_metadata.json").write_text(
            json.dumps({"phaseModels": phase_models})
        )
    m = bb.build_run_py_job_manifest(
        task_id="proj-1:s", project_path=tmp_path, spec_id="s"
    )
    init = next(
        c
        for c in m["spec"]["template"]["spec"]["initContainers"]
        if c["name"] == "seed-creds"
    )
    script = init["args"][0]
    for provider, key in _ALL_CRED_KEYS.items():
        assert (f"/seed/{key}" in script) is (provider in expected), (provider, script)


# --------------------------------------------------------------------------- #
# 6. Provider CLI provisioning on the build Job (#777)
# --------------------------------------------------------------------------- #


def test_build_job_pod_hardening(monkeypatch: pytest.MonkeyPatch) -> None:
    # #812 (Factory#274 compensating controls): the Job pod pins runAsNonRoot +
    # RuntimeDefault seccomp, every container drops all capabilities and forbids
    # privilege escalation, and the pod carries the factory.io/kind=task label
    # the chart's per-task NetworkPolicy selects. The injected initContainers
    # (busybox / node images default to root) must each pin a non-root uid or
    # the kubelet rejects the pod under runAsNonRoot.
    monkeypatch.setenv("AIFACTORY_CLI_CREDS_SECRET", "factory-cli-creds")
    project_path = _seed_env(monkeypatch)
    m = bb.build_run_py_job_manifest(
        task_id="proj-1:s", project_path=project_path, spec_id="s"
    )
    tpl = m["spec"]["template"]
    assert tpl["metadata"]["labels"]["factory.io/kind"] == "task"
    pod = tpl["spec"]
    assert pod["securityContext"] == {
        "runAsNonRoot": True,
        "runAsUser": 65532,
        "seccompProfile": {"type": "RuntimeDefault"},
    }
    assert pod["containers"][0]["securityContext"] == {
        "allowPrivilegeEscalation": False,
        "capabilities": {"drop": ["ALL"]},
    }
    by_name = {c["name"]: c for c in pod["initContainers"]}
    # #1621 removed install-clis (uid 1000); seed-creds is the only one left.
    for name, uid in (("seed-creds", 65532),):
        sc = by_name[name]["securityContext"]
        assert sc["runAsUser"] == uid
        assert sc["allowPrivilegeEscalation"] is False
        assert sc["capabilities"] == {"drop": ["ALL"]}


def test_build_job_pins_a_numeric_uid_not_just_runasnonroot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#848: runAsNonRoot WITHOUT runAsUser kills every build Job.

    The build image declares `USER nonroot` — a NAME. The kubelet cannot verify a
    name is non-root, so it refuses the container outright:

        container has runAsNonRoot and image has non-numeric user (nonroot),
        cannot verify user is non-root
        reason: CreateContainerConfigError

    Observed live: 342 retries over 76 minutes, zero code written, while the task
    sat "in_progress". The initContainers already pinned numeric uids (busybox /
    node default to root) — which is exactly why THEY started and the task
    container did not.

    65532 is the uid `id` reports in the build image, and the uid the control
    plane creates worktree files as, so this pins what was already true rather
    than changing ownership.
    """
    monkeypatch.setenv("AIFACTORY_CLI_CREDS_SECRET", "factory-cli-creds")
    project_path = _seed_env(monkeypatch)
    m = bb.build_run_py_job_manifest(
        task_id="proj-1:s", project_path=project_path, spec_id="s"
    )
    sc = m["spec"]["template"]["spec"]["securityContext"]
    assert sc.get("runAsNonRoot") is True, sc
    assert sc.get("runAsUser") == 65532, (
        "runAsNonRoot without a numeric runAsUser cannot be verified against the "
        f"image's `USER nonroot` name — every build Job dies unstarted. Got: {sc}"
    )


# --------------------------------------------------------------------------- #

import subprocess as _sp  # noqa: E402


def _git_init_project(root: Path) -> Path:
    proj = root / "workspaces" / "proj-1"
    proj.mkdir(parents=True)

    def g(*a: str) -> None:
        _sp.run(
            ["git", "-C", str(proj), *a], check=True, capture_output=True, text=True
        )

    g("init", "-b", "main")
    g("config", "user.email", "t@example.com")
    g("config", "user.name", "Test")
    (proj / "README.md").write_text("hi\n")
    g("add", "-A")
    g("commit", "-m", "init")
    g("remote", "add", "origin", "https://github.com/acme/proj.git")
    return proj


@pytest.mark.parametrize("checkpoint", ["absent", "present", "missing_ref"])
async def test_dispatch_question_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, checkpoint: str
) -> None:
    monkeypatch.setenv("AIFACTORY_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("AIFACTORY_SANDBOX_REPO_PVC", "aifactory-data")
    monkeypatch.setattr(bb, "_maybe_pack_workspace", lambda *_a, **_kw: None)
    project = _git_init_project(tmp_path)
    remote = tmp_path / "origin.git"
    spec_id = "042-resume"
    branch = f"aifactory/{spec_id}"
    remote_ref = f"refs/remotes/origin/{branch}"
    spec_dir = _author_spec(project, spec_id)

    def git(cwd: Path, *args: str) -> str:
        return _sp.check_output(  # noqa: S603 - fixed test git commands
            ["git", *args],  # noqa: S607
            cwd=cwd,
            text=True,
        ).strip()

    git(tmp_path, "init", "--bare", "-b", "main", str(remote))
    git(project, "remote", "set-url", "origin", str(remote))
    git(project, "push", "origin", "main")
    if checkpoint != "absent":
        (spec_dir / "questions").mkdir()
        (spec_dir / "questions" / "q-123456789abc.json").write_text("{}")
    wip = ""
    if checkpoint != "missing_ref":
        git(project, "switch", "-c", branch)
        git(project, "commit", "--allow-empty", "-m", "WIP checkpoint")
        wip = git(project, "rev-parse", "HEAD")
        git(project, "push", str(remote), branch)
        git(project, "switch", "main")
        git(project, "branch", "-D", branch)

    task_id = f"proj-1:{spec_id}"
    store = await _make_store(tmp_path / "resume.db")
    await store.admit(task_id, _spawn_args(spec_id), cap=2)
    backend = bb.KubeJobBuildBackend(store)
    batch = _FakeBatch()
    dispatch = backend.dispatch(
        task_id=task_id, project_path=project, spec_id=spec_id, batch=batch
    )
    if checkpoint == "missing_ref":
        with pytest.raises(bb.BuildBackendUnavailableError, match="fetch question WIP"):
            await dispatch
        assert not batch.created
        return

    await dispatch
    clone = project / ".aifactory" / "worktrees" / "builds" / spec_id
    assert git(clone, "branch", "--show-current") == "main"
    assert not git(clone, "branch", "--list", branch)
    assert git(clone, "for-each-ref", "--format=%(objectname)", remote_ref) == (
        wip if checkpoint == "present" else ""
    )
    _, manifest = batch.created[0]
    containers = manifest["spec"]["template"]["spec"]["containers"]
    env = {entry["name"]: entry.get("value") for entry in containers[0]["env"]}
    assert env["AIFACTORY_TASK_QUESTION_COUNT"] == (
        "1" if checkpoint == "present" else "0"
    )


def test_populate_builds_self_contained_repo(monkeypatch, tmp_path):
    # #671: the dispatched build Job's /work must be a STANDALONE repo (real .git
    # dir + GitHub origin + task branch + spec), not a linked git worktree whose
    # .git points at the unmounted project repo.
    monkeypatch.setenv("AIFACTORY_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("AIFACTORY_SANDBOX_REPO_PVC", "aifactory-data")
    proj = _git_init_project(tmp_path)
    spec_dir = proj / ".aifactory" / "specs" / "042-go"
    spec_dir.mkdir(parents=True)
    (spec_dir / "spec.md").write_text("# spec\n")

    wt = bb.populate_build_worktree(proj, "042-go")
    assert wt is not None
    wtp = Path(wt)

    # Real .git DIRECTORY — not a linked-worktree `.git` file (the #671 defect).
    assert (wtp / ".git").is_dir()
    # /work stays on the BASE branch (#716): run.py creates the aifactory/<spec>
    # worktree+branch itself in-Job. Pre-checking it out would make run.py's
    # `git worktree add -b` fail ("branch already exists").
    head = _sp.run(
        ["git", "-C", str(wtp), "rev-parse", "--abbrev-ref", "HEAD"],
        capture_output=True,
        text=True,
    ).stdout.strip()
    assert head == "main"
    # origin points at the REAL GitHub remote (for the PR-endgame push), not the
    # local clone source (unreachable from the Job pod).
    origin = _sp.run(
        ["git", "-C", str(wtp), "remote", "get-url", "origin"],
        capture_output=True,
        text=True,
    ).stdout.strip()
    assert origin == "https://github.com/acme/proj.git"
    # The spec is materialized into the working tree.
    assert (wtp / ".aifactory" / "specs" / "042-go" / "spec.md").exists()


def test_populate_fetches_approved_source_branch(monkeypatch, tmp_path):
    monkeypatch.setenv("AIFACTORY_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("AIFACTORY_SANDBOX_REPO_PVC", "aifactory-data")
    proj = _git_init_project(tmp_path)
    remote = tmp_path / "remote.git"
    _sp.run(["git", "init", "--bare", "-q", str(remote)], check=True)

    def g(*args: str) -> str:
        return _sp.run(
            ["git", "-C", str(proj), *args],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    g("remote", "set-url", "origin", str(remote))
    g("push", "origin", "main")
    g("checkout", "-q", "-b", "factory/2172-approved")
    (proj / "plan").mkdir()
    (proj / "plan" / "approved.md").write_text("approved\n")
    g("add", "-A")
    g("commit", "-qm", "approved")
    approved = g("rev-parse", "HEAD")
    g("push", "origin", "factory/2172-approved")
    g("checkout", "-q", "main")
    spec_dir = proj / ".aifactory" / "specs" / "042-go"
    spec_dir.mkdir(parents=True)
    (spec_dir / "task_metadata.json").write_text(
        json.dumps(
            {
                "base_branch": "main",
                "source_branch": "factory/2172-approved",
                "approved_head_sha": approved,
            }
        )
    )

    wt = Path(bb.populate_build_worktree(proj, "042-go"))
    assert (
        bb._git_out(["-C", str(wt), "rev-parse", "origin/factory/2172-approved"])
        == approved
    )
    assert (spec_dir / ".task_branch").read_text().strip() == "factory/2172-approved"
    assert bb._git_out(["-C", str(wt), "rev-parse", "--abbrev-ref", "HEAD"]) == "main"


def test_populate_skips_when_outside_data_pvc(monkeypatch, tmp_path):
    # Outside the data PVC (laptop/dev) → no /work co-mount → nothing to populate.
    monkeypatch.setenv("AIFACTORY_DATA_ROOT", str(tmp_path / "elsewhere"))
    monkeypatch.setenv("AIFACTORY_SANDBOX_REPO_PVC", "aifactory-data")
    proj = _git_init_project(tmp_path)
    assert bb.populate_build_worktree(proj, "042-go") is None


def test_populate_refreshes_stale_base_to_remote_head(monkeypatch, tmp_path):
    # #960: the registered workspace clone is cloned-once then reused, so its local
    # base branch lags the real default branch. The build clone must be advanced to
    # the REMOTE base head before run.py cuts the task worktree — otherwise builds
    # run against stale source. Real-git integration test with a reachable origin.
    monkeypatch.setenv("AIFACTORY_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("AIFACTORY_SANDBOX_REPO_PVC", "aifactory-data")

    def g(cwd: Path, *a: str) -> str:
        return _sp.run(
            ["git", "-C", str(cwd), *a], check=True, capture_output=True, text=True
        ).stdout.strip()

    # A bare repo acts as the real "GitHub" origin (reachable, unlike acme/proj).
    remote = tmp_path / "remote.git"
    _sp.run(["git", "init", "--bare", "-b", "main", str(remote)], check=True)

    # The registered workspace clone: commit A, pushed, then PINNED here (stale).
    proj = tmp_path / "workspaces" / "proj-1"
    proj.mkdir(parents=True)
    g(proj, "init", "-b", "main")
    g(proj, "config", "user.email", "t@example.com")
    g(proj, "config", "user.name", "Test")
    g(proj, "remote", "add", "origin", str(remote))
    (proj / "README.md").write_text("A\n")
    g(proj, "add", "-A")
    g(proj, "commit", "-m", "A")
    g(proj, "push", "-u", "origin", "main")
    stale = g(proj, "rev-parse", "HEAD")

    # The remote default branch advances to commit B — the workspace clone does NOT
    # (it is never re-fetched), reproducing the stale-clone bug.
    up = tmp_path / "upstream"
    g(tmp_path, "clone", str(remote), str(up))
    g(up, "config", "user.email", "t@example.com")
    g(up, "config", "user.name", "Test")
    (up / "README.md").write_text("B\n")
    g(up, "add", "-A")
    g(up, "commit", "-m", "B")
    g(up, "push", "origin", "main")
    fresh = g(up, "rev-parse", "HEAD")
    assert stale != fresh
    assert g(proj, "rev-parse", "HEAD") == stale  # workspace clone still stale

    spec_dir = proj / ".aifactory" / "specs" / "042-go"
    spec_dir.mkdir(parents=True)
    (spec_dir / "spec.md").write_text("# spec\n")

    wt = bb.populate_build_worktree(proj, "042-go")
    assert wt is not None
    wtp = Path(wt)

    # The build clone was fast-forwarded to the REMOTE head, not the stale pin.
    assert g(wtp, "rev-parse", "HEAD") == fresh
    assert (wtp / "README.md").read_text() == "B\n"
    # Still on the base branch (#716) so run.py's own `git worktree add -b` works.
    assert g(wtp, "rev-parse", "--abbrev-ref", "HEAD") == "main"


def test_populate_degrades_gracefully_when_remote_unreachable(monkeypatch, tmp_path):
    # #960: a fetch failure (offline/auth) must NOT crash dispatch — the build
    # degrades to the stale-but-working local base. _git_init_project sets origin to
    # an unreachable https URL, so the refresh fetch fails and is swallowed.
    monkeypatch.setenv("AIFACTORY_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("AIFACTORY_SANDBOX_REPO_PVC", "aifactory-data")
    proj = _git_init_project(tmp_path)
    spec_dir = proj / ".aifactory" / "specs" / "042-go"
    spec_dir.mkdir(parents=True)
    (spec_dir / "spec.md").write_text("# spec\n")

    wt = bb.populate_build_worktree(proj, "042-go")
    assert wt is not None
    assert (Path(wt) / ".git").is_dir()  # dispatch still produced a usable clone


# --------------------------------------------------------------------------- #
# 7. RFC-0017 Stage E (#190): JobSpec.workspace_uri -> WORKSPACE_URI env
# --------------------------------------------------------------------------- #


def test_jobspec_workspace_uri_emits_env() -> None:
    from core.job_dispatch import JobSpec, build_job_manifest

    m = build_job_manifest(
        JobSpec(
            service="aifactory",
            job_id="p:s",
            commands=["echo hi"],
            workspace_uri="s3://factory-artifacts/aifactory/1/p/workspace.tar.gz",
        )
    )
    env = {
        e["name"]: e.get("value")
        for e in m["spec"]["template"]["spec"]["containers"][0]["env"]
    }
    assert (
        env["WORKSPACE_URI"] == "s3://factory-artifacts/aifactory/1/p/workspace.tar.gz"
    )


def test_jobspec_no_workspace_uri_omits_env() -> None:
    from core.job_dispatch import JobSpec, build_job_manifest

    m = build_job_manifest(
        JobSpec(service="aifactory", job_id="p:s", commands=["echo hi"])
    )
    names = {e["name"] for e in m["spec"]["template"]["spec"]["containers"][0]["env"]}
    assert "WORKSPACE_URI" not in names  # default None → single-node path unchanged


# --------------------------------------------------------------------------- #
# 8. RFC-0017 Stage E (#190) producer: build_backend packs the worktree +
#    sets workspace_uri, gated by AIFACTORY_PACK_WORKSPACE (default OFF).
# --------------------------------------------------------------------------- #


def test_maybe_pack_workspace_off_by_default(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Flag unset → producer is inert: no pack, no URI, co-mount path unchanged.
    monkeypatch.delenv("AIFACTORY_PACK_WORKSPACE", raising=False)
    src = tmp_path / "wt"
    src.mkdir()
    assert (
        bb._maybe_pack_workspace(str(src), task_id="p:s", correlation_key="1") is None
    )


def test_maybe_pack_workspace_none_worktree_returns_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Even ON, a None worktree (outside the data PVC) has nothing to pack.
    monkeypatch.setenv("AIFACTORY_PACK_WORKSPACE", "1")
    assert bb._maybe_pack_workspace(None, task_id="p:s", correlation_key="1") is None


def test_maybe_pack_workspace_on_packs_and_returns_uri(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # ON + a real worktree → pack to the in-memory fake S3 and return the
    # canonical workspace-archive URI (apis/concurrency-conventions.md §2 layout).
    import core.artifact_store as a_s

    # Use the in-memory transport so no boto3 / S3 / MinIO is needed.
    monkeypatch.setattr(a_s.ArtifactStore, "_client", lambda self: a_s._FakeS3())
    monkeypatch.setenv("AIFACTORY_PACK_WORKSPACE", "1")
    monkeypatch.delenv("S3_BUCKET", raising=False)  # → DEFAULT_BUCKET

    src = tmp_path / "wt"
    (src / "pkg").mkdir(parents=True)
    (src / "main.py").write_text("print('hi')\n")

    uri = bb._maybe_pack_workspace(
        str(src), task_id="proj-1:042-go", correlation_key="482"
    )
    assert uri == (
        "s3://factory-artifacts/aifactory/482/proj-1:042-go/workspace/"
        f"{a_s.WORKSPACE_ARCHIVE}"
    )


def test_maybe_pack_workspace_swallows_pack_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # A pack/object-store error must NEVER break dispatch: it is logged and the
    # caller falls back to the /work co-mount (returns None).
    import core.artifact_store as a_s

    def _boom(*_a: object, **_k: object) -> str:
        raise RuntimeError("s3 down")

    monkeypatch.setattr(a_s, "pack_workspace", _boom)
    monkeypatch.setenv("AIFACTORY_PACK_WORKSPACE", "1")
    src = tmp_path / "wt"
    src.mkdir()
    assert (
        bb._maybe_pack_workspace(str(src), task_id="p:s", correlation_key="1") is None
    )


def test_manifest_includes_workspace_uri_when_packed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The producer threads the packed URI onto the manifest → WORKSPACE_URI env,
    # so the Job-side consumer (later slice) can unpack it into /work.
    monkeypatch.setenv("AIFACTORY_DATA_ROOT", _DATA_ROOT)
    monkeypatch.setenv("AIFACTORY_IMAGE", "ghcr.io/dataseeek/aifactory:1.2.3")
    uri = (
        "s3://factory-artifacts/aifactory/482/proj-1:042-go/workspace/workspace.tar.gz"
    )
    m = bb.build_run_py_job_manifest(
        task_id="proj-1:042-go",
        project_path=Path(_DATA_ROOT) / "workspaces" / "proj-1",
        spec_id="042-go",
        correlation_key=482,
        workspace_uri=uri,
    )
    env = {
        e["name"]: e.get("value")
        for e in m["spec"]["template"]["spec"]["containers"][0]["env"]
    }
    assert env["WORKSPACE_URI"] == uri


# --------------------------------------------------------------------------- #
# 9. RFC-0017 Stage E (#190) slice 5: a packed-workspace Job (workspace_uri set)
#    drops the RWO /work worktree co-mount so it is no longer node-pinned. The
#    default (unpacked) path keeps the co-mount unchanged.
# --------------------------------------------------------------------------- #


def test_manifest_packed_workspace_drops_work_comount(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # repo_pvc IS configured and the project lives inside the data PVC, so on the
    # default path this Job WOULD co-mount the worktree at /work via an RWO PVC
    # subPath. With workspace_uri set the RWO co-mount must be REPLACED by a
    # writable, node-local emptyDir at /work: the consumer unpacks WORKSPACE_URI
    # into /work at startup (so /work must be writable by the nonroot Job — an
    # image dir is root-owned → PermissionError), and an emptyDir (not a PVC)
    # keeps the Job node-agnostic, which is the whole point of the handoff.
    monkeypatch.setenv("AIFACTORY_SANDBOX_REPO_PVC", "aifactory-data")
    monkeypatch.delenv("AIFACTORY_NIX_STORE_PVC", raising=False)
    monkeypatch.setenv("AIFACTORY_DATA_ROOT", _DATA_ROOT)
    monkeypatch.setenv("AIFACTORY_IMAGE", "ghcr.io/dataseeek/aifactory:1.2.3")
    uri = (
        "s3://factory-artifacts/aifactory/482/proj-1:042-go/workspace/workspace.tar.gz"
    )
    m = bb.build_run_py_job_manifest(
        task_id="proj-1:042-go",
        project_path=Path(_DATA_ROOT) / "workspaces" / "proj-1",
        spec_id="042-go",
        correlation_key=482,
        workspace_uri=uri,
    )
    pod = m["spec"]["template"]["spec"]
    c = pod["containers"][0]
    work_mt = next(mt for mt in c["volumeMounts"] if mt["mountPath"] == "/work")
    # writable unpack target, NOT an RWO worktree co-mount: no subPath
    assert "subPath" not in work_mt
    work_vol = next(v for v in pod["volumes"] if v["name"] == "work")
    assert "emptyDir" in work_vol  # node-local + writable → not node-pinned
    assert "persistentVolumeClaim" not in work_vol  # the RWO pin is gone
    assert c["workingDir"] == "/work"
    env = {e["name"]: e.get("value") for e in c["env"]}
    assert env["WORKSPACE_URI"] == uri  # consumer unpacks /work from this


def test_manifest_default_keeps_work_comount(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The contrast / regression guard: SAME repo_pvc + in-PVC project, but NO
    # workspace_uri → the #671 /work co-mount path is unchanged.
    monkeypatch.setenv("AIFACTORY_SANDBOX_REPO_PVC", "aifactory-data")
    monkeypatch.delenv("AIFACTORY_NIX_STORE_PVC", raising=False)
    monkeypatch.setenv("AIFACTORY_DATA_ROOT", _DATA_ROOT)
    monkeypatch.setenv("AIFACTORY_IMAGE", "ghcr.io/dataseeek/aifactory:1.2.3")
    m = bb.build_run_py_job_manifest(
        task_id="proj-1:042-go",
        project_path=Path(_DATA_ROOT) / "workspaces" / "proj-1",
        spec_id="042-go",
        correlation_key=482,
    )
    c = m["spec"]["template"]["spec"]["containers"][0]
    work_mt = next(mt for mt in c["volumeMounts"] if mt["mountPath"] == "/work")
    assert work_mt["subPath"] == (
        "workspaces/proj-1/.aifactory/worktrees/builds/042-go"
    )
    env_names = {e["name"] for e in c["env"]}
    assert "WORKSPACE_URI" not in env_names  # default → no unpack


# --------------------------------------------------------------------------- #
# 10. #1736: the build Job never mounts the nix-store PVC (it was unseeded: no
#     /nix/var db). Gates mount it, seeded, via kube_sandbox.
# --------------------------------------------------------------------------- #


def _nix_store_present(manifest: dict) -> tuple[bool, bool]:
    """Return (volume_present, mount_present) for the nix-store warm cache."""
    pod = manifest["spec"]["template"]["spec"]
    vol = any(v["name"] == "nix-store" for v in pod.get("volumes", []))
    c = pod["containers"][0]
    mt = any(m["mountPath"] == "/nix/store" for m in c.get("volumeMounts", []))
    return vol, mt


@pytest.mark.parametrize("packed", [True, False])
@pytest.mark.parametrize("flag", [True, False])
def test_build_job_never_mounts_nix_store(
    monkeypatch: pytest.MonkeyPatch, packed: bool, flag: bool
) -> None:
    monkeypatch.setenv("AIFACTORY_SANDBOX_REPO_PVC", "aifactory-data")
    monkeypatch.setenv("AIFACTORY_NIX_STORE_PVC", "aifactory-nix-store")
    monkeypatch.setenv("AIFACTORY_DATA_ROOT", _DATA_ROOT)
    monkeypatch.setenv("AIFACTORY_IMAGE", "ghcr.io/dataseeek/aifactory:1.2.3")
    if flag:
        monkeypatch.setenv("AIFACTORY_PACKED_NIX_IN_IMAGE", "1")
    else:
        monkeypatch.delenv("AIFACTORY_PACKED_NIX_IN_IMAGE", raising=False)
    kwargs: dict = {}
    if packed:
        kwargs["workspace_uri"] = (
            "s3://factory-artifacts/aifactory/482/proj-1:042-go/workspace/workspace.tar.gz"
        )
    m = bb.build_run_py_job_manifest(
        task_id="proj-1:042-go",
        project_path=Path(_DATA_ROOT) / "workspaces" / "proj-1",
        spec_id="042-go",
        correlation_key=482,
        **kwargs,
    )
    assert _nix_store_present(m) == (False, False)


def test_manifest_stop_after_planning_adds_run_py_flag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Regression for the dropped-flag defect: the kubejob backend used to ignore
    # stop_after_planning, so a planning-only request silently ran the full build
    # (coder + QA + PR). The flag must reach the Job's run.py argv.
    monkeypatch.setenv("AIFACTORY_SANDBOX_REPO_PVC", "aifactory-data")
    monkeypatch.setenv("AIFACTORY_DATA_ROOT", _DATA_ROOT)
    monkeypatch.setenv("AIFACTORY_IMAGE", "ghcr.io/dataseeek/aifactory:1.2.3")
    m = bb.build_run_py_job_manifest(
        task_id="proj-1:042-go",
        project_path=Path(_DATA_ROOT) / "workspaces" / "proj-1",
        spec_id="042-go",
        correlation_key=482,
        stop_after_planning=True,
    )
    cmd = m["spec"]["template"]["spec"]["containers"][0]["command"][2]
    assert "--stop-after-planning" in cmd


def test_manifest_default_omits_stop_after_planning_flag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Contrast guard: a normal full build must NOT carry the flag.
    monkeypatch.setenv("AIFACTORY_SANDBOX_REPO_PVC", "aifactory-data")
    monkeypatch.setenv("AIFACTORY_DATA_ROOT", _DATA_ROOT)
    monkeypatch.setenv("AIFACTORY_IMAGE", "ghcr.io/dataseeek/aifactory:1.2.3")
    m = bb.build_run_py_job_manifest(
        task_id="proj-1:042-go",
        project_path=Path(_DATA_ROOT) / "workspaces" / "proj-1",
        spec_id="042-go",
        correlation_key=482,
    )
    cmd = m["spec"]["template"]["spec"]["containers"][0]["command"][2]
    assert "--stop-after-planning" not in cmd


def _parallel_cmd(monkeypatch: pytest.MonkeyPatch, **kwargs: object) -> str:
    """The dispatched Job's run.py command line for the given execution opts."""
    monkeypatch.setenv("AIFACTORY_SANDBOX_REPO_PVC", "aifactory-data")
    monkeypatch.setenv("AIFACTORY_DATA_ROOT", _DATA_ROOT)
    monkeypatch.setenv("AIFACTORY_IMAGE", "ghcr.io/dataseeek/aifactory:1.2.3")
    m = bb.build_run_py_job_manifest(
        task_id="proj-1:042-go",
        project_path=Path(_DATA_ROOT) / "workspaces" / "proj-1",
        spec_id="042-go",
        correlation_key=482,
        **kwargs,  # type: ignore[arg-type]
    )
    cmd: str = m["spec"]["template"]["spec"]["containers"][0]["command"][2]
    return cmd


def test_manifest_parallel_reaches_run_py_argv(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # #914 THE SEAM: this is the assertion whose absence was the whole bug.
    # task_metadata said "parallel": true and every layer above resolved it
    # correctly, but the Job's argv never carried --parallel, so the #376 wave
    # harness never ran on the cluster (kubejob is the live default since #671).
    cmd = _parallel_cmd(monkeypatch, parallel=True, workers=4)
    assert "--parallel" in cmd
    assert "--workers 4" in cmd


def test_manifest_parallel_without_workers_omits_worker_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # workers unset -> --parallel alone; run.py applies its own default.
    cmd = _parallel_cmd(monkeypatch, parallel=True)
    assert "--parallel" in cmd
    assert "--workers" not in cmd


def test_manifest_explicit_serial_omits_parallel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # An explicit parallel=False must still produce a serial build, and a
    # workers value alone must never imply --parallel.
    cmd = _parallel_cmd(monkeypatch, parallel=False, workers=4)
    assert "--parallel" not in cmd
    assert "--workers" not in cmd


def test_manifest_unspecified_parallel_omits_parallel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Contrast guard: parallel=None means "not specified" -- never coerced to
    # True. The feature stays OFF by default (#376 wave path is opt-in).
    cmd = _parallel_cmd(monkeypatch)
    assert "--parallel" not in cmd
    # Unchanged argv otherwise: the flag threading must not disturb the base
    # invocation shape (#671).
    assert "--spec 042-go --project-dir /work --auto-continue --force" in cmd


def _force_cmd(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    task_metadata: dict[str, Any] | None = None,
    requirements: dict[str, Any] | None = None,
    **kwargs: object,
) -> str:
    """The dispatched Job's run.py command line for a spec on disk.

    Materializes the spec dir the manifest builder reads
    (``<project>/.aifactory/specs/<id>``) so the --force decision is exercised
    against real task_metadata/requirements, as it is in production.
    """
    monkeypatch.setenv("AIFACTORY_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("AIFACTORY_IMAGE", "ghcr.io/dataseeek/aifactory:1.2.3")
    project_path = tmp_path / "workspaces" / "proj-1"
    spec_dir = project_path / ".aifactory" / "specs" / "042-go"
    spec_dir.mkdir(parents=True)
    if task_metadata is not None:
        (spec_dir / "task_metadata.json").write_text(json.dumps(task_metadata))
    if requirements is not None:
        (spec_dir / "requirements.json").write_text(json.dumps(requirements))
    m = bb.build_run_py_job_manifest(
        task_id="proj-1:042-go",
        project_path=project_path,
        spec_id="042-go",
        correlation_key=482,
        **kwargs,  # type: ignore[arg-type]
    )
    cmd: str = m["spec"]["template"]["spec"]["containers"][0]["command"][2]
    return cmd


def test_manifest_omits_force_when_review_required(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # #916 THE SEAM: --force was hardcoded into EVERY manifest, so this
    # assertion could not hold. The coder's own gate (which takes no ``force``
    # parameter) was the only thing keeping that harmless — wire ``force`` into
    # coder.run() and the kubejob path silently becomes a real approval bypass.
    # This test is what makes that regression loud instead of silent.
    cmd = _force_cmd(
        monkeypatch, tmp_path, task_metadata={"requireReviewBeforeCoding": True}
    )
    assert "--force" not in cmd
    # The rest of the invocation is untouched.
    assert "--spec 042-go --project-dir /work --auto-continue" in cmd


def test_manifest_includes_force_when_review_not_required(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # The common case must be unchanged: no review requirement -> --force, which
    # is what makes headless builds run unattended.
    cmd = _force_cmd(
        monkeypatch, tmp_path, task_metadata={"requireReviewBeforeCoding": False}
    )
    assert "--force" in cmd


def test_manifest_includes_force_when_caller_forces_despite_review(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # force=True is the approve_plan endpoint's "the human already approved this
    # plan" signal. It must reach the Job's argv — that is the caller intent the
    # hardcode was impersonating.
    cmd = _force_cmd(
        monkeypatch,
        tmp_path,
        task_metadata={"requireReviewBeforeCoding": True},
        force=True,
    )
    assert "--force" in cmd


def test_manifest_force_reads_requireReview_from_requirements(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # The frontend writes the flag to requirements.json; the coder reads
    # task_metadata.json. The in-pod path syncs the two before deciding, so the
    # Job path must too — otherwise a review-gated task set in the UI still
    # gets --force here.
    cmd = _force_cmd(
        monkeypatch,
        tmp_path,
        task_metadata={},
        requirements={"metadata": {"requireReviewBeforeCoding": True}},
    )
    assert "--force" not in cmd


def test_manifest_force_defaults_on_for_a_spec_with_no_metadata(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # No metadata at all -> nothing requires review -> --force, matching the
    # in-pod default. Guards against the decision failing closed and silently
    # blocking every unattended build at run.py's pre-flight gate.
    cmd = _force_cmd(monkeypatch, tmp_path)
    assert "--force" in cmd


def _manifest(monkeypatch: pytest.MonkeyPatch, **kwargs: object) -> dict[str, Any]:
    """A full dispatched-Job manifest for the given execution opts."""
    monkeypatch.setenv("AIFACTORY_SANDBOX_REPO_PVC", "aifactory-data")
    monkeypatch.setenv("AIFACTORY_DATA_ROOT", _DATA_ROOT)
    monkeypatch.setenv("AIFACTORY_IMAGE", "ghcr.io/dataseeek/aifactory:1.2.3")
    m: dict[str, Any] = bb.build_run_py_job_manifest(
        task_id="proj-1:042-go",
        project_path=Path(_DATA_ROOT) / "workspaces" / "proj-1",
        spec_id="042-go",
        correlation_key=482,
        **kwargs,  # type: ignore[arg-type]
    )
    return m


def _container_env(m: dict[str, Any]) -> dict[str, str]:
    env_list = m["spec"]["template"]["spec"]["containers"][0].get("env", [])
    return {e["name"]: e.get("value", "") for e in env_list}


def test_manifest_quick_mode_adds_skip_qa_and_quick_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # #916 remainder THE SEAM: mode="quick" resolved correctly all the way down
    # to _start_build_unit and then vanished — the Job ran the full QA pipeline
    # with the full prompts. Quick mode is BOTH halves of the in-pod behaviour:
    # --skip-qa in argv AND QUICK_MODE=true in env (prompts_pkg reads the env).
    m = _manifest(monkeypatch, mode="quick")
    cmd = m["spec"]["template"]["spec"]["containers"][0]["command"][2]
    assert "--skip-qa" in cmd
    assert _container_env(m).get("QUICK_MODE") == "true"


def test_manifest_full_or_unset_mode_omits_quick_flags(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Contrast guard: a full (or unspecified) build keeps the QA loop and never
    # carries the quick-mode env.
    for mode in ("full", None):
        m = _manifest(monkeypatch, mode=mode)
        cmd = m["spec"]["template"]["spec"]["containers"][0]["command"][2]
        assert "--skip-qa" not in cmd
        assert "QUICK_MODE" not in _container_env(m)


def test_manifest_quick_mode_keeps_caller_extra_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The QUICK_MODE merge must extend, not replace, the dispatch-provided env
    # (the pooled OAuth token travels in extra_env — dropping it kills the build).
    m = _manifest(monkeypatch, mode="quick", extra_env={"CLAUDE_CODE_OAUTH_TOKEN": "t"})
    env = _container_env(m)
    assert env.get("QUICK_MODE") == "true"
    assert env.get("CLAUDE_CODE_OAUTH_TOKEN") == "t"


def test_manifest_base_branch_reaches_run_py_argv(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # #916 remainder: the /start payload's baseBranch used to stop at
    # _start_build_unit, so run.py in the Job always auto-detected the base and
    # built from the default branch.
    cmd = _parallel_cmd(monkeypatch, base_branch="release/2.0")
    assert "--base-branch release/2.0" in cmd


def test_manifest_default_omits_base_branch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # No override -> run.py keeps its own base-branch detection, as in-pod.
    cmd = _parallel_cmd(monkeypatch)
    assert "--base-branch" not in cmd


def test_token_only_when_gates_dispatch_jobs(monkeypatch):
    """#1491: the build Job creates gate Jobs through the k8s API, which needs a
    mounted service-account token — but ONLY when gates actually route to a Job.

    Without the token `load_incluster_config()` fails and the client falls back
    to a kubeconfig that does not exist in a pod, so every gate died with
    "Invalid kube-config file. Expected key current-context".
    """
    from server.services.build_backend import _gates_dispatch_jobs

    monkeypatch.setenv("AIFACTORY_SANDBOX_IMAGE", "ghcr.io/x/runner-nix:latest")

    monkeypatch.setenv("AIFACTORY_SANDBOX_GATES", "true")
    monkeypatch.setenv("AIFACTORY_SANDBOX_BACKEND", "nixjob")
    assert _gates_dispatch_jobs() is True
    monkeypatch.setenv("AIFACTORY_SANDBOX_BACKEND", "kubejob")
    assert _gates_dispatch_jobs() is True

    # A host/docker backend dispatches nothing: no API call, so no token.
    monkeypatch.setenv("AIFACTORY_SANDBOX_BACKEND", "docker")
    assert _gates_dispatch_jobs() is False

    # Gates off, or no image → the runner never reaches a Job either.
    monkeypatch.setenv("AIFACTORY_SANDBOX_BACKEND", "nixjob")
    monkeypatch.setenv("AIFACTORY_SANDBOX_GATES", "false")
    assert _gates_dispatch_jobs() is False
    monkeypatch.setenv("AIFACTORY_SANDBOX_GATES", "true")
    monkeypatch.setenv("AIFACTORY_SANDBOX_IMAGE", "")
    assert _gates_dispatch_jobs() is False


def test_no_install_clis_initcontainer(monkeypatch: pytest.MonkeyPatch) -> None:
    """#1621: the build Job uses the CLIs its image pins, and fetches nothing.

    The initContainer npm-installed claude-code/codex/gemini-cli into a /clis
    emptyDir and prepended it to PATH, shadowing the pinned copies the Dockerfile
    already bakes — 790 MB per pod, unpinned, on the critical path of every build.
    The control plane dropped the same initContainer under #791; this is the
    build path catching up.
    """
    project_path = _seed_env(monkeypatch)
    m = bb.build_run_py_job_manifest(
        task_id="proj-1:s", project_path=project_path, spec_id="s"
    )
    pod = m["spec"]["template"]["spec"]

    assert "install-clis" not in {c["name"] for c in pod.get("initContainers", [])}
    assert "clis" not in {v["name"] for v in pod.get("volumes", [])}
    container = pod["containers"][0]
    assert "/clis" not in {mt["mountPath"] for mt in container.get("volumeMounts", [])}


def test_build_path_keeps_the_image_entries(monkeypatch: pytest.MonkeyPatch) -> None:
    """PATH is still injected, and still carries what the packed build needs.

    _inject_install_clis did two jobs and only one was removed (#1621). Dropping
    /nix/var/nix/profiles/default/bin would take `nix` off PATH and break
    `nix develop`; dropping /home/nonroot/.npm-global/bin would take the baked
    CLIs off it — the very thing this change relies on.
    """
    project_path = _seed_env(monkeypatch)
    m = bb.build_run_py_job_manifest(
        task_id="proj-1:s", project_path=project_path, spec_id="s"
    )
    container = m["spec"]["template"]["spec"]["containers"][0]
    path = next(e["value"] for e in container["env"] if e["name"] == "PATH")

    assert not path.startswith("/clis/bin")
    assert "/clis" not in path
    assert "/nix/var/nix/profiles/default/bin" in path
    assert "/home/nonroot/.npm-global/bin" in path


# --------------------------------------------------------------------------- #
# #1425: the scheduler must be able to see the resource that actually binds
# --------------------------------------------------------------------------- #


def test_build_job_declares_an_ephemeral_storage_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without this the node reports `ephemeral-storage 0 (0%)` requested and
    cannot refuse a build that would fill the disk — it discovers the problem by
    evicting pods, which on a single node means postgres and minio too.

    A LIMIT rather than a request is the point: allocatable ephemeral-storage
    (933.7 GB) overstates the real headroom (~185 GB) fivefold, because the
    node's filesystem is the host root. A request would be evaluated against the
    fiction; the limit is enforced per pod by the kubelet.
    """
    project_path = _seed_env(monkeypatch)
    m = bb.build_run_py_job_manifest(
        task_id="proj-1:s", project_path=project_path, spec_id="s"
    )
    limits = m["spec"]["template"]["spec"]["containers"][0]["resources"]["limits"]

    assert limits["ephemeral-storage"] == "4Gi"
    # cpu/memory are unchanged — this adds a key, it does not restate the others.
    assert limits["cpu"] == "2"
    assert limits["memory"] == "4Gi"


def test_ephemeral_storage_is_not_hand_written_as_a_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Kubernetes derives an equal request from a limit; the manifest must not
    set one itself, exactly as it does not for cpu/memory today."""
    project_path = _seed_env(monkeypatch)
    m = bb.build_run_py_job_manifest(
        task_id="proj-1:s", project_path=project_path, spec_id="s"
    )
    resources = m["spec"]["template"]["spec"]["containers"][0]["resources"]

    assert set(resources) == {"limits"}


def test_passthrough_never_carries_a_private_key() -> None:
    """Build Jobs use an allowlist; the GitHub App key must never join it (#1671)."""
    assert not any("PRIVATE_KEY" in v for v in bb._PASSTHROUGH_BUILD_ENV)


# Factory#1959 slice 1: the model-provider credentials a dispatched build Job
# receives. Removing one is a later gateway slice; adding one needs a decision.
# Update this set deliberately, never to make the test pass.
_PINNED_JOB_PROVIDER_CREDS = frozenset(
    {
        "ANTHROPIC_AUTH_TOKEN",
        "CLAUDE_CODE_OAUTH_TOKEN",
        "OPENAI_API_KEY",
        "OPENAI_COMPATIBLE_API_KEY",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "OLLAMA_API_KEY",
    }
)


def test_build_job_env_provider_credentials_are_pinned(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for var in (*bb._PASSTHROUGH_BUILD_ENV, "ANTHROPIC_API_KEY"):
        monkeypatch.setenv(var, "dummy")
    env = bb.build_job_env("oauth-tok")
    creds = {n for n in env if n.endswith(("_API_KEY", "_AUTH_TOKEN", "_OAUTH_TOKEN"))}
    assert creds == _PINNED_JOB_PROVIDER_CREDS


def test_cred_files_include_enabled_failover_providers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # #2047: all-claude phases still need the logins QA failover can reach.
    monkeypatch.delenv("AIFACTORY_RUNTIMES", raising=False)
    assert [k for k, _ in bb.cred_files_for_models(["sonnet"])] == [
        "claude-credentials.json"
    ]
    monkeypatch.setenv("AIFACTORY_RUNTIMES", "codex,antigravity")
    keys = {k for k, _ in bb.cred_files_for_models(["sonnet"])}
    assert keys == {
        "claude-credentials.json",
        "codex-auth.json",
        "gemini-oauth_creds.json",
    }


def test_a_job_gets_the_org_context_setting_only_when_it_is_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("AIFACTORY_ORG_CONTEXT", raising=False)
    assert "AIFACTORY_ORG_CONTEXT" not in bb.build_job_env("oauth-tok")
    monkeypatch.setenv("AIFACTORY_ORG_CONTEXT", "true")
    assert bb.build_job_env("oauth-tok")["AIFACTORY_ORG_CONTEXT"] == "true"
