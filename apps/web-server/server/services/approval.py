"""Recording an approval, and merging the pull request it approves (#1076).

Extracted from routes/worktree_merge.py, which is over 2000 lines. Beyond the
size, the extraction has a concrete benefit: adding ~95 lines near the top of
that file shifted every line below it, and CodeQL re-reported a dozen
PRE-EXISTING alerts as new because their line numbers moved. Code that does not
belong in a route module was making an unrelated security gate noisy.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

from server.services.build_backend import task_repo_dir
from server.services.gh import run_gh_command
from server.services.question_guards import require_unpaused
from server.services.task_status import write_status
from server.specpath import spec_dir_for
from server.utils.subprocess_env import project_github_env

# server.services.gh (via subprocess_env) puts apps/backend on sys.path first.
# isort: split
from core.child_env import child_env
from core.commit_trailers import trailer_block


def approved(
    project_path: Path, spec_id: str, message: str, **extra: object
) -> dict[str, Any]:
    """Record the approval and shape the success response.

    Shared by the PR-merge and local-merge paths so they cannot disagree about
    what "merged" writes -- which is exactly how one of them ends up not
    writing it at all (#1071).

    spec_id, NOT task_id: task_id still carries the "project_id:" prefix, so
    joining it addresses a directory that does not exist -- and write_control
    would helpfully create it, landing the status nowhere.
    """
    # Imported and bound locally, exactly as the six sibling functions do.
    # Referencing a module-level logger raised NameError on the status-error
    # path -- the code reporting a failure would itself have failed, the same
    # defect #649 fixed in merge_worktree. Hoisting the import to module scope
    # instead would turn all six of those local imports into repeated imports,
    # so the convention is kept rather than half-changed.
    import logging  # noqa: PLC0415 - module convention, see above

    logger = logging.getLogger(__name__)

    # Barriered HERE, not just at the call sites. Callers do sanitise, but a
    # helper that trusts its parameter is one refactor away from a caller that
    # does not -- and the analyser is right to say so. safe_spec_component is
    # idempotent, so an already-safe value passes straight through.
    status_error = write_status(
        spec_dir_for(project_path, spec_id),
        status="done",
        reason=f"approved: {message}",
        updated_by="approve-merge",
    )
    if status_error:
        # Reported, not swallowed. The merge really happened and cannot be
        # undone, so this is not a failure of the request -- but a caller told
        # "merged" while the board still says human_review deserves to know why.
        logger.warning(
            "merged %s but could not record status: %s",
            spec_id.replace("\n", " "),
            status_error.replace("\n", " "),
        )
    return {
        "success": True,
        "data": {
            "success": True,  # Frontend checks this for merge result display
            "merged": True,
            "message": message,
            "taskStatus": "done" if not status_error else "unchanged",
            **({"statusError": status_error} if status_error else {}),
            **extra,
        },
    }


def find_pr(
    project_path: Path, branch: str, repo: str | None = None
) -> tuple[int, str, str, str | None] | None:
    """The most recent PR for *branch* as (number, state, url, head_sha), or None.

    *repo* (``owner/name``) searches another repository, for a cross-fork PR
    opened with ``--repo``. Used by create-pr to hand back a PR that already
    exists instead of failing on it (CFactory#457).
    """
    args = [
        "pr",
        "list",
        "--head",
        branch,
        "--state",
        "all",
        "--limit",
        "1",
        "--json",
        "number,state,url,headRefOid",
    ]
    if repo:
        args.extend(["--repo", repo])
    found = run_gh_command(args, cwd=str(project_path))
    if not found.get("success"):
        return None
    try:
        prs = json.loads(found.get("output") or "[]")
    except ValueError:
        return None
    if not prs:
        return None
    head_oid = prs[0].get("headRefOid")
    head_sha = (
        str(head_oid).strip()
        if isinstance(head_oid, str) and head_oid.strip()
        else None
    )
    return (
        prs[0].get("number"),
        (prs[0].get("state") or "").upper(),
        prs[0].get("url") or "",
        head_sha,
    )


def _open_pr(project_path: Path, branch: str) -> tuple[int, str, str | None] | None:
    """The most recent PR for *branch* as (number, state, head_sha), or None."""
    found = find_pr(project_path, branch)
    return (found[0], found[1], found[3]) if found else None


def _stale_head(project_path: Path, spec_dir: Path, head: str) -> dict[str, str] | None:
    """``stale_verification`` for this PR head; None when it is covered (#2171)."""
    try:
        from server.services import pr_endgame, tf_writeback  # noqa: PLC0415

        # No readable GitHub remote: the comparison is unknown, which refuses.
        try:
            owner, name = tf_writeback._github_repo(project_path) or ("", "")
        except Exception:  # noqa: BLE001 - a timed-out lookup is unknown, not covered
            owner, name = "", ""
        return pr_endgame.stale_verification(
            spec_dir, spec_dir.name, head, owner, name, cwd=str(project_path)
        )
    except Exception:  # noqa: BLE001 - nothing readable: merge as before
        return None


def _git(root: Path, *args: str) -> tuple[int, str]:
    """``(returncode, stdout)`` of a git command in *root*; 128 when it cannot run."""
    try:
        with project_github_env(root, child_env()) as env:
            done = subprocess.run(  # noqa: S603, PLW1510
                ["git", *args],  # noqa: S607
                cwd=root,
                capture_output=True,
                text=True,
                timeout=60,
                env=env,
            )
    except (OSError, subprocess.SubprocessError):
        return 128, ""
    return done.returncode, done.stdout.strip()


def _branch_heads(
    project_path: Path, spec_id: str, ref: str
) -> list[tuple[Path, str]] | None:
    """Where *ref* stands locally and on origin; None if that cannot be read."""
    heads = []
    for root in dict.fromkeys((project_path, task_repo_dir(project_path, spec_id))):
        if root is not None:
            code, sha = _git(root, "rev-parse", "--verify", "--quiet", ref)
            if code not in (0, 1):  # 1 is "no such branch"
                return None
            if sha:
                heads.append((root, sha))
    code, listed = _git(project_path, "ls-remote", "origin", ref)
    if code != 0:
        return None
    if listed:
        heads.append((project_path, listed.split()[0]))
    return heads


def merged_pr_gap(
    project_path: Path, spec_id: str, branch: str, number: int, pr_head: str | None
) -> tuple[bool, str] | None:
    """Why merged PR *number* does not cover *branch* as it is now; None if it does.

    Looks at the local branch (project checkout and task clone) and at the live
    branch on origin, so a deleted remote branch adds nothing. Compares with the
    PR head, not the merge commit, so a squash merge counts (#2502).
    Returns ``(newer, detail)``; ``newer`` is False when it cannot be told.
    """
    unknown = (
        False,
        f"could not confirm that merged pull request #{number} contains all of "
        f"{branch}; try again",
    )
    ref = f"refs/heads/{branch}"
    heads = _branch_heads(project_path, spec_id, ref)
    if heads is None:
        return unknown
    for root, sha in heads:
        if sha == pr_head:
            continue
        if not pr_head:
            return unknown
        # GitHub keeps a PR's head here after the branch is deleted.
        if _git(root, "cat-file", "-e", f"{pr_head}^{{commit}}")[0] != 0:
            _git(root, "fetch", "origin", f"refs/pull/{number}/head")
        if _git(root, "cat-file", "-e", f"{sha}^{{commit}}")[0] != 0:
            _git(root, "fetch", "origin", ref)
        code = _git(root, "merge-base", "--is-ancestor", sha, pr_head)[0]
        if code == 1:
            return (
                True,
                f"pull request #{number} was merged, but newer commits on {branch} "
                "are not merged; create a new pull request for them",
            )
        if code != 0:
            return unknown
    return None


def _settled_pr(
    project_path: Path, spec_id: str, branch: str, number: int, head: str | None
) -> tuple[bool, str]:
    """The answer for a pull request that is already merged."""
    gap = merged_pr_gap(project_path, spec_id, branch, number, head)
    if gap:
        return False, gap[1]
    return True, f"pull request #{number} was already merged"


def merge_pull_request(
    project_path: Path,
    branch: str,
    spec_dir: Path,
    *,
    stale: dict[str, str] | None = None,
) -> tuple[bool, str]:
    """Merge the open PR for *branch*. Returns ``(merged, detail)``.

    ``(True, detail)``  -- merged now, or ALREADY merged. Idempotent on
                           purpose: Approve must not fail because someone
                           merged it first, or because it is clicked twice.
    ``(False, detail)`` -- a PR exists and could not be merged, or it was merged
                           without the branch's newest commits; detail says why.
    ``(False, "")``     -- no PR for this branch; the caller may fall back.

    ``spec_dir`` is the canonical spec dir; its agent trailers become the squash body.
    A head TFactory did not verify is refused (its SHAs go into ``stale``), as is
    one that cannot be compared; the merge is bound to the head looked up here (#2171).
    Raises 409 when a PR exists and the task is paused.
    """
    found = _open_pr(project_path, branch)
    if found is None:
        return False, ""
    number, state, head = found
    body = trailer_block(spec_dir)
    # After the lookup and the trailer read, so a pause written meanwhile counts.
    require_unpaused(spec_dir)

    if state == "MERGED":
        return _settled_pr(project_path, spec_dir.name, branch, number, head)
    if state == "CLOSED":
        return False, f"pull request #{number} is closed; reopen it to merge"

    # No head from GitHub is an unknown comparison for a verified task.
    found_stale = _stale_head(project_path, spec_dir, head or "")
    if found_stale:
        refusal = (
            f"could not confirm that pull request #{number} head carries the "
            "tree TFactory verified; try again"
        )
        if found_stale.pop("compared") == "different":
            refusal = (
                f"pull request #{number} head is not the commit TFactory verified; "
                "re-verify before merging"
            )
            if stale is not None:
                stale.update(found_stale)
        return False, refusal

    argv = ["pr", "merge", str(number), "--squash"]
    if head:
        argv += ["--match-head-commit", head]
    if body:
        argv += ["--body", body]
    merged = run_gh_command(
        argv,
        cwd=str(project_path),
        before_run=lambda: require_unpaused(spec_dir),
    )
    if merged.get("success"):
        return True, f"merged pull request #{number}"
    # The gh stderr is LOGGED, not returned: it can carry command lines, paths
    # and token-bearing URLs, and this string is rendered in the cockpit. The
    # caller still learns which PR failed and where to look.
    import logging  # noqa: PLC0415 - module convention, see _approved

    logging.getLogger(__name__).warning(
        "gh pr merge failed for #%s: %s", number, merged.get("error")
    )
    return False, (
        f"could not merge pull request #{number}; GitHub refused it "
        f"(check its conflicts, required checks and branch protection)"
    )
