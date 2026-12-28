"""
GitHub integration routes.

Handles GitHub OAuth, repository management, issues, PRs, and releases.
"""

import asyncio
import contextlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
from functools import partial
from pathlib import Path as FilePath
from typing import Annotated, Any

from factory_common.logsafe import sanitize_log
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from server.background import spawn
from server.database.engine import get_db
from server.error_ref import client_error
from server.project_registry import load_projects
from server.routes.project_authz import (
    accessible_project_ids,
    authorize_host_path,
    guarded_by,
    project_guard,
    project_guard_for,
    require_deployment_admin,
    require_project_access,
    resolve_owner_org_id,
)
from server.services import github_app, project_settings_store
from server.services.build_backend import task_repo_dir
from server.services.gh import run_gh_command  # re-exported: see services/gh.py
from server.services.git_base_url import safe_git_base_url  # #1360
from server.services.http_verdict import honest_status
from server.services.issue_specs import issue_specs, specs_of
from server.services.originator import issue_originator
from server.services.question_guards import require_unpaused
from server.services.task_branch import current_branch, recorded_branch
from server.specpath import browse_roots, within_roots
from server.utils.subprocess_env import child_env, github_token

from .project_github import project_github_token

# Backend seams (providers) resolve from apps/backend; mirrors from_issue.py's shim.
_BACKEND_DIR = FilePath(__file__).resolve().parents[3] / "backend"
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from runners.github.providers.protocol import as_issue_int  # noqa: E402

logger = logging.getLogger(__name__)


router = APIRouter(dependencies=[Depends(project_github_token)])


async def _authorize_github_project_id(
    request: Request, project_id: str | None, role: str
) -> None:
    if project_id:
        async with contextlib.asynccontextmanager(get_db)() as db:
            await require_project_access(role)._authorize(project_id, request, db)


async def _authorize_github_path(request: Request, path: str, role: str) -> None:
    target = within_roots(path, browse_roots(), "browsable directories")
    async with contextlib.asynccontextmanager(get_db)() as db:
        await authorize_host_path(request, db, target, role)


async def _authorize_github_destination(request: Request, repo: str) -> None:
    if not _valid_github_repo(repo):
        raise HTTPException(status_code=400, detail="Invalid repository")
    for pid, project in load_projects().items():
        if await asyncio.to_thread(_bound_github_repo, project) == repo.casefold():
            await _authorize_github_project_id(request, pid, "member")


def _valid_github_repo(value: str) -> bool:
    return value.count("/") == 1 and all(
        re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", part) for part in value.split("/")
    )


def _github_repo_identity(value: str) -> str:
    """Canonical GitHub owner/repo, or empty for another host or invalid input."""
    repo = value.strip().removesuffix("/")
    for prefix in (
        "https://github.com/",
        "git@github.com:",
        "ssh://git@github.com/",
        "github:",
    ):
        if repo.lower().startswith(prefix):
            repo = repo[len(prefix) :]
            break
    if repo.lower().endswith(".git"):
        repo = repo[:-4]
    if not _valid_github_repo(repo):
        return ""
    return repo.casefold()


def _bound_github_repo(project: dict) -> str:
    """Repository configured for a project, without gh's ambient repo fallback."""
    settings = project.get("settings") or {}
    if str(settings.get("gitProvider", "github")).lower() != "github":
        return ""
    for value in (
        settings.get("gitRepo"),
        settings.get("githubRepo"),
        project.get("gitUrl"),
    ):
        if value and (repo := _github_repo_identity(str(value))):
            return repo
    path = project.get("path")
    if not path:
        return ""
    try:
        origin = subprocess.run(  # noqa: S603 - fixed git config read
            ["git", "-C", str(path), "config", "--get", "remote.origin.url"],  # noqa: S607
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
            env=child_env(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return _github_repo_identity(origin.stdout) if origin.returncode == 0 else ""


@project_guard
async def _github_auto_detect_admin(
    request: Request, db: Annotated[AsyncSession, Depends(get_db)]
) -> None:
    # The answer is the host's own login, and with projectId its token is stored.
    await require_deployment_admin(request, db)
    project_id = request.query_params.get("projectId")
    if project_id:
        await _authorize_github_project_id(request, project_id, "admin")


@project_guard
async def _github_persist_token_admin(request: Request) -> None:
    with contextlib.suppress(ValueError, UnicodeDecodeError):
        body = await request.json()
        if isinstance(body, dict) and isinstance(body.get("projectId"), str):
            await _authorize_github_project_id(request, body["projectId"], "admin")


@project_guard_for("path")
async def _github_detect_repo_viewer(request: Request, path: str = Query(...)) -> None:
    await _authorize_github_path(request, path, "viewer")


@project_guard
async def _github_remote_admin(request: Request) -> None:
    with contextlib.suppress(ValueError, UnicodeDecodeError):
        body = await request.json()
        if isinstance(body, dict) and isinstance(body.get("projectPath"), str):
            await _authorize_github_path(request, body["projectPath"], "member")


@project_guard_for("project_path")
async def _github_fork_info_viewer(
    request: Request, project_path: str = Query(...)
) -> None:
    await _authorize_github_path(request, project_path, "viewer")


# ============================================
# Request/Response Models
# ============================================


class CreateRepoRequest(BaseModel):
    projectPath: str | None = None  # noqa: N815 - existing callers omit this
    repoName: str
    description: str | None = None
    private: bool = False
    orgName: str | None = None


class AddRemoteRequest(BaseModel):
    projectPath: str
    repoFullName: str


class InvestigateRequest(BaseModel):
    # Comment IDs round-trip as opaque values — they're only used for `in`
    # filtering at the backend. Accept either int (GitLab numeric IDs, GitHub
    # REST API legacy) or str (GitHub GraphQL node IDs like 'IC_kwDOLB...').
    selectedCommentIds: list[int | str] | None = None


class ImportIssuesRequest(BaseModel):
    issueNumbers: list[int]


class PRReviewRequest(BaseModel):
    followup: bool = False


class PostPRReviewRequest(BaseModel):
    selectedFindingIds: list[str] | None = None


class PersistTokenRequest(BaseModel):
    projectId: str


class PostPRCommentRequest(BaseModel):
    body: str


class MergePRRequest(BaseModel):
    mergeMethod: str = "squash"  # merge, squash, rebase


class AssignPRRequest(BaseModel):
    username: str


class CreateReleaseRequest(BaseModel):
    version: str
    releaseNotes: str
    draft: bool = False
    prerelease: bool = False


# ============================================
# GitHub CLI Helpers
# ============================================


async def _persist_cli_token_to_project(project_id: str) -> bool:
    """Persist the gh CLI token to a project's settings store.

    Reads the current token from `gh auth token`, then inserts/updates
    GITHUB_TOKEN in the project settings store.
    Returns True on success.
    """
    from server.project_registry import load_projects

    if github_app.multi_installation():  # never store an installation token (#1700)
        return False
    token_result = run_gh_command(["auth", "token"])
    if not token_result["success"] or not token_result["output"]:
        return False

    token = token_result["output"]

    projects = load_projects()
    if project_id not in projects:
        return False

    project_path = FilePath(projects[project_id]["path"])

    try:
        existing = await project_settings_store.get_settings(project_path)
        existing["GITHUB_TOKEN"] = token
        await project_settings_store.put_settings(project_path, existing)
        return True
    except Exception:
        return False


# ============================================
# AI Analysis Helper
# ============================================


async def analyze_issue_with_ai(
    issue_data: dict, comments: list, project_path: str
) -> dict:
    """
    Analyze a GitHub issue using AI.

    Args:
        issue_data: Issue data from GitHub API
        comments: List of comments on the issue
        project_path: Path to the project directory

    Returns:
        Dictionary containing AI analysis results with keys:
        - summary: Brief summary of the issue
        - issue_type: Type of issue (bug, feature, documentation, etc.)
        - complexity: Complexity estimate (simple, standard, complex)
        - suggestions: List of suggested solutions or next steps
        - affected_areas: List of files/components that might need attention
        - risks: List of potential risks or concerns
    """
    # Add backend to Python path
    backend_path = FilePath(__file__).parent.parent.parent.parent / "backend"
    if str(backend_path) not in sys.path:
        sys.path.insert(0, str(backend_path))

    try:
        from core.simple_client import create_simple_client
    except ImportError as e:
        raise RuntimeError(f"Failed to import simple_client: {e}")

    # Build analysis prompt
    prompt = _build_issue_analysis_prompt(issue_data, comments)

    # Run AI analysis using Claude Agent SDK async context manager
    try:
        client = create_simple_client(
            agent_type="batch_analysis",
            model="claude-sonnet-4-20250514",
            cwd=FilePath(project_path),
            max_turns=1,
            classification=await project_settings_store.data_classification(
                project_path
            ),
        )

        response_text = ""
        async with client:
            await client.query(prompt)
            async for msg in client.receive_response():
                msg_type = type(msg).__name__
                if msg_type == "AssistantMessage" and hasattr(msg, "content"):
                    for block in msg.content:
                        if hasattr(block, "text"):
                            response_text += block.text

        if not response_text:
            raise RuntimeError("Empty response from AI")

        return _parse_ai_analysis_response(response_text)

    except Exception as e:
        raise RuntimeError(f"AI analysis failed: {e}")


def _build_issue_analysis_prompt(issue_data: dict, comments: list) -> str:
    """Build the analysis prompt for the AI."""

    # Format comments for inclusion in prompt
    comments_text = ""
    if comments:
        comments_text = "\n\n## Comments\n\n"
        for comment in comments[:10]:  # Limit to first 10 comments
            author = comment.get("user", {}).get("login", "Unknown")
            body = comment.get("body", "")
            created_at = comment.get("created_at", "")
            comments_text += f"**{author}** ({created_at}):\n{body}\n\n"

    labels_text = (
        ", ".join([label.get("name", "") for label in issue_data.get("labels", [])])
        if issue_data.get("labels")
        else "None"
    )

    prompt = f"""You are analyzing a GitHub issue to help understand what needs to be done and provide actionable insights.

## Issue Information

**Title:** {issue_data.get("title", "Unknown")}
**State:** {issue_data.get("state", "unknown")}
**Labels:** {labels_text}
**Author:** {issue_data.get("user", {}).get("login", "Unknown")}
**Created:** {issue_data.get("created_at", "Unknown")}
**Updated:** {issue_data.get("updated_at", "Unknown")}

## Description

{issue_data.get("body", "No description provided.")}
{comments_text}

## Your Task

Analyze this issue and provide structured insights in the following JSON format:

```json
{{
  "summary": "One paragraph summary of what this issue is about",
  "issue_type": "bug|feature|documentation|refactor|performance|security|other",
  "complexity": "simple|standard|complex",
  "suggestions": [
    "Specific, actionable suggestion for addressing this issue",
    "Another suggestion or next step"
  ],
  "affected_areas": [
    "File paths, components, or modules that might need changes",
    "API endpoints or functions that are relevant"
  ],
  "risks": [
    "Potential risk or concern to be aware of",
    "Another consideration"
  ]
}}
```

**Analysis Guidelines:**

1. **Issue Type Classification:**
   - bug: Something is broken or not working as expected
   - feature: New functionality request
   - documentation: Docs need to be added or updated
   - refactor: Code restructuring without behavior change
   - performance: Speed or efficiency improvements
   - security: Security vulnerability or concern
   - other: Doesn't fit other categories

2. **Complexity Levels:**
   - simple: Single file change, clear fix, < 1 hour
   - standard: Multiple files, moderate changes, 1-4 hours
   - complex: Architectural changes, many files, > 4 hours

3. **Suggestions:** Be specific and actionable. Focus on practical next steps.

4. **Affected Areas:** Identify specific files, components, or modules based on the issue description.

5. **Risks:** Consider backwards compatibility, breaking changes, edge cases, security implications.

Respond with ONLY the JSON object, no other text."""

    return prompt


def _parse_ai_analysis_response(response_content: str) -> dict:
    """Parse the AI's analysis response and extract structured data."""

    # Try to extract JSON from the response
    try:
        # Look for JSON code block
        if "```json" in response_content:
            start = response_content.find("```json") + 7
            end = response_content.find("```", start)
            json_text = response_content[start:end].strip()
        elif "```" in response_content:
            start = response_content.find("```") + 3
            end = response_content.find("```", start)
            json_text = response_content[start:end].strip()
        else:
            # Try to parse the whole response as JSON
            json_text = response_content.strip()

        analysis = json.loads(json_text)

        # Validate required fields
        required_fields = [
            "summary",
            "issue_type",
            "complexity",
            "suggestions",
            "affected_areas",
            "risks",
        ]
        for field in required_fields:
            if field not in analysis:
                analysis[field] = (
                    [] if field in ["suggestions", "affected_areas", "risks"] else None
                )

        return analysis

    except json.JSONDecodeError:
        # If JSON parsing fails, return a basic structure
        return {
            "summary": "AI analysis completed but response format was invalid.",
            "issue_type": "unknown",
            "complexity": "unknown",
            "suggestions": [],
            "affected_areas": [],
            "risks": [],
        }


# ============================================
# GitHub CLI Check & Auth
# ============================================


@router.get("/cli/check")
async def check_github_cli():
    """Check if GitHub CLI is installed."""
    result = run_gh_command(["--version"])
    version = None
    if result["success"]:
        # Parse version from "gh version 2.x.x (2024-...)"
        output = result.get("output", "")
        import re as _re

        m = _re.search(r"(\d+\.\d+\.\d+)", output)
        if m:
            version = m.group(1)
    return {
        "success": True,
        "data": {"installed": result["success"], "version": version},
    }


@router.post("/cli/install", dependencies=[Depends(require_deployment_admin)])
@honest_status
def install_github_cli():
    """Install GitHub CLI (gh) from the official GitHub repository.

    Uses the official install script from https://cli.github.com/ which:
    1. Adds the GitHub CLI apt repository
    2. Installs the gh package

    Requires root access (runs in Docker container as root entrypoint).
    Uses sync def to avoid blocking the event loop with subprocess.run.
    """
    import shlex

    log = logging.getLogger(__name__)

    def _run(args: list[str], timeout: int = 30) -> subprocess.CompletedProcess:
        """Run a command inside a login shell."""
        safe_cmd = " ".join(shlex.quote(a) for a in args)
        return subprocess.run(
            ["bash", "-l", "-c", safe_cmd],
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=child_env(),
        )

    # Step 1: Check if gh is already installed
    try:
        result = _run(["gh", "--version"], timeout=10)
        if result.returncode == 0:
            return {
                "success": True,
                "data": {
                    "message": "GitHub CLI is already installed",
                    "version": result.stdout.strip(),
                    "steps_completed": ["already-installed"],
                },
            }
    except (OSError, subprocess.TimeoutExpired) as exc:
        log.debug("gh --version probe failed, proceeding to install: %s", exc)

    # Step 2: Install gh using the official apt repository method
    # This works in the Docker container (Ubuntu-based)
    steps_completed: list[str] = []

    try:
        log.info("Installing GitHub CLI via official apt repository...")

        # Add GitHub CLI apt repo and install
        install_script = (
            "apt-get update -qq"
            " && apt-get install -y -qq --no-install-recommends"
            " gpg wget"
            " && wget -qO- https://cli.github.com/packages/githubcli-archive-keyring.gpg"
            " | tee /usr/share/keyrings/githubcli-archive-keyring.gpg > /dev/null"
            " && echo 'deb [arch=$(dpkg --print-architecture)"
            " signed-by=/usr/share/keyrings/githubcli-archive-keyring.gpg]"
            " https://cli.github.com/packages stable main'"
            " | tee /etc/apt/sources.list.d/github-cli.list > /dev/null"
            " && apt-get update -qq"
            " && apt-get install -y -qq --no-install-recommends gh"
            " && rm -rf /var/lib/apt/lists/*"
        )

        result = subprocess.run(
            ["bash", "-c", install_script],
            check=False,
            capture_output=True,
            text=True,
            timeout=120,
            env=child_env(),
        )
        if result.returncode != 0:
            return {
                "success": False,
                "error": f"Failed to install GitHub CLI: {result.stderr.strip()[-500:]}",
            }
        steps_completed.append("gh-installed")
        log.info("GitHub CLI installed successfully")
    except subprocess.TimeoutExpired:
        return {"success": False, "error": "Installation timed out (120s)"}
    except Exception as e:
        return {
            "success": False,
            "error": client_error(logger, "Installation failed", e),
        }

    # Step 3: Verify installation
    version_str = "unknown"
    try:
        result = _run(["gh", "--version"], timeout=10)
        if result.returncode == 0:
            version_str = result.stdout.strip()
        else:
            return {
                "success": False,
                "error": f"Installation completed but verification failed: {result.stderr.strip()}",
            }
    except Exception as e:
        return {
            "success": False,
            "error": client_error(
                logger, "Installation completed but verification failed", e
            ),
        }

    return {
        "success": True,
        "data": {
            "message": "GitHub CLI installed successfully",
            "version": version_str,
            "steps_completed": steps_completed,
        },
    }


@router.get("/auth/check", dependencies=[Depends(require_deployment_admin)])
async def check_github_auth():
    """Check if user is authenticated with GitHub CLI."""
    result = run_gh_command(["auth", "status"])
    output = result.get("output", "")
    authenticated = result["success"] and "Logged in" in output
    username = ""
    if authenticated:
        user_result = run_gh_command(["api", "user", "-q", ".login"])
        if user_result["success"]:
            username = user_result["output"]
    return {
        "success": True,
        "data": {"authenticated": authenticated, "username": username},
    }


@router.get("/auto-detect", dependencies=[Depends(_github_auto_detect_admin)])
@guarded_by(_github_auto_detect_admin)
async def auto_detect_github(projectId: str | None = Query(None)):
    """Auto-detect GitHub CLI authentication and username in one call.

    If projectId is provided, the CLI token is persisted directly to the
    project's settings store (server-side, #1795). The raw token is never
    included in the response.
    """
    # Check gh CLI is installed
    if not shutil.which("gh"):
        return {
            "success": True,
            "data": {"authenticated": False, "reason": "gh_not_installed"},
        }

    # Check auth status
    auth_result = run_gh_command(["auth", "status"])
    output = auth_result.get("output", "")
    if not (auth_result["success"] and "Logged in" in output):
        return {
            "success": True,
            "data": {"authenticated": False, "reason": "not_logged_in"},
        }

    # Get username
    username = ""
    user_result = run_gh_command(["api", "user", "-q", ".login"])
    if user_result["success"]:
        username = user_result["output"]

    # Persist token server-side if projectId provided
    token_persisted = False
    if projectId:
        token_persisted = await _persist_cli_token_to_project(projectId)

    return {
        "success": True,
        "data": {
            "authenticated": True,
            "username": username,
            "tokenPersisted": token_persisted,
        },
    }


# Background state for GitHub auth flow
_gh_auth_proc: asyncio.subprocess.Process | None = None
_gh_auth_status: dict | None = None


async def _monitor_gh_auth(proc: asyncio.subprocess.Process, principal: object = None):
    """Monitor gh auth login process in background and broadcast result."""
    global _gh_auth_status, _gh_auth_proc

    log = logging.getLogger(__name__)

    try:
        await asyncio.wait_for(proc.wait(), timeout=300)

        if proc.returncode == 0:
            await asyncio.to_thread(github_app.load_web_login)
            _gh_auth_status = {"complete": True, "success": True}
            log.info("[GitHub Auth] Authentication completed successfully")
        else:
            _gh_auth_status = {
                "complete": True,
                "success": False,
                "error": "Authentication flow did not complete. Please try again.",
            }
            log.warning(f"[GitHub Auth] Process exited with code {proc.returncode}")
    except TimeoutError:
        _gh_auth_status = {
            "complete": True,
            "success": False,
            "error": "Authentication timed out after 5 minutes.",
        }
        with contextlib.suppress(ProcessLookupError, OSError):
            proc.kill()
    except Exception as e:
        _gh_auth_status = {
            "complete": True,
            "success": False,
            "error": client_error(logger, "Authentication failed", e),
        }
    finally:
        _gh_auth_proc = None

    # Broadcast completion via WebSocket
    try:
        from ..websockets.events import emit_org_less

        await emit_org_less(principal, "github:auth-complete", _gh_auth_status)
    except Exception as exc:
        log.warning(
            "gh auth: failed to broadcast github:auth-complete over WebSocket: %s", exc
        )


@router.post("/auth/start", dependencies=[Depends(require_deployment_admin)])
async def start_github_auth(request: Request):
    """Start GitHub CLI authentication flow using device code.

    Returns the device code and URL immediately so the user can complete
    auth on any device. The gh process continues running in the background.
    Poll GET /auth/status or listen for the github:auth-complete WebSocket event.
    """
    global _gh_auth_proc, _gh_auth_status
    gh_path = shutil.which("gh")
    if not gh_path:
        return {
            "success": True,
            "data": {"success": False, "message": "GitHub CLI (gh) is not installed."},
        }

    multi = github_app.multi_installation()
    if multi or github_token():
        # A server token already authenticates gh; a web login would store a
        # second one. With org installations no process token exists, and a
        # stored web login would make the next start() refuse to boot (#1700).
        return {
            "success": True,
            "data": {
                "success": not multi,
                "message": "Web login is disabled: GitHub App installations are configured."
                if multi
                else "already authenticated via GITHUB_TOKEN",
            },
        }

    # Kill any existing auth process
    if _gh_auth_proc is not None:
        with contextlib.suppress(ProcessLookupError, OSError):
            _gh_auth_proc.kill()
        _gh_auth_proc = None

    _gh_auth_status = None

    try:
        proc = await asyncio.create_subprocess_exec(
            gh_path,
            "auth",
            "login",
            "--hostname",
            "github.com",
            "--git-protocol",
            "https",
            "--web",
            "--insecure-storage",  # token in the 0600 managed hosts.yml, not a keyring
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            stdin=asyncio.subprocess.PIPE,
            env=child_env(extra={"GH_CONFIG_DIR": str(github_app._managed_gh_dir())}),
        )
        _gh_auth_proc = proc

        device_code = None
        auth_url = None

        # Read stderr line by line until we get the device code + URL
        # gh outputs to stderr: "First, copy your one-time code: XXXX-XXXX"
        # then "... open ... https://github.com/login/device"
        async def extract_device_code():
            nonlocal device_code, auth_url
            for stream in [proc.stderr, proc.stdout]:
                if stream is None:
                    continue
                while True:
                    try:
                        line = await asyncio.wait_for(stream.readline(), timeout=15)
                    except TimeoutError:
                        break
                    if not line:
                        break
                    text = line.decode("utf-8", errors="replace").strip()
                    code_match = re.search(
                        r"one-time code:\s*([A-Z0-9]+-[A-Z0-9]+)", text
                    )
                    if code_match:
                        device_code = code_match.group(1)
                    url_match = re.search(
                        r"(https://github\.com/login/device\S*)", text
                    )
                    if url_match:
                        auth_url = url_match.group(1)
                    if device_code and auth_url:
                        return

        await extract_device_code()

        if not device_code:
            # Process may have exited already (e.g., already authenticated)
            if proc.returncode is not None and proc.returncode == 0:
                await asyncio.to_thread(github_app.load_web_login)
                _gh_auth_status = {"complete": True, "success": True}
                return {
                    "success": True,
                    "data": {
                        "success": True,
                        "message": "Already authenticated with GitHub.",
                    },
                }
            return {
                "success": True,
                "data": {
                    "success": False,
                    "message": "Could not extract device code from gh CLI output.",
                },
            }

        # Start background monitor for process completion
        spawn(_monitor_gh_auth(proc, getattr(request.state, "user", None)))

        return {
            "success": True,
            "data": {
                "success": True,
                "deviceCode": device_code,
                "authUrl": auth_url or "https://github.com/login/device",
                "awaiting": True,
            },
        }

    except Exception as e:
        _gh_auth_proc = None
        return {
            "success": True,
            "data": {
                "success": False,
                "message": client_error(logger, "Failed to start authentication", e),
            },
        }


@router.get("/auth/status", dependencies=[Depends(require_deployment_admin)])
async def check_github_auth_status():
    """Poll for GitHub auth flow completion.

    Returns the current status of the background gh auth login process.
    """
    global _gh_auth_status

    if _gh_auth_status and _gh_auth_status.get("complete"):
        result = {**_gh_auth_status}
        _gh_auth_status = None  # Clear after reading
        return {"success": True, "data": result}

    return {"success": True, "data": {"complete": False}}


@router.get("/token", dependencies=[Depends(require_deployment_admin)])
async def get_github_token():
    """Check if a GitHub auth token is available from CLI.

    Returns only a boolean flag -- the raw token is never exposed.
    """
    result = run_gh_command(["auth", "token"])
    has_token = result["success"] and bool(result.get("output"))
    return {"success": True, "data": {"hasToken": has_token}}


@router.post(
    "/persist-token",
    dependencies=[
        Depends(require_deployment_admin),
        Depends(_github_persist_token_admin),
    ],
)
@guarded_by(_github_persist_token_admin)
@honest_status
async def persist_github_token(request: PersistTokenRequest):
    """Persist the gh CLI token to a project's settings store.

    The raw token never appears in the response.
    """
    persisted = await _persist_cli_token_to_project(request.projectId)
    if persisted:
        return {"success": True, "data": {"tokenPersisted": True}}
    return {"success": False, "error": "Failed to persist token"}


@router.get("/user", dependencies=[Depends(require_deployment_admin)])
async def get_github_user():
    """Get authenticated GitHub username."""
    result = run_gh_command(["api", "user", "-q", ".login"])
    if result["success"]:
        return {"success": True, "data": {"username": result["output"]}}
    return {"success": True, "data": {"username": ""}}


async def _visible_github_repos(request: Request) -> set[str]:
    async with contextlib.asynccontextmanager(get_db)() as db:
        await resolve_owner_org_id(request, db)
        visible = await accessible_project_ids(request, db)
    projects = load_projects()
    owned: dict[str, set[str]] = {}
    for pid, project in projects.items():
        if repo := await asyncio.to_thread(_bound_github_repo, project):
            owned.setdefault(repo, set()).add(pid)
    return {repo for repo, ids in owned.items() if ids <= visible}


async def _registered_github_repos() -> set[str]:
    repos = set()
    for project in load_projects().values():
        if repo := await asyncio.to_thread(_bound_github_repo, project):
            repos.add(repo)
    return repos


@router.get("/repos", dependencies=[Depends(require_deployment_admin)])
@guarded_by(accessible_project_ids)
async def list_github_user_repos(request: Request) -> dict[str, Any]:
    """List repositories for authenticated user."""
    visible = await _visible_github_repos(request)
    registered = await _registered_github_repos()
    visible_lower = {repo.casefold() for repo in visible}
    registered_lower = {repo.casefold() for repo in registered}
    result = await asyncio.to_thread(
        run_gh_command,
        [
            "repo",
            "list",
            "--json",
            "name,nameWithOwner,description,isPrivate,url",
            "--limit",
            "100",
        ],
    )
    if result["success"]:
        try:
            raw_repos = json.loads(result["output"])
            repos = [
                {
                    "fullName": r.get("nameWithOwner", r.get("name", "")),
                    "description": r.get("description"),
                    "isPrivate": r.get("isPrivate", False),
                }
                for r in raw_repos
                if str(r.get("nameWithOwner", r.get("name"))).casefold()
                in visible_lower
                or str(r.get("nameWithOwner", r.get("name"))).casefold()
                not in registered_lower
            ]
            return {"success": True, "data": {"repos": repos}}
        except json.JSONDecodeError:
            return {"success": True, "data": {"repos": []}}
    return {"success": True, "data": {"repos": []}}


@router.get("/orgs", dependencies=[Depends(require_deployment_admin)])
async def list_github_orgs():
    """List organizations for authenticated user."""
    result = run_gh_command(["api", "user/orgs", "-q", ".[].login"])
    if result["success"]:
        orgs = [{"login": org} for org in result["output"].split("\n") if org]
        return {"success": True, "data": {"orgs": orgs}}
    return {"success": True, "data": {"orgs": []}}


@router.get("/detect-repo", dependencies=[Depends(_github_detect_repo_viewer)])
async def detect_github_repo(path: str = Query(...)):
    """Detect GitHub remote for a local repository."""
    project_path = within_roots(path, browse_roots(), "browsable directories")
    result = await asyncio.to_thread(
        run_gh_command,
        ["repo", "view", "--json", "nameWithOwner", "-q", ".nameWithOwner"],
        cwd=str(project_path),
    )
    if result["success"]:
        return {"success": True, "data": result["output"]}
    return {"success": True, "data": ""}


@router.get("/branches", dependencies=[Depends(require_deployment_admin)])
@guarded_by(accessible_project_ids)
async def get_github_branches(
    request: Request,
    repo: str = Query(...),
):
    """Get branches for a GitHub repository."""
    if not _valid_github_repo(repo):
        raise HTTPException(status_code=400, detail="Invalid repository")
    visible = await _visible_github_repos(request)
    if repo.casefold() not in {
        item.casefold() for item in visible
    } and repo.casefold() in {
        item.casefold() for item in await _registered_github_repos()
    }:
        raise HTTPException(status_code=404, detail="Project not found")
    result = await asyncio.to_thread(
        run_gh_command, ["api", f"repos/{repo}/branches", "--jq", ".[].name"]
    )
    if result["success"]:
        branches = result["output"].split("\n") if result["output"] else []
        return {"success": True, "data": branches}
    return {"success": True, "data": []}


@router.post("/repos", dependencies=[Depends(require_deployment_admin)])
@guarded_by(authorize_host_path)
@honest_status
async def create_github_repo(request: CreateRepoRequest, http_request: Request):
    """Create a new GitHub repository."""
    if not request.projectPath:
        raise HTTPException(status_code=404, detail="Project not found")
    await _authorize_github_path(http_request, request.projectPath, "member")
    project_path = within_roots(
        request.projectPath, browse_roots(), "browsable directories"
    )
    project = next(
        (
            item
            for item in load_projects().values()
            if FilePath(item.get("path", "")).resolve() == project_path
        ),
        None,
    )
    bound_repo = await asyncio.to_thread(_bound_github_repo, project or {})
    destination = (
        f"{request.orgName}/{request.repoName}" if request.orgName else request.repoName
    )
    if "/" not in destination:
        destination = f"{bound_repo.partition('/')[0]}/{destination}"
    if not bound_repo or bound_repo != _github_repo_identity(destination):
        raise HTTPException(status_code=404, detail="Project not found")
    await _authorize_github_destination(http_request, bound_repo)
    args = ["repo", "create", bound_repo, "--confirm"]
    if request.description:
        args.extend(["--description", request.description])
    if request.private:
        args.append("--private")
    else:
        args.append("--public")
    result = await asyncio.to_thread(run_gh_command, args)
    if result["success"]:
        return {
            "success": True,
            "data": {
                "fullName": bound_repo,
                "url": f"https://github.com/{bound_repo}",
            },
        }
    return {"success": False, "error": result.get("error", "Failed to create repo")}


@router.post("/remote", dependencies=[Depends(_github_remote_admin)])
@guarded_by(_github_remote_admin)
@honest_status
async def add_git_remote(request: AddRemoteRequest, http_request: Request):
    """Add GitHub remote to local repository."""
    remote_url = f"https://github.com/{request.repoFullName}.git"
    await _authorize_github_destination(http_request, request.repoFullName)
    project_path = within_roots(
        request.projectPath, browse_roots(), "browsable directories"
    )
    for project in load_projects().values():
        if FilePath(project.get("path", "")).resolve() == project_path:
            bound = await asyncio.to_thread(_bound_github_repo, project)
            if bound and bound != _github_repo_identity(request.repoFullName):
                raise HTTPException(status_code=404, detail="Project not found")
    try:
        await asyncio.to_thread(
            subprocess.run,
            ["git", "remote", "add", "origin", remote_url],
            cwd=str(project_path),
            check=True,
            capture_output=True,
            env=child_env(),
        )
        return {"success": True, "data": {"remoteUrl": remote_url}}
    except subprocess.CalledProcessError as e:
        return {
            "success": False,
            "error": client_error(logger, "add git remote failed", e),
        }


# ============================================
# Project-specific GitHub Routes
# These are mounted under /api/projects/{projectId}/github
# ============================================

project_router = APIRouter(dependencies=[Depends(project_github_token)])


def _resolve_project_path(projectId: str) -> FilePath | None:
    """Resolve a project ID to its filesystem path."""
    from server.project_registry import load_projects

    projects = load_projects()
    if projectId not in projects:
        return None
    return FilePath(projects[projectId]["path"])


def _map_gh_issue(issue: dict, repo_full_name: str = "") -> dict:
    """Map gh CLI issue JSON to the frontend GitHubIssue shape."""
    comments = issue.get("comments", [])
    author = issue.get("author", {}) or {}
    assignees = issue.get("assignees", []) or []
    labels = issue.get("labels", []) or []
    milestone = issue.get("milestone")

    return {
        "id": issue.get("number", 0),
        "number": issue.get("number", 0),
        "title": issue.get("title", ""),
        "body": issue.get("body", ""),
        "state": (issue.get("state", "OPEN") or "OPEN").lower(),
        "labels": [
            {
                "id": i,
                "name": lbl.get("name", "") if isinstance(lbl, dict) else str(lbl),
                "color": lbl.get("color", "") if isinstance(lbl, dict) else "",
            }
            for i, lbl in enumerate(labels)
        ],
        "assignees": [
            {
                "login": a.get("login", "") if isinstance(a, dict) else str(a),
                "avatar_url": a.get("avatarUrl", "") if isinstance(a, dict) else "",
            }
            for a in assignees
        ],
        "author": {
            "login": author.get("login", "")
            if isinstance(author, dict)
            else str(author),
            "avatar_url": author.get("avatarUrl", "")
            if isinstance(author, dict)
            else "",
        },
        "milestone": {
            "title": milestone.get("title", ""),
            "number": milestone.get("number", 0),
        }
        if milestone
        else None,
        "commentsCount": len(comments) if isinstance(comments, list) else 0,
        "htmlUrl": issue.get("url", ""),
        "repoFullName": repo_full_name,
        "createdAt": issue.get("createdAt", ""),
        "updatedAt": issue.get("updatedAt", ""),
        "closedAt": issue.get("closedAt"),
    }


def _get_repo_full_name(project_path: str) -> str:
    """Get the repo full name (owner/repo) from the project path."""
    try:
        origin = subprocess.run(
            ["git", "-C", project_path, "config", "--get", "remote.origin.url"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
            env=child_env(),
        )
        if origin.returncode == 0 and (repo := _github_repo_identity(origin.stdout)):
            return repo
    except (OSError, subprocess.TimeoutExpired):
        # A missing git executable or a timed-out probe leaves the gh fallback usable.
        pass
    result = run_gh_command(
        ["repo", "view", "--json", "nameWithOwner", "-q", ".nameWithOwner"],
        cwd=project_path,
    )
    return result.get("output", "") if result["success"] else ""


def _use_provider_api(projectId: str) -> bool:
    """Check if the project is configured to use a custom GitProvider REST API."""
    from server.project_registry import load_projects

    projects = load_projects()
    if projectId not in projects:
        return False
    project = projects[projectId]
    settings = project.get("settings", {})
    provider = settings.get("gitProvider", "github").lower()
    token = settings.get("gitToken")
    # If using gitlab or azure_devops, or github with a custom token configured, use the provider API
    return provider in ("gitlab", "azure_devops") or (
        provider == "github" and bool(token)
    )


def _get_project_provider(projectId: str, *, repo_ref: str | None = None):
    """Get the appropriate GitProvider instance for the project.

    ``repo_ref`` is the task contract's provider-qualified repo reference
    (RFC-0020 3.5, Factory#366): ``owner/repo``, ``gitlab:group/project``,
    ``azure_devops:org/project/repo``. When it names a host, THAT host wins over
    the project's ``gitProvider`` setting, and its project path wins over
    ``gitRepo``.

    Why the contract outranks the setting, rather than the other way round: the
    setting defaults to ``github`` for any project nobody has configured by hand,
    which is most of them on the intake path. A default silently overriding an
    explicit declaration is exactly how a GitLab tenant's run came to open a
    GitHub PR. An ABSENT reference changes nothing — the project's settings are
    the answer, as they were before this phase.

    The credential and the host still come from the project's settings either
    way. A declaration says WHERE the work lives; it does not carry a token, and
    it must not be able to.
    """
    # Ensure backend is in Python path
    backend_path = FilePath(__file__).parent.parent.parent.parent / "backend"
    if str(backend_path) not in sys.path:
        sys.path.insert(0, str(backend_path))

    from repo_ref import parse_repo_ref

    from server.project_registry import ProjectNotFoundError, load_projects

    projects = load_projects()
    if projectId not in projects:
        raise ProjectNotFoundError(f"Project {projectId} not found")

    project = projects[projectId]
    settings = project.get("settings", {})
    provider_type = settings.get("gitProvider", "github").lower()
    project_path = project.get("path", "")

    declared = parse_repo_ref(repo_ref)
    declared_repo = ""
    if declared is not None:
        provider_type, declared_repo = declared

    # Import factory and protocol
    from runners.github.providers.factory import get_provider
    from runners.github.providers.protocol import ProviderType

    # Map settings fields
    token = settings.get("gitToken")
    base_url = safe_git_base_url(settings.get("gitBaseUrl"))
    org = settings.get("gitOrg")
    proj_name = settings.get("gitProject")
    repo_name = settings.get("gitRepo")

    # A declared repo outranks the configured one for the same reason the
    # declared provider does: the contract knows which repository this task is
    # for, and gitRepo is a project-wide default that may name another.
    repo_name = declared_repo or repo_name

    # If repo name is not configured, try to auto-detect from the folder or settings
    if not repo_name:
        # Detect repo from path
        repo_name = _get_repo_full_name(project_path) or ""

    if provider_type == "gitlab":
        kwargs = {}
        if token:
            kwargs["_token"] = token
        if base_url:
            kwargs["_base_url"] = base_url
        if project_path:
            kwargs["_project_dir"] = project_path
        return get_provider(ProviderType.GITLAB, repo=repo_name, **kwargs)

    elif provider_type == "azure_devops":
        kwargs = {}
        if token:
            kwargs["_pat"] = token
        if org:
            kwargs["_organization"] = org
        if proj_name:
            kwargs["_project"] = proj_name
        if base_url:
            kwargs["_base_url"] = base_url
        if project_path:
            kwargs["_project_dir"] = project_path
        return get_provider(ProviderType.AZURE_DEVOPS, repo=repo_name, **kwargs)

    else:
        # Default to github
        kwargs = {}
        if project_path:
            kwargs["_project_dir"] = project_path
        # Pass token if present. The key is `token` (not `_token`): the factory
        # reads it to SELECT the REST provider, which is the only GitHub provider
        # that honours a per-tenant credential. `_token` would be forwarded to
        # the gh-CLI GitHubProvider, which has no such field — TypeError (#1043).
        if token:
            kwargs["token"] = token
        return get_provider(ProviderType.GITHUB, repo=repo_name, **kwargs)


def _map_provider_issue(issue, repo_full_name: str = "") -> dict:
    """Map IssueData from GitProvider to frontend shape."""
    from datetime import datetime

    return {
        "id": as_issue_int(issue.number),
        "number": as_issue_int(issue.number),
        "title": issue.title,
        "body": issue.body,
        "state": issue.state.lower(),
        "labels": [
            {"id": i, "name": name, "color": ""} for i, name in enumerate(issue.labels)
        ],
        "assignees": [{"login": a, "avatar_url": ""} for a in issue.assignees],
        "author": {
            "login": issue.author,
            "avatar_url": "",
        },
        "milestone": {"title": issue.milestone, "number": 0}
        if issue.milestone
        else None,
        "commentsCount": 0,
        "htmlUrl": issue.url,
        "repoFullName": repo_full_name,
        "createdAt": issue.created_at.isoformat()
        if isinstance(issue.created_at, datetime)
        else str(issue.created_at),
        "updatedAt": issue.updated_at.isoformat()
        if isinstance(issue.updated_at, datetime)
        else str(issue.updated_at),
        "closedAt": None,
    }


def _map_provider_pr(pr) -> dict:
    """Map PRData from GitProvider to frontend shape."""
    from datetime import datetime

    files = pr.files or []
    return {
        "number": pr.number,
        "title": pr.title,
        "body": pr.body,
        "state": pr.state.lower(),
        "author": {
            "login": pr.author,
        },
        "headRefName": pr.source_branch,
        "baseRefName": pr.target_branch,
        "additions": pr.additions,
        "deletions": pr.deletions,
        "changedFiles": pr.changed_files,
        "assignees": [],
        "files": [
            {
                "path": f.get("path", ""),
                "additions": f.get("additions", 0),
                "deletions": f.get("deletions", 0),
                "status": f.get("status", ""),
            }
            for f in files
        ],
        "createdAt": pr.created_at.isoformat()
        if isinstance(pr.created_at, datetime)
        else str(pr.created_at),
        "updatedAt": pr.updated_at.isoformat()
        if isinstance(pr.updated_at, datetime)
        else str(pr.updated_at),
        "htmlUrl": pr.url,
    }


def _map_provider_comment(comment: Any) -> dict[str, Any]:
    """Map a protocol IssueComment to the comment shape the frontend renders."""
    from runners.github.providers.protocol import to_iso_utc

    return {
        "id": int(comment.id) if comment.id.isdigit() else comment.id,
        "body": comment.body,
        "user": {"login": comment.author, "avatar_url": comment.avatar_url},
        "created_at": to_iso_utc(comment.created_at),
        "updated_at": to_iso_utc(comment.updated_at),
    }


async def _get_provider_issue_comments(provider, issueNumber: int) -> list[dict]:
    """Fetch and map issue/PR comments through the provider protocol (Factory#3771).

    The number may name an issue/work item or a pull request. The issue thread is
    read first; if that read fails the PR thread is tried (GitLab merge-request
    notes, Azure DevOps PR threads). A second failure is logged and yields no
    comments, as before.
    """
    try:
        found = await provider.fetch_comments(issueNumber)
    except Exception:
        try:
            found = await provider.fetch_pr_comments(issueNumber)
        except Exception as exc:
            logger.warning(
                "get_issue_comments: failed to fetch comments for issue %s: %s",
                sanitize_log(issueNumber),
                sanitize_log(exc),
            )
            return []
    return [_map_provider_comment(comment) for comment in found]


@project_router.get("/repositories")
@honest_status
async def get_project_github_repositories(projectId: str):
    """Get GitHub repositories for a project."""
    project_path = _resolve_project_path(projectId)
    if not project_path:
        return {"success": False, "error": f"Project {projectId} not found"}

    if _use_provider_api(projectId):
        try:
            provider = _get_project_provider(projectId)
            repo_info = await provider.get_repository_info()
            mapped_repo = {
                "nameWithOwner": repo_info.get("nameWithOwner")
                or repo_info.get("name")
                or provider.repo,
                "description": repo_info.get("description", ""),
                "url": repo_info.get("url", ""),
                "isPrivate": repo_info.get("isPrivate", False),
            }
            return {"success": True, "data": [mapped_repo]}
        except Exception:
            return {"success": True, "data": []}

    result = run_gh_command(
        ["repo", "view", "--json", "nameWithOwner,description,url,isPrivate"],
        cwd=str(project_path),
    )
    if not result["success"]:
        return {"success": True, "data": []}

    try:
        repo = json.loads(result["output"])
        return {"success": True, "data": [repo]}
    except json.JSONDecodeError:
        return {"success": True, "data": []}


@project_router.get("/status")
async def check_project_github_connection(projectId: str):
    """Check GitHub connection status for a project."""
    project_path = _resolve_project_path(projectId)
    if not project_path:
        return {
            "success": True,
            "data": {
                "connected": False,
                "repoFullName": None,
                "error": f"Project {projectId} not found",
            },
        }

    if _use_provider_api(projectId):
        try:
            provider = _get_project_provider(projectId)
            repo_info = await provider.get_repository_info()

            # Fetch issues count
            try:
                issues = await provider.fetch_issues()
                issue_count = len(issues)
            except Exception:
                issue_count = 0

            return {
                "success": True,
                "data": {
                    "connected": True,
                    "repoFullName": repo_info.get("nameWithOwner")
                    or repo_info.get("name")
                    or provider.repo,
                    "repoDescription": repo_info.get("description", ""),
                    "issueCount": issue_count,
                    "error": None,
                },
            }
        except Exception as e:
            return {
                "success": True,
                "data": {
                    "connected": False,
                    "repoFullName": None,
                    "repoDescription": None,
                    "issueCount": 0,
                    "error": client_error(logger, "Connection failed", e),
                },
            }

    # Check gh auth
    auth_result = run_gh_command(["auth", "status"])
    if not auth_result["success"]:
        return {
            "success": True,
            "data": {
                "connected": False,
                "repoFullName": None,
                "error": "GitHub CLI not authenticated. Run 'gh auth login' in terminal.",
            },
        }

    # Check repo detection
    repo_result = run_gh_command(
        ["repo", "view", "--json", "nameWithOwner,description"],
        cwd=str(project_path),
    )
    if not repo_result["success"]:
        return {
            "success": True,
            "data": {
                "connected": False,
                "repoFullName": None,
                "error": "No GitHub remote detected for this project.",
            },
        }

    try:
        repo_data = json.loads(repo_result["output"])
    except json.JSONDecodeError:
        return {
            "success": True,
            "data": {
                "connected": False,
                "repoFullName": None,
                "error": "Failed to parse repo info.",
            },
        }

    repo_full_name = repo_data.get("nameWithOwner", "")
    repo_description = repo_data.get("description", "")

    # Get issue count
    issue_count = 0
    count_result = run_gh_command(
        ["issue", "list", "--state", "all", "--json", "number", "--jq", "length"],
        cwd=str(project_path),
    )
    if count_result["success"]:
        try:
            issue_count = int(count_result["output"])
        except (ValueError, TypeError) as exc:
            logger.debug(
                "get_project_github_repositories: could not parse issue count: %s",
                exc,
            )

    return {
        "success": True,
        "data": {
            "connected": True,
            "repoFullName": repo_full_name,
            "repoDescription": repo_description,
            "issueCount": issue_count,
            "error": None,
        },
    }


@project_router.get("/issues")
@honest_status
async def get_project_github_issues(projectId: str, state: str | None = Query(None)):
    """Get GitHub issues for a project."""
    project_path = _resolve_project_path(projectId)
    if not project_path:
        return {"success": False, "error": f"Project {projectId} not found"}

    if _use_provider_api(projectId):
        try:
            provider = _get_project_provider(projectId)
            from runners.github.providers.protocol import IssueFilters

            # Map state
            query_state = "open"
            if state and state in ("open", "closed", "all"):
                query_state = state

            filters = IssueFilters(state=query_state)
            issues_raw = await provider.fetch_issues(filters)
            issues = [_map_provider_issue(issue, provider.repo) for issue in issues_raw]
            return {"success": True, "data": issues}
        except Exception as e:
            return {
                "success": False,
                "error": client_error(logger, "get project github issues failed", e),
            }

    args = [
        "issue",
        "list",
        "--json",
        "number,title,body,state,labels,assignees,author,milestone,createdAt,updatedAt,closedAt,comments,url",
        "--limit",
        "100",
    ]
    if state and state in ("open", "closed", "all"):
        args.extend(["--state", state])

    result = run_gh_command(args, cwd=str(project_path))
    if not result["success"]:
        return {
            "success": False,
            "error": result.get("error", "Failed to fetch issues"),
        }

    try:
        issues_raw = json.loads(result["output"])
    except json.JSONDecodeError:
        return {"success": True, "data": []}

    repo_full_name = _get_repo_full_name(str(project_path))
    issues = [_map_gh_issue(issue, repo_full_name) for issue in issues_raw]
    return {"success": True, "data": issues}


@project_router.get("/issues/{issueNumber}")
@honest_status
async def get_project_github_issue(projectId: str, issueNumber: int):
    """Get a specific GitHub issue."""
    project_path = _resolve_project_path(projectId)
    if not project_path:
        return {"success": False, "error": f"Project {projectId} not found"}

    if _use_provider_api(projectId):
        try:
            provider = _get_project_provider(projectId)
            issue = await provider.fetch_issue(issueNumber)
            return {"success": True, "data": _map_provider_issue(issue, provider.repo)}
        except Exception as e:
            return {
                "success": False,
                "error": client_error(logger, "get project github issue failed", e),
            }

    result = run_gh_command(
        [
            "issue",
            "view",
            str(issueNumber),
            "--json",
            "number,title,body,state,labels,assignees,author,milestone,createdAt,updatedAt,closedAt,comments,url",
        ],
        cwd=str(project_path),
    )
    if not result["success"]:
        return {
            "success": False,
            "error": result.get("error", f"Failed to fetch issue #{issueNumber}"),
        }

    try:
        issue_raw = json.loads(result["output"])
    except json.JSONDecodeError:
        return {"success": False, "error": "Failed to parse issue data"}

    repo_full_name = _get_repo_full_name(str(project_path))
    return {"success": True, "data": _map_gh_issue(issue_raw, repo_full_name)}


@project_router.get("/issues/{issueNumber}/comments")
@honest_status
async def get_project_github_issue_comments(projectId: str, issueNumber: int):
    """Get comments for a GitHub issue."""
    project_path = _resolve_project_path(projectId)
    if not project_path:
        return {"success": False, "error": f"Project {projectId} not found"}

    if _use_provider_api(projectId):
        try:
            provider = _get_project_provider(projectId)
            comments = await _get_provider_issue_comments(provider, issueNumber)
            return {"success": True, "data": comments}
        except Exception as e:
            return {
                "success": False,
                "error": client_error(
                    logger, "get project github issue comments failed", e
                ),
            }

    result = run_gh_command(
        ["issue", "view", str(issueNumber), "--json", "comments"],
        cwd=str(project_path),
    )
    if not result["success"]:
        return {
            "success": False,
            "error": result.get(
                "error", f"Failed to fetch comments for issue #{issueNumber}"
            ),
        }

    try:
        data = json.loads(result["output"])
    except json.JSONDecodeError:
        return {"success": True, "data": []}

    raw_comments = data.get("comments", [])
    comments = []
    for c in raw_comments:
        author = c.get("author", {}) or {}
        comments.append(
            {
                "id": c.get("id", 0),
                "body": c.get("body", ""),
                "user": {
                    "login": author.get("login", "")
                    if isinstance(author, dict)
                    else str(author),
                    "avatar_url": author.get("avatarUrl", "")
                    if isinstance(author, dict)
                    else "",
                },
                "created_at": c.get("createdAt", ""),
                "updated_at": c.get("updatedAt", ""),
            }
        )

    return {"success": True, "data": comments}


@project_router.post("/issues/{issueNumber}/investigate")
@honest_status
async def investigate_github_issue(
    projectId: str, issueNumber: int, request: InvestigateRequest
):
    """Investigate an issue using AI (supports GitHub, GitLab, Azure DevOps)."""
    try:
        # Load projects and validate project exists
        from server.project_registry import load_projects

        projects = load_projects()
        if projectId not in projects:
            return {"success": False, "error": f"Project {projectId} not found"}

        project_path = FilePath(projects[projectId]["path"])

        # Provider-aware fetch: GitLab / Azure DevOps / GitHub-with-PAT
        # use the GitProvider abstraction; only gh-CLI-authed GitHub falls
        # through to the legacy `run_gh_command` path below.
        if _use_provider_api(projectId):
            try:
                provider = _get_project_provider(projectId)
                issue_obj = await provider.fetch_issue(issueNumber)
                issue_data = {
                    "number": as_issue_int(issue_obj.number),
                    "title": issue_obj.title,
                    "body": issue_obj.body,
                    "state": issue_obj.state,
                    "labels": [{"name": lbl} for lbl in issue_obj.labels],
                    "author": {"login": issue_obj.author},
                    "createdAt": issue_obj.created_at.isoformat()
                    if issue_obj.created_at
                    else None,
                    "updatedAt": issue_obj.updated_at.isoformat()
                    if issue_obj.updated_at
                    else None,
                    "url": issue_obj.url,
                }
                try:
                    all_comments = await _get_provider_issue_comments(
                        provider, issueNumber
                    )
                except Exception:
                    all_comments = []
            except Exception as exc:
                return {
                    "success": False,
                    "error": client_error(logger, "Failed to fetch issue", exc),
                }
        else:
            # Fetch issue details using gh CLI
            issue_result = run_gh_command(
                [
                    "issue",
                    "view",
                    str(issueNumber),
                    "--json",
                    "number,title,body,state,labels,author,createdAt,updatedAt,url",
                ],
                cwd=str(project_path),
            )

            if not issue_result["success"]:
                return {
                    "success": False,
                    "error": f"Failed to fetch issue: {issue_result.get('error', 'Unknown error')}",
                }

            try:
                issue_data = json.loads(issue_result["output"])
            except json.JSONDecodeError:
                return {"success": False, "error": "Failed to parse issue data"}

            # Fetch all comments for the issue
            comments_result = run_gh_command(
                ["issue", "view", str(issueNumber), "--json", "comments"],
                cwd=str(project_path),
            )

            all_comments = []
            if comments_result["success"]:
                try:
                    comments_data = json.loads(comments_result["output"])
                    all_comments = comments_data.get("comments", [])
                except json.JSONDecodeError as exc:
                    logger.warning(
                        "get_project_github_issue: could not parse comments for issue %s: %s",
                        sanitize_log(issueNumber),
                        sanitize_log(exc),
                    )

        # Filter comments if specific IDs were selected
        selected_comments = []
        if request.selectedCommentIds:
            selected_comments = [
                comment
                for comment in all_comments
                if comment.get("id") in request.selectedCommentIds
            ]
        else:
            # If no specific comments selected, include all comments
            selected_comments = all_comments

        # Prepare issue data for analysis
        issue_info = {
            "number": issue_data.get("number"),
            "title": issue_data.get("title"),
            "body": issue_data.get("body"),
            "state": issue_data.get("state"),
            "labels": issue_data.get("labels", []),
            "user": issue_data.get("author", {}),
            "created_at": issue_data.get("createdAt"),
            "updated_at": issue_data.get("updatedAt"),
            "url": issue_data.get("url"),
        }

        # Perform AI analysis
        try:
            analysis_result = await analyze_issue_with_ai(
                issue_info, selected_comments, str(project_path)
            )
            analysis_status = "completed"
            analysis_data = analysis_result
        except Exception as ai_error:
            # If AI analysis fails, still return the issue data
            analysis_status = "failed"
            analysis_data = {
                "error": client_error(logger, "AI analysis failed", ai_error),
                "summary": None,
                "issue_type": None,
                "complexity": None,
                "suggestions": [],
                "affected_areas": [],
                "risks": [],
            }

        # Prepare investigation data
        investigation_data = {
            "issue": issue_info,
            "comments": selected_comments,
            "analysis": {"status": analysis_status, **analysis_data},
        }

        return {"success": True, "data": investigation_data}

    except Exception as e:
        return {
            "success": False,
            "error": client_error(logger, "Failed to investigate issue", e),
        }


@project_router.post("/import")
@honest_status
async def import_github_issues(projectId: str, request: ImportIssuesRequest):
    """Import GitHub issues as tasks.

    When an imported issue is a PFactory epic (`epic` + `pfactory`), its child
    issues (the `- [ ] #NNN` task-list in the body) are auto-enumerated and
    imported too (epic #327 / #338). Traversal is one level, deduped by issue
    number, and idempotent — a child that already has a spec is left untouched.
    A spec counts however it was made: import, from-issue, intake, Auto-Fix or POST /tasks.
    """
    project_path = _resolve_project_path(projectId)
    if not project_path:
        return {"success": False, "error": f"Project {projectId} not found"}

    specs_dir = project_path / ".aifactory" / "specs"
    specs_dir.mkdir(parents=True, exist_ok=True)

    # Make the backend pfactory package importable for classification + epic
    # traversal. Degrade gracefully if unavailable.
    backend_path = FilePath(__file__).parent.parent.parent.parent / "backend"
    if str(backend_path) not in sys.path:
        sys.path.insert(0, str(backend_path))
    try:
        from pfactory.epics import extract_child_issue_numbers
        from pfactory.taxonomy import classify_labels
    except ImportError:
        classify_labels = None
        extract_child_issue_numbers = None

    def _existing_spec_for_issue(number: int, url: str) -> str | None:
        """An existing spec dir for this issue, if any (idempotency guard)."""
        matches = specs_of(issue_specs(project_path), number, url)
        return matches[0] if matches else None

    def _import_one(issue_number: int):
        """Import one issue → spec. Returns (summary, classification, body) or None.

        Skips spec *creation* (but still classifies + returns the body) when a
        spec already exists for the issue, so re-importing an epic still lets us
        traverse to any not-yet-imported children.
        """
        result = run_gh_command(
            [
                "issue",
                "view",
                str(issue_number),
                "--json",
                "number,title,body,state,labels,author,createdAt,url",
            ],
            cwd=str(project_path),
        )
        if not result["success"]:
            return None
        try:
            issue_data = json.loads(result["output"])
        except json.JSONDecodeError:
            return None

        body = issue_data.get("body", "") or ""
        labels = issue_data.get("labels", []) or []
        label_names = [
            lbl.get("name", "") if isinstance(lbl, dict) else str(lbl) for lbl in labels
        ]
        classification = classify_labels(label_names) if classify_labels else None

        existing = _existing_spec_for_issue(issue_number, issue_data.get("url", ""))
        if existing:
            return (
                {
                    "number": issue_number,
                    "title": issue_data.get("title", ""),
                    "specId": existing,
                    "skipped": True,
                },
                classification,
                body,
            )

        # Determine next spec number
        next_num = 1
        for d in sorted(specs_dir.iterdir()):
            if d.is_dir() and d.name[:3].isdigit():
                try:
                    next_num = max(next_num, int(d.name[:3]) + 1)
                except ValueError as exc:
                    logger.debug("skipping non-numeric spec dir %s: %s", d.name, exc)

        title_slug = (issue_data.get("title", "untitled") or "untitled").lower()
        title_slug = title_slug.replace(" ", "-")[:40]
        title_slug = "".join(c for c in title_slug if c.isalnum() or c == "-")
        spec_name = f"{next_num:03d}-gh{issue_number}-{title_slug}"
        spec_dir = specs_dir / spec_name
        spec_dir.mkdir(parents=True, exist_ok=True)

        requirements = {
            "title": issue_data.get("title", f"GitHub Issue #{issue_number}"),
            "description": body,
            "source": "github",
            # gh read the author from GitHub itself, so the login is trusted.
            "originator": issue_originator(
                "github", (issue_data.get("author") or {}).get("login")
            ),
            "githubIssue": {
                "number": issue_number,
                "url": issue_data.get("url", ""),
                "state": (issue_data.get("state", "") or "").lower(),
                "labels": label_names,
            },
        }

        # PFactory pickup (#329): persist governance markers for pfactory issues.
        if classification is not None and classification.is_pfactory:
            requirements["governed"] = classification.governed
            requirements["pfactory"] = {
                "governed": classification.governed,
                "handoff": classification.handoff,
                "is_epic": classification.is_epic,
                "taxonomy": "v1",
            }

        (spec_dir / "requirements.json").write_text(json.dumps(requirements, indent=2))

        # Deliberately do NOT write a stub spec.md. The issue body is preserved
        # in requirements.json (description), and the spec pipeline regenerates a
        # complete, *validated* spec.md on launch. A stub here is invalid
        # (missing required sections) so phase_spec_writing took the
        # "regenerating" path, where the spec_writer agent's Write on the
        # pre-existing file tripped the SDK Write-needs-prior-Read guard — at
        # best ~40s recovery per task, at worst a stalled regeneration. An absent
        # spec.md lets the agent write fresh on the fast path with no trip.

        return (
            {
                "number": issue_number,
                "title": issue_data.get("title", ""),
                "specId": spec_name,
            },
            classification,
            body,
        )

    imported = 0
    failed = 0
    issues = []
    seen: set[int] = set()
    queue = list(request.issueNumbers)

    while queue:
        issue_number = queue.pop(0)
        if issue_number in seen:
            continue
        seen.add(issue_number)

        result = _import_one(issue_number)
        if result is None:
            failed += 1
            continue

        summary, classification, body = result
        if not summary.get("skipped"):
            imported += 1
        issues.append(summary)

        # Epic traversal (#338): enqueue the children of a PFactory epic.
        if (
            extract_child_issue_numbers is not None
            and classification is not None
            and classification.is_pfactory
            and classification.is_epic
        ):
            for child in extract_child_issue_numbers(body):
                if child not in seen:
                    queue.append(child)

    return {
        "success": True,
        "data": {
            "success": True,
            "imported": imported,
            "failed": failed,
            "issues": issues,
        },
    }


@project_router.post("/issues/{issueNumber}/close")
@honest_status
async def close_github_issue(projectId: str, issueNumber: int):
    """Close a GitHub issue."""
    project_path = _resolve_project_path(projectId)
    if not project_path:
        return {"success": False, "error": f"Project {projectId} not found"}

    if _use_provider_api(projectId):
        try:
            provider = _get_project_provider(projectId)
            success = await provider.close_issue(issueNumber)
            return {"success": success}
        except Exception as e:
            return {
                "success": False,
                "error": client_error(logger, "close github issue failed", e),
            }

    result = run_gh_command(
        ["issue", "close", str(issueNumber)],
        cwd=str(project_path),
    )
    if not result["success"]:
        return {
            "success": False,
            "error": result.get("error", f"Failed to close issue #{issueNumber}"),
        }

    return {"success": True}


@project_router.get("/prs")
@honest_status
async def get_project_github_prs(
    projectId: str,
    state: str | None = Query(None),
):
    """Get GitHub pull requests for a project."""
    project_path = _resolve_project_path(projectId)
    if not project_path:
        return {"success": False, "error": f"Project {projectId} not found"}

    if _use_provider_api(projectId):
        try:
            provider = _get_project_provider(projectId)
            from runners.github.providers.protocol import PRFilters

            # Map state
            query_state = "open"
            if state and state in ("open", "closed", "merged", "all"):
                query_state = state

            filters = PRFilters(state=query_state)
            prs_raw = await provider.fetch_prs(filters)
            prs = [_map_provider_pr(pr) for pr in prs_raw]
            return {"success": True, "data": prs}
        except Exception as e:
            return {
                "success": False,
                "error": client_error(logger, "get project github prs failed", e),
            }

    from ..services.pr_data_service import get_pr_data_service

    service = get_pr_data_service()
    return service.list_prs(project_path, state=state)


@project_router.post("/prs/{prNumber}/review")
async def trigger_pr_review(
    projectId: str,
    prNumber: int,
    request: PRReviewRequest | None = None,
):
    """Trigger an async PR review.

    Launches the GitHub runner's review-pr (or followup-review-pr) command
    as a background subprocess. Progress is emitted via WebSocket events:
    - pr:review-progress
    - pr:review-complete
    - pr:review-error

    Returns 202 Accepted immediately.
    """
    project_path = _resolve_project_path(projectId)
    if not project_path:
        return JSONResponse(
            status_code=404,
            content={"success": False, "error": f"Project {projectId} not found"},
        )

    followup = request.followup if request else False

    from ..services.pr_review_service import get_pr_review_service

    service = get_pr_review_service()

    if service.is_running(projectId, prNumber):
        return JSONResponse(
            status_code=409,
            content={
                "success": False,
                "error": f"A review is already running for PR #{prNumber}",
            },
        )

    started = await service.start_review(
        project_id=projectId,
        pr_number=prNumber,
        project_path=project_path,
        followup=followup,
    )

    if not started:
        return JSONResponse(
            status_code=500,
            content={"success": False, "error": "Failed to start PR review"},
        )

    return JSONResponse(
        status_code=202,
        content={
            "success": True,
            "data": {
                "message": f"PR #{prNumber} review started",
                "prNumber": prNumber,
                "followup": followup,
            },
        },
    )


@project_router.get("/prs/{prNumber}/review")
async def get_pr_review(projectId: str, prNumber: int):
    """Get stored PR review result.

    Reads the review result JSON from the project's
    .aifactory/github/pr/review_{prNumber}.json file.

    Returns PRReviewResult data or null if no review exists.
    """
    project_path = _resolve_project_path(projectId)
    if not project_path:
        return JSONResponse(
            status_code=404,
            content={"success": False, "error": f"Project {projectId} not found"},
        )

    from ..services.pr_data_service import get_pr_data_service

    service = get_pr_data_service()
    result = service.get_review(project_path, prNumber)

    if not result["success"]:
        return JSONResponse(
            status_code=500,
            content=result,
        )
    return result


@project_router.delete("/prs/{prNumber}/review")
async def delete_pr_review(projectId: str, prNumber: int):
    """Delete a stored PR review result.

    Removes the review result JSON file and updates the index.
    """
    project_path = _resolve_project_path(projectId)
    if not project_path:
        return JSONResponse(
            status_code=404,
            content={"success": False, "error": f"Project {projectId} not found"},
        )

    from ..services.pr_data_service import get_pr_data_service

    service = get_pr_data_service()
    result = service.delete_review(project_path, prNumber)

    if not result["success"]:
        return JSONResponse(
            status_code=500,
            content=result,
        )
    return result


@project_router.post("/prs/{prNumber}/post-review")
async def post_pr_review_to_github(
    projectId: str,
    prNumber: int,
    request: PostPRReviewRequest | None = None,
):
    """Post review findings as GitHub review comments.

    Reads the stored review result, filters by selectedFindingIds if provided,
    and posts each finding as a file-level review comment via gh CLI.
    """
    project_path = _resolve_project_path(projectId)
    if not project_path:
        return JSONResponse(
            status_code=404,
            content={"success": False, "error": f"Project {projectId} not found"},
        )

    from ..services.pr_data_service import get_pr_data_service

    service = get_pr_data_service()
    selected_ids = request.selectedFindingIds if request else None
    result = service.post_review_to_github(
        project_path, prNumber, selected_finding_ids=selected_ids
    )

    if not result["success"]:
        # Determine appropriate status code based on error
        error_msg = result.get("error", "")
        if "No review found" in error_msg:
            status_code = 404
        elif "No findings to post" in error_msg:
            status_code = 400
        elif "Failed to read" in error_msg:
            status_code = 500
        else:
            status_code = 500
        return JSONResponse(status_code=status_code, content=result)

    return result


@project_router.post("/prs/{prNumber}/comment")
async def post_pr_comment(
    projectId: str,
    prNumber: int,
    request: PostPRCommentRequest,
):
    """Post a general comment on a PR via gh pr comment."""
    project_path = _resolve_project_path(projectId)
    if not project_path:
        return JSONResponse(
            status_code=404,
            content={"success": False, "error": f"Project {projectId} not found"},
        )

    if _use_provider_api(projectId):
        try:
            provider = _get_project_provider(projectId)
            comment_id = await provider.add_comment(prNumber, request.body)
            return {"success": True, "data": {"commentId": comment_id}}
        except Exception as e:
            return JSONResponse(
                status_code=500,
                content={
                    "success": False,
                    "error": client_error(logger, "post pr comment failed", e),
                },
            )

    from ..services.pr_data_service import get_pr_data_service

    service = get_pr_data_service()
    result = service.post_comment(project_path, prNumber, request.body)

    if not result["success"]:
        error_msg = result.get("error", "")
        status_code = 400 if "cannot be empty" in error_msg else 500
        return JSONResponse(status_code=status_code, content=result)

    return result


@project_router.post("/prs/{prNumber}/approve")
async def approve_pr(
    projectId: str,
    prNumber: int,
    request: PostPRCommentRequest | None = None,
):
    """Approve a PR via gh pr review --approve."""
    project_path = _resolve_project_path(projectId)
    if not project_path:
        return JSONResponse(
            status_code=404,
            content={"success": False, "error": f"Project {projectId} not found"},
        )

    if _use_provider_api(projectId):
        try:
            provider = _get_project_provider(projectId)
            from runners.github.providers.protocol import ReviewData

            review = ReviewData(
                pr_number=prNumber,
                event="approve",
                body=request.body if request else "Approved",
            )
            await provider.post_review(prNumber, review)
            return {"success": True}
        except Exception as e:
            return JSONResponse(
                status_code=500,
                content={
                    "success": False,
                    "error": client_error(logger, "approve pr failed", e),
                },
            )

    from ..services.pr_data_service import get_pr_data_service

    service = get_pr_data_service()
    body = request.body if request else ""
    result = service.approve_pr(project_path, prNumber, body=body)

    if not result["success"]:
        return JSONResponse(status_code=500, content=result)

    return result


def _branch_tasks(
    project_id: str, path: FilePath, branch: str, repos: set[str]
) -> list[FilePath]:
    """The spec folders that own *branch* on this repository (#2385).

    409 when a folder of this repository cannot be searched.
    """
    projects = load_projects()
    mine = {**projects.get(project_id, {}), "path": str(path)}
    owners: list[FilePath] = []
    for pid, project in {**projects, project_id: mine}.items():
        if project.get("org_id") != mine.get("org_id"):
            continue
        root = FilePath(project["path"])
        unreadable = False
        found: list[FilePath] = []
        try:
            specs = list((root / ".aifactory" / "specs").iterdir())
        except FileNotFoundError:
            continue
        except OSError:
            specs, unreadable = [], True
        try:
            found = [d for d in specs if _is_task_branch(root, d, branch)]
        except OSError:
            unreadable = True
        if (found or unreadable) and (
            pid == project_id
            or _same_repo(project, mine)
            or _bound_github_repo(project) in repos
        ):
            if unreadable:
                raise HTTPException(
                    409, "cannot check for a paused task: its folder cannot be read"
                )
            owners += found
    return owners


def _require_all_unpaused(owners: list[FilePath]) -> None:
    for spec_dir in owners:
        require_unpaused(spec_dir)


def _is_task_branch(root: FilePath, spec_dir: FilePath, branch: str) -> bool:
    """Recorded evidence first; the spec-id suffix only when there is none."""
    try:
        meta = json.loads((spec_dir / "task_metadata.json").read_text())
    except (OSError, ValueError):
        meta = {}
    meta = meta if isinstance(meta, dict) else {}
    source = meta.get("source_branch")
    recorded = {
        b
        for b in (recorded_branch(root, spec_dir.name), source)
        if b and isinstance(b, str)
    }
    if branch in recorded:
        return True
    checkout = task_repo_dir(root, spec_dir.name)
    if (
        checkout
        and branch not in ("", "HEAD", "main", "master")
        and branch != meta.get("base_branch")
        and current_branch(checkout) == branch != current_branch(root)
    ):
        return True
    return not recorded and branch.rsplit("/", 1)[-1] == spec_dir.name


def _same_repo(a: dict[str, Any], b: dict[str, Any]) -> bool:
    if repo := _bound_github_repo(a):
        return repo == _bound_github_repo(b)
    sa, sb = a.get("settings") or {}, b.get("settings") or {}
    keys = ("gitProvider", "gitRepo", "gitUrl", "gitBaseUrl", "gitOrg", "gitProject")
    return bool(sa.get("gitRepo")) and all(sa.get(k) == sb.get(k) for k in keys)


async def _pr_head_branch(
    project_id: str, path: FilePath, number: int
) -> tuple[str, set[str], Any]:
    """The head branch, the GitHub repositories the pull request names, and the
    provider that read it (``None`` for ``gh``)."""
    repos: set[str] = set()
    provider = None
    try:
        if _use_provider_api(project_id):
            provider = _get_project_provider(project_id)
            head = (await provider.fetch_pr(number)).source_branch
        else:
            seen = run_gh_command(
                [
                    "pr",
                    "view",
                    str(number),
                    "--json",
                    "headRefName,headRepository,headRepositoryOwner,url",
                ],
                cwd=str(path),
            )
            data = json.loads(seen["output"])
            head = data["headRefName"]
            source = data.get("headRepository") or {}
            owner = data.get("headRepositoryOwner") or {}
            repos = {
                _github_repo_identity(f"{owner.get('login')}/{source.get('name')}"),
                _github_repo_identity(str(data.get("url", "")).split("/pull/")[0]),
            } - {""}
    except Exception as exc:  # unknown owner: the merge is refused
        logger.warning("merge pr: head lookup failed", exc_info=True)
        raise HTTPException(
            409, "cannot check for a paused task: pull request lookup failed"
        ) from exc
    if not head:
        raise HTTPException(
            409, "cannot check for a paused task: pull request lookup failed"
        )
    return head, repos, provider


@project_router.post(
    "/prs/{prNumber}/merge",
    dependencies=[Depends(require_project_access("admin"))],
)
async def merge_pr(
    projectId: str,
    prNumber: int,
    request: MergePRRequest | None = None,
):
    """Merge a PR with configurable merge method (merge/squash/rebase)."""
    project_path = _resolve_project_path(projectId)
    if not project_path:
        return JSONResponse(
            status_code=404,
            content={"success": False, "error": f"Project {projectId} not found"},
        )

    method = request.mergeMethod if request else "squash"
    if not _use_provider_api(projectId) and method not in (
        "merge",
        "squash",
        "rebase",
    ):
        error = f"Invalid merge method: {method}. Must be one of: merge, squash, rebase"
        return JSONResponse(status_code=400, content={"success": False, "error": error})

    head, repos, provider = await _pr_head_branch(projectId, project_path, prNumber)
    owners = await asyncio.to_thread(
        _branch_tasks, projectId, project_path, head, repos
    )
    check = partial(_require_all_unpaused, owners)
    check()

    if provider is not None:
        try:
            merge_method = request.mergeMethod if request else "squash"
            read = provider.fetch_pr

            async def read_then_check(number: int) -> Any:
                pr = await read(number)
                check()
                return pr

            provider.fetch_pr = read_then_check
            success = await provider.merge_pr(prNumber, merge_method=merge_method)
            return (
                {"success": True}
                if success
                else JSONResponse(
                    status_code=500,
                    content={"success": False, "error": "Failed to merge PR"},
                )
            )
        except HTTPException:
            raise
        except Exception as e:
            return JSONResponse(
                status_code=500,
                content={
                    "success": False,
                    "error": client_error(logger, "merge pr failed", e),
                },
            )

    from ..services.pr_data_service import get_pr_data_service

    service = get_pr_data_service()
    merge_method = request.mergeMethod if request else "squash"
    result = service.merge_pr(
        project_path, prNumber, method=merge_method, before_run=check
    )

    if not result["success"]:
        error_msg = result.get("error", "")
        status_code = 400 if "Invalid merge method" in error_msg else 500
        return JSONResponse(status_code=status_code, content=result)

    return result


@project_router.post("/prs/{prNumber}/assign")
async def assign_pr(
    projectId: str,
    prNumber: int,
    request: AssignPRRequest,
):
    """Assign a user to a PR via gh pr edit --add-assignee."""
    project_path = _resolve_project_path(projectId)
    if not project_path:
        return JSONResponse(
            status_code=404,
            content={"success": False, "error": f"Project {projectId} not found"},
        )

    from ..services.pr_data_service import get_pr_data_service

    service = get_pr_data_service()
    result = service.assign_pr(project_path, prNumber, request.username)

    if not result["success"]:
        error_msg = result.get("error", "")
        status_code = 400 if "cannot be empty" in error_msg else 500
        return JSONResponse(status_code=status_code, content=result)

    return result


@project_router.post("/prs/{prNumber}/cancel")
async def cancel_pr_review(
    projectId: str,
    prNumber: int,
):
    """Cancel an ongoing PR review process."""
    project_path = _resolve_project_path(projectId)
    if not project_path:
        return JSONResponse(
            status_code=404,
            content={"success": False, "error": f"Project {projectId} not found"},
        )

    from ..services.pr_review_service import get_pr_review_service

    service = get_pr_review_service()

    if not service.is_running(projectId, prNumber):
        return {
            "success": True,
            "data": {"cancelled": False, "reason": "No review is running"},
        }

    cancelled = await service.cancel_review(projectId, prNumber)

    if not cancelled:
        return JSONResponse(
            status_code=500,
            content={"success": False, "error": "Failed to cancel review"},
        )

    return {"success": True, "data": {"cancelled": True}}


@project_router.get("/prs/{prNumber}/new-commits")
async def check_pr_new_commits(projectId: str, prNumber: int):
    """Check if there are new commits since the last review.

    Compares the reviewed_commit_sha stored in the review result JSON against
    the current HEAD SHA of the PR (fetched via gh pr view).

    Returns NewCommitsCheck: hasNewCommits, newCommitCount,
    lastReviewedCommit, currentHeadCommit.
    """
    project_path = _resolve_project_path(projectId)
    if not project_path:
        return JSONResponse(
            status_code=404,
            content={"success": False, "error": f"Project {projectId} not found"},
        )

    from ..services.pr_data_service import get_pr_data_service

    service = get_pr_data_service()
    return service.check_new_commits(project_path, prNumber)


@project_router.get("/prs/{prNumber}/logs")
async def get_pr_review_logs(projectId: str, prNumber: int):
    """Get PR review execution logs.

    Reads phase-level review logs from the project's
    .aifactory/github/pr/review_{prNumber}_logs.json file.

    Returns PRLogs data with per-phase timing and entries, or null
    if no logs are available.
    """
    project_path = _resolve_project_path(projectId)
    if not project_path:
        return JSONResponse(
            status_code=404,
            content={"success": False, "error": f"Project {projectId} not found"},
        )

    from ..services.pr_data_service import get_pr_data_service

    service = get_pr_data_service()
    result = service.get_review_logs(project_path, prNumber)

    if not result["success"]:
        return JSONResponse(
            status_code=500,
            content=result,
        )
    return result


@project_router.post(
    "/releases",
    dependencies=[Depends(require_project_access("admin"))],
)
@honest_status
async def create_github_release(projectId: str, request: CreateReleaseRequest):
    """Create a GitHub release."""
    project_path = _resolve_project_path(projectId)
    if not project_path:
        return {"success": False, "error": f"Project {projectId} not found"}

    args = [
        "release",
        "create",
        request.version,
        "--title",
        request.version,
        "--notes",
        request.releaseNotes,
    ]
    if request.draft:
        args.append("--draft")
    if request.prerelease:
        args.append("--prerelease")

    result = run_gh_command(args, cwd=str(project_path))
    if not result["success"]:
        return {
            "success": False,
            "error": result.get("error", "Failed to create release"),
        }

    # gh release create outputs the release URL
    release_url = result.get("output", "")
    return {"success": True, "data": {"url": release_url}}


@router.get("/features")
async def get_github_features():
    """Return server-side GitHub feature flags visible to the frontend.

    Currently exposes:
    - ``copilot_dispatch_enabled``: whether AIFACTORY_COPILOT_DISPATCH_ENABLED is set,
      used to gate the Copilot dispatch toggle in the task creation UI.
    """
    return {
        "success": True,
        "data": {
            "copilot_dispatch_enabled": os.environ.get(
                "AIFACTORY_COPILOT_DISPATCH_ENABLED", ""
            ).lower()
            in ("1", "true", "yes"),
        },
    }


@router.get("/models", dependencies=[Depends(require_deployment_admin)])
async def list_github_models():
    """Return the GitHub Models catalog.

    Calls the public catalog endpoint (no auth required for the listing).
    The caller needs ``GITHUB_TOKEN`` with ``models:read`` only when making
    inference requests, not for fetching the catalog.

    Returns the raw catalog JSON from models.github.ai.  The frontend uses
    this to populate the 'GitHub Models' group in the provider dropdown.
    """
    result = run_gh_command(["api", "https://models.github.ai/catalog/models"])
    if not result["success"]:
        return JSONResponse(
            status_code=502,
            content={
                "success": False,
                "error": result.get("error", "Failed to fetch GitHub Models catalog"),
            },
        )
    try:
        catalog = json.loads(result["output"])
        return {"success": True, "data": catalog}
    except json.JSONDecodeError:
        return JSONResponse(
            status_code=502,
            content={
                "success": False,
                "error": "Invalid JSON from GitHub Models catalog",
            },
        )


@router.get("/fork-info", dependencies=[Depends(_github_fork_info_viewer)])
@honest_status
async def get_fork_info(
    project_path: str = Query(..., description="Absolute path to the project"),
):
    """Detect if repo is a fork and return origin + upstream info."""
    path = within_roots(project_path, browse_roots(), "browsable directories")
    result = await asyncio.to_thread(
        run_gh_command,
        ["repo", "view", "--json", "nameWithOwner,parent,isFork,defaultBranchRef"],
        cwd=str(path),
    )
    if not result["success"]:
        return {"success": False, "error": result.get("error")}

    try:
        data = json.loads(result["output"])
    except (json.JSONDecodeError, TypeError):
        return {"success": False, "error": "Failed to parse repository info"}

    info = {
        "isFork": data.get("isFork", False),
        "origin": data.get("nameWithOwner"),
        "defaultBranch": data.get("defaultBranchRef", {}).get("name", "main"),
    }
    if info["isFork"] and data.get("parent"):
        parent = data["parent"]
        info["upstream"] = parent.get("nameWithOwner")
        info["upstreamDefaultBranch"] = parent.get("defaultBranchRef", {}).get(
            "name", "main"
        )

    return {"success": True, "data": info}
