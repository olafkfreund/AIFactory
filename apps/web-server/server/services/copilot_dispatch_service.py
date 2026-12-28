"""Copilot cloud-agent dispatch service.

Assigns a GitHub issue to ``copilot-swe-agent[bot]`` and polls for the
resulting PR.  Opt-in via ``AIFACTORY_COPILOT_DISPATCH_ENABLED=true``.

Lifecycle:
    1. ``dispatch()``  — PATCH issue assignees → ``copilot_running``
    2. ``find_copilot_pr()`` — background poller (every 60 s, up to 59 min)
       → ``copilot_pr_opened`` on match, ``failed`` on timeout

Integrates with ``delegation_tracker.COPILOT_PR_AUTHORS`` so the existing
auto-fix scan also picks up PRs opened via this service.

If dispatch is disabled or the gh CLI call fails, the caller should fall
back to the normal AIFactory coder pipeline and log a warning.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from factory_common.logsafe import sanitize_log

from server.services.tfactory_route import SpecRoutingError
from server.utils.subprocess_env import child_env, github_env

logger = logging.getLogger(__name__)

# GitHub's hard limit on a Copilot cloud-agent session is 59 minutes.
# Polling beyond that is pointless.
_POLL_INTERVAL_SECONDS = 60
_MAX_POLL_MINUTES = 59

# The exact login string used by the Copilot cloud agent.  Note: GitHub's
# REST API returns `user.login == "copilot-swe-agent"` (no [bot] suffix) with
# `user.type == "Bot"`.  The [bot] suffix only appears in the display name.
AGENT_HANDLE = "copilot-swe-agent[bot]"
DISPATCH_LABEL = "copilot:delegate"


def copilot_refusal(spec_dir: Path) -> str | None:
    """Why no local build may start while Copilot may still be working (#2533).

    Nothing reports that a session ended, so it counts as working for GitHub's
    session limit, with or without a pull request.
    """
    try:
        meta = json.loads((spec_dir / "task_metadata.json").read_text())
        sent = datetime.fromisoformat(meta["copilot_dispatch"]["dispatched_at"])
        until = sent + timedelta(minutes=_MAX_POLL_MINUTES)
        if datetime.now(UTC) >= until:
            return None
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return (
        "This task was handed to Copilot (or GitLab Duo), which may still be working "
        "on it; "
        f"nothing was changed. Try again after {until.astimezone(UTC):%H:%M} UTC."
    )


def refuse_while_copilot_works(spec_dir: Path) -> None:
    """Raise ``copilot_refusal`` as the 409 that every start path passes on."""
    if problem := copilot_refusal(spec_dir):
        raise SpecRoutingError(problem)


def record_hand_over(spec_dir: Path, at: str) -> None:
    """Record a delegation (#2545) where ``copilot_refusal`` reads a dispatch."""
    path = spec_dir / "task_metadata.json"
    try:
        if not path.exists():  # the flags may be in requirements.json only
            path.write_text("{}")
    except OSError as exc:  # the agent is assigned already; the caller must go on
        logger.warning(
            "Hand-over not recorded in %s: %s", sanitize_log(path), sanitize_log(exc)
        )
        return
    _update_task_metadata(path, {"dispatched_at": at})


def is_dispatch_enabled() -> bool:
    """Return True when Copilot dispatch is opted in via env var."""
    return os.environ.get("AIFACTORY_COPILOT_DISPATCH_ENABLED", "").lower() in (
        "1",
        "true",
        "yes",
    )


class AssignmentIgnoredError(RuntimeError):
    """GitHub accepted the call and assigned nobody (#2557)."""


class CopilotDispatchService:
    """Service to delegate tasks to the GitHub Copilot cloud agent."""

    def dispatch(self, repo_full_name: str, issue_number: int) -> dict:
        """Assign issue to the Copilot cloud agent via gh CLI.

        Returns a metadata dict to be stored under ``copilot_dispatch`` in
        ``task_metadata.json``.  Raises ``RuntimeError`` on gh CLI failure so
        the caller can fall back to the local pipeline.
        """
        with github_env(child_env()) as env:
            result = subprocess.run(
                [
                    "gh",
                    "api",
                    "--method",
                    "PATCH",
                    f"/repos/{repo_full_name}/issues/{issue_number}",
                    "-f",
                    f"assignees[]={AGENT_HANDLE}",
                    "--jq",
                    ".assignees[].login",
                ],
                capture_output=True,
                text=True,
                timeout=30,
                env=env,
            )
        if result.returncode != 0:
            raise RuntimeError(
                f"[copilot-dispatch] gh api PATCH failed: {result.stderr.strip()}"
            )
        logins = {line.removesuffix("[bot]").lower() for line in result.stdout.split()}
        if not logins & {"copilot", "copilot-swe-agent"}:
            raise AssignmentIgnoredError(
                "GitHub accepted the call but did not assign Copilot. Check that the "
                "Copilot cloud agent is switched on for this repository."
            )
        dispatched_at = datetime.now(UTC).isoformat()
        logger.info(
            "[copilot-dispatch] assigned issue #%d in %s to %s",
            issue_number,
            repo_full_name,
            AGENT_HANDLE,
        )
        return {
            "enabled": True,
            "dispatched_at": dispatched_at,
            "issue_number": issue_number,
            "pr_number": None,
            "pr_url": None,
            "agent_handle": AGENT_HANDLE,
            "reviewed": False,
        }

    def find_copilot_pr(self, repo_full_name: str, issue_number: int) -> int | None:
        """Return the PR number opened by the Copilot agent for this issue, or None.

        Uses a jq filter against the GitHub REST API.  The filter matches PRs
        where ``user.type == "Bot"`` and the login starts with
        ``"copilot-swe-agent"`` (the actual REST API value; see module note)
        and the body contains the issue reference.
        """
        jq_filter = (
            f'[.[] | select(.user.type == "Bot" and '
            f'(.user.login | startswith("copilot-swe-agent")) and '
            f'(.body // "" | contains("#{issue_number}")))] '
            f"| first | .number"
        )
        with github_env(child_env()) as env:
            result = subprocess.run(
                [
                    "gh",
                    "api",
                    f"/repos/{repo_full_name}/pulls",
                    "--jq",
                    jq_filter,
                ],
                capture_output=True,
                text=True,
                timeout=30,
                env=env,
            )
        if result.returncode != 0:
            logger.warning(
                "[copilot-dispatch] find_copilot_pr failed repo=%s issue=%d err=%s",
                repo_full_name,
                issue_number,
                result.stderr.strip(),
            )
            return None
        raw = result.stdout.strip()
        if raw and raw != "null":
            try:
                return int(raw)
            except ValueError:
                pass
        return None

    def get_pr_url(self, repo_full_name: str, pr_number: int) -> str | None:
        """Fetch the HTML URL for a PR number."""
        with github_env(child_env()) as env:
            result = subprocess.run(
                [
                    "gh",
                    "api",
                    f"/repos/{repo_full_name}/pulls/{pr_number}",
                    "--jq",
                    ".html_url",
                ],
                capture_output=True,
                text=True,
                timeout=30,
                env=env,
            )
        raw = result.stdout.strip()
        return raw if raw and raw != "null" else None


async def watch_for_copilot_pr(
    task_id: str,
    repo_full_name: str,
    issue_number: int,
    task_metadata_path: Path,
    on_pr_opened: Callable[[int, str | None], None] | None = None,
    on_timeout: Callable[[], None] | None = None,
) -> None:
    """Background coroutine: poll for the Copilot PR until found or timeout.

    Runs for at most ``_MAX_POLL_MINUTES`` minutes, polling every
    ``_POLL_INTERVAL_SECONDS`` seconds.  Calls ``on_pr_opened(pr_number, pr_url)``
    when the PR appears, or ``on_timeout()`` after the deadline passes.

    This is designed to be launched with ``asyncio.create_task()`` and does
    not raise — all errors are logged.
    """
    service = CopilotDispatchService()
    deadline_polls = (_MAX_POLL_MINUTES * 60) // _POLL_INTERVAL_SECONDS

    for _ in range(deadline_polls):
        await asyncio.sleep(_POLL_INTERVAL_SECONDS)
        try:
            pr_number = await asyncio.to_thread(
                service.find_copilot_pr, repo_full_name, issue_number
            )
        except Exception as exc:
            logger.warning(
                "[copilot-dispatch] watch error task=%s: %s",
                sanitize_log(task_id),
                sanitize_log(exc),
            )
            continue

        if pr_number is not None:
            pr_url = None
            try:
                pr_url = await asyncio.to_thread(
                    service.get_pr_url, repo_full_name, pr_number
                )
            except Exception as exc:
                logger.warning(
                    "[copilot-dispatch] could not fetch PR url for task=%s pr=%s: %s",
                    sanitize_log(task_id),
                    sanitize_log(pr_number),
                    sanitize_log(exc),
                )

            logger.info(
                "[copilot-dispatch] PR #%s found for task %s issue #%s",
                sanitize_log(pr_number),
                sanitize_log(task_id),
                sanitize_log(issue_number),
            )
            _update_task_metadata(
                task_metadata_path,
                {"pr_number": pr_number, "pr_url": pr_url},
            )
            if on_pr_opened is not None:
                try:
                    on_pr_opened(pr_number, pr_url)
                except Exception as exc:
                    logger.warning(
                        "[copilot-dispatch] on_pr_opened callback error: %s", exc
                    )
            return

    # Deadline reached — no PR found.
    logger.warning(
        "[copilot-dispatch] no Copilot PR after %s minutes for task=%s issue=#%s — marking failed",
        sanitize_log(_MAX_POLL_MINUTES),
        sanitize_log(task_id),
        sanitize_log(issue_number),
    )
    if on_timeout is not None:
        try:
            on_timeout()
        except Exception as exc:
            logger.warning("[copilot-dispatch] on_timeout callback error: %s", exc)


def _update_task_metadata(path: Path, updates: dict) -> None:
    """Merge ``updates`` into the ``copilot_dispatch`` block of ``task_metadata.json``."""
    if not path.exists():
        return
    try:
        import json

        meta = json.loads(path.read_text())
        dispatch = meta.get("copilot_dispatch")
        if not isinstance(dispatch, dict):
            dispatch = meta["copilot_dispatch"] = {}
        dispatch.update(updates)
        path.write_text(json.dumps(meta, indent=2))
    except Exception as exc:
        logger.warning(
            "[copilot-dispatch] metadata update failed path=%s err=%s",
            sanitize_log(path),
            sanitize_log(exc),
        )
