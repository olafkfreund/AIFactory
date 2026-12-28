"""Spec-creation entry point — SpecCreationMixin (#703).

start_spec_creation (scaffolds a new spec dir, resolves a pooled credential,
spawns the spec-creation agent subprocess and wires up monitoring), lifted out
of the AgentService god-class into a mixin. AgentService inherits this mixin;
the method runs as a bound method via the MRO, so external callers
(agent.start_spec_creation(...)) are unchanged.
"""

from __future__ import annotations

import asyncio
import importlib
import logging
import os
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from factory_common.logsafe import sanitize_log

from server.background import close_when_ended, spawn
from server.specpath import spec_dir_for
from server.utils.subprocess_env import dotenv_key_blocked, make_subprocess_env

from . import project_settings_store
from .agent_task_models import TaskProgress
from .build_backend import (
    BuildBackendUnavailableError,
    GatedTaskRefusedError,
    backend_config_error,
    inpod_agent_refusal,
    subprocess_gate_refusal,
)
from .spec_job_backend import (
    KubeJobSpecBackend,
    SpecJobProcess,
    spec_kubejob_enabled,
)
from .task_phase import TaskPhase

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from .fixer_claim import FixerClaim


def _load_spec_env(path: Path, env: dict[str, str]) -> None:
    with path.open() as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                key = key.strip()
                value = value.strip()
                if key not in env and not dotenv_key_blocked(key):
                    env[key] = value


def build_chain_args(kubejob_enabled: bool) -> list[str]:
    """Extra spec_runner args controlling whether it chains into the build.

    ``spec_runner`` runs the build itself via ``os.execv(run.py …)`` unless
    ``--no-build``. Under the kubejob backend that chain is a SECOND execution
    of the same task: the build runs in-pod on the data-PVC worktree while the
    dispatched Job re-runs it from a main-based clone, finds the build already
    complete, gates a tree holding none of the work and pushes that tree's HEAD
    — landing the task branch at main with the real commits stranded on the PVC
    (#1538). Empty in-pod (today's behaviour), ``--no-build`` under kubejob.
    """
    return ["--no-build"] if kubejob_enabled else []


def _spec_phase_model(metadata: dict[str, Any]) -> str | None:
    """The ``--model`` for spec creation: a gateway phase route (#2108), else the
    auto profile's ``phaseModels.spec``, else None (the runner's default)."""
    # import_module: the mypy ratchet cannot resolve backend-local packages.
    routed = importlib.import_module("phase_config").phase_route_model("spec", metadata)
    if isinstance(routed, str) and routed:
        return routed
    if metadata.get("isAutoProfile") and metadata.get("phaseModels"):
        spec_model = metadata["phaseModels"].get("spec")
        return spec_model if isinstance(spec_model, str) else None
    return None


class SpecCreationMixin:
    """Spec-creation entry point for AgentService."""

    if TYPE_CHECKING:
        # Attributes/methods provided by the concrete host (AgentService) and
        # sibling mixins; declared so mypy resolves the self.* refs (#703 pattern).
        backend_path: Any
        running_tasks: dict[str, Any]
        between_runs: Any  # AgentService (#2523)
        _store_enabled: bool
        _spec_creation_procs: dict[str, Any]
        _spec_claims: dict[str, FixerClaim]
        _spec_dirs: dict[str, Any]
        _task_profiles: dict[str, Any]
        _task_sequence_numbers: dict[str, Any]
        _task_start_times: dict[str, Any]
        _task_user_ids: dict[str, Any]
        _emit_progress: Callable[..., Any]
        _monitor_process: Callable[..., Any]
        _process_output: Callable[..., Any]
        _marker_nonce_env: Callable[..., dict[str, str]]
        _resolve_claude_token_pooled: Callable[..., Any]
        _kubejob_backend_enabled: Callable[..., bool]
        _release_task_credential: Callable[[str], None]
        claim_fixer: Callable[[str], Awaitable[FixerClaim | None]]

    async def end_spec_claim(self, task_id: str) -> None:
        """Give up the claim held while this server writes the spec (#2495)."""
        if claim := self._spec_claims.pop(task_id, None):
            await claim.release()

    async def start_spec_creation(  # noqa: PLR0913 - the spawn's arguments plus claim
        self,
        task_id: str,
        project_path: Path,
        title: str,
        description: str,
        complexity: str | None = None,
        auto_continue: bool = True,
        user_id: str = "",
        claim: FixerClaim | None = None,
    ) -> asyncio.subprocess.Process | SpecJobProcess:
        """Start spec creation, holding the task's claim while it runs (#2495).

        So every replica sees the task as busy. ``claim`` is one the caller
        already holds and hands over.
        """
        held = claim or await self.claim_fixer(task_id)
        if held is None:
            raise ValueError(f"Task {task_id} is busy: a build, a spec or a fixer")
        # Before the spawn: the exit monitor releases it, however soon it ends.
        self._spec_claims[task_id] = held
        try:
            return await self._spawn_spec_creation(
                task_id,
                project_path,
                title,
                description,
                complexity,
                auto_continue,
                user_id,
            )
        finally:
            # running_tasks is set in the step that spawns the exit monitor, which
            # releases from then on, also when the start fails or is cancelled.
            if task_id in self.running_tasks:
                held.followed = True
            else:
                self._spec_claims.pop(task_id, None)
                if claim is None:  # else the caller releases it
                    await held.release()

    async def _spawn_spec_creation(
        self,
        task_id: str,
        project_path: Path,
        title: str,
        description: str,
        complexity: str | None = None,
        auto_continue: bool = True,
        user_id: str = "",
    ) -> asyncio.subprocess.Process | SpecJobProcess:
        """Start spec creation for a task."""

        logger = logging.getLogger(__name__)
        if task_id in self.running_tasks or self.between_runs(task_id):
            raise ValueError(f"Task {task_id} is already running")
        # #1932: kubejob without a store drops --no-build, so refuse before the spawn.
        if problem := backend_config_error(self._store_enabled):
            raise BuildBackendUnavailableError(f"Spec creation refused: {problem}")

        # Parse spec_id from task_id (format: "project_id:spec_id")
        if ":" in task_id:
            _, spec_id = task_id.split(":", 1)
            spec_dir = spec_dir_for(project_path, spec_id)
        else:
            # Fallback: no project ID prefix (shouldn't happen in web mode)
            spec_dir = None
            spec_id = None
        if problem := subprocess_gate_refusal(spec_dir):
            raise GatedTaskRefusedError(problem)
        use_job = spec_kubejob_enabled()
        if not use_job and (problem := inpod_agent_refusal()):
            raise BuildBackendUnavailableError(f"Spec creation refused: {problem}")
        if use_job and spec_dir is None:
            raise BuildBackendUnavailableError(
                "Spec creation refused: task has no spec directory"
            )

        # Fix 5: Check if task requires manual review before coding
        # If requireReviewBeforeCoding is true, DON'T auto-approve (let user review the plan)
        should_auto_approve = True  # Default for web mode
        spec_phase_model = None  # Model for spec creation phase
        if spec_dir:
            task_metadata_file = spec_dir / "task_metadata.json"
            if task_metadata_file.exists():
                try:
                    import json

                    metadata = json.loads(task_metadata_file.read_text())
                    if metadata.get("requireReviewBeforeCoding", False):
                        should_auto_approve = False
                        logger.info(
                            "[AgentService] Task %s requires manual review - NOT auto-approving spec",
                            sanitize_log(task_id),
                        )
                    spec_phase_model = _spec_phase_model(metadata)
                except (json.JSONDecodeError, OSError) as e:
                    # FAIL CLOSED. `should_auto_approve` defaults to True and
                    # the ONLY thing that clears it is
                    # `requireReviewBeforeCoding` above. Swallowing this left it
                    # True, so an unreadable task_metadata.json meant the spec
                    # was AUTO-APPROVED without review -- the opposite of what
                    # the flag exists to do (AIFactory#1384, TFactory#1139).
                    should_auto_approve = False
                    logger.warning(
                        "[AgentService] Could not read task_metadata.json (%s); "
                        "withholding auto-approval so a human decides",
                        sanitize_log(str(e)),
                    )

            # PFactory governed specs (epic #327 / #329): PFactory already ran its
            # architecture/security/best-practice/feasibility gates AND a human
            # approved the plan, so AIFactory skips its own up-front plan-review
            # gate and proceeds straight to execution planning — force
            # auto-approve, overriding any requireReviewBeforeCoding.
            requirements_file = spec_dir / "requirements.json"
            if requirements_file.exists():
                try:
                    import json

                    backend_path = str(self.backend_path)
                    if backend_path not in sys.path:
                        sys.path.insert(0, backend_path)
                    from pfactory.taxonomy import is_governed_requirements

                    requirements = json.loads(requirements_file.read_text())
                    if is_governed_requirements(requirements):
                        should_auto_approve = True
                        logger.info(
                            f"[AgentService] Task {sanitize_log(task_id)} is a governed PFactory "
                            "spec — auto-approving (skipping plan-review gate)"
                        )
                except (json.JSONDecodeError, OSError, ImportError) as e:
                    logger.warning(
                        "[AgentService] PFactory governance check failed for %s: %s",
                        sanitize_log(task_id),
                        sanitize_log(e),
                    )

        # Build command
        cmd = [
            sys.executable,
            str(self.backend_path / "runners" / "spec_runner.py"),
            "--task",
            f"{title}\n\n{description}",
            "--project-dir",
            str(project_path),
        ]

        # RFC-0016 control/execution split: spec_runner chains straight into the
        # build via os.execv(run.py) unless told not to. With the kubejob backend
        # on, that chain runs the WHOLE build in-pod on the data-PVC worktree
        # while the Job separately re-runs it from a main-based clone — two
        # executions of the same task. The Job then finds the build "already
        # complete", gates a tree holding none of the work, and pushes that
        # tree's HEAD, so the task branch lands at main with the real commits
        # stranded on the PVC (#1538). Spec here, build in the Job.
        # A delegated task stops after the spec in every mode (#2399): the exit
        # monitor delegates it, and it must not also be built here.
        delegated = False
        if spec_dir is not None:
            from server.project_registry import load_projects  # noqa: PLC0415

            from .delegation_runner import delegation_issue  # noqa: PLC0415

            project_id = task_id.split(":", 1)[0]
            project = load_projects().get(project_id, {})
            delegated = delegation_issue(project_id, project, spec_dir) is not None
        chain_args = build_chain_args(self._kubejob_backend_enabled() or delegated)
        cmd.extend(chain_args)
        if chain_args:
            logger.info(
                "[AgentService] Spec creation stops after the spec (kubejob Job "
                "build #1538, or delegation #2399)"
            )

        # Pass spec phase model if configured (multi-model support)
        if spec_phase_model:
            cmd.extend(["--model", spec_phase_model])
            logger.info(
                "[AgentService] [Model: %s] Starting spec creation for %s",
                sanitize_log(spec_phase_model),
                sanitize_log(task_id),
            )
        else:
            logger.info(
                "[AgentService] [Model: sonnet] Starting spec creation for %s (default)",
                sanitize_log(task_id),
            )

        # Fix 1: Only auto-approve if task doesn't require manual review
        if should_auto_approve:
            cmd.append("--auto-approve")

        # Fix 4: Pass existing spec directory to prevent duplicate task creation
        if spec_dir:
            cmd.extend(["--spec-dir", str(spec_dir)])

        if complexity:
            cmd.extend(["--complexity", complexity])

        # Set environment — scrub ANTHROPIC_API_KEY so spawned subprocesses
        # can never silently bill the direct-API account (OAuth-only policy;
        # see apps/backend/core/auth.py).
        env = await asyncio.to_thread(
            make_subprocess_env, github=True, project_path=project_path
        )
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        # Run Claude in non-interactive mode - bypass permission prompts
        env["CLAUDE_CODE_ENTRYPOINT"] = "cli"  # Signal non-interactive mode
        env["CI"] = "true"  # Many CLI tools use this to detect non-interactive mode

        # Quick Mode for simple tasks (safety net if simple task reaches spec creation)
        if complexity == "simple":
            env["QUICK_MODE"] = "true"
            logger.info(
                f"[AgentService] Quick Mode enabled for spec creation task {sanitize_log(task_id)}"
            )

        # Load backend .env file for graphiti and other settings
        backend_env_file = self.backend_path / ".env"
        if backend_env_file.exists():
            try:
                _load_spec_env(backend_env_file, env)
                logger.info("[AgentService] Loaded backend .env for spec creation")
            except Exception as e:
                logger.warning(f"[AgentService] Failed to load backend .env: {e}")

        # Project settings store: allowlisted project settings only (#1745, #1795)
        await project_settings_store.load_project_env(project_path, env)

        # Get OAuth token from the pool (#670) so concurrent builds draw DISTINCT
        # credentials; returned to the pool when this build ends.
        token, profile_id, profile_name = self._resolve_claude_token_pooled(task_id)
        if token:
            env["CLAUDE_CODE_OAUTH_TOKEN"] = token
            logger.info(
                f"[AgentService] Using Claude profile for spec creation: {profile_name} ({profile_id})"
            )
            # Store for potential retry tracking
            self._task_profiles[task_id] = {
                "profileId": profile_id,
                "profileName": profile_name,
                "attempt": 1,
                "model": spec_phase_model or "sonnet",
            }
        else:
            logger.warning(
                "[AgentService] No Claude OAuth token available for spec creation"
            )
            self._task_profiles[task_id] = {
                "attempt": 1,
                "model": spec_phase_model or "sonnet",
            }

        env.update(await project_settings_store.mcp_spawn_env(project_path))
        # #1929: after make_subprocess_env(), which denies this name.
        env.update(self._marker_nonce_env(task_id))

        proc: asyncio.subprocess.Process | SpecJobProcess
        if use_job:
            try:
                if spec_id is None or spec_dir is None:
                    # Refused above already; this narrows the types for mypy.
                    raise BuildBackendUnavailableError(
                        "Spec creation refused: task has no spec directory"
                    )
                proc = await KubeJobSpecBackend().dispatch(
                    task_id=task_id,
                    project_path=project_path,
                    spec_id=spec_id,
                    spec_dir=spec_dir,
                    task_text=f"{title}\n\n{description}",
                    model=spec_phase_model,
                    complexity=complexity,
                    auto_approve=should_auto_approve,
                    oauth_token=token,
                    mcp_env=await project_settings_store.mcp_spawn_env(project_path),
                    marker_nonce=self._marker_nonce_env(task_id)[
                        "AIFACTORY_MARKER_NONCE"
                    ],
                )
            except BaseException:
                # A refused dispatch must hand the pooled credential back.
                self._release_task_credential(task_id)
                raise
        else:
            # Start subprocess with a pseudo-TTY to prevent "Stream closed" errors
            # Claude Code CLI expects a TTY for permission handling
            import pty

            master_fd, slave_fd = pty.openpty()
            try:
                # #363: optional OS sandbox — passthrough unless AIFACTORY_AGENT_SANDBOX
                # is set and bwrap is installed (zero behaviour change by default).
                from .sandbox import build_sandboxed_command

                cmd = build_sandboxed_command(cmd, project_path)

                proc = await asyncio.create_subprocess_exec(
                    *cmd,
                    stdin=slave_fd,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    cwd=str(project_path),
                    env=env,
                    # Own session/process group so stop_task can kill the WHOLE tree —
                    # run.py spawns coder subprocesses (Claude SDK, git); without this,
                    # proc.terminate() only signals run.py and the children orphan and
                    # keep running (the stop-resistance bug).
                    start_new_session=True,
                )
            except BaseException:
                os.close(master_fd)
                raise
            finally:
                os.close(slave_fd)  # the child has its own
            close_when_ended(proc, master_fd)

        self.running_tasks[task_id] = proc
        self._spec_creation_procs[task_id] = proc

        # Initialize tracking for sequence numbers and start time
        self._task_sequence_numbers[task_id] = 0
        self._task_start_times[task_id] = datetime.now(UTC).isoformat()
        if user_id:
            self._task_user_ids[task_id] = user_id
        # Store spec directory for reading implementation plans during progress updates
        self._spec_dirs[task_id] = spec_dir

        # Start output processing in background
        spawn(self._process_output(task_id, proc.stdout, is_stderr=False))
        spawn(self._process_output(task_id, proc.stderr, is_stderr=True))

        # Start process monitor to clean up when finished
        # Pass project_path so monitor can detect created spec and check for review state
        # Pass cmd and env so model fallback can retry with a different model on failure
        spawn(
            self._monitor_process(
                task_id,
                proc,
                project_path=project_path,
                cmd=None if use_job else cmd,
                env=None if use_job else env,
            )
        )

        # Emit initial progress (50% within spec_creation phase → 10% overall)
        await self._emit_progress(
            TaskProgress(
                task_id=task_id,
                phase=TaskPhase.SPEC_CREATION,
                message="Starting spec creation...",
                percentage=50,
            )
        )

        # Epic #44 — Live Console also covers the spec-creation phase, not just
        # the build phase, so the whole agent run is streamable. No-op when
        # rmux is off; _process_output tees this subprocess's output into the
        # passive FIFO. The build phase re-uses the same spec_id session.
        from ..rmux.integration import create_if_enabled as _rmux_create

        if spec_id is not None:
            try:
                await _rmux_create(spec_id, project_path, " ".join(cmd))
            except Exception:
                logger.warning(
                    "[AgentService] rmux create hook (spec creation) raised (ignored); "
                    "spec_id=%s",
                    sanitize_log(spec_id),
                )

        return proc
