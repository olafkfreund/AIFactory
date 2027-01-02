"""Apply an external correction to an existing spec (TFactory epic #182, #317).

This is AIFactory's inbound receiver for the TFactory→AIFactory hand-back. When
TFactory's tests find problems in a feature, it POSTs a correction here; this
module writes ``QA_FIX_REQUEST.md`` onto the *original* spec and runs the
existing QA Fixer (``qa.fixer.run_qa_fixer_session``) — the agent already built
to read that file.

Confirm-first, mirroring the MCP write tools:

  - ``confirm=False`` → preview. Nothing is written, nothing runs.
  - ``confirm=True``  → write ``QA_FIX_REQUEST.md`` + trigger the QA Fixer.

The fixer is injected via ``fixer_fn`` so unit tests need no SDK. The default
(``_default_fixer``) schedules the real fixer as a background task and returns
immediately — running it inline would block the HTTP request for the whole fix.
The default path requires a live SDK/provider and is verified end-to-end (both
apps running), not in unit tests.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import re
import subprocess
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypeVar
from uuid import uuid4

from core.child_env import child_env, lfs_upload
from core.git_credentials import authed_push_url
from factory_common.logsafe import sanitize_log
from trusted_plan import _safe_branch

from .assertion_guard import count_assertions, snapshot_test_assertions

_T = TypeVar("_T")

__all__ = [
    "apply_correction",
    "check_fix_cycle_assertions",
    "record_handback",
    "write_fix_request",
]

Fixer = Callable[[Path], Awaitable[dict]]

_FIX_REQUEST_NAME = "QA_FIX_REQUEST.md"
# Audit record of an inbound handback: correlation key, manifest hash, and the
# baseline assertion snapshot the assertion-pinning guard diffs against (#467).
_HANDBACK_RECORD = "handback_received.json"
_NOTE_BASELINE = "note_assertion_baseline.json"
# One empty file per tested commit a pushed fix has replaced (#2178).
_SUPERSEDED_DIR = "handback_superseded"
_GUARD_REPORT = "handback_assertion_guard.json"
_log = logging.getLogger(__name__)


def _mark_superseded(
    spec_dir: Path, repo: Path, pre_fix_sha: object, head: str
) -> None:
    """Record that a pushed fix replaced the tested commit (#2178)."""
    pre_fix = str(pre_fix_sha or "").lower()
    # The value comes from a file: check its shape before it names one.
    if (
        re.fullmatch(r"[0-9a-f]{40}", pre_fix)
        and pre_fix != head
        and _head_moved_past(repo, pre_fix, head)
    ):
        # A lost marker only loses the stale proof.
        with contextlib.suppress(OSError):
            (spec_dir / _SUPERSEDED_DIR).mkdir(exist_ok=True)
            (spec_dir / _SUPERSEDED_DIR / pre_fix).touch()


async def in_thread(fn: Callable[..., _T], *args: Any, **kwargs: Any) -> _T:
    """Run ``fn`` in a thread. A cancellation waits for it: it still writes to the
    task branch, and the caller's claim must last that long (#2692)."""
    work = asyncio.ensure_future(asyncio.to_thread(fn, *args, **kwargs))
    cancelled = None
    while True:
        try:
            result = await asyncio.shield(work)
            break
        except asyncio.CancelledError as exc:
            if work.done():  # the event loop itself ends
                raise
            cancelled = exc
    if cancelled:
        raise cancelled
    return result


async def publish_correction(  # noqa: PLR0911, PLR0912, PLR0915 - distinct refusal and retry outcomes
    spec_dir: Path,
    project_dir: Path,
    branch: str,
    paths: list[str] | None = None,
    keep_from: str | None = None,
) -> bool:
    """Commit a fixed task branch, push it, then report its new head.

    Commits the fixer made itself count too, under the same path rules (#2568).
    A paused task gets no push (#2579); ``keep_from`` is the commit the branch
    then goes back to.
    """
    if not _safe_branch(branch):
        return False
    from pfactory.tfactory_client import send_fix_completed  # noqa: PLC0415

    pushed = spec_dir / "handback_pushed.json"
    try:
        receipt = json.loads((spec_dir / _HANDBACK_RECORD).read_text())
    except (OSError, ValueError):
        receipt = {}
    receipt_key = receipt.get("receipt_key") if isinstance(receipt, dict) else None
    if pushed.exists():
        try:
            pending = json.loads(pushed.read_text())
            if pending.get("receipt_key") == receipt_key:
                result = await send_fix_completed(
                    spec_dir,
                    spec_dir.name,
                    head_sha=pending["head_sha"],
                    receipt=pending,
                )
            else:
                result = None
            if result and (result.get("sent") or result.get("reason") == "unchanged"):
                pushed.unlink(missing_ok=True)
                if receipt_key:
                    (spec_dir / "handback_receipts" / f"{receipt_key}.pushed").unlink(
                        missing_ok=True
                    )
            if result:
                return bool(result.get("sent"))
        except (OSError, ValueError, KeyError):
            return False

    # No path: nothing may be committed, and a bare ``--`` would match all.
    if paths == []:
        return False

    def git(
        *args: str, env: dict[str, str] | None = None, check: bool = True
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(  # noqa: S603
            # literal: a file may be named like a[id].ts
            ["git", "--literal-pathspecs", *args],  # noqa: S607
            cwd=project_dir,
            env=env if env is not None else child_env(),
            capture_output=True,
            text=True,
            timeout=120,
            check=check,
        )

    try:
        if git("symbolic-ref", "--short", "HEAD").stdout.strip() != branch:
            return False
        # #2579: asked before origin is, which may be unreachable. Nothing is
        # published then, so the commits to publish do not matter.
        paused = _paused(spec_dir)
        ahead = [] if paused else _unpushed(git, branch, paths)
        if ahead is None:
            return False
        _stage(lambda *a: git(*a).stdout, paths)
        # What the fixer staged outside ``paths`` stays out of the commit.
        spec = [] if paths is None else ["--", *paths]
        diff = git(
            "diff",
            "--no-ext-diff",
            "--no-textconv",
            "--cached",
            "--quiet",
            *spec,
            check=False,
        ).returncode
        if diff not in (0, 1) or (diff == 0 and not ahead and not paused):
            return False
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
        _log.warning("correction commit preparation failed")
        return False
    try:
        if diff:
            git(
                "-c",
                "user.name=AIFactory",
                "-c",
                "user.email=aifactory@localhost",
                "commit",
                "-m",
                "fix: apply TFactory correction",
                *spec,
            )
        if await in_thread(
            _held_back, spec_dir, project_dir, branch, keep_from, paused=paused
        ):
            return False
        head = git("rev-parse", "HEAD").stdout.strip()
        url = git("remote", "get-url", "origin").stdout.strip()
        with authed_push_url(url) as (push_url, env):
            git("push", push_url, f"{head}:refs/heads/{branch}", env=env)
        await asyncio.to_thread(
            _mark_superseded, spec_dir, project_dir, receipt.get("pre_fix_sha"), head
        )
        pending = {
            "head_sha": head,
            "receipt_key": receipt_key,
            "tfactory_task_id": receipt.get("tfactory_task_id"),
            "correlation_key": receipt.get("correlation_key"),
            "pre_fix_sha": receipt.get("pre_fix_sha"),
        }
        pushed.write_text(json.dumps(pending))
        if receipt_key:
            (spec_dir / "handback_receipts" / f"{receipt_key}.pushed").write_text(
                json.dumps(pending)
            )
        result = await send_fix_completed(
            spec_dir, spec_dir.name, head_sha=head, receipt=pending
        )
        if result.get("sent") or result.get("reason") == "unchanged":
            pushed.unlink(missing_ok=True)
            if receipt_key:
                (spec_dir / "handback_receipts" / f"{receipt_key}.pushed").unlink(
                    missing_ok=True
                )
        return bool(result.get("sent"))
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
        _log.warning("correction push or callback failed")
        return False


def _stage(git: Callable[..., str], paths: list[str] | None) -> None:
    """Stage ``paths``, or everything a correction may commit."""
    git("add", "-A", "--", *(paths if paths is not None else ["."]))
    if paths is None:
        _unstage_extras(git)


def _unpushed(
    git: Callable[..., subprocess.CompletedProcess[str]],
    branch: str,
    paths: list[str] | None,
) -> list[str] | None:
    """The commits a plain push of ``branch`` would add to origin.

    Empty when origin does not have the branch, or has moved on: the push refuses.
    None when one of them holds a path this round must not publish.
    """
    url = git("remote", "get-url", "origin").stdout.strip()
    with authed_push_url(url) as (push_url, env):
        listed = git("ls-remote", push_url, f"refs/heads/{branch}", env=env)
    remote = listed.stdout.split()[:1]
    if not remote:
        return []
    older = git("merge-base", "--is-ancestor", remote[0], "HEAD", check=False)
    if older.returncode:
        return []
    commits = git("rev-list", f"{remote[0]}..HEAD").stdout.split()
    if _may_publish(lambda *a: git(*a).stdout, commits, paths):
        return commits
    _log.warning("a commit holds a path this round must not publish")
    return None


def _is_env_file(path: str) -> bool:
    return Path(path).name.startswith(".env")


def _may_publish(
    git: Callable[..., str], commits: list[str], paths: list[str] | None
) -> bool:
    """Whether each commit holds only what ``_stage`` would have staged (#2568).

    Commit by commit: a file added and removed again is still pushed.
    """
    from agents.utils import _BOOKKEEPING_PATHS  # noqa: PLC0415 - heavy import

    for sha in commits:

        def names(*args: str, sha: str = sha) -> set[str]:
            out = git(
                "diff",
                "--no-ext-diff",
                "--no-textconv",
                "--no-renames",
                "--name-only",
                "-z",
                f"{sha}^",
                sha,
                *args,
            )
            return set(filter(None, out.split("\0")))

        if paths is not None:
            if names() - names("--", *paths):
                return False
        elif names("--", *_BOOKKEEPING_PATHS) or any(
            map(_is_env_file, names("--diff-filter=A"))
        ):
            return False
    return True


def _unstage_extras(git: Callable[..., str]) -> None:
    """Keep bookkeeping and new env files out of a ``git add -A``."""
    from agents.utils import _BOOKKEEPING_PATHS  # noqa: PLC0415 - heavy import

    # Env files are copied into the worktree (#2515): never add one.
    # --no-renames: git would hide an env file behind a similar deletion.
    new = git(
        "diff",
        "--no-ext-diff",
        "--no-textconv",
        "--no-renames",
        "--cached",
        "--name-only",
        "--diff-filter=A",
        "-z",
    )
    env_files = [p for p in new.split("\0") if _is_env_file(p)]
    if env_files:
        _log.warning("new env files are not committed: %s", ", ".join(env_files))
    git(
        "--literal-pathspecs",
        "reset",
        "-q",
        "HEAD",
        "--",
        *_BOOKKEEPING_PATHS,
        *env_files,
    )


def has_task_worktree(spec_dir: Path | str) -> bool:
    """Whether the task has a local worktree on a branch of its own (#2503)."""
    spec = Path(spec_dir)
    tree = spec.parent.parent.parent / ".aifactory/worktrees/tasks" / spec.name
    # Without its own .git, git would answer for the project around it.
    if not (tree / ".git").exists():
        return False
    return not subprocess.run(
        ["git", "symbolic-ref", "-q", "HEAD"],  # noqa: S607
        cwd=tree,
        capture_output=True,
        check=False,
    ).returncode


def is_human_note(spec_dir: Path | str) -> bool:
    """Whether the latest correction is the portal's Request Changes (#2503)."""
    try:
        record = json.loads((Path(spec_dir) / _HANDBACK_RECORD).read_text())
        return bool(record.get("human_note"))
    except (OSError, ValueError, AttributeError):
        return False


_IS_PAUSED = "The task is paused"


def _paused(spec_dir: Path) -> bool:
    """Whether a person holds the task: nothing is published then (#2385)."""
    try:
        from fastapi import HTTPException  # noqa: PLC0415 - server only
        from server.services.question_guards import (  # noqa: PLC0415 - server only
            require_unpaused,
        )
    except ImportError:  # no server package: nothing records a pause
        return False
    try:
        require_unpaused(spec_dir)
    except HTTPException:  # also an unreadable control file: it may be a pause
        return True
    return False


def land_correction(
    spec_dir: Path,
    tree: Path,
    paths: list[str] | None = None,
    *,
    push: bool = True,
    keep_from: str | None = None,
) -> bool:
    """Commit a fix on the task branch and push it if origin has that branch (#2503).

    A local merge takes commits only, and a PR merge takes what origin has. On
    a paused task ``keep_from`` is the commit the branch goes back to (#2579).
    """

    def git(*args: str, env: dict[str, str] | None = None) -> str:
        return subprocess.run(  # noqa: S603
            [  # noqa: S607
                "git",
                "--literal-pathspecs",  # a file may be named like a[id].ts
                "-c",
                "core.hooksPath=/dev/null",
                *args,
            ],
            cwd=tree,
            env=env if env is not None else child_env(),
            capture_output=True,
            text=True,
            timeout=120,
            check=True,
        ).stdout.strip()

    # A removed or plain folder: git would answer for the main checkout around it.
    if not (tree / ".git").exists():
        _log.warning("no worktree at %s; nothing is committed", tree)
        return False
    spec = ["--", *(paths if paths is not None else ["."])]
    try:
        # Before anything is written: a commit in a stopped rebase would replace
        # the commit being replayed.
        branch = git("symbolic-ref", "--short", "HEAD")
        if not _safe_branch(branch):
            return False
        git("add", "-A", *spec)
        if paths is None:
            _unstage_extras(git)
        if git(
            "diff", "--no-ext-diff", "--no-textconv", "--cached", "--name-only", *spec
        ):
            git(
                "-c",
                "user.name=AIFactory",
                "-c",
                "user.email=aifactory@localhost",
                "commit",
                "-m",
                "fix: apply requested changes",
                *(spec if paths is not None else []),
            )
        # #2515: without ``push`` the PR watcher pushes itself.
        if push and _held_back(spec_dir, tree, branch, keep_from, in_clone=False):
            return False
        if push and "origin" in git("remote").split():
            with authed_push_url(git("remote", "get-url", "origin")) as (url, env):
                if git("ls-remote", url, f"refs/heads/{branch}", env=env):

                    def run(argv: list[str], timeout: int) -> tuple[int, str, str]:
                        p = subprocess.run(  # noqa: S603
                            argv,
                            cwd=tree,
                            env=env,
                            capture_output=True,
                            text=True,
                            timeout=timeout,
                            check=False,
                        )
                        return p.returncode, p.stdout, p.stderr

                    # Hooks are off, so LFS objects are uploaded here (#1721).
                    if lfs_upload(run, "HEAD"):
                        return False
                    git("push", url, f"HEAD:refs/heads/{branch}", env=env)
        return True
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
        _log.warning("correction commit or push failed in %s", tree)
        return False


def environment_refused(spec_dir: Path, tree: Path) -> str | None:
    """Make the app's committed locks fit the fix; why it must be held back, or None (#2692).

    In a checkout of the fix's commit: the tree can hold a person's unsaved edits.
    """
    from agents.committed_env import (  # noqa: PLC0415 - heavy imports
        LockError,
        _git,
        commit_environment,
        is_committed,
    )
    from agents.gate_runner import (  # noqa: PLC0415
        _nix_kube_runner,
        plan_environment,
        sandbox_backend,
    )
    from core.nix_env import materialize_flake_into  # noqa: PLC0415

    env = plan_environment(spec_dir)
    if env is None or not is_committed(env):
        return None
    if sandbox_backend() != "nixjob":  # the build made none either
        _log.warning("no lock files are made: the checks do not run in a Nix job")
        return None

    def git(cwd: Path, *args: str) -> str:
        # With the pins: a filter of the repository must not run here.
        done = _git(cwd, "-c", "core.hooksPath=/dev/null", *args)
        if done.returncode:
            raise LockError(f"git {args[0]} failed: {done.stderr.strip()}")
        return str(done.stdout).strip()

    folder = Path(".aifactory/worktrees/corrections")
    project = _project_dir_for(spec_dir)
    copy = project / folder / f"env-{uuid4().hex[:8]}"
    try:
        if copy.parent.resolve() != project.resolve() / folder:
            raise LockError(f"{folder} is a symbolic link")
        copy.parent.mkdir(parents=True, exist_ok=True)
        fix = git(tree, "rev-parse", "HEAD")
        git(tree, "worktree", "add", "-q", "--detach", str(copy), fix)
        materialize_flake_into(copy, env)
        image = os.environ["AIFACTORY_SANDBOX_IMAGE"]
        commit_environment(env, copy, _nix_kube_runner(image, tail=0, job_only=True))
        if git(tree, "rev-parse", "HEAD") != fix:
            raise LockError("the task branch got another commit in the meantime")
        git(tree, "merge", "-q", "--ff-only", git(copy, "rev-parse", "HEAD"))
    except Exception as exc:  # noqa: BLE001 - any doubt holds the fix back
        _log.warning("a correction is held back: its lock files cannot be made")
        return f"The app's environment cannot be committed ({exc})"
    finally:
        if copy.exists():
            _git_run(tree, "worktree", "remove", "--force", str(copy))
    return None


def _not_pushed(spec_dir: Path, tree: Path) -> str | None:
    """Why a finished fix may not be pushed, or None.

    The pause is asked last again: making the locks takes time (#2579).
    """
    if _paused(spec_dir):
        return _IS_PAUSED
    why = environment_refused(spec_dir, tree)
    return why or (_IS_PAUSED if _paused(spec_dir) else None)


def _held_back(  # noqa: PLR0913 - one call with the refusal
    spec_dir: Path,
    tree: Path,
    branch: str,
    base: str | None,
    *,
    paused: bool = False,
    in_clone: bool = True,
) -> bool:
    """Set a fix aside that may not be pushed. One step: a cancellation never parts it."""
    why = _IS_PAUSED if paused else _not_pushed(spec_dir, tree)
    if why and (base or in_clone):
        _hold_paused(spec_dir, tree, branch, base, why)
    elif why:
        _log.warning("held back; the fix stays unpushed in %s", tree)
    return why is not None


def _hold_paused(
    spec_dir: Path,
    tree: Path,
    branch: str,
    base: str | None,
    why: str = _IS_PAUSED,
) -> None:
    """Keep the fix of a paused task, push nothing and say so on the task (#2579).

    With ``base`` the fix also leaves the branch; a Job's clone has none to keep.
    """
    from task_logger import (  # noqa: PLC0415
        LogPhase,
        TaskLogger,
    )

    where = f"refs/aifactory/failed-fix/{spec_dir.name}/"
    try:
        if base:  # off the task branch, like a failed fix (#2515)
            _set_aside(spec_dir, tree, spec_dir.name, branch, base)
            kept = True
        else:  # fetched into the project: the clone is removed afterwards
            kept = not _git_run(
                _project_dir_for(spec_dir),
                "fetch",
                "-q",
                "--no-tags",
                str(tree),
                f"+HEAD:{where}{_head(tree)[1][:12]}",
            ).returncode
    except (OSError, RuntimeError, subprocess.TimeoutExpired):
        kept = False
    TaskLogger(spec_dir, emit_markers=False).log_info(
        f"{why}, so the correction's fix was not pushed. "
        + (
            f"Any change it made is kept under {where}."
            if kept
            else "It could not be kept."
        ),
        LogPhase.VALIDATION,
    )


def write_fix_request(spec_dir: Path | str, fix_request_md: str) -> Path:
    """Write the fix-request markdown into the spec dir; return its path."""
    target = Path(spec_dir) / _FIX_REQUEST_NAME
    target.write_text(fix_request_md)
    return target


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _project_dir_for(spec_dir: Path) -> Path:
    """The project root for a ``.aifactory/specs/<id>/`` spec dir."""
    if spec_dir.parent.name != "specs" or spec_dir.parent.parent.name != ".aifactory":
        return spec_dir
    return spec_dir.parent.parent.parent


def record_handback(
    spec_dir: Path,
    *,
    source: str | None,
    correlation_key: str | None,
    manifest_hash: str | None,
    failing_test_count: int,
    triage_present: bool,
    tfactory_task_id: str | None = None,
    pre_fix_sha: str | None = None,
    receipt_key: str | None = None,
    human_note: bool = False,
) -> dict:
    """Persist the handback audit record + assertion baseline against the spec.

    Records the TFactory manifest hash for audit (#467) and snapshots AIFactory's
    own test assertions *now* — before the fixer edits anything — so the
    end-of-cycle guard can prove the fixer didn't weaken them. Best-effort.
    """
    baseline: dict[str, int] = {}
    try:
        baseline = snapshot_test_assertions(_project_dir_for(spec_dir))
    except Exception:  # noqa: BLE001 — snapshot is best-effort
        _log.debug("assertion baseline snapshot failed", exc_info=True)

    record = {
        "received_at": _now_iso(),
        "source": source,
        "correlation_key": correlation_key,
        "manifest_hash": manifest_hash,
        "failing_test_count": failing_test_count,
        "triage_present": triage_present,
        "tfactory_task_id": tfactory_task_id,
        "pre_fix_sha": pre_fix_sha,
        "receipt_key": receipt_key,
        "human_note": human_note,
        "assertion_baseline": baseline,
    }
    try:
        (spec_dir / _HANDBACK_RECORD).write_text(json.dumps(record, indent=2))
    except OSError:
        if human_note:  # unrecorded, the fixer would run in the main checkout
            raise
        _log.debug("could not write handback record", exc_info=True)
    # Observability AC: surface manifest hash keyed by correlation_key.
    _log.info(
        "handback received correlation_key=%s manifest_hash=%s source=%s failing=%d",
        correlation_key,
        manifest_hash,
        source,
        failing_test_count,
    )
    return record


def release_handback_reservation(spec_dir: Path, receipt_key: str | None) -> None:
    """Allow redelivery when a fixer ended before publishing its commit."""
    if (
        receipt_key
        and not (spec_dir / "handback_receipts" / f"{receipt_key}.pushed").exists()
    ):
        (spec_dir / "handback_receipts" / receipt_key).unlink(missing_ok=True)


def _checkout_handback_branch(spec_dir: Path, project_dir: Path) -> None:
    from pfactory.tfactory_client import _build_branch  # noqa: PLC0415

    branch = _build_branch(spec_dir.name, spec_dir)
    if not _safe_branch(branch):
        raise ValueError("invalid correction branch")
    current = subprocess.run(
        ["git", "symbolic-ref", "--short", "HEAD"],  # noqa: S607
        cwd=project_dir,
        capture_output=True,
        text=True,
        check=False,
    ).stdout.strip()
    if not current and (project_dir / ".git").exists():
        raise ValueError("correction checkout branch unavailable")
    if current and current != branch:
        subprocess.run(  # noqa: S603
            ["git", "fetch", "origin", f"refs/heads/{branch}"],  # noqa: S607
            cwd=project_dir,
            capture_output=True,
            check=True,
        )
        subprocess.run(  # noqa: S603
            ["git", "checkout", "-B", branch, "FETCH_HEAD"],  # noqa: S607
            cwd=project_dir,
            capture_output=True,
            check=True,
        )


def check_fix_cycle_assertions(
    spec_dir: Path | str, workspace: Path | None = None
) -> dict:
    """After a fix cycle, flag any AIFactory test that lost/dropped assertions.

    Diffs the current test-assertion snapshot against the baseline recorded at
    handback receipt. Writes a guard report and logs violations keyed by the
    handback's correlation_key. Returns the report dict (``ok`` + violations).
    A weakened/removed assertion is *flagged*, not silently accepted (#467).
    Best-effort; never raises.
    """
    spec = Path(spec_dir)
    try:
        from .assertion_guard import guard_assertion_manifest  # noqa: PLC0415

        record = json.loads((spec / _HANDBACK_RECORD).read_text())
        baseline = record.get("assertion_baseline") or {}
        after = snapshot_test_assertions(workspace or _project_dir_for(spec))
        report = guard_assertion_manifest(baseline, after)
        out = {
            "ok": report.ok,
            "correlation_key": record.get("correlation_key"),
            "manifest_hash": record.get("manifest_hash"),
            "violations": [v.to_dict() for v in report.violations],
            "checked_at": _now_iso(),
        }
        (spec / _GUARD_REPORT).write_text(json.dumps(out, indent=2))
        if not report.ok:
            _log.warning(
                "assertion-guard FLAGGED correlation_key=%s: %d test file(s) "
                "weakened/removed during fix cycle: %s",
                out["correlation_key"],
                len(report.violations),
                [v.path for v in report.violations],
            )
        return out
    except FileNotFoundError:
        return {"ok": True, "violations": [], "skipped": "no handback baseline"}
    except Exception:  # noqa: BLE001 — guard is best-effort
        _log.debug("assertion-guard check failed", exc_info=True)
        return {"ok": True, "violations": [], "skipped": "error"}


def snapshot_correction_workspace(spec_dir: Path, workspace: Path) -> None:
    """Replace the receipt baseline once the actual correction checkout exists."""
    receipt = spec_dir / _HANDBACK_RECORD
    record = json.loads(receipt.read_text())
    held = spec_dir / _NOTE_BASELINE
    note = bool(record.get("human_note"))
    # #2503: refused changes still in the tree must not become the new baseline.
    if note and held.exists() and _has_changes(workspace):
        record["assertion_baseline"] = json.loads(held.read_text())
    else:
        record["assertion_baseline"] = snapshot_test_assertions(workspace)
    receipt.write_text(json.dumps(record, indent=2))
    if note:
        held.write_text(json.dumps(record["assertion_baseline"]))


def _snapshot_watcher_tree(spec_dir: Path, tree: Path) -> None:
    """The baseline for the PR watcher's fixer; raises when it cannot be told (#2580).

    A file in conflict in a stopped rebase holds both sides and markers, so its
    count comes from the versions git keeps: ancestor, base and pull request.
    """
    snapshot_correction_workspace(spec_dir, tree)
    listed = _git_run(tree, "ls-files", "-u", "-z")
    if listed.returncode:
        raise RuntimeError("could not list the conflicted files")
    receipt = spec_dir / _HANDBACK_RECORD
    record = json.loads(receipt.read_text())
    baseline = record["assertion_baseline"]
    stages: dict[str, dict[str, int]] = {}
    for entry in filter(None, listed.stdout.split("\0")):
        meta, path = entry.split("\t", 1)
        _mode, sha, stage = meta.split()
        if path not in baseline:
            continue
        blob = _git_run(tree, "cat-file", "blob", sha)
        if blob.returncode:
            raise RuntimeError("could not read a conflicted test file")
        stages.setdefault(path, {})[stage] = count_assertions(blob.stdout)
    for path, sides in stages.items():
        # A side that deleted the file counts as zero.
        base, pr = sides.get("2", 0), sides.get("3", 0)
        need = max(base, pr)
        if "1" in sides:
            # Both changes applied, and never less than both sides still hold.
            need = max(base + pr - sides["1"], min(base, pr))
        baseline[path] = need
    receipt.write_text(json.dumps(record, indent=2))


def guard_passes(spec_dir: Path, tree: Path) -> bool:
    """The assertion guard ran and found nothing: nothing else may be committed."""
    report = check_fix_cycle_assertions(spec_dir, tree)
    return bool(report["ok"]) and "skipped" not in report


def check_note_assertions(spec_dir: Path, tree: Path) -> bool:
    """The guard for a person's note; a refusal keeps the baseline (#2503).

    A guard that could not do its check refuses too.
    """
    passed = guard_passes(spec_dir, tree)
    if passed:
        (spec_dir / _NOTE_BASELINE).unlink(missing_ok=True)
    return passed


def _git_run(tree: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        ["git", *args],  # noqa: S607
        cwd=tree,
        env=child_env(),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def _has_changes(tree: Path) -> bool:
    """Whether the tree holds uncommitted work; True when git cannot tell."""
    from agents.utils import _BOOKKEEPING_PATHS  # noqa: PLC0415 - heavy import

    skip = [f":(exclude){p}" for p in _BOOKKEEPING_PATHS]
    status = _git_run(tree, "status", "--porcelain", "--", ".", *skip)
    return bool(status.returncode or status.stdout.strip())


def _head(tree: Path) -> tuple[str, str]:
    """The branch and commit of ``tree``."""
    return (
        _git_run(tree, "symbolic-ref", "--short", "HEAD").stdout.strip(),
        _git_run(tree, "rev-parse", "HEAD").stdout.strip(),
    )


def _set_aside(spec_dir: Path, tree: Path, spec_id: str, branch: str, to: str) -> None:
    """Take a failed fix off the task branch, so no later push carries it (#2515, #2535).

    What the fixer committed or left is kept under ``refs/aifactory/failed-fix/``.
    """
    on = _head(tree)[0] == branch
    if on and not land_correction(spec_dir, tree, push=False):
        raise RuntimeError("could not set the failed fix aside")
    ref = f"refs/heads/{branch}"
    tip = str(_git_run(tree, "rev-parse", ref).stdout).strip()
    if tip == to:
        return
    keep = f"refs/aifactory/failed-fix/{spec_id}/{tip[:12]}"
    undo = ("reset", "-q", "--keep", to) if on else ("update-ref", ref, to, tip)
    if (
        _git_run(tree, "update-ref", keep, tip).returncode
        or _git_run(tree, *undo).returncode
    ):
        raise RuntimeError("could not set the failed fix aside")
    _log.warning("unpublished work of %s kept under %s", sanitize_log(spec_id), keep)


def _drop_commits(tree: Path, branch: str, sha: str) -> None:
    """Undo the fixer's own commits after a refusal; the files stay (#2503)."""
    if _head(tree)[0] != branch or _git_run(tree, "reset", "-q", sha).returncode:
        _log.warning("refused fix may still be committed in %s", tree)


async def _run_fixer_bg(  # noqa: PLR0912, PLR0915
    spec_dir: Path, *, human: bool = False, tree: Path | None = None
) -> bool:
    """Run a real QA-fixer session to completion (detached background task).

    Mirrors ``qa/loop.py``'s human-feedback fixer path (model + provider
    resolution). SDK imports are lazy so this module stays import-light.
    Best-effort: failures are logged, never raised. Returns True only when the
    fixer session reported ``"fixed"`` (the Job entrypoint exits on it, #2116).
    """
    fixed = False
    handback = False
    receipt_key = None
    job_fixer = False
    before = None  # the worktree's branch and commit, taken before the fixer runs
    project_dir = spec_dir.parent.parent.parent
    try:
        from core.client import create_client
        from phase_config import (
            get_phase_model,
            get_phase_thinking_budget,
            get_provider_extra_kwargs,
            infer_provider_from_model,
        )
        from providers.factory import get_provider

        from .fixer import run_qa_fixer_session

        with contextlib.suppress(OSError, ValueError):
            received = json.loads((spec_dir / _HANDBACK_RECORD).read_text())
            handback = bool(received.get("tfactory_task_id"))
            receipt_key = received.get("receipt_key")
        job_fixer = bool(os.environ.get("AIFACTORY_CORRECTION_FETCH_ID"))
        if tree is not None:
            project_dir = tree  # #2515: the PR watcher checked it
            await asyncio.to_thread(_snapshot_watcher_tree, spec_dir, tree)
        elif not job_fixer:
            # #2535: never the main checkout. The route says why before this.
            if not has_task_worktree(spec_dir):
                _log.warning("no task worktree for %s; no fixer", spec_dir.name)
                return False
            project_dir = project_dir / ".aifactory/worktrees/tasks" / spec_dir.name
            if handback:
                await asyncio.to_thread(
                    _checkout_handback_branch, spec_dir, project_dir
                )
                # #2535: publishing stages everything, so what earlier work left
                # here is moved away first. No check has passed it.
                await asyncio.to_thread(
                    _set_aside,
                    spec_dir,
                    project_dir,
                    spec_dir.name,
                    *_head(project_dir),
                )
            if handback or human:
                # The receipt baseline must come from the tree the fixer edits.
                snapshot_correction_workspace(spec_dir, project_dir)
                before = _head(project_dir)
        qa_model = get_phase_model(spec_dir, "qa_fixer", None)
        budget = get_phase_thinking_budget(spec_dir, "qa_fixer")
        provider = infer_provider_from_model(qa_model)

        if provider == "claude":
            client = create_client(
                project_dir,
                spec_dir,
                qa_model,
                agent_type="qa_fixer",
                max_thinking_tokens=budget,
            )
        else:
            client = get_provider(
                provider,
                phase="qa_fixer",
                model=qa_model,
                working_dir=project_dir,
                **get_provider_extra_kwargs(provider, qa_model),
            )
        passed = True
        status = None
        try:
            async with client:
                status, _ = await run_qa_fixer_session(
                    client, spec_dir, 0, False, project_dir=project_dir
                )
        finally:
            # The fixer commits on its own, also when it then fails.
            if before and handback:
                # #2535: the guard runs before the server commits or pushes.
                # Also after a failed fixer: the report must be about its tree.
                guarded = await asyncio.to_thread(guard_passes, spec_dir, project_dir)
                passed = guarded and status == "fixed"
                if not passed:
                    await asyncio.to_thread(
                        _set_aside, spec_dir, project_dir, spec_dir.name, *before
                    )
            elif before:
                if not await asyncio.to_thread(
                    check_note_assertions, spec_dir, project_dir
                ):
                    passed = False
                    await asyncio.to_thread(_drop_commits, project_dir, *before)
                # #2579: a person's correction is held like a hand-back's.
                if await asyncio.to_thread(_paused, spec_dir):
                    passed = False
                    await asyncio.to_thread(
                        _hold_paused, spec_dir, project_dir, *before
                    )
            elif tree is not None:
                # #2580: before the watcher lands or pushes anything.
                passed = await asyncio.to_thread(guard_passes, spec_dir, tree)
        fixed = status == "fixed" and passed
        if fixed and handback and not job_fixer:
            from pfactory.tfactory_client import _build_branch  # noqa: PLC0415

            fixed = await publish_correction(
                spec_dir,
                project_dir,
                _build_branch(spec_dir.name, spec_dir),
                None,
                before[1] if before else None,
            )
        elif fixed and before:
            fixed = await in_thread(
                land_correction, spec_dir, project_dir, keep_from=before[1]
            )
    except Exception:  # noqa: BLE001 — background best-effort
        _log.exception("background QA fixer failed for %s", spec_dir)
    finally:
        if handback and not job_fixer and not fixed:
            release_handback_reservation(spec_dir, receipt_key)
        # Assertion-pinning guard (#467): the cycle is over — verify the fixer
        # didn't weaken AIFactory's own test assertions to force a pass. Runs
        # even on fixer failure so a crashed-after-editing cycle is still
        # checked. Best-effort; only flags when a baseline was recorded.
        # An in-pod hand-back was checked above, before its tree was put back.
        # The watcher's tree was checked above too (#2580).
        if (
            tree is None
            and not (handback and before)
            and (not (handback or human) or job_fixer or not fixed)
        ):
            await asyncio.to_thread(check_fix_cycle_assertions, spec_dir, project_dir)
    return fixed


_BACKGROUND_FIXERS: set[asyncio.Task[bool]] = set()
# #2489: a caller holding a claim on the task is told which asyncio task is the
# fixer, so the claim ends when it does.
on_fixer_task: ContextVar[Callable[[asyncio.Task[Any]], None] | None] = ContextVar(
    "on_fixer_task", default=None
)


def follow_fixer(task: asyncio.Task[Any]) -> None:
    if hook := on_fixer_task.get():
        hook(task)


async def _default_fixer(spec_dir: Path) -> dict:
    """Schedule a real QA-fixer run in the background; return immediately.

    Running it inline would block the HTTP request for the whole fix; the
    background task surfaces progress through the usual task status.
    """
    # A STRONG reference, held until the fixer finishes (#1484). The event loop
    # keeps only a weak one, so a bare ``create_task(...)`` here could be
    # garbage-collected mid-run -- with no exception and no log -- after this
    # function has already answered ``scheduled: True``.
    # #2503: only here. The PR watcher's fixer must not inherit an old note.
    note: dict[str, Any] = {"human": True} if is_human_note(spec_dir) else {}
    task = asyncio.create_task(_run_fixer_bg(spec_dir, **note))
    _BACKGROUND_FIXERS.add(task)
    task.add_done_callback(_BACKGROUND_FIXERS.discard)
    follow_fixer(task)
    return {"status": "qa_fixing", "scheduled": True}


def _head_moved_past(repo: Path, tested: str, head: str) -> bool:
    """True only when ``head`` provably descends from ``tested`` (#2178)."""
    try:
        return (
            subprocess.run(  # noqa: S603
                ["git", "merge-base", "--is-ancestor", tested, head],  # noqa: S607
                cwd=repo,
                env=child_env(),
                capture_output=True,
                timeout=30,
                check=False,
            ).returncode
            == 0
        )
    except (OSError, subprocess.SubprocessError):
        return False


async def apply_correction(  # noqa: PLR0912, PLR0915 - receipt reservation and delivery states
    spec_dir: Path | str,
    fix_request_md: str,
    *,
    confirm: bool,
    fixer_fn: Fixer | None = None,
    triage: dict | None = None,
    manifest_hash: str | None = None,
    correlation_key: str | None = None,
    tfactory_task_id: str | None = None,
    tested_sha: str | None = None,
    retry: bool = False,
    human_note: bool = False,
    check_pause: Callable[[], None] | None = None,
) -> dict:
    """Write a fix-request onto a spec and (on confirm) run the QA Fixer.

    Args:
        spec_dir: the resolved ``.aifactory/specs/<spec_id>/`` dir. The caller
            (the REST route) validates it exists before calling.
        fix_request_md: the ``QA_FIX_REQUEST.md`` body from TFactory.
        confirm: ``False`` previews; ``True`` writes + triggers the fixer.
        fixer_fn: injectable async fixer (tests pass a fake). Defaults to the
            real background runner.
        triage: optional *structured* triage report (TFactory#283). When present
            it is schema-validated (#467) and the QA Fixer runs only if it is
            valid; when absent the legacy markdown-only path is accepted
            unchanged (non-breaking — TFactory still POSTs markdown today).
        manifest_hash: optional assertion-manifest hash from TFactory (#283),
            recorded against the work item for audit. Falls back to a hash
            embedded in ``triage`` when not passed explicitly.
        human_note: a correction that is not a TFactory hand-back, such as the
            portal's Request Changes. The server commits and pushes its fix from
            the task worktree (#2503, #2535).
        correlation_key: RFC-0001 key for keyed logging/observability.
        retry: ``True`` skips the stale ``tested_sha`` check (#2178); only the
            rejected-approval retry passes it.
        check_pause: raises when the task is paused; a duplicate is answered
            first (#2579).

    Returns:
        A JSON-able dict describing what happened. On a malformed ``triage`` the
        QA Fixer does NOT run; the dict carries ``rejected: True`` + errors.
    """
    spec = Path(spec_dir)
    target = spec / _FIX_REQUEST_NAME

    # ── Typed-contract gate (#467) ────────────────────────────────────────────
    source: str | None = None
    failing_count = 0
    if triage is not None:
        from .handback_contract import validate_triage_report

        validation = validate_triage_report(triage)
        source = validation.source
        failing_count = validation.failing_test_count
        manifest_hash = manifest_hash or validation.manifest_hash
        correlation_key = correlation_key or validation.correlation_key
        if not validation.ok:
            _log.warning(
                "handback REJECTED correlation_key=%s: malformed triage report: %s",
                correlation_key,
                "; ".join(validation.errors),
            )
            return {
                "success": False,
                "rejected": True,
                "started": False,
                "correlation_key": correlation_key,
                "contract_version": validation.contract_version,
                "validation_errors": validation.errors,
                "message": (
                    "Triage report failed schema validation — QA Fixer not run. "
                    "Fix the report and resend."
                ),
            }

    if not confirm:
        return {
            "success": True,
            "confirm": False,
            "started": False,
            "would_write": str(target),
            "correlation_key": correlation_key,
            "manifest_hash": manifest_hash,
            "message": (
                "Preview only. Re-call with confirm=true to write "
                "QA_FIX_REQUEST.md and run the QA Fixer."
            ),
        }

    from pfactory.tfactory_client import _locate_build_commit  # noqa: PLC0415

    if tested_sha is not None and re.fullmatch(r"[0-9a-fA-F]{40}", tested_sha) is None:
        return {
            "success": False,
            "rejected": True,
            "started": False,
            "message": "Invalid tested SHA",
        }
    try:
        located = (
            await asyncio.to_thread(_locate_build_commit, spec, spec.name)
            if tfactory_task_id or tested_sha
            else None
        )
    except (OSError, subprocess.SubprocessError):
        if not tested_sha:
            raise  # as today: pre_fix_sha would silently change the receipt key
        located = None
    pre_fix_sha = tested_sha or (located[1] if located else None)
    if pre_fix_sha is not None:
        pre_fix_sha = pre_fix_sha.lower()
    reservation: Path | None = None
    if tfactory_task_id:
        key = json.dumps([tfactory_task_id, pre_fix_sha, manifest_hash])
        reservation = (
            spec / "handback_receipts" / hashlib.sha256(key.encode()).hexdigest()
        )
    # Refuse only a provably stale tested commit (#2178); a replay of an
    # accepted handback (its receipt exists) still answers ``duplicate``.
    if (
        tested_sha
        and not retry
        and not (reservation is not None and reservation.exists())
    ):
        tested = tested_sha.lower()
        if (spec / _SUPERSEDED_DIR / tested).exists() or (
            located is not None
            and tested != located[1].lower()
            and await asyncio.to_thread(
                _head_moved_past, located[0], tested, located[1]
            )
        ):
            _log.warning(
                "handback REJECTED correlation_key=%s: stale tested SHA",
                correlation_key,
            )
            return {
                "success": False,
                "rejected": True,
                "started": False,
                "stale": True,
                "message": "Stale tested SHA: the task head has moved past it",
            }
    # #2579: after the duplicate receipt, before anything is written or reserved.
    if check_pause and not (reservation is not None and reservation.exists()):
        check_pause()
    if reservation is not None:
        reservation.parent.mkdir(exist_ok=True)
        try:
            with reservation.open("x"):
                pass
        except FileExistsError:
            from pfactory.tfactory_client import send_fix_completed  # noqa: PLC0415

            pushed = spec / "handback_receipts" / f"{reservation.name}.pushed"
            if pushed.exists():
                try:
                    pending = json.loads(pushed.read_text())
                    delivered = await send_fix_completed(
                        spec, spec.name, head_sha=pending["head_sha"], receipt=pending
                    )
                    if delivered.get("sent") or delivered.get("reason") == "unchanged":
                        pushed.unlink(missing_ok=True)
                        current = spec / "handback_pushed.json"
                        if (
                            current.exists()
                            and json.loads(current.read_text()).get("receipt_key")
                            == reservation.name
                        ):
                            current.unlink(missing_ok=True)
                except (OSError, ValueError, KeyError):
                    _log.debug(
                        "could not replay pending handback receipt", exc_info=True
                    )
            return {
                "success": True,
                "confirm": True,
                "started": False,
                "duplicate": True,
            }
        (spec / "handback_pushed.json").unlink(missing_ok=True)
        # A new cycle starts clean: the old refusal belongs to the old fix (#2341).
        (spec / "handback_refused.json").unlink(missing_ok=True)

    # Record the handback (manifest hash for audit + assertion baseline) before
    # anything writes to the tree, so the end-of-cycle guard has a clean before.
    await asyncio.to_thread(
        record_handback,
        spec,
        source=source,
        correlation_key=correlation_key,
        manifest_hash=manifest_hash,
        failing_test_count=failing_count,
        triage_present=triage is not None,
        tfactory_task_id=tfactory_task_id,
        pre_fix_sha=pre_fix_sha,
        receipt_key=reservation.name if reservation else None,
        human_note=human_note,
    )

    try:
        await asyncio.to_thread(write_fix_request, spec, fix_request_md)
        fixer_result = await (fixer_fn or _default_fixer)(spec)
    except Exception:
        if reservation is not None:
            reservation.unlink(missing_ok=True)
        raise
    return {
        "success": True,
        "confirm": True,
        "started": True,
        "wrote": str(target),
        "correlation_key": correlation_key,
        "manifest_hash": manifest_hash,
        **fixer_result,
    }
