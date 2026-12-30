"""
QA Validation Loop Orchestration
=================================

Main QA loop that coordinates reviewer and fixer sessions until
approval or max iterations.
"""

import hashlib
import json
import os
import re
import subprocess
import time as time_module
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agents.coder import _fail_on_git_metadata
from agents.model_identity import read_identities, record_identity
from agents.utils import load_implementation_plan
from core.client import create_client
from core.git_metadata import check_git_metadata
from core.provider_failover import DeadlineBudget, next_provider, should_failover
from debug import debug, debug_error, debug_section, debug_success, debug_warning
from phase_config import (
    get_model_betas,
    get_provider_extra_kwargs,
    infer_provider_from_model,
)
from phase_event import ExecutionPhase, emit_phase
from progress import count_subtasks, is_build_complete
from providers.factory import get_provider
from run_gates import RunGates
from task_logger import (
    LogPhase,
    get_task_logger,
)
from ui import StatusManager, print_status

from .criteria import (
    MAX_QA_ITERATIONS,
    get_qa_iteration_count,
    get_qa_signoff_status,
    save_implementation_plan,
)
from .fixer import run_qa_fixer_session
from .independence import IndependentReviewUnavailable, is_configured, pick_reviewer
from .providers import get_qa_llm_provider
from .report import (
    create_manual_test_plan,
    escalate_to_human,
    get_iteration_history,
    get_recurring_issue_summary,
    has_recurring_issues,
    is_no_test_project,
    record_iteration,
)
from .review_cycle import (
    record_started,
    request_review,
    resolve_review,
)
from .reviewer import run_qa_agent_session

# Configuration
# MAX_QA_ITERATIONS now lives in `.criteria` (#1317) and is imported above;
# re-exported here so `from qa.loop import MAX_QA_ITERATIONS` keeps working.
MAX_CONSECUTIVE_ERRORS = 3  # Stop after 3 consecutive errors without progress


def _evidence_dir(spec_dir: Path, source_spec_dir: Path | None) -> Path:
    return (
        source_spec_dir
        if source_spec_dir and source_spec_dir != Path(os.devnull)
        else spec_dir
    )


def _clear_evidence(spec_dir: Path) -> None:
    for name in ("qa_evidence.json", "qa_evidence_report.md"):
        (spec_dir / name).unlink(missing_ok=True)


def _write_unavailable_evidence(spec_dir: Path, cycle: int, reason: str) -> None:
    spec_dir.mkdir(parents=True, exist_ok=True)
    (spec_dir / "qa_evidence.json").write_text(
        json.dumps({"status": "unavailable", "reason": reason, "qa_cycle": cycle})
    )


def _write_evidence(  # noqa: PLR0913 - evidence fields are caller supplied
    project_dir: Path,
    spec_dir: Path,
    source_spec_dir: Path,
    *,
    status: str,
    model: str,
    provider: str,
    cycle: int,
    override: str | None = None,
    fallback_report: str | None = None,
) -> bool:
    """Only the QA controller writes evidence; never accept a worktree copy."""
    try:
        if fallback_report is not None and not (spec_dir / "qa_report.md").exists():
            (spec_dir / "qa_report.md").write_text(fallback_report, encoding="utf-8")
        report = (spec_dir / "qa_report.md").read_bytes()
        head = subprocess.check_output(
            ["git", "rev-parse", "HEAD"],  # noqa: S607 - git from PATH
            cwd=project_dir,
            text=True,
        ).strip()
        source_spec_dir.mkdir(parents=True, exist_ok=True)
        (source_spec_dir / "qa_evidence_report.md").write_bytes(report)
        (source_spec_dir / "qa_evidence.json").write_text(
            json.dumps(
                {
                    "status": status,
                    "reviewer": {
                        "model": model,
                        "provider": provider,
                        "served_model": None,
                    },
                    "reviewed_head": head,
                    "report_sha256": hashlib.sha256(report).hexdigest(),
                    "qa_cycle": cycle,
                    "override": override,
                    "at": datetime.now(UTC).isoformat(),
                }
            )
        )
        return True
    except (OSError, subprocess.CalledProcessError) as exc:
        debug_error("qa_loop", f"Could not record QA evidence: {exc}")
        _clear_evidence(source_spec_dir)
        return False


async def _gate_objection(spec_dir: Path, project_dir: Path) -> tuple[bool, str] | None:
    """``(fixable, reason)`` when the gates do not back an approval, else None.

    The reviewer writes its sign-off into the plan file itself, so the refusal
    in ``update_qa_status`` never saw it (#2618).
    """
    from agents.gate_runner import (  # noqa: PLC0415 - as in the coder
        gate_outcomes_include_a_failure,
        trailing_gate_evidence,
    )
    from agents.tools_pkg.tools.qa import gate_refusal_reason  # noqa: PLC0415

    reason = await gate_refusal_reason(spec_dir, project_dir)
    if reason is None:
        return None
    evidence = trailing_gate_evidence(spec_dir, project_dir)
    return gate_outcomes_include_a_failure(evidence), reason


def _reject_signoff(
    spec_dir: Path, reason: str, qa_iteration: int, *, fixable: bool
) -> None:
    """Replace the reviewer's approval by a rejection the fixer can act on."""
    title = "The final gates left no result"
    if fixable:  # a request without a defect would start the fixer on the next run
        failures = spec_dir / "GATE_FAILURES.md"
        detail = failures.read_text(encoding="utf-8") if failures.is_file() else ""
        (spec_dir / "QA_FIX_REQUEST.md").write_text(
            f"# QA Fix Request\n\nThe final gates failed.\n\n{reason}\n\n{detail}",
            encoding="utf-8",
        )
        # The title names the gates: the recurrence check compares titles.
        failed = re.findall(r"([\w.:/-]+): failed", reason)
        title = f"Final gates failed: {', '.join(failed)}"
    plan = load_implementation_plan(spec_dir) or {}
    plan["qa_signoff"] = {
        "status": "rejected",
        "timestamp": datetime.now(UTC).isoformat(),
        "qa_session": qa_iteration,
        "issues_found": [
            {
                "type": "critical",
                "title": title,
                "location": "GATE_FAILURES.md",
                "fix_required": reason,
            }
        ],
        **({"fix_request_file": "QA_FIX_REQUEST.md"} if fixable else {}),
    }
    if not save_implementation_plan(spec_dir, plan):
        raise OSError(f"could not record the rejection in {spec_dir}")


# =============================================================================
# PROVIDER FACTORY HELPERS
# =============================================================================


def _create_qa_reviewer_provider(  # noqa: PLR0913 - provider factory coordinates
    provider_name: str,
    project_dir: Path,
    spec_dir: Path,
    model: str,
    max_thinking_tokens: int | None,
    betas: list[str] | None = None,
) -> Any:
    """
    Instantiate the correct QA LLM provider for the reviewer role.

    Routes provider-specific kwargs based on the canonical provider name so
    callers don't need to know about each provider's constructor signature.

    Args:
        provider_name: Provider identifier (e.g., "claude", "antigravity",
            "codex", "ollama").  Aliases accepted by the factory (including
            the legacy "gemini") are also valid.
        project_dir: Project root directory (passed to Claude and CLI providers
            as the working directory).
        spec_dir: Spec directory (required by ClaudeProvider for config lookup).
        model: Resolved Claude model ID — used only when provider is "claude".
            Non-Claude providers use their own default model unless a separate
            qa_llm_model setting is configured (future work).
        max_thinking_tokens: Extended-thinking token budget for ClaudeProvider;
            ignored by alternative providers.

    Returns:
        A ``BaseLLMProvider`` instance ready to be used with ``async with``.
    """
    normalised = provider_name.strip().lower()

    if normalised in {"claude", "claude-sdk", "anthropic"}:
        return get_qa_llm_provider(
            provider_name,
            project_dir=project_dir,
            spec_dir=spec_dir,
            model=model,
            agent_type="qa_reviewer",
            max_thinking_tokens=max_thinking_tokens,
            betas=betas,
        )

    if normalised in {"codex", "codex-cli", "openai-codex"}:
        return get_qa_llm_provider(provider_name, model=model, working_dir=project_dir)

    if normalised in {
        "antigravity",
        "antigravity-cli",
        "gemini",
        "gemini-cli",
        "google",
    }:
        return get_qa_llm_provider(provider_name, model=model, working_dir=project_dir)

    # openai-compatible needs base_url + api_key from the saved llm_endpoint row.
    # get_provider_extra_kwargs returns {model, base_url, api_key} which we
    # spread into the constructor.
    if normalised in {
        "openai-compatible",
        "openai",
        "openai-api",
        "oai",
        "lm-studio",
        "lmstudio",
        "vllm",
        "openrouter",
        "together",
        "together-ai",
        "groq",
        "localai",
        "anyscale",
        "studio",
    }:
        extra = get_provider_extra_kwargs("openai-compatible", model)
        return get_qa_llm_provider(provider_name, context_dir=project_dir, **extra)

    # ollama / local / unknown — pass model through so the user's selection
    # is honoured (e.g., "llama3.2" after prefix stripping).
    return get_qa_llm_provider(provider_name, model=model, context_dir=project_dir)


# =============================================================================
# QA VALIDATION LOOP
# =============================================================================


async def run_qa_validation_loop(  # noqa: PLR0913 - #1969 source dir + #1983 gates
    project_dir: Path,
    spec_dir: Path,
    model: str,
    verbose: bool = False,
    source_spec_dir: Path | None = None,
    gates: RunGates | None = None,
) -> bool:
    """
    Run the full QA validation loop.

    This is the self-validating loop:
    1. QA Agent reviews
    2. If rejected → Fixer Agent fixes
    3. QA Agent re-reviews
    4. Loop until approved or max iterations

    Enhanced with:
    - Iteration tracking with detailed history
    - Recurring issue detection (3+ occurrences → human escalation)
    - No-test project handling

    Args:
        project_dir: Project root directory
        spec_dir: Spec directory
        model: Claude model to use
        verbose: Whether to show detailed output
        source_spec_dir: Canonical spec dir when spec_dir is a worktree copy;
            model/thinking come from it (#1969)
        gates: run-start gate snapshot (#1983); captured at loop start when
            None, which is the `--qa` process

    Returns:
        True if QA approved, False otherwise
    """
    gates = gates or RunGates.capture(spec_dir, source_spec_dir, model)
    debug_section("qa_loop", "QA Validation Loop")
    debug(
        "qa_loop",
        "Starting QA validation loop",
        project_dir=str(project_dir),
        spec_dir=str(spec_dir),
        model=model,
        max_iterations=MAX_QA_ITERATIONS,
    )

    print("\n" + "=" * 70)
    print("  QA VALIDATION LOOP")
    print("  Self-validating quality assurance")
    print("=" * 70)

    # Initialize task logger for the validation phase
    task_logger = get_task_logger(spec_dir)

    # Verify build is complete
    if not is_build_complete(spec_dir):
        debug_warning("qa_loop", "Build is not complete, cannot run QA")
        print("\n❌ Build is not complete. Cannot run QA validation.")
        completed, total = count_subtasks(spec_dir)
        debug("qa_loop", "Build progress", completed=completed, total=total)
        print(f"   Progress: {completed}/{total} subtasks completed")
        return False

    # Emit phase event at start of QA validation (before any early returns)
    emit_phase(ExecutionPhase.QA_REVIEW, "Starting QA validation")

    # Check if there's pending human feedback that needs to be processed
    fix_request_file = spec_dir / "QA_FIX_REQUEST.md"
    has_human_feedback = fix_request_file.exists()

    evidence_dir = _evidence_dir(spec_dir, source_spec_dir)

    # If there's human feedback, we need to run the fixer first before re-validating
    if has_human_feedback:
        debug(
            "qa_loop",
            "Human feedback detected - will run fixer first",
            fix_request_file=str(fix_request_file),
        )
        emit_phase(ExecutionPhase.QA_FIXING, "Processing human feedback")
        print("\n📝 Human feedback detected. Running QA Fixer first...")

        # Get model and thinking budget for fixer (uses qa_fixer phase config)
        qa_model = gates.model("qa_fixer")
        fixer_thinking_budget = gates.thinking_budget("qa_fixer")
        fixer_provider = infer_provider_from_model(qa_model)

        if fixer_provider == "claude":
            fix_client = create_client(
                project_dir,
                spec_dir,
                qa_model,
                agent_type="qa_fixer",
                max_thinking_tokens=fixer_thinking_budget,
            )
        else:
            fixer_kwargs = {
                "model": qa_model,
                "working_dir": project_dir,
                **get_provider_extra_kwargs(fixer_provider, qa_model),
            }
            fix_client = get_provider(
                fixer_provider,
                phase="qa_fixer",
                **fixer_kwargs,
            )

        record_identity(
            source_spec_dir
            if source_spec_dir and source_spec_dir != Path(os.devnull)
            else spec_dir,
            phase="qa_fixer",
            subtask_id=None,
            model=qa_model,
            provider=fixer_provider,
        )

        async with fix_client:
            fix_status, fix_response = await run_qa_fixer_session(
                fix_client,
                spec_dir,
                0,
                False,  # iteration 0 for human feedback
            )

        if fix_status == "error":
            debug_error("qa_loop", f"Fixer error: {fix_response[:200]}")
            print(f"\n❌ Fixer encountered error: {fix_response}")
            return False

        debug_success("qa_loop", "Human feedback fixes applied")
        print("\n✅ Fixes applied based on human feedback. Running QA validation...")

        # Remove the fix request file after processing
        try:
            fix_request_file.unlink()
            debug("qa_loop", "Removed processed QA_FIX_REQUEST.md")
        except OSError:
            pass  # Ignore if file removal fails

    # Check for no-test projects
    if is_no_test_project(spec_dir, project_dir):
        print("\n⚠️  No test framework detected in project.")
        print("Creating manual test plan...")
        manual_plan = create_manual_test_plan(spec_dir, spec_dir.name)
        print(f"📝 Manual test plan created: {manual_plan}")
        print("\nNote: Automated testing will be limited for this project.")

    # Start validation phase in task logger
    if task_logger:
        task_logger.start_phase(LogPhase.VALIDATION, "Starting QA validation...")

    qa_iteration = get_qa_iteration_count(spec_dir)
    consecutive_errors = 0
    last_error_context = None  # Track error for self-correction feedback

    # Provider failover (#611 c): when a provider stalls (MAX_CONSECUTIVE_ERRORS
    # without progress) we rotate to the next provider in the chain instead of
    # escalating, bounded by an overall deadline. `qa_provider_override` forces
    # the chosen provider for subsequent iterations; `failover_used` tracks the
    # providers already burned.
    qa_provider_override: str | None = None
    failover_used: set[str] = set()
    failover_deadline = DeadlineBudget()

    while qa_iteration < MAX_QA_ITERATIONS:
        qa_iteration += 1
        iteration_start = time_module.time()
        _clear_evidence(evidence_dir)
        plan = load_implementation_plan(spec_dir) or {}
        plan.pop("qa_signoff", None)
        if not save_implementation_plan(spec_dir, plan):
            return False

        # #474: the anti-loop guardrail halted this run (no progress). Escalate
        # instead of spinning the QA fix/review cycle. No-op unless the guardrail
        # is enabled and tripped.
        try:
            from agents.act_loop_hooks import read_halt_reason

            _guardrail_halt = read_halt_reason(spec_dir)
        except Exception:  # noqa: BLE001
            _guardrail_halt = None
        if _guardrail_halt:
            print(f"[guardrail #474] QA loop halted (no progress): {_guardrail_halt}")
            return False

        debug_section("qa_loop", f"QA Iteration {qa_iteration}")
        debug(
            "qa_loop",
            f"Starting iteration {qa_iteration}/{MAX_QA_ITERATIONS}",
            iteration=qa_iteration,
            max_iterations=MAX_QA_ITERATIONS,
        )

        print(f"\n--- QA Iteration {qa_iteration}/{MAX_QA_ITERATIONS} ---")
        emit_phase(
            ExecutionPhase.QA_REVIEW, f"Running QA review iteration {qa_iteration}"
        )

        # Run QA reviewer with phase-specific model and thinking budget
        try:

            def configured(
                candidate: str, provider: str | None = qa_provider_override
            ) -> bool:
                return is_configured(candidate) and (
                    not provider or infer_provider_from_model(candidate) == provider
                )

            pick = pick_reviewer(
                gates,
                read_identities(evidence_dir),
                configured=configured,
            )
        except IndependentReviewUnavailable as exc:
            _write_unavailable_evidence(evidence_dir, qa_iteration, str(exc))
            debug_error("qa_loop", f"[QA independence] {exc}")
            return False
        qa_model = pick.model
        qa_thinking_budget = gates.thinking_budget("qa")
        qa_provider_name = pick.provider
        if qa_provider_override:
            failover_used.add(qa_provider_override)
        # Strip provider prefix if present (e.g., "ollama:llama3.2" → "llama3.2")
        actual_qa_model = (
            qa_model.split(":", 1)[1]
            if ":" in qa_model and qa_provider_name == "ollama"
            else qa_model
        )
        debug(
            "qa_loop",
            "Creating provider for QA reviewer session...",
            provider=qa_provider_name,
            model=actual_qa_model,
            thinking_budget=qa_thinking_budget,
        )
        reviewer_provider = _create_qa_reviewer_provider(
            qa_provider_name,
            project_dir,
            spec_dir,
            actual_qa_model,
            qa_thinking_budget,
            betas=get_model_betas(qa_model),
        )

        # Open a new, monotonically-numbered review cycle for THIS iteration.
        # A fresh cycle id means engagement proof / resolutions from any prior
        # iteration can never be mistaken for this request (see review_cycle).
        review_cycle = request_review(spec_dir)
        debug(
            "qa_loop",
            "Opened review cycle",
            cycle_id=review_cycle.cycle_id,
            state=review_cycle.state.value,
        )

        verdict_writer = {
            "model": qa_model,
            "provider": qa_provider_name,
            "override": pick.override,
        }
        async with reviewer_provider:
            debug("qa_loop", "Running QA reviewer agent session...")
            try:
                status, response = await run_qa_agent_session(
                    reviewer_provider,
                    project_dir,  # Pass project_dir for capability-based tool injection
                    spec_dir,
                    qa_iteration,
                    MAX_QA_ITERATIONS,
                    verbose,
                    previous_error=last_error_context,
                    identities=read_identities(evidence_dir),
                    verdict_writer=verdict_writer,
                )
            except IndependentReviewUnavailable as exc:
                _write_unavailable_evidence(evidence_dir, qa_iteration, str(exc))
                debug_error("qa_loop", f"[QA independence] {exc}")
                return False
        # Before any verdict: a reviewer or an earlier fixer session may have
        # written .git/config; COMPLETE must never follow a tamper (#1746).
        try:
            check_git_metadata(project_dir)
        except RuntimeError as exc:
            _fail_on_git_metadata(exc, StatusManager(project_dir))
            raise

        iteration_duration = time_module.time() - iteration_start
        fresh_signoff = get_qa_signoff_status(spec_dir)
        if status in ("approved", "rejected") and (
            not fresh_signoff or fresh_signoff.get("status") != status
        ):
            status, response = "error", "QA reviewer did not write a fresh signoff"
        objection = (
            await _gate_objection(spec_dir, project_dir)
            if status == "approved"
            else None
        )
        if objection:
            _reject_signoff(spec_dir, objection[1], qa_iteration, fixable=objection[0])
            status = "rejected"
            print_status(f"Approval not accepted: {objection[1]}", "error")
        if status in ("approved", "rejected") and not _write_evidence(
            project_dir,
            spec_dir,
            evidence_dir,
            status=status,
            model=qa_model,
            provider=qa_provider_name,
            cycle=qa_iteration,
            override=verdict_writer["override"],
            fallback_report=response,
        ):
            status, response = "error", "QA evidence could not be recorded"
        debug(
            "qa_loop",
            "QA reviewer session completed",
            status=status,
            duration_seconds=f"{iteration_duration:.1f}",
            response_length=len(response),
        )

        # Engagement proof: a reviewer that returned a real verdict
        # (approved/rejected) or produced any output has provably STARTED this
        # cycle. A bare request with no session output records NO proof and so
        # stays detectable as untouched. Guard the write so review-cycle
        # bookkeeping never breaks the QA loop itself.
        if status in ("approved", "rejected") or response:
            try:
                record_started(
                    spec_dir,
                    cycle_id=review_cycle.cycle_id,
                    marker="reviewer_verdict"
                    if status in ("approved", "rejected")
                    else "reviewer_output",
                    detail={"status": status, "qa_iteration": qa_iteration},
                )
            except Exception as exc:  # pragma: no cover - defensive
                debug_warning(
                    "qa_loop",
                    f"Failed to record review engagement proof: {exc}",
                )

        if status == "approved":
            emit_phase(ExecutionPhase.COMPLETE, "QA validation passed")
            # Reset error tracking on success
            consecutive_errors = 0
            last_error_context = None

            # Resolve this review cycle exactly once (approved). resolve_review
            # rejects an un-started or already-terminal cycle, so this can only
            # succeed when the reviewer provably engaged.
            try:
                resolve_review(spec_dir, cycle_id=review_cycle.cycle_id, approved=True)
            except Exception as exc:  # pragma: no cover - defensive
                debug_warning(
                    "qa_loop", f"Review-cycle resolve (approved) skipped: {exc}"
                )

            # Record successful iteration
            debug_success(
                "qa_loop",
                "QA APPROVED",
                iteration=qa_iteration,
                duration=f"{iteration_duration:.1f}s",
            )
            record_iteration(spec_dir, qa_iteration, "approved", [], iteration_duration)

            print("\n" + "=" * 70)
            print("  ✅ QA APPROVED")
            print("=" * 70)
            print("\nAll acceptance criteria verified.")
            print("The implementation is production-ready.")
            print("\nNext steps:")
            print("  1. Review the aifactory/* branch")
            print("  2. Create a PR and merge to main")

            # End validation phase successfully
            if task_logger:
                task_logger.end_phase(
                    LogPhase.VALIDATION,
                    success=True,
                    message="QA validation passed - all criteria met",
                )

            return True

        elif status == "rejected":
            # Reset error tracking on valid response (rejected is a valid response)
            consecutive_errors = 0
            last_error_context = None

            # Resolve this review cycle exactly once (changes_requested).
            try:
                resolve_review(spec_dir, cycle_id=review_cycle.cycle_id, approved=False)
            except Exception as exc:  # pragma: no cover - defensive
                debug_warning(
                    "qa_loop",
                    f"Review-cycle resolve (changes_requested) skipped: {exc}",
                )

            debug_warning(
                "qa_loop",
                "QA REJECTED",
                iteration=qa_iteration,
                duration=f"{iteration_duration:.1f}s",
            )
            print(f"\n❌ QA found issues. Iteration {qa_iteration}/{MAX_QA_ITERATIONS}")

            # Get issues from QA report
            qa_status = get_qa_signoff_status(spec_dir)
            current_issues = qa_status.get("issues_found", []) if qa_status else []
            debug(
                "qa_loop",
                "Issues found by QA",
                issue_count=len(current_issues),
                issues=current_issues[:3] if current_issues else [],  # Show first 3
            )

            # Record rejected iteration
            record_iteration(
                spec_dir, qa_iteration, "rejected", current_issues, iteration_duration
            )

            if objection and not objection[0]:
                # No gate result at all: a code fix cannot supply it.
                await escalate_to_human(spec_dir, current_issues, qa_iteration)
                if task_logger:
                    task_logger.end_phase(
                        LogPhase.VALIDATION,
                        success=False,
                        message="QA escalated to human: no gate result",
                    )
                return False

            # Check for recurring issues
            history = get_iteration_history(spec_dir)
            has_recurring, recurring_issues = has_recurring_issues(
                current_issues, history
            )

            if has_recurring:
                from .report import RECURRING_ISSUE_THRESHOLD

                debug_error(
                    "qa_loop",
                    "Recurring issues detected - escalating to human",
                    recurring_count=len(recurring_issues),
                    threshold=RECURRING_ISSUE_THRESHOLD,
                )
                print(
                    f"\n⚠️  Recurring issues detected ({len(recurring_issues)} issue(s) appeared {RECURRING_ISSUE_THRESHOLD}+ times)"
                )
                print("Escalating to human review due to recurring issues...")

                # Create escalation file
                await escalate_to_human(spec_dir, recurring_issues, qa_iteration)

                # End validation phase
                if task_logger:
                    task_logger.end_phase(
                        LogPhase.VALIDATION,
                        success=False,
                        message=f"QA escalated to human after {qa_iteration} iterations due to recurring issues",
                    )

                return False

            if qa_iteration >= MAX_QA_ITERATIONS:
                print("\n⚠️  Maximum QA iterations reached.")
                print("Escalating to human review.")
                break

            # Run fixer with phase-specific model and thinking budget
            fixer_model = gates.model("qa_fixer")
            fixer_thinking_budget = gates.thinking_budget("qa_fixer")
            fixer_provider_name = infer_provider_from_model(fixer_model)
            debug(
                "qa_loop",
                "Starting QA fixer session...",
                model=fixer_model,
                provider=fixer_provider_name,
                thinking_budget=fixer_thinking_budget,
            )
            emit_phase(ExecutionPhase.QA_FIXING, "Fixing QA issues")
            print("\nRunning QA Fixer Agent...")

            if fixer_provider_name == "claude":
                fix_client = create_client(
                    project_dir,
                    spec_dir,
                    fixer_model,
                    agent_type="qa_fixer",
                    max_thinking_tokens=fixer_thinking_budget,
                )
            else:
                fixer_kwargs = {
                    "model": fixer_model,
                    "working_dir": project_dir,
                    **get_provider_extra_kwargs(fixer_provider_name, fixer_model),
                }
                fix_client = get_provider(
                    fixer_provider_name,
                    phase="qa_fixer",
                    **fixer_kwargs,
                )

            record_identity(
                source_spec_dir
                if source_spec_dir and source_spec_dir != Path(os.devnull)
                else spec_dir,
                phase="qa_fixer",
                subtask_id=None,
                model=fixer_model,
                provider=fixer_provider_name,
            )

            async with fix_client:
                fix_status, fix_response = await run_qa_fixer_session(
                    fix_client, spec_dir, qa_iteration, verbose
                )

            debug(
                "qa_loop",
                "QA fixer session completed",
                fix_status=fix_status,
                response_length=len(fix_response),
            )

            if fix_status == "error":
                debug_error("qa_loop", f"Fixer error: {fix_response[:200]}")
                print(f"\n❌ Fixer encountered error: {fix_response}")
                record_iteration(
                    spec_dir,
                    qa_iteration,
                    "error",
                    [{"title": "Fixer error", "description": fix_response}],
                )
                break

            debug_success("qa_loop", "Fixes applied, re-running QA validation")
            print("\n✅ Fixes applied. Re-running QA validation...")

        elif status == "error":
            consecutive_errors += 1
            debug_error(
                "qa_loop",
                f"QA session error: {response[:200]}",
                consecutive_errors=consecutive_errors,
                max_consecutive=MAX_CONSECUTIVE_ERRORS,
            )
            print(f"\n❌ QA error: {response}")
            print(
                f"   Consecutive errors: {consecutive_errors}/{MAX_CONSECUTIVE_ERRORS}"
            )
            record_iteration(
                spec_dir,
                qa_iteration,
                "error",
                [{"title": "QA error", "description": response}],
            )

            # Build error context for self-correction in next iteration
            last_error_context = {
                "error_type": "missing_implementation_plan_update",
                "error_message": response,
                "consecutive_errors": consecutive_errors,
                "expected_action": "You MUST update implementation_plan.json with a qa_signoff object containing 'status': 'approved' or 'status': 'rejected'",
                "file_path": str(spec_dir / "implementation_plan.json"),
            }

            # Check if we've hit max consecutive errors
            if consecutive_errors >= MAX_CONSECUTIVE_ERRORS:
                # Provider failover (#611 c): before escalating, try the next
                # provider in the chain — but only for failover-worthy errors
                # (not auth/model/quota faults a different provider can't fix)
                # and only while the overall deadline holds.
                current_provider = qa_provider_name
                failover_used.add(current_provider)
                candidate = next_provider(current_provider, failover_used, gated=True)
                if (
                    should_failover(response)
                    and not failover_deadline.expired()
                    and candidate is not None
                ):
                    print(
                        f"\n🔁 QA provider '{current_provider}' stalled "
                        f"({consecutive_errors} errors). Failing over to "
                        f"'{candidate}' (deadline {failover_deadline.remaining():.0f}s left)."
                    )
                    debug_warning(
                        "qa_loop",
                        "Provider failover",
                        from_provider=current_provider,
                        to_provider=candidate,
                        deadline_remaining=f"{failover_deadline.remaining():.0f}s",
                    )
                    qa_provider_override = candidate
                    consecutive_errors = 0
                    last_error_context = None
                    continue

                debug_error(
                    "qa_loop",
                    f"Max consecutive errors ({MAX_CONSECUTIVE_ERRORS}) reached - escalating to human",
                )
                print(
                    f"\n⚠️  {MAX_CONSECUTIVE_ERRORS} consecutive errors without progress."
                )
                print(
                    "The QA agent is unable to properly update implementation_plan.json."
                )
                print("Escalating to human review.")

                # End validation phase as failed
                if task_logger:
                    task_logger.end_phase(
                        LogPhase.VALIDATION,
                        success=False,
                        message=f"QA agent failed {MAX_CONSECUTIVE_ERRORS} consecutive times - unable to update implementation_plan.json",
                    )
                return False

            print("Retrying with error feedback...")

    # Max iterations reached without approval
    emit_phase(ExecutionPhase.FAILED, "QA validation incomplete")
    debug_error(
        "qa_loop",
        "QA VALIDATION INCOMPLETE - max iterations reached",
        iterations=qa_iteration,
        max_iterations=MAX_QA_ITERATIONS,
    )
    print("\n" + "=" * 70)
    print("  ⚠️  QA VALIDATION INCOMPLETE")
    print("=" * 70)
    print(f"\nReached maximum iterations ({MAX_QA_ITERATIONS}) without approval.")
    print("\nRemaining issues require human review:")

    # Show iteration summary
    history = get_iteration_history(spec_dir)
    summary = get_recurring_issue_summary(history)
    debug(
        "qa_loop",
        "QA loop final summary",
        total_iterations=len(history),
        total_issues=summary.get("total_issues", 0),
        unique_issues=summary.get("unique_issues", 0),
    )
    if summary["total_issues"] > 0:
        print("\n📊 Iteration Summary:")
        print(f"   Total iterations: {len(history)}")
        print(f"   Total issues found: {summary['total_issues']}")
        print(f"   Unique issues: {summary['unique_issues']}")
        if summary.get("most_common"):
            print("   Most common issues:")
            for issue in summary["most_common"][:3]:
                print(f"     - {issue['title']} ({issue['occurrences']} occurrences)")

    # End validation phase as failed
    if task_logger:
        task_logger.end_phase(
            LogPhase.VALIDATION,
            success=False,
            message=f"QA validation incomplete after {qa_iteration} iterations",
        )

    # Show the fix request file if it exists
    fix_request_file = spec_dir / "QA_FIX_REQUEST.md"
    if fix_request_file.exists():
        print(f"\nSee: {fix_request_file}")

    qa_report_file = spec_dir / "qa_report.md"
    if qa_report_file.exists():
        print(f"See: {qa_report_file}")

    print("\nManual intervention required.")
    return False
