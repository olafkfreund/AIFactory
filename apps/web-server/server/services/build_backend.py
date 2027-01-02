"""RFC-0016 #671 — control/execution split: run.py as a k8s Job.

The full coder loop (``run.py``) runs today as an in-pod asyncio subprocess of
the web-server (``AgentService._spawn_task_execution``). This module adds the
**opt-in** Job-dispatch path so the build can run as a per-task Kubernetes Job
instead — the web-server becomes a thin control plane, builds scale across nodes
and survive a control-plane roll.

Default OFF. The backend is selected by ``AIFACTORY_BUILD_BACKEND``:

  * ``subprocess`` (default) — today's in-pod behaviour, unchanged.
  * ``kubejob``               — dispatch a k8s Job that runs ``run.py``.

An unknown value, or ``kubejob`` without ``DATABASE_URL``, refuses agent
launches (``BuildBackendUnavailableError``, #1932) instead of running them
in-pod.

Design (apis/concurrency-conventions.md §3 + the proven ``kube_sandbox`` shape):

* Before the Job is created, the control plane POPULATES the per-task worktree
  (``populate_build_worktree`` — ``git worktree add`` + the spec materialized,
  reusing the in-pod ``core.workspace.setup_workspace`` path) at the data-PVC
  subPath the Job co-mounts at ``/work``. The control plane and the Job pod share
  the same single-node data PVC (RWO, co-mounted by subPath), so the worktree we
  write is exactly what the Job reads.

  **This describes the CO-MOUNT path only, and it is not what the fleet runs
  today (#1038).** ``core/job_dispatch.py`` co-mounts the PVC at ``/work`` only
  when ``data_pvc`` AND ``worktree_subpath`` are both set; on the packed path
  (``WORKSPACE_URI`` set, which is what runs now) ``/work`` is an **emptyDir**
  and everything written to it dies with the pod. Reading this paragraph as
  unconditional produced three wrong fixes for #1030 in a row. Check the actual
  Job before assuming:
  ``kubectl get job <j> -o jsonpath='{...volumes[?(@.name=="work")]}'`` —
  ``emptyDir={}`` means nothing written to disk survives. See
  ``docs/docs/architecture/build-output-propagation.md``. Without it the Job saw an empty stub and
  run.py exited ``Spec '<id>' not found`` (#671). The RFC-0017 #207 pack/unpack is
  the multi-node path (PVC not shared); on this shared-PVC cluster, populating
  before dispatch is correct and simplest.
* The Job manifest comes from the shared, byte-identical ``job_dispatch`` builder
  (vendored at ``core/job_dispatch.py``): the **AIFactory runtime image**
  (``_resolve_build_image`` — NOT the thin nix gate substrate, see #671 below),
  ``aifactory-sandbox`` SA, warm ``/nix/store`` PVC, the task worktree co-mounted
  at ``/work``, ``restartPolicy=Never``/``backoffLimit=0`` (a retry is a new
  attempt), TTL GC, and ``activeDeadlineSeconds``.
* The Job runs ``run.py`` for the spec (NOT wrapped in ``nix develop`` here — the
  contract's per-task env wrapping is run.py's own concern; the dispatch wraps the
  *entrypoint*, not the build commands). Because the entrypoint is a plain
  ``bash -c "python run.py …"``, the Job image MUST ship bash + python + run.py +
  the agent SDK — i.e. the aifactory image, resolved from ``AIFACTORY_BUILD_IMAGE``
  / the downward-API ``AIFACTORY_IMAGE`` (the #671 fix: the thin nix gate image
  has no bash/python on PATH outside ``nix develop`` → StartError, no logs).
  ``AIFACTORY_SANDBOX_IMAGE`` stays the thin nix image for gates and is untouched.
* The control plane reconciles a build from the **k8s Job's own status**
  (``reap_vanished_jobs`` → ``_job_outcome``): ``.status.succeeded`` → ``done``,
  ``.status.failed`` → ``failed``. ``backoffLimit: 0`` means one attempt, so the
  counts are unambiguous.

  #857 — this used to say "the Job writes its own job-state row (running →
  terminal); the control plane reconciles by polling Postgres". **That contract
  was never implemented.** ``mark_terminal`` exists only in the control plane
  (``job_state_store``); ``run.py`` has no job-state write and ``apps/backend``
  ships no code that could make one. So no build ever wrote a terminal row: the
  reaper waited out ``ttlSecondsAfterFinished`` (300s), found the Job GC'd, and
  marked every SUCCESSFUL build failed → ``human_review``. Reconciling from the
  Job object — which the reaper already fetched and discarded — needs no Job-side
  code, no ``DATABASE_URL`` in a container running agent-authored code, and no new
  build image. ``reconcile_by_poll`` still reads the durable row, which is now
  written by the control plane rather than awaited from the Job.
* Idempotent terminal reporting is keyed on (job_id, terminal-state) in the store
  (``mark_terminal`` is a harmless no-op on a second write) — so observing the
  same succeeded Job on several 15s ticks before its TTL expires is safe.
* The reaper still marks a ``running`` k8s-job row failed when its Job vanishes
  without ever being observed, or exceeds its deadline. Post-#857 that is a
  genuine anomaly (evicted / GC'd between ticks), not the everyday path.

This module keeps cluster I/O (apply/watch/delete) thin and isolated so it is
unit-testable with a mocked k8s client — no real cluster is needed for tests.
The pure manifest builder + backend selection + reconcile + reaper are all
exercised against fakes.

RFC-0017 #680: the dispatched Job's logs are now streamed Job-native into the
cockpit log stream + the rmux Live Agent Console (``build_log_stream`` +
``AgentService._start_kubejob_log_stream``), matching the in-pod path's two log
sinks. That removes the only remaining reason kubejob isn't the default. The
default flip (``AIFACTORY_BUILD_BACKEND=kubejob``, RFC-0016 #671) is now READY
pending a live validation run (a real build green Job-native with the console
intact) — deliberately NOT flipped in this change.

#777 gave the build Job an ``install-clis`` initContainer so non-``claude``
runtimes selectable via ``core/runtime_gating.py`` (``codex``,
``antigravity``/gemini) had their CLI binary on PATH, not just a valid API
credential. #1621 removed it: the Dockerfile bakes all of them at pinned
versions and the ``-nix`` build stage inherits them, so the initContainer was
re-fetching the same packages unpinned on every build and shadowing the pinned
copies. The Job now gets them from its image. See ``_inject_build_path``.
"""

from __future__ import annotations

import asyncio
import importlib
import json
import logging
import os
import secrets
import shutil
import subprocess
import time
from collections.abc import Callable, Iterable
from datetime import UTC
from http import HTTPStatus
from pathlib import Path
from typing import Any

from factory_common.logsafe import sanitize_log

from server.error_ref import InputRejectedError
from server.project_registry import resolve_project_path
from server.services.task_branch import record_branch
from server.specpath import safe_spec_component, spec_dir_for
from server.utils.subprocess_env import (
    GITHUB_KEEP,
    agent_github_token,
    child_env,
    project_github_env,
    runner_github_env,
)

from . import branch_delivery, task_control
from .task_phase import (
    _append_parallel_flags,
    _append_quick_mode_flag,
    should_pass_force,
)

_log = logging.getLogger(__name__)

# Backend selection (RFC-0016 #671). Default OFF — today's in-pod subprocess.
BACKEND_SUBPROCESS = "subprocess"
BACKEND_KUBEJOB = "kubejob"
_DEFAULT_BACKEND = BACKEND_SUBPROCESS

# Env coordinates reused from the shipped gate substrate (gate_runner.py) so the
# build Job lands on the same SA / data PVC / warm store / namespace.
_ENV_BACKEND = "AIFACTORY_BUILD_BACKEND"
# Build-Job image (#671 defect fix). The build Job runs run.py via a plain
# ``bash -c "python run.py …"`` entrypoint (nix_develop=False), so it needs an
# image that actually ships bash + python + run.py + the agent SDK — i.e. the
# AIFactory runtime image itself, NOT the thin ``factory-runner-nix`` gate
# substrate (which has no bash/python on PATH outside a ``nix develop`` shell;
# the build Job pod hits StartError on it and run.py never runs).
#
# Resolution precedence (first non-empty wins):
#   1. AIFACTORY_BUILD_IMAGE  — explicit operator override for the build Job ONLY.
#   2. AIFACTORY_IMAGE        — the running Deployment's own image ref, injected by
#                               the chart (the pod can't read its own image from
#                               the downward API, so the chart sets this to the
#                               resolved aifactory image). This makes the build
#                               Job default to the exact image the control plane
#                               runs — guaranteed python-capable.
#   3. DEFAULT_NIX_IMAGE      — last-resort fallback (logged WARNING): keeps the
#                               manifest buildable in dev/test where neither var
#                               is set. A real cluster always sets one of the
#                               above; this image cannot run the plain entrypoint.
#
# AIFACTORY_SANDBOX_IMAGE is deliberately NOT consulted here: it is shared with
# the gate substrate (gate_runner.py) and must stay the thin nix image so gates
# keep working. Repointing it would break gates; the build needs its own image.
_ENV_BUILD_IMAGE = "AIFACTORY_BUILD_IMAGE"
_ENV_RUNNING_IMAGE = "AIFACTORY_IMAGE"
_ENV_REPO_PVC = "AIFACTORY_SANDBOX_REPO_PVC"
_ENV_DATA_ROOT = "AIFACTORY_DATA_ROOT"
_ENV_NAMESPACE = "AIFACTORY_SANDBOX_NAMESPACE"
_ENV_SERVICE_ACCOUNT = "AIFACTORY_BUILD_SA"
_ENV_JOB_SERVICE_ACCOUNT = "AIFACTORY_JOB_SA"
_ENV_DEADLINE = "AIFACTORY_BUILD_DEADLINE_SECONDS"
_ENV_SWEEP_DRY_RUN = "AIFACTORY_JOB_SWEEP_DRY_RUN"
_ENV_JOB_TTL = "AIFACTORY_JOB_TTL_SECONDS"
_ENV_JOB_RETAIN_MAX = "AIFACTORY_JOB_RETAIN_MAX"
_DEFAULT_JOB_TTL_SECONDS = 300
JOB_TTL_MAX_SECONDS = 3600
_DEFAULT_JOB_RETAIN_MAX = 20
_SWEEP_GRACE_SECONDS = 600
# #2141: an admitted row has no Job until dispatch has populated and packed the
# worktree; the reaper must not read that window as "no worker ever claimed it".
_DISPATCH_GRACE_SECONDS = 300
_SWEEP_SELECTOR = "app=aifactory,factory.io/kind=task"


def sweep_dry_run() -> bool:
    # Fail closed on a typo, like stale_reaper.dry_run.
    return os.environ.get(_ENV_SWEEP_DRY_RUN, "true").strip().lower() != "false"


# Where run.py lives inside the build image. This is the SAME var the in-pod
# path resolves (config.Settings.BACKEND_PATH is bound to APP_BACKEND_PATH), so
# the Job entrypoint references the identical run.py the in-pod subprocess does
# (agent_service._spawn_task_execution: ``self.backend_path / "run.py"``). The
# build Job runs on the aifactory runtime image (#671/#685), so this env is
# present in the Job container exactly as it is in the control-plane pod.
_ENV_BACKEND_PATH = "APP_BACKEND_PATH"

# RFC-0017 Stage E (#190) — multi-node workspace handoff. When ON, the control
# plane packs the populated build worktree to object storage and sets the Job's
# ``workspace_uri`` (→ ``WORKSPACE_URI`` env); the Job unpacks it into ``/work``
# instead of relying on the RWO co-mount that pins it to one node. Default OFF:
# the #671 co-mount path is unchanged. The producer is INERT until this flag is
# set AND S3_* is provisioned, and the Job-side consumer (unpack) lands in a
# separate slice — so an emitted ``WORKSPACE_URI`` is harmless until both are on.
_ENV_PACK_WORKSPACE = "AIFACTORY_PACK_WORKSPACE"

# Defaults mirror gate_runner.py + the kube_sandbox SA.
_DEFAULT_REPO_PVC = "aifactory-data"
_DEFAULT_DATA_ROOT = "/home/nonroot/.aifactory"
_DEFAULT_NAMESPACE = "factory"
_DEFAULT_SERVICE_ACCOUNT = "aifactory-sandbox"
_DEFAULT_DEADLINE_SECONDS = 6 * 3600  # a full build is long-lived
# Default backend dir = the image's project layout (Dockerfile sets
# APP_BACKEND_PATH=/home/projects/MagesticAI/apps/backend). Only used as a
# fallback when the env is somehow unset; the image always sets it.
_DEFAULT_BACKEND_PATH = "/home/projects/MagesticAI/apps/backend"


def job_ttl_seconds() -> int:
    """ttlSecondsAfterFinished for build, spec, review and apply-correction Jobs (#2133).

    Unset keeps today's 300 s; invalid or < 1 falls back to it; above the hard
    maximum is clamped (finished pods cost node disk).
    """
    raw = os.environ.get(_ENV_JOB_TTL, "").strip()
    if not raw:
        return _DEFAULT_JOB_TTL_SECONDS
    try:
        value = int(raw)
    except ValueError:
        value = 0
    if value < 1:
        _log.warning(
            "[build_backend] %s=%r is not a positive integer; using %ds",
            _ENV_JOB_TTL,
            sanitize_log(raw),
            _DEFAULT_JOB_TTL_SECONDS,
        )
        return _DEFAULT_JOB_TTL_SECONDS
    if value > JOB_TTL_MAX_SECONDS:
        _log.warning(
            "[build_backend] %s=%d exceeds the maximum; clamped to %ds",
            _ENV_JOB_TTL,
            value,
            JOB_TTL_MAX_SECONDS,
        )
        return JOB_TTL_MAX_SECONDS
    return value


def _retain_max() -> int:
    raw = os.environ.get(_ENV_JOB_RETAIN_MAX, "").strip()
    if not raw:
        return _DEFAULT_JOB_RETAIN_MAX
    try:
        value = int(raw)
    except ValueError:
        value = 0
    if value < 1:
        _log.warning(
            "[build_backend] %s=%r is not a positive integer; using %d",
            _ENV_JOB_RETAIN_MAX,
            sanitize_log(raw),
            _DEFAULT_JOB_RETAIN_MAX,
        )
        return _DEFAULT_JOB_RETAIN_MAX
    return value


def _job_finish_time(job: Any) -> float | None:
    """Epoch the Job finished, -1.0 when finished but unstamped, None if running (#2133)."""
    status: Any = getattr(job, "status", None)
    terminal = [
        c
        for c in (getattr(status, "conditions", None) or [])
        if getattr(c, "type", None) in {"Complete", "Failed"}
        and str(getattr(c, "status", "")).lower() == "true"
    ]
    counted = bool(getattr(status, "succeeded", 0) or getattr(status, "failed", 0))
    if not (terminal or counted):
        return None
    stamps = [_to_epoch(getattr(c, "last_transition_time", None)) for c in terminal]
    stamps.append(_to_epoch(getattr(status, "completion_time", None)))
    return next((t for t in stamps if t is not None), -1.0)


# A uid precondition that failed: the Job was replaced after listing (#3922).
_HTTP_CONFLICT = 409


def _sweep_candidates(
    jobs: Any, owned: set[str], owned_ids: set[str], clock: float
) -> list[tuple[str, str]]:
    """Unowned Jobs to delete: unfinished past grace, plus finished beyond the cap (#2133)."""
    from core.job_dispatch import job_owner  # noqa: PLC0415

    orphans: list[tuple[str, str]] = []
    finished: list[tuple[float, str, str]] = []
    for job in jobs:
        meta = getattr(job, "metadata", None)
        name = getattr(meta, "name", None)
        uid = getattr(meta, "uid", None)
        if not name or not uid or name in owned or job_owner(job) in owned_ids:
            continue
        created = _to_epoch(getattr(meta, "creation_timestamp", None))
        finish = _job_finish_time(job)
        if finish is not None:
            finished.append((finish if finish >= 0 else (created or 0), name, uid))
        elif created is not None and clock - created >= _SWEEP_GRACE_SECONDS:
            orphans.append((name, uid))
    finished.sort(key=lambda item: (item[0], item[1]))
    return orphans + [(name, uid) for _, name, uid in finished[: -_retain_max()]]


def _job_service_account() -> str:
    return (
        os.environ.get(_ENV_JOB_SERVICE_ACCOUNT, "").strip()
        or os.environ.get(_ENV_SERVICE_ACCOUNT, "").strip()
        or _DEFAULT_SERVICE_ACCOUNT
    )


# The standalone build clone a dispatched Job runs in, co-mounted at ``/work``.
#
# #1467: this MUST NOT be ``.aifactory/worktrees/tasks/<spec_id>``. That path is
# owned by ``WorktreeManager`` — the in-pod path registers a REAL linked worktree
# there (``git worktree add``), and ``routes/pr.py`` pushes the task branch from
# it. ``_populate_self_contained_worktree`` rmtree'd the path and replaced it
# with a standalone clone WITHOUT deregistering, so the parent repo kept a
# ``git worktree list`` entry pointing at a directory that is no longer a linked
# worktree. That orphan holds the branch lock: create-PR then pushes from a clone
# that lacks the branch, and TFactory's git_writer cannot check the branch out
# ("already used by worktree at ..."). Giving the build clone its own path means
# nothing competes for the branch.
_BUILD_CLONE_TEMPLATE = ".aifactory/worktrees/builds/{spec_id}"

# -- build Job environment (#671 OAuth-env defect) --------------------------- #
#
# A dispatched build Job is a FRESH pod: it inherits NONE of the control-plane
# pod's ``os.environ``. The in-pod subprocess path, by contrast, runs run.py with
# ~37 env vars (``make_subprocess_env`` + the explicit overrides in
# ``agent_service._spawn_task_execution`` + the pooled OAuth token). Without
# mirroring that env into the Job container, run.py started but died
# ``Error: No OAuth token found`` (cli/utils.validate_environment): the Job had
# only JOB_ID + FACTORY_SERVICE.
#
# This builds the build-only env the Job needs, mirroring the in-pod construction:
#   * The pooled OAuth token (``CLAUDE_CODE_OAUTH_TOKEN``) — the critical fix,
#     resolved by the CALLER from the same token pool the in-pod path uses (#670)
#     so concurrent Jobs draw DISTINCT tokens. Passed in, never read here.
#   * The provider/runtime SDK env the agent legitimately needs — the SAME
#     allowlist core/auth.py keeps for the agent subprocess (``_AGENT_ENV_KEEP``:
#     ANTHROPIC_BASE_URL / ANTHROPIC_AUTH_TOKEN / model overrides / SDK behaviour)
#     — but ONLY when present in the control-plane env (a fresh Job shouldn't get
#     empty placeholders).
#   * GITHUB_TOKEN / GH_TOKEN when present — run.py uses these for the base-branch
#     fetch, packed-workspace branch push and GitHub MCP server. The PR endgame
#     runs in the web server.
#   * The fixed non-interactive build env the in-pod path sets verbatim
#     (CLAUDE_CODE_ENTRYPOINT/CI/PYTHONUNBUFFERED/PYTHONIOENCODING).
#
# Deliberately EXCLUDED to keep the Job scoped to the build env (no unrelated
# secret leak): ANTHROPIC_API_KEY* (AIFactory's OAuth-only policy — never bill the
# direct-API account), and control-plane secrets run.py doesn't use (DATABASE_URL,
# JWT_SECRET, API_TOKEN, …; run.py writes no job-state row, so it needs no DB URL).
#
# SECURITY (#599 class): every value goes into the Job container ``env`` (via the
# shared job_dispatch builder, which renders extra_env as ``{name,value}`` list
# entries — NOT into ``command``/argv), so the token is never ps-visible in the
# pod's argv. There is no chart-managed Secret carrying the OAuth token to point a
# ``secretKeyRef`` at — the token only exists as a runtime-resolved value in the
# control plane (the pool resolves it from the profiles file on the data PVC / env
# / file at dispatch time), so it is injected as a resolved ``env`` literal. It is
# kept out of argv and out of logs; the literal lives only in the Job manifest /
# the Job pod's env (the same trust boundary the in-pod subprocess env already
# crosses), and the Job is TTL-GC'd shortly after it finishes.

# Fixed non-interactive build env — byte-identical to the explicit overrides the
# in-pod path sets in agent_service._spawn_task_execution.
_FIXED_BUILD_ENV: dict[str, str] = {
    "PYTHONUNBUFFERED": "1",
    "PYTHONIOENCODING": "utf-8",
    "CLAUDE_CODE_ENTRYPOINT": "cli",
    "CI": "true",
}

# Provider/runtime env to propagate WHEN PRESENT in the control-plane env. Mirrors
# core/auth.py::_AGENT_ENV_KEEP (the SDK passthrough the agent legitimately needs)
# plus GitHub env from runner_github_env below. ANTHROPIC_API_KEY is NOT
# here — OAuth-only policy (core.child_env._STRIP_VARS).
_PASSTHROUGH_BUILD_ENV: tuple[str, ...] = (
    # #2059: bound on the Job's SIGTERM transcript upload (build and spec Jobs).
    "AIFACTORY_TRANSCRIPT_SIGTERM_SECONDS",
    # Factory#4091: the build writes the app's workflow file, and runs in the Job.
    "AIFACTORY_APP_CI",
    # The build Job runs the trailing gates itself, and
    # `gate_runner._select_runner` reads these to decide whether a gate goes to a
    # per-task Nix sandbox or to a plain host subprocess. Unset in the Job, it
    # silently chose the subprocess, found no toolchain, and recorded
    # `kotlin-unit skipped (tool not available)` — a gate that ran and verified
    # nothing (#1491).
    # #1607: the allowlist is enforced in the coder, which runs HERE — an
    # unforwarded value means every dispatched build sees an empty allowlist
    # and gates everything to claude regardless of the Deployment.
    "AIFACTORY_RUNTIMES",
    "AIFACTORY_SANDBOX_GATES",
    "AIFACTORY_SANDBOX_IMAGE",
    "AIFACTORY_SANDBOX_BACKEND",
    "AIFACTORY_SANDBOX_REPO_PVC",
    # #1524: the gate Job unpacks the packed worktree in an initContainer that
    # must run an image carrying the AIFactory code + boto3 — i.e. this one. The
    # build Job cannot know its own image otherwise.
    "AIFACTORY_BUILD_IMAGE",
    # #1736: the gate in this Job reads both (gate_runner.py, nix_env.py).
    # Forward them together: the PVC alone brings back the #253 node pin.
    "AIFACTORY_PACKED_NIX_IN_IMAGE",
    "AIFACTORY_NIX_STORE_PVC",
    # #1796: gates in this Job read these (gate_runner.py). Not
    # AIFACTORY_DATA_ROOT: the Job does not mount the data PVC there.
    "AIFACTORY_GATE_TIMEOUT_SECONDS",
    "AIFACTORY_SANDBOX_NETWORK",
    # #1742: opt-in repo lint gates run in this Job's trailing gate.
    "AIFACTORY_REPO_LINT_GATE",
    # #2462: sessions in the Job build the org context pack themselves.
    "AIFACTORY_ORG_CONTEXT",
    # Factory#1960: the safety-net and wave commits run in this Job (commit_trailers.py).
    "AIFACTORY_AGENT_COMMIT_TRAILERS",
    "ANTHROPIC_BASE_URL",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_MODEL",
    "ANTHROPIC_DEFAULT_HAIKU_MODEL",
    "ANTHROPIC_DEFAULT_SONNET_MODEL",
    "ANTHROPIC_DEFAULT_OPUS_MODEL",
    "NO_PROXY",
    "DISABLE_TELEMETRY",
    "DISABLE_COST_WARNINGS",
    "API_TIMEOUT_MS",
    # Non-Claude provider credentials + config a non-Claude-routed build resolves
    # from env (byo_llm.py / phase routing). Mirrors TFactory #480's verify-Job
    # provider set; forwarded ONLY when present (the loop below skips empties), in
    # env (never argv), per #689. ANTHROPIC_API_KEY stays excluded (OAuth-only).
    "OPENAI_API_KEY",
    "OPENAI_COMPATIBLE_API_KEY",
    "OPENAI_COMPATIBLE_BASE_URL",
    "GEMINI_API_KEY",
    "GEMINI_CLI_TRUST_WORKSPACE",
    "GOOGLE_API_KEY",
    "OLLAMA_API_KEY",
    "OLLAMA_CLOUD_BASE_URL",
    # #1213. `OLLAMA_CLOUD_BASE_URL` above was declared here and read by nothing
    # until now; `OLLAMA_BASE_URL` was the reverse -- read by the provider since
    # #1099 and never forwarded, so a Job-dispatched build routed to the
    # `ollama` runtime fell back to the in-Job localhost default and found no
    # server. Both runtimes need their own endpoint in the Job env or "both
    # reachable in one deployment" is only true in the control plane.
    "OLLAMA_BASE_URL",
    # RFC-0017 #190: the Job-side consumer (core/workspace_fetch.maybe_unpack_workspace)
    # reconstitutes /work from object storage via core/artifact_store, which reads this
    # S3_* namespace (not AWS_*).
    # Without these in the Job env a packed-workspace build (WORKSPACE_URI set) cannot
    # reach the bucket and dies fail-loud on unpack. Forwarded ONLY when present — so
    # inert when S3 isn't configured (AIFACTORY_PACK_WORKSPACE off / single-node
    # co-mount path), in env never argv, matching the credential rule above.
    "S3_ENDPOINT",
    "S3_BUCKET",
    "S3_ACCESS_KEY",
    "S3_SECRET_KEY",
    "S3_REGION",
    # #804: the coder block in core/client.py reads AIFACTORY_GRAPHIFY_ENABLED at
    # build time to opt into the graphify code-graph MCP tool. In a kubejob build
    # the coder runs in a fresh Job pod, so the Deployment's flag only reaches it
    # if forwarded here. Forwarded ONLY when present (== "true" on the Deployment);
    # the graphify tooling (graphifyy[mcp]) is baked into the build-Job image.
    "AIFACTORY_GRAPHIFY_ENABLED",
)


# Factory#1959 stage 4: with AIFACTORY_MODEL_GATEWAY_URL set, the Job's OpenAI-compatible
# plane goes through the model gateway, so the direct key/URL and the Ollama key are not
# forwarded. OPENAI_API_KEY stays (Codex seeds auth from it, plane C). A missing token
# becomes a placeholder the gateway rejects, never a fallback to a direct key.
_ENV_GATEWAY_URL = "AIFACTORY_MODEL_GATEWAY_URL"
_ENV_GATEWAY_TOKEN = "AIFACTORY_MODEL_GATEWAY_TOKEN"  # noqa: S105 - env var name
_NO_GATEWAY_TOKEN = "gateway-token-not-configured"  # noqa: S105 - placeholder
_GATEWAY_REPLACED: frozenset[str] = frozenset(
    {"OPENAI_COMPATIBLE_API_KEY", "OPENAI_COMPATIBLE_BASE_URL", "OLLAMA_API_KEY"}
)


def build_job_env(
    oauth_token: str | None, project_path: str | Path | None = None
) -> dict[str, str]:
    """Resolve the env the build Job container needs (#671 OAuth-env defect).

    Mirrors the in-pod env construction so the Job behaves like the in-pod build:
    the pooled OAuth token (passed in by the caller — see module note above),
    the fixed non-interactive build env, and the provider/runtime SDK env that is
    actually present in the control-plane environment. Pure + side-effect free so
    it is unit-testable with a mocked ``os.environ``.

    The OAuth token is the load-bearing fix: a fresh Job pod has no credential
    source on PATH, so without ``CLAUDE_CODE_OAUTH_TOKEN`` run.py dies
    ``No OAuth token found``. ``ANTHROPIC_API_KEY`` is never included (OAuth-only
    policy); control-plane secrets run.py doesn't use are never included (scope).
    """
    env: dict[str, str] = dict(_FIXED_BUILD_ENV)
    gateway_url = os.environ.get(_ENV_GATEWAY_URL, "").strip().rstrip("/")
    for name in _PASSTHROUGH_BUILD_ENV:
        if gateway_url and name in _GATEWAY_REPLACED:
            continue
        val = os.environ.get(name)
        if val:  # only propagate real values; never empty placeholders
            env[name] = val
    phase_routes = os.environ.get("AIFACTORY_PHASE_ROUTES", "")
    if phase_routes and not os.environ.get("LITELLM_GATEWAY_URL", "").strip():
        env["AIFACTORY_PHASE_ROUTES"] = phase_routes
    if gateway_url:
        env[_ENV_GATEWAY_URL] = gateway_url
        env["OPENAI_COMPATIBLE_BASE_URL"] = gateway_url
        env["OPENAI_COMPATIBLE_API_KEY"] = (
            os.environ.get(_ENV_GATEWAY_TOKEN, "").strip() or _NO_GATEWAY_TOKEN
        )
    from . import github_app  # noqa: PLC0415

    github = runner_github_env(project_path)
    # With the narrow token every GitHub name is set, so a .env in the Job
    # cannot add another value; without it the Job gets the two names it always got.
    env.update(
        github
        if not github_app.multi_installation() and agent_github_token()
        else {name: val for name, val in github.items() if name in GITHUB_KEEP}
    )
    if oauth_token:
        env["CLAUDE_CODE_OAUTH_TOKEN"] = oauth_token
    return env


# Terminal lifecycle states the Job may write (apis/job-state.schema.json). A
# build that reaches one of these is done from the control plane's view.
_TERMINAL_STATES = ("done", "failed", "stuck", "review")


class BuildBackendUnavailableError(RuntimeError):
    """Agent launches are refused: the build backend config can't run (#1932)."""


class GatedTaskRefusedError(InputRejectedError):
    """Review- or tier-gated task refused on the subprocess backend (#1932)."""


_GATED_SUBPROCESS_REFUSAL = (
    "This task is review- or tier-gated, so this task needs the kubejob "
    "backend: in-pod agents can rewrite its gate state (#1932). Set "
    "AIFACTORY_BUILD_BACKEND=kubejob, or clear the gate for local dev."
)


_TRUTHY = frozenset({"1", "true", "yes", "on"})


def inpod_agent_refusal() -> str | None:
    """Refusal sentence for an in-pod agent spawn, or None when it is allowed (#1932).

    Off unless ``AIFACTORY_FORBID_INPOD_AGENTS`` is truthy; ``AIFACTORY_LOCAL_DEV``
    is the explicit local-dev escape. Call it only on the subprocess path.
    """
    if (
        os.environ.get("AIFACTORY_FORBID_INPOD_AGENTS", "").strip().lower()
        not in _TRUTHY
    ):
        return None
    if os.environ.get("AIFACTORY_LOCAL_DEV", "").strip().lower() in _TRUTHY:
        return None
    return (
        "In-pod agents are disabled (AIFACTORY_FORBID_INPOD_AGENTS): agent sessions "
        "run only as Jobs. Set AIFACTORY_LOCAL_DEV=1 for local development."
    )


def _raw_backend() -> str:
    return (os.environ.get(_ENV_BACKEND) or "").strip().lower() or _DEFAULT_BACKEND


def subprocess_gate_refusal(
    spec_dir: Path | None, mode: str | None = None
) -> str | None:
    """Refusal sentence when a gated task is run on subprocess, else None (#1932)."""
    if _raw_backend() != BACKEND_SUBPROCESS:
        return None
    meta: Any = {}
    meta_file = spec_dir / "task_metadata.json" if spec_dir is not None else None
    if meta_file is not None and meta_file.exists():
        try:
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            meta = None  # unreadable metadata fails closed
    gated = (
        mode == "quick"
        or not isinstance(meta, dict)
        or bool(meta.get("requireReviewBeforeCoding", False))
        or meta.get("mode") == "quick"
        or meta.get("reviewTier") == "blocking"
    )
    return _GATED_SUBPROCESS_REFUSAL if gated else None


def selected_backend() -> str:
    """Return the configured build backend, normalised + validated.

    Unknown values return ``subprocess`` (read-side paths stay safe) and log a
    warning; ``backend_config_error`` is what refuses the launch.
    """
    raw = _raw_backend()
    if raw in (BACKEND_SUBPROCESS, BACKEND_KUBEJOB):
        return raw
    _log.warning(
        "[build_backend] unknown %s=%r — agent launches are refused",
        _ENV_BACKEND,
        raw,
    )
    return BACKEND_SUBPROCESS


def backend_config_error(store_enabled: bool) -> str | None:
    """Why agent launches must be refused, or None when the config can run (#1932)."""
    raw = _raw_backend()
    if raw == BACKEND_SUBPROCESS:
        return None
    if raw != BACKEND_KUBEJOB:
        return (
            f"unknown {_ENV_BACKEND} value; valid values are "
            f"{BACKEND_SUBPROCESS!r} and {BACKEND_KUBEJOB!r}"
        )
    if not store_enabled:
        return f"{_ENV_BACKEND}=kubejob requires DATABASE_URL, which is not set"
    return None


def log_backend_config(logger: logging.Logger, store_enabled: bool) -> None:
    """Startup log of an unrunnable backend config, or unisolated in-cluster agents."""
    problem = backend_config_error(store_enabled)
    if forbid := inpod_agent_refusal():
        logger.warning("[build_backend] %s", forbid)
    if problem:
        logger.error("[build_backend] agent launches are refused: %s", problem)
    elif _raw_backend() == BACKEND_SUBPROCESS and os.environ.get(
        "KUBERNETES_SERVICE_HOST"
    ):
        logger.warning(
            "[build_backend] in-cluster with the subprocess backend: agents run "
            "unisolated in this pod; set %s=kubejob and DATABASE_URL (#1932)",
            _ENV_BACKEND,
        )


def kubejob_enabled() -> bool:
    """True when builds should run as a k8s Job (RFC-0016 #671). Default False."""
    return selected_backend() == BACKEND_KUBEJOB


def _worktree_subpath(data_root: str, project_path: Path, spec_id: str) -> str | None:
    """PVC-relative subPath of the build worktree, or None if outside the PVC.

    The worktree lives under the data PVC mounted at ``data_root``. Stripping
    that prefix yields the path to co-mount via ``subPath``. Returns None when
    the project is outside the data root (dev/test on a laptop) — the Job then
    runs without the worktree mount, which is honest rather than wrong.
    """
    worktree = project_path / _BUILD_CLONE_TEMPLATE.format(spec_id=spec_id)
    root = data_root.rstrip("/") + "/"
    norm = str(worktree).rstrip("/")
    if not norm.startswith(root):
        return None
    return norm[len(root) :]


def _resolve_build_image(default_nix_image: str) -> str:
    """Resolve the image for the run.py BUILD Job (#671 defect fix).

    See ``_ENV_BUILD_IMAGE`` for the precedence rationale. The build Job runs a
    plain ``bash -c "python run.py …"`` entrypoint, so it must land on a
    python-capable image (the aifactory runtime), never the thin nix gate image.

    * ``AIFACTORY_BUILD_IMAGE``  — explicit build-only override.
    * ``AIFACTORY_IMAGE``        — the running Deployment's own image (chart-set).
    * ``default_nix_image``      — last-resort fallback; logs a WARNING because
      the thin nix image cannot execute the plain entrypoint outside ``nix
      develop``. Reached only in dev/test where no image env is configured.
    """
    build_image = os.environ.get(_ENV_BUILD_IMAGE, "").strip()
    if build_image:
        return build_image
    running_image = os.environ.get(_ENV_RUNNING_IMAGE, "").strip()
    if running_image:
        return running_image
    _log.warning(
        "[build_backend] neither %s nor %s set — falling back to %r for the "
        "build Job. This thin nix image has no bash/python outside `nix "
        "develop` and CANNOT run the run.py entrypoint; set %s (or the "
        "downward-API %s) to the aifactory runtime image.",
        _ENV_BUILD_IMAGE,
        _ENV_RUNNING_IMAGE,
        default_nix_image,
        _ENV_BUILD_IMAGE,
        _ENV_RUNNING_IMAGE,
    )
    return default_nix_image


def _resolve_run_py_path() -> str:
    """Resolve the ABSOLUTE path to run.py inside the build image (#671 defect).

    The build Job co-mounts the worktree at ``/work`` and runs there, but run.py
    does NOT live in the worktree — it lives in the backend dir baked into the
    image (``APP_BACKEND_PATH``). A bare ``python run.py`` from ``/work`` fails
    with ``can't open file '/work/run.py': [Errno 2]`` because run.py isn't
    there. Using the absolute backend path makes run.py resolvable while keeping
    ``--project-dir /work`` as the project the build operates on — mirroring the
    in-pod invocation ``[sys.executable, self.backend_path / "run.py", …]`` in
    ``agent_service._spawn_task_execution``.
    """
    backend_path = (
        os.environ.get(_ENV_BACKEND_PATH, "").strip() or _DEFAULT_BACKEND_PATH
    )
    # PurePosix join: the Job container is Linux regardless of where the manifest
    # is built, so always emit a forward-slash path.
    return f"{backend_path.rstrip('/')}/run.py"


# -- file-auth CLI credential seeding (#690) --------------------------------- #
#
# Some providers authenticate via credential FILES (codex/gemini-oauth/copilot),
# seeded in-pod on the control plane by a ``seed-creds`` initContainer that
# copies the ``factory-cli-creds`` secret into the home dirs. A FRESH build Job
# pod has none of these, so a build routed to a file-auth provider fails in-Job.
# This mirrors that seeding into the dispatched Job pod, OPT-IN via a configured
# secret name (default off → dev/test without the secret are unaffected, and the
# env-auth path #688/#689 is unchanged). The control plane sets
# AIFACTORY_CLI_CREDS_SECRET=factory-cli-creds.
_ENV_CLI_CREDS_SECRET = "AIFACTORY_CLI_CREDS_SECRET"
# Build image HOME (Dockerfile ``USER nonroot``) — where the CLIs look for creds.
_BUILD_HOME = "/home/nonroot"
# (secret key in the cli-creds secret  ->  path under HOME). Mirrors the
# control-plane seed-creds initContainer in factory-gitops.
_CLI_CRED_FILES: tuple[tuple[str, str], ...] = (
    ("claude-credentials.json", ".claude/.credentials.json"),
    ("codex-auth.json", ".codex/auth.json"),
    ("copilot-apps.json", ".config/github-copilot/apps.json"),
    ("gemini-oauth_creds.json", ".gemini/oauth_creds.json"),
)
# Which secret key each provider (phase_config.infer_provider_from_model) logs in
# with. A provider not listed (ollama, openai-compatible, ...) needs no file.
_PROVIDER_CRED_KEY = {
    "claude": "claude-credentials.json",
    "codex": "codex-auth.json",
    "copilot": "copilot-apps.json",
    "antigravity": "gemini-oauth_creds.json",
}


def cred_files_for_models(
    models: Iterable[str | None],
) -> tuple[tuple[str, str], ...]:
    """#2025: only the logins the given phase models run on (build + spec Jobs
    share this rule), so an agent in the Job cannot read the ones it does not use."""
    from phase_config import infer_provider_from_model  # noqa: PLC0415

    providers = {infer_provider_from_model(m) for m in models if m}
    # #2047: QA failover and subtask overrides can land on any operator-enabled
    # provider in the chain, so seed those logins too (default allowlist = claude).
    from core.provider_failover import enabled_failover_chain  # noqa: PLC0415

    try:
        for p in list(providers):
            providers.update(enabled_failover_chain(p))
    except ValueError:  # bad AIFACTORY_RUNTIMES: gating rejects it at provider build
        pass
    keys = {_PROVIDER_CRED_KEY.get(p) for p in providers}
    return tuple((k, rel) for k, rel in _CLI_CRED_FILES if k in keys)


# #2401: the login env names a Job gets (_PASSTHROUGH_BUILD_ENV). CODEX_API_KEY
# is not forwarded, so it does not count.
_LOGIN_ENV: dict[str, tuple[str, ...]] = {
    "codex": ("OPENAI_API_KEY",),
    "antigravity": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
}


def build_receives_login(provider: str) -> bool:
    """False when a Job build would get no login for ``provider`` (#2401).

    A local build inherits the web server's env and HOME, so the server's own
    check covers it. A Job only gets the forwarded env names and the files the
    cli-creds secret seeds.
    """
    if not kubejob_enabled():
        return True
    if any(os.environ.get(n) for n in _LOGIN_ENV[provider]):
        return True
    cred = dict(_CLI_CRED_FILES)[_PROVIDER_CRED_KEY[provider]]
    seeded = bool(os.environ.get(_ENV_CLI_CREDS_SECRET, "").strip())
    return seeded and (Path.home() / cred).exists()


def _run_phase_models(spec_dir: Path) -> list[str]:
    """The model every phase of a build resolves to (task metadata, then defaults)."""
    from phase_config import _resolve_phase_model  # noqa: PLC0415

    return [
        _resolve_phase_model(spec_dir, p)
        for p in ("spec", "planning", "coding", "qa", "qa_fixer")
    ]


# emptyDir home dirs shared between the seed initContainer and the build container.
_SEED_HOME_VOLUMES: tuple[tuple[str, str], ...] = (
    ("cc-claude", f"{_BUILD_HOME}/.claude"),
    ("cc-codex", f"{_BUILD_HOME}/.codex"),
    ("cc-gemini", f"{_BUILD_HOME}/.gemini"),
    ("cc-config", f"{_BUILD_HOME}/.config"),
)


# -- provider CLI availability (#777, #1621) ---------------------------------- #
#
# The coding phase can select the ``codex`` runtime (core/runtime_gating.py), whose
# provider spawns the ``codex`` CLI binary directly (not just the API). A build
# routed to it once died ``Fatal error: Codex CLI executable not found: 'codex'``
# with a perfectly valid OPENAI_API_KEY — the binary was simply not on PATH in the
# freshly dispatched Job pod. #777 fixed that by mirroring the control plane's
# ``install-clis`` initContainer into the build Job: an npm install into a shared
# ``/clis`` emptyDir, with ``/clis/bin`` prepended to PATH.
#
# #1621 removed it. The Dockerfile bakes claude-code, codex and gemini-cli at
# pinned versions and the ``-nix`` build stage inherits them via ``FROM runtime``,
# so the initContainer was re-fetching the same three packages UNPINNED on every
# build and shadowing the pinned copies — 790 MB per pod, a live npm dependency on
# the critical path, and no guarantee two builds ran the same CLI version. The
# claim that this image bakes ``claude`` but not ``codex``/``gemini`` was true when
# #777 landed and stopped being true without anything noticing, because the rescue
# kept working. factory-gitops dropped the same initContainer from the
# control-plane Deployment under #791 for the same reason.
#
# The binaries now come from the image and nowhere else, so the Dockerfile asserts
# each one with ``--version`` at build time: a missing CLI fails the image once, in
# CI, instead of failing every build that needs it.
# Prepends /clis/bin to the -nix BUILD image's own default PATH (Dockerfile
# build-runtime stage), NOT the control-plane Deployment's — the build image
# additionally carries /nix/var/nix/profiles/default/bin (where ``nix`` lives; the
# build runs ``nix develop`` for the SUT toolchain) and /home/nonroot/.npm-global/bin
# (the baked provider CLIs). Dropping either breaks the packed build, so this is the
# image's exact PATH. #1621 removed the /clis/bin prefix that used to shadow the
# baked, pinned CLIs with unpinned ones fetched per pod.
_BUILD_PATH_ENV = (
    "/nix/var/nix/profiles/default/bin:/home/nonroot/.npm-global/bin:"
    "/home/projects/MagesticAI/.venv/bin:/usr/local/sbin:/usr/local/bin:"
    "/usr/bin:/usr/sbin:/sbin:/bin"
)


def _init_container_security_context(run_as_user: int) -> dict[str, Any]:
    """#812: the shared job_dispatch builder sets pod-level ``runAsNonRoot``;
    the injected initContainer images (busybox, node) default to root, so each
    must pin an explicit non-root uid or the kubelet rejects the pod. Same
    escalation/capability hardening as the task container."""
    return {
        "runAsUser": run_as_user,
        "allowPrivilegeEscalation": False,
        "capabilities": {"drop": ["ALL"]},
    }


def _inject_seed_creds(
    manifest: dict[str, Any],
    cred_files: tuple[tuple[str, str], ...] = _CLI_CRED_FILES,
) -> dict[str, Any]:
    """Add a ``seed-creds`` initContainer that materializes the file-auth CLI
    credentials into the build Job pod (#690). No-op unless a secret name is
    configured. Mutates + returns the manifest. Pure (env-only) → unit-testable.
    """
    secret = os.environ.get(_ENV_CLI_CREDS_SECRET, "").strip()
    if not secret:
        return manifest  # default off: env-auth-only path unchanged
    pod = manifest["spec"]["template"]["spec"]
    home_mounts = [{"name": n, "mountPath": p} for n, p in _SEED_HOME_VOLUMES]

    volumes = pod.setdefault("volumes", [])
    for name, _path in _SEED_HOME_VOLUMES:
        volumes.append({"name": name, "emptyDir": {}})
    volumes.append({"name": "cli-creds", "secret": {"secretName": secret}})

    # cp is tolerant (a partial secret must not fail the whole build): only copy
    # files that exist, and never let a missing one abort via ``set -e``.
    mkdirs = " ".join(
        f"{_BUILD_HOME}/{d}"
        for d in (".claude", ".codex", ".gemini", ".config/github-copilot")
    )
    lines = [f"mkdir -p {mkdirs}"]
    lines += [
        f"[ -f /seed/{key} ] && cp /seed/{key} {_BUILD_HOME}/{rel} || true"
        for key, rel in cred_files
    ]
    lines.append(
        f"chmod -R g+rwX {_BUILD_HOME}/.claude {_BUILD_HOME}/.codex "
        f"{_BUILD_HOME}/.gemini {_BUILD_HOME}/.config || true"
    )
    pod.setdefault("initContainers", []).append(
        {
            "name": "seed-creds",
            "image": "busybox:1.36",
            "command": ["sh", "-c"],
            "args": ["\n".join(lines)],
            # Build-image nonroot uid (65532): copied cred files land owned by
            # the uid the task container runs as; emptyDirs are world-writable.
            "securityContext": _init_container_security_context(65532),
            "volumeMounts": [
                *home_mounts,
                {"name": "cli-creds", "mountPath": "/seed", "readOnly": True},
            ],
        }
    )
    pod["containers"][0].setdefault("volumeMounts", []).extend(home_mounts)
    return manifest


def _inject_build_path(manifest: dict[str, Any]) -> dict[str, Any]:
    """Set the build container's ``PATH`` to the build image's own layout.

    Until #1621 this also added an ``install-clis`` initContainer that
    npm-installed claude-code/codex/gemini-cli into a ``/clis`` emptyDir and
    prepended it here, so the build Job would have the provider CLIs on PATH
    (#777). That became redundant when the Dockerfile started baking all three at
    pinned versions (``Dockerfile`` ``npm install -g …@2.1.293/@0.149.0/@0.56.0``,
    inherited by the ``-nix`` build stage via ``FROM runtime``): the initContainer
    re-fetched the same packages UNPINNED on every build and shadowed the pinned
    copies, 790 MB per pod. The control plane dropped it under #791 for the same
    reason; this is the build path catching up.

    What remains is load-bearing and must not be dropped with it: the build image
    additionally carries ``/nix/var/nix/profiles/default/bin`` (where ``nix``
    lives — the build runs ``nix develop`` for the SUT toolchain) and
    ``/home/nonroot/.npm-global/bin`` (the baked CLIs). Losing either breaks the
    packed build. Mutates + returns the manifest. Pure (no env / no I/O).
    """
    container = manifest["spec"]["template"]["spec"]["containers"][0]
    container.setdefault("env", []).append({"name": "PATH", "value": _BUILD_PATH_ENV})
    return manifest


def build_run_py_job_manifest(
    *,
    task_id: str,
    project_path: Path,
    spec_id: str,
    correlation_key: str | None = None,
    extra_env: dict[str, str] | None = None,
    workspace_uri: str | None = None,
    stop_after_planning: bool = False,
    parallel: bool | None = None,
    workers: int | None = None,
    force: bool = False,
    base_branch: str | None = None,
    mode: str | None = None,
) -> dict[str, Any]:
    """Build the k8s Job manifest that runs ``run.py`` for one build (#671).

    Pure (no cluster access) so it is unit-testable. Delegates the manifest
    shape to the shared ``job_dispatch`` builder (SA, warm store, worktree
    co-mount, no-retry, TTL, deadline) and supplies the AIFactory-specific
    entrypoint:

        python <backend>/run.py --spec <spec_id> --project-dir /work \
            --auto-continue [--force]

    ``--force`` is conditional (#916): it is passed when the spec has no review
    requirement (the headless default) or when ``force`` is set because the plan
    was manually approved — the same rule the in-pod path applies. It is NOT
    "pure": ``should_pass_force`` reads the spec's task_metadata/requirements
    from ``project_path``, and syncs them, exactly as the in-pod path does.

    run.py is referenced by its ABSOLUTE path inside the image
    (``_resolve_run_py_path`` → ``APP_BACKEND_PATH``), NOT a bare ``run.py``
    resolved against the ``/work`` worktree — run.py lives in the image's backend
    dir, not the co-mounted worktree, so ``python run.py`` from ``/work`` died
    with ``can't open file '/work/run.py'`` (#671). ``--project-dir /work`` keeps
    the build operating on the worktree. This mirrors the in-pod invocation
    ``[sys.executable, self.backend_path / "run.py", "--spec", …, "--project-dir",
    …]`` in ``agent_service._spawn_task_execution``.

    The image is the AIFactory runtime image (``_resolve_build_image``), NOT the
    thin nix gate substrate: the entrypoint is a plain ``bash -c "python run.py
    …"`` (``nix_develop=False``), so it needs an image with bash + python +
    run.py + the agent SDK. run.py drives its own per-task env materialization;
    toolchains come from Nix at build time via run.py's own paths, not from the
    Job substrate. (Using the thin nix image here was the #671 defect: the pod
    hit StartError because bash/python aren't on PATH outside ``nix develop``.)
    """
    # Deferred import: the vendored builder lives on the backend path (core.*),
    # added to sys.path at startup. Resolve it lazily so pure web-server import
    # paths (and tests that don't need it) stay clean.
    from core.job_dispatch import DEFAULT_NIX_IMAGE, JobSpec, build_job_manifest

    image = _resolve_build_image(DEFAULT_NIX_IMAGE)
    repo_pvc = os.environ.get(_ENV_REPO_PVC, _DEFAULT_REPO_PVC).strip() or None
    # The build Job mounts no Nix store: the image carries /nix (#1736).
    data_root = os.environ.get(_ENV_DATA_ROOT, _DEFAULT_DATA_ROOT)
    namespace = (
        os.environ.get(_ENV_NAMESPACE, _DEFAULT_NAMESPACE).strip() or _DEFAULT_NAMESPACE
    )
    service_account = (
        os.environ.get(_ENV_SERVICE_ACCOUNT, _DEFAULT_SERVICE_ACCOUNT).strip()
        or _DEFAULT_SERVICE_ACCOUNT
    )
    try:
        deadline = int(os.environ.get(_ENV_DEADLINE, _DEFAULT_DEADLINE_SECONDS))
    except (TypeError, ValueError):
        deadline = _DEFAULT_DEADLINE_SECONDS

    # RFC-0017 #190: a packed-workspace Job (workspace_uri set) unpacks /work from
    # object storage, so it must NOT co-mount the RWO worktree subPath — that
    # co-mount is exactly what pins a Job to the worktree's single node. Dropping
    # it here (→ data_pvc=None below) is what makes multi-node scheduling possible.
    # When workspace_uri is None (default), the #671 co-mount path is unchanged.
    worktree_subpath = (
        None
        if workspace_uri
        else (_worktree_subpath(data_root, project_path, spec_id) if repo_pvc else None)
    )

    # The build entrypoint: run.py (absolute path in the image) against the
    # co-mounted worktree at /work. Mirrors agent_service._spawn_task_execution's
    # headless invocation argv shape (run.py abs path, --spec, --project-dir,
    # --auto-continue, conditional --force). run.py lives in the image's backend dir, NOT the
    # worktree, so it MUST be referenced absolutely — a bare ``run.py`` resolved
    # against /work died with ``can't open file '/work/run.py'`` (#671). NOT
    # nix-develop-wrapped (nix_develop=False) — run.py drives its own per-task
    # env; the entrypoint just needs an interpreter, which the aifactory build
    # image (resolved above) provides.
    run_py = _resolve_run_py_path()
    argv = [
        "python",
        run_py,
        "--spec",
        spec_id,
        "--project-dir",
        "/work",
        "--auto-continue",
    ]
    # #916: --force used to be hardcoded here, on EVERY manifest. That made the
    # flag a statement about nothing rather than about the caller's intent: a
    # review-gated task passed run.py's pre-flight gate (noisily) and only
    # stopped later, at the coder's own gate. That coder gate is the ONLY thing
    # that kept the hardcode harmless — it takes no ``force`` parameter, so the
    # flag cannot reach it — which left a landmine: wire ``force`` into
    # ``coder.run()`` and this path silently becomes a real approval bypass.
    # Derive the flag from the same helper the in-pod path uses instead, so
    # ``requireReviewBeforeCoding`` is honoured in the argv itself.
    if should_pass_force(_spec_source_dir(project_path, spec_id), force):
        argv.append("--force")
    # --stop-after-planning mirrors the in-pod path (cli/main.py): the kubejob
    # backend previously dropped this flag, so a planning-only request silently
    # ran the full build (coder + QA + PR). Thread it into the Job's run.py argv.
    if stop_after_planning:
        argv.append("--stop-after-planning")
    # #916: --base-branch mirrors the in-pod path. The caller's override (the
    # /start payload's baseBranch) used to stop at _start_build_unit, so run.py
    # in the Job always auto-detected the base and built from the default branch.
    if base_branch:
        argv.extend(["--base-branch", base_branch])
    # #916: quick mode mirrors the in-pod path — --skip-qa in argv (the QA loop
    # is skipped; the quick coder prompt validates inline) + QUICK_MODE=true in
    # the container env (prompts_pkg reads the env to pick the quick prompts).
    # Both used to be dropped, so a quick task ran the full pipeline in the Job.
    if _append_quick_mode_flag(argv, mode):
        extra_env = {**(extra_env or {}), "QUICK_MODE": "true"}
    # #914: same defect class for the #376 parallel harness. The resolved
    # execution reached here (task_metadata said ``"parallel": true``) but the
    # Job's argv never carried ``--parallel``, so EVERY kubejob build ran serial
    # — and #671 made kubejob the live default, leaving the wave harness inert on
    # the cluster for intake labels, the portal setting AND PFactory-planned
    # contracts alike. Reuse the in-pod helper rather than re-deriving the flags:
    # a second copy of the "--parallel [--workers N]" rule is exactly how this
    # feature's three worker constants already drifted apart.
    _append_parallel_flags(argv, parallel, workers)
    commands = [" ".join(argv)]

    spec = JobSpec(
        service="aifactory",
        job_id=task_id,
        commands=commands,
        correlation_key=correlation_key,
        image=image,
        service_account=service_account,
        data_pvc=repo_pvc if worktree_subpath is not None else None,
        worktree_subpath=worktree_subpath,
        namespace=namespace,
        deadline_seconds=deadline,
        ttl_seconds=job_ttl_seconds(),
        nix_develop=False,
        extra_env=extra_env or {},
        # RFC-0017 #190: when the producer packed the worktree, the Job receives
        # WORKSPACE_URI and unpacks it into /work (multi-node). None (default) →
        # WORKSPACE_URI is omitted and the /work co-mount path is unchanged.
        workspace_uri=workspace_uri,
        # #1491: with sandbox gates routed through a nested Job, the build Job
        # itself calls the k8s API to create the gate Job. Without a mounted
        # token `load_incluster_config()` fails and the client falls back to a
        # kubeconfig that does not exist in a pod ("Invalid kube-config file.
        # Expected key current-context"), so every gate died before running.
        # Only when gates actually route to a Job — a build that runs its gates
        # in-process has no reason to hold an API token.
        automount_service_account_token=_gates_dispatch_jobs(),
    )
    cred_files = cred_files_for_models(
        _run_phase_models(_spec_source_dir(project_path, spec_id))
    )
    return _inject_build_path(_inject_seed_creds(build_job_manifest(spec), cred_files))


def _gates_dispatch_jobs() -> bool:
    """True when the build Job will create gate Jobs through the k8s API.

    Mirrors agents.gate_runner._select_runner: gates route to a Job only when
    they are enabled, an image is configured, and the backend is one of the
    in-cluster Job backends. A docker/host backend dispatches nothing and must
    not be handed a token.
    """
    enabled = os.environ.get("AIFACTORY_SANDBOX_GATES", "").lower() in (
        "1",
        "true",
        "yes",
    )
    backend = os.environ.get("AIFACTORY_SANDBOX_BACKEND", "docker").strip().lower()
    return bool(
        enabled
        and os.environ.get("AIFACTORY_SANDBOX_IMAGE", "").strip()
        and backend in ("kubejob", "nixjob")
    )


def _spec_source_dir(project_path: Path, spec_id: str) -> Path:
    """Where the authored spec lives in the project (mirrors the in-pod path).

    The in-pod build resolves the spec under ``<project>/.aifactory/specs/<id>``
    (``cli.utils.find_spec`` / ``agent_service._spawn_task_execution``), copies it
    into the worktree, and runs run.py from there. The build Job needs the SAME
    source dir to materialize into the co-mounted worktree before dispatch.
    """
    return spec_dir_for(project_path, spec_id)


def populate_build_worktree(
    project_path: Path, spec_id: str, adopted: dict | None = None
) -> str | None:
    """Create + populate the per-task build worktree BEFORE the Job is created.

    THE #671 build-worktree defect fix. The kubejob dispatch co-mounts the data
    PVC's worktree subPath (``.aifactory/worktrees/tasks/<id>``) at the Job's
    ``/work``, but that subPath was never populated: the Job saw an EMPTY STUB
    (only ``.aifactory/.gitignore_checked`` + ``.gitignore``, no git checkout and
    no ``.aifactory/specs/<id>/spec.md``), so run.py exited
    ``Spec '<id>' not found / No specs found``.

    The in-pod subprocess path runs ``run.py --project-dir <real project>``: run.py
    itself calls ``core.workspace.setup.setup_workspace`` →
    ``WorktreeManager.create_worktree`` (``git worktree add``) +
    ``copy_spec_to_worktree`` to build a REAL worktree with the spec inside. The
    Job path instead runs ``run.py --project-dir /work`` where ``/work`` is *only*
    the worktree subPath — so nothing ever populates it.

    Shared-PVC reasoning: on this single-node cluster the control-plane pod and the
    Job pod share the SAME data PVC (RWO, co-mounted by subPath), so the control
    plane can populate the worktree on disk and the Job will see it through the
    same PVC. We therefore reuse the EXACT in-pod preparation
    (``setup_workspace`` in ISOLATED mode, ``source_spec_dir`` = the authored spec
    dir) here, before ``create_namespaced_job``. The worktree it creates lands at
    ``<project>/.aifactory/worktrees/tasks/<id>`` — byte-for-byte the subPath the
    manifest co-mounts at ``/work`` (see ``_worktree_subpath`` /
    ``WorktreeManager.get_worktree_path``) — so the Job then sees a populated
    ``/work`` and run.py finds the spec.

    (The RFC-0017 #207 workspace pack/unpack is the MULTI-NODE path, for clusters
    where the PVC is NOT shared between control plane and Job; on this shared-PVC
    single-node cluster, populating before dispatch is the correct + simplest fix
    and avoids a pack/unpack round-trip entirely.)

    Returns the absolute worktree path that was populated (for logging/tests), or
    ``None`` when the worktree is outside the data PVC (dev/test on a laptop, where
    the manifest also skips the co-mount — there is nothing to populate). Reusing
    the in-pod code means materialization stays identical to the subprocess path;
    we do NOT reinvent worktree creation or spec copying here.
    """
    data_root = os.environ.get(_ENV_DATA_ROOT, _DEFAULT_DATA_ROOT)
    repo_pvc = os.environ.get(_ENV_REPO_PVC, _DEFAULT_REPO_PVC).strip() or None
    # Only populate when the Job will actually co-mount the worktree (same gate the
    # manifest uses): no PVC / outside the data root → no /work mount → nothing to
    # populate (and no shared PVC to populate it on).
    if repo_pvc is None or _worktree_subpath(data_root, project_path, spec_id) is None:
        _log.info(
            "[build_backend] worktree for %s is outside the data PVC — skipping "
            "pre-dispatch population (the Job has no /work co-mount)",
            sanitize_log(spec_id),
        )
        return None

    source_spec_dir = _spec_source_dir(project_path, spec_id)
    if not source_spec_dir.exists():
        # The spec must already be authored under the project before a build can
        # run. Fail loudly rather than dispatch a Job that will hit the very
        # "Spec not found" this fix exists to prevent.
        raise FileNotFoundError(
            f"[build_backend] cannot dispatch build for {spec_id}: authored spec "
            f"dir {source_spec_dir} does not exist (nothing to materialize into "
            "the build worktree)"
        )
    return _populate_self_contained_worktree(
        project_path, spec_id, source_spec_dir, adopted=adopted
    )


def _pack_workspace_enabled() -> bool:
    """RFC-0017 #190 producer gate. Default OFF — the co-mount path is unchanged."""
    return os.environ.get(_ENV_PACK_WORKSPACE, "").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )


def _maybe_pack_workspace(
    worktree_path: str | None,
    *,
    task_id: str,
    correlation_key: str | None,
) -> str | None:
    """Pack the populated build worktree to object storage (RFC-0017 #190).

    Returns the ``s3://`` workspace-archive URI to thread onto the Job's
    ``workspace_uri`` (→ ``WORKSPACE_URI`` env), or ``None`` when the producer is
    OFF, there is nothing to pack, or packing failed. A pack failure is logged and
    swallowed: the Job still has the RWO ``/work`` co-mount to fall back on, so a
    transient object-store error never strands a dispatch. INERT by default — the
    flag is off and the Job-side unpack lands in a later slice, so an emitted URI
    is harmless until both sides are on.
    """
    if not _pack_workspace_enabled() or not worktree_path:
        return None
    try:
        # Deferred import — the vendored client lives on the backend path (core.*),
        # added to sys.path at startup (same pattern as the job_dispatch builder).
        from core.artifact_store import ArtifactRef, ArtifactStore, pack_workspace

        ref = ArtifactRef(
            service="aifactory",
            job_id=task_id,
            role="workspace",
            correlation_key=correlation_key,
        )
        uri = pack_workspace(ArtifactStore(), ref, worktree_path)
        _log.info(
            "[build_backend] packed build worktree for %s -> %s (RFC-0017 #190)",
            sanitize_log(task_id),
            sanitize_log(uri),
        )
        return uri
    except Exception:  # noqa: BLE001 — a pack error must never break dispatch
        _log.warning(
            "[build_backend] workspace pack failed for %s; falling back to the "
            "/work co-mount (RFC-0017 #190)",
            sanitize_log(task_id),
            exc_info=True,
        )
        return None


def _git(args: list[str], *, check: bool = True) -> subprocess.CompletedProcess[str]:
    # GIT_TERMINAL_PROMPT=0: never block a dispatch on an interactive credential
    # prompt — an unreachable/unauthorised remote (e.g. the #960 refresh fetch)
    # must fail fast instead of hanging the server.
    cwd = args[1] if args[:1] == ["-C"] and len(args) > 1 else None
    with project_github_env(cwd, child_env(extra={"GIT_TERMINAL_PROMPT": "0"})) as env:
        return subprocess.run(
            ["git", *args],
            check=check,
            capture_output=True,
            text=True,
            timeout=300,
            env=env,
        )


def _git_fetch(args: list[str]) -> subprocess.CompletedProcess[str]:
    """A fetch, tried again when the connection failed (#2653); the last result."""
    from core.git_retry import retry_network  # noqa: PLC0415

    # Annotated: from here mypy sees the helper's result as Any.
    result: subprocess.CompletedProcess[str] = retry_network(
        lambda: _git(args, check=False)
    )
    return result


def _git_out(args: list[str]) -> str:
    """git stdout, or '' on failure (never raises — best-effort reads)."""
    r = _git(args, check=False)
    return r.stdout.strip() if r.returncode == 0 else ""


def task_repo_dir(project_path: Path, spec_id: str) -> Path | None:
    """The git repo a delivery step (create-PR, the endgame) should stand in.

    Two different things can hold a task's code, and #1467 was them fighting over
    one path:

    * the LINKED task worktree ``.aifactory/worktrees/tasks/<spec>``, which the
      in-pod build backend builds in — it holds the task branch and its commits;
    * the standalone BUILD CLONE ``.aifactory/worktrees/builds/<spec>``, which
      the control plane cuts before dispatching a Job — the Job builds elsewhere
      and pushes, so this one stays on the base branch and the branch is
      recovered from origin (#1459).

    Prefer the worktree: when it exists it is the only one of the two that
    actually contains the build. This is not a search for the BRANCH (that is
    ``resolve_task_branch``'s job, and it must not depend on layout) — it is the
    build clone's own address, which moved in #1467 and whose two consumers have
    to be told where.
    """
    try:
        spec_id = safe_spec_component(spec_id)
    except ValueError:
        return None
    for candidate in (
        project_path / ".aifactory" / "worktrees" / "tasks" / spec_id,
        project_path / _BUILD_CLONE_TEMPLATE.format(spec_id=spec_id),
    ):
        if candidate.exists():
            return candidate
    return None


def orphaned_worktree_registrations(project_path: Path) -> list[str]:
    """Registered worktrees whose path is no longer a linked worktree (#1467).

    A linked worktree's ``.git`` is a FILE pointing back at
    ``<repo>/.git/worktrees/<id>``. If something replaces the directory with a
    standalone clone (``.git`` a DIRECTORY), the registration survives and keeps
    holding the branch lock: every later checkout of that branch fails with
    "already used by worktree at ...", and a push from the replacement clone
    cannot see the branch at all. ``git worktree prune`` does NOT clear it —
    prune only drops registrations whose path is GONE, and this one exists.

    Cheap enough to run whenever a build completes, which is the point: this
    class of defect otherwise needs a full pipeline run to surface.

    The first ``worktree list --porcelain`` entry is the main worktree, whose
    ``.git`` is a directory legitimately; it is never an orphan.
    """
    out = _git_out(["-C", str(project_path), "worktree", "list", "--porcelain"])
    paths = [
        line[len("worktree ") :]
        for line in out.splitlines()
        if line.startswith("worktree ")
    ]
    return [p for p in paths[1:] if not (Path(p) / ".git").is_file()]


def _refresh_to_remote_base(wt_path: Path, base_branch: str) -> None:
    """Fast-forward the fresh build clone to the remote base head (#960).

    The workspace clone this build was cut from is cloned-once then reused, so
    its local ``base_branch`` ref can be several commits behind the real default
    branch — builds would run against STALE source. Fetch ``origin`` (the GitHub
    remote just set on ``wt_path``) and hard-reset the freshly-cloned, disposable
    build clone onto the fetched base tip, so the task worktree run.py cuts is
    based on current code. ``base_branch`` is the config-honouring value from
    ``WorktreeManager`` (e.g. aifactory-demo=main, TFactory=dev).

    Best-effort by design: a fetch failure (offline dev, auth) is logged and
    swallowed so a transient network error degrades to a stale-but-working build
    rather than crashing dispatch — but a successful fetch always wins. Operates
    only on the disposable ``wt_path`` (never the shared workspace clone), so it
    cannot race a concurrent build.
    """
    fetch = _git_fetch(
        ["-C", str(wt_path), "fetch", "--", "origin", f"refs/heads/{base_branch}"]
    )
    if fetch.returncode != 0:
        _log.warning(
            "[build_backend] could not fetch origin/%s to refresh build clone %s "
            "(#960); building against the stale local base: %s",
            sanitize_log(base_branch),
            sanitize_log(wt_path),
            sanitize_log(fetch.stderr.strip() or "no stderr"),
        )
        return
    # FETCH_HEAD is written by the fetch above to the fetched base tip — the most
    # reliable reset target (independent of remote-tracking refspec quirks).
    _git(["-C", str(wt_path), "reset", "--hard", "FETCH_HEAD"])
    _log.info(
        "[build_backend] refreshed build clone %s to remote %s tip before dispatch "
        "(#960)",
        sanitize_log(wt_path),
        sanitize_log(base_branch),
    )


def _fetch_question_wip(
    wt_path: Path, source_spec_dir: Path, spec_id: str, *, can_resume: bool
) -> None:
    from .question_pause import _question_files  # noqa: PLC0415

    if not _question_files(source_spec_dir):
        return
    if not can_resume:
        raise BuildBackendUnavailableError(
            "Question WIP resume requires an origin and an AIFactory task branch"
        )
    branch = f"aifactory/{spec_id}"
    try:
        _git_fetch(
            [
                "-C",
                str(wt_path),
                "fetch",
                "--",
                "origin",
                f"+refs/heads/{branch}:refs/remotes/origin/{branch}",
            ]
        ).check_returncode()
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError) as exc:
        raise BuildBackendUnavailableError(
            f"Could not fetch question WIP checkpoint for {spec_id}"
        ) from exc


def _populate_self_contained_worktree(
    project_path: Path,
    spec_id: str,
    source_spec_dir: Path,
    *,
    adopted: dict[str, Any] | None = None,
) -> str:
    """Build ``/work`` as a STANDALONE git repo for the dispatched build Job (#671).

    The original #671 fix used ``setup_workspace(ISOLATED)`` → ``git worktree add``,
    which makes the worktree's ``.git`` a FILE pointing at
    ``<project>/.git/worktrees/<id>``. The Job co-mounts ONLY the worktree subPath
    at ``/work`` — the project's real ``.git`` is not mounted — so that gitdir
    pointer dangles in the Job pod and every git op (WorktreeManager, the
    PR-endgame push) fails (the build-default flip blocker).

    Instead, build a self-contained local clone: a real ``.git`` directory, the
    base branch checked out, the GitHub ``origin`` set, and the spec materialized.
    Reuses the project's own conventions so ``/work`` matches the in-pod worktree
    shape: ``WorktreeManager.get_branch_name`` / ``get_worktree_path`` (so the
    branch + path are byte-identical to the subPath the manifest co-mounts) and
    ``copy_spec_to_worktree`` (the same gitignored spec materialization run.py
    does in-pod). Inert until ``AIFACTORY_BUILD_BACKEND=kubejob`` (default off).
    """
    worktree_mod: Any = importlib.import_module("core.worktree")
    workspace: Any = importlib.import_module("core.workspace")

    metadata_file = source_spec_dir / "task_metadata.json"
    try:
        metadata = json.loads(metadata_file.read_text())
    except (OSError, ValueError):
        metadata = {}
    if not isinstance(metadata, dict):
        metadata = {}
    source_branch = metadata.get("source_branch")
    base_branch = metadata.get("base_branch")
    if adopted:
        if (
            source_branch != adopted["source_branch"]
            or metadata.get("approved_head_sha") != adopted["approved_head_sha"]
        ):
            raise BuildBackendUnavailableError(
                "Adopted branch differs from trusted contract"
            )
        source_branch = adopted["source_branch"]
        base_branch = adopted.get("base_ref") or base_branch
    from trusted_plan import _safe_branch  # noqa: PLC0415

    if (source_branch is not None and not _safe_branch(source_branch)) or (
        base_branch is not None and not _safe_branch(base_branch)
    ):
        raise BuildBackendUnavailableError("Invalid branch handoff metadata")
    manager: Any = worktree_mod.WorktreeManager(project_path, base_branch=base_branch)
    branch = source_branch or manager.get_branch_name(spec_id)
    # #1467: NOT manager.get_worktree_path(spec_id) — that is the linked task
    # worktree's path, and replacing it with this clone orphaned its registration
    # in the parent repo (see _BUILD_CLONE_TEMPLATE). The build clone gets its own
    # path; the branch stays checked out where git thinks it is.
    wt_path = project_path / _BUILD_CLONE_TEMPLATE.format(spec_id=spec_id)
    base_branch = manager.base_branch

    # The real GitHub remote the build pushes to (the local clone source below is
    # not reachable from the Job pod, so origin must point at GitHub).
    origin = _git_out(["-C", str(project_path), "remote", "get-url", "origin"])

    # Fresh standalone clone: a real .git directory with independent objects
    # (--no-hardlinks → self-contained even though it clones a local path), at the
    # base branch. Replaces any stale worktree dir at the same path.
    if wt_path.exists():
        shutil.rmtree(wt_path)
    wt_path.parent.mkdir(parents=True, exist_ok=True)
    _git(
        [
            "clone",
            "--local",
            "--no-hardlinks",
            "--branch",
            base_branch,
            str(project_path),
            str(wt_path),
        ]
    )
    # IMPORTANT (#716): leave /work on the BASE branch — do NOT pre-create or
    # check out the aifactory/<spec> task branch here. run.py's own setup_workspace
    # (WorktreeManager.create_worktree) creates the worktree and task branch inside
    # the Job, exactly as it does in-pod. Pre-checking it out makes
    # run.py's `git worktree add -b aifactory/<spec>` fail ("branch already
    # exists") → WorktreeError, crashing the build. The clone only needs to be a
    # self-contained repo (real .git + GitHub origin + the spec) on the base branch.
    if origin:
        _git(["-C", str(wt_path), "remote", "set-url", "origin", origin])
        # #960: the registered workspace clone is cloned-once then reused, so its
        # local base branch can lag the real default branch — builds would run
        # against stale source. Refresh THIS build's fresh clone to the remote
        # base head so run.py cuts the task worktree from current code.
        _refresh_to_remote_base(wt_path, base_branch)
        if source_branch:
            _git_fetch(
                [
                    "-C",
                    str(wt_path),
                    "fetch",
                    "--",
                    "origin",
                    f"+refs/heads/{source_branch}:refs/remotes/origin/{source_branch}",
                ]
            ).check_returncode()
    _fetch_question_wip(
        wt_path, source_spec_dir, spec_id, can_resume=bool(origin and not source_branch)
    )
    # Materialize the spec into the clone working tree (gitignored/uncommitted —
    # exactly as the in-pod worktree carries it).
    workspace.copy_spec_to_worktree(source_spec_dir, wt_path, spec_id)

    # #1073 follow-up: record the branch this build will push. The control
    # plane knows it HERE and nowhere afterwards -- /work is deliberately left
    # on the base branch (see #716 above), so nothing downstream can read the
    # task branch off a directory. Without this the approve path had to
    # rediscover it from git refs, and task.branchName was None in the API.
    try:
        record_branch(project_path, spec_id, branch)
    except OSError as exc:  # pragma: no cover - a full/RO volume
        # Non-fatal: resolve_task_branch still discovers the branch from git.
        # Logged rather than swallowed so a silently-missing record is visible.
        _log.warning("could not record the task branch: %s", exc)

    populated = str(wt_path)
    _log.info(
        "[build_backend] built self-contained build repo for %s at %s "
        "(base=%s, origin=%s; run.py creates the %s worktree in-Job) before dispatch",
        sanitize_log(spec_id),
        sanitize_log(populated),
        sanitize_log(base_branch),
        sanitize_log("set" if origin else "unset"),
        sanitize_log(branch),
    )
    return populated


def _park_unsure_job(project_path: Path, spec_id: str) -> None:
    """A Job may be running: pause the card, so a retry starts no second one."""
    try:
        task_control.write_control(
            spec_dir_for(project_path, spec_id),
            status="human_review",
            review_reason="errors",
            review_detail="The build Job may or may not exist. Check the cluster "
            "before pressing Start.",
            updated_by="kubejob_dispatch",
        )
    except Exception:  # noqa: BLE001 - the dispatch error must reach the caller
        _log.exception(
            "[build_backend] could not pause the card of %s", sanitize_log(spec_id)
        )


async def _create_job(  # noqa: PLR0913 - one Job's facts
    batch: Any,
    namespace: str,
    manifest: dict[str, Any],
    project_path: Path,
    spec_id: str,
    undo: Callable[[], None],
) -> None:
    """Create the run.py Job; park the card when it may exist anyway (#2496)."""
    try:
        await batch.create_namespaced_job(namespace, manifest)
    except BaseException as exc:
        # Only a 4xx other than 409 proves there is no Job. Else pause the card,
        # so a retried from-issue does not start another.
        code = getattr(exc, "status", None)
        if not (
            isinstance(code, int)
            and HTTPStatus.BAD_REQUEST <= code < HTTPStatus.INTERNAL_SERVER_ERROR
            and code != HTTPStatus.CONFLICT
        ):
            _park_unsure_job(project_path, spec_id)
        else:
            undo()  # no Job: the previous run's kept branch stays reachable
        raise


async def _roll_back_job(  # noqa: PLR0913 - one Job's facts
    batch: Any,
    namespace: str,
    job_name: str,
    project_path: Path,
    spec_id: str,
    undo: Callable[[], None],
) -> None:
    """#1677: a raise from dispatch must mean nothing is running."""
    try:
        await batch.delete_namespaced_job(
            job_name, namespace, propagation_policy="Background"
        )
        undo()
    except (Exception, asyncio.CancelledError) as gone:
        # #2496: only a 404 proves the Job is gone.
        if getattr(gone, "status", None) != HTTPStatus.NOT_FOUND:
            _park_unsure_job(project_path, spec_id)
        else:
            undo()
        if not isinstance(gone, Exception):
            raise
        # Logged; the original error wins.
        _log.exception(
            "[build_backend] could not roll back k8s Job %s/%s for %s "
            "after the worker_ref write failed",
            sanitize_log(namespace),
            sanitize_log(job_name),
            sanitize_log(spec_id),
        )


def _record_run(
    project_path: Path, spec_id: str, worktree_path: str | None, run_id: str | None
) -> Callable[[], None]:
    """Record the run whose branch the server may have to deliver (#2666)."""
    spec_dir = spec_dir_for(project_path, spec_id)
    if not run_id:
        return branch_delivery.begin(spec_dir, None)
    return branch_delivery.begin(
        spec_dir,
        run_id,
        _start_sha(worktree_path, project_path, spec_id),
        branch_delivery.origin_tip(project_path, spec_dir, spec_id),
    )


def _job_ref(namespace: str, job_name: str, run_id: str | None) -> dict[str, str]:
    """The row's reference to a Job, with its run when it has one (#2666)."""
    ref = {"kind": "k8s-job", "namespace": namespace, "job_name": job_name}
    return {**ref, "run_id": run_id} if run_id else ref


def _job_run_id(job: Any) -> str:
    """The run a Job was made for, from its own environment; "" when unknown."""
    try:
        env = job.spec.template.spec.containers[0].env or []
    except (AttributeError, IndexError, TypeError):
        return ""
    return next((str(e.value) for e in env if e.name == "AIFACTORY_QA_RUN_ID"), "")


def _mark_settling(job_id: str, run_id: str) -> bool:
    """Before the row is ``done``: a restart then finishes the completion (#2666).

    False when the Job that ended is not the run the row now stands for.
    """
    project_id, _, spec_id = job_id.partition(":")
    try:
        spec_dir = spec_dir_for(resolve_project_path(project_id), spec_id)
    except Exception:  # noqa: BLE001 - unknown project: nothing to settle
        return True
    return branch_delivery.mark_settling(spec_dir, run_id)


def _require_checkpoint(project_path: Path, spec_dir: Path, spec_id: str) -> str:
    """The paused build's last commit, on origin; "" without a paused build."""
    try:
        return branch_delivery.require_checkpoint(project_path, spec_dir, spec_id)
    except branch_delivery.DeliveryRefusedError as exc:
        raise BuildBackendUnavailableError(
            f"The paused build's work is not on GitHub yet: {exc}"
        ) from exc


def _require_contains(worktree_path: str | None, spec_id: str, sha: str) -> None:
    """The fetched checkpoint must hold the paused build's last commit (#2666)."""
    if not sha:
        return
    ref = f"refs/remotes/origin/aifactory/{spec_id}"
    try:
        _git(["-C", str(worktree_path), "merge-base", "--is-ancestor", sha, ref])
    except subprocess.CalledProcessError as exc:
        raise BuildBackendUnavailableError(
            f"The branch on GitHub lacks the paused build's last commit {sha[:12]}"
        ) from exc


def _start_sha(worktree_path: str | None, project_path: Path, spec_id: str) -> str:
    """The commit the Job's task branch starts from (#2666); "" when unknown."""
    from .question_pause import _question_files  # noqa: PLC0415

    source = spec_dir_for(project_path, spec_id)
    try:
        meta = json.loads((source / "task_metadata.json").read_text())
    except (OSError, ValueError):
        meta = {}
    existing = meta.get("source_branch") if isinstance(meta, dict) else None
    if not existing and _question_files(source):
        existing = f"aifactory/{spec_id}"
    ref = f"refs/remotes/origin/{existing}" if existing else "HEAD"
    try:
        return _git_out(["-C", str(worktree_path), "rev-parse", "--verify", ref]) or ""
    except (OSError, subprocess.SubprocessError):
        _log.warning("no start commit recorded for %s", sanitize_log(spec_id))
        return ""


class KubeJobBuildBackend:
    """Dispatch + reconcile + reap the run.py Job (RFC-0016 #671).

    Cluster I/O is confined to the ``_apply`` / ``_job_outcome`` / ``_delete``
    helpers, each taking an injectable ``batch`` client so tests pass a fake.
    The orchestration (build manifest → apply → record worker_ref →
    reconcile-by-poll → reap) is pure-ish and unit-tested.
    """

    def __init__(self, store: Any, on_done: Any = None, on_fail: Any = None) -> None:
        self._store = store
        # #852: fired once when a build reaches ``done`` (from ``_done``). The
        # reaper only writes the job-state row; the AgentService layer injects
        # this to release the build's pooled credential, drain the queue, and
        # emit the completion event + TFactory handoff — none of which the row
        # write does. Async ``(job_id) -> None``; None in tests / when unused.
        self._on_done = on_done
        # #1430: the same asymmetry #852 fixed for ``done``, still open for
        # ``fail``. ``_fail`` wrote the job-state row and stopped, so a failed
        # build never reached the task: it kept reporting its last phase, the
        # cockpit showed a LIVE AGENT for a build that had died, and the
        # dispatching card never left "dispatched". Async ``(job_id, reason) ->
        # None``; None in tests / when unused.
        self._on_fail = on_fail

    # -- cluster I/O (thin, injectable for tests) ---------------------------

    @staticmethod
    async def _batch_api() -> Any:
        """Build a kubernetes_asyncio BatchV1Api, in-cluster or via kubeconfig.

        Mirrors ``kube_sandbox.KubeJobSandbox._run_async`` config loading.
        """
        from kubernetes_asyncio import client, config

        try:
            config.load_incluster_config()
        except Exception:  # noqa: BLE001 - dev/test fallback
            await config.load_kube_config()
        return client.BatchV1Api(client.ApiClient())

    # -- dispatch -----------------------------------------------------------

    async def dispatch(  # noqa: PLR0913, PLR0915 - dispatch coordinates and job setup
        self,
        *,
        task_id: str,
        project_path: Path,
        spec_id: str,
        correlation_key: str | None = None,
        oauth_token: str | None = None,
        batch: Any = None,
        stop_after_planning: bool = False,
        parallel: bool | None = None,
        workers: int | None = None,
        force: bool = False,
        base_branch: str | None = None,
        mode: str | None = None,
        marker_nonce: str | None = None,
    ) -> str:
        """Create the run.py Job and record its worker_ref. Returns the Job name.

        The caller has already reserved the durable slot (the job-state row is
        ``running`` with ``worker_ref={kind:subprocess}`` from ``admit``); we
        overwrite worker_ref with the k8s-job reference so the reconcile/reaper
        loops can find the Job. The Job itself flips the row to its terminal
        state when it finishes; we never block on it here.

        Before the Job is created we POPULATE the per-task worktree at the
        data-PVC subPath the Job co-mounts at ``/work`` (#671 build-worktree
        defect): the control plane and the Job pod share the same single-node
        data PVC, so the worktree + materialized spec we write here are exactly
        what the Job reads. Without this the Job saw an empty stub and run.py
        exited ``Spec '<id>' not found``. See ``populate_build_worktree``.

        ``oauth_token`` is the pooled Claude credential (#670) the CALLER checked
        out for this task, so concurrent Jobs draw DISTINCT tokens — it (plus the
        provider/runtime SDK env present on the control plane) is injected into
        the Job container env (#671 OAuth-env defect): a fresh Job pod inherits
        none of the control-plane env, so without it run.py started but died
        ``No OAuth token found``. See ``build_job_env``. Injected via the
        container ``env`` (never argv) so the token is not ps-visible.
        """
        # #671: create + populate the worktree (git worktree + spec) the SAME way
        # the in-pod path does, at the subPath the manifest co-mounts at /work,
        # BEFORE the Job exists. Done first so a population failure never leaves a
        # dangling Job pointed at an unpopulated /work.
        from .question_pause import start_attempt  # noqa: PLC0415
        from .trusted_contract import adopted_handoff  # noqa: PLC0415
        from .trusted_contract_store import lookup, stamp_spawn  # noqa: PLC0415

        source_spec = spec_dir_for(project_path, spec_id)
        await stamp_spawn(source_spec, "kubejob")
        try:
            adopted = adopted_handoff(source_spec, await lookup(source_spec))
        except ValueError as exc:
            raise BuildBackendUnavailableError("Unverified adopted branch") from exc
        # #2666: a paused build's work must be on origin before the clone is made.
        checkpoint = await asyncio.to_thread(
            _require_checkpoint, project_path, source_spec, spec_id
        )
        worktree_path = populate_build_worktree(project_path, spec_id, adopted)
        _require_contains(worktree_path, spec_id, checkpoint)

        # RFC-0017 #190: when the producer is ON (AIFACTORY_PACK_WORKSPACE), pack
        # the populated worktree to object storage and hand the Job its
        # WORKSPACE_URI (multi-node handoff). OFF by default → None → the manifest
        # keeps today's single-node /work co-mount unchanged.
        workspace_uri = _maybe_pack_workspace(
            worktree_path, task_id=task_id, correlation_key=correlation_key
        )
        qa_run_id = secrets.token_hex(16) if workspace_uri else None
        if qa_run_id:
            (source_spec / ".qa_evidence_run").write_text(qa_run_id)
        attempt_env = start_attempt(source_spec)

        # #671 OAuth-env defect: mirror the in-pod build env into the Job (the
        # pooled token + the SDK passthrough). Goes into container env, NOT argv.
        # #1667: stamp before the Job exists so the record never lags the build.
        # #1673: and before the verdict below, which reads the stamp.
        from .completion import mark_transcript_dispatch  # noqa: PLC0415

        # #2059: completion links only transcripts newer than this dispatch.
        mark_transcript_dispatch(spec_dir_for(project_path, spec_id))

        extra_env = await asyncio.to_thread(build_job_env, oauth_token, project_path)
        from . import project_settings_store  # noqa: PLC0415
        from .trusted_contract import spawn_env  # noqa: PLC0415

        extra_env.update(await spawn_env(spec_dir_for(project_path, spec_id)))
        extra_env.update(await project_settings_store.mcp_spawn_env(project_path))
        if marker_nonce:
            extra_env["AIFACTORY_MARKER_NONCE"] = marker_nonce  # #1929
        extra_env["AIFACTORY_TASK_ID"] = task_id  # #1972: not a secret
        extra_env.update(attempt_env)
        if qa_run_id:
            extra_env["AIFACTORY_QA_RUN_ID"] = qa_run_id
        # #2023: last, so no earlier merge can put the bucket-wide S3 key back.
        from .job_s3_scope import scope_job_s3  # noqa: PLC0415

        await asyncio.to_thread(
            scope_job_s3,
            extra_env,
            [(correlation_key, task_id), (None, spec_id), (None, f"gate-{spec_id}")],
        )

        manifest = build_run_py_job_manifest(
            task_id=task_id,
            project_path=project_path,
            spec_id=spec_id,
            correlation_key=correlation_key,
            extra_env=extra_env,
            workspace_uri=workspace_uri,
            stop_after_planning=stop_after_planning,
            parallel=parallel,
            workers=workers,
            force=force,
            base_branch=base_branch,
            mode=mode,
        )
        namespace = manifest["metadata"]["namespace"]
        job_name = manifest["metadata"]["name"]

        owns_client = batch is None
        if owns_client:
            batch = await self._batch_api()
        try:
            undo = await asyncio.to_thread(
                _record_run,
                project_path,
                spec_id,
                worktree_path,
                None if stop_after_planning else qa_run_id,
            )
            await _create_job(batch, namespace, manifest, project_path, spec_id, undo)
            try:
                await self._store.set_worker_ref(
                    task_id, _job_ref(namespace, job_name, qa_run_id)
                )
            except BaseException:
                await _roll_back_job(
                    batch, namespace, job_name, project_path, spec_id, undo
                )
                raise
        finally:
            if owns_client:
                api = getattr(batch, "api_client", None)
                if api is not None:
                    await api.close()

        _log.info(
            "[build_backend] dispatched run.py Job %s/%s for task %s",
            sanitize_log(namespace),
            sanitize_log(job_name),
            sanitize_log(task_id),
        )
        return job_name

    async def delete_job(self, job_id: str, batch: Any = None) -> bool:
        """Delete a running build's k8s Job (RFC-0016 #671 stop path).

        Looks up the Job ref from the durable row and deletes it with Background
        propagation (so the pod is reaped too). Returns True when a delete was
        issued. The caller frees the durable slot separately (mark_terminal).
        """
        state = await self._store.get_state(job_id)
        if state is None:
            return False
        ref = state.get("worker_ref") or {}
        if ref.get("kind") != "k8s-job":
            return False
        job_name = ref.get("job_name")
        namespace = ref.get("namespace")
        if not job_name or not namespace:
            return False

        owns_client = batch is None
        if owns_client:
            batch = await self._batch_api()
        try:
            await batch.delete_namespaced_job(
                job_name, namespace, propagation_policy="Background"
            )
            _log.info(
                "[build_backend] deleted k8s Job %s/%s for task %s",
                sanitize_log(namespace),
                sanitize_log(job_name),
                sanitize_log(job_id),
            )
            return True
        finally:
            if owns_client:
                api = getattr(batch, "api_client", None)
                if api is not None:
                    await api.close()

    async def delete_running_job(
        self,
        job_id: str,
        job_name: str,
        namespace: str,
        still_due: Callable[[], bool],
    ) -> bool:
        """Delete this task's Job if it was read now and has not ended (#2422).

        False when there was nothing to end. The delete names the uid that was
        read, and ``still_due`` is asked after the read, so a Job of a newer run
        with the same name stays.
        """
        from core.job_dispatch import job_owner  # noqa: PLC0415
        from kubernetes_asyncio import client  # noqa: PLC0415

        batch = await self._batch_api()
        try:
            outcome, job = await self._read_job(batch, namespace, job_name)
            # An unreadable Job reads "running" with no object, so no owner.
            if job is None or outcome != "running" or job_owner(job) != job_id:
                return False
            if not still_due():
                return False
            await batch.delete_namespaced_job(
                job_name,
                namespace,
                body=client.V1DeleteOptions(
                    preconditions=client.V1Preconditions(uid=job.metadata.uid)
                ),
                propagation_policy="Background",
            )
            return True
        except client.ApiException as exc:
            if exc.status in (HTTPStatus.NOT_FOUND, HTTPStatus.CONFLICT):
                return False
            raise
        finally:
            api = getattr(batch, "api_client", None)
            if api is not None:
                await api.close()

    async def job_gone(self, job_id: str, batch: Any = None) -> bool:
        """Return true only when the reconstructed Job lookup returns 404."""
        job_name, namespace = _reconstructed_ref(job_id)
        owns_client = batch is None
        if owns_client:
            batch = await self._batch_api()
        try:
            return await self._job_outcome(batch, namespace, job_name) == "gone"
        finally:
            if owns_client:
                api = getattr(batch, "api_client", None)
                if api is not None:
                    await api.close()

    # -- reconcile-by-poll --------------------------------------------------

    async def reconcile_by_poll(self, job_id: str) -> str | None:
        """Reconcile one job from its durable state (apis §3 reconcile-by-poll).

        Returns the terminal ``lifecycle_state`` (``done``/``failed``/``stuck``)
        the Job wrote, or ``None`` when it is still ``running`` (or the row is
        gone). The control plane polls this rather than relying on a k8s watch
        event, so a missed event never strands a build. Pure read — terminal
        reporting is the Job's job; this only observes it.
        """
        state = await self._store.get_state(job_id)
        if state is None:
            return None
        lifecycle = state.get("lifecycle_state")
        if isinstance(lifecycle, str) and lifecycle in _TERMINAL_STATES:
            return lifecycle
        return None

    # -- reaper -------------------------------------------------------------

    async def _repair_worker_ref(
        self, job_id: str, job_name: str, namespace: str, run_id: str
    ) -> None:
        """Persist a verified reconstructed reference so later ticks take the
        ordinary path (#1606). Best-effort: reconciliation already works without
        it, so a failed write must not abort this pass."""
        try:
            await self._store.set_worker_ref(
                job_id, _job_ref(namespace, job_name, run_id)
            )
        except Exception:  # noqa: BLE001 - never crash the reaper
            _log.exception(
                "[build_backend] #1606 could not persist the reconstructed ref for %s",
                sanitize_log(job_id),
            )
            return
        _log.info(
            "[build_backend] #1606 repaired the lost worker reference for %s -> %s/%s "
            "(crashed between Job creation and the ref write)",
            sanitize_log(job_id),
            namespace,
            job_name,
        )

    async def _resolve_row_ref(
        self, batch: Any, row: dict[str, Any], *, now: float | None = None
    ) -> tuple[str, str, str, bool, str] | None:
        """``(job_name, namespace, outcome, reconstructed, run_id)`` for one row.

        Returns ``None`` when the row must be left alone this pass.

        #1606: dispatch creates the Job and only then writes the ref, so a crash
        between the two leaves a granted slot nobody claimed. Such a row used to be
        skipped here ("leave for the deadline path" — a path nested under
        ``outcome == "running"`` that cannot be reached without a job_name) and it
        held its concurrency slot forever. The Job name is deterministic, so
        rebuild it and ASK the API: the row may still have a live Job, and assuming
        otherwise would orphan a real build.

        A name is not proof of identity: check the full-id annotation before
        using any present Job's status. A 404 has no Job to check.
        """
        recorded_name = row.get("job_name")
        recorded_ns = row.get("namespace")
        reconstructed = not recorded_name or not recorded_ns
        job_name, namespace = (
            _reconstructed_ref(row["job_id"])
            if reconstructed
            else (str(recorded_name), str(recorded_ns))
        )

        from core.job_dispatch import job_owner  # noqa: PLC0415

        outcome, job = await self._read_job(batch, namespace, job_name)
        if job is not None and job_owner(job) != row["job_id"]:
            _log.warning(
                "[build_backend] Job %s/%s belongs to another task; leaving %s alone",
                sanitize_log(namespace),
                sanitize_log(job_name),
                sanitize_log(row["job_id"]),
            )
            return None
        if reconstructed and outcome == "gone":
            # #2141: no Job under a reconstructed ref is also what a dispatch
            # still populating/packing looks like. Only a row older than the
            # grace is a crashed dispatch (#1606).
            ts = _to_epoch(row.get("updated_at"))
            clock = now if now is not None else time.time()
            if ts is not None and (clock - ts) < _DISPATCH_GRACE_SECONDS:
                return None
        if reconstructed and job is not None:
            await self._repair_worker_ref(
                row["job_id"], job_name, namespace, _job_run_id(job)
            )
        return job_name, namespace, outcome, reconstructed, _job_run_id(job)

    async def reap_vanished_jobs(
        self,
        *,
        now: float | None = None,
        deadline_seconds: int | None = None,
        batch: Any = None,
    ) -> list[str]:
        """Fail ``running`` k8s-job rows whose Job vanished / blew the deadline.

        Closes the "lanes pending, no verdict" stall class (TFactory #464) at
        the orchestration layer: for each ``running`` row whose worker is a k8s
        Job, if the Job object no longer exists AND no terminal state was
        written, mark the row ``failed`` with a reason. Idempotent — a row that
        the Job already transitioned out of ``running`` is skipped.

        Returns the job_ids it reaped (for observability / tests).
        ``now``/``deadline_seconds`` let tests drive the deadline branch without
        wall-clock sleeps; in production a vanished Job (TTL-GC'd or evicted) is
        the dominant signal.
        """
        import time as _time

        reaped: list[str] = []
        rows = await self._store.get_active_kubejobs()
        if not rows:
            return reaped

        owns_client = batch is None
        if owns_client:
            batch = await self._batch_api()
        try:
            for row in rows:
                job_id = row["job_id"]
                resolved = await self._resolve_row_ref(batch, row, now=now)
                if resolved is None:
                    continue
                job_name, namespace, outcome, reconstructed, run_id = resolved

                # #857: reconcile from the Job's OWN status. The Job cannot write
                # its job-state row (mark_terminal lives only in the control
                # plane; run.py has no job-state write), so waiting for one meant
                # every SUCCESSFUL build sat here until ttlSecondsAfterFinished
                # GC'd the Job and the branch below marked it failed. The kubelet
                # already told us the answer; take it.
                if outcome == "succeeded":
                    await self._done(job_id, run_id)
                    continue
                if outcome == "failed":
                    await self._fail(
                        job_id,
                        f"k8s Job {namespace}/{job_name} reported failed "
                        "(backoffLimit=0 — one attempt, no retry)",
                    )
                    reaped.append(job_id)
                    continue

                if outcome == "running":
                    # Optional deadline guard for a wedged-but-present Job.
                    if deadline_seconds is not None:
                        updated = row.get("updated_at")
                        ts = _to_epoch(updated)
                        clock = now if now is not None else _time.time()
                        if ts is not None and (clock - ts) > deadline_seconds:
                            await self._fail(
                                job_id,
                                f"k8s Job {namespace}/{job_name} exceeded the "
                                f"control-plane deadline ({deadline_seconds}s) "
                                "without a terminal write",
                            )
                            reaped.append(job_id)
                    continue

                # Job is gone but the row is still running → it vanished without
                # writing a terminal state. Don't strand it. Post-#857 this is a
                # GENUINE anomaly (evicted / GC'd before any tick observed it),
                # not the everyday path it used to be.
                await self._fail(
                    job_id, _vanished_reason(namespace, job_name, reconstructed)
                )
                reaped.append(job_id)
        finally:
            if owns_client:
                api = getattr(batch, "api_client", None)
                if api is not None:
                    await api.close()
        return reaped

    async def sweep_orphan_jobs(
        self, *, now: float | None = None, batch: Any = None
    ) -> list[str]:
        """Sweep unfinished orphans after grace and cap retained finished Jobs."""
        import time as _time  # noqa: PLC0415

        try:
            rows = await self._store.get_active_kubejobs()
        except Exception:  # noqa: BLE001 - uncertain ownership leaves Jobs alone
            _log.exception("[build_backend] #1714 could not read Job owners")
            return []
        owned = {
            row["job_name"] or _reconstructed_ref(row["job_id"])[0] for row in rows
        }
        owned_ids = {row["job_id"] for row in rows}
        from .spec_job_backend import live_spec_job_names  # noqa: PLC0415

        owned |= live_spec_job_names()
        namespace = _dispatch_namespace()
        owns_client = batch is None
        if owns_client:
            batch = await self._batch_api()
        try:
            try:
                listing = await batch.list_namespaced_job(
                    namespace, label_selector=_SWEEP_SELECTOR
                )
            except Exception as exc:  # noqa: BLE001 - uncertain list leaves Jobs alone
                _log.warning(
                    "[build_backend] #1714 could not list build Jobs in %s "
                    "(status=%s; 403 means missing Jobs list RBAC): %s",
                    namespace,
                    getattr(exc, "status", None),
                    exc,
                )
                return []

            clock = now if now is not None else _time.time()
            swept: list[str] = []
            orphans = _sweep_candidates(listing.items or [], owned, owned_ids, clock)
            for name, uid in orphans:
                if sweep_dry_run():
                    _log.warning(
                        "[build_backend] #1714 dry-run: would delete orphan Job %s/%s",
                        namespace,
                        name,
                    )
                    swept.append(name)
                    continue
                try:
                    from kubernetes_asyncio import client  # noqa: PLC0415

                    await batch.delete_namespaced_job(
                        name,
                        namespace,
                        body=client.V1DeleteOptions(
                            preconditions=client.V1Preconditions(uid=uid)
                        ),
                        propagation_policy="Background",
                    )
                except Exception as exc:  # noqa: BLE001 - continue with other Jobs
                    if getattr(exc, "status", None) == _HTTP_CONFLICT:
                        _log.warning(
                            "[build_backend] #1714 orphan Job %s/%s was replaced; skipping",
                            namespace,
                            name,
                        )
                        continue
                    if getattr(exc, "status", None) != 404:  # noqa: PLR2004 - HTTP Not Found
                        _log.warning(
                            "[build_backend] #1714 could not delete orphan Job %s/%s: %s",
                            namespace,
                            name,
                            exc,
                        )
                        continue
                swept.append(name)
            return swept
        finally:
            if owns_client:
                api = getattr(batch, "api_client", None)
                if api is not None:
                    await api.close()

    async def _done(self, job_id: str, run_id: str = "") -> None:
        """Mark a build done from the Job's own success (#857).

        The counterpart to :meth:`_fail`. Idempotent via the store, so observing
        the same succeeded Job on several 15s ticks before its TTL expires is a
        harmless no-op after the first.
        """
        try:
            if not _mark_settling(job_id, run_id):
                return  # the row stays; the next tick looks again
            if not run_id:
                await self._store.mark_terminal(job_id, "done")
            elif not await self._store.mark_terminal(job_id, "done", run_id=run_id):
                return  # another server ended this run, and finishes it
            _log.info(
                "[build_backend] build %s done (k8s Job reported succeeded)", job_id
            )
        except Exception:  # noqa: BLE001 - reconcile must never crash the loop
            _log.exception("[build_backend] could not mark %s done", job_id)
            return
        # #852: fires once (the row leaves ``running`` above, so the reaper never
        # revisits it). Guarded — a completion-emit failure must not crash the
        # reconcile loop or re-strand the (already ``done``) build.
        if self._on_done is not None:
            try:
                await self._on_done(*((job_id, run_id) if run_id else (job_id,)))
            except Exception:  # noqa: BLE001
                _log.exception(
                    "[build_backend] on_done hook raised for %s (ignored)", job_id
                )

    async def _fail(self, job_id: str, reason: str) -> None:
        """Mark a stranded build failed (idempotent via the store)."""
        try:
            await self._store.mark_terminal(job_id, "failed", error=reason)
            _log.warning("[build_backend] reaped stranded build %s: %s", job_id, reason)
        except Exception:  # noqa: BLE001 - reaper must never crash the loop
            _log.exception("[build_backend] could not reap %s", job_id)
            return
        # Mirrors ``_done`` exactly, and for the same reason (#1430): the row
        # write is not visible to the task, so without this the build is failed
        # in the store and running everywhere a human or CFactory looks.
        # Guarded the same way — a hook failure must not crash the reconcile
        # loop or re-strand an already-failed build.
        if self._on_fail is not None:
            try:
                await self._on_fail(job_id, reason)
            except Exception:  # noqa: BLE001
                _log.exception(
                    "[build_backend] on_fail hook raised for %s (ignored)", job_id
                )

    @staticmethod
    async def _job_outcome(batch: Any, namespace: str, job_name: str) -> str:
        return (await KubeJobBuildBackend._read_job(batch, namespace, job_name))[0]

    @staticmethod
    async def _read_job(
        batch: Any, namespace: str, job_name: str
    ) -> tuple[str, Any | None]:
        """The Job's real state: ``succeeded`` | ``failed`` | ``running`` | ``gone``.

        #857: this used to be ``_job_exists`` and returned a bool, discarding the
        Job object it had just fetched — including ``.status.succeeded``. That was
        the whole bug: ``job_dispatch``'s contract says "the Job writes its own
        job-state row", but NOTHING in ``apps/backend`` can — ``mark_terminal``
        exists only in the control plane, and ``run.py`` has no job-state write at
        all. So no build ever wrote a terminal row; the reaper waited out
        ``ttlSecondsAfterFinished`` (300s), found the Job GC'd, and marked every
        SUCCESSFUL build failed -> human_review. The kubelet's verdict was in hand
        on every 15s tick and thrown away.

        ``.status.succeeded``/``.failed`` is authoritative here: ``backoffLimit:
        0`` means exactly one attempt, so the counts are unambiguous.

        A 404 means gone. Any other error is reported as ``running`` — fail safe,
        never reap a build we could not verify (unchanged from ``_job_exists``).
        """
        try:
            job = await batch.read_namespaced_job(job_name, namespace)
        except Exception as exc:  # noqa: BLE001
            if getattr(exc, "status", None) == 404:
                return "gone", None
            _log.warning(
                "[build_backend] could not verify Job %s/%s (%s) — assuming present",
                namespace,
                job_name,
                exc,
            )
            return "running", None
        status = getattr(job, "status", None)
        if (getattr(status, "succeeded", None) or 0) >= 1:
            return "succeeded", job
        if (getattr(status, "failed", None) or 0) >= 1:
            return "failed", job
        return "running", job


def _dispatch_namespace() -> str:
    """The namespace builds are dispatched into — same resolution as dispatch.

    Read from the environment rather than remembered on the row, so a
    reconstructed reference (#1606) lands where ``_build_manifest`` put the Job.
    """
    return (
        os.environ.get(_ENV_NAMESPACE, _DEFAULT_NAMESPACE).strip() or _DEFAULT_NAMESPACE
    )


def _reconstructed_ref(job_id: str) -> tuple[str, str]:
    """Rebuild the (job_name, namespace) a build's Job was created with.

    ``job_dispatch.job_name`` is deterministic — ``factory-<service>-<short id>``
    — and a build dispatches with ``job_id=task_id``, so the inputs that named
    the Job are still on the row even when the ref write never happened (#1606).

    The name alone is not proof of identity. Callers must check the Job's
    ``factory.io/job-id-full`` annotation before writing any terminal state.
    """
    # Lazy for the same reason as the other core.* imports in this file: ``core``
    # joins sys.path at startup, so a module-level import would not resolve on a
    # pure web-server import path.
    from core.job_dispatch import job_name as build_job_name  # noqa: PLC0415

    return build_job_name("aifactory", job_id), _dispatch_namespace()


def _vanished_reason(namespace: str, job_name: str, reconstructed: bool) -> str:
    """Why a ``running`` row is being failed when its Job is not there.

    #1606: for a RECONSTRUCTED reference a 404 is consistent with "the Job was
    never created" (the leak this frees) and, less likely, "created under a
    colliding name" — the label check cannot run with nothing to read. Name the
    case so the two stay separable in the logs afterwards.
    """
    if reconstructed:
        return (
            f"no k8s Job {namespace}/{job_name}: no worker ever claimed this slot "
            "and no Job exists under the name dispatch would have used (crashed "
            "between Job creation and the ref write, or never dispatched)"
        )
    return (
        f"k8s Job {namespace}/{job_name} disappeared without a terminal write "
        "(evicted / GC'd / crashed before report)"
    )


def _to_epoch(value: Any) -> float | None:
    """Best-effort epoch seconds from a datetime / number, else None."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    ts = getattr(value, "timestamp", None)
    if callable(ts):
        try:
            # job_states timestamps are naive UTC (func.now()); .timestamp()
            # would read them as local time.
            if getattr(value, "tzinfo", 1) is None:
                value = value.replace(tzinfo=UTC)
                ts = value.timestamp
            return float(ts())
        except Exception:  # noqa: BLE001
            return None
    return None
