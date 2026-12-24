#!/usr/bin/env python3
"""
Workspace Merge Operations
==========================

The complex merge half of workspace management, for workspaces isolated as
Git worktrees under .aifactory/worktrees/tasks/{spec-name}/.

Sibling modules in this package:
- Models and enums: models.py
- Git utilities: git_utils.py
- Setup functions: setup.py
- Display functions: display.py
- Finalization: finalization.py

This file used to sit BESIDE the package as core/workspace.py, where Python
could never import it — a package always wins over a same-named module — so
__init__.py loaded it by path under the name "workspace_module". It now lives
inside the package and is reachable by its real name, core.workspace.merge.

Public API is re-exported from __init__.py.
"""

import shlex
import shutil
import subprocess
from collections.abc import Callable
from functools import partial
from pathlib import Path

from core.child_env import child_env, merge_driver_pins
from ui import (
    Icons,
    bold,
    box,
    error,
    highlight,
    icon,
    muted,
    print_status,
    success,
    warning,
)
from worktree import WorktreeError, WorktreeManager, merge_retry_hint, merge_tree

# Import debug utilities
try:
    from debug import (
        debug,
        debug_detailed,
        debug_error,
        debug_success,
        debug_verbose,
        debug_warning,
        is_debug_enabled,
    )
except ImportError:

    def debug(*args, **kwargs):
        pass

    def debug_detailed(*args, **kwargs):
        pass

    def debug_verbose(*args, **kwargs):
        pass

    def debug_success(*args, **kwargs):
        pass

    def debug_error(*args, **kwargs):
        pass

    def debug_warning(*args, **kwargs):
        pass

    def is_debug_enabled():
        return False


# Import merge system
from merge import (
    FileTimelineTracker,
    MergeOrchestrator,
)

from .display import (
    print_conflict_info as _print_conflict_info,
)
from .display import (
    print_merge_success as _print_merge_success,
)
from .display import (
    show_build_summary,
)
from .git_utils import (
    MAX_PARALLEL_AI_MERGES,
    _is_magestic_ai_file,
    get_existing_build_worktree,
)
from .git_utils import (
    apply_path_mapping as _apply_path_mapping,
)
from .git_utils import (
    detect_file_renames as _detect_file_renames,
)
from .git_utils import (
    get_changed_files_from_branch as _get_changed_files_from_branch,
)
from .git_utils import (
    get_file_content_from_ref as _get_file_content_from_ref,
)
from .git_utils import (
    is_lock_file as _is_lock_file,
)
from .git_utils import (
    validate_merged_syntax as _validate_merged_syntax,
)

# Import from refactored modules in core/workspace/
from .models import (
    MergeLock,
    MergeLockError,
    ParallelMergeResult,
    ParallelMergeTask,
)

MODULE = "workspace"

# The following functions are now imported from refactored modules above.
# They are kept here only to avoid breaking the existing code that still needs
# the complex merge operations below.

# Remaining complex merge operations that reference each other:
# - merge_existing_build
# - _try_smart_merge
# - _try_smart_merge_inner
# - _check_git_conflicts
# - _resolve_git_conflicts_with_ai
# - _create_async_claude_client
# - _async_ai_call
# - _merge_file_with_ai_async
# - _run_parallel_merges
# - _record_merge_completion
# - _get_task_intent
# - _get_recent_merges_context
# - _merge_file_with_ai
# - _heuristic_merge


def merge_existing_build(
    project_dir: Path,
    spec_name: str,
    no_commit: bool = False,
    use_smart_merge: bool = True,
    base_branch: str | None = None,
) -> bool:
    """
    Merge an existing build into the project using intent-aware merge.

    Called when user runs: python aifactory/run.py --spec X --merge

    This uses the MergeOrchestrator to:
    1. Analyze semantic changes from the task
    2. Detect potential conflicts with main branch
    3. Auto-merge compatible changes
    4. Use AI for ambiguous conflicts (if enabled)
    5. Fall back to git merge for remaining changes

    Args:
        project_dir: The project directory
        spec_name: Name of the spec
        no_commit: If True, merge changes but don't commit (stage only for review in IDE)
        use_smart_merge: If True, use intent-aware merge (default True)
        base_branch: The branch the task was created from (for comparison). If None, auto-detect.

    Returns:
        True if merge succeeded
    """
    worktree_path = get_existing_build_worktree(project_dir, spec_name)

    if not worktree_path:
        print()
        print_status(f"No existing build found for '{spec_name}'.", "warning")
        print()
        print("To start a new build:")
        print(highlight(f"  python aifactory/run.py --spec {spec_name}"))
        return False

    # Detect current branch - this is where user wants changes merged
    # Normal workflow: user is on their feature branch (e.g., version/2.5.5)
    # and wants to merge the spec changes into it, then PR to main
    current_branch_result = subprocess.run(
        ["git", "rev-parse", "--abbrev-ref", "HEAD"],
        cwd=project_dir,
        capture_output=True,
        text=True,
    )
    current_branch = (
        current_branch_result.stdout.strip()
        if current_branch_result.returncode == 0
        else None
    )

    spec_branch = f"aifactory/{spec_name}"

    # Don't merge a branch into itself
    if current_branch == spec_branch:
        print()
        print_status(
            "You're on the spec branch. Switch to your target branch first.", "warning"
        )
        print()
        print("Example:")
        print(highlight("  git checkout main  # or your feature branch"))
        print(highlight(f"  python aifactory/run.py --spec {spec_name} --merge"))
        return False

    if no_commit:
        content = [
            bold(f"{icon(Icons.SUCCESS)} STAGING BUILD FOR REVIEW"),
            "",
            muted("Changes will be staged but NOT committed."),
            muted("Review in your IDE, then commit when ready."),
        ]
    else:
        content = [
            bold(f"{icon(Icons.SUCCESS)} ADDING BUILD TO YOUR PROJECT"),
        ]
    print()
    print(box(content, width=60, style="heavy"))

    # Use current branch as merge target (not auto-detected main/master)
    manager = WorktreeManager(project_dir, base_branch=current_branch)
    show_build_summary(manager, spec_name)
    print()

    # Try smart merge first if enabled
    if use_smart_merge:
        smart_result = _try_smart_merge(
            project_dir,
            spec_name,
            worktree_path,
            manager,
            no_commit=no_commit,
            task_source_branch=base_branch,
        )

        if smart_result is not None:
            # Smart merge handled it (success or identified conflicts)
            if smart_result.get("success"):
                # Check if smart merge resolved git conflicts or path-mapped files
                stats = smart_result.get("stats", {})
                had_conflicts = stats.get("conflicts_resolved", 0) > 0
                # #2380: a preview counts the files but writes none of them.
                files_merged = stats.get(
                    "files_merged", 0
                ) > 0 and not smart_result.get("preview_only")
                ai_assisted = stats.get("ai_assisted", 0) > 0

                if had_conflicts or files_merged or ai_assisted:
                    # Git conflicts were resolved OR path-mapped files were AI merged
                    # Changes are already written and staged - no need for git merge
                    _print_merge_success(
                        no_commit, stats, spec_name=spec_name, keep_worktree=True
                    )

                    # Don't auto-delete worktree - let user test and manually cleanup
                    # User can delete with: python aifactory/run.py --spec <name> --discard
                    # Or via UI "Delete Worktree" button

                    return True
                else:
                    # No conflicts and no files merged - do standard git merge
                    success_result = manager.merge_worktree(
                        spec_name, delete_after=False, no_commit=no_commit
                    )
                    if success_result:
                        _print_merge_success(
                            no_commit, stats, spec_name=spec_name, keep_worktree=True
                        )
                        return True
                    # Running the same merge again below cannot change the answer.
                    print_status(
                        "The build was not merged. See the message above.", "error"
                    )
                    return False
            elif smart_result.get("refused"):
                return False
            elif smart_result.get("git_conflicts"):
                # Had git conflicts that AI couldn't fully resolve
                resolved = smart_result.get("resolved", [])
                remaining = smart_result.get("conflicts", [])

                if resolved:
                    print()
                    print_status(f"AI resolved {len(resolved)} file(s)", "success")

                if remaining:
                    print()
                    print_status(
                        f"{len(remaining)} conflict(s) require manual resolution:",
                        "warning",
                    )
                    # Dicts, which _print_conflict_info cannot print (#2380).
                    for conflict in remaining:
                        print(f"    {conflict['file']}: {conflict['reason']}")  # noqa: T201

                    # Changes for resolved files are staged, remaining need manual work
                    print()
                    print("The resolved files are staged. For remaining conflicts:")
                    print(muted("  1. Manually resolve the conflicting files"))
                    print(muted("  2. git add <resolved-files>"))
                    print(muted("  3. git commit"))
                    return False
            elif smart_result.get("conflicts"):
                # Has semantic conflicts that need resolution
                _print_conflict_info(smart_result)
                print()
                print(muted("Attempting git merge anyway..."))
                print()

    # Fall back to standard git merge
    success_result = manager.merge_worktree(
        spec_name, delete_after=False, no_commit=no_commit
    )

    if success_result:
        print()
        if no_commit:
            print_status("Changes are staged in your working directory.", "success")
            print()
            print("Review the changes in your IDE, then commit:")
            print(highlight("  git commit -m 'your commit message'"))
            print()
            print("When satisfied, delete the worktree:")
            print(muted(f"  python aifactory/run.py --spec {spec_name} --discard"))
        else:
            print_status("Your feature has been added to your project.", "success")
            print()
            print("When satisfied, delete the worktree:")
            print(muted(f"  python aifactory/run.py --spec {spec_name} --discard"))
        return True
    else:
        print()
        print_status("The build was not merged. See the message above.", "error")
        return False


def _try_smart_merge(
    project_dir: Path,
    spec_name: str,
    worktree_path: Path,
    manager: WorktreeManager,
    no_commit: bool = False,
    task_source_branch: str | None = None,
) -> dict | None:
    """
    Try to use the intent-aware merge system.

    This handles both semantic conflicts (parallel tasks) and git conflicts
    (branch divergence) by using AI to intelligently merge files.

    Uses a lock file to prevent concurrent merges for the same spec.

    Args:
        task_source_branch: The branch the task was created from (for comparison).
                           If None, auto-detect.

    Returns:
        Dict with results, or None if smart merge not applicable
    """
    # Quick Win 5: Acquire merge lock to prevent concurrent operations
    try:
        with MergeLock(project_dir, spec_name):
            return _try_smart_merge_inner(
                project_dir,
                spec_name,
                worktree_path,
                manager,
                no_commit,
                task_source_branch=task_source_branch,
            )
    except MergeLockError as e:
        print(warning(f"  {e}"))
        return {
            "success": False,
            "error": str(e),
            "conflicts": [],
        }


def _try_smart_merge_inner(
    project_dir: Path,
    spec_name: str,
    worktree_path: Path,
    manager: WorktreeManager,
    no_commit: bool = False,
    task_source_branch: str | None = None,
) -> dict | None:
    """Inner implementation of smart merge (called with lock held)."""
    debug(
        MODULE,
        "=== SMART MERGE START ===",
        spec_name=spec_name,
        worktree_path=str(worktree_path),
        no_commit=no_commit,
    )

    try:
        print(muted("  Analyzing changes with intent-aware merge..."))

        # Capture worktree state in FileTimelineTracker before merge.
        #
        # #1089: --merge runs on the control plane, where a kubejob build's
        # worktree is a clone left on the base branch. The manager owns branch
        # discovery, so the ref is resolved once here and passed down rather
        # than re-derived inside the timeline subsystem.
        try:
            timeline_tracker = FileTimelineTracker(project_dir)
            timeline_tracker.capture_worktree_state(
                spec_name,
                worktree_path,
                work_ref=manager.discover_pushed_ref(spec_name),
            )
            debug(MODULE, "Captured worktree state for timeline tracking")
        except Exception as e:
            debug_warning(MODULE, f"Could not capture worktree state: {e}")

        # Initialize the orchestrator
        debug(
            MODULE,
            "Initializing MergeOrchestrator",
            project_dir=str(project_dir),
            enable_ai=True,
        )
        orchestrator = MergeOrchestrator(
            project_dir,
            enable_ai=True,  # Enable AI for ambiguous conflicts
            dry_run=False,
        )

        # Refresh evolution data from the worktree
        # Use task_source_branch (where task branched from) for comparing what files changed
        # If not provided, auto-detection will find main/master
        debug(
            MODULE,
            "Refreshing evolution data from git",
            spec_name=spec_name,
            task_source_branch=task_source_branch,
        )
        orchestrator.evolution_tracker.refresh_from_git(
            spec_name, worktree_path, target_branch=task_source_branch
        )

        # Check for git-level conflicts first (branch divergence)
        debug(MODULE, "Checking for git-level conflicts")
        git_conflicts = _check_git_conflicts(project_dir, spec_name)

        debug_detailed(
            MODULE,
            "Git conflict check result",
            has_conflicts=git_conflicts.get("has_conflicts"),
            conflicting_files=git_conflicts.get("conflicting_files", []),
            base_branch=git_conflicts.get("base_branch"),
        )

        if git_conflicts.get("has_conflicts"):
            print(
                muted(
                    f"  Branch has diverged from {git_conflicts.get('base_branch', 'main')}"
                )
            )
            print(
                muted(
                    f"  Conflicting files: {len(git_conflicts.get('conflicting_files', []))}"
                )
            )

            debug(
                MODULE,
                "Starting AI conflict resolution",
                num_conflicts=len(git_conflicts.get("conflicting_files", [])),
            )

            # Try to resolve git conflicts with AI
            resolution_result = _resolve_git_conflicts_with_ai(
                project_dir,
                spec_name,
                worktree_path,
                git_conflicts,
                orchestrator,
                no_commit=no_commit,
            )

            if resolution_result.get("success"):
                debug_success(
                    MODULE,
                    "AI conflict resolution succeeded",
                    resolved_files=resolution_result.get("resolved_files", []),
                    stats=resolution_result.get("stats", {}),
                )
                return resolution_result
            else:
                # AI couldn't resolve all conflicts
                debug_error(
                    MODULE,
                    "AI conflict resolution failed",
                    remaining_conflicts=resolution_result.get(
                        "remaining_conflicts", []
                    ),
                    resolved_files=resolution_result.get("resolved_files", []),
                    error=resolution_result.get("error"),
                )
                return {
                    "success": False,
                    "conflicts": resolution_result.get("remaining_conflicts", []),
                    "resolved": resolution_result.get("resolved_files", []),
                    "git_conflicts": True,
                    "refused": resolution_result.get("refused"),
                    "error": resolution_result.get("error"),
                }

        # No git conflicts - proceed with semantic analysis
        debug(MODULE, "No git conflicts, proceeding with semantic analysis")
        preview = orchestrator.preview_merge([spec_name])

        files_to_merge = len(preview.get("files_to_merge", []))
        conflicts = preview.get("conflicts", [])
        auto_mergeable = preview.get("summary", {}).get("auto_mergeable", 0)

        print(muted(f"  Found {files_to_merge} files to merge"))

        if conflicts:
            print(muted(f"  Detected {len(conflicts)} potential conflict(s)"))
            print(muted(f"  Auto-mergeable: {auto_mergeable}/{len(conflicts)}"))

            # Check if any conflicts need human review
            needs_human = [c for c in conflicts if not c.get("can_auto_merge")]

            if needs_human:
                return {
                    "success": False,
                    "conflicts": needs_human,
                    "preview": preview,
                }

        # All conflicts can be auto-merged or no conflicts
        print(muted("  All changes compatible, proceeding with merge..."))
        return {
            "success": True,
            "preview_only": True,
            "stats": {
                "files_merged": files_to_merge,
                "auto_resolved": auto_mergeable,
            },
        }

    except WorktreeError as e:
        print(error(f"Error: merge refused: {e}"))  # noqa: T201
        return {"success": False, "refused": True}
    except Exception as e:
        # If smart merge fails, fall back to git
        import traceback

        print(muted(f"  Smart merge error: {e}"))
        traceback.print_exc()
        return None


def _check_git_conflicts(project_dir: Path, spec_name: str) -> dict:
    """
    Check for git-level conflicts WITHOUT modifying the working directory.

    Uses git merge-tree to check conflicts in-memory, avoiding HMR triggers
    from file system changes.

    Returns:
        Dict with has_conflicts, conflicting_files, etc.
    """
    import re

    spec_branch = f"aifactory/{spec_name}"
    result = {
        "has_conflicts": False,
        "conflicting_files": [],
        "base_branch": "main",
        "spec_branch": spec_branch,
    }

    try:
        # Get current branch
        base_result = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            cwd=project_dir,
            capture_output=True,
            text=True,
        )
        if base_result.returncode == 0:
            result["base_branch"] = base_result.stdout.strip()

        # Get merge base
        merge_base_result = subprocess.run(
            ["git", "merge-base", result["base_branch"], spec_branch],
            cwd=project_dir,
            capture_output=True,
            text=True,
        )
        if merge_base_result.returncode != 0:
            debug_warning(MODULE, "Could not find merge base")
            return result

        merge_base = merge_base_result.stdout.strip()

        # Get commit hashes
        main_commit_result = subprocess.run(
            ["git", "rev-parse", result["base_branch"]],
            cwd=project_dir,
            capture_output=True,
            text=True,
        )
        spec_commit_result = subprocess.run(
            ["git", "rev-parse", spec_branch],
            cwd=project_dir,
            capture_output=True,
            text=True,
        )

        if main_commit_result.returncode != 0 or spec_commit_result.returncode != 0:
            debug_warning(MODULE, "Could not resolve branch commits")
            return result

        main_commit = main_commit_result.stdout.strip()
        spec_commit = spec_commit_result.stdout.strip()

        # Use git merge-tree to check for conflicts WITHOUT touching working directory
        # Note: --write-tree mode only accepts 2 branches (it auto-finds the merge base)
        try:
            pins = merge_driver_pins(project_dir)
        except RuntimeError as exc:
            debug_warning(MODULE, f"Cannot read merge drivers: {exc}")
            result["has_conflicts"] = True
            return result

        merge_tree_result = merge_tree(
            project_dir,
            pins,
            result["base_branch"],  # Use branch names, not commit hashes
            spec_branch,
        )
        if merge_tree_result.returncode != 0:
            result["has_conflicts"] = True

            # Parse the output for conflicting files
            output = merge_tree_result.stdout + merge_tree_result.stderr
            for line in output.split("\n"):
                if "CONFLICT" in line:
                    match = re.search(
                        r"(?:Merge conflict in|CONFLICT.*?:)\s*(.+?)(?:\s*$|\s+\()",
                        line,
                    )
                    if match:
                        file_path = match.group(1).strip()
                        # Skip .aifactory files - they should never be merged
                        if (
                            file_path
                            and file_path not in result["conflicting_files"]
                            and not _is_magestic_ai_file(file_path)
                        ):
                            result["conflicting_files"].append(file_path)

            # Fallback: if we didn't parse conflicts, use diff to find files changed in both branches
            if not result["conflicting_files"]:
                main_files_result = subprocess.run(
                    [
                        "git",
                        "diff",
                        "--no-ext-diff",
                        "--no-textconv",
                        "--name-only",
                        merge_base,
                        main_commit,
                    ],
                    cwd=project_dir,
                    capture_output=True,
                    text=True,
                )
                main_files = (
                    set(main_files_result.stdout.strip().split("\n"))
                    if main_files_result.stdout.strip()
                    else set()
                )

                spec_files_result = subprocess.run(
                    [
                        "git",
                        "diff",
                        "--no-ext-diff",
                        "--no-textconv",
                        "--name-only",
                        merge_base,
                        spec_commit,
                    ],
                    cwd=project_dir,
                    capture_output=True,
                    text=True,
                )
                spec_files = (
                    set(spec_files_result.stdout.strip().split("\n"))
                    if spec_files_result.stdout.strip()
                    else set()
                )

                # Files modified in both = potential conflicts
                # Filter out .aifactory files - they should never be merged
                conflicting = main_files & spec_files
                result["conflicting_files"] = [
                    f for f in conflicting if not _is_magestic_ai_file(f)
                ]

    except WorktreeError:
        raise  # an old git is not a conflict
    except Exception as e:
        print(muted(f"  Error checking git conflicts: {e}"))

    return result


def _local_changes(
    project_dir: Path, paths: list[str], replaced: frozenset[str] = frozenset()
) -> list[str]:
    """Those of ``paths`` the AI merge must not write or delete (#2380).

    Local work of any kind, a symlink on the way (writing follows it), a hard
    link, or a flag that hides edits from git. A pending merge, or a failed git
    read, counts for all of them. A file in ``replaced`` is one the merge turns
    into a folder, so it does not block the paths under it.
    """

    def git(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(  # noqa: S603 - fixed argv, no shell
            ["git", *pins, "--literal-pathspecs", *args],  # noqa: S607
            cwd=project_dir,
            capture_output=True,
            text=True,
            # -z prints raw bytes; a name that is not UTF-8 must not raise.
            errors="surrogateescape",
            env=child_env(),
            check=False,
        )

    try:
        pins = merge_driver_pins(project_dir)
        pending = git("rev-parse", "-q", "--verify", "MERGE_HEAD")
        if pending.returncode != 1:
            return list(paths)
        blocked = []
        for path in paths:
            target = project_dir / path
            parents = list(Path(path).parents[:-1])  # not "."
            status = git(
                "status",
                "--porcelain",
                "-z",
                "--untracked-files=all",
                "--ignored",
                "--",
                path,
            )
            # The flags of this path, and of what is under it.
            listed = git("ls-files", "-v", "-z", "--", path)
            if (
                status.returncode != 0
                or status.stdout
                or listed.returncode != 0
                or any(
                    entry[:1].islower() or entry[:1] == "S"
                    for entry in listed.stdout.split("\0")
                )
                or any(
                    (project_dir / part).is_symlink() for part in [Path(path), *parents]
                )
                # A file where a folder is needed: status does not list it.
                or any(
                    (project_dir / part).exists()
                    and not (project_dir / part).is_dir()
                    and part.as_posix() not in replaced
                    for part in parents
                )
                or (target.is_file() and target.stat().st_nlink > 1)
            ):
                blocked.append(path)
        return blocked
    except (OSError, RuntimeError, ValueError):
        return list(paths)


def _checkout_from_ref(project_dir: Path, ref: str, path: str, pins: list[str]) -> None:
    """Write and stage ``path`` as ``ref`` has it: bytes, mode and links (#2384)."""
    target = project_dir / path
    # checkout would delete what the base committed under this folder.
    if target.is_dir():
        raise RuntimeError("a folder is in the way, left as it is")
    saved = (target.read_bytes(), target.stat().st_mode) if target.is_file() else None
    result = subprocess.run(  # noqa: S603 - fixed argv, no shell
        ["git", *pins, "--literal-pathspecs", "checkout", ref, "--", path],  # noqa: S607
        cwd=project_dir,
        capture_output=True,
        env=child_env(),  # pins core.hooksPath: no post-checkout hook
        check=False,
    )
    if result.returncode != 0:
        # checkout removes the old file before a required filter fails.
        if saved and not (target.is_file() and target.read_bytes() == saved[0]):
            target.write_bytes(saved[0])
            target.chmod(saved[1])
        raise RuntimeError(result.stderr.decode("utf-8", "replace").strip())


def _ignores_case(project_dir: Path) -> bool:
    """Whether the checkout's disk takes two spellings of a name for one file."""
    # shortcut: the repository folder speaks for the whole checkout; ask each
    # folder if one with its own case rule must be covered.
    try:
        return (project_dir / ".git").samefile(project_dir / ".GIT")
    except OSError:
        return False


def _case_clash(
    project_dir: Path, base_branch: str, changed: list[tuple[str, str]]
) -> str:
    """Why this disk cannot take the task's new names, or "" (#2414)."""
    if not _ignores_case(project_dir):
        return ""
    tree = subprocess.run(  # noqa: S603 - fixed argv, no shell
        ["git", "ls-tree", "-r", "-z", "--full-tree", "--name-only", base_branch],  # noqa: S607
        cwd=project_dir,
        capture_output=True,
        text=True,
        errors="surrogateescape",
        check=True,
    )

    def leading(path: str) -> list[str]:
        """Each folder on the way to ``path``, then ``path``."""
        parts = path.split("/")
        return ["/".join(parts[: i + 1]) for i in range(len(parts))]

    new = [f for f, s in changed if s == "A"]
    spellings: dict[str, set[str]] = {}
    for path in [*tree.stdout.split("\0"), *new]:
        for name in leading(path):
            spellings.setdefault(name.casefold(), set()).add(name)
    for name in [name for path in new for name in leading(path)]:
        folder = name.rpartition("/")[0]
        try:
            entries = [p.name for p in (project_dir / folder).iterdir()]
        except OSError:
            entries = []  # not there yet
        on_disk = {f"{folder}/{e}" if folder else e for e in entries}
        others = spellings.get(name.casefold(), set()) | {
            f for f in on_disk if f.casefold() == name.casefold()
        }
        if others - {name}:
            return (
                "this disk ignores letter case, so it takes these two paths for "
                f"one: {name} and {min(others - {name})}. Nothing was changed."
            )
    return ""


def _listed(project_dir: Path, ref: str, path: str) -> str:
    """``ref``'s mode and id at ``path``: "" if none, "?" if it cannot be asked."""
    entry = subprocess.run(  # noqa: S603
        ["git", "--literal-pathspecs", "ls-tree", ref, "--", path],  # noqa: S607
        cwd=project_dir,
        capture_output=True,
        text=True,
        env=child_env(),
        check=False,
    )
    return "?" if entry.returncode != 0 else entry.stdout.split("\t")[0]


def _replaced_files(
    project_dir: Path,
    base_branch: str,
    merge_base: str | None,
    changed: list[tuple[str, str]],
    mapped: Callable[[str], str],
) -> frozenset[str]:
    """Files the task made a folder, which the base neither changed nor renamed."""
    if not merge_base:
        return frozenset()
    added = [f.lstrip('"') for f, s in changed if s == "A"]
    return frozenset(
        f
        for f, s in changed
        if s == "D"
        and mapped(f) == f
        and any(a.startswith(f"{f}/") for a in added)
        and _listed(project_dir, base_branch, f).startswith("100")
        and _listed(project_dir, base_branch, f) == _listed(project_dir, merge_base, f)
    )


def _replace_file_with_folder(
    project_dir: Path, ref: str, top: str, files: list[str], pins: list[str]
) -> None:
    """Swap the clean file ``top`` for ``ref``'s folder, or change nothing (#2419)."""
    if _local_changes(project_dir, [top]):
        raise RuntimeError("changed locally while merging, left as it is")
    target = project_dir / top
    saved, mode = target.read_bytes(), target.stat().st_mode
    target.unlink()
    try:
        # git's checkout takes ``top`` out of the index with the first file.
        for path in files:
            _checkout_from_ref(project_dir, ref, path, pins)
    except BaseException:
        if target.is_dir():  # not there when the first write failed
            shutil.rmtree(target)  # holds only what was just written
        target.write_bytes(saved)
        target.chmod(mode)
        subprocess.run(  # noqa: S603 - fixed argv, no shell
            ["git", *pins, "--literal-pathspecs", "reset", "-q", "--", top],  # noqa: S607
            cwd=project_dir,
            capture_output=True,
            env=child_env(),
            check=True,
        )
        raise


def _apply_replaced(
    replaced: frozenset[str],
    new: list[str],
    skipped: set[str],
    replace: Callable[[str, list[str]], None],
    remaining: list[dict[str, str]],
) -> list[str]:
    """Make each replaced file a folder, or leave it and every new name under it.

    Returns the paths written and adds all of them to ``skipped``.
    """
    resolved: list[str] = []
    for top in sorted(replaced):
        # A quoted name starts with '"'; it cannot be written, so ``top`` stays.
        under = [f for f in new if f.lstrip('"').startswith(f"{top}/")]
        try:
            if skipped.intersection(under):
                raise RuntimeError("not all files under it can be applied")
            replace(top, under)
            resolved.extend([top, *under])
        except Exception as e:  # noqa: BLE001 - every path is reported
            debug_warning(MODULE, f"Could not replace {top} with a folder: {e}")
            reported = {c["file"] for c in remaining}
            reason = f"could not replace the file {top} with a folder: {e}"
            for path in [top, *under]:
                if path not in reported:
                    print(error(f"    ✗ {path}: {reason}"))  # noqa: T201
                    remaining.append(
                        {"file": path, "reason": reason, "severity": "high"}
                    )
        # Written or not, the copy loop and the delete loop leave these alone.
        skipped.update([top, *under])
    return resolved


def _moved_gitlink(
    project_dir: Path,
    merge_base: str | None,
    base_branch: str,
    spec_branch: str,
    path: str,
) -> str:
    """The new commit of a submodule only the task moved, or "" (#2419)."""
    if not merge_base:
        return ""
    theirs = _listed(project_dir, spec_branch, path)
    ours = _listed(project_dir, base_branch, path)
    if not (
        theirs.startswith("160000")
        and ours.startswith("160000")
        and ours == _listed(project_dir, merge_base, path)
    ):
        return ""
    return theirs.split()[-1]


def _take_submodule(
    project_dir: Path,
    worktree_path: Path,
    path: str,
    sha: str,
    pins: list[str],
) -> str:
    """Stage ``path`` at ``sha``. Returns why that is not enough, or ""."""
    # The index only: the folder is the user's, and nothing is fetched.
    subprocess.run(  # noqa: S603 - fixed argv, no shell
        [
            *("git", *pins, "--literal-pathspecs", "update-index"),
            *("--cacheinfo", f"160000,{sha},{path}"),
        ],
        cwd=project_dir,
        capture_output=True,
        env=child_env(),
        check=True,
    )
    update = f"git submodule update --init -- {shlex.quote(path)}"
    sub = project_dir / path
    # Without its own .git, git in that folder would answer for the superproject.
    present = (sub / ".git").exists()
    # A ref must hold the commit: without one update goes to the remote.
    if (
        present
        and subprocess.run(  # noqa: S603 - fixed argv, no shell
            [
                *("git", *pins, "--literal-pathspecs", "for-each-ref"),
                *("--contains", sha),
            ],
            cwd=sub,
            capture_output=True,
            env=child_env(extra={"GIT_NO_LAZY_FETCH": "1"}),
            check=False,
        ).stdout
    ):
        print(  # noqa: T201
            warning(
                f"    ⚠ {path}: submodule moved to {sha[:12]}, its folder was not "
                f"touched. Before you commit, run: {update}"
            )
        )
        return ""
    fetch = shlex.join(
        [
            *("git", "-C", path, "fetch", str((worktree_path / path).resolve())),
            f"{sha}:refs/aifactory/{sha[:12]}",
        ]
    )
    commands = f"{fetch} && {update}"
    if not present:
        # The first update clones it. It fails when origin lacks the commit. With
        # nothing cloned, the fetch would go into the superproject.
        cloned = shlex.join(["test", "-e", f"{path}/.git"])
        commands = f"{update} || ({cloned} && {commands})"
    where = "has no branch with it" if present else "is not set up here"
    return (
        f"the new commit {sha[:12]} is staged, but your submodule {where}. "
        f"Keep the task worktree and run: {commands}"
    )


def _resolve_git_conflicts_with_ai(
    project_dir: Path,
    spec_name: str,
    worktree_path: Path,
    git_conflicts: dict,
    orchestrator: MergeOrchestrator,
    no_commit: bool = False,
) -> dict:
    """
    Resolve git-level conflicts using AI.

    This handles the case where main has diverged from the worktree branch.
    For each conflicting file, it:
    1. Gets the content from the main branch
    2. Gets the content from the worktree branch
    3. Gets the common ancestor (merge-base) content
    4. Uses AI to intelligently merge them
    5. Writes the merged content to main and stages it

    Returns:
        Dict with success, resolved_files, remaining_conflicts
    """

    debug(
        MODULE,
        "=== AI CONFLICT RESOLUTION START ===",
        spec_name=spec_name,
        num_conflicting_files=len(git_conflicts.get("conflicting_files", [])),
    )

    conflicting_files = git_conflicts.get("conflicting_files", [])
    base_branch = git_conflicts.get("base_branch", "main")
    spec_branch = git_conflicts.get("spec_branch", f"aifactory/{spec_name}")
    try:
        pins = merge_driver_pins(project_dir)
    except RuntimeError as exc:
        return {"success": False, "resolved_files": [], "error": str(exc)}

    debug_detailed(
        MODULE,
        "Conflict resolution params",
        base_branch=base_branch,
        spec_branch=spec_branch,
        conflicting_files=conflicting_files,
    )

    resolved_files: list[str] = []
    remaining_conflicts = []
    auto_merged_count = 0
    ai_merged_count = 0

    print()
    print_status(
        f"Resolving {len(conflicting_files)} conflicting file(s) with AI...", "progress"
    )

    # Get merge-base commit
    merge_base_result = subprocess.run(
        ["git", "merge-base", base_branch, spec_branch],
        cwd=project_dir,
        capture_output=True,
        text=True,
    )
    merge_base = (
        merge_base_result.stdout.strip() if merge_base_result.returncode == 0 else None
    )
    debug(
        MODULE,
        "Found merge-base commit",
        merge_base=merge_base[:12] if merge_base else None,
    )

    # Detect file renames between merge-base and target branch
    # This handles cases where files were moved/renamed (e.g., directory restructures)
    path_mappings: dict[str, str] = {}
    if merge_base:
        path_mappings = _detect_file_renames(project_dir, merge_base, base_branch)
        if path_mappings:
            debug(
                MODULE,
                f"Detected {len(path_mappings)} file renames between merge-base and target",
                sample_mappings=dict(list(path_mappings.items())[:5]),
            )
            print(
                muted(
                    f"  Detected {len(path_mappings)} file rename(s) since branch creation"
                )
            )

    # FIX: Copy NEW files FIRST before resolving conflicts
    # This ensures dependencies exist before files that import them are written
    changed_files = _get_changed_files_from_branch(
        project_dir, base_branch, spec_branch
    )
    # Before anything is written: a case-blind disk would overwrite or delete.
    if clash := _case_clash(project_dir, base_branch, changed_files):
        print(error(f"Error: merge refused: {clash}"))  # noqa: T201
        return {
            "success": False,
            "refused": True,
            "resolved_files": [],
            "error": clash,
        }

    new_files = [
        (f, s) for f, s in changed_files if s == "A" and f not in conflicting_files
    ]

    added = {f for f, s in changed_files if s == "A"}

    def mapped(path: str) -> str:
        """The base's name of ``path``. One the task added has no earlier name."""
        return path if path in added else _apply_path_mapping(path, path_mappings)

    targets = {mapped(f) for f in [*(f for f, _ in changed_files), *conflicting_files]}
    # #2419: a file the task made a folder does not block the paths under it.
    # Not when a path under it is in conflict: that one may stay unmerged.
    replaced = frozenset(
        top
        for top in _replaced_files(
            project_dir, base_branch, merge_base, changed_files, mapped
        )
        if not any(f.startswith(f"{top}/") for f in conflicting_files)
    )
    blocked = _local_changes(project_dir, sorted(targets), replaced)
    if blocked:
        reason = (
            "these files have local changes, or are linked, flagged or under a "
            "file so that writing them is not safe (or a merge is already in "
            "progress):\n  " + "\n  ".join(blocked) + f"\n{merge_retry_hint(blocked)}"
        )
        print(error(f"Error: merge refused: {reason}"))  # noqa: T201
        return {
            "success": False,
            "refused": True,
            "resolved_files": [],
            "error": reason,
        }

    # shortcut: names git quotes (non-ASCII) are not decoded, so they are only
    # reported; read the lists with -z when they must merge.
    # Either the name itself or the name the base renamed it to.
    quoted = {
        f
        for f in [*(f for f, _ in changed_files), *conflicting_files]
        if '"' in (f[:1], mapped(f)[:1])
    }
    for file_path in sorted(quoted):
        reason = "git quotes this name, so it was not applied"
        print(error(f"    ✗ {file_path}: {reason}"))  # noqa: T201
        remaining_conflicts.append(
            {"file": file_path, "reason": reason, "severity": "high"}
        )

    # shortcut: one rename is followed, so a second one is only reported.
    twice = set()
    for file_path, _ in changed_files:
        target = mapped(file_path)
        if file_path not in quoted and target != file_path and target in path_mappings:
            twice.add(file_path)
            reason = "the base renamed it more than once, so it was not applied"
            print(error(f"    ✗ {file_path}: {reason}"))  # noqa: T201
            remaining_conflicts.append(
                {"file": file_path, "reason": reason, "severity": "high"}
            )
    skipped = quoted | twice

    def kept(path: str) -> bool:
        """True, and listed as unresolved, when ``path`` changed under the run."""
        if not _local_changes(project_dir, [path]):
            return False
        reason = "changed locally while merging, left as it is"
        print(error(f"    ✗ {path}: {reason}"))  # noqa: T201
        remaining_conflicts.append({"file": path, "reason": reason, "severity": "high"})
        return True

    # The new files go in with the removal of the file, not before it (#2419).
    resolved_files += _apply_replaced(
        replaced,
        [f for f, _ in new_files],
        skipped,
        lambda top, under: _replace_file_with_folder(
            project_dir, spec_branch, top, under, pins
        ),
        remaining_conflicts,
    )

    if new_files:
        print(muted(f"  Copying {len(new_files)} new file(s) first (dependencies)..."))
        for file_path, status in new_files:
            if file_path in skipped:
                continue
            try:
                # A new file has no earlier path, so no mapping applies to it.
                if kept(file_path):
                    continue
                _checkout_from_ref(project_dir, spec_branch, file_path, pins)
                resolved_files.append(file_path)
                debug(MODULE, f"Copied new file: {file_path}")
            except Exception as e:
                debug_warning(MODULE, f"Could not copy new file {file_path}: {e}")
                reason = f"could not copy the new file: {e}"
                print(error(f"    ✗ {file_path}: {reason}"))  # noqa: T201
                remaining_conflicts.append(
                    {"file": file_path, "reason": reason, "severity": "high"}
                )

    listed = partial(_listed, project_dir)

    # #2411: deleted on one side and changed on the other is for the user. Decided
    # here, before the delete and copy branches below can act on it.
    # path_mappings pairs renames commit by commit, so a move made as a remove
    # and a later add is only seen end to end.
    def renames(since: str, ref: str) -> dict[str, str]:
        """Old to new name of each file ``ref`` renamed since ``since``."""
        diff = subprocess.run(  # noqa: S603
            [
                *("git", *pins, "diff", "--no-ext-diff", "--no-textconv"),
                *("--name-status", "-M", "--diff-filter=R", since, ref),
            ],
            cwd=project_dir,
            capture_output=True,
            text=True,
            check=True,
        )
        rows = (line.split("\t") for line in diff.stdout.splitlines())
        return {old: new for _, old, new in rows}

    moved = renames(merge_base, base_branch) if merge_base else {}
    renamed = renames(merge_base, spec_branch) if merge_base else {}
    both = {old for old, new in renamed.items() if moved.get(old) == new}
    same_rename = {renamed[old]: old for old in both}
    unwritten = {c["file"] for c in remaining_conflicts}

    def file_at(ref: str, path: str) -> str:
        """``listed``, but a directory in the file's place is not the file."""
        entry = listed(ref, path)
        return "" if entry.startswith("040000") else entry

    for file_path, _ in changed_files:
        if not merge_base or file_path in skipped or file_path in resolved_files:
            continue
        before = file_at(merge_base, file_path)
        target = mapped(file_path)
        ours = file_at(base_branch, target)
        theirs = file_at(spec_branch, file_path)
        link = "120000" in (ours[:6], theirs[:6])
        if "?" in (before, ours, theirs):
            reason = "git could not list it, so it was not applied"
        elif (
            link
            and ours
            and theirs
            and ours != theirs
            and (before not in (ours, theirs) or target != file_path)
        ):
            # Merged as text, a link would become a file that holds its target.
            reason = "a symbolic link changed on both sides, not merged"
        elif not before:
            continue  # new in the task: there is nothing to have deleted
        elif not ours and target != file_path and file_at(base_branch, file_path):
            # The mapping is stale: every branch below would follow it to nowhere.
            reason = "the base took a rename of it back, so it was not applied"
        elif (
            not theirs
            and file_path not in both
            and (
                (ours != before or target != file_path) if ours else file_path in moved
            )
        ):
            reason = "deleted by the task, changed on the base"
        elif not ours and theirs and theirs != before:
            how = "moved" if file_path in moved else "deleted"
            reason = f"{how} on the base, changed by the task"
        elif not ours and not theirs and file_path in renamed and file_path not in both:
            reason = f"renamed to {renamed[file_path]} by the task, deleted on the base"
        elif not theirs and renamed.get(file_path) in unwritten:
            reason = "its new name was not written, so it was not removed"
        else:
            # Gone on the base, or moved there to the very name the task used.
            if not theirs and (not ours or file_path in both):
                skipped.add(file_path)  # nothing to delete
            continue
        skipped.add(file_path)
        print(error(f"    ✗ {file_path}: {reason}"))  # noqa: T201
        remaining_conflicts.append(
            {"file": file_path, "reason": reason, "severity": "high"}
        )

    # Categorize conflicting files for processing
    files_needing_ai_merge: list[ParallelMergeTask] = []
    simple_merges: list[
        tuple[str, str | None]
    ] = []  # (file_path, merged_content or None for delete)
    lock_files_excluded: list[str] = []  # Lock files excluded from merge

    debug(MODULE, "Categorizing conflicting files for parallel processing")

    for file_path in conflicting_files:
        if file_path in skipped:
            continue
        # Apply path mapping to get the target path in the current branch
        target_file_path = mapped(file_path)
        debug(
            MODULE,
            f"Categorizing conflicting file: {file_path}"
            + (f" -> {target_file_path}" if target_file_path != file_path else ""),
        )

        try:
            # Get content from main branch using MAPPED path (file may have been renamed)
            main_content = _get_file_content_from_ref(
                project_dir, base_branch, target_file_path
            )

            # Get content from worktree branch using ORIGINAL path
            worktree_content = _get_file_content_from_ref(
                project_dir, spec_branch, file_path
            )

            # Get content from merge-base (common ancestor) using ORIGINAL path
            base_content = None
            if merge_base:
                # Both renamed it to this name: the old file is the ancestor.
                old = same_rename.get(file_path, file_path)
                base_content = _get_file_content_from_ref(project_dir, merge_base, old)

            # No text is not proof of absence: a submodule is in the tree
            # but cannot be shown, and neither can a failed listing.
            if (main_content is None and listed(base_branch, target_file_path)) or (
                worktree_content is None and listed(spec_branch, file_path)
            ):
                reason = "a submodule or unreadable entry, not merged"
                print(error(f"    ✗ {file_path}: {reason}"))  # noqa: T201
                remaining_conflicts.append(
                    {"file": file_path, "reason": reason, "severity": "high"}
                )
                continue

            if main_content is None and worktree_content is None:
                # Deleted on both sides - skip
                continue

            if main_content is None:
                # File only exists in worktree - it's a new file (no AI needed)
                # Write to target path (mapped if applicable)
                simple_merges.append((target_file_path, worktree_content))
                debug(MODULE, f"  {file_path}: new file (no AI needed)")
            elif worktree_content is None:
                # File only exists in main - was deleted in worktree (no AI needed)
                simple_merges.append((target_file_path, None))  # None = delete
                debug(MODULE, f"  {file_path}: deleted (no AI needed)")
            else:
                # File exists in both - check if it's a lock file
                if _is_lock_file(target_file_path):
                    # Lock files should be excluded from merge entirely
                    # They must be regenerated after merge by running the package manager
                    # (e.g., npm install, pnpm install, uv sync, cargo update)
                    #
                    # Strategy: Take main branch version and let user regenerate
                    lock_files_excluded.append(target_file_path)
                    simple_merges.append((target_file_path, main_content))
                    debug(
                        MODULE,
                        f"  {target_file_path}: lock file (excluded - will use main version)",
                    )
                else:
                    # Regular file - needs AI merge
                    # Store the TARGET path for writing, but track original for content retrieval
                    files_needing_ai_merge.append(
                        ParallelMergeTask(
                            file_path=target_file_path,  # Use target path for writing
                            main_content=main_content,
                            worktree_content=worktree_content,
                            base_content=base_content,
                            spec_name=spec_name,
                            project_dir=project_dir,
                        )
                    )
                    debug(
                        MODULE,
                        f"  {file_path}: needs AI merge"
                        + (
                            f" (will write to {target_file_path})"
                            if target_file_path != file_path
                            else ""
                        ),
                    )

        except Exception as e:
            print(error(f"    ✗ Failed to categorize {file_path}: {e}"))
            remaining_conflicts.append(
                {
                    "file": file_path,
                    "reason": str(e),
                    "severity": "high",
                }
            )

    # Process simple merges first (fast, no AI)
    if simple_merges:
        print(muted(f"  Processing {len(simple_merges)} simple file(s)..."))
        for file_path, merged_content in simple_merges:
            try:
                if kept(file_path):
                    continue
                if merged_content is not None:
                    target_path = project_dir / file_path
                    target_path.parent.mkdir(parents=True, exist_ok=True)
                    target_path.write_text(merged_content, encoding="utf-8")
                    subprocess.run(
                        ["git", *pins, "--literal-pathspecs", "add", "--", file_path],
                        cwd=project_dir,
                        capture_output=True,
                    )
                    resolved_files.append(file_path)
                    print(success(f"    ✓ {file_path} (new file)"))
                else:
                    # Delete the file
                    target_path = project_dir / file_path
                    if target_path.exists():
                        target_path.unlink()
                        subprocess.run(
                            [
                                "git",
                                *pins,
                                "--literal-pathspecs",
                                "add",
                                "--",
                                file_path,
                            ],
                            cwd=project_dir,
                            capture_output=True,
                        )
                    resolved_files.append(file_path)
                    print(success(f"    ✓ {file_path} (deleted)"))
            except Exception as e:
                print(error(f"    ✗ {file_path}: {e}"))
                remaining_conflicts.append(
                    {
                        "file": file_path,
                        "reason": str(e),
                        "severity": "high",
                    }
                )

    # Process AI merges in parallel
    if files_needing_ai_merge:
        print()
        print_status(
            f"Merging {len(files_needing_ai_merge)} file(s) with AI (parallel)...",
            "progress",
        )

        import time

        start_time = time.time()

        # Run parallel merges
        parallel_results = asyncio.run(
            _run_parallel_merges(
                tasks=files_needing_ai_merge,
                project_dir=project_dir,
                max_concurrent=MAX_PARALLEL_AI_MERGES,
            )
        )

        elapsed = time.time() - start_time

        # Process results. `merge_result`, not `result`: the summary dict built
        # further down in this function is also called `result`, and one name for
        # two types is what let the assignments below go unchecked.
        for merge_result in parallel_results:
            # `success` does not imply content in the type, and a success with no
            # content used to reach write_text(None) and raise. Report it as the
            # unresolved conflict it is.
            if merge_result.success and merge_result.merged_content is not None:
                if kept(merge_result.file_path):
                    continue
                target_path = project_dir / merge_result.file_path
                target_path.parent.mkdir(parents=True, exist_ok=True)
                target_path.write_text(merge_result.merged_content, encoding="utf-8")
                subprocess.run(
                    [
                        "git",
                        *pins,
                        "--literal-pathspecs",
                        "add",
                        "--",
                        merge_result.file_path,
                    ],
                    cwd=project_dir,
                    capture_output=True,
                )
                resolved_files.append(merge_result.file_path)

                if merge_result.was_auto_merged:
                    auto_merged_count += 1
                    print(success(f"    ✓ {merge_result.file_path} (git auto-merged)"))
                else:
                    ai_merged_count += 1
                    print(success(f"    ✓ {merge_result.file_path} (AI merged)"))
            else:
                print(error(f"    ✗ {merge_result.file_path}: {merge_result.error}"))
                remaining_conflicts.append(
                    {
                        "file": merge_result.file_path,
                        "reason": merge_result.error
                        or "AI could not resolve the conflict",
                        "severity": "high",
                    }
                )

        # Print summary
        print()
        print(muted(f"  Parallel merge completed in {elapsed:.1f}s"))
        print(muted(f"    Git auto-merged: {auto_merged_count}"))
        print(muted(f"    AI merged: {ai_merged_count}"))
        if remaining_conflicts:
            print(muted(f"    Failed: {len(remaining_conflicts)}"))

    # ALWAYS process non-conflicting files, even if some conflicts failed
    # This ensures we get as much of the build as possible
    # (New files were already copied at the start)
    print(muted("  Merging remaining files..."))

    # Get list of modified/deleted files (new files already copied at start)
    non_conflicting = [
        (f, s)
        for f, s in changed_files
        if f not in conflicting_files
        and s != "A"  # Skip new files, already copied
        and f not in skipped
    ]

    # Separate files that need AI merge (path-mapped) from simple copies
    path_mapped_files: list[ParallelMergeTask] = []
    simple_copy_files: list[
        tuple[str, str, str]
    ] = []  # (file_path, target_path, status)

    for file_path, status in non_conflicting:
        try:
            # Apply path mapping for renamed/moved files
            target_file_path = mapped(file_path)

            if target_file_path != file_path and status != "D":
                # File was renamed/moved - needs AI merge to incorporate changes
                # Get content from worktree (old path) and target branch (new path)
                worktree_content = _get_file_content_from_ref(
                    project_dir, spec_branch, file_path
                )
                target_content = _get_file_content_from_ref(
                    project_dir, base_branch, target_file_path
                )
                base_content = None
                if merge_base:
                    base_content = _get_file_content_from_ref(
                        project_dir, merge_base, file_path
                    )

                if worktree_content == "" and target_content != base_content:
                    raise ValueError("emptied by the task, changed on the base")

                if worktree_content and target_content:
                    # Both exist - need AI merge
                    path_mapped_files.append(
                        ParallelMergeTask(
                            file_path=target_file_path,
                            main_content=target_content,
                            worktree_content=worktree_content,
                            base_content=base_content,
                            spec_name=spec_name,
                            project_dir=project_dir,
                        )
                    )
                    debug(
                        MODULE,
                        f"Path-mapped file needs AI merge: {file_path} -> {target_file_path}",
                    )
                else:
                    # Emptied, unread or new at the target: the copy loop decides
                    simple_copy_files.append((file_path, target_file_path, status))
            else:
                # No path mapping or deletion - simple operation
                simple_copy_files.append((file_path, target_file_path, status))
        except (OSError, ValueError) as e:
            print(error(f"    ✗ {file_path}: {e}"))  # noqa: T201
            remaining_conflicts.append(
                {"file": file_path, "reason": str(e), "severity": "high"}
            )

    # Process path-mapped files with AI merge
    if path_mapped_files:
        print()
        print_status(
            f"Merging {len(path_mapped_files)} path-mapped file(s) with AI...",
            "progress",
        )

        import time

        start_time = time.time()

        # Run parallel merges for path-mapped files
        path_mapped_results = asyncio.run(
            _run_parallel_merges(
                tasks=path_mapped_files,
                project_dir=project_dir,
                max_concurrent=MAX_PARALLEL_AI_MERGES,
            )
        )

        elapsed = time.time() - start_time

        for merge_result in path_mapped_results:
            if merge_result.success and merge_result.merged_content is not None:
                if kept(merge_result.file_path):
                    continue
                target_path = project_dir / merge_result.file_path
                target_path.parent.mkdir(parents=True, exist_ok=True)
                target_path.write_text(merge_result.merged_content, encoding="utf-8")
                subprocess.run(
                    [
                        "git",
                        *pins,
                        "--literal-pathspecs",
                        "add",
                        "--",
                        merge_result.file_path,
                    ],
                    cwd=project_dir,
                    capture_output=True,
                )
                resolved_files.append(merge_result.file_path)

                if merge_result.was_auto_merged:
                    auto_merged_count += 1
                    print(success(f"    ✓ {merge_result.file_path} (auto-merged)"))
                else:
                    ai_merged_count += 1
                    print(success(f"    ✓ {merge_result.file_path} (AI merged)"))
            else:
                print(error(f"    ✗ {merge_result.file_path}: {merge_result.error}"))
                remaining_conflicts.append(
                    {
                        "file": merge_result.file_path,
                        "reason": merge_result.error
                        or "AI could not merge path-mapped file",
                        "severity": "high",
                    }
                )

        print(muted(f"  Path-mapped merge completed in {elapsed:.1f}s"))

    # Process simple copy/delete files
    for file_path, target_file_path, status in simple_copy_files:
        try:
            if kept(target_file_path):
                continue
            if status == "D":
                # Deleted in worktree - delete from target path
                target_path = project_dir / target_file_path
                if target_path.exists():
                    target_path.unlink()
                    subprocess.run(
                        [
                            "git",
                            *pins,
                            "--literal-pathspecs",
                            "add",
                            "--",
                            target_file_path,
                        ],
                        cwd=project_dir,
                        capture_output=True,
                    )
            elif target_file_path == file_path:
                # Modified without path change - simple copy
                sha = _moved_gitlink(
                    project_dir, merge_base, base_branch, spec_branch, file_path
                )
                if not sha:
                    _checkout_from_ref(project_dir, spec_branch, file_path, pins)
                elif reason := _take_submodule(
                    project_dir, worktree_path, file_path, sha, pins
                ):
                    print(error(f"    ✗ {file_path}: {reason}"))  # noqa: T201
                    remaining_conflicts.append(
                        {"file": file_path, "reason": reason, "severity": "high"}
                    )
                    continue
                resolved_files.append(file_path)
            else:
                content = _get_file_content_from_ref(
                    project_dir, spec_branch, file_path
                )
                if content is None:
                    raise RuntimeError("could not read the file on the task branch")
                target_path = project_dir / target_file_path
                target_path.parent.mkdir(parents=True, exist_ok=True)
                target_path.write_text(content, encoding="utf-8")
                subprocess.run(
                    [
                        "git",
                        *pins,
                        "--literal-pathspecs",
                        "add",
                        "--",
                        target_file_path,
                    ],
                    cwd=project_dir,
                    capture_output=True,
                )
                resolved_files.append(target_file_path)
                debug(
                    MODULE,
                    f"Merged with path mapping: {file_path} -> {target_file_path}",
                )
        except Exception as e:
            print(error(f"    ✗ {file_path}: {e}"))  # noqa: T201
            remaining_conflicts.append(
                {"file": file_path, "reason": str(e), "severity": "high"}
            )

    # V2: Record merge completion in Evolution Tracker for future context
    # TODO: _record_merge_completion not yet implemented - see line 141
    # if resolved_files:
    #     _record_merge_completion(project_dir, spec_name, resolved_files)

    # Build result - partial success if some files failed but we got others
    result = {
        "success": len(remaining_conflicts) == 0,
        "resolved_files": resolved_files,
        "stats": {
            "files_merged": len(resolved_files),
            "conflicts_resolved": len(conflicting_files) - len(remaining_conflicts),
            "ai_assisted": ai_merged_count,
            "auto_merged": auto_merged_count,
            "parallel_ai_merges": len(files_needing_ai_merge),
            "lock_files_excluded": len(lock_files_excluded),
        },
    }

    # Add remaining conflicts if any (for UI to show what needs manual attention)
    if remaining_conflicts:
        result["remaining_conflicts"] = remaining_conflicts
        result["partial_success"] = len(resolved_files) > 0
        print()
        print(
            warning(f"  ⚠ {len(remaining_conflicts)} file(s) could not be auto-merged:")
        )
        for conflict in remaining_conflicts:
            print(muted(f"    - {conflict['file']}: {conflict['reason']}"))
        print(muted("  These files may need manual review."))

    # Notify about excluded lock files that need regeneration
    if lock_files_excluded:
        result["lock_files_excluded"] = lock_files_excluded
        print()
        print(
            muted(f"  ℹ {len(lock_files_excluded)} lock file(s) excluded from merge:")
        )
        for lock_file in lock_files_excluded:
            print(muted(f"    - {lock_file}"))
        print()
        print(warning("  Run your package manager to regenerate lock files:"))
        print(muted("    npm install / pnpm install / yarn / uv sync / cargo update"))

    return result


# Note: All constants, classes and helper functions are imported from the refactored modules above
# - Constants from git_utils (MAX_FILE_LINES_FOR_AI, BINARY_EXTENSIONS, etc.)
# - Models from workspace/models.py (MergeLock, MergeLockError, etc.)
# - Git utilities from workspace/git_utils.py
# - Display functions from workspace/display.py
# - Finalization functions from workspace/finalization.py


# =============================================================================
# Parallel AI Merge Implementation
# =============================================================================

import asyncio
import logging
import os

_merge_logger = logging.getLogger(__name__)

# System prompt for AI file merging
AI_MERGE_SYSTEM_PROMPT = """You are an expert code merge assistant. Your task is to perform a 3-way merge of code files.

RULES:
1. Preserve all functional changes from both versions (ours and theirs)
2. Maintain code style consistency
3. Resolve conflicts by understanding the semantic purpose of each change
4. When changes are independent (different functions/sections), include both
5. When changes overlap, combine them logically or prefer the more complete version
6. Preserve all imports from both versions
7. Output ONLY the merged code - no explanations, no markdown, no code fences

IMPORTANT: Output the raw merged file content only. Do not wrap in code blocks."""


def _infer_language_from_path(file_path: str) -> str:
    """Infer programming language from file extension."""
    ext_map = {
        ".py": "python",
        ".js": "javascript",
        ".jsx": "javascript",
        ".ts": "typescript",
        ".tsx": "typescript",
        ".rs": "rust",
        ".go": "go",
        ".java": "java",
        ".cpp": "cpp",
        ".c": "c",
        ".h": "c",
        ".hpp": "cpp",
        ".rb": "ruby",
        ".php": "php",
        ".swift": "swift",
        ".kt": "kotlin",
        ".scala": "scala",
        ".json": "json",
        ".yaml": "yaml",
        ".yml": "yaml",
        ".toml": "toml",
        ".md": "markdown",
        ".html": "html",
        ".css": "css",
        ".scss": "scss",
        ".sql": "sql",
    }
    ext = os.path.splitext(file_path)[1].lower()
    return ext_map.get(ext, "text")


def _try_simple_3way_merge(
    base: str | None,
    ours: str,
    theirs: str,
) -> tuple[bool, str | None]:
    """
    Attempt a simple 3-way merge without AI.

    Returns:
        (success, merged_content) - if success is True, merged_content is the result
    """
    # If base is None, we can't do a proper 3-way merge
    if base is None:
        # If both are identical, no conflict
        if ours == theirs:
            return True, ours
        # Otherwise, we need AI to decide
        return False, None

    # If ours equals base, theirs is the only change - take theirs
    if ours == base:
        return True, theirs

    # If theirs equals base, ours is the only change - take ours
    if theirs == base:
        return True, ours

    # If ours equals theirs, both made same change - take either
    if ours == theirs:
        return True, ours

    # Both changed differently from base - need AI merge
    # We could try a line-by-line merge here, but for safety let's use AI
    return False, None


def _build_merge_prompt(
    file_path: str,
    base_content: str | None,
    main_content: str,
    worktree_content: str,
    spec_name: str,
) -> str:
    """Build the prompt for AI file merge."""
    language = _infer_language_from_path(file_path)

    base_section = ""
    if base_content:
        # Truncate very large files
        if len(base_content) > 10000:
            base_content = base_content[:10000] + "\n... (truncated)"
        base_section = f"""
BASE (common ancestor):
```{language}
{base_content}
```
"""

    # Truncate large content
    if len(main_content) > 15000:
        main_content = main_content[:15000] + "\n... (truncated)"
    if len(worktree_content) > 15000:
        worktree_content = worktree_content[:15000] + "\n... (truncated)"

    prompt = f"""Perform a 3-way merge for file: {file_path}
Task being merged: {spec_name}
{base_section}
OURS (current main branch):
```{language}
{main_content}
```

THEIRS (changes from task worktree):
```{language}
{worktree_content}
```

Merge these versions, preserving all meaningful changes from both. Output only the merged file content, no explanations."""

    return prompt


def _strip_code_fences(content: str) -> str:
    """Remove markdown code fences if present."""
    # Check if content starts with code fence
    lines = content.strip().split("\n")
    if lines and lines[0].startswith("```"):
        # Remove first and last line if they're code fences
        if lines[-1].strip() == "```":
            return "\n".join(lines[1:-1])
        else:
            return "\n".join(lines[1:])
    return content


async def _merge_file_with_ai_async(
    task: ParallelMergeTask,
    semaphore: asyncio.Semaphore,
) -> ParallelMergeResult:
    """
    Merge a single file using AI.

    Args:
        task: The merge task with file contents
        semaphore: Semaphore for concurrency control

    Returns:
        ParallelMergeResult with merged content or error
    """
    async with semaphore:
        try:
            # First try simple 3-way merge
            success, merged = _try_simple_3way_merge(
                task.base_content,
                task.main_content,
                task.worktree_content,
            )

            if success and merged is not None:
                debug(MODULE, f"Auto-merged {task.file_path} without AI")
                return ParallelMergeResult(
                    file_path=task.file_path,
                    merged_content=merged,
                    success=True,
                    was_auto_merged=True,
                )

            # Need AI merge
            debug(MODULE, f"Using AI to merge {task.file_path}")

            # Import auth utilities
            from core.auth import ensure_claude_code_oauth_token, get_auth_token

            if not get_auth_token():
                return ParallelMergeResult(
                    file_path=task.file_path,
                    merged_content=None,
                    success=False,
                    error="No authentication token available",
                )

            ensure_claude_code_oauth_token()

            # Build prompt
            prompt = _build_merge_prompt(
                task.file_path,
                task.base_content,
                task.main_content,
                task.worktree_content,
                task.spec_name,
            )

            # Call Claude Haiku for fast merge
            try:
                from core.simple_client import create_simple_client
            except ImportError:
                return ParallelMergeResult(
                    file_path=task.file_path,
                    merged_content=None,
                    success=False,
                    error="core.simple_client not available",
                )

            client = create_simple_client(
                agent_type="merge_resolver",
                model="claude-haiku-5-5",
                system_prompt=AI_MERGE_SYSTEM_PROMPT,
                max_thinking_tokens=1024,  # Low thinking for speed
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

            if response_text:
                # Strip any code fences the model might have added
                merged_content = _strip_code_fences(response_text.strip())

                # VALIDATION: Check if AI returned natural language instead of code
                # This catches cases where AI says "I need to see more..." instead of merging
                natural_language_patterns = [
                    "I need to",
                    "Let me",
                    "I cannot",
                    "I'm unable",
                    "The file appears",
                    "I don't have",
                    "Unfortunately",
                    "I apologize",
                ]
                first_line = merged_content.split("\n")[0] if merged_content else ""
                if any(pattern in first_line for pattern in natural_language_patterns):
                    debug_warning(
                        MODULE,
                        f"AI returned natural language instead of code for {task.file_path}: {first_line[:100]}",
                    )
                    return ParallelMergeResult(
                        file_path=task.file_path,
                        merged_content=None,
                        success=False,
                        error=f"AI returned explanation instead of code: {first_line[:80]}...",
                    )

                # VALIDATION: Run syntax check on the merged content
                is_valid, syntax_error = _validate_merged_syntax(
                    task.file_path, merged_content, task.project_dir
                )
                if not is_valid:
                    debug_warning(
                        MODULE,
                        f"AI merge produced invalid syntax for {task.file_path}: {syntax_error}",
                    )
                    return ParallelMergeResult(
                        file_path=task.file_path,
                        merged_content=None,
                        success=False,
                        error=f"AI merge produced invalid syntax: {syntax_error}",
                    )

                debug(MODULE, f"AI merged {task.file_path} successfully")
                return ParallelMergeResult(
                    file_path=task.file_path,
                    merged_content=merged_content,
                    success=True,
                    was_auto_merged=False,
                )
            else:
                return ParallelMergeResult(
                    file_path=task.file_path,
                    merged_content=None,
                    success=False,
                    error="AI returned empty response",
                )

        except Exception as e:
            _merge_logger.error(f"Failed to merge {task.file_path}: {e}")
            return ParallelMergeResult(
                file_path=task.file_path,
                merged_content=None,
                success=False,
                error=str(e),
            )


async def _run_parallel_merges(
    tasks: list[ParallelMergeTask],
    project_dir: Path,
    max_concurrent: int = MAX_PARALLEL_AI_MERGES,
) -> list[ParallelMergeResult]:
    """
    Run file merges in parallel with concurrency control.

    Args:
        tasks: List of merge tasks to process
        project_dir: Project directory (for context, not currently used)
        max_concurrent: Maximum number of concurrent merge operations

    Returns:
        List of ParallelMergeResult for each task
    """
    if not tasks:
        return []

    debug(
        MODULE,
        f"Starting parallel merge of {len(tasks)} files (max concurrent: {max_concurrent})",
    )

    # Create semaphore for concurrency control
    semaphore = asyncio.Semaphore(max_concurrent)

    # Create tasks
    merge_coroutines = [_merge_file_with_ai_async(task, semaphore) for task in tasks]

    # Run all merges concurrently
    results = await asyncio.gather(*merge_coroutines, return_exceptions=True)

    # Process results, converting exceptions to error results
    final_results: list[ParallelMergeResult] = []
    for i, result in enumerate(results):
        # BaseException, not Exception: `return_exceptions=True` also hands back
        # CancelledError and KeyboardInterrupt, which the Exception check let
        # through into a list typed as merge results.
        if isinstance(result, BaseException):
            final_results.append(
                ParallelMergeResult(
                    file_path=tasks[i].file_path,
                    merged_content=None,
                    success=False,
                    error=str(result),
                )
            )
        else:
            final_results.append(result)

    debug(
        MODULE,
        f"Parallel merge complete: {sum(1 for r in final_results if r.success)} succeeded, "
        f"{sum(1 for r in final_results if not r.success)} failed",
    )

    return final_results
