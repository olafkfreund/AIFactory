"""
PR Review Engine
================

Core logic for multi-pass PR code review.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

try:
    from ..context_gatherer import PRContext
    from ..models import (
        AICommentTriage,
        GitHubRunnerConfig,
        PRReviewFinding,
        StructuralIssue,
    )
except (ImportError, ValueError, SystemError):
    from context_gatherer import PRContext
    from models import (
        AICommentTriage,
        GitHubRunnerConfig,
        PRReviewFinding,
        StructuralIssue,
    )


# Define a local ProgressCallback to avoid circular import
@dataclass
class ProgressCallback:
    """Callback for progress updates - local definition to avoid circular import."""

    phase: str
    progress: int
    message: str
    pr_number: int | None = None
    extra: dict[str, Any] | None = None


class PRReviewEngine:
    """Runs the PR review through the parallel orchestrator."""

    def __init__(
        self,
        project_dir: Path,
        github_dir: Path,
        config: GitHubRunnerConfig,
        progress_callback=None,
    ):
        self.project_dir = Path(project_dir)
        self.github_dir = Path(github_dir)
        self.config = config
        self.progress_callback = progress_callback

    def _report_progress(self, phase: str, progress: int, message: str, **kwargs):
        """Report progress if callback is set."""
        if self.progress_callback:
            # ProgressCallback is imported at module level
            self.progress_callback(
                ProgressCallback(
                    phase=phase, progress=progress, message=message, **kwargs
                )
            )

    async def run_multi_pass_review(
        self, context: PRContext
    ) -> tuple[
        list[PRReviewFinding], list[StructuralIssue], list[AICommentTriage], dict
    ]:
        """
        Run the PR review with the parallel orchestrator (SDK subagents). The
        name and the four-part return are kept for `GitHubOrchestrator`.

        Returns:
            Tuple of (findings, structural_issues, ai_triages, quick_scan_summary)
        """
        print(
            "[AI] Using parallel orchestrator PR review (SDK subagents)...",
            flush=True,
        )
        self._report_progress(
            "orchestrating",
            10,
            "Starting parallel orchestrator review...",
            pr_number=context.pr_number,
        )

        from .parallel_orchestrator_reviewer import ParallelOrchestratorReviewer

        orchestrator = ParallelOrchestratorReviewer(
            project_dir=self.project_dir,
            github_dir=self.github_dir,
            config=self.config,
            progress_callback=self.progress_callback,
        )

        result = await orchestrator.review(context)

        print(
            f"[PR Review Engine] Parallel orchestrator returned {len(result.findings)} findings",
            flush=True,
        )

        quick_scan_summary = {
            "verdict": result.verdict.value if result.verdict else "unknown",
            "findings_count": len(result.findings),
            "strategy": "parallel_orchestrator",
        }

        return (result.findings, [], [], quick_scan_summary)
