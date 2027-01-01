#!/usr/bin/env python3
"""
Git Worktree Manager - Per-Spec Architecture
=============================================

Each spec gets its own worktree:
- Worktree path: .aifactory/worktrees/tasks/{spec-name}/
- Branch name: aifactory/{spec-name}

This allows:
1. Multiple specs to be worked on simultaneously
2. Each spec's changes are isolated
3. Branches persist until explicitly merged
4. Clear 1:1:1 mapping: spec → worktree → branch
"""

import asyncio
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import time
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from types import ModuleType
from typing import Any, Literal

from core.child_env import child_env, merge_driver_pins
from core.commit_trailers import commit_message_args, trailer_block
from core.git_credentials import github_env
from core.git_metadata import (
    record_base_sha,
    record_baseline,
    record_worktree_baseline,
)
from core.git_retry import retry_network

fcntl: ModuleType | None
try:  # pragma: no cover - platform dependent
    import fcntl as _fcntl

    fcntl = _fcntl
except ImportError:  # pragma: no cover - non-POSIX
    fcntl = None

logger = logging.getLogger(__name__)

# Cross-process serialization of git mutations on the SHARED base repo.
#
# Admission control (#672) lets MULTIPLE independent builds run concurrently in
# one pod, each constructing its own WorktreeManager against the SAME
# project_dir/.git. `git worktree add` / `branch -D` / `worktree remove` /
# `merge` / `commit` all mutate that shared .git (.git/worktrees, refs, the
# index) and take git's own index.lock — but each build is a separate process,
# so the per-build asyncio locks (e.g. parallel_integration's create_lock) do
# NOT serialize across builds. Two concurrent builds can then collide on
# index-lock contention or corrupt refs.
#
# We serialize those mutations on a single per-repo flock sentinel. The lock is
# bounded (timeout -> clear error) so a wedged holder can't hang a build
# forever, and the sentinel is intentionally never unlinked (deleting an flock
# target races concurrent holders — same rationale as agents/inbox.py).
_GIT_LOCK_TIMEOUT_SECONDS = float(os.getenv("AIFACTORY_GIT_LOCK_TIMEOUT", "120"))
_GIT_LOCK_FILENAME = "aifactory-worktree.lock"
# Bound the pre-worktree `git fetch origin <base>` (#1106) so an unreachable
# remote fails the build in a couple of minutes instead of hanging it.
_FETCH_TIMEOUT_SECONDS = 180.0
# `git check-ignore` is a purely local pattern match; if it has not answered in
# 30s something is wrong and the gitignore step should give up, not wedge.
_GIT_CHECK_IGNORE_TIMEOUT_SECONDS = 30.0
# git's verdict for "this branch is not on the remote", as opposed to an
# unreachable or unauthorised remote. Only this one is safe to proceed past
# (#1106): a branch the remote has never heard of cannot be behind it.
_REMOTE_REF_MISSING = "couldn't find remote ref"

# Ambient git env vars that pin git to ONE specific repo/index/work tree.
#
# This manager drives git across SEVERAL repos and worktrees (base repo +
# every linked worktree), so any inherited value here silently aims git at the
# wrong index. Git exports these into hook environments — notably
# `GIT_INDEX_FILE=.git/index` (relative!) during a pre-commit hook — so any
# AIFactory code that runs under a git hook inherits them. A relative
# GIT_INDEX_FILE re-resolves against each git child's own cwd; inside a linked
# worktree `.git` is a FILE, not a directory, so `git worktree add` dies with
# "fatal: .git/index: index file open failed: Not a directory" (#819).
_AMBIENT_GIT_VARS = frozenset(
    {
        "GIT_INDEX_FILE",
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_COMMON_DIR",
        "GIT_OBJECT_DIRECTORY",
    }
)


def _git_env() -> dict[str, str]:
    """Scrubbed git environment: host secrets dropped, repo-pinning vars removed.

    Built through ``child_env``: no GitHub token (#1723): the one network
    call adds it per call via ``github_env``. The ``core.hooksPath`` and
    ``core.fsmonitor`` pins are applied. Ambient ``GIT_*`` vars
    (``_AMBIENT_GIT_VARS``) are dropped.

    ``GIT_TERMINAL_PROMPT=0`` is forced on: this manager runs headless (control
    plane pod, build Job), so a remote that wants credentials must FAIL rather
    than block forever on a prompt nobody can answer (#1106 added a network
    fetch to the worktree path; a hang there would wedge the build).
    """
    env: dict[str, str] = child_env(extra={"GIT_TERMINAL_PROMPT": "0"})
    for k in _AMBIENT_GIT_VARS:
        env.pop(k, None)
    return env


# Artifacts a task worktree must never commit, each paired with a probe path
# used to ask git whether that rule is already in force here.
#
# Committing them makes concurrent parallel coders collide on merge-back
# (binary .coverage conflicts, duplicate .pyc) — found live in the 001
# benchmark. ``.aifactory/`` carries the factory's own runtime state
# (``status.json`` since #1106); a worktree inherits the base branch's tracked
# .gitignore, which is NOT where ``init.ensure_gitignore_entry`` writes, so the
# rule has to be re-stated here or the coder can stage factory internals into
# the PR the Approve control opens.
_ARTIFACT_RULES: tuple[tuple[str, str], ...] = (
    ("__pycache__/", "__pycache__/m.pyc"),
    ("*.py[cod]", "m.pyc"),
    (".coverage", ".coverage"),
    (".coverage.*", ".coverage.1"),
    ("htmlcov/", "htmlcov/index.html"),
    (".pytest_cache/", ".pytest_cache/CACHEDIR.TAG"),
    (".mypy_cache/", ".mypy_cache/m"),
    (".ruff_cache/", ".ruff_cache/m"),
    (".tox/", ".tox/m"),
    (".nox/", ".nox/m"),
    ("*.egg-info/", "m.egg-info/PKG-INFO"),
    (".eggs/", ".eggs/m"),
    ("dist/", "dist/m"),
    ("build/", "build/m"),
    ("node_modules/", "node_modules/m"),
    (".DS_Store", ".DS_Store"),
    (".aifactory/", ".aifactory/status.json"),
)
# Cargo's build folder is ignored by its own path only: another folder named
# target/ (web/src/target) is source.
_CARGO_PATTERN = re.compile(r"/(?:[^*?\[\]\\\n]+/)?target/")


def _cargo_rules(path: Path) -> tuple[tuple[str, str], ...]:
    """``(pattern, probe)`` for the target/ folder of each outermost Cargo
    project, or of the root in a repository that has no code yet."""

    def files(*args: str) -> list[PurePosixPath]:
        out = subprocess.run(  # noqa: S603 - fixed argv, no shell
            ["git", "ls-files", "-z", *args],  # noqa: S607
            cwd=str(path),
            capture_output=True,
            check=True,
            env=_git_env(),
            timeout=_GIT_CHECK_IGNORE_TIMEOUT_SECONDS,
        ).stdout
        return [PurePosixPath(os.fsdecode(f)) for f in out.split(b"\0") if f]

    def is_docs(f: PurePosixPath) -> bool:
        return (
            f.name.upper().startswith(("README", "LICENSE"))
            or f.suffix.lower() in (".md", ".rst")
            or f.parts[0] == "docs"
            or f.name.startswith(".")
            # settings in a hidden folder; a script in .github/actions is code
            or (f.parts[0].startswith(".") and f.suffix in (".yml", ".yaml", ".json"))
        )

    try:
        manifests = files(
            "--cached",
            "--others",
            "--exclude-standard",
            "--",
            "Cargo.toml",
            "**/Cargo.toml",
        )
        folders = {m.parent for m in manifests}
        folders = {d for d in folders if folders.isdisjoint(d.parents)}
        if not folders:
            if not all(is_docs(f) for f in files()):
                return ()
            folders = {PurePosixPath(".")}
        rules = []
        for folder in sorted(folders):
            pattern = "/" + (folder / "target").as_posix() + "/"
            if _CARGO_PATTERN.fullmatch(pattern) and not files(
                "--", f":(literal){pattern.strip('/')}"
            ):
                rules.append((pattern, pattern.strip("/") + "/m"))
    except (OSError, subprocess.SubprocessError):
        return ()
    return tuple(rules)


_GITIGNORE_HEADER = (
    "# Build / test artifacts (auto-added by AIFactory so parallel waves merge cleanly)"
)


def _unignored_artifact_rules(worktree_path: Path) -> list[str]:
    """The artifact patterns git does NOT already ignore in this worktree.

    ``git check-ignore`` is the authority, and asking it is the whole point of
    the check: it accounts for the worktree's own ``.gitignore``, nested ones,
    ``.git/info/exclude`` and the user's global excludes, and for rules spelled
    differently than ours (a project's ``*.pyc`` covers our ``*.py[cod]``). So
    "already done" means "these paths are ignored", not "this file happens to
    mention a string" — the #1172 defect, where any repo with a ``.coverage``
    line, i.e. most Python repos, silently received nothing.

    If git cannot answer (path is not a repo, git missing, timeout) fall back to
    "nothing is ignored" and let the caller write the full block, best-effort.
    """
    if not _ARTIFACT_RULES:  # pragma: no cover - defensive
        return []
    rules = _ARTIFACT_RULES + _cargo_rules(Path(worktree_path))
    try:
        proc = subprocess.run(
            # S607: literal "git", no shell, fixed argv — same shape as the
            # sibling calls in this module. check=False: rc 1 ("nothing here is
            # ignored") is a normal answer, not a failure.
            ["git", "check-ignore", "--no-index", "--stdin"],  # noqa: S607
            cwd=str(worktree_path),
            input="\n".join(probe for _, probe in rules),
            capture_output=True,
            text=True,
            check=False,
            env=_git_env(),
            timeout=_GIT_CHECK_IGNORE_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.debug("check-ignore unavailable in %s: %s", worktree_path, exc)
        return [pattern for pattern, _ in rules]
    # 0 = some path is ignored, 1 = none are; anything else (128: not a repo) is
    # an answer we did not get, so assume nothing is covered.
    if proc.returncode not in (0, 1):
        logger.debug(
            "check-ignore failed in %s: %s", worktree_path, proc.stderr.strip()[:200]
        )
        return [pattern for pattern, _ in rules]
    ignored = set(proc.stdout.splitlines())
    return [pattern for pattern, probe in rules if probe not in ignored]


def _ensure_artifact_gitignore(worktree_path: Path) -> None:
    """Make sure a worktree ignores build/test artifacts. Best-effort/no-raise.

    Appends ONLY the rules git does not already enforce here, as one clearly
    marked block, leaving whatever the managed project already had byte-for-byte
    intact — this is not a repo the factory owns. Idempotent by construction:
    after a run git ignores every pattern, so the next run finds nothing missing
    and writes nothing.
    """
    missing = _unignored_artifact_rules(worktree_path)
    if not missing:
        return
    block = _GITIGNORE_HEADER + "\n" + "".join(f"{pattern}\n" for pattern in missing)
    try:
        gi = Path(worktree_path) / ".gitignore"
        # Bytes, not text: text mode rewrites CRLF line endings.
        existing = gi.read_bytes() if gi.exists() else b""
        if existing:
            if not existing.endswith(b"\n"):
                existing += b"\n"
            existing += b"\n"
        gi.write_bytes(existing + block.encode("utf-8"))
    except OSError as exc:
        logger.debug("could not ensure .gitignore in %s: %s", worktree_path, exc)


def commit_artifact_gitignore(path: Path) -> None:
    """Commit the factory's own ``.gitignore`` block in a build tree (#2380).

    Parallel child branches commit the same block, and git will not merge over
    the uncommitted copy. Only when nothing else is staged and the file is
    HEAD's content plus that block. Best-effort/no-raise.
    """

    def git(*args: str) -> subprocess.CompletedProcess[bytes]:
        return subprocess.run(  # noqa: S603 - fixed argv, no shell
            ["git", *pins, *args],  # noqa: S607
            cwd=path,
            capture_output=True,
            env=_git_env(),
            check=False,
        )

    try:
        pins = merge_driver_pins(path, env=_git_env())
        if (
            git(
                "diff", "--cached", "--no-ext-diff", "--no-textconv", "--quiet"
            ).returncode
            != 0
        ):
            return
        # --filters: HEAD's copy as checked out, after line-ending conversion.
        tracked = git("cat-file", "--filters", "HEAD:.gitignore")
        if (
            tracked.returncode != 0
            and git("cat-file", "-e", "HEAD:.gitignore").returncode == 0
        ):
            return
        head = tracked.stdout if tracked.returncode == 0 else b""
        # Committing the block must not take a mode or type change with it.
        raw = git(
            "diff", "--no-ext-diff", "--no-textconv", "--raw", "--", ".gitignore"
        ).stdout.split()
        if raw and raw[0][1:] != raw[1]:
            return
        working = (Path(path) / ".gitignore").read_bytes()
        added = working[len(head) :].decode("utf-8", errors="replace")
        lines = added.strip("\n").split("\n")
        if not (
            working.startswith(head)
            and (not head or added.startswith("\n"))
            and lines[0] == _GITIGNORE_HEADER
            and len(lines) > 1
            and all(
                line in {p for p, _ in _ARTIFACT_RULES}
                or _CARGO_PATTERN.fullmatch(line)
                for line in lines[1:]
            )
        ):
            return
        message = "aifactory: ignore build and test artifacts"
        if (
            git("add", "--", ".gitignore").returncode != 0
            or git("commit", "-m", message, "--", ".gitignore").returncode != 0
        ):
            git("reset", "-q", "--", ".gitignore")
            logger.warning("could not commit the artifact .gitignore block")
    except (OSError, RuntimeError) as exc:
        logger.warning("could not commit the artifact .gitignore block: %s", exc)


def merge_retry_hint(files: Iterable[str]) -> str:
    """What to do about a merge refused or failed over ``files``."""
    hint = "Commit or move these files, then run the merge again."
    if ".gitignore" in files:
        hint += "\nFor .gitignore, committing it is enough to continue."
    return hint


class WorktreeError(Exception):
    """Error during worktree operations."""

    pass


def _git(
    cwd: Path,
    args: list[str],
    env: dict[str, str] | None = None,
    errors: str = "replace",
    timeout: float | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run git in ``cwd``; see ``WorktreeManager._run_git``."""
    return subprocess.run(
        ["git", "-c", "core.bare=false"] + args,
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors=errors,
        env=env if env is not None else _git_env(),
        timeout=timeout,
    )


def _git_paths(
    root: Path, args: list[str], env: dict[str, str] | None = None
) -> set[str]:
    """The NUL-separated output of a git command; raises when it fails."""
    # Bytes, not text=True: that turns a carriage return in a name into a newline.
    result = subprocess.run(  # noqa: S603 - fixed argv
        ["git", "-c", "core.bare=false", *args],  # noqa: S607
        cwd=root,
        capture_output=True,
        check=False,
        env=env if env is not None else _git_env(),
    )
    if result.returncode != 0:
        error = result.stderr.decode("utf-8", "replace").strip()
        raise WorktreeError(error or f"git failed: {args}")
    # A name that is not UTF-8 is passed back to git as it is.
    names = result.stdout.decode("utf-8", "surrogateescape").split("\0")
    return set(filter(None, names))


def _edited_behind_git(root: Path, assumed: list[str], pins: list[str]) -> set[str]:
    """Those assume-unchanged files that differ from the index.

    When a merge fails git restores what it saved, which leaves these edits
    out, so one anywhere in the checkout can be lost.
    """
    if not assumed:
        return set()
    index = _git(root, ["rev-parse", "--git-path", "index"]).stdout.strip()
    with tempfile.TemporaryDirectory() as tmp:
        # A copy of the index with the flags cleared, so that git looks.
        copy = str(Path(tmp) / "index")
        shutil.copy2(root / index, copy)
        env = {**_git_env(), "GIT_INDEX_FILE": copy}
        git = ["-c", "core.ignorestat=false", *pins]
        for start in range(0, len(assumed), 500):
            flags = ["update-index", "--no-assume-unchanged", "--"]
            _git_paths(root, [*git, *flags, *assumed[start : start + 500]], env)
        _git_paths(root, [*git, "update-index", "-q", "--refresh"], env)
        diff = ["diff-files", "--no-ext-diff", "--no-textconv", "--name-only", "-z"]
        changed = _git_paths(root, [*git, *diff], env)
    return changed & set(assumed)


def _in_the_way(root: Path, added: set[str]) -> set[str]:
    """Untracked files, ignored ones too, where a merge would create ``added``.

    git replaces an ignored file without a word; ``--no-overwrite-ignore``
    changes that for a fast-forward only.
    """
    blockers = set()
    for name in added:
        parts = name.split("/")
        for end in range(1, len(parts) + 1):
            path = "/".join(parts[:end])
            full = root / path
            if not os.path.lexists(full):
                break
            if end == len(parts) or full.is_symlink() or not full.is_dir():
                blockers.add(path)
                break
    found: set[str] = set()
    ordered = sorted(blockers)
    for start in range(0, len(ordered), 500):
        others = ["--literal-pathspecs", "ls-files", "--others", "-z", "--"]
        found |= _git_paths(root, [*others, *ordered[start : start + 500]])
    return found


_GIT_USAGE_ERROR = 129


def merge_tree(
    cwd: Path, pins: list[str], base: str, branch: str
) -> subprocess.CompletedProcess[str]:
    """Merge in memory, for both merge paths; raises when git is older than 2.38."""
    merged = _git(
        cwd,
        [*pins, "merge-tree", "--write-tree", "--no-messages", base, branch],
    )
    if merged.returncode == _GIT_USAGE_ERROR:  # no --write-tree before 2.38
        raise WorktreeError("git 2.38 or newer is needed to check a merge first")
    return merged


def merge_refusal(
    project_dir: Path, base: str, branch: str, pins: list[str]
) -> str | None:
    """Why ``branch`` must not be merged into ``base`` in this checkout, or None.

    git refuses most overlaps with local work itself. It restores a locally
    deleted file without a word, replaces ignored files, and does not see edits
    to assume-unchanged or skip-worktree files.
    """
    top = _git(project_dir, ["rev-parse", "--show-toplevel"], errors="surrogateescape")
    if top.returncode != 0:
        raise WorktreeError(top.stderr.strip())
    root = Path(top.stdout.removesuffix("\n"))  # diff names paths from here
    if _git(root, ["rev-parse", "-q", "--verify", "MERGE_HEAD"]).returncode != 1:
        return (
            "a merge is already in progress. Commit or abort it, then run the "
            "merge again."
        )
    diff = [*pins, "diff", "--no-ext-diff", "--no-textconv", "--no-renames"]
    diff += ["--name-only", "-z"]
    deleted = _git_paths(root, [*diff, "--diff-filter=D", "HEAD", "--"])
    listed = _git_paths(root, ["ls-files", "-v", "-z"])
    assumed = [entry[2:] for entry in listed if entry[0].islower()]
    flagged = set(assumed) | {entry[2:] for entry in listed if entry[0] in "Ss"}

    merged = merge_tree(root, pins, base, branch)
    if merged.returncode not in (0, 1):  # 1: conflicts, the tree still exists
        raise WorktreeError(merged.stderr.strip())
    tree = merged.stdout.split("\n", 1)[0]
    at_risk = _in_the_way(
        root, _git_paths(root, [*diff, "--diff-filter=A", "HEAD", tree, "--"])
    )
    if deleted or flagged:
        touched = (
            _git_paths(root, [*diff, "HEAD", base, "--"])
            | _git_paths(root, [*diff, f"{base}...{branch}", "--"])
            # What the merge really writes, so renames on the base side count.
            | _git_paths(root, [*diff, base, tree, "--"])
        )
        at_risk |= touched & (deleted | flagged)
        at_risk |= _edited_behind_git(root, assumed, pins)
    if not at_risk:
        return None
    files = sorted(at_risk)
    reason = "local changes in these files could be lost:\n  "
    reason += "\n  ".join(files)
    if at_risk & flagged:
        reason += (
            "\nFor a file marked assume-unchanged or skip-worktree, first unmark "
            "it (git update-index --no-assume-unchanged or --no-skip-worktree)."
        )
    # A name that is not UTF-8 must not make the message itself fail.
    message = f"{reason}\n{merge_retry_hint(files)}"
    return message.encode("utf-8", "replace").decode()


class _BaseRepoGitLock:
    """Exclusive cross-process flock on the shared base repo's .git.

    All concurrent builds that share a base repo agree on one sentinel file
    (``<git-common-dir>/aifactory-worktree.lock``) and take an exclusive
    ``fcntl.flock`` on it, so the actual git mutations queue instead of racing
    the shared index/refs. Bounded by ``timeout``; the sentinel is never
    unlinked (deleting an flock target races concurrent holders).
    """

    def __init__(
        self, lock_path: Path | str, timeout: float = _GIT_LOCK_TIMEOUT_SECONDS
    ):
        self._lock_path = Path(lock_path)
        self._timeout = timeout
        self._fd: int | None = None

    def __enter__(self) -> "_BaseRepoGitLock":
        self._lock_path.parent.mkdir(parents=True, exist_ok=True)
        self._fd = os.open(str(self._lock_path), os.O_CREAT | os.O_RDWR, 0o600)
        if fcntl is None:  # pragma: no cover - non-POSIX: degrade to no-op lock
            return self
        start = time.monotonic()
        while True:
            try:
                fcntl.flock(self._fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return self
            except (BlockingIOError, OSError):
                if time.monotonic() - start >= self._timeout:
                    os.close(self._fd)
                    self._fd = None
                    raise WorktreeError(
                        f"Timed out after {self._timeout:.0f}s waiting for the "
                        f"base-repo git lock ({self._lock_path}). Another build "
                        f"is holding it, or a previous build wedged."
                    ) from None
                time.sleep(0.02)

    def __exit__(self, *_exc: object) -> Literal[False]:
        if self._fd is not None:
            try:
                if fcntl is not None:
                    fcntl.flock(self._fd, fcntl.LOCK_UN)
            finally:
                os.close(self._fd)
                self._fd = None
        return False


@dataclass
class WorktreeInfo:
    """Information about a spec's worktree."""

    path: Path
    branch: str
    spec_name: str
    base_branch: str
    is_active: bool = True
    commit_count: int = 0
    files_changed: int = 0
    additions: int = 0
    deletions: int = 0


class WorktreeManager:
    """
    Manages per-spec Git worktrees.

    Each spec gets its own worktree in .aifactory/worktrees/tasks/{spec-name}/ with
    a corresponding branch aifactory/{spec-name}.
    """

    def __init__(
        self,
        project_dir: Path,
        base_branch: str | None = None,
        worker_task: str | None = None,
    ):
        """``worker_task``: this manager only handles that task's parallel workers."""
        self.project_dir = project_dir
        self.worker_task = worker_task
        # Self-heal a stray core.bare=true on the primary checkout BEFORE any
        # other git command runs (base-branch detection, worktree ops, ...).
        # See _ensure_not_bare for why this is needed.
        self._ensure_not_bare()
        self.base_branch = self._resolve_base_branch(base_branch)
        self.worktrees_dir = project_dir / ".aifactory" / "worktrees" / "tasks"
        self._merge_lock = asyncio.Lock()
        self._git_lock_path = self._resolve_git_lock_path()

    def _resolve_base_branch(self, requested: str | None) -> str:
        """Resolve the base branch a new worktree is cut from.

        A caller-supplied base (e.g. the ``/start`` payload's ``baseBranch``) is
        honoured ONLY when it resolves to a real commit in this repo. Otherwise
        ``git worktree add -b aifactory/<spec> <path> <base>`` fails with a
        WorktreeError, the build falls back to running on the primary checkout's
        branch (often ``main``), and the dedicated ``aifactory/<spec>`` branch is
        never created — so the AIFactory→TFactory handoff has no build branch to
        push and verify runs hollow. A missing/invalid base degrades to detection
        (DEFAULT_BRANCH → main/master → current) instead of blowing up the build.
        """
        if requested:
            from trusted_plan import _safe_branch  # noqa: PLC0415

            if not _safe_branch(requested):
                raise WorktreeError("Invalid base branch")
            result = self._run_git(["rev-parse", "--verify", "--quiet", requested])
            if result.returncode == 0:
                return requested  # exists → honour it
            # returncode 1 = valid repo, ref genuinely missing → fall back so the
            # worktree is cut from a real base. Any other code (e.g. 128 = not a
            # git repo / git unavailable) means we CAN'T validate — keep the
            # requested base verbatim (prior behaviour) rather than shelling out
            # to detection, which would raise outside a real repo.
            if result.returncode == 1:
                logger.warning(
                    "requested base_branch %r does not resolve in this repo; "
                    "falling back to detected base branch",
                    requested,
                )
                return self._detect_base_branch()
            return requested
        return self._detect_base_branch()

    def _resolve_start_point(self) -> str:
        """The revision a new task worktree is cut from, refreshed from origin (#1106).

        The checkout a build runs in is cloned once and reused, so its LOCAL
        base branch drifts behind ``origin/<base>`` by however many merges have
        landed since. Cutting the task branch from that stale ref produces a PR
        based on an old commit, which conflicts with everything merged in the
        meantime — the Factory#245 HITL demo hit exactly this
        (``mergeable_state: dirty``).

        So fetch ``origin`` and cut from the FETCHED tip. Deliberately does NOT
        move the local base ref (the #960 helper's ``reset --hard`` is safe only
        on the disposable kubejob clone; the subprocess backend shares one
        checkout with concurrent builds and a merge-back that has it checked
        out). Both backends route their build worktree through
        ``create_worktree``, so fixing it here covers subprocess and kubejob.

        Failure is LOUD — a fetch that fails RAISES rather than falling back to
        the local ref. Falling back is the whole bug: it produces a green-looking
        build whose PR cannot merge, discovered only by a human clicking Approve.
        A failed build says so immediately and costs one retry. The only case
        that proceeds is a repo with no ``origin`` at all, which has nothing to
        be stale against (offline dev, unit fixtures).

        A base branch that does not exist on the remote AT ALL is the same
        category as having no remote: there is nothing it could be behind, so it
        proceeds. This is the documented ``_detect_base_branch`` fallback (a repo
        with no main/master, cut from the current branch), which would otherwise
        hard-fail every build on a remote ref that was never supposed to exist.

        Note there is deliberately NO "the local base already matches
        ``origin/<base>``, so it must be fine" escape hatch. A remote-tracking
        ref is the memory of some earlier fetch, not evidence of currency — in a
        checkout that never fetched it matches the stale local branch exactly,
        which is the reported failure. Unreachable, unauthorised and unresolvable
        remotes all still raise; only a branch the remote has never heard of
        passes, and only on git's own "couldn't find remote ref" verdict.
        """
        if self.worker_task is not None:
            # A worker continues the LOCAL task branch: origin may hold an older
            # push of it, without the steps built in this run (#2622).
            return self.base_branch
        remotes = self._run_git(["remote"])
        if remotes.returncode != 0 or "origin" not in remotes.stdout.split():
            logger.info(
                "no 'origin' remote in %s; cutting the worktree from the local "
                "base branch %r (#1106)",
                self.project_dir,
                self.base_branch,
            )
            return self.base_branch

        with github_env(_git_env()) as env:
            fetch = retry_network(
                lambda: self._run_git(
                    ["fetch", "--", "origin", f"refs/heads/{self.base_branch}"],
                    timeout=_FETCH_TIMEOUT_SECONDS,
                    env=env,
                )
            )
        if fetch.returncode != 0:
            stderr = fetch.stderr.strip()
            if _REMOTE_REF_MISSING in stderr.lower():
                logger.warning(
                    "base branch %r does not exist on origin; it is local-only, so "
                    "there is no remote tip to be behind — cutting the worktree "
                    "from the local ref (#1106)",
                    self.base_branch,
                )
                return self.base_branch
            raise WorktreeError(
                f"Could not fetch base branch '{self.base_branch}' from origin in "
                f"{self.project_dir}:\n"
                f"  {fetch.stderr.strip() or 'no stderr'}\n"
                f"\n"
                f"Refusing to cut a build branch from an unverified base. A stale "
                f"base is what produces a PR that cannot be merged (#1106), which "
                f"breaks the Approve control silently. Fix the remote or its "
                f"credentials and retry the build."
            )

        logger.info(
            "refreshed base %r from origin before cutting the worktree (#1106)",
            self.base_branch,
        )
        # FETCH_HEAD was just written by the fetch above to the fetched tip. More
        # reliable than origin/<base>, which a remote configured without a
        # fetch refspec leaves unwritten.
        return "FETCH_HEAD"

    def _resolve_git_lock_path(self) -> Path:
        """Path to the per-base-repo git mutation sentinel.

        Lives in the git COMMON dir so every linked worktree and every
        concurrent build that shares this base repo lands on the same sentinel
        (a worktree's ``.git`` file points back here). Falls back to
        ``project_dir/.git`` if resolution fails.
        """
        try:
            # Route through _run_git (not a raw subprocess) so we don't add a
            # new subprocess call site to the strict-ruff baseline.
            result = self._run_git(["rev-parse", "--git-common-dir"])
            if result.returncode == 0 and result.stdout.strip():
                git_dir = Path(result.stdout.strip())
                if not git_dir.is_absolute():
                    git_dir = (self.project_dir / git_dir).resolve()
                return git_dir / _GIT_LOCK_FILENAME
        except Exception as exc:  # pragma: no cover - defensive
            logger.debug("git-common-dir resolution failed: %s", exc)
        return self.project_dir / ".git" / _GIT_LOCK_FILENAME

    @contextmanager
    def _base_repo_git_lock(self) -> Iterator[None]:
        """Serialize cross-process git mutations on the shared base repo.

        Wrap any operation that touches the shared ``.git`` (index, refs,
        ``.git/worktrees``) so concurrent builds queue briefly instead of
        racing git's index.lock. Bounded; raises WorktreeError on timeout.
        """
        with _BaseRepoGitLock(self._git_lock_path):
            yield

    def _ensure_not_bare(self) -> None:
        """Guarantee the primary checkout is not marked as a bare repository.

        A normal checkout that hosts linked worktrees must have
        ``core.bare=false``. Certain external tools and git operations can leave
        ``core.bare=true`` on the primary repo, after which every plain git
        command fails with ``fatal: this operation must be run in a work tree``
        — breaking worktree creation, status checks, and merges. Because a
        WorktreeManager is constructed on every build/worktree action, healing
        it here keeps the repo healthy for AIFactory *and* any other git user
        (CI scripts, the host shell). Best-effort: never raise.
        """
        try:
            result = subprocess.run(
                ["git", "config", "--local", "core.bare"],
                cwd=self.project_dir,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=_git_env(),
            )
            if result.stdout.strip() == "true":
                subprocess.run(
                    ["git", "config", "--local", "core.bare", "false"],
                    cwd=self.project_dir,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    env=_git_env(),
                )
                logger.warning(
                    "Reset core.bare=true -> false on primary checkout %s "
                    "(a bare-marked checkout breaks all worktree git ops)",
                    self.project_dir,
                )
        except Exception as exc:  # pragma: no cover - defensive
            logger.debug("core.bare self-heal skipped: %s", exc)

    def _detect_base_branch(self) -> str:
        """
        Detect the base branch for worktree creation.

        Priority order:
        1. DEFAULT_BRANCH environment variable
        2. Auto-detect main/master (if they exist)
        3. Fall back to current branch (with warning)

        Returns:
            The detected base branch name
        """
        # 1. Check for DEFAULT_BRANCH env var
        env_branch = os.getenv("DEFAULT_BRANCH")
        if env_branch:
            # Verify the branch exists
            result = subprocess.run(
                ["git", "rev-parse", "--verify", env_branch],
                cwd=self.project_dir,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=_git_env(),
            )
            if result.returncode == 0:
                return env_branch
            else:
                print(
                    f"Warning: DEFAULT_BRANCH '{env_branch}' not found, auto-detecting..."
                )
                logger.warning(
                    f"DEFAULT_BRANCH '{env_branch}' not found, auto-detecting base branch"
                )

        # 2. Auto-detect main/master
        for branch in ["main", "master"]:
            result = subprocess.run(
                ["git", "rev-parse", "--verify", branch],
                cwd=self.project_dir,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=_git_env(),
            )
            if result.returncode == 0:
                return branch

        # 3. Fall back to current branch with warning
        current = self._get_current_branch()
        print("Warning: Could not find 'main' or 'master' branch.")
        print(f"Warning: Using current branch '{current}' as base for worktree.")
        print("Tip: Set DEFAULT_BRANCH=your-branch in .env to avoid this.")
        logger.warning(
            f"Could not find 'main' or 'master' branch. Using current branch '{current}' as base for worktree.",
            extra={
                "project_dir": str(self.project_dir),
                "current_branch": current,
            },
        )
        return current

    def _get_current_branch(self) -> str:
        """Get the current git branch."""
        result = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            cwd=self.project_dir,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=_git_env(),
        )
        if result.returncode != 0:
            raise WorktreeError(f"Failed to get current branch: {result.stderr}")
        return result.stdout.strip()

    def _run_git(
        self,
        args: list[str],
        cwd: Path | None = None,
        timeout: float | None = None,
        env: dict[str, str] | None = None,
        errors: str = "replace",
    ) -> subprocess.CompletedProcess[str]:
        """Run a git command and return the result.

        ``-c core.bare=false`` makes every worktree operation immune to a stray
        bare flag on the repo config, even if something re-set it between
        construction and this call (see _ensure_not_bare).

        ``env=_git_env()`` drops inherited GIT_DIR/GIT_INDEX_FILE/... so the
        command targets the repo at ``cwd`` and not whatever repo the ambient
        environment points at (see _AMBIENT_GIT_VARS). An explicit ``env``
        replaces ``_git_env()`` (the base fetch passes the ``github_env`` one).
        """
        return _git(cwd or self.project_dir, args, env, errors, timeout)

    def _unstage_gitignored_files(self) -> None:
        """
        Unstage any staged files that are gitignored in the current branch,
        plus any files in the .aifactory directory which should never be merged.

        This is needed after a --no-commit merge because files that exist in the
        source branch (like spec files in .aifactory/specs/) get staged even if
        they're gitignored in the target branch.
        """
        # Get list of staged files
        result = self._run_git(
            ["diff", "--no-ext-diff", "--no-textconv", "--cached", "--name-only"]
        )
        if result.returncode != 0 or not result.stdout.strip():
            return

        staged_files = result.stdout.strip().split("\n")

        # Files to unstage: gitignored files + .aifactory directory files
        files_to_unstage = set()

        # 1. Check which staged files are gitignored
        # git check-ignore returns the files that ARE ignored
        result = subprocess.run(
            ["git", "check-ignore", "--stdin"],
            cwd=self.project_dir,
            input="\n".join(staged_files),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=_git_env(),
        )

        if result.stdout.strip():
            for file in result.stdout.strip().split("\n"):
                if file.strip():
                    files_to_unstage.add(file.strip())

        # 2. Always unstage .aifactory directory files - these are project-specific
        # and should never be merged from the worktree branch
        magestic_ai_patterns = [".aifactory/", "aifactory/specs/"]
        # Root-level runtime files that agents may commit despite .gitignore
        magestic_ai_root_files = {".aifactory-security.json", ".aifactory-status"}
        for file in staged_files:
            file = file.strip()
            if not file:
                continue
            if file in magestic_ai_root_files:
                files_to_unstage.add(file)
                continue
            for pattern in magestic_ai_patterns:
                if file.startswith(pattern) or f"/{pattern}" in file:
                    files_to_unstage.add(file)
                    break

        if files_to_unstage:
            print(f"Unstaging {len(files_to_unstage)} aifactory/gitignored file(s)...")
            logger.info(
                f"Unstaging {len(files_to_unstage)} aifactory/gitignored files",
                extra={
                    "files": list(files_to_unstage)[:10],  # Log first 10 files
                    "total_count": len(files_to_unstage),
                },
            )
            # Unstage each file
            for file in files_to_unstage:
                self._run_git(["--literal-pathspecs", "reset", "HEAD", "--", file])

    def _switch_refusal(self, pins: list[str]) -> str | None:
        """Why the checkout must not be switched to the base branch, or None."""
        current = self._run_git(["symbolic-ref", "-q", "--short", "HEAD"])
        if current.stdout.strip() == self.base_branch:
            return None
        diff = [*pins, "diff", "--no-ext-diff", "--no-textconv", "--no-renames"]
        staged = sorted(
            _git_paths(self.project_dir, [*diff, "--cached", "--name-only", "-z", "--"])
        )
        if not staged:
            return None
        return (
            "switching branches could absorb these staged changes:\n  "
            + "\n  ".join(staged)
            + f"\n{merge_retry_hint(staged)}"
        )

    def setup(self) -> None:
        """Create worktrees directory if needed."""
        self.worktrees_dir.mkdir(parents=True, exist_ok=True)

    # ==================== Per-Spec Worktree Methods ====================

    def get_worktree_path(self, spec_name: str) -> Path:
        """Get the worktree path for a spec."""
        return self.worktrees_dir / spec_name

    def get_branch_name(self, spec_name: str) -> str:
        """Get the branch name for a spec."""
        metadata = self._handoff_metadata(spec_name)
        if metadata.get("source_branch"):
            return str(metadata["source_branch"])
        return f"aifactory/{spec_name}"

    def _handoff_metadata(self, spec_name: str) -> dict[str, Any]:
        if self.worker_task not in (None, spec_name):
            # The contract is the task's: check it there. The worker gets its own
            # branch, never the approved one (#2622).
            approved = self._handoff_metadata(self.worker_task).get("source_branch")
            if approved == f"aifactory/{spec_name}":
                raise WorktreeError("Worker branch is the approved source branch")
            return {}
        path = (
            self.project_dir / ".aifactory" / "specs" / spec_name / "task_metadata.json"
        )
        try:
            metadata = json.loads(path.read_text())
        except (OSError, ValueError):
            metadata = {}
        from core.contract_trust import ENV, trusted_contract  # noqa: PLC0415

        state = "legacy"
        provenance: dict[str, Any] = {}
        if ENV in os.environ:
            state, contract, _ = trusted_contract(path.parent)
            provenance = (contract or {}).get("provenance", {})
            if state == "hold":
                raise WorktreeError("Unverified approved branch handoff")
            if (
                state == "verified"
                and provenance.get("source_branch")
                and (
                    not isinstance(metadata, dict) or not metadata.get("source_branch")
                )
            ):
                raise WorktreeError("Approved branch handoff metadata missing")
        if not isinstance(metadata, dict) or metadata.get("source_branch") is None:
            return {}
        if ENV in os.environ and (
            state != "verified"
            or any(
                metadata.get(target) != provenance.get(source)
                for source, target in (
                    ("source_branch", "source_branch"),
                    ("approved_head_sha", "approved_head_sha"),
                    ("pr_number", "pr_number"),
                    ("repo", "github_repo"),
                )
            )
        ):
            raise WorktreeError("Unverified approved branch handoff")
        branch = metadata["source_branch"]
        head = metadata.get("approved_head_sha")
        from trusted_plan import _safe_branch  # noqa: PLC0415

        if (
            not _safe_branch(branch)
            or self._run_git(["check-ref-format", "--branch", branch]).returncode != 0
            or not isinstance(head, str)
            or re.fullmatch(r"[0-9a-fA-F]{40}", head) is None
        ):
            raise WorktreeError("Invalid approved branch handoff metadata")
        return metadata

    def worktree_exists(self, spec_name: str) -> bool:
        """Check if a worktree exists for a spec."""
        return self.get_worktree_path(spec_name).exists()

    def get_worktree_info(self, spec_name: str) -> WorktreeInfo | None:
        """Get info about a spec's worktree."""
        worktree_path = self.get_worktree_path(spec_name)
        if not worktree_path.exists():
            return None

        # Verify this is a real git worktree (has .git FILE, not directory)
        # Git worktrees have a .git file that points to the main repo's .git/worktrees/
        # A regular directory inside the repo would not have this
        git_path = worktree_path / ".git"
        if not git_path.exists() or not git_path.is_file():
            # Directory exists but is not a valid worktree
            return None

        # Verify the branch exists in the worktree
        result = self._run_git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=worktree_path)
        if result.returncode != 0:
            return None

        actual_branch = result.stdout.strip()

        # Get statistics
        stats = self._get_worktree_stats(spec_name)

        return WorktreeInfo(
            path=worktree_path,
            branch=actual_branch,
            spec_name=spec_name,
            base_branch=self.base_branch,
            is_active=True,
            **stats,
        )

    def _check_branch_namespace_conflict(self) -> str | None:
        """
        Check if a branch named 'aifactory' exists, which would block creating
        branches in the 'aifactory/*' namespace.

        Git stores branch refs as files under .git/refs/heads/, so a branch named
        'aifactory' creates a file that prevents creating the 'aifactory/'
        directory needed for 'aifactory/{spec-name}' branches.

        Returns:
            The conflicting branch name if found, None otherwise.
        """
        result = self._run_git(["rev-parse", "--verify", "aifactory"])
        if result.returncode == 0:
            return "aifactory"
        return None

    def _get_worktree_stats(self, spec_name: str) -> dict:
        """Get diff statistics for a worktree."""
        worktree_path = self.get_worktree_path(spec_name)

        stats = {
            "commit_count": 0,
            "files_changed": 0,
            "additions": 0,
            "deletions": 0,
        }

        if not worktree_path.exists():
            return stats

        # Compare against the REMOTE base, matching what the worktree was cut
        # from (#1106). The local base ref lags origin, and now that the branch
        # is cut from the fetched tip every commit the checkout had not seen
        # would otherwise be counted as this task's work — a task with two
        # commits reporting dozens in the cockpit.
        # A worker is cut from the local task branch instead (#2622).
        base = (
            f"origin/{self.base_branch}"
            if self.worker_task is None
            and self._run_git(
                [
                    "rev-parse",
                    "--verify",
                    "--quiet",
                    f"refs/remotes/origin/{self.base_branch}",
                ]
            ).returncode
            == 0
            else self.base_branch
        )

        # Commit count
        result = self._run_git(
            ["rev-list", "--count", f"{base}..HEAD"], cwd=worktree_path
        )
        if result.returncode == 0:
            stats["commit_count"] = int(result.stdout.strip() or "0")

        # Diff stats
        result = self._run_git(
            ["diff", "--no-ext-diff", "--no-textconv", "--shortstat", f"{base}...HEAD"],
            cwd=worktree_path,
        )
        if result.returncode == 0 and result.stdout.strip():
            # Parse: "3 files changed, 50 insertions(+), 10 deletions(-)"
            match = re.search(r"(\d+) files? changed", result.stdout)
            if match:
                stats["files_changed"] = int(match.group(1))
            match = re.search(r"(\d+) insertions?", result.stdout)
            if match:
                stats["additions"] = int(match.group(1))
            match = re.search(r"(\d+) deletions?", result.stdout)
            if match:
                stats["deletions"] = int(match.group(1))

        return stats

    def _resolve_question_wip(self, ref: str, *, handoff: bool) -> str:
        if handoff:
            raise WorktreeError("Cannot resume a question on an adopted branch")
        resolved = self._run_git(
            ["rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}"]
        )
        if resolved.returncode != 0:
            raise WorktreeError(f"Could not resolve question WIP ref {ref}")
        return resolved.stdout.strip()

    def create_worktree(  # noqa: PLR0912
        self, spec_name: str, *, resume_start_point: str | None = None
    ) -> WorktreeInfo:
        """
        Create a worktree for a spec.

        Args:
            spec_name: The spec folder name (e.g., "002-implement-memory")
            resume_start_point: Fetched WIP ref for a paused task, if any

        Returns:
            WorktreeInfo for the created worktree

        Raises:
            WorktreeError: If a branch namespace conflict exists or worktree creation fails
        """
        worktree_path = self.get_worktree_path(spec_name)
        handoff = self._handoff_metadata(spec_name)
        branch_name = handoff.get("source_branch") or f"aifactory/{spec_name}"

        # Check for branch namespace conflict (e.g., 'aifactory' blocking 'aifactory/*')
        conflicting_branch = (
            None if handoff else self._check_branch_namespace_conflict()
        )
        if conflicting_branch:
            raise WorktreeError(
                f"Branch '{conflicting_branch}' exists and blocks creating '{branch_name}'.\n"
                f"\n"
                f"Git branch names work like file paths - a branch named 'aifactory' prevents\n"
                f"creating branches under 'aifactory/' (like 'aifactory/{spec_name}').\n"
                f"\n"
                f"Fix: Rename the conflicting branch:\n"
                f"  git branch -m {conflicting_branch} {conflicting_branch}-backup"
            )

        # Cut the branch from the CURRENT remote tip, not the checkout's stale
        # local base ref (#1106). Raises WorktreeError when the base cannot be
        # verified as current — see _resolve_start_point.
        start_point = (
            self._resolve_start_point()
            if not handoff and resume_start_point is None
            else ""
        )
        if resume_start_point is not None:
            start_point = self._resolve_question_wip(
                resume_start_point, handoff=bool(handoff)
            )

        # Serialize the shared-.git mutations below across CONCURRENT BUILDS:
        # `worktree remove`, `branch -D`, and `worktree add` all take git's
        # index.lock and rewrite .git/worktrees + refs. Two builds racing here
        # (now possible under admission control #672) hit index-lock contention
        # or corrupt refs. The lock is per-base-repo and bounded.
        with self._base_repo_git_lock():
            if handoff:
                with github_env(_git_env()) as env:
                    fetch = self._run_git(
                        [
                            "fetch",
                            "--",
                            "origin",
                            f"+refs/heads/{branch_name}:refs/remotes/origin/{branch_name}",
                        ],
                        timeout=_FETCH_TIMEOUT_SECONDS,
                        env=env,
                    )
                if fetch.returncode != 0:
                    raise WorktreeError("Could not fetch approved source branch")
                remote_head = self._run_git(
                    ["rev-parse", f"refs/remotes/origin/{branch_name}^{{commit}}"]
                )
                approved_head = handoff["approved_head_sha"]
                if remote_head.returncode != 0:
                    raise WorktreeError("Could not resolve approved source branch")
                start_point = remote_head.stdout.strip()
                if remote_head.stdout.strip().lower() != approved_head.lower():
                    ledger = (
                        self.project_dir
                        / ".aifactory"
                        / "specs"
                        / spec_name
                        / "memory"
                        / "build_commits.json"
                    )
                    try:
                        commits = json.loads(ledger.read_text()).get("commits")
                    except (OSError, ValueError, AttributeError):
                        commits = None
                    if (
                        not commits
                        or self._run_git(
                            ["merge-base", "--is-ancestor", approved_head, start_point]
                        ).returncode
                        != 0
                    ):
                        raise WorktreeError(
                            "Source branch no longer matches approved head"
                        )
            # Remove existing if present (from crashed previous run or pre-created directory)
            if worktree_path.exists():
                # Check if it's a real worktree (has .git file)
                git_path = worktree_path / ".git"
                if git_path.exists() and git_path.is_file():
                    # Real worktree - use git worktree remove
                    self._run_git(["worktree", "remove", "--force", str(worktree_path)])
                else:
                    # Not a real worktree (e.g., pre-created by agent_service)
                    # Just delete the directory
                    shutil.rmtree(worktree_path, ignore_errors=True)

            # Delete branch if it exists (from previous attempt)
            if not handoff:
                self._run_git(["branch", "-D", branch_name])

            result = self._run_git(
                [
                    "worktree",
                    "add",
                    "-B" if handoff else "-b",
                    branch_name,
                    str(worktree_path),
                    start_point,
                ]
            )

        if result.returncode != 0:
            raise WorktreeError(
                f"Failed to create worktree for {spec_name}: {result.stderr}"
            )

        try:
            record_baseline(
                self.project_dir,
                run=lambda a: ((r := self._run_git(a[1:])).returncode, r.stdout),
            )
            record_worktree_baseline(worktree_path)
            record_base_sha(
                worktree_path,
                run=lambda a: (
                    (r := self._run_git(a[1:], cwd=worktree_path)).returncode,
                    r.stdout,
                ),
            )
        except RuntimeError as exc:
            raise WorktreeError(
                f"could not record the git metadata baseline: {exc}"
            ) from exc

        print(f"Created worktree: {worktree_path.name} on branch {branch_name}")
        logger.info(
            f"Created worktree for spec '{spec_name}'",
            extra={
                "worktree_path": str(worktree_path),
                "branch_name": branch_name,
                "base_branch": self.base_branch,
            },
        )

        # Ensure build/test artifacts are gitignored so concurrent coders never
        # commit them. Without this, each parallel coder commits .coverage /
        # __pycache__ etc., which then COLLIDE on sequential merge-back (binary
        # conflict → wave aborts to serial). Found live in the 001 benchmark.
        _ensure_artifact_gitignore(worktree_path)

        return WorktreeInfo(
            path=worktree_path,
            branch=branch_name,
            spec_name=spec_name,
            base_branch=self.base_branch,
            is_active=True,
        )

    def get_or_create_worktree(self, spec_name: str) -> WorktreeInfo:
        """
        Get existing worktree or create a new one for a spec.

        Args:
            spec_name: The spec folder name

        Returns:
            WorktreeInfo for the worktree
        """
        existing = self.get_worktree_info(spec_name)
        if existing:
            print(f"Using existing worktree: {existing.path}")
            logger.info(
                f"Using existing worktree for spec '{spec_name}'",
                extra={
                    "worktree_path": str(existing.path),
                    "branch": existing.branch,
                },
            )
            return existing

        # Kubejobs receive the source question count for both packed and co-mounted /work.
        if os.environ.get("AIFACTORY_TASK_QUESTION_COUNT", "0") != "0":
            return self.create_worktree(
                spec_name,
                resume_start_point=f"refs/remotes/origin/aifactory/{spec_name}",
            )
        return self.create_worktree(spec_name)

    def remove_worktree(self, spec_name: str, delete_branch: bool = False) -> None:
        """
        Remove a spec's worktree.

        Args:
            spec_name: The spec folder name
            delete_branch: Whether to also delete the branch
        """
        worktree_path = self.get_worktree_path(spec_name)
        branch_name = self.get_branch_name(spec_name)

        # Same shared-.git mutations as create_worktree (remove/branch -D/prune);
        # serialize across concurrent builds on the per-base-repo lock.
        with self._base_repo_git_lock():
            if worktree_path.exists():
                result = self._run_git(
                    ["worktree", "remove", "--force", str(worktree_path)]
                )
                if result.returncode == 0:
                    print(f"Removed worktree: {worktree_path.name}")
                    logger.info(
                        f"Removed worktree for spec '{spec_name}'",
                        extra={
                            "worktree_path": str(worktree_path),
                        },
                    )
                else:
                    print(f"Warning: Could not remove worktree: {result.stderr}")
                    logger.warning(
                        "Could not remove worktree via git, falling back to rmtree",
                        extra={
                            "worktree_path": str(worktree_path),
                            "error": result.stderr,
                        },
                    )
                    shutil.rmtree(worktree_path, ignore_errors=True)

            if delete_branch:
                self._run_git(["branch", "-D", branch_name])
                print(f"Deleted branch: {branch_name}")
                logger.info(f"Deleted branch '{branch_name}'")

            self._run_git(["worktree", "prune"])

    def merge_worktree(
        self, spec_name: str, delete_after: bool = False, no_commit: bool = False
    ) -> bool:
        """
        Merge a spec's worktree branch back to base branch.

        Args:
            spec_name: The spec folder name
            delete_after: Whether to remove worktree and branch after merge
            no_commit: If True, merge changes but don't commit (stage only for review)

        Returns:
            True if merge succeeded
        """
        info = self.get_worktree_info(spec_name)
        if not info:
            print(f"No worktree found for spec: {spec_name}")
            logger.warning(
                f"Merge attempted but no worktree found for spec '{spec_name}'"
            )
            return False

        # Security pre-merge gate (#415, default-off via AIFACTORY_SELF_HEAL):
        # scan the branch diff for secrets/injection and refuse to merge a
        # high-severity finding. When on, a merge that could not be scanned is
        # refused too (#1454); when off, this is a no-op.
        from agents.self_heal_integration import (
            is_self_heal_enabled,
            security_pre_merge_gate_sync,
        )

        try:
            _diff = self._run_git(
                [
                    "diff",
                    "--no-ext-diff",
                    "--no-textconv",
                    f"{self.base_branch}...{info.branch}",
                ]
            )
            _decision = security_pre_merge_gate_sync(
                _diff.stdout or "", diff_ok=_diff.returncode == 0
            )
            if _decision is not None and _decision.blocked:
                print(
                    f"Security gate BLOCKED merge of {info.branch}: {_decision.summary}"
                )
                logger.error(
                    f"Security pre-merge gate blocked merge for spec '{spec_name}'",
                    extra={"branch": info.branch, "summary": _decision.summary},
                )
                return False
        except Exception:
            logger.exception(f"Security pre-merge gate crashed for spec '{spec_name}'")
            if is_self_heal_enabled():
                return False  # an unscanned merge is refused when the gate is on

        if no_commit:
            print(
                f"Merging {info.branch} into {self.base_branch} (staged, not committed)..."
            )
            logger.info(
                f"Starting staged merge (no-commit) for spec '{spec_name}'",
                extra={
                    "branch": info.branch,
                    "base_branch": self.base_branch,
                },
            )
        else:
            print(f"Merging {info.branch} into {self.base_branch}...")
            logger.info(
                f"Starting merge for spec '{spec_name}'",
                extra={
                    "branch": info.branch,
                    "base_branch": self.base_branch,
                },
            )

        # The body below mutates the SHARED base repo (checkout/stash/merge on
        # its working tree, index, HEAD and refs). Under admission control
        # (#672) another concurrent build could be doing `git worktree add` or
        # its own merge against the same .git at the same instant → index.lock
        # contention / ref corruption. Serialize on the per-base-repo lock.
        # delete_after (worktree/branch removal) re-enters the lock via
        # remove_worktree, so it stays OUTSIDE this block (flock is not
        # reentrant across separate fds in one process).
        with self._base_repo_git_lock():
            merged = self._do_merge_locked(spec_name, info, no_commit)

        if not merged:
            return False

        if delete_after:
            self.remove_worktree(spec_name, delete_branch=True)

        return True

    def _do_merge_locked(
        self, spec_name: str, info: WorktreeInfo, no_commit: bool
    ) -> bool:
        """Perform the base-repo mutating merge. Caller MUST hold the git lock."""
        try:
            # Not _run_git: errors="replace" would mangle a non-UTF-8 driver name.
            pins = merge_driver_pins(self.project_dir, env=_git_env())
        except RuntimeError as exc:
            print(f"Error: merge refused: {exc}")  # noqa: T201
            logger.error("Merge refused for '%s': cannot read merge drivers", spec_name)
            return False

        # Canonical spec dir in the main checkout, never the worktree copy.
        block = trailer_block(self.project_dir / ".aifactory" / "specs" / spec_name)

        # #2380: never stash or delete what is in the checkout. Refuse instead.
        try:
            refusal = self._switch_refusal(pins) or merge_refusal(
                self.project_dir, self.base_branch, info.branch, pins
            )
        except (WorktreeError, OSError) as exc:
            refusal = f"cannot read the checkout: {exc}"
        if refusal:
            # A name that is not UTF-8 must not make the message itself fail.
            refusal = refusal.encode("utf-8", "replace").decode()
            print(f"Error: merge refused: {refusal}")  # noqa: T201
            logger.error("Merge refused for '%s'", spec_name)
            return False

        def failed(step: str, result: subprocess.CompletedProcess[str]) -> bool:
            # git lists conflicts on stdout and refusals on stderr.
            output = f"{result.stdout}{result.stderr}".strip()
            print(f"Error: {step}:\n{output}")  # noqa: T201
            print(merge_retry_hint([line.strip() for line in output.splitlines()]))  # noqa: T201
            logger.error(
                f"{step} for spec '{spec_name}'",
                extra={"branch": info.branch, "error": output},
            )
            return False

        # Switch to base branch in main project
        result = self._run_git(["checkout", "--no-overwrite-ignore", self.base_branch])
        if result.returncode != 0:
            return failed("Could not checkout base branch", result)

        # Merge the spec branch. The explicit flags override merge.autostash
        # and a branch.<name>.mergeoptions that would leave it uncommitted.
        merge_args = [*pins, "merge", "--no-autostash", "--no-ff", info.branch]
        if no_commit:
            # --no-commit stages the merge but doesn't create the commit
            merge_args.append("--no-commit")
        else:
            merge_args.extend(["--commit", "-m", f"aifactory: Merge {info.branch}"])
            if block:
                merge_args.extend(["-m", block])

        result = self._run_git(merge_args)

        if result.returncode != 0:
            # Only our own merge: none was pending before (merge_refusal).
            if (
                self._run_git(["rev-parse", "-q", "--verify", "MERGE_HEAD"]).returncode
                == 0
            ):
                self._run_git(["merge", "--abort"])
            return failed("Merge failed", result)

        if no_commit:
            # Unstage any files that are gitignored in the main branch
            # These get staged during merge because they exist in the worktree branch
            # Only what a pending merge staged: without one, it is the user's.
            if (
                self._run_git(["rev-parse", "-q", "--verify", "MERGE_HEAD"]).returncode
                == 0
            ):
                self._unstage_gitignored_files()
            print(
                f"Changes from {info.branch} are now staged in your working directory."
            )
            print("Review the changes, then commit when ready:")
            print("  git commit -m 'your commit message'")
            logger.info(
                f"Staged merge completed for spec '{spec_name}' (no-commit mode)",
                extra={
                    "branch": info.branch,
                    "base_branch": self.base_branch,
                },
            )
        else:
            print(f"Successfully merged {info.branch}")
            logger.info(
                f"Successfully merged spec '{spec_name}'",
                extra={
                    "branch": info.branch,
                    "base_branch": self.base_branch,
                },
            )

        return True

    def commit_in_worktree(
        self, spec_name: str, message: str, spec_dir: Path | None = None
    ) -> bool:
        """Commit all changes in a spec's worktree."""
        worktree_path = self.get_worktree_path(spec_name)
        if not worktree_path.exists():
            return False

        try:
            pins = merge_driver_pins(worktree_path, env=_git_env())
        except RuntimeError as exc:
            logger.error("Commit refused for '%s': %s", spec_name, exc)
            return False

        # The allowlist is agent-writable; never commit it into the task branch (#1944).
        add = self._run_git(
            [*pins, "add", ".", ":!.aifactory", ":!.aifactory-allowlist"],
            cwd=worktree_path,
        )
        result = self._run_git(
            [*pins, "commit", *commit_message_args(message, spec_dir)],
            cwd=worktree_path,
        )

        if result.returncode == 0:
            return True
        # An empty commit is a no-op, not a failure. git writes these to STDOUT
        # (not stderr) with a non-zero rc, and phrases it several ways — match all
        # of them across BOTH streams (#994: the old check only looked for
        # "nothing to commit" and only printed stderr, so a "no changes added to
        # commit" on stdout surfaced as a useless empty "Commit failed:").
        combined = (result.stdout or "") + (result.stderr or "")
        if any(
            m in combined
            for m in (
                "nothing to commit",
                "no changes added to commit",
                "working tree clean",
            )
        ):
            return True

        # Real failure: surface EVERYTHING (rc + stdout + stderr, plus the git-add
        # result), because git commit errors frequently land on stdout and an empty
        # stderr previously left the build churning with no diagnosable cause (#994).
        detail = (
            f"rc={result.returncode} "
            f"stderr={(result.stderr or '').strip()!r} "
            f"stdout={(result.stdout or '').strip()!r}"
        )
        if add.returncode != 0:
            detail += (
                f" | git-add rc={add.returncode} stderr={(add.stderr or '').strip()!r}"
            )
        print(f"Commit failed: {detail}")
        logger.error(
            f"Commit failed in worktree for spec '{spec_name}'",
            extra={
                "worktree_path": str(worktree_path),
                "error": detail,
                # NB: key must NOT be "message" — that's a reserved LogRecord
                # attribute and logging raises "Attempt to overwrite 'message'
                # in LogRecord", which previously propagated out of a parallel
                # subtask and aborted the whole wave to serial (#376 regression).
                "commit_message": message,
            },
        )
        return False

    def commit_all_in_worktree(
        self, spec_name: str, message: str, spec_dir: Path | None = None
    ) -> bool:
        """Like ``commit_in_worktree``, but True only when nothing is left over.

        That one also accepts "no changes added", which a failed ``git add`` gives.
        """
        if not self.commit_in_worktree(spec_name, message, spec_dir=spec_dir):
            return False
        worktree_path = self.get_worktree_path(spec_name)
        try:
            pins = merge_driver_pins(worktree_path, env=_git_env())
        except RuntimeError as exc:
            logger.error("Status refused for '%s': %s", spec_name, exc)
            return False
        left = self._run_git(
            [*pins, "status", "--porcelain", "--", ".", ":!.aifactory*"],
            cwd=worktree_path,
        )
        return left.returncode == 0 and not left.stdout.strip()

    # ==================== Listing & Discovery ====================

    def list_all_worktrees(self) -> list[WorktreeInfo]:
        """List all spec worktrees."""
        worktrees = []

        if self.worktrees_dir.exists():
            for item in self.worktrees_dir.iterdir():
                if item.is_dir():
                    info = self.get_worktree_info(item.name)
                    if info:
                        worktrees.append(info)

        return worktrees

    def list_all_spec_branches(self) -> list[str]:
        """List all aifactory branches (even if worktree removed)."""
        result = self._run_git(["branch", "--list", "aifactory/*"])
        if result.returncode != 0:
            return []

        branches = []
        for line in result.stdout.strip().split("\n"):
            branch = line.strip().lstrip("* ")
            if branch:
                branches.append(branch)

        return branches

    def discover_pushed_ref(self, spec_name: str) -> str | None:
        """The remote-tracking ref holding *spec_name*'s work, or None (#1089).

        Under ``AIFACTORY_BUILD_BACKEND=kubejob`` the build runs in a separate
        pod and the work escapes only by ``git push``; this manager's worktree
        is deliberately left on the BASE branch (see
        ``build_backend._populate_self_contained_worktree``). Anything asking
        "what did this task change" must therefore read the pushed ref in the
        project repo, not the worktree's HEAD.

        This class owns the branch convention (``get_branch_name``), so the
        lookup is exact rather than a pattern match. The canonical control-plane
        resolver is ``server/services/task_branch.resolve_work_ref``; if the two
        ever disagree, that one is right.
        """
        ref = f"origin/{self.get_branch_name(spec_name)}"
        result = self._run_git(["rev-parse", "--verify", "--quiet", ref])
        return ref if result.returncode == 0 else None

    def get_changed_files(self, spec_name: str) -> list[tuple[str, str]]:
        """Get changed files for a spec, from the pushed ref when there is one."""
        worktree_path = self.get_worktree_path(spec_name)
        if not worktree_path.exists():
            return []

        # #1089: `{base}...HEAD` in the worktree is base-against-base whenever the
        # build pushed from somewhere else, and this feeds `--review`, `--merge`
        # and `--discard`, all of which then print "No changes were made." The
        # pushed ref read in the project repo is the same range against the real
        # work. With nothing pushed (subprocess builds, in-Job) the worktree HEAD
        # IS the task branch and the read below is unchanged.
        work_ref = self.discover_pushed_ref(spec_name)
        head = work_ref or "HEAD"
        git_cwd = self.project_dir if work_ref else worktree_path
        result = self._run_git(
            [
                "diff",
                "--no-ext-diff",
                "--no-textconv",
                "--name-status",
                f"{self.base_branch}...{head}",
            ],
            cwd=git_cwd,
        )

        files = []
        for line in result.stdout.strip().split("\n"):
            if not line:
                continue
            parts = line.split("\t", 1)
            if len(parts) == 2:
                files.append((parts[0], parts[1]))

        return files

    def get_change_summary(self, spec_name: str) -> dict:
        """Get a summary of changes in a worktree."""
        files = self.get_changed_files(spec_name)

        new_files = sum(1 for status, _ in files if status == "A")
        modified_files = sum(1 for status, _ in files if status == "M")
        deleted_files = sum(1 for status, _ in files if status == "D")

        return {
            "new_files": new_files,
            "modified_files": modified_files,
            "deleted_files": deleted_files,
        }

    def cleanup_all(self) -> None:
        """Remove all worktrees and their branches."""
        for worktree in self.list_all_worktrees():
            self.remove_worktree(worktree.spec_name, delete_branch=True)

    def cleanup_stale_worktrees(self) -> None:
        """Remove worktrees that aren't registered with git."""
        if not self.worktrees_dir.exists():
            return

        # Get list of registered worktrees
        result = self._run_git(["worktree", "list", "--porcelain"])
        registered_paths = set()
        for line in result.stdout.split("\n"):
            if line.startswith("worktree "):
                registered_paths.add(Path(line.split(" ", 1)[1]))

        # Remove unregistered directories
        for item in self.worktrees_dir.iterdir():
            if item.is_dir() and item not in registered_paths:
                print(f"Removing stale worktree directory: {item.name}")
                shutil.rmtree(item, ignore_errors=True)

        self._run_git(["worktree", "prune"])

    def get_test_commands(self, spec_name: str) -> list[str]:
        """Detect likely test/run commands for the project."""
        worktree_path = self.get_worktree_path(spec_name)
        commands = []

        if (worktree_path / "package.json").exists():
            commands.append("npm install && npm run dev")
            commands.append("npm test")

        if (worktree_path / "requirements.txt").exists():
            commands.append("pip install -r requirements.txt")

        if (worktree_path / "Cargo.toml").exists():
            commands.append("cargo run")
            commands.append("cargo test")

        if (worktree_path / "go.mod").exists():
            commands.append("go run .")
            commands.append("go test ./...")

        if not commands:
            commands.append("# Check the project's README for run instructions")

        return commands

    def has_uncommitted_changes(self, spec_name: str | None = None) -> bool:
        """Check if there are uncommitted changes."""
        cwd = None
        if spec_name:
            worktree_path = self.get_worktree_path(spec_name)
            if worktree_path.exists():
                cwd = worktree_path
        try:
            pins = merge_driver_pins(cwd or self.project_dir, env=_git_env())
        except RuntimeError as exc:
            logger.warning("Cannot check uncommitted changes: %s", exc)
            return True
        result = self._run_git([*pins, "status", "--porcelain"], cwd=cwd)
        return result.returncode != 0 or bool(result.stdout.strip())
