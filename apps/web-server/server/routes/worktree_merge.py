"""
Worktree merge / conflict-resolution routes.

Extracted verbatim from ``routes/tasks.py`` (issue #649, epic #154) as a
behavior-preserving sub-router. The endpoints are mounted onto the tasks router
via ``include_router`` so the public paths and request/response shapes are
unchanged:

    GET  /{task_id}/worktree/merge-preview
    POST /{task_id}/worktree/resolve-conflicts
    POST /{task_id}/worktree/resolve-uncommitted
    POST /{task_id}/worktree/resolve-git-merge
    POST /{task_id}/worktree/abort-merge
    POST /{task_id}/worktree/merge
    GET  /{task_id}/worktree/status
    GET  /{task_id}/worktree/diff
    POST /{task_id}/worktree/discard

The handlers depend only on ``load_projects`` from ``server.project_registry``
and ``require_task_access`` from ``routes/project_authz``. The
``conflict_service`` collaborator is imported lazily inside the handlers, exactly
as it was in ``tasks.py``.

The request models ``WorktreeMergeOptions`` / ``ConflictResolveOptions`` and the
handlers ``merge_worktree`` / ``get_worktree_diff`` historically lived in
``routes/tasks.py`` and are re-exported there for backward compatibility
(``mcp_stdio/router.py`` imports them from ``..routes.tasks``).
"""

import asyncio
import logging
import os
import shutil
import stat
import subprocess
import tempfile
import uuid
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

from factory_common.logsafe import sanitize_log
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from server.error_ref import client_error
from server.project_registry import load_projects
from server.services.approval import approved, merge_pull_request
from server.services.audit_service import ACTION_TASK_MERGE, audit_task_route
from server.services.http_verdict import honest_status
from server.services.question_guards import require_unpaused
from server.services.task_branch import (
    current_branch,
    resolve_task_branch,
    resolve_task_branch_fetching,
    resolve_work_ref,
)
from server.specpath import safe_spec_component
from server.utils.subprocess_env import child_env, merge_driver_pins

from .project_authz import require_task_access

logger = logging.getLogger(__name__)

router = APIRouter()


_NOT_REGULAR = "it is not a regular file; resolve it by hand"
_CHANGED = "it changed while it was being resolved; nothing was written"


async def _merge_refusal(project_path: Path, ref: str, pins: list[str]) -> str | None:
    """Why merging ``ref`` here could lose local files, or None (#2381)."""
    from core.worktree import WorktreeError, merge_refusal  # noqa: PLC0415

    try:
        reason = await asyncio.to_thread(merge_refusal, project_path, "HEAD", ref, pins)
    except (WorktreeError, OSError, subprocess.SubprocessError) as e:
        return client_error(logger, "Merge refused: cannot read the checkout", e)
    return f"Merge refused: {reason}" if reason else None


def _branch_moved(
    project_path: Path, worktree_path: Path, branch: str, commit: str
) -> str | None:
    """What to tell the user when ``branch`` is not at the merged ``commit``."""

    def git(*args: str) -> subprocess.CompletedProcess[str]:
        cmd = ["git", *args]
        try:
            return subprocess.run(  # noqa: S603 - fixed argv
                cmd,
                cwd=project_path,
                capture_output=True,
                text=True,
                check=False,
                env=child_env(),
            )
        except OSError as e:  # a tip that cannot be read counts as moved
            return subprocess.CompletedProcess(cmd, 1, "", str(e))

    if git("rev-parse", "--verify", f"{branch}^{{commit}}").stdout.strip() == commit:
        return None
    if not worktree_path.exists():  # merging again needs it
        git("worktree", "add", str(worktree_path), branch)
    pending = git("rev-parse", "-q", "--verify", "MERGE_HEAD").returncode == 0
    first = "commit the merge that is open here, then " if pending else ""
    return (
        f"{branch} changed during the merge. What was there before is merged; "
        f"{first}merge again to add the rest."
    )


class WorktreeMergeOptions(BaseModel):
    noCommit: bool | None = False


class ConflictResolveOptions(BaseModel):
    """Options for conflict resolution."""

    useAI: bool = True
    strategy: str | None = None


@router.get("/{task_id}/worktree/merge-preview")
@honest_status
async def get_worktree_merge_preview(  # noqa: PLR0911 - #1832 pins guard
    task_id: str, _access: dict = Depends(require_task_access("viewer"))
):
    """
    Preview what will happen when merging the worktree.
    Returns conflict info and files that will be merged.
    """
    import subprocess

    # Accept both id shapes like the sibling endpoints: "project:spec" or bare.
    if ":" in task_id:
        task_id = task_id.split(":", 1)[1]
    # Barrier BEFORE task_id reaches any path expression (#1056).
    try:
        task_id = safe_spec_component(task_id)
    except ValueError:
        return {"success": False, "error": "Invalid task ID format"}

    # Find the task's spec directory and worktree
    projects_data = load_projects()
    if not projects_data:
        return {"success": False, "error": "No projects configured"}

    # Find the task across all projects
    project_path = None

    # Handle both dict format (id -> project) and list format
    if isinstance(projects_data, dict):
        projects = list(projects_data.values())
    else:
        projects = projects_data

    for project in projects:
        if isinstance(project, str):
            project_path = Path(project)
        else:
            project_path = Path(project.get("path", ""))

        spec_dir = project_path / ".aifactory" / "specs" / task_id

        if spec_dir.exists():
            # Found the task. The implementation plan was parsed here and the
            # result never read; only the spec dir's existence is needed.
            break
    else:
        return {"success": False, "error": f"Task {task_id} not found"}

    # Find the worktree
    worktree_path = project_path / ".aifactory" / "worktrees" / "tasks" / task_id

    if not worktree_path.exists():
        return {"success": False, "error": "No worktree found for this task"}

    # Get the base branch (usually develop or main)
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
        base_branch = "develop"

    # #1082: under the kubejob backend the worktree's HEAD is the BASE branch
    # -- the work lives on the branch the build Job pushed. Previewing the
    # worktree HEAD diffed base...base and reported "nothing to merge, can
    # merge" for every task. Resolve the real task branch and read it through
    # a ref that exists in the project repo (origin/<branch> after a fetch).
    worktree_branch, work_ref, _branch_reason = resolve_work_ref(
        worktree_path=worktree_path,
        project_path=project_path,
        spec_id=task_id,
        base_branch=base_branch,
    )
    if not work_ref:
        # No task branch anywhere (nothing pushed yet, or a subprocess build
        # mid-flight): fall back to the worktree HEAD, the legacy read, which
        # honestly reports "no changes" in that state.
        try:
            result = subprocess.run(
                ["git", "rev-parse", "--abbrev-ref", "HEAD"],
                cwd=worktree_path,
                capture_output=True,
                text=True,
                check=True,
                env=child_env(),
            )
            worktree_branch = result.stdout.strip()
        except subprocess.CalledProcessError:
            return {"success": False, "error": "Could not determine worktree branch"}
        work_ref = worktree_branch

    # Get list of changed files
    try:
        result = subprocess.run(
            [
                "git",
                "diff",
                "--no-ext-diff",
                "--no-textconv",
                "--name-status",
                f"{base_branch}...{work_ref}",
            ],
            cwd=project_path,
            capture_output=True,
            text=True,
            check=True,
            env=child_env(),
        )
        changed_files = []
        for line in result.stdout.strip().split("\n"):
            if line:
                parts = line.split("\t")
                if len(parts) >= 2:
                    status = parts[0]
                    filename = parts[1]
                    changed_files.append(
                        {
                            "path": filename,
                            "status": "added"
                            if status == "A"
                            else "modified"
                            if status == "M"
                            else "deleted"
                            if status == "D"
                            else status,
                        }
                    )
    except subprocess.CalledProcessError:
        changed_files = []

    # Check for potential conflicts using merge-tree (dry run)
    # Git 2.38+ uses new merge-tree format with --write-tree mode by default
    has_conflicts = False
    conflicting_files = []
    try:
        pins = merge_driver_pins(project_path)
    except RuntimeError:
        return {
            "success": False,
            "error": "Merge preview refused: cannot read merge drivers (#1761)",
        }
    try:
        # Use --write-tree explicitly for git 2.38+ behavior
        result = subprocess.run(
            ["git", *pins, "merge-tree", "--write-tree", base_branch, work_ref],
            cwd=project_path,
            capture_output=True,
            text=True,
            env=child_env(),
        )
        # Git 2.38+: Return code 1 means conflicts exist
        # stdout format: "<tree_oid>\nCONFLICT (type): description"
        if result.returncode == 1:
            has_conflicts = True
            # Parse CONFLICT lines to get conflicting files
            for line in result.stdout.split("\n"):
                if line.startswith("CONFLICT"):
                    # Extract filename from "CONFLICT (content): Merge conflict in path/file"
                    if " in " in line:
                        file_path = line.split(" in ")[-1].strip()
                        if file_path:
                            conflicting_files.append(file_path)
        # Fallback: Check for CONFLICT keyword even on return code 0
        # (some edge cases may not set return code correctly)
        elif "CONFLICT" in result.stdout or "CONFLICT" in result.stderr:
            has_conflicts = True
            for line in (result.stdout + result.stderr).split("\n"):
                if line.startswith("CONFLICT") and " in " in line:
                    file_path = line.split(" in ")[-1].strip()
                    if file_path:
                        conflicting_files.append(file_path)
        # Legacy fallback: Check for conflict markers (older git versions < 2.38)
        elif "<<<<<<" in result.stdout:
            has_conflicts = True
    except subprocess.CalledProcessError as e:
        # Command failed - check output for conflict indicators
        output = (e.stdout or "") + (e.stderr or "")
        if "CONFLICT" in output or "<<<<<<" in output:
            has_conflicts = True
            for line in output.split("\n"):
                if line.startswith("CONFLICT") and " in " in line:
                    file_path = line.split(" in ")[-1].strip()
                    if file_path:
                        conflicting_files.append(file_path)

    # Filter out gitignored files from conflict list (e.g. build artifacts)
    if conflicting_files:
        try:
            result = subprocess.run(
                ["git", "check-ignore"] + conflicting_files,
                cwd=project_path,
                capture_output=True,
                text=True,
                env=child_env(),
            )
            ignored = set(result.stdout.strip().splitlines())
            conflicting_files = [f for f in conflicting_files if f not in ignored]
            if not conflicting_files:
                has_conflicts = False
        except Exception:
            pass  # If check-ignore fails, keep the original list

    # Check if there's an active merge in progress (MERGE_HEAD exists)
    # This is different from the merge-tree dry run above - this means a real merge
    # is in progress with unresolved conflict markers in files
    merge_in_progress = False
    merge_head_file = project_path / ".git" / "MERGE_HEAD"
    if merge_head_file.exists():
        merge_in_progress = True

    # Get commit counts
    try:
        result = subprocess.run(
            ["git", "rev-list", "--count", f"{base_branch}..{work_ref}"],
            cwd=project_path,
            capture_output=True,
            text=True,
            check=True,
            env=child_env(),
        )
        commits_ahead = int(result.stdout.strip())
    except (subprocess.CalledProcessError, ValueError):
        commits_ahead = 0

    try:
        result = subprocess.run(
            ["git", "rev-list", "--count", f"{work_ref}..{base_branch}"],
            cwd=project_path,
            capture_output=True,
            text=True,
            check=True,
            env=child_env(),
        )
        commits_behind = int(result.stdout.strip())
    except (subprocess.CalledProcessError, ValueError):
        commits_behind = 0

    # Detect uncommitted changes in the main project that could conflict
    uncommitted_files = []
    uncommitted_conflicting_files = []
    try:
        # Get uncommitted files in main project
        result = subprocess.run(  # noqa: S603 - fixed argv plus config pins
            ["git", *pins, "status", "--porcelain"],
            cwd=project_path,
            capture_output=True,
            text=True,
            check=True,
            env=child_env(),
        )
        # splitlines(), NOT strip().split("\n"): stripping the whole output
        # eats the leading space of the FIRST porcelain line (" M app.py"),
        # shifting the fixed-width XY columns and mangling its filename.
        for line in result.stdout.splitlines():
            if line.strip():
                # Format: "XY filename" or "XY original -> renamed"
                parts = line[3:].split(" -> ")
                filename = parts[-1].strip()  # Use renamed name if present
                if filename:
                    uncommitted_files.append(filename)

        # Get files modified in task branch (for conflict detection)
        if uncommitted_files:
            task_files_result = subprocess.run(
                [
                    "git",
                    "diff",
                    "--no-ext-diff",
                    "--no-textconv",
                    "--name-only",
                    f"{base_branch}...{work_ref}",
                ],
                cwd=project_path,
                capture_output=True,
                text=True,
                env=child_env(),
            )
            if task_files_result.returncode == 0:
                task_files = set(task_files_result.stdout.strip().split("\n"))
                # Find files that overlap (uncommitted in main AND modified in task)
                uncommitted_conflicting_files = list(
                    set(uncommitted_files) & task_files
                )

                # Filter out gitignored files (e.g. build artifacts)
                if uncommitted_conflicting_files:
                    try:
                        ignored_result = subprocess.run(
                            ["git", "check-ignore"] + uncommitted_conflicting_files,
                            cwd=project_path,
                            capture_output=True,
                            text=True,
                            env=child_env(),
                        )
                        ignored = set(ignored_result.stdout.strip().splitlines())
                        uncommitted_conflicting_files = [
                            f for f in uncommitted_conflicting_files if f not in ignored
                        ]
                    except Exception:
                        # Filtering is best-effort and fails toward MORE files
                        # flagged as conflicting, not fewer — safe direction.
                        logger.warning(
                            "git check-ignore failed while filtering uncommitted "
                            "conflicts in %s",
                            sanitize_log(project_path),
                            exc_info=True,
                        )
    except subprocess.CalledProcessError:
        # Non-fatal - continue without uncommitted detection, but this is a
        # preview so log: a swallowed failure here can silently hide a real
        # uncommitted-vs-task conflict from the merge preview.
        logger.warning(
            "uncommitted-conflict detection failed for %s",
            sanitize_log(project_path),
            exc_info=True,
        )

    # Run semantic conflict detection using backend merge system
    semantic_conflicts = []
    semantic_stats = {
        "totalFiles": len(changed_files),
        "conflictFiles": 0,
        "totalConflicts": 0,
        "autoMergeable": 0,
        "aiResolved": 0,
        "humanRequired": 0,
    }

    try:
        from ..services.conflict_service import get_conflict_service

        conflict_service = get_conflict_service(project_path)
        # work_ref is the ref resolve_work_ref already found above. Passing it
        # is what makes the SEMANTIC half of this preview agree with the git
        # half: without it the detector diffed the control-plane worktree, which
        # sits on the base branch, and reported zero conflicts for every task
        # while the file list beside it was correct (#1089).
        semantic_result = await conflict_service.detect_conflicts(
            task_id=task_id,
            worktree_path=worktree_path,
            base_branch=base_branch,
            work_ref=work_ref,
            repo_path=project_path,
        )

        if semantic_result.get("success"):
            semantic_conflicts = semantic_result.get("conflicts", [])
            semantic_stats = semantic_result.get("stats", semantic_stats)

    except Exception as e:
        # Log but don't fail - semantic detection is optional enhancement

        logging.getLogger(__name__).warning(f"Semantic conflict detection failed: {e}")

    # Merge results: combine git conflicts with semantic conflicts
    all_conflicts = semantic_conflicts.copy()

    # Determine overall merge status
    total_conflicts = len(all_conflicts)
    auto_mergeable = sum(1 for c in all_conflicts if c.get("canAutoMerge", False))
    has_any_conflicts = has_conflicts or total_conflicts > 0
    can_merge = not has_conflicts and (
        total_conflicts == 0 or total_conflicts == auto_mergeable
    )

    # Build preview response with all merge information
    preview_data = {
        "files": [f["path"] for f in changed_files],
        "conflicts": all_conflicts,  # Semantic conflicts from merge system
        "summary": {
            "totalFiles": len(changed_files),
            "conflictFiles": semantic_stats.get("conflictFiles", 0),
            "totalConflicts": total_conflicts,
            "autoMergeable": auto_mergeable,
            "aiResolved": semantic_stats.get("aiResolved", 0),
            "humanRequired": total_conflicts - auto_mergeable,
        },
        "gitConflicts": {
            "hasConflicts": has_conflicts,
            "commitsAhead": commits_ahead,
            "commitsBehind": commits_behind,
            "conflictingFiles": conflicting_files,
            "needsRebase": commits_behind > 0,
            "baseBranch": base_branch,
            "specBranch": worktree_branch,
            "mergeInProgress": merge_in_progress,
        },
        "uncommittedChanges": {
            "hasChanges": len(uncommitted_files) > 0,
            "files": uncommitted_files,
            "count": len(uncommitted_files),
            "conflictingFiles": uncommitted_conflicting_files,
            "hasConflicts": len(uncommitted_conflicting_files) > 0,
        }
        if uncommitted_files
        else None,
    }

    return {
        "success": True,
        "data": {
            "canMerge": can_merge,
            "hasConflicts": has_any_conflicts,
            "changedFiles": changed_files,
            "conflicts": all_conflicts,
            "stats": preview_data["summary"],
            "gitConflicts": preview_data["gitConflicts"],
            "worktreeBranch": worktree_branch,
            "baseBranch": base_branch,
            "preview": preview_data,
        },
    }


def _branch_suffix(
    deleted: str | None, identified: str | None, reason: str | None
) -> str:
    """Describe the branch leg of a discard so the prose matches the fields.

    Three distinct outcomes, and only the first is a deletion: the branch was
    deleted, a branch was identified but `git branch -D` refused it, or no task
    branch was found at all. Collapsing the middle case into the first is what
    made the message contradict ``branchDeleted``/``branchReason`` (#1082).
    """
    if deleted:
        return f" and branch {deleted}"
    if identified:
        return f"; branch {identified} was NOT deleted ({reason or 'unknown error'})"
    return "; no task branch identified"


def _nothing_to_commit(commit: subprocess.CompletedProcess[str]) -> bool:
    """Did ``git commit`` exit non-zero only because there was nothing to do?

    Both commit sites in this module have to tell that apart from a real
    failure, and getting it wrong in either direction is a bug (#1210): reading
    every non-zero exit as success hides a refused commit, and reading every
    non-zero exit as failure turns the ordinary case red — ``git commit`` exits
    1 with nothing staged, which is a perfectly normal outcome on both paths
    here, because the merge may already have been committed.

    Keyed on what git SAYS rather than the exit code alone, and defined once so
    the two callers cannot drift into disagreeing about it.

    Three wordings, because git uses a different one depending on what is in the
    tree, and the third was found the hard way — the guard test for the
    over-correction failed on `nothing added to commit but untracked files
    present`, which is what git reports when the only thing left is untracked
    files. Missing a spelling here does not fail safe: it reports a perfectly
    good merge as a failed one.
    """
    output = f"{commit.stdout}\n{commit.stderr}".lower()
    return any(
        phrase in output
        for phrase in (
            "nothing to commit",
            "no changes added to commit",
            "nothing added to commit",
        )
    )


def _git_path(repo: Path, name: str) -> Path:
    """Where git keeps *name*; in a linked worktree ``.git`` is a file."""
    result = subprocess.run(  # noqa: S603 - fixed argv
        ["git", "rev-parse", "--git-path", name],  # noqa: S607 - git on PATH
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
        env=child_env(),
    )
    return repo / result.stdout.strip()


def _is_own_merge(repo: Path, token: str) -> bool:
    """Is the merge in the checkout the one this request started?"""
    try:
        message = _git_path(repo, "MERGE_MSG").read_text(errors="replace")
    except FileNotFoundError:
        return False
    return token in message


def _commit_id(repo: Path, ref: str) -> str:
    """The commit *ref* points at."""
    result = subprocess.run(  # noqa: S603 - fixed argv
        ["git", "rev-parse", "--verify", f"{ref}^{{commit}}"],  # noqa: S607
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
        env=child_env(),
    )
    return result.stdout.strip()


def _is_merged(repo: Path, ref: str) -> bool:
    """Is *ref* already contained in HEAD?"""
    result = subprocess.run(  # noqa: S603 - fixed argv
        ["git", "merge-base", "--is-ancestor", ref, "HEAD"],  # noqa: S607
        cwd=repo,
        capture_output=True,
        check=False,
        env=child_env(),
    )
    return result.returncode == 0


def _require_own_merge(spec_dir: Path, repo: Path, token: str) -> None:
    """Refuse to write once the task is paused or the merge is not ours."""
    require_unpaused(spec_dir)
    if not _is_own_merge(repo, token):
        raise HTTPException(409, "the merge in progress changed")


@router.post("/{task_id}/worktree/resolve-conflicts")
@honest_status
async def resolve_worktree_conflicts(
    task_id: str,
    options: ConflictResolveOptions = None,
    _access: dict = Depends(require_task_access("member")),
):
    """
    Resolve merge conflicts between the worktree branch and the base branch using AI.

    This endpoint performs a real git merge and resolves any conflict markers
    using AI. Process:
    1. Gets the worktree branch name
    2. Starts a git merge of the worktree branch into the current branch
    3. If conflicts arise, uses AI to resolve each conflicted file
    4. Stages resolved files and commits the merge
    """

    logger = logging.getLogger(__name__)

    if options is None:
        options = ConflictResolveOptions()

    # Parse task_id to get spec_id
    # task_id could be "project_id:spec_id" or just "spec_id"
    if ":" in task_id:
        project_id, spec_id = task_id.split(":", 1)
        # Barrier BEFORE spec_id reaches any path expression (#1056).
        try:
            spec_id = safe_spec_component(spec_id)
        except ValueError:
            return {"success": False, "error": "Invalid task ID format"}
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
    worktree_path = project_path / ".aifactory" / "worktrees" / "tasks" / spec_id

    if not spec_dir.exists():
        return {"success": False, "error": f"Task {task_id} not found"}
    require_unpaused(spec_dir)

    if not worktree_path.exists():
        return {"success": False, "error": "No worktree found for this task"}

    # The branch being merged INTO is whatever the project checkout sits on.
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
        base_branch = "develop"

    # #1082: under the kubejob backend the worktree's HEAD is the BASE branch,
    # so merging it ran base-into-base and reported a clean merge of nothing
    # while the AI resolved conflicts on the wrong branch. Merge the branch
    # the build actually pushed.
    worktree_branch, work_ref, branch_reason = resolve_work_ref(
        worktree_path=worktree_path,
        project_path=project_path,
        spec_id=spec_id,
        base_branch=base_branch,
    )
    if not work_ref:
        return {
            "success": False,
            "error": f"Could not determine task branch: {branch_reason}",
        }

    try:
        pins = merge_driver_pins(project_path)
    except RuntimeError:
        return {
            "success": False,
            "error": "Merge refused: cannot read merge drivers (#1761)",
        }
    # Nothing here says which task began a merge that is already in the
    # checkout, so it is not resumed (#2363); abort-merge clears it.
    if _git_path(project_path, "MERGE_HEAD").exists():
        raise HTTPException(
            409,
            "a merge is already in progress in the project checkout; abort it first",
        )

    # Start the git merge (allow conflicts)
    logger.info(
        "Starting git merge of %s into current branch for task %s",
        sanitize_log(worktree_branch),
        sanitize_log(task_id),
    )
    # One commit id, so "Already up to date" is judged on what was merged.
    try:
        work_commit = _commit_id(project_path, work_ref)
    except subprocess.CalledProcessError as e:
        return {"success": False, "error": client_error(logger, "Git merge failed", e)}
    # The token marks this request's merge in MERGE_MSG until it ends.
    token = uuid.uuid4().hex
    if refusal := await _merge_refusal(project_path, work_commit, pins):
        return {"success": False, "error": refusal}
    require_unpaused(spec_dir)
    merge_result = subprocess.run(
        [
            "git",
            *pins,
            "merge",
            work_commit,
            "--no-commit",
            "--no-ff",
            "-m",
            f"Merge {worktree_branch} into current branch [resolve {token}]",
        ],
        cwd=project_path,
        capture_output=True,
        text=True,
        env=child_env(),
    )

    if not _is_own_merge(project_path, token):
        # No merge of ours to finish; a commit would take whatever else is staged.
        if merge_result.returncode == 0:
            if not _is_merged(project_path, work_commit):
                raise HTTPException(409, "the merge in progress changed")
            return {
                "success": True,
                "data": {
                    "resolved": [],
                    "remaining": [],
                    "stats": {"message": "Already up to date"},
                },
            }
        logger.error(f"Git merge failed unexpectedly: {merge_result.stderr}")
        return {
            "success": False,
            "error": f"Git merge failed: {merge_result.stderr.strip()}",
        }

    if merge_result.returncode == 0:
        # Clean merge, no conflicts - commit it.
        logger.info(f"Clean merge for {sanitize_log(task_id)}, committing")
        # READ THE RESULT (#1210). This used to discard it, so a commit
        # refused by a hook — or blocked by a stale index.lock — was reported
        # as "Clean merge - no conflicts" with the merge left uncommitted in
        # the index. The caller had no way to tell the difference.
        _require_own_merge(spec_dir, project_path, token)
        commit = subprocess.run(
            [
                "git",
                *pins,
                "commit",
                "-m",
                f"Merge {worktree_branch} into current branch",
            ],
            cwd=project_path,
            capture_output=True,
            text=True,
            env=child_env(),
        )
        if commit.returncode != 0 and not _nothing_to_commit(commit):
            detail = (commit.stderr or commit.stdout or "").strip()
            logger.error(
                "git commit failed after a clean merge of %s (rc=%s): %s",
                worktree_branch,
                commit.returncode,
                detail,
            )
            return {
                "success": False,
                "error": (
                    "the merge applied cleanly but the commit failed, so it is "
                    f"NOT committed: {detail}"
                ),
            }
        return {
            "success": True,
            "data": {
                "resolved": [],
                "remaining": [],
                "stats": {"message": "Clean merge - no conflicts"},
            },
        }
    if merge_result.returncode != 1 and "CONFLICT" not in merge_result.stdout:
        # Unexpected error (not a conflict)
        logger.error(f"Git merge failed unexpectedly: {merge_result.stderr}")
        return {
            "success": False,
            "error": f"Git merge failed: {merge_result.stderr.strip()}",
        }
    logger.info(f"Merge has conflicts for {sanitize_log(task_id)}, resolving with AI")

    if not options.useAI:
        return {
            "success": False,
            "error": "Conflicts detected but AI resolution is disabled",
            "data": {
                "resolved": [],
                "remaining": [],
                "stats": {
                    "message": "Merge started with conflicts, AI resolution disabled"
                },
            },
        }

    # Get list of conflicted files
    conflicted_files = []
    try:
        result = subprocess.run(  # noqa: S603 - fixed argv plus config pins
            [
                "git",
                *pins,
                "diff",
                "--no-ext-diff",
                "--no-textconv",
                "--name-only",
                "--diff-filter=U",
            ],
            cwd=project_path,
            capture_output=True,
            text=True,
            env=child_env(),
        )
        if result.returncode == 0 and result.stdout.strip():
            conflicted_files = [f for f in result.stdout.strip().split("\n") if f]
    except OSError:
        # subprocess.run() above has no check=True, so it never raises
        # CalledProcessError — the real failure mode is git itself missing.
        # An empty conflicted_files here reads as "no conflicts" below and
        # can lead to committing an unresolved merge, so log it.
        logger.warning(
            "git diff --diff-filter=U failed for %s",
            sanitize_log(project_path),
            exc_info=True,
        )

    # Fallback: check git status for unmerged files
    if not conflicted_files:
        try:
            result = subprocess.run(  # noqa: S603 - fixed argv plus config pins
                ["git", *pins, "status", "--porcelain"],
                cwd=project_path,
                capture_output=True,
                text=True,
                env=child_env(),
            )
            if result.returncode == 0:
                for line in result.stdout.strip().split("\n"):
                    if line and line[:2] in ("UU", "AA", "DD", "AU", "UA", "DU", "UD"):
                        file_path = line[3:].strip()
                        if file_path:
                            conflicted_files.append(file_path)
        except OSError:
            logger.warning(
                "git status --porcelain failed for %s",
                sanitize_log(project_path),
                exc_info=True,
            )

    if not conflicted_files:
        # No conflicts found - the merge may have already been resolved. Try to
        # commit, and READ THE RESULT (#1210): this used to discard it and report
        # success whatever happened, so a hook rejection or a stale index.lock
        # reached the caller as `success: true` with the merge uncommitted.
        _require_own_merge(spec_dir, project_path, token)
        commit = subprocess.run(
            ["git", *pins, "commit", "--no-edit"],
            cwd=project_path,
            capture_output=True,
            text=True,
            env=child_env(),
        )
        # A non-zero exit is NOT automatically a failure here, and treating it as
        # one would swap this bug for its mirror image. `git commit` exits 1 when
        # there is nothing to commit, which is the EXPECTED state on this path:
        # we got here because no conflicted files were found, so the merge was
        # very often already committed by git itself. Reporting that as an error
        # would turn the ordinary success case red.
        #
        # So the benign case is recognised by what git says, not by the exit
        # code alone, and everything else is reported.
        if commit.returncode != 0 and not _nothing_to_commit(commit):
            detail = (commit.stderr or commit.stdout or "").strip()
            logger.error(
                "git commit --no-edit failed after a clean merge (rc=%s): %s",
                commit.returncode,
                detail,
            )
            return {
                "success": False,
                "error": (
                    "merge had no conflicts but the commit failed, so the merge is "
                    f"NOT committed: {detail}"
                ),
            }
        return {
            "success": True,
            "data": {
                "resolved": [],
                "remaining": [],
                "stats": {
                    "message": (
                        "No conflicted files found"
                        if commit.returncode == 0
                        else "No conflicted files found; nothing left to commit"
                    )
                },
            },
        }

    logger.info(f"Found {len(conflicted_files)} conflicted files: {conflicted_files}")

    # Resolve each conflicted file using AI
    resolved_files = []
    failed_files = []

    from ..services.conflict_service import get_conflict_service

    conflict_service = get_conflict_service(project_path)

    for file_path in conflicted_files:
        try:
            full_path = project_path / file_path
            if not full_path.exists():
                logger.warning(f"Conflicted file not found: {full_path}")
                failed_files.append({"file": file_path, "error": "File not found"})
                continue

            before = _read_regular(full_path)
            if before is None:
                failed_files.append({"file": file_path, "error": _NOT_REGULAR})
                continue
            content = before[0].decode().replace("\r\n", "\n")

            if "<<<<<<< " not in content:
                logger.info(f"File {file_path} has no conflict markers, staging")
                _require_own_merge(spec_dir, project_path, token)
                subprocess.run(  # noqa: S603 - fixed argv plus config pins
                    ["git", *pins, "add", file_path],
                    cwd=project_path,
                    capture_output=True,
                    text=True,
                    env=child_env(),
                )
                resolved_files.append(file_path)
                continue

            # Use AI to resolve conflict markers
            merge_result = await conflict_service.resolve_conflict_markers(
                file_path=file_path,
                content=content,
            )
            _require_own_merge(spec_dir, project_path, token)

            if merge_result.get("success"):
                resolved_content = merge_result.get("content", "")

                # Clean up any remaining markers
                if (
                    "<<<<<<< " in resolved_content
                    or "=======" in resolved_content
                    or ">>>>>>> " in resolved_content
                ):
                    logger.warning(
                        f"AI resolution for {file_path} still has markers, cleaning up"
                    )
                    resolved_content = _clean_conflict_markers(resolved_content)

                _require_own_merge(spec_dir, project_path, token)
                if _read_regular(full_path) != before:
                    failed_files.append({"file": file_path, "error": _CHANGED})
                    continue
                full_path.write_text(resolved_content)
                logger.info(f"Wrote resolved content to {full_path}")

                _require_own_merge(spec_dir, project_path, token)
                result = subprocess.run(  # noqa: S603 - fixed argv plus config pins
                    ["git", *pins, "add", file_path],
                    cwd=project_path,
                    capture_output=True,
                    text=True,
                    env=child_env(),
                )
                if result.returncode == 0:
                    resolved_files.append(file_path)
                    logger.info(f"Staged resolved file: {file_path}")
                else:
                    failed_files.append(
                        {
                            "file": file_path,
                            "error": f"Failed to stage: {result.stderr}",
                        }
                    )
            else:
                error_msg = merge_result.get("error", "AI resolution failed")
                logger.error(f"AI resolution failed for {file_path}: {error_msg}")
                failed_files.append({"file": file_path, "error": error_msg})

        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Failed to resolve {file_path}: {e}")
            failed_files.append(
                {
                    "file": file_path,
                    "error": client_error(
                        logger, "resolve worktree conflicts failed", e
                    ),
                }
            )

    if failed_files:
        return {
            "success": len(resolved_files) > 0,
            "data": {
                "resolved": resolved_files,
                "failed": failed_files,
                "remaining": [f["file"] for f in failed_files],
                "stats": {
                    "message": f"Resolved {len(resolved_files)} files, {len(failed_files)} failed"
                },
            },
            "error": f"{len(failed_files)} files could not be resolved",
        }

    # All conflicts resolved - commit the merge
    try:
        commit_msg = f"Merge {worktree_branch} (AI-resolved conflicts)"
        _require_own_merge(spec_dir, project_path, token)
        result = subprocess.run(
            ["git", *pins, "commit", "-m", commit_msg],
            cwd=project_path,
            capture_output=True,
            text=True,
            env=child_env(),
        )
        if result.returncode != 0:
            logger.warning(f"Merge commit failed: {result.stderr}")
            return {
                "success": True,
                "data": {
                    "resolved": resolved_files,
                    "remaining": [],
                    "stats": {
                        "message": f"Resolved {len(resolved_files)} files but commit failed: {result.stderr.strip()}"
                    },
                },
            }
    except HTTPException:
        raise
    except Exception as e:
        logger.warning(f"Merge commit failed: {e}")

    return {
        "success": True,
        "data": {
            "resolved": resolved_files,
            "remaining": [],
            "stats": {
                "message": f"Successfully resolved and merged {len(resolved_files)} conflicting files"
            },
        },
    }


# -- resolve-uncommitted (#2374) ---------------------------------------------

_BLOB_MODES = ("100644", "100755")
_UNMERGED = frozenset({"DD", "AU", "UD", "UA", "DU", "AA", "UU"})
_LEFT_IN_KEPT = "your file is in the kept place"


@dataclass(frozen=True)
class _Run:
    """What one request compares, and where it keeps the files it replaces."""

    repo: Path
    spec_dir: Path
    task_id: str
    kept_dir: Path
    head: dict[str, tuple[str, str]]
    task: dict[str, tuple[str, str]]


def _git_bytes(repo: Path, *args: str) -> bytes:
    """Raw output of a read-only git command; a failure raises."""
    return subprocess.run(  # noqa: S603 - fixed argv plus config pins
        ["git", "--no-optional-locks", *args],  # noqa: S607
        cwd=repo,
        capture_output=True,
        check=True,
        env=child_env(),
    ).stdout


def _changed_paths(repo: Path, pins: list[str]) -> dict[str, set[str]]:
    """Uncommitted path -> status codes. A rename counts under both names."""
    out = _git_bytes(
        repo,
        *pins,
        "status",
        "--porcelain=v1",
        "-z",
        "--untracked-files=all",
        "--find-renames",
    )
    fields = iter(os.fsdecode(out).split("\0"))
    changed: dict[str, set[str]] = {}
    for entry in fields:
        if not entry:
            continue
        code, names = entry[:2], [entry[3:]]
        if "R" in code or "C" in code:
            names.append(next(fields))
        for name in names:
            changed.setdefault(name, set()).add(code)
    return changed


def _tree(repo: Path, commit: str) -> dict[str, tuple[str, str]]:
    """Path -> (mode, object id) for every entry of *commit*, directories too."""
    out = _git_bytes(repo, "ls-tree", "-r", "-t", "-z", "--full-tree", commit)
    tree = {}
    for entry in os.fsdecode(out).split("\0"):
        if entry:
            meta, path = entry.split("\t", 1)
            mode, _kind, oid = meta.split()
            tree[path] = (mode, oid)
    return tree


def _parent_in_the_way(repo: Path, path: str) -> tuple[str, int] | None:
    """The first parent of *path* on disk that is not a real directory."""
    for parent in reversed(Path(path).parents[:-1]):
        try:
            mode = os.lstat(repo / parent).st_mode
        except (FileNotFoundError, NotADirectoryError):
            return None
        if not stat.S_ISDIR(mode):
            return parent.as_posix(), mode
    return None


def _overlaps(
    repo: Path,
    path: str,
    changed: dict[str, set[str]],
    head: dict[str, tuple[str, str]],
) -> bool:
    """Does the checkout hold anything that writing *path* could lose?"""
    blocked = _parent_in_the_way(repo, path)
    if path in changed or (
        blocked and (blocked[0] in changed or blocked[0] not in head)
    ):
        return True
    target = repo / path
    if not os.path.lexists(target):
        return False
    # Status does not list ignored files: anything HEAD does not track counts.
    if path not in head or not stat.S_ISDIR(os.lstat(target).st_mode):
        return path not in head
    if any(name.startswith(f"{path}/") for name in changed):
        return True
    return bool(
        _git_bytes(
            repo, "--literal-pathspecs", "ls-files", "--others", "-z", "--", path
        )
    )


def _refusal(
    repo: Path,
    path: str,
    codes: set[str],
    head: dict[str, tuple[str, str]],
    task: dict[str, tuple[str, str]],
) -> str | None:
    """Why *path* must be left as it is, or None when it can be merged."""
    target = repo / path
    blocked = _parent_in_the_way(repo, path)
    reason = None
    if codes & _UNMERGED:
        reason = "it has unresolved merge conflicts"
    elif any("R" in code or "C" in code for code in codes):
        reason = "it is renamed or copied in the checkout"
    elif blocked and stat.S_ISLNK(blocked[1]):
        reason = "a parent directory is a symlink"
    elif blocked:
        reason = "a parent is not a directory"
    elif not os.path.lexists(target):
        reason = "it is missing in the checkout"
    elif not stat.S_ISREG(os.lstat(target).st_mode):
        reason = "it is not a regular file"
    elif not codes:
        reason = "it is ignored by git"
    elif task.get(path, ("", ""))[0] not in _BLOB_MODES:
        reason = "the task branch has no regular file here"
    elif path in head and head[path][0] not in _BLOB_MODES:
        reason = "the committed version is not a regular file"
    return reason


def _kept_place(project: Path, task_id: str) -> Path:
    """A new directory for the files one request replaces. Raises OSError.

    The route never deletes anything in it. It ignores itself, so a kept
    original is not committed when the project does not ignore ``.aifactory/``.
    """
    replaced = project / ".aifactory" / "replaced"
    task_dir = replaced / task_id
    if any(p.is_symlink() for p in (replaced.parent, replaced, task_dir)):
        raise OSError("the directory for replaced files goes through a symlink")
    task_dir.mkdir(parents=True, exist_ok=True)
    ignore = replaced / ".gitignore"
    with suppress(FileExistsError), ignore.open("x") as handle:
        handle.write("*\n")
    # An existing one is only read: it may be a link to a file of the user's.
    if not stat.S_ISREG(os.lstat(ignore).st_mode) or ignore.read_bytes() != b"*\n":
        raise OSError(f"{ignore} does not ignore everything; remove it")
    kept = task_dir / uuid.uuid4().hex
    # Owner only: a file moved out of a private directory must stay private.
    kept.mkdir(mode=0o700)
    return kept


def _read_regular(path: Path) -> tuple[bytes, int] | None:
    """Bytes and mode of a regular file; None for anything else."""
    mode = os.lstat(path).st_mode
    if not stat.S_ISREG(mode):
        return None
    return path.read_bytes(), stat.S_IMODE(mode)


def _put_back(kept: Path, target: Path) -> bool:
    """Return a moved file to its path without replacing anything there.

    Only by a link, which fails if the path is occupied. A rename would replace
    what appeared there, so a directory moved by mistake stays in the kept place.
    """
    try:
        os.link(kept, target, follow_symlinks=False)
    except OSError:
        return False
    return True


def _publish(
    target: Path, kept: Path, content: bytes, before: tuple[bytes, int]
) -> str | None:
    """Put *content* at *target* and move the file that was there to *kept*.

    Nothing is written over or deleted: a file that changed since *before* was
    read, or that appears meanwhile, stays. Returns why it was not published.
    """
    kept.parent.mkdir(parents=True, exist_ok=True)
    if os.path.lexists(kept):  # two names, one file: a case-insensitive disk
        return "the place to keep it is already taken"
    handle, name = tempfile.mkstemp(prefix=".aifactory-merge-", dir=target.parent)
    temp = Path(name)
    probe = temp.with_name(f"{temp.name}-link")
    try:
        with os.fdopen(handle, "wb") as file:
            file.write(content)
            os.fchmod(file.fileno(), before[1])
        try:
            os.link(temp, probe)  # without hard links, nothing can be published
        except OSError:
            return "hard links are not supported here, so it was not moved"
        probe.unlink()  # only the one this call made
        try:
            target.rename(kept)
        except FileNotFoundError:
            return "it changed while merging"
        problem: str | None = "it changed while merging"
        try:
            if _read_regular(kept) == before:
                os.link(temp, target)  # fails if anything is at the path again
                problem = None
        except FileExistsError:
            pass  # something is at the path again: the default problem stands
        except OSError as e:
            problem = f"the merged text could not be put there ({e.strerror})"
        finally:
            if problem and not _put_back(kept, target):
                problem = f"{problem}; {_LEFT_IN_KEPT}"
    finally:
        with suppress(OSError):
            temp.unlink()
    return problem


def _shown(path: str) -> str:
    """A path that can go into a JSON answer, whatever its bytes."""
    return path.encode(errors="backslashreplace").decode()


async def _merge_uncommitted_file(run: _Run, path: str) -> str | None:
    """AI-merge one overlapping file. Returns why it was left, if it was."""
    repo, head, task = run.repo, run.head, run.task
    target = repo / path
    before = _read_regular(target)
    if before is None:
        return "it is not a regular file"
    try:
        texts = {
            "local_content": before[0].decode(),
            "task_content": _git_bytes(
                repo, "cat-file", "blob", task[path][1]
            ).decode(),
            "base_content": _git_bytes(repo, "cat-file", "blob", head[path][1]).decode()
            if path in head
            else "",
        }
    except UnicodeDecodeError:
        return "it is not UTF-8 text"

    from ..services.conflict_service import get_conflict_service

    try:
        result = await get_conflict_service(repo).ai_merge_three_way(
            file_path=path,
            local_label="your uncommitted changes",
            task_label=f"task {run.task_id} changes",
            **texts,
        )
    finally:
        # Also when the call raised: a pause stops the run.
        require_unpaused(run.spec_dir)

    if not result.get("success"):
        return str(result.get("error") or "Unknown error")
    content = result.get("content")
    if not isinstance(content, str) or (
        not content and (texts["local_content"] or texts["task_content"])
    ):
        return "the AI returned an empty result"
    merged = content.encode()
    if _parent_in_the_way(repo, path):
        return "it changed while merging"
    logging.getLogger(__name__).info(
        "Moving %s to %s/%s in %s before writing the merge",
        sanitize_log(_shown(path)),
        run.kept_dir.relative_to(repo).as_posix(),
        sanitize_log(_shown(path)),
        sanitize_log(str(repo)),
    )
    return _publish(target, run.kept_dir / path, merged, before)


@router.post("/{task_id}/worktree/resolve-uncommitted")
@honest_status
async def resolve_uncommitted_conflicts(
    task_id: str, _access: dict = Depends(require_task_access("member"))
):
    """
    Resolve conflicts between uncommitted local changes and task branch changes using AI.

    Nothing is stashed and the index is not written. For each uncommitted file
    that the task branch also changes, the AI merges the working file with the
    task and base versions. The replaced file is moved to
    ``.aifactory/replaced/<task_id>/<run id>/`` and never deleted by this
    route. A file that cannot be merged safely, or that changes meanwhile, is
    left in place and named, and the answer is 409.
    """

    logger = logging.getLogger(__name__)

    # Accept both id shapes like the sibling endpoints: "project:spec" or bare.
    project_id = None
    if ":" in task_id:
        project_id, task_id = task_id.split(":", 1)
    # Barrier BEFORE task_id reaches any path expression (#1056).
    try:
        task_id = safe_spec_component(task_id)
    except ValueError:
        return {"success": False, "error": "Invalid task ID format"}

    logger.info(f"Resolving uncommitted conflicts for task {sanitize_log(task_id)}")

    # Find the task's project
    projects_data = load_projects()
    if not projects_data:
        return {"success": False, "error": "No projects configured"}

    # The named project only: another one may hold the same spec id, and its
    # control file says nothing about this task. A bare id searches them all.
    project_path = None
    worktree_path = None

    if isinstance(projects_data, dict):
        projects = [
            project
            for key, project in projects_data.items()
            if project_id in (None, key)
        ]
    else:
        projects = [
            project
            for project in projects_data
            if project_id is None
            or (isinstance(project, dict) and project.get("id") == project_id)
        ]

    for project in projects:
        if isinstance(project, str):
            project_path = Path(project)
        else:
            project_path = Path(project.get("path", ""))

        spec_dir = project_path / ".aifactory" / "specs" / task_id

        if spec_dir.exists():
            worktree_path = (
                project_path / ".aifactory" / "worktrees" / "tasks" / task_id
            )
            break
    else:
        return {"success": False, "error": f"Task {task_id} not found"}
    require_unpaused(spec_dir)

    if not worktree_path or not worktree_path.exists():
        return {"success": False, "error": "No worktree found for this task"}

    # Get branch names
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
        return {"success": False, "error": "Could not determine branches"}

    # #1082: under the kubejob backend the worktree's HEAD is the BASE branch,
    # so the three-way merge read the task's versions off base and the overlap
    # with the task branch always came out empty. Read the pushed branch.
    _spec_branch_name, spec_branch, _branch_reason = resolve_work_ref(
        worktree_path=worktree_path,
        project_path=project_path,
        spec_id=task_id,
        base_branch=base_branch,
    )
    if not spec_branch:
        # No task branch anywhere: fall back to the worktree HEAD, the legacy
        # read, which honestly yields "no conflicting files" in that state.
        try:
            result = subprocess.run(
                ["git", "rev-parse", "--abbrev-ref", "HEAD"],
                cwd=worktree_path,
                capture_output=True,
                text=True,
                check=True,
                env=child_env(),
            )
            spec_branch = result.stdout.strip()
        except subprocess.CalledProcessError:
            return {"success": False, "error": "Could not determine branches"}

    # The working file is the local side: nothing is stashed. Both commits are
    # pinned once, so every later read sees the same versions.
    try:
        pins = merge_driver_pins(project_path)
        # Status and diff name paths from the root of the checkout.
        if _git_bytes(project_path, "rev-parse", "--show-prefix").strip():
            return {
                "success": False,
                "error": "The project path is not the root of its git checkout",
            }
        head_commit = _commit_id(project_path, "HEAD")
        task_commit = _commit_id(project_path, spec_branch)
        changed = _changed_paths(project_path, pins)
        task_diff = _git_bytes(
            project_path,
            *pins,
            "diff",
            "--no-ext-diff",
            "--no-textconv",
            "--name-only",
            "-z",
            "--no-renames",
            f"{head_commit}...{task_commit}",
        )
        head = _tree(project_path, head_commit)
        task = _tree(project_path, task_commit)
        conflicting_files = sorted(
            path
            for path in os.fsdecode(task_diff).split("\0")
            if path and _overlaps(project_path, path, changed, head)
        )
    except (RuntimeError, OSError, subprocess.CalledProcessError) as e:
        return {
            "success": False,
            "error": client_error(
                logger, "Could not compare your changes with the task branch", e
            ),
        }

    if not conflicting_files:
        return {
            "success": True,
            "data": {"message": "No conflicting files found", "resolved": []},
        }

    # The branch lookup above may fetch; a pause written meanwhile counts.
    require_unpaused(spec_dir)

    try:
        kept_dir = _kept_place(project_path, task_id)
    except OSError as e:
        return {
            "success": False,
            "error": client_error(
                logger,
                "Could not create the place that keeps replaced files; "
                "nothing was changed",
                e,
            ),
        }
    kept_in = kept_dir.relative_to(project_path).as_posix()
    run = _Run(project_path, spec_dir, task_id, kept_dir, head, task)

    resolved_files: list[str] = []
    failed_files: list[dict[str, str]] = []

    try:
        for file_path in conflicting_files:
            try:
                problem = _refusal(
                    project_path,
                    file_path,
                    changed.get(file_path, set()),
                    head,
                    task,
                ) or await _merge_uncommitted_file(run, file_path)
            except HTTPException:
                raise
            except Exception as e:
                problem = client_error(
                    logger, "resolve uncommitted conflicts failed", e
                )
            if problem:
                failed_files.append({"file": _shown(file_path), "error": problem})
            else:
                resolved_files.append(_shown(file_path))

        # A pause set since the last AI call still counts.
        require_unpaused(spec_dir)
    except HTTPException as e:
        note = "your uncommitted changes are untouched"
        if resolved_files or any(_LEFT_IN_KEPT in f["error"] for f in failed_files):
            note = (
                f"merged: {', '.join(resolved_files) or 'none'}; originals in {kept_in}"
            )
        raise HTTPException(e.status_code, f"{e.detail}; {note}") from e

    data: dict[str, object] = {
        "resolved": resolved_files,
        "failed": failed_files,
        "keptIn": kept_in,
        "message": (
            "Your changes and the task's are merged in these files, but not "
            f"committed: {', '.join(resolved_files)}. Commit them, then merge again."
        ),
    }
    if failed_files:
        reasons = "; ".join(f"{f['file']}: {f['error']}" for f in failed_files)
        data["message"] = (
            f"Resolved {len(resolved_files)} files, {len(failed_files)} failed"
        )
        return {
            "success": False,
            "data": data,
            "error": f"Not merged: {reasons}. "
            f"Merged: {', '.join(resolved_files) or 'none'}. "
            f"Replaced files are kept in {kept_in}",
        }
    return {"success": True, "data": data}


@router.post("/{task_id}/worktree/resolve-git-merge")
@honest_status
async def resolve_git_merge_conflicts(  # noqa: PLR0911 - #1832 pins guard
    task_id: str, _access: dict = Depends(require_task_access("member"))
):
    """
    Resolve files with git merge conflict markers using AI.

    This endpoint handles the case where a git merge is in progress and files
    contain conflict markers (<<<<<<< HEAD, =======, >>>>>>> branch).

    Unlike resolve_uncommitted_conflicts (which merges uncommitted work), this
    works directly with files that already have conflict markers from an
    in-progress merge.

    Process:
    1. Check if merge is in progress (.git/MERGE_HEAD exists)
    2. Get list of unresolved conflicted files
    3. For each file, use AI to resolve the conflict markers
    4. Write resolved content and stage the file
    5. Return success (user can then commit the merge)
    """

    logger = logging.getLogger(__name__)
    logger.info(f"Resolving git merge conflicts for task {sanitize_log(task_id)}")

    # Barrier BEFORE task_id reaches any path expression (#1056). This route
    # uses task_id WHOLE rather than splitting it, so the structural regression
    # test -- which keys off the `task_id.split(":")` shape -- never saw it, and
    # it went unbarriered while its eight siblings in this module were fixed.
    try:
        task_id = safe_spec_component(task_id, "task_id")
    except ValueError:
        return {"success": False, "error": "Invalid task ID format"}

    # Find the task's project
    projects_data = load_projects()
    if not projects_data:
        return {"success": False, "error": "No projects configured"}

    # Find the task across all projects
    project_path = None
    worktree_path = None

    if isinstance(projects_data, dict):
        projects = list(projects_data.values())
    else:
        projects = projects_data

    for project in projects:
        if isinstance(project, str):
            project_path = Path(project)
        else:
            project_path = Path(project.get("path", ""))

        spec_dir = project_path / ".aifactory" / "specs" / task_id

        if spec_dir.exists():
            worktree_path = (
                project_path / ".aifactory" / "worktrees" / "tasks" / task_id
            )
            break
    else:
        return {"success": False, "error": f"Task {task_id} not found"}

    # Determine which path to work with (main project or worktree)
    # Check both locations for merge in progress
    work_path = None
    merge_head_main = project_path / ".git" / "MERGE_HEAD"
    merge_head_worktree = (
        worktree_path / ".git" if worktree_path and worktree_path.exists() else None
    )

    if merge_head_main.exists():
        work_path = project_path
        logger.info(f"Found merge in progress in main project: {project_path}")
    elif merge_head_worktree and (merge_head_worktree / "MERGE_HEAD").exists():
        work_path = worktree_path
        logger.info(
            f"Found merge in progress in worktree: {sanitize_log(worktree_path)}"
        )
    else:
        # No merge in progress - check if there are files with conflict markers anyway
        # This can happen if the merge state was cleared but files still have markers
        logger.info("No MERGE_HEAD found, checking for conflict markers in files...")
        work_path = project_path  # Default to main project

    # Get list of files with unresolved conflicts
    conflicted_files = []
    try:
        pins = merge_driver_pins(work_path)
    except RuntimeError:
        return {"success": False, "error": "Could not read merge drivers (#1761)"}
    try:
        result = subprocess.run(  # noqa: S603 - fixed argv plus config pins
            [
                "git",
                *pins,
                "diff",
                "--no-ext-diff",
                "--no-textconv",
                "--name-only",
                "--diff-filter=U",
            ],
            cwd=work_path,
            capture_output=True,
            text=True,
            env=child_env(),
        )
        if result.returncode == 0 and result.stdout.strip():
            conflicted_files = [f for f in result.stdout.strip().split("\n") if f]
            logger.info(
                f"Found {len(conflicted_files)} conflicted files: {conflicted_files}"
            )
    except subprocess.CalledProcessError as e:
        logger.warning(f"git diff --diff-filter=U failed: {e}")

    # If no conflicted files from git, scan for files with conflict markers
    if not conflicted_files:
        logger.info(
            "No files from git diff --diff-filter=U, scanning for conflict markers..."
        )
        try:
            result = subprocess.run(  # noqa: S603 - fixed argv plus config pins
                ["git", *pins, "status", "--porcelain"],
                cwd=work_path,
                capture_output=True,
                text=True,
                env=child_env(),
            )
            if result.returncode == 0:
                for line in result.stdout.strip().split("\n"):
                    if line and (
                        line.startswith("UU")
                        or line.startswith("AA")
                        or line.startswith("DD")
                        or line.startswith("AU")
                        or line.startswith("UA")
                        or line.startswith("DU")
                        or line.startswith("UD")
                    ):
                        # Status codes indicate conflicts
                        file_path = line[3:].strip()
                        if file_path:
                            conflicted_files.append(file_path)
        except OSError:
            # subprocess.run() above has no check=True, so it never raises
            # CalledProcessError. An empty conflicted_files here reports
            # success below, so a real git failure must be visible.
            logger.warning(
                "git status --porcelain failed for %s",
                sanitize_log(work_path),
                exc_info=True,
            )

    if not conflicted_files:
        return {
            "success": True,
            "data": {
                "resolved": [],
                "failed": [],
                "message": "No conflicted files found",
            },
        }

    # Resolve each conflicted file using AI
    resolved_files = []
    failed_files = []

    from ..services.conflict_service import get_conflict_service

    conflict_service = get_conflict_service(project_path)

    for file_path in conflicted_files:
        try:
            full_path = work_path / file_path
            if not full_path.exists():
                logger.warning(f"Conflicted file not found: {sanitize_log(full_path)}")
                failed_files.append({"file": file_path, "error": "File not found"})
                continue

            # Read file content with conflict markers
            before = _read_regular(full_path)
            if before is None:
                failed_files.append({"file": file_path, "error": _NOT_REGULAR})
                continue
            content = before[0].decode().replace("\r\n", "\n")

            # Check if file actually has conflict markers
            if "<<<<<<< " not in content:
                logger.info(f"File {file_path} has no conflict markers, skipping")
                # Stage it anyway since git thinks it's conflicted
                subprocess.run(  # noqa: S603 - fixed argv plus config pins
                    ["git", *pins, "add", file_path],
                    cwd=work_path,
                    capture_output=True,
                    text=True,
                    env=child_env(),
                )
                resolved_files.append(file_path)
                continue

            # Use AI to resolve conflict markers
            merge_result = await conflict_service.resolve_conflict_markers(
                file_path=file_path,
                content=content,
            )

            if merge_result.get("success"):
                resolved_content = merge_result.get("content", "")

                # Verify no conflict markers remain
                if (
                    "<<<<<<< " in resolved_content
                    or "=======" in resolved_content
                    or ">>>>>>> " in resolved_content
                ):
                    logger.warning(
                        f"AI resolution for {file_path} still contains conflict markers"
                    )
                    # Try to clean up obvious marker remnants
                    resolved_content = _clean_conflict_markers(resolved_content)

                # Write resolved content, but never over an edit made meanwhile.
                if _read_regular(full_path) != before:
                    failed_files.append({"file": file_path, "error": _CHANGED})
                    continue
                full_path.write_text(resolved_content)
                logger.info(f"Wrote resolved content to {sanitize_log(full_path)}")

                # Stage the file
                result = subprocess.run(  # noqa: S603 - fixed argv plus config pins
                    ["git", *pins, "add", file_path],
                    cwd=work_path,
                    capture_output=True,
                    text=True,
                    env=child_env(),
                )
                if result.returncode == 0:
                    resolved_files.append(file_path)
                    logger.info(f"Staged resolved file: {file_path}")
                else:
                    logger.warning(f"Failed to stage {file_path}: {result.stderr}")
                    failed_files.append(
                        {
                            "file": file_path,
                            "error": f"Failed to stage: {result.stderr}",
                        }
                    )
            else:
                error_msg = merge_result.get("error", "AI resolution failed")
                logger.error(f"AI resolution failed for {file_path}: {error_msg}")
                failed_files.append({"file": file_path, "error": error_msg})

        except Exception as e:
            logger.error(f"Failed to resolve {file_path}: {e}")
            failed_files.append(
                {
                    "file": file_path,
                    "error": client_error(
                        logger, "resolve git merge conflicts failed", e
                    ),
                }
            )

    if failed_files:
        return {
            "success": len(resolved_files) > 0,
            "data": {
                "resolved": resolved_files,
                "failed": failed_files,
                "message": f"Resolved {len(resolved_files)} files, {len(failed_files)} failed",
            },
            "error": f"{len(failed_files)} files could not be resolved",
        }

    # All conflicts resolved successfully - auto-commit the merge
    commit_result = None
    try:
        # Get the branch being merged for the commit message
        merge_head_file = work_path / ".git" / "MERGE_HEAD"
        merge_branch = "task branch"
        if merge_head_file.exists():
            merge_commit = merge_head_file.read_text().strip()[:8]
            # Try to get branch name from the merge
            result = subprocess.run(
                ["git", "name-rev", "--name-only", merge_commit],
                cwd=work_path,
                capture_output=True,
                text=True,
                env=child_env(),
            )
            if result.returncode == 0 and result.stdout.strip():
                merge_branch = result.stdout.strip()

        # Commit the merge
        commit_msg = f"Merge {merge_branch} (AI-resolved conflicts)"
        result = subprocess.run(
            ["git", *pins, "commit", "-m", commit_msg],
            cwd=work_path,
            capture_output=True,
            text=True,
            env=child_env(),
        )
        if result.returncode == 0:
            commit_result = "Merge committed successfully"
            logger.info(f"Auto-committed merge: {commit_msg}")
        else:
            commit_result = f"Commit failed: {result.stderr}"
            logger.warning(f"Failed to auto-commit merge: {result.stderr}")
    except Exception as e:
        commit_result = client_error(logger, "Commit error", e)

    return {
        "success": True,
        "data": {
            "resolved": resolved_files,
            "failed": [],
            "message": f"Successfully resolved {len(resolved_files)} conflicted files",
            "commit": commit_result,
        },
    }


def _clean_conflict_markers(content: str) -> str:
    """
    Clean up any remaining conflict markers from content.
    This is a fallback if AI resolution leaves some markers.
    """
    import re

    # Pattern to match conflict blocks
    # <<<<<<< ... ======= ... >>>>>>>
    pattern = r"<<<<<<<[^\n]*\n(.*?)=======\n(.*?)>>>>>>>[^\n]*\n?"

    def replace_conflict(match):
        # Prefer the second version (usually "theirs"/incoming changes)
        # This is a simple heuristic - the AI should have already merged properly
        ours = match.group(1)
        theirs = match.group(2)
        # If theirs is empty, use ours
        if not theirs.strip():
            return ours
        return theirs

    cleaned = re.sub(pattern, replace_conflict, content, flags=re.DOTALL)
    return cleaned


@router.post("/{task_id}/worktree/abort-merge")
@honest_status
async def abort_worktree_merge(
    task_id: str, _access: dict = Depends(require_task_access("member"))
):
    """
    Abort a failed merge in the worktree or main project.

    This resets the git state when a merge has left the repository in an
    unmerged/conflicted state. It runs `git merge --abort` in both the
    worktree and the main project to ensure a clean state.
    """

    logger = logging.getLogger(__name__)
    logger.info(f"Aborting merge for task {sanitize_log(task_id)}")

    # Parse task_id to get spec_id
    # task_id could be "project_id:spec_id" or just "spec_id"
    if ":" in task_id:
        project_id, spec_id = task_id.split(":", 1)
        # Barrier BEFORE spec_id reaches any path expression (#1056).
        try:
            spec_id = safe_spec_component(spec_id)
        except ValueError:
            return {"success": False, "error": "Invalid task ID format"}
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

    worktree_path = project_path / ".aifactory" / "worktrees" / "tasks" / spec_id

    aborted_locations = []
    errors = []

    # Try to abort merge in worktree first
    if worktree_path and worktree_path.exists():
        try:
            # Check if worktree is in a merge state
            merge_head = worktree_path / ".git" / "MERGE_HEAD"
            if merge_head.exists() or (worktree_path / "MERGE_HEAD").exists():
                result = subprocess.run(
                    ["git", "merge", "--abort"],
                    cwd=worktree_path,
                    capture_output=True,
                    text=True,
                    timeout=30,
                    env=child_env(),
                )
                if result.returncode == 0:
                    aborted_locations.append("worktree")
                    logger.info(
                        f"Aborted merge in worktree: {sanitize_log(worktree_path)}"
                    )
                else:
                    logger.warning(
                        f"Failed to abort merge in worktree: {result.stderr}"
                    )
                    errors.append(f"Worktree: {result.stderr.strip()}")
        except subprocess.TimeoutExpired:
            errors.append("Worktree: git merge --abort timed out")
        except Exception as e:
            errors.append(
                f"Worktree: {client_error(logger, 'could not abort the merge', e)}"
            )

    # Try to abort merge in main project
    if project_path and project_path.exists():
        try:
            # Check if main project is in a merge state
            git_dir = project_path / ".git"
            merge_head = (
                git_dir / "MERGE_HEAD"
                if git_dir.is_dir()
                else project_path / ".git" / "MERGE_HEAD"
            )
            if merge_head.exists():
                result = subprocess.run(
                    ["git", "merge", "--abort"],
                    cwd=project_path,
                    capture_output=True,
                    text=True,
                    timeout=30,
                    env=child_env(),
                )
                if result.returncode == 0:
                    aborted_locations.append("main project")
                    logger.info(f"Aborted merge in main project: {project_path}")
                else:
                    logger.warning(
                        f"Failed to abort merge in main project: {result.stderr}"
                    )
                    errors.append(f"Main project: {result.stderr.strip()}")
        except subprocess.TimeoutExpired:
            errors.append("Main project: git merge --abort timed out")
        except Exception as e:
            errors.append(
                f"Main project: {client_error(logger, 'could not abort the merge', e)}"
            )

    if aborted_locations:
        return {
            "success": True,
            "data": {
                "abortedIn": aborted_locations,
                "message": f"Merge aborted in: {', '.join(aborted_locations)}",
            },
        }
    elif errors:
        return {"success": False, "error": "; ".join(errors)}
    else:
        return {
            "success": True,
            "data": {"abortedIn": [], "message": "No active merge found to abort"},
        }


@router.post("/{task_id}/worktree/merge")
@honest_status
@audit_task_route(ACTION_TASK_MERGE)
async def merge_worktree(
    task_id: str,
    options: WorktreeMergeOptions = None,
    _access: dict = Depends(require_task_access("admin")),
):
    """
    Merge the worktree branch into the base branch.

    When a PR exists for the task branch, the PR is merged on GitHub and no
    worktree is needed (CFactory#457). Only the no-PR local merge requires it.
    """
    import subprocess

    # This handler uses ``logger`` (e.g. when clearing internal merge-blocking
    # files) but — unlike its sibling handlers — never bound it, so that path
    # raised NameError → HTTP 500 on Approve (PR + merge). Bind it locally,
    # matching the per-function pattern used elsewhere in this module.
    logger = logging.getLogger(__name__)

    if options is None:
        options = WorktreeMergeOptions()

    # Parse task_id to get spec_id
    # task_id could be "project_id:spec_id" or just "spec_id"
    if ":" in task_id:
        project_id, spec_id = task_id.split(":", 1)
        # Barrier BEFORE spec_id reaches any path expression (#1056).
        try:
            spec_id = safe_spec_component(spec_id)
        except ValueError:
            return {"success": False, "error": "Invalid task ID format"}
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

    # Find the worktree. CFactory#457: its absence is checked only on the
    # local-merge fallback below. Merging the PR (#1076) and resolving the
    # branch (#1073) need no worktree, and cleanups remove it long before the
    # reviewer clicks Approve.
    worktree_path = project_path / ".aifactory" / "worktrees" / "tasks" / spec_id

    # Get the branch name from the worktree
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
        base_branch = "develop"

    # #1073: same defect as create-pr -- the worktree's HEAD is the base branch
    # under the kubejob backend, so merging it would have been a no-op merge of
    # main into main. Resolve the branch that actually holds the work.
    # CFactory#457: fetch origin and retry on a miss (kubejob builds).
    worktree_branch, branch_error = resolve_task_branch_fetching(
        worktree_path=worktree_path,
        project_path=project_path,
        spec_id=spec_id,
        base_branch=base_branch,
    )
    if not worktree_branch:
        return {
            "success": False,
            "error": f"Could not determine task branch: {branch_error}",
        }

    # The branch lookup above may fetch; a pause written meanwhile counts.
    require_unpaused(spec_dir)

    # #1076: merge the PULL REQUEST, not a local branch, when one exists.
    #
    # The local `git merge` below updates the control plane's own checkout and
    # never pushes -- there is not one push in this handler -- so GitHub never
    # saw the result and the PR stayed open. Under the kubejob build backend it
    # cannot even do that: the branch lives in the build's separate clone and on
    # origin, so `git merge <branch>` in the project repo fails with "not
    # something we can merge".
    #
    # The PR is the artefact the button's own label refers to, exists for both
    # build backends, and merging it is visible to everyone rather than to one
    # pod's filesystem.
    # A worker thread, so the org's token can be minted off the event loop (#1700).
    pr_merged, pr_detail = await asyncio.to_thread(
        merge_pull_request, project_path, worktree_branch, spec_dir=spec_dir
    )
    if pr_merged:
        return approved(project_path, spec_id, pr_detail)
    if pr_detail:
        # A PR exists and GitHub REFUSED the merge (conflicts, required checks,
        # branch protection). Falling through to a local merge would report
        # success for something GitHub declined.
        return {"success": False, "error": pr_detail}

    # No PR for this branch: the historical local-merge path, which merges the
    # branch into this checkout and so does need the task's worktree.
    if not worktree_path.exists():
        return {"success": False, "error": "No worktree found for this task"}

    try:
        try:
            pins = merge_driver_pins(project_path)
        except RuntimeError:
            return {
                "success": False,
                "error": "Merge refused: cannot read merge drivers (#1761)",
            }
        # Pinned: the branch can move between the check below and the merge.
        commit = _commit_id(project_path, worktree_branch)
        message = f"Merge branch '{worktree_branch}'"
        merge_cmd = ["git", *pins, "merge", "-m", message, commit]
        if options.noCommit:
            merge_cmd.append("--no-commit")

        if refusal := await _merge_refusal(project_path, commit, pins):
            return {"success": False, "error": refusal}

        # The lookups above were slow; a pause written meanwhile counts.
        require_unpaused(spec_dir)
        result = subprocess.run(
            merge_cmd,
            cwd=project_path,
            capture_output=True,
            text=True,
            check=True,
            env=child_env(),
        )

        # Newer work on the branch would lose its worktree and count as approved.
        if moved := _branch_moved(project_path, worktree_path, worktree_branch, commit):
            return {"success": False, "error": moved}

        # Clean up worktree after successful merge
        worktree_deleted = False
        branch_deleted = False
        try:
            # Remove git worktree
            cleanup_result = subprocess.run(
                ["git", "worktree", "remove", str(worktree_path), "--force"],
                cwd=project_path,
                capture_output=True,
                text=True,
                env=child_env(),
            )
            worktree_deleted = cleanup_result.returncode == 0
        except OSError as e:
            logger.warning(f"Failed to remove worktree after merge: {e}")

        # Again, now that nothing can commit there any more. Not inside a cleanup
        # handler: an error here must not end in an approval.
        if moved := _branch_moved(project_path, worktree_path, worktree_branch, commit):
            return {"success": False, "error": moved}

        try:
            # Delete the branch (it's merged now)
            branch_result = subprocess.run(
                ["git", "branch", "-d", worktree_branch],
                cwd=project_path,
                capture_output=True,
                text=True,
                env=child_env(),
            )
            branch_deleted = branch_result.returncode == 0
        except Exception as e:
            logger.warning(f"Failed to cleanup worktree after merge: {e}")
            # Don't fail the merge just because cleanup failed

        # #1071: the merge IS the approval -- see _approved. Success path only:
        # a conflict or a failed merge returns below and must never be recorded
        # as done.
        return approved(
            project_path,
            spec_id,
            f"Successfully merged {worktree_branch} into {base_branch}",
            output=result.stdout,
            worktreeDeleted=worktree_deleted,
            branchDeleted=branch_deleted,
        )

    except subprocess.CalledProcessError as e:
        # Check if it's a conflict
        if "CONFLICT" in e.stdout or "CONFLICT" in e.stderr:
            return {
                "success": False,
                "error": "Merge conflicts detected. Please resolve manually.",
                "conflicts": True,
                "output": e.stdout + e.stderr,
            }
        # git names the user's files that are in the way; a reference id does not.
        blocked = "would be overwritten by merge" in e.stderr
        return {
            "success": False,
            "error": e.stderr.strip()
            if blocked
            else client_error(logger, "Merge failed", e),
            "output": e.stdout + e.stderr,
        }


@router.get("/{task_id}/worktree/status")
async def get_worktree_status(
    task_id: str, _access: dict = Depends(require_task_access("viewer"))
):
    """
    Get the status of a task's worktree.
    Returns information about the worktree including changed files count,
    additions/deletions, and whether it exists.
    """
    import subprocess

    # Parse task_id to get project_id and spec_id
    if ":" in task_id:
        project_id, spec_id = task_id.split(":", 1)
    else:
        # task_id is just the spec_id, search for project
        spec_id = task_id
        project_id = None

    # Barrier AFTER the if/else, so it covers BOTH branches (#1056) - the
    # bare-id branch carries request data just the same. This endpoint reports
    # existence, so a component that could never name a real spec reports
    # "does not exist" rather than erroring.
    try:
        spec_id = safe_spec_component(spec_id)
    except ValueError:
        return {"success": True, "data": {"exists": False}}

    # Find project path
    projects_data = load_projects()
    if not projects_data:
        return {
            "success": True,
            "data": {
                "exists": False,
            },
        }

    # Handle both dict format (id -> project) and list format
    project_path = None
    if isinstance(projects_data, dict):
        if project_id and project_id in projects_data:
            project_path = Path(projects_data[project_id]["path"])
        else:
            # Search all projects for this spec
            for proj in projects_data.values():
                path = Path(proj["path"])
                if (path / ".aifactory" / "specs" / spec_id).exists():
                    project_path = path
                    break
    else:
        for project in projects_data:
            path = Path(project.get("path", ""))
            if (project_id and project.get("id") == project_id) or (
                path / ".aifactory" / "specs" / spec_id
            ).exists():
                project_path = path
                break

    if not project_path:
        return {
            "success": True,
            "data": {
                "exists": False,
            },
        }

    # Check for worktree
    worktree_path = project_path / ".aifactory" / "worktrees" / "tasks" / spec_id

    if not worktree_path.exists():
        return {
            "success": True,
            "data": {
                "exists": False,
            },
        }

    # Get base branch from main project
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
        base_branch = "develop"

    # #1082: under the kubejob backend the worktree's HEAD is the BASE branch
    # -- reading it reported branch=main, 0 commits ahead, 0 files changed for
    # a task whose work sat pushed on origin. Resolve the real task branch.
    worktree_branch, work_ref, _branch_reason = resolve_work_ref(
        worktree_path=worktree_path,
        project_path=project_path,
        spec_id=spec_id,
        base_branch=base_branch,
    )
    if not work_ref:
        # No task branch anywhere: fall back to the worktree HEAD, the legacy
        # read, which honestly reports zero changes in that state.
        try:
            result = subprocess.run(
                ["git", "rev-parse", "--abbrev-ref", "HEAD"],
                cwd=worktree_path,
                capture_output=True,
                text=True,
                check=True,
                env=child_env(),
            )
            worktree_branch = result.stdout.strip()
        except subprocess.CalledProcessError:
            worktree_branch = f"aifactory/{spec_id}"
        work_ref = worktree_branch

    # Count commits ahead
    try:
        result = subprocess.run(
            ["git", "rev-list", "--count", f"{base_branch}..{work_ref}"],
            cwd=project_path,
            capture_output=True,
            text=True,
            check=True,
            env=child_env(),
        )
        commit_count = int(result.stdout.strip())
    except (subprocess.CalledProcessError, ValueError):
        commit_count = 0

    # Get changed files stats
    files_changed = 0
    additions = 0
    deletions = 0

    try:
        result = subprocess.run(
            [
                "git",
                "diff",
                "--no-ext-diff",
                "--no-textconv",
                "--stat",
                f"{base_branch}...{work_ref}",
            ],
            cwd=project_path,
            capture_output=True,
            text=True,
            check=True,
            env=child_env(),
        )
        # Parse the last line for summary (e.g., "5 files changed, 100 insertions(+), 20 deletions(-)")
        lines = result.stdout.strip().split("\n")
        if lines:
            summary_line = lines[-1]
            import re

            files_match = re.search(r"(\d+) files? changed", summary_line)
            if files_match:
                files_changed = int(files_match.group(1))
            insert_match = re.search(r"(\d+) insertions?\(\+\)", summary_line)
            if insert_match:
                additions = int(insert_match.group(1))
            del_match = re.search(r"(\d+) deletions?\(-\)", summary_line)
            if del_match:
                deletions = int(del_match.group(1))
    except subprocess.CalledProcessError:
        # Stats-only: a failure here reports 0 files/insertions/deletions,
        # which can look identical to "no changes" — log so it's not silent.
        logger.warning(
            "git diff --stat failed for %s...%s in %s",
            sanitize_log(base_branch),
            sanitize_log(work_ref),
            sanitize_log(project_path),
            exc_info=True,
        )

    return {
        "success": True,
        "data": {
            "exists": True,
            "worktreePath": str(worktree_path),
            "branch": worktree_branch,
            "baseBranch": base_branch,
            "commitCount": commit_count,
            "filesChanged": files_changed,
            "additions": additions,
            "deletions": deletions,
        },
    }


@router.get("/{task_id}/worktree/diff")
@honest_status
async def get_worktree_diff(
    task_id: str, _access: dict = Depends(require_task_access("viewer"))
):
    """
    Get the diff details for a task's worktree.
    Returns detailed file-by-file changes between the worktree branch and base branch.
    """
    import subprocess

    # Parse task_id to get project_id and spec_id
    if ":" in task_id:
        project_id, spec_id = task_id.split(":", 1)
    else:
        spec_id = task_id
        project_id = None

    # Barrier AFTER the if/else, so it covers BOTH branches (#1056). It used to
    # sit inside the split branch only, which left the bare-id branch feeding
    # an unvalidated request value straight into the specs path below.
    try:
        spec_id = safe_spec_component(spec_id)
    except ValueError:
        return {"success": False, "error": "Invalid task ID format"}

    # Find project path
    projects_data = load_projects()
    if not projects_data:
        return {"success": False, "error": "No projects configured"}

    # Handle both dict format (id -> project) and list format
    project_path = None
    if isinstance(projects_data, dict):
        if project_id and project_id in projects_data:
            project_path = Path(projects_data[project_id]["path"])
        else:
            for proj in projects_data.values():
                path = Path(proj["path"])
                if (path / ".aifactory" / "specs" / spec_id).exists():
                    project_path = path
                    break
    else:
        for project in projects_data:
            path = Path(project.get("path", ""))
            if (project_id and project.get("id") == project_id) or (
                path / ".aifactory" / "specs" / spec_id
            ).exists():
                project_path = path
                break

    if not project_path:
        return {"success": False, "error": f"Project not found for task {task_id}"}

    # Check for worktree
    worktree_path = project_path / ".aifactory" / "worktrees" / "tasks" / spec_id

    if not worktree_path.exists():
        return {"success": False, "error": "No worktree found for this task"}

    # Get base branch from main project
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
        base_branch = "develop"

    # #1082: THE review surface. Under the kubejob backend the worktree's HEAD
    # is the BASE branch, so diffing it showed the reviewer an EMPTY diff --
    # every human_review approval since the kubejob flip was made against
    # nothing. Resolve the branch the build pushed and diff that.
    worktree_branch, work_ref, _branch_reason = resolve_work_ref(
        worktree_path=worktree_path,
        project_path=project_path,
        spec_id=spec_id,
        base_branch=base_branch,
    )
    if not work_ref:
        # No task branch anywhere: fall back to the worktree HEAD, the legacy
        # read (its untracked-file fallback below still applies).
        try:
            result = subprocess.run(
                ["git", "rev-parse", "--abbrev-ref", "HEAD"],
                cwd=worktree_path,
                capture_output=True,
                text=True,
                check=True,
                env=child_env(),
            )
            worktree_branch = result.stdout.strip()
        except subprocess.CalledProcessError:
            worktree_branch = f"aifactory/{spec_id}"
        work_ref = worktree_branch

    # Get detailed diff with numstat
    files = []
    try:
        result = subprocess.run(
            [
                "git",
                "diff",
                "--no-ext-diff",
                "--no-textconv",
                "--numstat",
                f"{base_branch}...{work_ref}",
            ],
            cwd=project_path,
            capture_output=True,
            text=True,
            check=True,
            env=child_env(),
        )
        for line in result.stdout.strip().split("\n"):
            if line:
                parts = line.split("\t")
                if len(parts) >= 3:
                    added = parts[0]
                    deleted = parts[1]
                    path = parts[2]
                    # Handle binary files (show as -)
                    additions = int(added) if added != "-" else 0
                    deletions = int(deleted) if deleted != "-" else 0
                    files.append(
                        {
                            "path": path,
                            "status": "modified",  # Will be refined below
                            "additions": additions,
                            "deletions": deletions,
                        }
                    )
    except subprocess.CalledProcessError:
        # THE review surface (#1082): a silently-empty `files` here is the
        # exact "reviewer approves nothing" failure mode already patched
        # once for this endpoint, so a git failure must be logged, not just
        # absorbed. The new-file fallback below only covers untracked files,
        # not this diff, so it does not fully compensate.
        logger.warning(
            "git diff --numstat failed for %s...%s in %s",
            sanitize_log(base_branch),
            sanitize_log(work_ref),
            sanitize_log(project_path),
            exc_info=True,
        )

    # Get file statuses (A/M/D/R)
    try:
        result = subprocess.run(
            [
                "git",
                "diff",
                "--no-ext-diff",
                "--no-textconv",
                "--name-status",
                f"{base_branch}...{work_ref}",
            ],
            cwd=project_path,
            capture_output=True,
            text=True,
            check=True,
            env=child_env(),
        )
        status_map = {}
        for line in result.stdout.strip().split("\n"):
            if line:
                parts = line.split("\t")
                if len(parts) >= 2:
                    status_code = parts[0][0]  # First char (R100 -> R)
                    filename = parts[-1]  # Last part is the filename
                    status = "modified"
                    if status_code == "A":
                        status = "added"
                    elif status_code == "D":
                        status = "deleted"
                    elif status_code == "R":
                        status = "renamed"
                    elif status_code == "M":
                        status = "modified"
                    status_map[filename] = status

        # Update files with proper status
        for f in files:
            if f["path"] in status_map:
                f["status"] = status_map[f["path"]]
    except subprocess.CalledProcessError:
        # Non-fatal: files[] keeps its default "modified" status. Log so a
        # git failure isn't indistinguishable from "nothing was renamed".
        logger.warning(
            "git diff --name-status failed for %s...%s in %s",
            sanitize_log(base_branch),
            sanitize_log(work_ref),
            sanitize_log(project_path),
            exc_info=True,
        )

    # Filter out internal aifactory files and agent artifacts (not relevant for user review)
    INTERNAL_FILES = {".aifactory-security.json", ".aifactory-status"}
    INTERNAL_PREFIXES = (".aifactory/", "VERIFICATION_REPORT", "LANGUAGE_CHOICE")
    files = [
        f
        for f in files
        if f["path"] not in INTERNAL_FILES
        and not any(f["path"].startswith(p) for p in INTERNAL_PREFIXES)
    ]

    # Fallback: if git diff shows no user-facing files but worktree has changes,
    # list files that exist in worktree but not in the main project
    if not files and worktree_path.exists():
        for f in worktree_path.iterdir():
            # Skip internal files, directories, and dotfiles
            if f.name.startswith(".") or f.name.startswith("__") or f.is_dir():
                continue
            if f.name in INTERNAL_FILES or any(
                f.name.startswith(p) for p in INTERNAL_PREFIXES
            ):
                continue
            # Check if this file exists in the main project
            main_file = project_path / f.name
            if not main_file.exists():
                # New file created by the agent
                try:
                    content = f.read_text(errors="replace")
                    line_count = content.count("\n") + (
                        1 if content and not content.endswith("\n") else 0
                    )
                    # Generate a unified diff for display
                    diff_lines = ["--- /dev/null", f"+++ b/{f.name}"]
                    diff_lines.append(f"@@ -0,0 +1,{line_count} @@")
                    for line in content.splitlines():
                        diff_lines.append(f"+{line}")
                    synthetic_diff = "\n".join(diff_lines) + "\n"
                except OSError:
                    line_count = 0
                    synthetic_diff = ""
                files.append(
                    {
                        "path": f.name,
                        "status": "added",
                        "additions": line_count,
                        "deletions": 0,
                        "diff": synthetic_diff,
                    }
                )

    # Get actual diff content for each file
    for f in files:
        try:
            result = subprocess.run(
                [
                    "git",
                    "diff",
                    "--no-ext-diff",
                    "--no-textconv",
                    f"{base_branch}...{work_ref}",
                    "--",
                    f["path"],
                ],
                cwd=project_path,
                capture_output=True,
                text=True,
                check=True,
                env=child_env(),
            )
            f["diff"] = result.stdout
        except subprocess.CalledProcessError:
            # If diff fails for a file, leave diff empty
            f["diff"] = ""

    # Generate summary
    total_additions = sum(f["additions"] for f in files)
    total_deletions = sum(f["deletions"] for f in files)
    summary = f"{len(files)} files changed, +{total_additions} -{total_deletions}"

    return {
        "success": True,
        "data": {
            "files": files,
            "summary": summary,
            "branch": worktree_branch,
            "baseBranch": base_branch,
        },
    }


@router.post("/{task_id}/worktree/discard")
@honest_status
async def discard_worktree(
    task_id: str, _access: dict = Depends(require_task_access("admin"))
):
    """
    Discard/delete the worktree for a task.
    Removes the worktree directory and optionally the branch.
    """
    # Parse task_id to get spec_id
    # task_id could be "project_id:spec_id" or just "spec_id"
    if ":" in task_id:
        project_id, spec_id = task_id.split(":", 1)
        # Barrier BEFORE spec_id reaches any path expression (#1056).
        try:
            spec_id = safe_spec_component(spec_id)
        except ValueError:
            return {"success": False, "error": "Invalid task ID format"}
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
        # task_id is just the spec_id, need to find project from context
        return {
            "success": False,
            "error": "Task ID must include project ID (format: project_id:spec_id)",
        }

    # Find the worktree
    worktree_path = project_path / ".aifactory" / "worktrees" / "tasks" / spec_id

    if not worktree_path.exists():
        return {"success": False, "error": "No worktree found for this task"}

    try:
        # #1082: DISCOVER the branch, do not spell it. This read
        # `f"aifactory/{spec_id}"`, which is the one thing
        # services/task_branch.py exists to stop -- the `aifactory/` convention
        # is owned by core.worktree.get_branch_name, and a second copy of it
        # here drifts silently. The failure was invisible: `git branch -D` runs
        # with capture_output and its returncode is never checked, so a wrong
        # name deleted nothing and still reported success.
        base_branch = current_branch(project_path)
        branch_name, branch_error = resolve_task_branch(
            worktree_path=worktree_path,
            project_path=project_path,
            spec_id=spec_id,
            base_branch=base_branch,
        )
        # Unresolved means we could not identify the task's branch. Skip the
        # delete rather than guess: this endpoint destroys, and deleting a
        # branch nobody identified is worse than leaving one behind.
        if branch_name == base_branch:
            branch_name, branch_error = None, "resolved to the base branch"

        # Remove worktree using git command
        result = subprocess.run(
            ["git", "worktree", "remove", "--force", str(worktree_path)],
            cwd=project_path,
            capture_output=True,
            text=True,
            env=child_env(),
        )

        if result.returncode != 0:
            # Fallback: force delete directory
            if worktree_path.exists():
                shutil.rmtree(worktree_path, ignore_errors=True)

        # Prune worktrees
        subprocess.run(
            ["git", "worktree", "prune"],
            cwd=project_path,
            capture_output=True,
            text=True,
            env=child_env(),
        )

        # Delete the local branch, only if we identified one.
        deleted_branch: str | None = None
        if branch_name:
            delete = subprocess.run(
                ["git", "branch", "-D", branch_name],
                cwd=project_path,
                capture_output=True,
                text=True,
                check=False,
                env=child_env(),
            )
            # Report what git DID, not what we asked it to do. `git branch -D`
            # fails when the branch is checked out in another worktree, and the
            # previous version reported branchDeleted regardless -- the same
            # unverified claim this endpoint was being fixed for.
            if delete.returncode == 0:
                deleted_branch = branch_name
            else:
                branch_error = (delete.stderr or "").strip() or "git branch -D failed"

        return {
            "success": True,
            "data": {
                "discarded": True,
                # Report the ARTEFACT, not just that the endpoint ran (#1082).
                # "Successfully discarded" was returned whether or not a branch
                # was found or deleted, so a caller could not tell a full
                # discard from a worktree-only one.
                "branchDeleted": deleted_branch,
                "branchReason": branch_error if deleted_branch is None else None,
                # The prose must agree with the structured fields above. It used
                # to say "and branch X" whenever a branch was IDENTIFIED, so a
                # failed `git branch -D` produced a message claiming the branch
                # was gone next to branchDeleted=null saying it wasn't (#1082).
                "message": (
                    f"Successfully discarded worktree for {spec_id}"
                    + _branch_suffix(deleted_branch, branch_name, branch_error)
                ),
            },
        }
    except Exception as e:
        return {
            "success": False,
            "error": client_error(logger, "Failed to discard worktree", e),
        }
