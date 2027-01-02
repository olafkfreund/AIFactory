"""
Parallel Phase Integration (#376)
=================================

Wires the provider-agnostic wave orchestrator
(:func:`agents.parallel_runner.run_parallel_phase`) to the real AIFactory
primitives — child git worktrees, the SDK/provider clients, agent sessions, and
the canonical implementation plan.

The orchestrator owns the *control flow* (which subtasks run together, in what
order, when to merge); this module owns the *side effects* of one subtask:

    run_subtask   -> create an isolated child worktree, run the agent session
                     there, commit. Concurrent & isolated (no shared writes).
    merge_subtask -> merge the child branch back into the task branch.
                     Called sequentially by the orchestrator.
    mark_complete -> record completion in the canonical plan.
                     Called sequentially by the orchestrator.

Everything here is opt-in (only reached when ``--parallel`` is set and a phase
is ``parallel_safe`` with >=2 pending subtasks) and defensive: any failure marks
that subtask failed/unmerged so the caller falls back to serial execution for it
— the default serial path is never affected.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from core.client import create_client
from core.file_utils import atomic_write
from core.git_metadata import GitMetadataChangedError, check_git_metadata
from implementation_plan.plan import ImplementationPlan
from phase_config import (
    get_provider_extra_kwargs,
    infer_provider_from_model,
)
from prompt_generator import (
    format_context_for_prompt,
    generate_subtask_prompt,
    get_relative_spec_path,
    load_subtask_context,
)
from providers.factory import get_provider
from run_gates import RunGates
from task_logger import LogPhase, TaskLogger

from .act_loop_hooks import charge_tokens
from .completion_gate import completion_refusal
from .memory_manager import get_graphiti_context, save_session_memory
from .model_identity import record_identity
from .parallel_runner import PhaseRunResult, SubtaskResult, run_parallel_phase
from .questions import (
    REQUEST_FILE,
    QuestionCheckpointError,
    StepAnswers,
    check_question_dir,
    clear_question_request,
    collect_question_request,
    list_questions,
    question_run_id,
    stamp_question,
    validate_question,
)
from .session import run_session_guarded
from .test_evidence import read_test_evidence, record_subtask_completed
from .token_attribution import PromptSegments, TurnUsage, record_turn
from .utils import (
    record_subtask_completion,
    record_subtask_started,
    sync_plan_to_source,
)
from .wave_log import WaveRecorder

if TYPE_CHECKING:
    from core.worktree import WorktreeManager

logger = logging.getLogger(__name__)


async def gated_mark_complete(
    subtask: Any,
    *,
    plan_path: Path,
    source_spec_dir: Path | None,
    project_dir: Path,
    evidence: dict[str, Any],
) -> bool:
    """Record a wave subtask's completion — through the gates the serial coder
    passes (#1177). Returns False when a gate refused it.

    Module-level rather than a closure so the wave completion path is directly
    testable: this is the function that decides whether a wave child is allowed
    to be called "completed".

    ``project_dir`` is the task worktree *after* this child's merge-back, so the
    gates judge the tree that ships. ``evidence`` was read from the child's own
    worktree spec dir before the merge deleted it (see ``run_subtask``).
    """
    subtask_dict = subtask.to_dict() if hasattr(subtask, "to_dict") else dict(subtask)
    try:
        refusal = completion_refusal(subtask_dict, project_dir, evidence)
    except Exception as exc:  # noqa: BLE001 - a gate that errored has not passed
        # Fails closed, exactly as the serial path does (an exception there
        # leaves the plan unwritten): a control that could not measure must not
        # read as clean. The subtask is redone serially, where the same gate runs.
        logger.error("[parallel] completion gate ERRORED for %s: %s", subtask.id, exc)
        return False
    if refusal:
        logger.error("[parallel] completion REFUSED for %s: %s", subtask.id, refusal)
        return False
    # Close this subtask's evidence window, exactly as the serial funnel does
    # (#1187) — and in the same ledger, since ``plan_path`` is
    # ``spec_dir/implementation_plan.json`` and ``spec_dir`` is what both the
    # serial gate and this engine's own fallback read. Writing to the child's
    # spec dir instead would be lost: the merge deletes that worktree.
    record_subtask_completed(plan_path.parent, subtask.id)
    if not record_subtask_completion(subtask.id, plan_path, source_spec_dir):
        logger.error(
            "[parallel] mark_complete %s: completion not recorded "
            "(plan not found at %s or source %s)",
            subtask.id,
            plan_path,
            source_spec_dir,
        )
    return True


# Cache for the lazily-loaded web-server completion module (#45 P1). The backend
# runs as a separate subprocess and must NOT import the web-server package (see
# agents/inbox.py); so the live per-worker sub-event reuses the SAME emitter the
# terminal event uses by loading that single stdlib-only module BY FILE PATH —
# its only web-server imports are relative and guarded inside functions, so the
# module loads standalone. Sentinel ``False`` = a load attempt already failed
# (never retry); ``None`` = not yet attempted.
_completion_mod: Any = None


def _load_completion_emitter() -> Any:
    """Best-effort handle to the web-server completion emitter (#45 P1).

    Returns the loaded module, or ``None`` if it cannot be located/loaded (in
    which case live sub-event emission silently no-ops — additive + best-effort,
    exactly the terminal event's contract). Never raises.
    """
    global _completion_mod
    if _completion_mod is not None:
        return _completion_mod or None
    try:
        import importlib.util

        # This module file lives at apps/backend/agents/parallel_integration.py;
        # the emitter is its sibling app apps/web-server/server/services/.
        comp_path = (
            Path(__file__).resolve().parents[2]
            / "web-server"
            / "server"
            / "services"
            / "completion.py"
        )
        if not comp_path.exists():
            _completion_mod = False
            return None
        spec = importlib.util.spec_from_file_location(
            "aifactory_completion_emitter",
            comp_path,
            # Package-style load so completion.py's relative `.billing` import
            # resolves against its sibling directory (#2064).
            submodule_search_locations=[str(comp_path.parent)],
        )
        if spec is None or spec.loader is None:
            _completion_mod = False
            return None
        mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = mod  # relative imports look the package up here
        try:
            spec.loader.exec_module(mod)
        except BaseException:
            sys.modules.pop(spec.name, None)
            raise
        _completion_mod = mod
        return mod
    except Exception:  # noqa: BLE001 — emitter is optional; never break a build
        _completion_mod = False
        return None


def emit_worker_live_event(
    *,
    spec_dir: Path,
    project_dir: Path,
    worker_id: str,
    subtask_id: str | None,
    provider: str | None,
    model: str | None,
    agent_phase: str | None,
    input_tokens: int,
    output_tokens: int,
    cost_usd: float,
    duration_ms: int,
) -> None:
    """Emit ONE live per-worker sub-event as this worker finishes (#45 P1).

    Reuses the terminal event's emitter + transport via the lazily-loaded
    completion module. Fully best-effort: any failure (module missing, transport
    down, slow webhook) is swallowed so it can NEVER fail or slow a build —
    identical contract to the existing terminal completion event. The terminal
    event at task end is unchanged (still fires, now with v1.3 rollups).

    ``spec_id`` / ``task_id`` / ``project_id`` are reconstructed the same way the
    web-server's terminal emit derives them (``spec_id = spec_dir.name``,
    ``task_id`` from env ``AIFACTORY_TASK_ID``, falling back to
    ``<project_dir.name>:<spec_id>``) so the live sub-event shares the terminal
    event's correlation key (#1972).
    """
    try:
        mod = _load_completion_emitter()
        if mod is None:
            return
        spec_id = spec_dir.name
        task_id = os.environ.get("AIFACTORY_TASK_ID") or f"{project_dir.name}:{spec_id}"
        project_id = task_id.split(":", 1)[0]
        worker_rec = {
            "worker_id": worker_id,
            "subtask_id": subtask_id,
            "provider": provider,
            "model": model,
            "agent_phase": agent_phase,
            "input_tokens": int(input_tokens),
            "output_tokens": int(output_tokens),
            "total_tokens": int(input_tokens) + int(output_tokens),
            "cost_usd": float(cost_usd or 0.0),
            "duration_ms": int(duration_ms),
        }
        mod.emit_worker_completion(
            spec_dir=spec_dir,
            task_id=task_id,
            spec_id=spec_id,
            project_id=project_id,
            worker=worker_rec,
        )
    except Exception:  # noqa: BLE001 — a live sub-event must never break a build
        logger.debug("[parallel] worker live event skipped", exc_info=True)


def emit_worker_progress_heartbeat(
    *,
    spec_dir: Path,
    project_dir: Path,
    worker_id: str,
    subtask_id: str | None,
    provider: str | None,
    model: str | None,
    agent_phase: str | None,
    total_tokens: int,
    cost_usd: float,
    elapsed_ms: int,
) -> None:
    """Emit ONE throttled per-worker PROGRESS heartbeat for a RUNNING worker
    (#45 Tier 2).

    Reuses the SAME completion emitter + transport as the terminal/worker_done
    events via the lazily-loaded completion module (loaded by file path across
    the subprocess/web-server import boundary). Fully best-effort and bounded:
    the emitter throttles to at most one heartbeat per worker_id per ~10s window,
    and any failure (module missing, transport down/slow) is swallowed here too —
    so a heartbeat can NEVER fail, slow, or block the build. The one-shot
    ``worker_done`` event still fires unchanged when the worker finishes.

    ``spec_id`` / ``task_id`` / ``project_id`` are reconstructed exactly as the
    terminal/worker emits derive them, so the heartbeat shares the same
    correlation key.
    """
    try:
        mod = _load_completion_emitter()
        if mod is None or not hasattr(mod, "emit_worker_progress"):
            return
        spec_id = spec_dir.name
        task_id = os.environ.get("AIFACTORY_TASK_ID") or f"{project_dir.name}:{spec_id}"
        project_id = task_id.split(":", 1)[0]
        worker_rec = {
            "worker_id": worker_id,
            "subtask_id": subtask_id,
            "provider": provider,
            "model": model,
            "agent_phase": agent_phase,
            "total_tokens": int(total_tokens),
            "cost_usd": float(cost_usd or 0.0),
            "elapsed_ms": int(elapsed_ms),
        }
        mod.emit_worker_progress(
            spec_dir=spec_dir,
            task_id=task_id,
            spec_id=spec_id,
            project_id=project_id,
            worker=worker_rec,
        )
    except Exception:  # noqa: BLE001 — a progress heartbeat must never break a build
        logger.debug("[parallel] worker progress heartbeat skipped", exc_info=True)


def _task_branch(project_dir: Path) -> str:
    """Return the current branch of the task worktree (merge target)."""
    result = subprocess.run(
        ["git", "rev-parse", "--abbrev-ref", "HEAD"],
        cwd=project_dir,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return result.stdout.strip() or "HEAD"


def _head_commit(path: Path) -> str | None:
    """Return the HEAD commit hash at a worktree path (None if unavailable)."""
    result = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=path,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return result.stdout.strip() or None if result.returncode == 0 else None


async def _capture_memory(
    *,
    subtask: Any,
    child_spec_dir: Path,
    child_path: Path,
    commit_before: str | None,
    success: bool,
    recovery_manager: Any,
    memory_lock: asyncio.Lock,
    canonical_spec_dir: Path,
    canonical_project_dir: Path,
) -> None:
    """Extract session insights (concurrent) and persist them (serialized).

    Insight extraction is an LLM/read operation and runs concurrently across the
    wave; only ``save_session_memory`` (the embedded-graph write) is serialized
    under ``memory_lock`` so concurrent subtasks never write the DB at once.
    Best-effort: a memory failure never fails the subtask.
    """
    try:
        from analysis.insight_extractor import extract_session_insights

        commit_after = await asyncio.to_thread(_head_commit, child_path)
        insights = await extract_session_insights(
            child_spec_dir,
            child_path,
            subtask.id,
            0,
            commit_before,
            commit_after,
            success,
            recovery_manager,
        )
    except Exception as exc:  # noqa: BLE001 - memory is best-effort
        logger.debug(
            "[parallel] insight extraction skipped for %s: %s", subtask.id, exc
        )
        insights = None

    try:
        async with memory_lock:
            await save_session_memory(
                canonical_spec_dir,
                canonical_project_dir,
                subtask.id,
                0,
                success,
                [subtask.id] if success else [],
                discoveries=insights,
            )
    except Exception as exc:  # noqa: BLE001 - memory is best-effort
        logger.debug("[parallel] memory save skipped for %s: %s", subtask.id, exc)


def _seed_child_spec(spec_dir: Path, child_spec_dir: Path) -> Path:
    """Copy the spec and plan into a subtask worktree; return the dir to use.

    Returns ``child_spec_dir`` when the copy lands, else the shared ``spec_dir``
    — the previous behaviour, which works for a coder that happens to use an
    absolute path but not for one resolving against its own worktree.

    Only the two documents the coding prompt names are copied: everything else
    in a spec dir is control-plane state (task_logs, memory, task_control) that
    a subtask must not fork.
    """
    try:
        child_spec_dir.mkdir(parents=True, exist_ok=True)
        copied = 0
        for name in ("spec.md", "implementation_plan.json", ".question_run_id"):
            source = spec_dir / name
            if source.exists():
                shutil.copy2(source, child_spec_dir / name)
                copied += 1
        if copied:
            return child_spec_dir
        logger.warning(
            "[parallel] neither spec.md nor implementation_plan.json found in %s "
            "— the subtask coder will run without its spec (#1617)",
            spec_dir,
        )
    except OSError:
        logger.warning(
            "[parallel] could not seed the subtask spec dir %s; falling back to "
            "the shared spec dir, which is outside the worktree (#1617)",
            child_spec_dir,
            exc_info=True,
        )
    return spec_dir


def _child_spec_name(spec_name: str, subtask_id: str) -> str:
    """Build a filesystem/branch-safe child worktree name for a subtask."""
    safe_id = re.sub(r"[^A-Za-z0-9_.-]+", "-", subtask_id).strip("-")
    if safe_id != subtask_id or re.search(r"-[0-9a-f]{8}$", subtask_id):
        # "api/v1" and "api-v1" must not share a worktree, nor an id that
        # already looks like one with a hash.
        safe_id += "-" + hashlib.sha256(subtask_id.encode()).hexdigest()[:8]
    return f"{spec_name}__w__{safe_id}"


def _commit_worker(
    manager: WorktreeManager, name: str, message: str, spec_dir: Path
) -> None:
    """Commit a worker's changes; raise when some are left uncommitted.

    Merging would delete the worktree with the only copy of them (#2622).
    """
    if not manager.commit_all_in_worktree(name, message, spec_dir=spec_dir):
        raise RuntimeError("the worker's changes could not be committed")


def reset_subtask_status_pending(plan_path: Path, subtask_id: str) -> bool:
    """Set a subtask's status to PENDING in the canonical plan file.

    Used when a parallel merge-back fails: the coder already marked the subtask
    completed in its child worktree, but its files never landed on the task
    branch. Resetting to PENDING makes the serial loop re-implement it (so the
    files land) instead of skipping it as 'completed' and losing the work.

    Returns True if the subtask was found and reset.
    """
    from implementation_plan.enums import SubtaskStatus

    try:
        canonical = ImplementationPlan.load(plan_path)
    except Exception:  # noqa: BLE001 - missing/corrupt plan: nothing to reset
        return False
    found = False
    for ph in canonical.phases:
        for st in ph.subtasks:
            if st.id == subtask_id:
                st.status = SubtaskStatus.PENDING
                found = True
    if found:
        canonical.save(plan_path)
    return found


async def _checkpoint_worker_question(
    spec_dir: Path,
    child_spec_dir: Path,
    child_path: Path,
    *,
    subtask_id: str,
    metadata_ok: bool,
) -> list[dict[str, Any]]:
    """This worker's open questions, stamped with its step, after one checkpoint."""
    if not metadata_ok:
        return []
    run_id = question_run_id(spec_dir)
    questions = [
        q
        for q in list_questions(child_spec_dir)
        if q.get("status") == "open" and q.get("run_id") == run_id
    ]
    if not questions:
        return []
    from .coder import (  # noqa: PLC0415 - coder imports this module
        _checkpoint_question_branch,
    )

    # On the shared spec dir (seeding fallback) the asker is unknown.
    asker = subtask_id if child_spec_dir != spec_dir else None
    try:
        stamped = [stamp_question(child_spec_dir, q["id"], asker) for q in questions]
        questions = [q for q in stamped if q]
        if len(questions) != len(stamped):
            raise QuestionCheckpointError("a question closed before its checkpoint")
        await asyncio.to_thread(
            _checkpoint_question_branch,
            child_path,
            spec_dir.name,
            questions[0]["id"],
            push=False,
        )
    except Exception as exc:
        raise QuestionCheckpointError("parallel question checkpoint failed") from exc
    return questions


def _write_merged_question(spec_dir: Path, question: dict[str, Any]) -> None:
    try:
        validate_question(question)
        check_question_dir(spec_dir)
        with atomic_write(spec_dir / "questions" / f"{question['id']}.json") as stream:
            stream.write(json.dumps(question))
    except (OSError, ValueError) as exc:
        raise QuestionCheckpointError("parallel question transfer failed") from exc


async def run_parallel_coding_phase(
    *,
    plan: ImplementationPlan,
    phase: Any,
    project_dir: Path,
    spec_dir: Path,
    model: str,
    workers: int,
    verbose: bool = False,
    source_spec_dir: Path | None = None,
    remote_control_session: str | None = None,
    recovery_manager: Any = None,
    gates: RunGates | None = None,
    prior_task_count: int | None = None,
    ask_human_enabled: bool = False,
    answers: StepAnswers | None = None,
) -> PhaseRunResult:
    """Run one ``parallel_safe`` phase's subtasks concurrently in waves.

    Builds the real side-effecting hooks and delegates sequencing to
    :func:`agents.parallel_runner.run_parallel_phase`. Returns its
    :class:`PhaseRunResult`; on stall/partial failure the caller resumes the
    remaining subtasks serially.

    Graphiti memory (#376): each subtask reads memory context concurrently
    (pre-injected into its prompt) and extracts insights concurrently, but the
    actual knowledge-graph WRITE is funnelled through ``memory_lock`` so the
    embedded LadybugDB never sees concurrent writers.
    """
    # local import: heavy git module
    from core.worktree import WorktreeManager, commit_artifact_gitignore

    plan_path = spec_dir / "implementation_plan.json"
    base_branch = _task_branch(project_dir)
    gates = gates or RunGates.capture(spec_dir, source_spec_dir, model)
    phase_model = gates.model("coding")
    thinking_budget = gates.thinking_budget("coding")

    # One manager for the phase; `git worktree add` is serialized via this lock
    # so concurrent subtasks don't race the repo during the (fast) setup step.
    wt_mgr = WorktreeManager(
        project_dir, base_branch=base_branch, worker_task=spec_dir.name
    )
    # #2380: a child branch carries the same block, and git will not merge over
    # the uncommitted copy.
    await asyncio.to_thread(commit_artifact_gitignore, project_dir)
    create_lock = asyncio.Lock()
    plan_lock = asyncio.Lock()
    memory_lock = asyncio.Lock()

    # #851 evidence per wave child, read while its worktree still exists: the
    # PostToolUse hook records test runs into the CHILD spec dir, and a
    # successful merge deletes that worktree before mark_complete runs. Written
    # once per subtask id from its own coroutine, read in the sequential
    # post-wave step, so there is no shared-key race.
    child_evidence: dict[str, dict[str, Any]] = {}
    # Child git-metadata check failures. A failed child is never merged and stays
    # IN_PROGRESS, so serial never reruns it: raise after the phase instead.
    metadata_errors: list[str] = []

    def _make_client(child_path: Path, child_spec_dir: Path, sub_model: str):
        # Per-subtask model override (#376 right-sizing): a subtask may declare
        # its own model (e.g. "haiku" for scaffolding); fall back to the phase
        # model. The provider is re-inferred so an override can also switch
        # providers (e.g. a Gemini subtask inside a Claude build).
        sub_provider = infer_provider_from_model(sub_model)
        if sub_provider == "claude":
            return create_client(
                child_path,
                child_spec_dir,
                sub_model,
                agent_type="coder",
                question_budget_spec_dir=spec_dir,
                prior_task_count=prior_task_count,
                ask_human_enabled=ask_human_enabled,
                max_thinking_tokens=thinking_budget,
                remote_control_session=remote_control_session,
            )
        provider_kwargs = {
            "model": sub_model,
            "working_dir": child_path,
            **get_provider_extra_kwargs(sub_provider, sub_model),
        }
        return get_provider(sub_provider, phase="coding", **provider_kwargs)

    async def check_worker_metadata(child_path: Path, subtask_id: str) -> bool:
        try:
            await asyncio.to_thread(check_git_metadata, child_path)
        except RuntimeError as exc:
            logger.error("[parallel] %s: %s", subtask_id, exc)
            metadata_errors.append(f"{subtask_id}: {exc}")
            return False
        return True

    async def run_subtask(subtask: Any, *, index: int) -> SubtaskResult:
        child_name = _child_spec_name(spec_dir.name, subtask.id)
        try:
            # --- isolated worktree creation (serialized, fast) ---
            async with create_lock:
                info = await asyncio.to_thread(wt_mgr.create_worktree, child_name)
            child_path = info.path
            child_spec_dir = child_path / ".aifactory" / "specs" / spec_dir.name
            if not child_spec_dir.exists():
                # #1617/#1619: a fresh worktree carries no .aifactory/specs, and
                # falling straight back to the shared spec_dir leaves the coder's
                # spec OUTSIDE its worktree — which is also its sandbox root and
                # the base any repo-relative path resolves against. Measured on
                # task 022: every Read of spec.md and implementation_plan.json
                # failed, and the agent coded the whole build without either,
                # silently. Copy the two documents in so they resolve however the
                # path is expressed; fall back only if the copy itself fails.
                child_spec_dir = _seed_child_spec(spec_dir, child_spec_dir)

            # Plan-driven allowlist: grant the plan's declared verification
            # commands into THIS child worktree's in-memory security profile (its
            # cwd == the hook's project_dir). Without it, a from-scratch parallel
            # coder is blocked running uv/pytest/ruff/mypy. Idempotent; sanitised.
            try:
                from project.analyzer import seed_profile_with_plan_commands

                _child_plan = child_spec_dir / "implementation_plan.json"
                if _child_plan.exists():
                    await asyncio.to_thread(
                        seed_profile_with_plan_commands,
                        child_path,
                        _child_plan,
                        plan=gates.approved_plan,
                    )
            except Exception:
                pass  # never let allowlist seeding break a parallel subtask

            # --- scoped prompt for just this subtask ---
            subtask_dict = subtask.to_dict()
            phase_dict = phase.to_dict() if hasattr(phase, "to_dict") else {}
            sub_model = (
                gates.subtask_model(subtask.id, getattr(subtask, "model", None))
                or phase_model
            )
            sub_provider = infer_provider_from_model(sub_model)
            # Factory#3906: a worker without the ask_human tool asks through a
            # request file, never in the shared spec dir (seeding fallback).
            file_ask = (
                ask_human_enabled
                and sub_provider != "claude"
                and child_spec_dir.is_relative_to(child_path)
                and clear_question_request(child_spec_dir, child_path)
            )
            prompt = generate_subtask_prompt(
                spec_dir=child_spec_dir,
                project_dir=child_path,
                subtask=subtask_dict,
                phase=phase_dict,
                attempt_count=0,
                recovery_hints=None,
                ask_human_enabled=ask_human_enabled and sub_provider == "claude",
                ask_human_file=file_ask,
            )
            prompt += answers.blocks.get(subtask.id, "") if answers else ""
            context = load_subtask_context(child_spec_dir, child_path, subtask_dict)
            if context.get("patterns") or context.get("files_to_modify"):
                prompt += "\n\n" + format_context_for_prompt(context)

            # Parallel isolation directive — this subtask runs CONCURRENTLY with
            # siblings in its own worktree and is merged back. Editing shared
            # files (pyproject.toml, app/main.py, package-level __init__.py, lock
            # files) causes merge-back conflicts that force a slow serial redo.
            # Keep each subtask to its own declared files so waves merge cleanly.
            _own = (subtask_dict.get("files_to_create") or []) + (
                subtask_dict.get("files_to_modify") or []
            )
            prompt += (
                "\n\n## PARALLEL ISOLATION (important)\n"
                "You are implementing ONE subtask concurrently with sibling subtasks, "
                "each in an isolated worktree that is merged back. To avoid merge "
                "conflicts that slow the whole build down:\n"
                "- ONLY create/edit the files for THIS subtask"
                + (f": {', '.join(_own)}.\n" if _own else ".\n")
                + "- A bug fix in a file of a completed subtask is also allowed, unless "
                "a subtask that is not completed in implementation_plan.json lists "
                "that file.\n"
                + "- Do NOT edit shared files (pyproject.toml / requirements, "
                "app/main.py or other app entrypoints, package __init__.py exports, "
                "or lock files). Dependency additions and app wiring are handled by "
                "the scaffold and the final integration subtask — not here.\n"
                "- If your module needs a dependency, assume it is already declared; "
                "do not add it to pyproject.toml yourself."
                + (
                    "\n- The one exception: to ask the user a question, write "
                    f"`{get_relative_spec_path(child_spec_dir, child_path)}/{REQUEST_FILE}`."
                    if file_ask
                    else ""
                )
            )

            # --- memory READ: pre-inject knowledge-graph context (concurrent) ---
            try:
                mem_context = await get_graphiti_context(
                    child_spec_dir, child_path, subtask_dict
                )
                if mem_context:
                    from security import wrap_untrusted

                    prompt += "\n\n" + wrap_untrusted(
                        mem_context, source="knowledge-graph memory of past sessions"
                    )
            except Exception as exc:  # noqa: BLE001 - memory is best-effort
                logger.debug(
                    "[parallel] memory context skipped for %s: %s", subtask.id, exc
                )

            commit_before = await asyncio.to_thread(_head_commit, child_path)

            # --- agent session (the genuinely concurrent, awaited part) ---
            client = _make_client(child_path, child_spec_dir, sub_model)
            record_identity(
                source_spec_dir or spec_dir,
                phase="coding",
                subtask_id=subtask.id,
                model=sub_model,
                provider=sub_provider,
            )
            _t_start = time.monotonic()
            # Watchdog on the client enter (#816): a stalled MCP connect becomes a
            # session_stall error (session_ok False) instead of a silent hang.
            status, _resp, _err = await run_session_guarded(
                client, prompt, child_spec_dir, verbose, phase=LogPhase.CODING
            )
            _t_end = time.monotonic()

            metadata_ok = await check_worker_metadata(child_path, subtask.id)
            session_ok = status != "error" and metadata_ok

            # Capture this child's own test-run evidence NOW: the merge deletes
            # its worktree, and with it the evidence the #851 gate reads (#1177).
            # Scoped by subtask id (#1187) because ``child_spec_dir`` is often
            # the SHARED spec dir — ``.aifactory`` is gitignored, so a fresh
            # child worktree usually has none and the fallback above kicks in.
            child_evidence[subtask.id] = read_test_evidence(child_spec_dir, subtask.id)

            # --- per-worker token attribution (#45 P1, additive) ---
            # Each parallel subtask IS a worker. Fold its real SDK usage into the
            # canonical token_usage.json keyed by the subtask id, tagged with the
            # subtask's provider/model — so a heterogeneous parallel run is
            # observable per worker / per provider. Best-effort: bookkeeping must
            # never fail a build (mirrors the serial coder path).
            try:
                _usage_payload = (_err or {}).get("usage") if _err else None
                if _usage_payload:
                    charge_tokens(spec_dir, _usage_payload)  # #2033
                    _turn_usage = TurnUsage.from_sdk_usage(
                        {
                            "input_tokens": _usage_payload.get("input_tokens", 0),
                            "output_tokens": _usage_payload.get("output_tokens", 0),
                            "cache_read_input_tokens": _usage_payload.get(
                                "cache_read_tokens", 0
                            ),
                            "cache_creation_input_tokens": _usage_payload.get(
                                "cache_creation_tokens", 0
                            ),
                            "context_tokens": _usage_payload.get("context_tokens", 0),
                        },
                        cost_usd=_usage_payload.get("cost_usd", 0.0),
                    )
                    _segments = PromptSegments(
                        user_prompt=prompt,
                        tool_output_chars=_usage_payload.get("tool_output_chars", 0),
                    )
                    _sub_provider = (
                        infer_provider_from_model(sub_model) if sub_model else None
                    )
                    _duration_ms = int((_t_end - _t_start) * 1000)
                    record_turn(
                        spec_dir,
                        _segments,
                        _turn_usage,
                        model=sub_model,
                        worker_id=subtask.id,
                        subtask_id=subtask.id,
                        provider=_sub_provider,
                        phase=LogPhase.CODING.value,
                        duration_ms=_duration_ms,
                        routing_metadata=gates.metadata,
                    )
                    # Live per-worker sub-event (#45 P1): this worker has just
                    # finished its wave session and its record is persisted —
                    # emit the live drill-down event now, reusing the terminal
                    # event's best-effort emitter/transport. Best-effort: a
                    # failed/slow emit never fails or slows the build.
                    emit_worker_live_event(
                        spec_dir=spec_dir,
                        project_dir=project_dir,
                        worker_id=subtask.id,
                        subtask_id=subtask.id,
                        provider=_sub_provider,
                        model=sub_model,
                        agent_phase=LogPhase.CODING.value,
                        input_tokens=_turn_usage.total_input_tokens,
                        output_tokens=_turn_usage.output_tokens,
                        cost_usd=_turn_usage.cost_usd,
                        duration_ms=_duration_ms,
                    )
            except Exception as _exc:  # noqa: BLE001 - bookkeeping must not crash a build
                logger.debug(
                    "[parallel] token attribution skipped for %s: %s",
                    subtask.id,
                    _exc,
                )

            refusal = (
                collect_question_request(
                    child_spec_dir,
                    child_path,
                    model=sub_model,
                    budget_spec_dir=spec_dir,
                    prior_task_count=prior_task_count,
                )
                if file_ask and metadata_ok
                else None
            )
            session_ok = session_ok and refusal is None
            _err = (
                _err
                if refusal is None
                else {**(_err or {}), "message": f"question not recorded: {refusal}"}
            )

            # Mirror session errors to the canonical spec_dir task log.
            # Child-worktree logs (child_spec_dir) are never synced back, so
            # the portal sees zero entries when a non-Claude provider fails.
            # TaskLogger.log() is synchronous — safe to call from concurrent
            # asyncio tasks (no interleaving at await points).
            if not session_ok:
                _err_msg = (_err or {}).get("message") or "provider session failed"
                TaskLogger(spec_dir, emit_markers=False).log_error(
                    f"[parallel] subtask {subtask.id}: {_err_msg}",
                    LogPhase.CODING,
                )

            # --- commit the subtask's work in its own worktree ---
            questions = await _checkpoint_worker_question(
                spec_dir,
                child_spec_dir,
                child_path,
                subtask_id=subtask.id,
                metadata_ok=metadata_ok,
            )
            if questions:
                return SubtaskResult(
                    subtask_id=subtask.id,
                    success=True,
                    worktree_name=child_name,
                    detail={"question": questions[0], "more_questions": questions[1:]},
                )

            await asyncio.to_thread(
                _commit_worker,
                wt_mgr,
                child_name,
                f"aifactory: {subtask.id} (parallel wave)",
                source_spec_dir or spec_dir,
            )

            # --- memory WRITE: extract insights (concurrent) then save (serialized) ---
            await _capture_memory(
                subtask=subtask,
                child_spec_dir=child_spec_dir,
                child_path=child_path,
                commit_before=commit_before,
                success=session_ok,
                recovery_manager=recovery_manager,
                memory_lock=memory_lock,
                canonical_spec_dir=spec_dir,
                canonical_project_dir=project_dir,
            )

            return SubtaskResult(
                subtask_id=subtask.id,
                success=session_ok,
                worktree_name=child_name,
                error=None
                if session_ok
                else (_err or {}).get("message") or "agent session error",
            )
        except QuestionCheckpointError:
            raise
        except Exception as exc:  # noqa: BLE001 - never crash the build; fall back to serial
            logger.error("[parallel] run_subtask %s failed: %s", subtask.id, exc)
            return SubtaskResult(
                subtask_id=subtask.id,
                success=False,
                worktree_name=child_name,
                error=str(exc),
            )

    async def _reset_to_pending(subtask_id: str) -> None:
        """Reset a merge-failed subtask to PENDING in the canonical plan.

        A merge-back conflict orphans the subtask's work: the coder marked it
        completed inside its child worktree, but its files never landed on the
        task branch. If we leave it 'completed', the serial fallback skips it and
        the files are lost (the build then fails at integration). Reset it to
        PENDING so the serial loop re-implements it on the merged state —
        correctness over speed for the conflicting subtask. (#376 follow-up.)
        """
        async with plan_lock:
            try:
                if reset_subtask_status_pending(plan_path, subtask_id):
                    sync_plan_to_source(spec_dir, source_spec_dir)
                    logger.info(
                        "[parallel] reset %s to pending (merge failed → serial redo)",
                        subtask_id,
                    )
            except Exception as exc:  # noqa: BLE001
                logger.error(
                    "[parallel] reset %s to pending failed: %s", subtask_id, exc
                )

    async def merge_subtask(subtask: Any, result: SubtaskResult) -> bool:
        if not result.worktree_name:
            await _reset_to_pending(subtask.id)
            return False
        try:
            ok = await asyncio.to_thread(
                wt_mgr.merge_worktree, result.worktree_name, True, False
            )
        except Exception as exc:  # noqa: BLE001
            logger.error("[parallel] merge %s failed: %s", subtask.id, exc)
            ok = False
        if not ok:
            # Merge conflict / failure → the subtask's work is on its child
            # branch but not the task branch. Reset so serial redoes it.
            if result.detail.get("question"):
                raise QuestionCheckpointError("parallel question merge failed")
            await _reset_to_pending(subtask.id)
        elif result.detail.get("question"):
            for question in (
                result.detail["question"],
                *result.detail.get("more_questions", []),
            ):
                _write_merged_question(spec_dir, question)
        return ok

    async def mark_complete(subtask: Any) -> bool:
        # Parent-owned, serialized canonical plan write (concurrency invariant #3).
        # record_subtask_completion falls back to the canonical source plan when
        # the worktree spec dir has no implementation_plan.json — otherwise the
        # update is silently lost and the successful build is reported failed.
        #
        # The gate runs INSIDE the same serialized step, on the post-merge tree,
        # so it reads a tree no sibling is mutating (invariants #2 and #3).
        try:
            async with plan_lock:
                ok = await gated_mark_complete(
                    subtask,
                    plan_path=plan_path,
                    source_spec_dir=source_spec_dir,
                    project_dir=project_dir,
                    evidence=child_evidence.get(subtask.id)
                    or read_test_evidence(spec_dir, subtask.id),
                )
        except Exception as exc:  # noqa: BLE001
            logger.error("[parallel] mark_complete %s failed: %s", subtask.id, exc)
            return True  # bookkeeping error, not a gate refusal — see #1106
        if not ok:
            # Refused: the work is merged but unproven. Reset to PENDING so the
            # serial loop redoes it — there the coder receives the refusal text
            # from update_subtask_status and can fix it or honestly fail it.
            TaskLogger(spec_dir, emit_markers=False).log_error(
                f"[parallel] subtask {subtask.id}: completion refused by the "
                "honesty gate; queued for a serial redo",
                LogPhase.CODING,
            )
            await _reset_to_pending(subtask.id)
        return ok

    # Persist wave lifecycle to parallel_report.json + build-progress.txt so the
    # wave path is verifiable after the fact, not just on the live console (#393).
    phase_name = getattr(phase, "name", "") or getattr(phase, "id", "")
    recorder = WaveRecorder(
        spec_dir,
        workers_max=workers,
        phase_name=str(phase_name),
        source_spec_dir=source_spec_dir,
    )

    def _on_wave(wave_num: int, wave: list[Any]) -> None:
        ids = [s.id for s in wave]
        # Waves never return to the serial drain: route late answers here.
        if answers:
            answers.take_late(spec_dir, source_spec_dir)
        print(
            f"\n[parallel] Wave {wave_num}: running {len(wave)} subtask(s) "
            f"— {', '.join(ids)}"
        )
        recorder.record_wave(wave_num, ids)
        # #1195: the wave path's start stamp. This hook is the parent-owned,
        # single-threaded moment a wave begins (it runs before the gather and
        # after the previous wave's completions landed), which is exactly what
        # ``started_at`` means and the only place it can be written without
        # racing the concurrent children.
        record_subtask_started(ids, plan_path, source_spec_dir)

    result = await run_parallel_phase(
        phase.subtasks,
        workers=workers,
        run_subtask=run_subtask,
        merge_subtask=merge_subtask,
        mark_complete=mark_complete,
        on_wave=_on_wave,
    )
    recorder.finish(result)
    if metadata_errors:
        raise GitMetadataChangedError("; ".join(metadata_errors))
    return result
