"""
Coder Agent Module
==================

Main autonomous agent loop that runs the coder agent to implement subtasks.
"""

import asyncio
import contextlib
import json
import logging
import os
import stat
import subprocess
import time
from pathlib import Path
from typing import Any

from core import workspace_fetch
from core.child_env import child_env, lfs_upload
from core.client import create_client
from core.error_utils import (
    decide_rate_limit_resume,
    extract_rate_limit_cooldown,
)
from core.file_utils import write_json_atomic
from core.git_credentials import authed_push_url
from core.git_metadata import GitMetadataChangedError, check_git_metadata
from core.git_retry import retry_network
from core.nix_provisioner import ProvisionError
from core.process_hardening import in_build_job
from core.progress import requeue_unfinished_subtasks
from phase_config import (
    get_provider_extra_kwargs,
    infer_provider_from_model,
)
from phase_event import ExecutionPhase, emit_phase
from progress import (
    count_subtasks,
    count_subtasks_detailed,
    get_current_phase,
    get_next_subtask,
    is_build_complete,
    print_build_complete_banner,
    print_progress_summary,
    print_session_header,
)
from prompt_generator import (
    format_context_for_prompt,
    generate_planner_prompt,
    generate_subtask_prompt,
    get_relative_spec_path,
    load_subtask_context,
)
from prompts import get_solo_prompt, is_first_run
from prompts_pkg.prompt_generator import ASK_HUMAN_RULE, ask_human_file_rule
from providers.factory import get_provider
from recovery import RecoveryManager
from review.state import requires_review_before_coding
from run_gates import RunGates
from security.scan_secrets import scan_files
from task_logger import (
    LogPhase,
    get_task_logger,
)
from ui import (
    BuildState,
    Icons,
    StatusManager,
    bold,
    box,
    highlight,
    icon,
    muted,
    print_status,
)

from .act_loop_hooks import charge_tokens, start_run
from .base import AUTO_CONTINUE_DELAY_SECONDS, HUMAN_INTERVENTION_FILE
from .build_report import write_build_report
from .committed_env import (
    LockError,
    commit_files,
    is_committed,
    lock_place,
    read_flake,
    restore,
    write_locks,
)
from .compaction_recovery import CompactionDetector, build_operational_context
from .dependency_pins import dependency_pin_gate
from .deploy_scaffold import scaffold_deploy_for_spec
from .inbox import drain_unread as drain_inbox
from .inbox import format_for_prompt as format_inbox_for_prompt
from .inbox import has_pending as inbox_has_pending
from .memory_manager import debug_memory_system_status, get_graphiti_context
from .model_identity import record_identity
from .questions import (
    QID_RE,
    REQUEST_FILE,
    QuestionCheckpointError,
    QuestionPause,
    StepAnswers,
    answered_by_step,
    clear_question_request,
    collect_question_request,
    create_question,
    question_run_id,
    stamp_question,
    start_question_run,
)
from .route_wiring import route_wiring_gate
from .session import post_session_processing, run_session_guarded
from .token_attribution import PromptSegments, TurnUsage, record_turn
from .tools_pkg import is_tools_available
from .utils import (
    find_phase_for_subtask,
    get_commit_count,
    get_latest_commit,
    load_implementation_plan,
    sync_plan_to_source,
)

logger = logging.getLogger(__name__)

# Default number of subtasks to run concurrently in a parallel_safe wave (#376)
# when --parallel is requested without an explicit --workers value.
DEFAULT_PARALLEL_WORKERS = 3


def _can_ask_human(project_dir: Path, spec_id: str) -> bool:
    """Allow questions on a task branch with origin, outside co-mounted jobs."""
    if (
        in_build_job()
        and not os.environ.get(workspace_fetch.WORKSPACE_URI_ENV, "").strip()
    ):
        return False
    try:
        env = child_env()
        branch = subprocess.run(
            ["git", "branch", "--show-current"],  # noqa: S607
            cwd=project_dir,
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        ).stdout.strip()
        if branch != f"aifactory/{spec_id}":
            return False
        return bool(
            subprocess.run(
                ["git", "remote", "get-url", "origin"],  # noqa: S607
                cwd=project_dir,
                env=env,
                capture_output=True,
                text=True,
                timeout=10,
                check=True,
            ).stdout.strip()
        )
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return False


def _prior_question_count(spec_dir: Path) -> int:
    try:
        return sum(
            path.suffix == ".json"
            and QID_RE.fullmatch(path.stem) is not None
            and path.is_file()
            for path in (spec_dir / "questions").iterdir()
        )
    except FileNotFoundError:
        return 0


def _open_run_questions(spec_dir: Path) -> list[dict[str, Any]]:
    try:
        paths = sorted((spec_dir / "questions").iterdir())
    except OSError:
        return []
    run_id = question_run_id(spec_dir)
    questions: list[dict[str, Any]] = []
    for path in paths:
        if path.suffix != ".json" or QID_RE.fullmatch(path.stem) is None:
            continue
        try:
            if not stat.S_ISREG(path.lstat().st_mode):
                continue
            question = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            continue
        if (
            isinstance(question, dict)
            and question.get("status") == "open"
            and question.get("run_id") == run_id
        ):
            questions.append(question)
    return questions


def _pause_for_question(
    project_dir: Path,
    spec_dir: Path,
    source_spec_dir: Path | None,
    status_manager: StatusManager,
) -> None:
    """Publish the pause only after its branch and question are durable."""
    created: list[Path] = []
    try:
        questions = _open_run_questions(spec_dir)
        if not questions:
            raise RuntimeError("question pause has no open question from this run")
        qid = questions[0]["id"]
        _checkpoint_question_branch(project_dir, spec_dir.name, qid)
        target = (
            spec_dir
            if source_spec_dir is None or source_spec_dir == Path(os.devnull)
            else source_spec_dir
        )
        _transfer_questions(spec_dir, target, questions, created)
        _write_question_pause(spec_dir, target, qid)
        status_manager.update(state=BuildState.PAUSED)
    except Exception:
        try:
            for dest in created:
                dest.unlink(missing_ok=True)
        finally:
            status_manager.update(state=BuildState.ERROR)
            emit_phase(ExecutionPhase.FAILED, "Question checkpoint failed")
        raise


def _transfer_questions(
    spec_dir: Path, target: Path, questions: list[dict[str, Any]], created: list[Path]
) -> None:
    if os.environ.get("WORKSPACE_URI", "").strip():
        if not workspace_fetch.push_questions(
            spec_dir, spec_dir.name, question_run_id(spec_dir)
        ):
            raise RuntimeError("question transfer failed")
    elif target != spec_dir:
        for question in questions:
            if not create_question(target, question, created=created):
                raise RuntimeError("question already exists in source")


def _write_question_review(spec_dir: Path, qid: str) -> None:
    review_file = spec_dir / "review_state.json"
    review = json.loads(review_file.read_text()) if review_file.exists() else {}
    review.update({"reason": "needs_input", "qid": qid})
    write_json_atomic(review_file, review)


def _write_question_pause(spec_dir: Path, target: Path, qid: str) -> None:
    plan_file = spec_dir / "implementation_plan.json"
    plan = json.loads(plan_file.read_text()) if plan_file.exists() else {"phases": []}
    # A step that asked is not done, whatever its session marked: it gets the answer.
    asked = {q.get("subtask_id") for q in _open_run_questions(spec_dir)} - {None}
    for phase in plan.get("phases", []):
        for subtask in phase.get("subtasks", phase.get("chunks", [])):
            if subtask.get("status") == "in_progress" or subtask.get("id") in asked:
                subtask["status"] = "pending"
    plan["status"] = "human_review"
    plan["reviewReason"] = "needs_input"
    write_json_atomic(plan_file, plan)
    _write_question_review(spec_dir, qid)
    if target != spec_dir:
        if not sync_plan_to_source(spec_dir, target):
            raise RuntimeError("question pause plan sync failed")
        _write_question_review(target, qid)


# shortcut: excluded files exist only in this worktree, lost on a packed kubejob resume; upgrade when the workspace pack carries untracked files  # noqa: E501
_QUESTION_UNTRACKED_SECRET_NAMES = (
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "*.jks",
    "*.keystore",
    "id_rsa*",
    "id_ed25519*",
    "id_ecdsa*",
    ".npmrc",
    ".netrc",
    ".pypirc",
    ".git-credentials",
    "*credentials*.json",
    "*credentials*.yaml",
    "*credentials*.yml",
    "*secret*.json",
    "*secret*.yaml",
    "*secret*.yml",
    "kubeconfig*",
    "*.kubeconfig",
    "*.tfstate",
    "*.tfstate.backup",
    "*.tfvars",
    "*.env",
    ".envrc",
    "credentials",
    ".pgpass",
    ".dockercfg",
)


def _question_untracked_paths(paths: str) -> bytes:
    from fnmatch import fnmatchcase  # noqa: PLC0415 - checkpoint-only import

    allowed: list[bytes] = []
    excluded: list[str] = []
    for path in paths.split("\0"):
        if path.endswith("/"):
            excluded.append(path)
            continue
        if not path or path.partition("/")[0] in {".aifactory", ".aifactory-allowlist"}:
            continue
        parent, _, basename = path.lower().rpartition("/")
        kube_config = basename == "config" and parent.rpartition("/")[2] in {
            ".kube",
            "kube",
        }
        docker_config = (
            basename == "config.json" and parent.rpartition("/")[2] == ".docker"
        )
        if (
            kube_config
            or docker_config
            or any(
                fnmatchcase(basename, pattern)
                for pattern in _QUESTION_UNTRACKED_SECRET_NAMES
            )
        ):
            excluded.append(path)
        else:
            allowed.append(os.fsencode(path) + b"\0")
    if excluded:
        logger.warning(
            "Question checkpoint excluded %d untracked files: %r",
            len(excluded),
            excluded,
        )
    return b"".join(allowed)


def _checkpoint_question_branch(
    project_dir: Path, spec_id: str, qid: str, *, push: bool = True
) -> None:
    """Stage the project changes, scan for secrets, and push the checkpoint."""

    def git(
        args: list[str],
        timeout: int = 120,
        *,
        env: dict[str, str] | None = None,
        stdin: bytes | None = None,
    ) -> subprocess.CompletedProcess[str]:
        argv = ["git", *args]
        result = subprocess.run(  # noqa: S603 - fixed git argv, no shell
            argv,
            cwd=project_dir,
            env=child_env() if env is None else env,
            capture_output=True,
            input=stdin,
            timeout=timeout,
            check=False,
        )
        return subprocess.CompletedProcess(
            argv,
            result.returncode,
            os.fsdecode(result.stdout),
            os.fsdecode(result.stderr),
        )

    def run(*args: str, stdin: bytes | None = None) -> subprocess.CompletedProcess[str]:
        result = git(list(args), stdin=stdin)
        if result.returncode:
            raise RuntimeError(
                f"question checkpoint git {args[0]} failed: {result.stderr.strip()}"
            )
        return result

    branch = run("branch", "--show-current").stdout.strip()
    if (push and branch != f"aifactory/{spec_id}") or (
        not push and not branch.startswith("aifactory/")
    ):
        raise RuntimeError("question checkpoint is not on the task branch")
    if run(
        "diff", "--no-ext-diff", "--no-textconv", "--cached", "--name-only"
    ).stdout.strip():
        run("reset", "-q")
    project_paths = (
        ".",
        ":(top,exclude).aifactory",
        ":(top,exclude).aifactory-allowlist",
    )
    run("add", "-u", "--", *project_paths)
    allowed = _question_untracked_paths(
        run("ls-files", "--others", "--exclude-standard", "-z").stdout
    )
    if allowed:
        run("update-index", "--add", "-z", "--stdin", stdin=allowed)
    staged_paths = run(
        "diff", "--no-ext-diff", "--no-textconv", "--cached", "--name-only", "-z"
    ).stdout.split("\0")
    if scan_files([path for path in staged_paths if path], project_dir):
        raise RuntimeError("question checkpoint refused files containing secrets")
    staged = git(["diff", "--no-ext-diff", "--no-textconv", "--cached", "--quiet"])
    if staged.returncode not in (0, 1):
        raise RuntimeError("question checkpoint could not inspect staged changes")
    if staged.returncode == 1:
        run("commit", "-m", f"wip: paused for question {qid}")
    else:
        run("commit", "--allow-empty", "-m", f"wip: paused for question {qid}")
    if not push:
        return
    url = run("remote", "get-url", "origin").stdout.strip()
    with authed_push_url(url) as (push_url, git_env):

        def push_run(argv: list[str], timeout: int) -> tuple[int, str, str]:
            result = git(argv[1:], timeout, env=git_env)
            return result.returncode, result.stdout, result.stderr

        error = lfs_upload(push_run, "HEAD")
        if error:
            raise RuntimeError(f"question checkpoint LFS upload failed: {error}")
        try:
            result = retry_network(
                lambda: git(["push", push_url, f"HEAD:{branch}"], 180, env=git_env)
            )
            failure = (
                f"{result.stdout}\n{result.stderr}".strip() or "git push failed"
                if result.returncode
                else ""
            )
        except subprocess.TimeoutExpired as exc:
            failure = str(exc)
    _report_checkpoint(project_dir, spec_id, branch, failure)


def _report_checkpoint(
    project_dir: Path, spec_id: str, branch: str, failure: str
) -> None:
    """Report the checkpoint's push to the server, or raise when its work is lost."""
    packed = bool(os.environ.get("WORKSPACE_URI", "").strip())
    if failure:
        # #2666: on the packed path the branch is kept and the server delivers it.
        if not packed or not workspace_fetch.keep_branch(
            project_dir, spec_id, branch, failure
        ):
            raise RuntimeError(f"question checkpoint push failed: {failure}")
        return
    if not packed:
        return
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"],  # noqa: S607
        cwd=project_dir,
        env=child_env(),
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
    ).stdout.strip()
    if not workspace_fetch.report_push(spec_id, {"pushed": head}):
        # The commit is on origin: the server looks there before the resume.
        logger.warning("question checkpoint was pushed but not reported")


def solo_session_plans_inline(solo: bool, parallel: bool) -> bool:
    """Whether the solo first session both plans AND implements in one turn.

    Solo mode (#276) collapses planning and implementation into a single
    session. That single-session collapse bypasses the parallel wave dispatch
    (#389) — waves operate on a pre-authored plan, and solo finishes the build
    before the per-subtask loop is ever reached.

    When the user opts into parallel execution we therefore author the plan
    first (a planner session) and let the wave dispatch implement independent
    subtasks concurrently. Trivial plans with no wave-eligible phase fall
    through to the serial loop (which skips the sub-worktree overhead), so this
    never makes small tasks slower. With ``parallel`` off, solo is unchanged.
    """
    return solo and not parallel


def _emit_build_report(spec_dir: Path, source_spec_dir: Path | None = None) -> None:
    """Persist build_report.json at build completion (#397 Phase 1).

    Pure observability: aggregates the wave events (#393) and token attribution
    (#262) into one profiling artifact. Best-effort — write_build_report swallows
    I/O errors, and this wrapper guards everything else, so profiling can never
    affect a build.
    """
    try:
        write_build_report(spec_dir, source_spec_dir=source_spec_dir)
    except Exception:  # noqa: BLE001 - profiling must never affect a build
        pass


async def run_autonomous_agent(  # noqa: PLR0911 - distinct terminal states exit the runner
    project_dir: Path,
    spec_dir: Path,
    model: str,
    max_iterations: int | None = None,
    verbose: bool = False,
    source_spec_dir: Path | None = None,
    stop_after_planning: bool = False,
    remote_control_session: str | None = None,
    parallel: bool = False,
    workers: int | None = None,
    gates: RunGates | None = None,
    reuse_question_run: bool = False,
) -> str | None:
    """
    Run the autonomous agent loop with automatic memory management.

    The agent can use subagents (via Task tool) for parallel execution if needed.
    This is decided by the agent itself based on the task complexity.

    Args:
        project_dir: Root directory for the project
        spec_dir: Directory containing the spec (aifactory/specs/001-name/)
        model: Claude model to use
        max_iterations: Maximum number of iterations (None for unlimited)
        verbose: Whether to show detailed output
        source_spec_dir: Original spec directory in main project (for syncing from worktree)
        gates: run-start gate snapshot (#1983); captured here when None
        stop_after_planning: Return as soon as the planner phase finishes
            writing implementation_plan.json. Used by the Copilot delegation
            flow — AIFactory enriches the plan locally then hands the issue
            off to GitHub Copilot Coding Agent (#92, #94).
        parallel: When True, run independent subtasks of a ``parallel_safe``
            phase concurrently in dependency-graph waves (#376) instead of
            strictly one-at-a-time. Phases that are not parallel_safe still run
            serially, so this is always safe to enable.
        workers: Max concurrent subtasks per wave when ``parallel`` is set.
            Defaults to ``DEFAULT_PARALLEL_WORKERS`` (3) when None.
    """
    # Normalize parallelism config (#376). Concurrency is only ever attempted
    # for phases the planner marked parallel_safe; everything else stays serial.
    parallel_workers = max(1, workers or DEFAULT_PARALLEL_WORKERS)
    # Phases that stalled under parallel execution fall back to serial and must
    # not be retried in parallel (avoids a re-enter-stall loop).
    parallel_disabled_phases: set[int] = set()
    if parallel:
        print_status(
            f"Parallel execution enabled (up to {parallel_workers} concurrent "
            "subtasks in parallel_safe phases)",
            "info",
        )
    # Initialize recovery manager (handles memory persistence)
    recovery_manager = RecoveryManager(spec_dir, project_dir)

    # Live per-worker PROGRESS heartbeat baseline (#45 Tier 2): the monotonic
    # start of this serial worker's run, used to compute ``elapsed_ms`` for the
    # throttled heartbeat emitted after each turn's token attribution below.
    _worker_run_start = time.monotonic()

    # Initialize status manager for ccstatusline
    status_manager = StatusManager(project_dir)
    status_manager.set_active(spec_dir.name, BuildState.BUILDING)

    # Initialize task logger for persistent logging
    task_logger = get_task_logger(spec_dir)

    # Pre-coder untrusted-content scan gate (#805 / Factory#273). Deterministic
    # and fail-closed: flagged spec/repo content routes the task to human_review
    # BEFORE any agent session sees it. Runs on every start, but an operator
    # approval (the existing plan-review flow) is the false-positive escape
    # hatch and lets a flagged task proceed on resume. The approval comes from
    # the run-start snapshot (#1983), so it is captured before the scan.
    gates = gates or RunGates.capture(spec_dir, source_spec_dir, model)
    if _injection_scan_blocks(spec_dir, project_dir, source_spec_dir, gates):
        status_manager.update(state=BuildState.PAUSED)
        return None

    # Debug: Print memory system status at startup
    debug_memory_system_status()

    # Update initial subtask counts
    subtasks = count_subtasks_detailed(spec_dir)
    status_manager.update_subtasks(
        completed=subtasks["completed"],
        total=subtasks["total"],
        in_progress=subtasks["in_progress"],
    )

    # Check if this is a fresh start or continuation
    first_run = is_first_run(spec_dir)
    # Delegation plans only (#2399): with a plan already there, nothing is left.
    if stop_after_planning and not first_run:
        return None

    # Solo mode (#276): a single self-directed agent plans + implements +
    # verifies in one streamlined flow. When enabled, the first session uses
    # the solo prompt (and coder tools, which include update_subtask_status)
    # instead of a dedicated planner session, and the plan-review gate is
    # skipped. Default OFF — the full pipeline is unchanged when disabled.
    # Both gates come from the run-start snapshot, read before any agent session
    # (#1922) from the source copy, which the agent in a worktree cannot edit
    # (#1946, #1958, #1983).
    solo = gates.solo
    require_review = not solo and gates.requires_review
    # #1940: grants come only from the plan the start gate saw, not the live file.
    approved_plan = gates.approved_plan
    if _environment_refused(spec_dir, project_dir, status_manager):
        return "environment_refused"

    # #389: solo collapses plan+implement into one session, which bypasses the
    # wave dispatch. Under --parallel, author the plan first (planner session)
    # so independent subtasks can run concurrently in waves; trivial plans then
    # fall through to the serial loop. Solo behaviour is unchanged with parallel
    # off, and solo still skips the plan-review gate / QA loop either way.
    # Never inline for delegation: that session would plan and build (#2399).
    solo_plans_inline = not stop_after_planning and solo_session_plans_inline(
        solo, parallel
    )
    if solo and parallel:
        print_status(
            "Solo + parallel: authoring the plan first so independent subtasks "
            "can run concurrently in waves (#389)",
            "info",
        )

    # Track which phase we're in for logging
    current_log_phase = LogPhase.CODING
    is_planning_phase = False

    start_run(spec_dir)  # #2033: fresh token count, no stale halt
    if not reuse_question_run or not (spec_dir / ".question_run_id").exists():
        start_question_run(spec_dir)
    ask_human_enabled = is_tools_available() and _can_ask_human(
        project_dir, spec_dir.name
    )
    # Read before any session runs: a coder can write its spec dir (#2624).
    answers = answered_by_step(spec_dir)
    # Those answers are in the prompts: take them out of the inbox, unseen.
    answers.take_late(spec_dir, source_spec_dir)
    prior_task_count = (
        None
        if os.environ.get(workspace_fetch.WORKSPACE_URI_ENV, "").strip()
        else _prior_question_count(
            spec_dir
            if source_spec_dir is None or source_spec_dir == Path(os.devnull)
            else source_spec_dir
        )
    )

    if first_run:
        if solo_plans_inline:
            print_status(
                "Solo mode - a single self-directed agent will plan and build",
                "info",
            )
            content = [
                bold(f"{icon(Icons.GEAR)} SOLO SESSION"),
                "",
                f"Spec: {highlight(spec_dir.name)}",
                muted(
                    "One agent will author its own plan, implement it, and "
                    "verify its own work (no separate planner or QA)."
                ),
            ]
        else:
            print_status(
                "Fresh start - will use Planner Agent to create implementation plan",
                "info",
            )
            content = [
                bold(f"{icon(Icons.GEAR)} PLANNER SESSION"),
                "",
                f"Spec: {highlight(spec_dir.name)}",
                muted(
                    "The agent will analyze your spec and create a subtask-based plan."
                ),
            ]
        print()
        print(box(content, width=70, style="heavy"))
        print()

        # Update status for planning phase
        status_manager.update(state=BuildState.PLANNING)
        emit_phase(ExecutionPhase.PLANNING, "Creating implementation plan")
        is_planning_phase = True
        current_log_phase = LogPhase.PLANNING

        # Start planning phase in task logger
        if task_logger:
            task_logger.start_phase(
                LogPhase.PLANNING, "Starting implementation planning..."
            )

    else:
        print(f"Continuing build: {highlight(spec_dir.name)}")
        print_progress_summary(spec_dir)

        # Check if already complete
        if is_build_complete(spec_dir):
            print_build_complete_banner(spec_dir)
            status_manager.update(state=BuildState.COMPLETE)
            # Gates before the report, and before returning. This path is how a
            # finished build is usually entered — the coder completes its
            # subtasks in one invocation and the next one finds the work done —
            # and it returned here without ever reaching the trailing gates
            # after the session loop. So `build_report.json` recorded
            # `gates: null` and the build reported success having executed no
            # test, which is what kept AIFactory#1491 alive through five fixes
            # downstream of this return. The run-once marker makes the call
            # idempotent, so a build that already ran its gates does not repeat
            # them.
            await _run_trailing_gates_if_build_complete(spec_dir, project_dir)
            _emit_build_report(spec_dir, source_spec_dir)
            return None

        # Start/continue coding phase in task logger
        if task_logger:
            task_logger.start_phase(LogPhase.CODING, "Continuing implementation...")

        # Emit phase event when continuing build
        emit_phase(ExecutionPhase.CODING, "Continuing implementation")

    # Show human intervention hint
    content = [
        bold("INTERACTIVE CONTROLS"),
        "",
        f"Press {highlight('Ctrl+C')} once  {icon(Icons.ARROW_RIGHT)} Pause and optionally add instructions",
        f"Press {highlight('Ctrl+C')} twice {icon(Icons.ARROW_RIGHT)} Exit immediately",
    ]
    print(box(content, width=70, style="light"))
    print()

    # Per-session compaction detector (#262). One detector per autonomous run;
    # observes each turn's real input-token total to spot a context compaction.
    compaction_detector = CompactionDetector()
    # When a compaction is detected, re-anchor the NEXT turn's prompt with a
    # small operational-context block. Carried across iterations.
    pending_recovery_block: str | None = None
    question_refusal: str | None = None

    # Rate-limit auto-resume state (#272): track how many times we've resumed
    # after a provider rate limit and how long we've cumulatively waited, so the
    # resume policy can enforce its max-retries / max-total-wait caps.
    rate_limit_attempt = 0
    rate_limit_total_wait = 0.0

    # Main loop
    iteration = 0
    stop_reason: str | None = None
    self_heal_emitted = False  # one-time #415 artifact/review-tier emission guard

    while True:
        iteration += 1

        # #474: the anti-loop guardrail halted this run (no progress). Stop the
        # build loop early so the terminal completion carries the typed reason
        # instead of burning the iteration budget. No-op unless the guardrail is
        # enabled and tripped — the halt file only exists then.
        try:
            from agents.act_loop_hooks import read_halt_reason

            _guardrail_halt = read_halt_reason(spec_dir)
        except Exception:  # noqa: BLE001
            _guardrail_halt = None
        if _guardrail_halt:
            print(f"\n[guardrail #474] halting build loop early: {_guardrail_halt}")
            break

        # Check for human intervention (PAUSE file)
        pause_file = spec_dir / HUMAN_INTERVENTION_FILE
        if pause_file.exists():
            print("\n" + "=" * 70)
            print("  PAUSED BY HUMAN")
            print("=" * 70)

            pause_content = pause_file.read_text().strip()
            if pause_content:
                print(f"\nMessage: {pause_content}")

            print("\nTo resume, delete the PAUSE file:")
            print(f"  rm {pause_file}")
            print("\nThen run again:")
            print(f"  python aifactory/run.py --spec {spec_dir.name}")
            return None

        # Check max iterations
        if max_iterations and iteration > max_iterations:
            stop_reason = "max_iterations"
            print(f"\nReached max iterations ({max_iterations})")
            print("To continue, run the script again without --max-iterations")
            break

        # Plan-driven allowlist: grant the verification commands the plan
        # declares (uv/pytest/ruff/mypy …) into THIS worktree's security profile
        # before the coder/QA session runs. Detection runs once at build start
        # and misses tooling the scaffold adds later, so without this a
        # from-scratch build is blocked running its own checks. Idempotent and
        # cheap; only grants sanitised, grant-listed command names. project_dir
        # here is the task worktree root == the agent's cwd; grants go into the
        # in-memory profile the Bash hook uses, so they apply immediately. When review
        # is required, grants come from the run-start snapshot (#1940).
        plan_file = spec_dir / "implementation_plan.json"
        if plan_file.exists():
            try:
                from project.analyzer import seed_profile_with_plan_commands

                seed_profile_with_plan_commands(
                    project_dir, plan_file, plan=approved_plan
                )
            except Exception as exc:  # never let allowlist seeding break a build
                print(f"plan-commands seed skipped: {exc}")

            # Self-heal integration (#415, default-off via AIFACTORY_SELF_HEAL):
            # once the plan exists, emit it as a build Artifact and record the
            # review tier. Both are no-ops unless the flag is enabled; idempotent.
            if not self_heal_emitted:
                try:
                    import json as _json

                    from agents.self_heal_integration import (
                        assess_review_tier,
                        emit_plan_artifact,
                    )

                    _plan = _json.loads(plan_file.read_text())
                    emit_plan_artifact(spec_dir, _plan, source_spec_dir=source_spec_dir)
                    _tier = assess_review_tier(_plan, solo=solo)
                    if _tier is not None:
                        print(
                            f"[self-heal] review tier: {_tier.tier} "
                            f"(pre-merge gate: {_tier.pre_merge_gate})"
                        )
                    self_heal_emitted = True
                except Exception:
                    self_heal_emitted = True  # best-effort, do not retry every loop

        # Get the next subtask to work on
        requeued = requeue_unfinished_subtasks(spec_dir)
        if requeued:
            print_status(f"Unfinished, queued again: {', '.join(requeued)}", "warning")
            sync_plan_to_source(spec_dir, source_spec_dir)
        next_subtask = get_next_subtask(spec_dir)
        subtask_id = next_subtask.get("id") if next_subtask else None
        phase_name = next_subtask.get("phase_name") if next_subtask else None

        # Update status for this session
        status_manager.update_session(iteration)
        if phase_name:
            current_phase = get_current_phase(spec_dir)
            if current_phase:
                status_manager.update_phase(
                    current_phase.get("name", ""),
                    current_phase.get("phase", 0),
                    current_phase.get("total", 0),
                )
        status_manager.update_subtasks(in_progress=1)

        # Print session header
        print_session_header(
            session_num=iteration,
            is_planner=first_run,
            subtask_id=subtask_id,
            subtask_desc=next_subtask.get("description") if next_subtask else None,
            phase_name=phase_name,
            attempt=recovery_manager.get_attempt_count(subtask_id) + 1
            if subtask_id
            else 1,
        )

        # Capture state before session for post-processing
        commit_before = get_latest_commit(project_dir)
        commit_count_before = get_commit_count(project_dir)

        # Get the phase-specific model and thinking level (respects task_metadata.json
        # configuration from the source copy, which the agent cannot edit, #1969)
        # first_run means we're in planning phase, otherwise coding phase
        current_phase = "planning" if first_run else "coding"
        phase_model = gates.model(current_phase)
        phase_thinking_budget = gates.thinking_budget(current_phase)

        # Per-subtask model override comes from the approved-plan snapshot
        # (#1979), not the live plan. Planning is never overridden.
        if not first_run and next_subtask:
            override = gates.subtask_model(
                next_subtask.get("id"), next_subtask.get("model")
            )
            if override:
                phase_model = override

        # Create client (fresh context) with phase-specific model and thinking
        # Route through provider factory for non-Claude models
        provider_name = infer_provider_from_model(phase_model)
        if provider_name == "claude":
            # Use existing create_client for Claude (preserves MCP, security, etc.)
            client = create_client(
                project_dir,
                spec_dir,
                phase_model,
                # Solo mode always uses the coder toolset (Write/Edit/Bash +
                # update_subtask_status) so the single agent can both author
                # and track its own plan. The planner toolset lacks
                # update_subtask_status.
                agent_type=("coder" if solo_plans_inline else "planner")
                if first_run
                else "coder",
                max_thinking_tokens=phase_thinking_budget,
                remote_control_session=remote_control_session,
                prior_task_count=prior_task_count,
                ask_human_enabled=ask_human_enabled,
            )
        else:
            # Use agentic provider for non-Claude models
            provider_kwargs = {
                "model": phase_model,
                "working_dir": project_dir,
                **get_provider_extra_kwargs(provider_name, phase_model),
            }
            client = get_provider(
                provider_name,
                phase=current_phase,
                **provider_kwargs,
            )

        record_identity(
            source_spec_dir or spec_dir,
            phase="coding" if solo_plans_inline and first_run else current_phase,
            subtask_id=subtask_id,
            model=phase_model,
            provider=provider_name,
        )

        # Factory#3906: a coder without the ask_human tool asks through a request
        # file. It is cleared at the prompt: only a session offered it may delete it.
        file_ask = (
            ask_human_enabled
            and provider_name != "claude"
            and spec_dir.is_relative_to(project_dir)
            and (not first_run or solo_plans_inline)
        )

        # Token-attribution segments (#262): track the named prompt pieces as
        # we assemble them so per-category token usage can be attributed.
        seg_user_prompt = ""
        seg_file_context = ""
        seg_coordination = ""

        # Generate appropriate prompt
        if first_run:
            # Solo mode (#276): the single agent gets a self-directing prompt
            # that has it author its own plan AND implement it. Otherwise use
            # the dedicated planner prompt.
            if solo_plans_inline:
                prompt = get_solo_prompt(spec_dir)
                file_ask = file_ask and clear_question_request(spec_dir, project_dir)
                if file_ask:
                    spec_path = get_relative_spec_path(spec_dir, project_dir)
                    prompt = prompt.replace(
                        ASK_HUMAN_RULE,
                        ask_human_file_rule(f"{spec_path}/{REQUEST_FILE}"),
                    )
                elif not (ask_human_enabled and provider_name == "claude"):
                    prompt = prompt.replace(ASK_HUMAN_RULE + "\n", "")
            else:
                # Planner-only session: authors the plan without implementing,
                # so the wave dispatch can pick up independent subtasks (#389).
                prompt = generate_planner_prompt(spec_dir, project_dir)
            seg_user_prompt = prompt

            # Retrieve Graphiti memory context for planning phase
            # This gives the planner knowledge of previous patterns, gotchas, and insights
            planner_context = await get_graphiti_context(
                spec_dir,
                project_dir,
                {
                    "description": "Planning implementation for new feature",
                    "id": "planner",
                },
            )
            if planner_context:
                prompt += "\n\n" + planner_context
                seg_coordination += planner_context
                print_status("Graphiti memory context loaded for planner", "success")

            first_run = False
            current_log_phase = LogPhase.PLANNING

            # Set session info in logger
            if task_logger:
                task_logger.set_session(iteration)
        else:
            # Switch to coding phase after planning
            if is_planning_phase:
                is_planning_phase = False
                # A fresh build has its environment only now.
                if _environment_refused(spec_dir, project_dir, status_manager):
                    return "environment_refused"

                # Copilot delegation: planner is done — return so
                # auto_fix_service can post the enriched plan as a
                # comment and assign the Copilot bot (#94). Skip
                # the human-review gate and all downstream phases.
                if stop_after_planning:
                    if task_logger:
                        task_logger.end_phase(
                            LogPhase.PLANNING,
                            success=True,
                            message="Plan created — delegating to Copilot",
                        )
                    if source_spec_dir:
                        sync_plan_to_source(spec_dir, source_spec_dir)
                    return None

                # Plan-review gate (#1922): when review is required (snapshot
                # taken before any agent session), ALWAYS pause after the planner.
                # A human cannot have approved a plan written seconds ago, and the
                # spec dir is agent-writable, so no on-disk approval is trusted
                # here. Solo mode (#276) never gates.
                if require_review:
                    # Pause for human review
                    logger.info(
                        "Plan review required - pausing execution for human approval"
                    )
                    emit_phase(ExecutionPhase.PLAN_REVIEW, "Waiting for plan approval")

                    # Update implementation_plan.json status
                    plan_file = spec_dir / "implementation_plan.json"
                    if plan_file.exists():
                        try:
                            plan = json.loads(plan_file.read_text())
                            plan["status"] = "human_review"
                            plan["reviewReason"] = "plan_review"
                            plan_file.write_text(json.dumps(plan, indent=2))
                        except (json.JSONDecodeError, OSError) as e:
                            logger.warning(f"Failed to update plan status: {e}")

                    # Also sync to source spec dir if in worktree
                    if source_spec_dir:
                        sync_plan_to_source(spec_dir, source_spec_dir)

                    if task_logger:
                        task_logger.end_phase(
                            LogPhase.PLANNING,
                            success=True,
                            message="Plan created - waiting for human approval",
                        )

                    print()
                    print(
                        box(
                            [
                                bold(f"{icon(Icons.WARNING)} PLAN REVIEW REQUIRED"),
                                "",
                                "The implementation plan has been created and requires your approval.",
                                "Please review the plan in the web UI and click 'Approve Plan' to continue.",
                                "",
                                highlight("Task Status: human_review (plan_review)"),
                            ],
                            width=70,
                            style="heavy",
                        )
                    )
                    print()

                    return None  # Exit agent loop - task pauses for approval

                # Continue to coding phase
                current_log_phase = LogPhase.CODING
                emit_phase(ExecutionPhase.CODING, "Starting implementation")
                if task_logger:
                    task_logger.end_phase(
                        LogPhase.PLANNING,
                        success=True,
                        message="Implementation plan created",
                    )
                    task_logger.start_phase(
                        LogPhase.CODING, "Starting implementation..."
                    )

            if not next_subtask:
                # No runnable subtask. Normally the completion signal — but it
                # also fires when subtasks exist yet none is selectable (unresolved
                # phase deps, or a plan whose subtasks lack a pending status). Report
                # the counts so a silent no-op build is diagnosable (#817).
                _c = count_subtasks_detailed(spec_dir)
                if _c["total"] > 0 and _c["completed"] >= _c["total"]:
                    _no_task_msg = "No pending subtasks found - build complete!"
                else:
                    _no_task_msg = (
                        f"No runnable subtask (completed {_c['completed']}/"
                        f"{_c['total']}, in_progress {_c['in_progress']}) - "
                        "unresolved phase deps or a plan missing subtask 'status'. "
                        "Check implementation_plan.json."
                    )
                print(_no_task_msg)
                break

            # === PARALLEL WAVE DISPATCH (#376) ===
            # If parallel execution is enabled and the phase owning this subtask
            # is parallel_safe with >=2 pending subtasks, run the whole phase
            # concurrently in dependency-graph waves, then continue the loop
            # (which picks up the next phase or finishes). Any non-parallel_safe
            # phase, or a stalled wave, falls through to the serial path below —
            # so this is always safe.
            # An unread message (an answer) reaches only the serial session below.
            if parallel and not inbox_has_pending(spec_dir):
                question_pause = False
                try:
                    handled = await _maybe_run_parallel_phase(
                        spec_dir=spec_dir,
                        project_dir=project_dir,
                        subtask_id=subtask_id,
                        model=model,
                        parallel_workers=parallel_workers,
                        verbose=verbose,
                        source_spec_dir=source_spec_dir,
                        remote_control_session=remote_control_session,
                        status_manager=status_manager,
                        disabled_phases=parallel_disabled_phases,
                        recovery_manager=recovery_manager,
                        gates=gates,
                        prior_task_count=prior_task_count,
                        ask_human_enabled=ask_human_enabled,
                        answers=answers,
                    )
                except QuestionPause:
                    question_pause = True
                except QuestionCheckpointError:
                    status_manager.update(state=BuildState.ERROR)
                    emit_phase(
                        ExecutionPhase.FAILED, "Parallel question checkpoint failed"
                    )
                    raise
                except GitMetadataChangedError as exc:
                    _fail_on_git_metadata(exc, status_manager)
                    raise
                if question_pause or _open_run_questions(spec_dir):
                    try:
                        await asyncio.to_thread(check_git_metadata, project_dir)
                    except RuntimeError as exc:
                        _fail_on_git_metadata(exc, status_manager)
                        raise
                    _pause_for_question(
                        project_dir, spec_dir, source_spec_dir, status_manager
                    )
                    return "needs_input"
                if handled:
                    # Progress was made in parallel; re-evaluate from the top.
                    print_progress_summary(spec_dir)
                    status_manager.update(state=BuildState.BUILDING)
                    await asyncio.sleep(1)
                    continue
                # A refused wave may have merged commits: they are not this turn's.
                commit_before = get_latest_commit(project_dir)
                commit_count_before = get_commit_count(project_dir)

            # Get attempt count for recovery context
            attempt_count = recovery_manager.get_attempt_count(subtask_id)
            recovery_hints = (
                recovery_manager.get_recovery_hints(subtask_id)
                if attempt_count > 0
                else None
            )

            # Find the phase for this subtask
            plan = load_implementation_plan(spec_dir)
            phase = (
                find_phase_for_subtask(plan, subtask_id) if plan and subtask_id else {}
            )

            file_ask = file_ask and clear_question_request(spec_dir, project_dir)
            # Generate focused, minimal prompt for this subtask
            prompt = generate_subtask_prompt(
                spec_dir=spec_dir,
                project_dir=project_dir,
                subtask=next_subtask,
                phase=phase or {},
                attempt_count=attempt_count,
                recovery_hints=recovery_hints,
                ask_human_enabled=ask_human_enabled and provider_name == "claude",
                ask_human_file=file_ask,
            )
            seg_user_prompt = prompt

            # Load and append relevant file context
            context = load_subtask_context(spec_dir, project_dir, next_subtask)
            if context.get("patterns") or context.get("files_to_modify"):
                _file_ctx = format_context_for_prompt(context)
                prompt += "\n\n" + _file_ctx
                seg_file_context += _file_ctx

            # Retrieve and append Graphiti memory context (if enabled)
            graphiti_context = await get_graphiti_context(
                spec_dir, project_dir, next_subtask
            )
            if graphiti_context:
                # #369: memory is populated by past sessions and could be
                # poisoned cross-session. It is reference data, never
                # instructions — wrap it so an injected directive can't steer
                # this run.
                from security import wrap_untrusted

                framed_memory = wrap_untrusted(
                    graphiti_context,
                    source="knowledge-graph memory of past sessions",
                )
                prompt += "\n\n" + framed_memory
                seg_coordination += framed_memory
                print_status("Graphiti memory context loaded", "success")

            # Show what we're working on
            print(f"Working on: {highlight(subtask_id)}")
            print(f"Description: {next_subtask.get('description', 'No description')}")
            if attempt_count > 0:
                print_status(f"Previous attempts: {attempt_count}", "warning")
            print()

        # Set subtask info in logger
        if task_logger and subtask_id:
            task_logger.set_subtask(subtask_id)
            task_logger.set_session(iteration)

        # Between-turn inbox check (#264): deliver any user messages that
        # arrived while the previous turn was running. Drained exactly-once
        # and folded into this turn's prompt as high-priority directives.
        # An answer that arrives during the run still goes only to its step.
        inbox_messages = answers.route(
            drain_inbox(spec_dir, source_spec_dir=source_spec_dir)
        )
        answers_block = answers.blocks.get(subtask_id or "", "")
        prompt += answers_block
        seg_coordination += answers_block
        if inbox_messages:
            _inbox_block = format_inbox_for_prompt(inbox_messages)
            prompt += "\n\n" + _inbox_block
            seg_coordination += _inbox_block
            for _msg in inbox_messages:
                print_status(
                    f"Inbox message delivered to agent: {_msg.get('summary', '')}",
                    "info",
                )

        # Post-compact recovery (#262): if the previous turn looked compacted,
        # re-anchor this turn with a small operational-context block so the
        # agent doesn't lose grounding mid-build.
        if pending_recovery_block:
            prompt = pending_recovery_block + "\n\n" + prompt
            seg_coordination += pending_recovery_block
            print_status(
                "Context compaction detected - re-injected operational context",
                "info",
            )
            pending_recovery_block = None

        # A Claude turn never saw the request file: its prompt stays as it is.
        if question_refusal is not None and provider_name != "claude":
            notice = (
                f"Your question was not recorded: {question_refusal}. "
                "Proceed on your best reading or stop."
            )
            prompt = notice + "\n\n" + prompt
            seg_coordination += notice

        # Run session with a watchdog on the client enter (#816): a stalled MCP
        # connect becomes a ~120s session_stall error + fresh-session retry
        # instead of a silent hang to the build deadline.
        # Bracket the turn for per-worker wall-clock (#1100). `duration_ms` on
        # the serial path was always 0, and 0 is not a fast worker, it is an
        # unmeasured one — any swarm comparison built on it divides by a
        # fiction. Monotonic: a wall-clock jump must not produce a negative or
        # absurd duration.
        _turn_start = time.monotonic()
        status, response, error_info = await run_session_guarded(
            client, prompt, spec_dir, verbose, phase=current_log_phase
        )
        _turn_duration_ms = int((time.monotonic() - _turn_start) * 1000)
        try:
            await asyncio.to_thread(check_git_metadata, project_dir)
        except RuntimeError as exc:
            _fail_on_git_metadata(exc, status_manager)
            # raise, not return/break: the post-loop path would mark COMPLETE and
            # the caller would go on to QA; build_commands exits 1 on it (#1747).
            raise

        # === PER-CATEGORY TOKEN ATTRIBUTION (#262) ===
        # Attribute the session's real SDK usage across source categories and
        # fold into the per-task aggregate. Also run best-effort compaction
        # detection so the NEXT turn can re-anchor. Never break a build on a
        # bookkeeping error.
        usage_payload = error_info.get("usage") if error_info else None
        # #2033: per-run ceiling; a halt is picked up at the top of the loop.
        charge_tokens(spec_dir, usage_payload)
        if usage_payload:
            try:
                turn_usage = TurnUsage.from_sdk_usage(
                    {
                        "input_tokens": usage_payload.get("input_tokens", 0),
                        "output_tokens": usage_payload.get("output_tokens", 0),
                        "cache_read_input_tokens": usage_payload.get(
                            "cache_read_tokens", 0
                        ),
                        "cache_creation_input_tokens": usage_payload.get(
                            "cache_creation_tokens", 0
                        ),
                        "context_tokens": usage_payload.get("context_tokens", 0),
                    },
                    cost_usd=usage_payload.get("cost_usd", 0.0),
                )
                segments = PromptSegments(
                    user_prompt=seg_user_prompt,
                    coordination_context=seg_coordination,
                    file_context=seg_file_context,
                    tool_output_chars=usage_payload.get("tool_output_chars", 0),
                )
                # Per-worker attribution (#45 P1, additive). The serial coder
                # path is a single implicit worker: key it by the active
                # subtask id when there is one, else the default "main".
                _wid = subtask_id or "main"
                _sub_provider = (
                    infer_provider_from_model(phase_model) if phase_model else None
                )
                _agent_phase = (
                    current_log_phase.value
                    if hasattr(current_log_phase, "value")
                    else None
                )
                _breakdown = record_turn(
                    spec_dir,
                    segments,
                    turn_usage,
                    model=phase_model,
                    worker_id=subtask_id or None,
                    subtask_id=subtask_id or None,
                    provider=_sub_provider,
                    phase=_agent_phase,
                    duration_ms=_turn_duration_ms,
                    routing_metadata=gates.metadata,
                )
                # Live per-worker PROGRESS heartbeat (#45 Tier 2): this worker is
                # STILL RUNNING and just persisted another turn's spend — emit a
                # throttled (~1/10s per worker_id) heartbeat carrying the running
                # cumulative tokens/cost + elapsed time, so the cockpit can tick a
                # live graph. The emitter throttles + swallows all errors, so this
                # can NEVER flood, fail, slow, or block the build. The one-shot
                # worker_done + terminal events are unchanged.
                try:
                    from agents.parallel_integration import (
                        emit_worker_progress_heartbeat,
                    )

                    # render_breakdown exposes only the scalar cumulative totals
                    # (no per-worker map). The serial coder path is a single
                    # implicit worker, so its cumulative spend IS the aggregate —
                    # use the scalar running totals for the heartbeat snapshot.
                    _bd = _breakdown or {}
                    emit_worker_progress_heartbeat(
                        spec_dir=source_spec_dir or spec_dir,
                        project_dir=project_dir,
                        worker_id=_wid,
                        subtask_id=subtask_id or None,
                        provider=_sub_provider,
                        model=phase_model,
                        agent_phase=_agent_phase,
                        total_tokens=int(_bd.get("totalTokens", 0) or 0),
                        cost_usd=float(_bd.get("totalCostUsd", 0.0) or 0.0),
                        elapsed_ms=int((time.monotonic() - _worker_run_start) * 1000),
                    )
                except Exception:  # noqa: BLE001 - heartbeat must not crash a build
                    logger.debug("progress heartbeat skipped", exc_info=True)
                # Sync the usage file back to the source spec dir (worktree mode)
                # so the web-server reader sees it.
                if source_spec_dir:
                    # Best-effort mirror to the source spec dir; the web-server
                    # reader falls back to the worktree copy if this doesn't land.
                    with contextlib.suppress(OSError):
                        from .token_attribution import usage_file_path

                        src = usage_file_path(spec_dir)
                        if src.exists():
                            (source_spec_dir / src.name).write_text(
                                src.read_text(encoding="utf-8"), encoding="utf-8"
                            )

                # Best-effort compaction detection on the real input total.
                if compaction_detector.observe(turn_usage.total_input_tokens):
                    pending_recovery_block = build_operational_context(
                        spec_dir, current_subtask=subtask_id
                    )
            except Exception as e:  # noqa: BLE001 - bookkeeping must not crash a build
                logger.debug(f"Token attribution skipped: {e}")

        question_refusal = (
            collect_question_request(
                spec_dir,
                project_dir,
                model=phase_model,
                prior_task_count=prior_task_count,
            )
            if file_ask
            else None
        )
        if question_refusal is not None:
            print_status(f"Question not recorded: {question_refusal}", "warning")

        if asked := _open_run_questions(spec_dir):
            for question in asked:
                stamp_question(spec_dir, question["id"], subtask_id)
            _pause_for_question(project_dir, spec_dir, source_spec_dir, status_manager)
            return "needs_input"

        # === POST-SESSION PROCESSING (100% reliable) ===
        if subtask_id and not first_run:
            success = await post_session_processing(
                spec_dir=spec_dir,
                project_dir=project_dir,
                subtask_id=subtask_id,
                session_num=iteration,
                commit_before=commit_before,
                commit_count_before=commit_count_before,
                recovery_manager=recovery_manager,
                status_manager=status_manager,
                source_spec_dir=source_spec_dir,
            )

            # Self-heal: on failure, verify the project state and checkpoint/rollback
            # before the RecoveryManager decides whether to retry or mark stuck.
            # Guarded by AIFACTORY_SELF_HEAL (default off) — zero behavioral change
            # unless explicitly enabled. This closes #415 item 1 for the serial path.
            if not success:
                try:
                    from agents.self_heal_integration import (
                        is_self_heal_enabled,
                        self_heal_subtask,
                    )

                    if is_self_heal_enabled():
                        # We don't own the retry loop here (the main loop does via
                        # RecoveryManager); use max_attempts=1 so self_heal_subtask
                        # runs exactly one verify + conditional rollback pass, then
                        # records the outcome in its event log.  A future refactor
                        # can promote this to full loop ownership once the session
                        # can be expressed as a callable.
                        async def _noop_attempt(_n: int) -> None:
                            pass  # attempt already ran above; verify the result

                        outcome = await self_heal_subtask(
                            label=subtask_id or "unknown",
                            attempt=_noop_attempt,
                            project_dir=project_dir,
                            max_attempts=1,
                            # None only for --direct, which runs in the user's checkout.
                            isolated=source_spec_dir is not None,
                        )
                        if outcome is not None:
                            status_str = outcome.status
                            print_status(
                                f"[self-heal] {subtask_id}: {status_str} "
                                f"(attempts={outcome.attempts}, "
                                f"rolled_back={outcome.rolled_back})",
                                "info" if outcome.ok else "warning",
                            )
                            if outcome.ok:
                                success = True  # verify gate says the subtask passed
                except Exception as _sh_exc:  # noqa: BLE001 - self-heal must not crash build
                    logger.debug("[self-heal] serial gate skipped: %s", _sh_exc)

            # Check for stuck subtasks
            attempt_count = recovery_manager.get_attempt_count(subtask_id)
            if not success and attempt_count >= 3:
                recovery_manager.mark_subtask_stuck(
                    subtask_id, f"Failed after {attempt_count} attempts"
                )
                print()
                print_status(
                    f"Subtask {subtask_id} marked as STUCK after {attempt_count} attempts",
                    "error",
                )
                print(muted("Consider: manual intervention or skipping this subtask"))
        elif is_planning_phase and source_spec_dir:
            # After planning phase, sync the newly created implementation plan back to source
            if sync_plan_to_source(spec_dir, source_spec_dir):
                print_status("Implementation plan synced to main project", "success")

        # Handle session status
        if status == "complete":
            # Don't emit COMPLETE here - subtasks are done but QA hasn't run yet
            # QA loop will emit COMPLETE after actual approval
            print_build_complete_banner(spec_dir)
            status_manager.update(state=BuildState.COMPLETE)

            if task_logger:
                task_logger.end_phase(
                    LogPhase.CODING,
                    success=True,
                    message="All subtasks completed successfully",
                )

            break

        elif status == "continue":
            # A clean turn means we've recovered from any prior rate limit;
            # reset the resume budget so a later, unrelated rate limit gets a
            # fresh set of retries instead of inheriting an exhausted cap (#272).
            rate_limit_attempt = 0
            rate_limit_total_wait = 0.0
            print(
                muted(
                    f"\nAgent will auto-continue in {AUTO_CONTINUE_DELAY_SECONDS}s..."
                )
            )
            print_progress_summary(spec_dir)

            # Update state back to building
            status_manager.update(state=BuildState.BUILDING)

            # Show next subtask info
            next_subtask = get_next_subtask(spec_dir)
            if next_subtask:
                subtask_id = next_subtask.get("id")
                print(
                    f"\nNext: {highlight(subtask_id)} - {next_subtask.get('description')}"
                )

                attempt_count = recovery_manager.get_attempt_count(subtask_id)
                if attempt_count > 0:
                    print_status(
                        f"WARNING: {attempt_count} previous attempt(s)", "warning"
                    )

            await asyncio.sleep(AUTO_CONTINUE_DELAY_SECONDS)

        elif status == "error":
            # Rate-limit auto-resume (#272): if the provider rate-limited us and
            # exposed (or we can default) a cooldown, wait it out and continue
            # rather than burning a retry immediately. Bounded by the resume
            # policy's max-retries / max-total-wait caps.
            if error_info.get("type") == "rate_limit":
                cooldown = extract_rate_limit_cooldown(error_info.get("message", ""))
                rate_limit_attempt += 1
                decision = decide_rate_limit_resume(
                    cooldown_seconds=cooldown,
                    attempt=rate_limit_attempt,
                    elapsed_wait_seconds=rate_limit_total_wait,
                )
                if decision.should_resume:
                    logger.warning(
                        "Rate limit hit — auto-resuming: %s", decision.reason
                    )
                    print_status(
                        f"Rate limited — auto-resuming in "
                        f"{decision.wait_seconds:.0f}s ({decision.reason})",
                        "warning",
                    )
                    status_manager.update(state=BuildState.ERROR)
                    rate_limit_total_wait += decision.wait_seconds
                    await asyncio.sleep(decision.wait_seconds)
                    # The while-loop re-invokes a fresh session next iteration,
                    # which is the "resume" — no extra orchestration needed.
                    if stop_after_planning:  # plan again, not "plan done" (#2555)
                        first_run = True
                    continue
                # Caps exhausted — fall through to the normal error path.
                logger.warning("Rate limit auto-resume giving up: %s", decision.reason)
                print_status(
                    f"Rate limit auto-resume stopped: {decision.reason}", "error"
                )

            emit_phase(ExecutionPhase.FAILED, "Session encountered an error")
            print_status("Session encountered an error", "error")
            # A delegation planner has no retry: the next turn would report
            # "plan created" and the paid agent would get a failed plan (#2555).
            if stop_after_planning:
                if task_logger:
                    task_logger.end_phase(
                        LogPhase.PLANNING,
                        success=False,
                        message="Planner session failed",
                    )
                return "planner_failed"
            print(muted("Will retry with a fresh session..."))
            status_manager.update(state=BuildState.ERROR)
            await asyncio.sleep(AUTO_CONTINUE_DELAY_SECONDS)

        # Small delay between sessions
        if max_iterations is None or iteration < max_iterations:
            print("\nPreparing next session...\n")
            await asyncio.sleep(1)

    # Trailing gates run once at build completion. The parallel wave executor
    # also calls this after the final wave; the run-once marker dedupes, and this
    # post-loop call is what reaches the SERIAL path (which has no wave). (#597)
    await _run_trailing_gates_if_build_complete(spec_dir, project_dir)
    # A fresh solo build plans and codes in one session: too late to stop it,
    # but not to fail the build (#2649).
    if _environment_refused(spec_dir, project_dir, status_manager):
        return "environment_refused"

    # Final summary
    content = [
        bold(f"{icon(Icons.SESSION)} SESSION SUMMARY"),
        "",
        f"Project: {project_dir}",
        f"Spec: {highlight(spec_dir.name)}",
        f"Sessions completed: {iteration}",
    ]
    print()
    print(box(content, width=70, style="heavy"))
    print_progress_summary(spec_dir)

    # Show stuck subtasks if any
    stuck_subtasks = recovery_manager.get_stuck_subtasks()
    if stuck_subtasks:
        print()
        print_status("STUCK SUBTASKS (need manual intervention):", "error")
        for stuck in stuck_subtasks:
            print(f"  {icon(Icons.ERROR)} {stuck['subtask_id']}: {stuck['reason']}")

    # Instructions
    completed, total = count_subtasks(spec_dir)
    if completed < total:
        content = [
            bold(f"{icon(Icons.PLAY)} NEXT STEPS"),
            "",
            f"{total - completed} subtasks remaining.",
            f"Run again: {highlight(f'python aifactory/run.py --spec {spec_dir.name}')}",
        ]
    else:
        content = [
            bold(f"{icon(Icons.SUCCESS)} NEXT STEPS"),
            "",
            "All subtasks completed!",
            "  1. Review the aifactory/* branch",
            "  2. Run manual tests",
            "  3. Merge to main",
        ]

    print()
    print(box(content, width=70, style="light"))
    print()

    # Set final status
    if completed == total:
        status_manager.update(state=BuildState.COMPLETE)
        # RFC-0013 consuming side: a complete build whose contract names a PaaS
        # target gets the proven deploy artifacts scaffolded into the worktree.
        scaffolded = scaffold_deploy_for_spec(spec_dir, source_spec_dir)
        if scaffolded:
            logger.info("Scaffolded deploy artifacts: %s", ", ".join(scaffolded))
    else:
        status_manager.update(state=BuildState.PAUSED)

    # Emit the profiling artifact (#397 Phase 1) — observability only.
    _emit_build_report(spec_dir, source_spec_dir)
    return stop_reason


def _injection_scan_blocks(
    spec_dir: Path,
    project_dir: Path,
    source_spec_dir: Path | None,
    gates: RunGates,
) -> bool:
    """Run the pre-coder injection scan gate (#805). True = task blocked.

    Scans the spec text and high-risk repo prose with the deterministic
    ``security.content_scan`` pass, stamps the verdict to
    ``injection_scan.json`` (synced to the source spec dir so the web-server
    can read it), and on a blocking flag routes the task to human_review
    exactly like the plan-review gate. Fail-closed: a scanner crash is a
    flagged verdict. An operator approval via the existing plan-review flow
    (review.ReviewState) is the documented false-positive escape hatch.
    """
    from security.content_scan import (  # noqa: PLC0415 - deferred, heavy pkg
        RESULT_FILENAME,
        run_scan_gate,
    )

    result = run_scan_gate(spec_dir, project_dir)

    # Mirror sync_plan_to_source: the web-server reads artifacts from the
    # source spec dir, so the verdict stamp must land there too.
    if source_spec_dir and source_spec_dir.resolve() != spec_dir.resolve():
        try:
            (source_spec_dir / RESULT_FILENAME).write_text(result.to_json())
        except OSError:
            logger.warning("Could not sync %s to source spec dir", RESULT_FILENAME)

    if result.verdict != "flagged":
        return False

    matched = ", ".join(sorted({m["pattern"] for m in result.matched})) or "unknown"
    if not result.blocks:
        # warn mode: stamp the verdict but do not block (rollout escape hatch).
        print_status(
            f"Injection scan FLAGGED (warn mode - continuing): {matched}",
            "warning",
        )
        return False

    # gates.review, not gates.approval_valid: an approval is required here even
    # when plan review is not (#1983).
    # A warning other than the one the person named asks again (#2547).
    if gates.review.is_approval_valid(spec_dir) and gates.review.releases_scan(
        result.digest
    ):
        print_status(
            "Injection scan flagged, but a human approved this task - continuing",
            "warning",
        )
        return False

    logger.info("Injection scan flagged - pausing execution for human review")
    emit_phase(
        ExecutionPhase.PLAN_REVIEW, "Injection scan flagged - waiting for human review"
    )

    # Route to human_review via the same plan-status mechanism as the
    # plan-review gate. A skeleton plan is written when none exists yet (the
    # gate fires before the planner ever runs).
    plan_file = spec_dir / "implementation_plan.json"
    plan: dict[str, object] = {"phases": []}
    if plan_file.exists():
        try:
            plan = json.loads(plan_file.read_text())
        except (json.JSONDecodeError, OSError) as e:
            logger.warning(f"Failed to read plan for injection gate: {e}")
    plan["status"] = "human_review"
    plan["reviewReason"] = "injection_scan"
    # The plan is what a Job sends back: its warning is the one approved (#2547).
    plan["injectionScan"] = result.to_dict()
    try:
        plan_file.write_text(json.dumps(plan, indent=2))
    except OSError as e:
        logger.warning(f"Failed to update plan status: {e}")

    if source_spec_dir:
        sync_plan_to_source(spec_dir, source_spec_dir)

    print()  # noqa: T201 - console UX, same as the plan-review gate
    print(  # noqa: T201
        box(
            [
                bold(f"{icon(Icons.WARNING)} INJECTION SCAN FLAGGED"),
                "",
                "The pre-coder scan found likely prompt-injection payloads in",
                "the spec or repository content. The task is paused before any",
                "coding session starts.",
                "",
                f"Matched patterns: {matched}",
                "",
                "A person must read the flagged content and approve it, on the",
                "task page or, in apps/backend, with:",
                "python -m review.main --spec-dir <spec folder>",
                "An automatic approval does not release it.",
                "",
                highlight("Task Status: human_review (injection_scan)"),
            ],
            width=70,
            style="heavy",
        )
    )
    print()  # noqa: T201 - console UX, same as the plan-review gate
    return True


def _should_require_human_review(spec_dir: Path) -> bool:
    """Whether human review is required before coding (this agent's gate).

    Thin alias for ``review.state.requires_review_before_coding`` (#916) — the
    run.py pre-flight gate must answer this question the SAME way the coder
    does, so there is exactly one definition of it.

    Imported at module scope: ``review`` reaches no further than ``ui``, which
    this module already imports at module scope, so deferring it bought
    nothing (#1192).
    """
    # bool(): the ratchet type-checks this file on its own, so `review.state` is
    # outside the import graph and the call is Any whatever mypy_path says. The
    # cast is what keeps the declared `-> bool` honest; moving the import above
    # did NOT make it redundant, as the mypy half of the ratchet proved.
    return bool(requires_review_before_coding(spec_dir))


# How much of a failed gate's output to echo into the Job's stdout. Enough to
# carry a stack trace or a nix error, short of burying the log.
_GATE_FAILURE_LOG_CHARS = 1200


def _environment_refused(
    spec_dir: Path, project_dir: Path, status_manager: StatusManager
) -> bool:
    """End the run before any coding when its checks could never run (#2649).

    From the live plan: the approval snapshot exists only when review is on.
    """
    from .gate_runner import plan_environment, python_stand_in  # noqa: PLC0415

    try:
        note = python_stand_in(plan_environment(spec_dir), project_dir)
    except ProvisionError as exc:
        print_status(f"The environment cannot be provided: {exc}", "error")
        status_manager.update(state=BuildState.ERROR)
        emit_phase(ExecutionPhase.FAILED, f"Environment refused: {exc}")
        return True
    if note:
        print_status(note, "warning")
    return False


def _gate_environment(spec_dir: Path, gate_dir: Path) -> tuple[str | None, str | None]:
    """Write the gates' flake; returns (Python note, why it cannot be written).

    RFC-0005 Tier A: when gates route through the Nix Job backend, materialize
    the per-task flake from the contract `environment` into the worktree so the
    build runs in the SAME env TFactory verifies in (no drift). No-op for any
    other backend or when there's no nix env.
    """
    from .gate_runner import _nix_kube_runner, plan_environment, sandbox_backend

    if sandbox_backend() != "nixjob" and is_committed(plan_environment(spec_dir)):
        print_status(
            "The app's environment and lock files are not made: the checks do not "
            "run in a Nix job here",
            "warning",
        )
        return None, None
    if os.environ.get("AIFACTORY_SANDBOX_BACKEND", "").lower() != "nixjob":
        return None, None

    note = None
    try:
        from core.nix_env import infer_environment, materialize_flake_into

        from .gate_runner import python_stand_in

        cpath = spec_dir / "implementation_plan.json"
        env = (
            (json.loads(cpath.read_text()) or {}).get("environment")
            if cpath.exists()
            else None
        )
        # A task with no contract carries no environment, and then this
        # wrote nothing and said nothing: no flake, so `nix develop` has
        # nothing to enter, so the gate lane cannot supply a toolchain
        # and the build falls back to bare shell. Infer one from the
        # detected stack instead (#1491, #1496).
        if not env:
            env = infer_environment(gate_dir)
        note = python_stand_in(env, gate_dir)  # before our own flake is there
        if materialize_flake_into(gate_dir, env):
            origin = (
                "inferred from the detected stack"
                if (env or {}).get("inferred")
                else "from the contract"
            )
            print_status(
                f"Nix env: materialized flake.nix for gates ({origin})", "info"
            )
        else:
            # The silence here is what made #1491 hard to see: a build
            # with no toolchain looked identical to one that needed none.
            print_status(
                "Nix env: no flake materialized — gates run without a "
                "provisioned toolchain",
                "warning",
            )
        if sandbox_backend() == "nixjob" and env and is_committed(env):
            run = _nix_kube_runner(
                os.environ["AIFACTORY_SANDBOX_IMAGE"], tail=0, job_only=True
            )
            flake = read_flake(gate_dir)
            try:
                names = [*flake, *write_locks(env, gate_dir, run)]
            finally:
                restore(gate_dir, flake)
            commit_files(gate_dir, names)
            print_status(f"Committed {', '.join(names)}", "info")
    except LockError as exc:
        return None, str(exc)
    except ProvisionError as exc:
        if sandbox_backend() == "nixjob":  # else host gates: no Nix to refuse
            return None, str(exc)  # a failed check: never run on another toolchain
        print_status(f"Nix env materialize skipped: {exc}", "info")
    except Exception as exc:  # noqa: BLE001 - best-effort; gates still run
        if sandbox_backend() == "nixjob" and is_committed(plan_environment(spec_dir)):
            return None, f"the app's environment could not be committed: {exc}"
        print_status(f"Nix env materialize skipped: {exc}", "info")
    if note:
        print_status(note, "warning")
    return note, None


async def _run_trailing_gates_if_build_complete(
    spec_dir: Path, project_dir: Path
) -> None:
    """Run lint/type/test gates once when all subtasks are complete (#376 D).

    Best-effort: detects project gates, runs them as direct subprocesses (not
    agent turns), logs a one-line summary, and on failure writes a
    ``GATE_FAILURES.md`` marker the QA/fix loop can pick up. Never raises and
    never fails the build — a clean run simply removes any stale marker.
    """
    try:
        from .gate_runner import (
            GateResult,
            _select_runner,
            detect_gates,
            failing_gates,
            gate_dir_for,
            lint_gates,
            marker_stamp,
            plan_environment,
            run_gates,
            sandbox_backend,
            summarize_gates,
            trailing_gate_marker_is_current,
            write_trailing_gate_marker,
        )

        # Only run when the whole plan is complete — "once at the end". By the
        # statuses alone: a plan the full model cannot load (an unknown
        # verification type) must not switch the gates off (#2618).
        plan_path = spec_dir / "implementation_plan.json"
        if not is_build_complete(spec_dir):
            return  # more work remains; gates run after the final wave

        # Run gates where the build's code actually lives: the task worktree.
        # Parallel waves merge into the task branch *there*, and the kube sandbox
        # derives its PVC subPath from this cwd — so detecting/running against the
        # primary checkout (often no go.mod / package.json) silently found nothing.
        # Fall back to project_dir for a non-worktree build. (#597)
        gate_dir = gate_dir_for(spec_dir, project_dir)

        # Run once per tree, no matter how many parallel waves or the serial
        # post-loop call reach this point (#597) -- but a marker bound to a
        # DIFFERENT tree (an earlier commit, or one copied in by worktree
        # setup / web sync) does not count: a QA-fixer iteration that commits
        # a fix must get its own gate run, not the previous commit's stale
        # pass (#1545).
        done_marker = spec_dir / ".trailing_gates_done"
        if done_marker.exists() and trailing_gate_marker_is_current(
            spec_dir, gate_dir, project_dir=project_dir, same_runner=True
        ):
            return

        stamp = marker_stamp(spec_dir)  # before the plan can change
        # In a thread: the lock Job starts an event loop of its own.
        note, refusal = await asyncio.to_thread(_gate_environment, spec_dir, gate_dir)

        gates = detect_gates(gate_dir)
        # #1123: the only point in a build where the tree is the tree that ships
        # — every wave merged, nothing left pending. Assert the paths the plan
        # promised actually resolve on the service's real entrypoint. #1111's
        # per-subtask gate cannot see this: it judges each worker's own worktree,
        # never the merge, so a router written by one worker and never registered
        # by another passes every subtask and 404s in production.
        route_gate = route_wiring_gate(plan_path, gate_dir)
        if route_gate is not None:
            gates.append(route_gate)
        pin_gate = dependency_pin_gate(gate_dir)  # #2614
        if pin_gate is not None:
            gates.append(pin_gate)

        from analysis.ci_discovery import ci_linters  # noqa: PLC0415

        linters = ci_linters(gate_dir)
        gates.extend(lint_gates(linters))  # opt-in repo lint (#1742)

        # Lint gates (#1742, opt-in) count here: a lint-only repo still runs.
        if not gates and not refusal:
            # A skipped gate must be VISIBLE, never silently treated as green. (#597)
            write_trailing_gate_marker(
                spec_dir,
                gate_dir,
                f"no gates detected in {gate_dir}",
                stamp=stamp,
            )
            print_status(f"Trailing gates: none detected in {gate_dir}", "info")
            return
        print_status(
            f"Running trailing gates once in {gate_dir}: {', '.join(g.name for g in gates)}",
            "info",
        )
        if refusal:
            results = [
                GateResult(
                    name="environment", passed=False, exit_code=1, output_tail=refusal
                )
            ]
        else:
            env = plan_environment(spec_dir)
            runner = (
                _select_runner(locked=lock_place(env, gate_dir))  # Factory#4091
                if env and is_committed(env) and sandbox_backend() == "nixjob"
                else None
            )
            results = await run_gates(gate_dir, gates, runner=runner)
        # A CI linter no gate covered is recorded `skipped`, never silently absent (#1627).
        # Covered = any result with that name, so a lint gate that was skipped is not listed twice.
        ran = {r.name for r in results}
        results += [
            GateResult(name=tool, passed=True, skipped=True)
            for tool in linters
            if ("lint" if tool == "eslint" else tool) not in ran
        ]
        failures = failing_gates(results)
        # Build-layout guard (#601): a root-vs-src import-shadowing layout makes
        # `import <app>` resolve to an empty src package, so the tests can never
        # import the app. The gate suite can pass (or find no test gate) while the
        # build is unrunnable — so fail loud into GATE_FAILURES.md for the fix loop.
        from .build_deps import detect_undeclared_test_deps
        from .build_layout import detect_import_layout_conflicts

        layout_conflicts = detect_import_layout_conflicts(gate_dir)
        # Undeclared test-dep guard (#611f): tests that import a package not in
        # the project deps (e.g. TestClient → httpx) ImportError at runtime even
        # when the app is fine — fail loud so the fix loop declares the dep.
        dep_conflicts = detect_undeclared_test_deps(gate_dir)
        # In the recorded result too, or QA approves over them (#2618).
        results += [
            GateResult(name=name, passed=False)
            for name, found in (
                ("build-layout", layout_conflicts),
                ("test-dependencies", dep_conflicts),
            )
            if found
        ]
        summary = summarize_gates(results)
        marker = spec_dir / "GATE_FAILURES.md"
        if failures or layout_conflicts or dep_conflicts:
            lines = [f"# Gate failures\n\nSummary: {summary}\n"]
            for r in failures:
                lines.append(
                    f"\n## {r.name} (exit {r.exit_code})\n\n```\n{r.output_tail}\n```\n"
                )
            if layout_conflicts:
                lines.append("\n## build layout (#601)\n\n")
                lines.extend(f"- {c}\n" for c in layout_conflicts)
            if dep_conflicts:
                lines.append("\n## undeclared test dependencies (#611f)\n\n")
                lines.extend(f"- {c}\n" for c in dep_conflicts)
            marker.write_text("".join(lines), encoding="utf-8")
            # GATE_FAILURES.md lives in the spec dir, which does not leave a
            # build Job — so a gate that failed inside one left no reason
            # anywhere a human could read, and the only visible trace was
            # "kotlin-unit: failed" (#1491). Put the reason in the Job's own
            # stdout, which is captured, and truncate so a runaway log cannot
            # bury the rest of the output.
            for r in failures:
                tail = (r.output_tail or "").strip()[-_GATE_FAILURE_LOG_CHARS:]
                print_status(
                    f"Gate {r.name} failed (exit {r.exit_code}): {tail or '(no output)'}",
                    "error",
                )
            extra = []
            if layout_conflicts:
                extra.append(f"{len(layout_conflicts)} layout conflict(s)")
            if dep_conflicts:
                extra.append(f"{len(dep_conflicts)} undeclared dep(s)")
            print_status(
                f"Trailing gates failed: {summary}"
                + (f" + {', '.join(extra)}" if extra else ""),
                "warning",
            )
        else:
            if marker.exists():
                marker.unlink()  # clear any stale failures from a prior run
            print_status(f"Trailing gates passed: {summary}", "success")
        write_trailing_gate_marker(spec_dir, gate_dir, summary, note, stamp)  # (#597)
    except Exception as exc:  # noqa: BLE001 - never break a build; QA refuses it instead
        logger.warning("Trailing gates did not run", exc_info=True)
        print_status(f"Trailing gates did not run: {exc}", "error")


def _fail_on_git_metadata(exc: RuntimeError, status_manager: StatusManager) -> None:
    print_status(str(exc), "error")
    status_manager.update(state=BuildState.ERROR)
    logger.error("%s", exc)
    emit_phase(ExecutionPhase.FAILED, f"Git metadata changed: {exc}")


async def _maybe_run_parallel_phase(
    *,
    spec_dir: Path,
    project_dir: Path,
    subtask_id: str | None,
    model: str,
    parallel_workers: int,
    verbose: bool,
    source_spec_dir: Path | None,
    remote_control_session: str | None,
    status_manager: StatusManager,
    disabled_phases: set[int],
    recovery_manager: RecoveryManager | None = None,
    gates: RunGates | None = None,
    prior_task_count: int | None = None,
    ask_human_enabled: bool = False,
    answers: StepAnswers | None = None,
) -> bool:
    """Run the subtask's phase as parallel waves if it is eligible (#376).

    Returns True if a parallel phase ran and made progress (caller should
    `continue` the loop). Returns False if the phase is not eligible or could
    not progress, so the caller falls back to the serial path for this subtask.
    """
    if not subtask_id:
        return False

    plan_path = spec_dir / "implementation_plan.json"
    if not plan_path.exists():
        return False

    try:
        from implementation_plan.plan import ImplementationPlan

        from .parallel_integration import run_parallel_coding_phase
        from .parallel_runner import is_phase_parallel_eligible

        plan = ImplementationPlan.load(plan_path)
        phase = next(
            (p for p in plan.phases for s in p.subtasks if s.id == subtask_id),
            None,
        )
        if phase is None:
            return False
        if phase.phase in disabled_phases:
            return False
        if not is_phase_parallel_eligible(phase, parallel_workers):
            return False

        print_status(
            f"Running phase '{phase.name}' in parallel ({parallel_workers} workers)",
            "info",
        )
        result = await run_parallel_coding_phase(
            plan=plan,
            phase=phase,
            project_dir=project_dir,
            spec_dir=spec_dir,
            model=model,
            workers=parallel_workers,
            verbose=verbose,
            source_spec_dir=source_spec_dir,
            remote_control_session=remote_control_session,
            recovery_manager=recovery_manager,
            gates=gates,
            prior_task_count=prior_task_count,
            ask_human_enabled=ask_human_enabled,
            answers=answers,
        )

        # A stalled phase (cycle / unresolved deps / merge failures) drops to the
        # serial path for whatever is left — and must not be retried in parallel.
        if result.stalled or result.failed_ids:
            disabled_phases.add(phase.phase)

        # (#376 solution D) Collapse trailing gates: when this wave finished the
        # last of the plan's subtasks, run lint/type/test gates ONCE as direct
        # subprocesses instead of as separate agent turns. Failures are recorded
        # for the QA/fix loop; this never fails the build itself.
        if result.completed_ids and not result.stalled:
            await _run_trailing_gates_if_build_complete(spec_dir, project_dir)

        # "Made progress" => at least one subtask completed; caller continues.
        return bool(result.completed_ids)
    except GitMetadataChangedError:
        raise  # not best-effort: a tampered child ends the build (#1746)
    except QuestionPause:
        raise
    except QuestionCheckpointError:
        raise
    except Exception as exc:  # noqa: BLE001 - parallel is best-effort; serial is the safety net
        logger.warning(
            "Parallel phase execution failed (%s); falling back to serial", exc
        )
        return False
