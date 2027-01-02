"""
PR-creation route (push the worktree branch and open a GitHub/provider Pull Request).

Extracted verbatim from ``routes/tasks.py`` (issue #556) as a behavior-preserving
sub-router. The endpoint is mounted onto the tasks router via ``include_router``
so the public path and request/response shapes are unchanged:

    POST /{task_id}/worktree/create-pr

The handler depends only on already-extractable collaborators -- ``load_projects``
from ``server.project_registry``,
``require_task_access`` from ``routes/project_authz``, and the ``_get_project_provider``
/ ``_use_provider_api`` / ``run_gh_command`` helpers from ``routes/github`` (imported
lazily inside the handler). None of those modules import this one, so lifting the
cluster out cannot create a circular import.

The request model ``CreatePRFromTaskOptions`` and the ``create_pr_from_task`` handler
historically lived in ``routes/tasks.py`` and are re-exported there for backward
compatibility (``mcp_stdio/router.py`` imports them from ``..routes.tasks``).
"""

import asyncio
import json
import logging
import subprocess
from collections.abc import Callable
from contextlib import suppress
from functools import partial
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from server.error_ref import client_error
from server.project_registry import load_projects, org_id_for_path
from server.services import branch_delivery, github_app, merger, qa_gate
from server.services.approval import find_pr, merged_pr_gap
from server.services.audit_service import ACTION_TASK_CREATE_PR, audit_task_route
from server.services.build_backend import task_repo_dir
from server.services.http_verdict import honest_status
from server.services.pr_endgame import _default_runner
from server.services.question_guards import require_unpaused
from server.services.task_branch import resolve_task_branch_fetching
from server.specpath import safe_spec_component
from server.utils.subprocess_env import (
    child_env,
    lfs_upload,
    project_github_env,
)

from .project_authz import require_task_access

logger = logging.getLogger(__name__)

router = APIRouter()


def _upload_and_push(
    worktree_path: str,
    branch: str,
    push_cmd: list[str],
    check: Callable[[], None] = lambda: None,
) -> subprocess.CompletedProcess[str] | str:
    """Upload LFS objects, then push: the push result, or a client-safe LFS error.

    Blocking (the upload may take ``LFS_UPLOAD_TIMEOUT``): run it in a thread.
    Hooks are off (#1680), so the upload is explicit (#1690, #1721).
    """
    with project_github_env(worktree_path, child_env()) as env:

        def run(argv: list[str], timeout: int) -> tuple[int, str, str]:
            check()  # the upload publishes too, after a few probes
            p = subprocess.run(  # noqa: S603, PLW1510
                argv,
                cwd=worktree_path,
                capture_output=True,
                text=True,
                timeout=timeout,
                env=env,
            )
            return p.returncode, p.stdout, p.stderr

        err = lfs_upload(run, branch)
        if err:
            return client_error(logger, "Failed to push LFS objects", err)
        check()
        return subprocess.run(  # noqa: S603, PLW1510
            push_cmd,
            cwd=worktree_path,
            capture_output=True,
            text=True,
            timeout=60,
            env=env,
        )


def _resolve_task_ref_sha(
    worktree_path: Path | None, project_path: Path, branch: str
) -> str | None:
    roots = [r for r in (worktree_path, project_path) if r is not None and r.exists()]
    for root in roots:
        sha = merger.resolve_task_head(root, branch, _default_runner)
        if sha:
            return sha
    return None


def _existing_open_pr_head(
    existing: tuple[Any, ...],
    project_path: Path,
    target_repo: str | None,
    run_gh_command: Any,
) -> str | None:
    head_index = 3
    if len(existing) > head_index:
        head = existing[head_index]
        if isinstance(head, str) and head.strip():
            return head.strip()
    view_args = ["pr", "view", str(existing[0]), "--json", "headRefOid"]
    if target_repo:
        view_args.extend(["--repo", target_repo])
    viewed = run_gh_command(view_args, cwd=str(project_path))
    if viewed.get("success"):
        with suppress(ValueError, TypeError):
            data = json.loads(viewed.get("output") or "{}")
            if isinstance(data, dict):
                oid = data.get("headRefOid")
                if isinstance(oid, str) and oid.strip():
                    return oid.strip()
    return None


class CreatePRFromTaskOptions(BaseModel):
    title: str | None = None
    body: str | None = None
    draft: bool = False
    baseBranch: str | None = None
    targetRepo: str | None = None  # "owner/repo" for cross-fork PRs


@router.post("/{task_id}/worktree/create-pr")
@honest_status
@audit_task_route(ACTION_TASK_CREATE_PR)
async def create_pr_from_task(
    task_id: str,
    options: CreatePRFromTaskOptions = None,
    _access: dict = Depends(require_task_access("member")),
):
    """
    Push the worktree branch and create a GitHub Pull Request.
    Does NOT delete the worktree or branch after PR creation.

    If an open or already-merged PR exists for the task branch, it is returned
    (``existing: true``) without pushing, so calling this again is safe and
    works after the worktree was cleaned up (CFactory#457). A merged PR that
    lacks newer commits on the branch is not returned: a new one is opened
    (#2502).
    """

    if options is None:
        options = CreatePRFromTaskOptions()

    # Parse task_id to get spec_id
    # task_id could be "project_id:spec_id" or just "spec_id"
    if ":" in task_id:
        project_id, spec_id = task_id.split(":", 1)
        # Barrier BEFORE spec_id reaches any path expression (#1056). Path
        # joins collapse traversal silently, so validating after is too late.
        try:
            spec_id = safe_spec_component(spec_id)
        except ValueError:
            return {
                "success": False,
                "error": "Task ID must include project ID (format: project_id:spec_id)",
            }
        # Look up project path
        projects_data = load_projects()
        if not projects_data:
            return {"success": False, "error": "Projects file not found"}

        # Handle dict format where keys are project IDs
        if isinstance(projects_data, dict):
            project = projects_data.get(project_id)
            if not project:
                return {"success": False, "error": f"Project not found: {project_id}"}
            project_path = Path(project["path"])
        else:
            # Handle list format where each item has an "id" field
            project = None
            for p in projects_data:
                if isinstance(p, dict) and p.get("id") == project_id:
                    project = p
                    break
            if not project:
                return {"success": False, "error": f"Project not found: {project_id}"}
            project_path = Path(project["path"])
    else:
        return {
            "success": False,
            "error": "Task ID must include project ID (format: project_id:spec_id)",
        }

    spec_dir = project_path / ".aifactory" / "specs" / spec_id
    if not spec_dir.exists():
        return {"success": False, "error": f"Task {task_id} not found"}
    require_unpaused(spec_dir)
    if github_app.multi_installation():  # fill the token cache off the loop (#1700)
        await github_app.warm_org_token(org_id_for_path(project_path))

    # #2666: a build that could not push left its branch with the server. It goes
    # to GitHub first, after the same two checks as any push here.
    def refused(sha: str) -> str | None:
        require_unpaused(spec_dir)
        reason = qa_gate.check(spec_dir, sha)
        return f"Independent QA review gate failed ({reason})" if reason else None

    problem = await asyncio.to_thread(
        branch_delivery.deliver_kept, project_path, spec_dir, spec_id, refused
    )
    if problem:
        return {
            "success": False,
            "error": problem,
            "reason": "branch_push_failed",
        }

    # The repo to push from: the linked task worktree when the in-pod backend
    # built there, else the kubejob build clone (#1467 moved it to
    # worktrees/builds so it stops clobbering the worktree).
    worktree_path = task_repo_dir(project_path, spec_id)
    # CFactory#457: a missing worktree only blocks the PUSH below. Returning an
    # existing PR, and resolving the branch (#1073), need no worktree, so the
    # refusal moves down to where it is actually true.
    expected_worktree = project_path / ".aifactory" / "worktrees" / "tasks" / spec_id

    # Base branch first: resolving the task branch needs to know which branch
    # does NOT count as one.
    base_branch = options.baseBranch
    if not base_branch:
        try:
            result = subprocess.run(
                ["git", "rev-parse", "--abbrev-ref", "HEAD"],
                cwd=project_path,
                capture_output=True,
                text=True,
                check=True,
                env=child_env(),
            )
            base_branch = result.stdout.strip()
        except subprocess.CalledProcessError:
            base_branch = "main"

    # #1073: do NOT read the worktree's HEAD and call it the task branch. Under
    # the kubejob build backend the build runs in a separate pod and pushes; the
    # control plane's worktree is never switched off the base branch, so that
    # read yielded "main" and this endpoint asked GitHub to open main -> main.
    # CFactory#457: fetch origin and retry on a miss -- a kubejob build pushed
    # the branch from its own pod, and this checkout may never have seen it.
    worktree_branch, branch_error = resolve_task_branch_fetching(
        worktree_path=worktree_path or expected_worktree,
        project_path=project_path,
        spec_id=spec_id,
        base_branch=base_branch,
    )
    if not worktree_branch:
        if worktree_path is None:
            return {"success": False, "error": "No worktree found for this task"}
        return {
            "success": False,
            "error": f"Could not determine task branch: {branch_error}",
        }

    # CFactory#457: an open (or already merged) PR for this branch IS the
    # result. Hand it back instead of rebasing and pushing under it and then
    # failing on "a pull request ... already exists" -- which stopped the
    # cockpit's Approve before its merge step. A CLOSED PR falls through: a
    # fresh PR is a legitimate outcome.
    # Lazy import: see the module docstring (routes/github).
    from .github import _get_project_provider, _use_provider_api, run_gh_command

    # find_pr speaks gh; on GitLab/Azure DevOps it would ask the wrong remote.
    is_github = not _use_provider_api(project_id)
    if not is_github:
        with suppress(Exception):  # unknown provider: keep today's path
            ptype = _get_project_provider(project_id).provider_type
            is_github = getattr(ptype, "value", str(ptype)) == "github"
    if is_github:
        existing = find_pr(project_path, worktree_branch, options.targetRepo)
        gap = None
        if existing and existing[1] == "MERGED":
            gap = await asyncio.to_thread(
                merged_pr_gap,
                project_path,
                spec_id,
                worktree_branch,
                existing[0],
                existing[3],
            )
            # Newer commits fall through to a new pull request (#2502).
            if gap and not gap[0]:
                return {"success": False, "error": gap[1]}
            if gap and worktree_path is None:
                return {
                    "success": False,
                    "error": f"pull request #{existing[0]} was merged, but newer "
                    f"commits on {worktree_branch} are not merged. This task has no "
                    "worktree: push the branch if needed and open the pull request "
                    "on GitHub",
                }
        if existing and existing[1] in {"OPEN", "MERGED"} and not gap:
            if existing[1] == "OPEN":
                open_head = _existing_open_pr_head(
                    existing,
                    project_path,
                    options.targetRepo,
                    run_gh_command,
                )
                gate_reason = await asyncio.to_thread(
                    qa_gate.check, spec_dir, open_head
                )
                if gate_reason is not None:
                    return {
                        "success": False,
                        "error": f"Independent QA review gate failed ({gate_reason})",
                        "reason": gate_reason,
                    }
            return {
                "success": True,
                "data": {
                    "prUrl": existing[2],
                    "prNumber": existing[0],
                    "branch": worktree_branch,
                    "baseBranch": base_branch,
                    "existing": True,
                },
            }

    if worktree_path is None:
        return {"success": False, "error": "No worktree found for this task"}

    # Fetch latest base branch from remote
    try:
        with project_github_env(worktree_path, child_env()) as env:
            subprocess.run(
                ["git", "fetch", "origin", base_branch],
                cwd=worktree_path,
                capture_output=True,
                text=True,
                timeout=30,
                env=env,
            )
    except Exception:
        pass  # Non-fatal — push the reviewed head as-is

    # #1459: same failure as #959/PR #962, on the other door. Under the
    # kubejob/packed build backend the build ran in a k8s Job on an ephemeral
    # /work and pushed its branch to origin from there; THIS control-plane
    # worktree stayed on the base branch and has no local ref for that branch,
    # so the push below fails "src refspec <branch> does not match any" and no
    # PR opens. Fetch the branch into a local ref first, exactly as
    # services/pr_endgame.create_pr does. Fail-safe: on the co-mount path (the
    # branch is already local, possibly checked out here) git declines and the
    # fetch is a harmless no-op — we log and fall through to the existing
    # behaviour.
    try:
        with project_github_env(worktree_path, child_env()) as env:
            fetch_result = subprocess.run(  # noqa: S603, ASYNC221, PLW1510
                ["git", "fetch", "origin", f"{worktree_branch}:{worktree_branch}"],  # noqa: S607
                cwd=worktree_path,
                capture_output=True,
                text=True,
                timeout=60,
                env=env,
            )
        if fetch_result.returncode != 0:
            logger.info(
                "fetch of %s from origin skipped (%s) - branch may be local "
                "already or not yet on origin",
                worktree_branch,
                (fetch_result.stderr or fetch_result.stdout).strip()[:200],
            )
    except (subprocess.SubprocessError, OSError) as exc:
        logger.info("fetch of %s from origin skipped: %s", worktree_branch, exc)

    try:
        task_ref_sha = _resolve_task_ref_sha(
            worktree_path, project_path, worktree_branch
        )
    except merger._SkipTask as skip:  # local and origin diverged: push nothing
        return {"success": False, "error": skip.reason}
    gate_reason = await asyncio.to_thread(qa_gate.check, spec_dir, task_ref_sha)
    if gate_reason is not None:
        return {
            "success": False,
            "error": f"Independent QA review gate failed ({gate_reason})",
            "reason": gate_reason,
        }

    # Push the reviewed branch head without rewriting its history.
    push_cmd = ["git", "push", "-u", "origin", worktree_branch]
    try:
        pushed = await asyncio.to_thread(
            _upload_and_push,
            str(worktree_path),
            worktree_branch,
            push_cmd,
            partial(require_unpaused, spec_dir),
        )
        if isinstance(pushed, str):
            return {"success": False, "error": pushed}
        result = pushed
        if result.returncode != 0:
            return {
                "success": False,
                "error": f"Failed to push branch: {result.stderr.strip()}",
            }
    except HTTPException:
        raise
    except subprocess.TimeoutExpired:
        return {"success": False, "error": "Push timed out"}
    except Exception as e:
        return {
            "success": False,
            "error": client_error(logger, "Failed to push branch", e),
        }

    # Load task title/description for PR defaults
    pr_title = options.title
    pr_body = options.body

    if not pr_title or not pr_body:
        # Try requirements.json first
        req_file = spec_dir / "requirements.json"
        spec_file = spec_dir / "spec.md"

        if req_file.exists():
            try:
                reqs = json.loads(req_file.read_text())
                if not pr_title:
                    pr_title = reqs.get("title") or reqs.get("taskTitle") or task_id
                if not pr_body:
                    pr_body = (
                        reqs.get("description") or reqs.get("taskDescription") or ""
                    )
            except (json.JSONDecodeError, KeyError) as exc:
                logger.warning(
                    "Could not read requirements.json for PR title/body defaults: %s",
                    exc,
                )

        if not pr_title:
            pr_title = task_id
        if not pr_body and spec_file.exists():
            try:
                pr_body = spec_file.read_text()[:2000]
            except Exception:
                pr_body = ""

    # Route PR creation through the configured git provider. When the project
    # is on GitLab or Azure DevOps the gh CLI path can't open the PR (we
    # pushed to the GitLab `origin`, not to a GitHub remote). Only fall back
    # to `gh pr create` when the project is actually a GitHub project.
    if _use_provider_api(project_id):
        try:
            provider = _get_project_provider(project_id)
            provider_type_value = getattr(
                provider.provider_type, "value", str(provider.provider_type)
            )
            if provider_type_value == "github":
                # The provider abstraction picks GitHub when a custom token is
                # configured; the gh CLI path below already handles GitHub, so
                # let it run.
                pass
            else:
                require_unpaused(spec_dir)
                created = await provider.create_pr(
                    source_branch=worktree_branch,
                    target_branch=base_branch,
                    title=pr_title,
                    body=pr_body or "",
                    draft=bool(options.draft),
                )
                return {
                    "success": True,
                    "data": {
                        "prUrl": created.get("web_url") or "",
                        "prNumber": created.get("number"),
                        "branch": worktree_branch,
                        "baseBranch": base_branch,
                        "provider": provider_type_value,
                    },
                }
        except HTTPException:
            raise
        except AttributeError:
            # Provider hasn't implemented create_pr yet — surface a clear error
            # instead of silently falling through to gh CLI (which would hit
            # the wrong remote and produce GraphQL noise).
            return {
                "success": False,
                "error": f"Provider {provider_type_value!r} does not support PR creation yet",
            }
        except Exception as exc:
            return {
                "success": False,
                "error": client_error(logger, "Failed to create PR", exc),
            }

    # Create the PR using gh CLI (GitHub-only path)
    head_ref = worktree_branch
    gh_args = [
        "pr",
        "create",
        "--head",
        head_ref,
        "--base",
        base_branch,
        "--title",
        pr_title,
        "--body",
        pr_body or "",
    ]

    if options.targetRepo:
        # Cross-fork PR: need owner:branch format for --head
        try:
            origin_url_result = subprocess.run(
                ["git", "remote", "get-url", "origin"],
                cwd=str(worktree_path),
                capture_output=True,
                text=True,
                timeout=5,
                env=child_env(),
            )
            if origin_url_result.returncode == 0:
                import re as _re

                m = _re.search(
                    r"[:/]([^/]+)/[^/]+?(?:\.git)?$", origin_url_result.stdout.strip()
                )
                if m:
                    fork_owner = m.group(1)
                    # Update --head to owner:branch format required by gh for cross-repo PRs
                    head_idx = gh_args.index("--head") + 1
                    gh_args[head_idx] = f"{fork_owner}:{worktree_branch}"
        except Exception:
            pass  # Fall back to plain branch name
        gh_args.extend(["--repo", options.targetRepo])

    if options.draft:
        gh_args.append("--draft")

    gh_result = run_gh_command(
        gh_args,
        cwd=str(project_path),
        before_run=partial(require_unpaused, spec_dir),
    )

    if not gh_result["success"]:
        return {
            "success": False,
            "error": f"Failed to create PR: {gh_result.get('error', 'unknown error')}",
        }

    # Parse PR URL from output
    pr_url = gh_result.get("output", "").strip()
    pr_number = None
    if pr_url:
        # gh pr create outputs the PR URL, extract number from it
        import re as _re

        match = _re.search(r"/pull/(\d+)", pr_url)
        if match:
            pr_number = int(match.group(1))

    return {
        "success": True,
        "data": {
            "prUrl": pr_url,
            "prNumber": pr_number,
            "branch": worktree_branch,
            "baseBranch": base_branch,
        },
    }
