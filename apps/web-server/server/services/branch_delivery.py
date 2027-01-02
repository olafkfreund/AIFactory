"""Deliver the branch of a build Job that could not push it itself (#2666).

A Job gets one GitHub token, which expires after at most an hour. When its push
fails, the Job keeps a git bundle of the branch in the object store and reports
that. The server then pushes it with the token a new Job would get.

``build_delivery.json`` in the spec dir records one run:

- ``building``: the Job runs, or died before it ended well;
- ``settling``: the Job ended, its push is not known or not delivered yet.
  A new start is refused, and the reconcile loop tries again;
- ``delivered`` / ``failed``: the end; ``paused``: the Job stopped for a person.

Origin decides: a run is only ``delivered`` when the task branch there holds its
commit, whatever the Job reported or did not report.

``finished`` is set when the completion has run and the task's status is
written. Until then a new start is refused, and the loop runs the completion
again. No file: a task from before this, or not a packed Job.

The bundle is untrusted. Its branch name is never used, only compared; nothing
is checked out; the push is never forced and never goes to a base branch.
"""

from __future__ import annotations

import contextlib
import fcntl
import io
import json
import logging
import os
import re
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, NamedTuple

from core import artifact_store, workspace_fetch
from core.file_utils import write_json_atomic
from core.git_credentials import authed_push_url, use_github_token
from core.git_retry import retry_network
from factory_common.logsafe import sanitize_log
from factory_common.secrets import redact

from server.utils.subprocess_env import child_env, runner_github_env

from .task_branch import recorded_branch

_log = logging.getLogger(__name__)

RECORD = "build_delivery.json"
MARKER = "build_push_failed.json"  # the merger reads it too
# Seconds before the next tries. Each stays under the 600 seconds after which
# ``reap_abandoned_tasks`` calls an in_progress task dead.
WAITS = (60, 120, 240, 300)
STILL_DELIVERING = (
    "The last build's branch is still being delivered to GitHub. Try again in a "
    "few minutes."
)
_ONE_AT_A_TIME = threading.Lock()  # the memory of one delivery, not of many
_MEMORY_KIB = 1 << 20  # 1 GiB for each git child
_FILE_BLOCKS = 200 * 2048  # 200 MiB in the 512-byte blocks of ``ulimit -f``
_HEADER_BYTES = 64 << 10  # of a bundle: one branch and the commits it builds on
_SHA = re.compile(r"[0-9a-f]{40}")

_SENTENCES = {
    "expired": "The build finished, but GitHub did not accept its token.",
    "network": "The build finished, but the connection to GitHub failed.",
    "refused": "The build finished, but GitHub refused the push of its branch.",
    "rejected": "The build could not push, and the server did not deliver its branch.",
    "unknown": (
        "The build's report of its push could not be read from the object store. "
        "The branch may already be on GitHub."
    ),
    "missing": (
        "The build reported that it pushed its branch, but the branch on GitHub "
        "does not have that commit."
    ),
}
_NOT_KEPT = {
    "size": " No copy was kept: the work is larger than 100 MiB.",
    "lfs": " No copy was kept: the work has changed Git LFS files.",
}


class Settled(NamedTuple):
    state: str  # none | pending | delivered | failed
    reason: str = ""


class DeliveryRefusedError(Exception):
    """Trying again cannot help; the text says why."""


class _LaterError(Exception):
    """This try failed for now: ``kind`` is a key of ``_SENTENCES``."""

    def __init__(self, kind: str, detail: str = "") -> None:
        super().__init__(detail)
        self.kind = kind


# ── the record ──────────────────────────────────────────────────────────────


def _run_id(spec_dir: Path) -> str:
    try:
        return (spec_dir / ".qa_evidence_run").read_text().strip()
    except OSError:
        return ""


def read(spec_dir: Path) -> dict[str, Any] | None:
    """The record, or None when there is none. A damaged one reads as unsettled."""
    try:
        rec = json.loads((spec_dir / RECORD).read_text("utf-8"))
        if isinstance(rec, dict) and isinstance(rec.get("state"), str):
            return rec
    except FileNotFoundError:
        return None
    except (OSError, ValueError, RecursionError):
        pass  # damaged: logged and treated as unsettled below
    _log.error("unreadable %s in %s", RECORD, sanitize_log(spec_dir.name))
    return {"state": "settling", "run_id": _run_id(spec_dir)}


def begin(
    spec_dir: Path,
    run_id: str | None,
    start_sha: str = "",
    tip: str | None = None,
) -> Callable[[], None]:
    """Record a new run; the returned call puts the previous one back.

    Without a ``run_id`` the run pushes nothing (planning only): no record.
    ``tip`` is ``origin_tip`` before the Job exists.
    """
    previous = {
        path: path.read_bytes() if path.is_file() else None
        for path in (spec_dir / RECORD, spec_dir / MARKER)
    }

    def undo() -> None:
        for path, data in previous.items():
            if data is None:
                path.unlink(missing_ok=True)
            else:
                path.write_bytes(data)

    if run_id:
        write_json_atomic(
            spec_dir / RECORD,
            {
                "state": "building",
                "run_id": run_id,
                "start_sha": start_sha,
                "origin_tip": tip,
            },
        )
    else:
        (spec_dir / RECORD).unlink(missing_ok=True)
    (spec_dir / MARKER).unlink(missing_ok=True)
    return undo


def _update(spec_dir: Path, run_id: str, **fields: Any) -> None:
    """Change the record of ``run_id``; a newer run's record is left alone."""
    rec = read(spec_dir)
    if rec is not None and rec.get("run_id") == run_id:
        write_json_atomic(spec_dir / RECORD, {**rec, **fields})


def mark_settling(spec_dir: Path, run_id: str = "") -> bool:
    """Before the job row becomes ``done``, so a restart cannot lose the end.

    ``run_id`` is the one in the Job that ended. False when that Job is not the
    recorded run, or a start is being prepared: the row is not that Job's.
    """
    if read(spec_dir) is None:
        return True
    with claim(spec_dir) as mine:
        rec = read(spec_dir) if mine else {}
        if rec is None:
            return True
        if not mine or (run_id and rec.get("run_id") != run_id):
            _log.warning("%s: this Job's end waits", sanitize_log(spec_dir.name))
            return False
        if rec["state"] == "building":
            _update(spec_dir, rec["run_id"], state="settling", finished=False)
        return True


def postpone(spec_dir: Path, run_id: str) -> bool:
    """Set the next try; False when that was the last one."""
    tries = int((read(spec_dir) or {}).get("tries") or 0)
    wait = WAITS[min(tries, len(WAITS) - 1)]
    _update(spec_dir, run_id, tries=tries + 1, next=time.time() + wait)
    return tries < len(WAITS)


def settling(spec_dir: Path) -> bool:
    rec = read(spec_dir)
    return rec is not None and rec["state"] == "settling"


def is_finished(spec_dir: Path) -> bool:
    return bool((read(spec_dir) or {}).get("finished"))


def unfinished(spec_dir: Path) -> bool:
    """The Job ended and its completion has not run to the end."""
    rec = read(spec_dir)
    return rec is not None and rec["state"] != "building" and not is_finished(spec_dir)


def due(spec_dir: Path) -> bool:
    rec = read(spec_dir)
    return unfinished(spec_dir) and float((rec or {}).get("next") or 0) <= time.time()


def current_run(spec_dir: Path) -> str:
    return str((read(spec_dir) or {}).get("run_id") or "")


@contextlib.contextmanager
def claim(spec_dir: Path) -> Iterator[bool]:
    """True for the one that may start, finish or deliver this task now.

    A file lock: several servers share the volume, and a dead one's lock is free.
    Without a working lock nobody may.
    """
    if not spec_dir.is_dir():  # no folder: no run to protect
        yield True
        return
    try:
        lock = os.open(
            spec_dir / ".build_delivery.lock",
            os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC,
            0o600,
        )
    except OSError:
        _log.exception("no file lock for %s", sanitize_log(spec_dir.name))
        yield False
        return
    try:
        mine = False
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            mine = True
        except BlockingIOError:
            pass  # another server or request has it
        except OSError:
            _log.exception("no file lock for %s", sanitize_log(spec_dir.name))
        yield mine
    finally:
        os.close(lock)


def finish(spec_dir: Path, run_id: str) -> None:
    """The completion of ``run_id`` has run, and the task shows its end."""
    if not settling(spec_dir):
        _update(spec_dir, run_id, finished=True)


# ── settling a run ──────────────────────────────────────────────────────────


def _clean(text: str) -> str:
    """Git's first telling line, without secrets or control characters."""
    for raw in str(redact(text)).splitlines():
        line = re.sub(r"[\x00-\x1f\x7f-\x9f]", " ", raw).strip()
        if line.removeprefix("remote:").strip() and not line.startswith("To "):
            return line[:300]
    return ""


def _describe(kind: str, *, kept: bool, not_kept: str = "", detail: str = "") -> str:
    text = _SENTENCES.get(kind, _SENTENCES["rejected"])
    if kept:
        text += " A copy of the work is kept: Create pull request delivers it."
    elif kind != "unknown":
        text += _NOT_KEPT.get(not_kept, " No copy of the work was kept.")
    line = _clean(detail)
    return f"{text} Message: {line}" if line else text


def _bundle_exists(spec_id: str, run_id: str) -> bool:
    """Raises when the store cannot tell."""
    try:
        artifact_store.ArtifactStore().get_bytes(
            workspace_fetch.bundle_key(spec_id, run_id), max_bytes=0
        )
    except ValueError as exc:  # longer than 0 bytes: it is there
        return "max_bytes" in str(exc)
    except Exception as exc:
        if workspace_fetch._is_missing(exc):
            return False
        raise _LaterError("unknown") from exc
    return False


def _report(spec_id: str, rec: dict[str, Any]) -> dict[str, Any]:
    """The Job's report; empty when it wrote none. Raises when the store cannot tell."""
    try:
        report: dict[str, Any] = workspace_fetch.fetch_push_report(
            spec_id, rec["run_id"]
        )
        return report
    except Exception as exc:
        if workspace_fetch._is_missing(exc):
            return {}
        raise _LaterError("unknown") from exc


def _delivered(spec_dir: Path, run_id: str, sha: str, **fields: Any) -> None:
    (spec_dir / MARKER).unlink(missing_ok=True)
    _update(spec_dir, run_id, state="delivered", sha=sha, tries=0, next=0, **fields)


def _failed(spec_dir: Path, run_id: str, reason: str, *, branch: str | None) -> Settled:
    write_json_atomic(
        spec_dir / MARKER,
        {"branch": branch or "", "reason": reason, "at": str(int(time.time()))},
    )
    _update(spec_dir, run_id, state="failed", reason=reason, next=0)
    return Settled("failed", reason)


def settle(
    project_path: Path, spec_dir: Path, spec_id: str, *, last_try: bool = False
) -> Settled:
    """Find out how the run's push ended, and deliver the branch when it can be.

    Blocking: async callers use a thread. ``none`` means nothing is recorded
    here, or the Job did not end well: today's path applies.
    """
    rec = read(spec_dir)
    state = rec["state"] if rec else "none"
    if rec is None or state != "settling":
        known = state if state in ("delivered", "failed") else "none"
        return Settled(known, str((rec or {}).get("reason") or ""))
    run_id = str(rec.get("run_id") or "")
    branch = recorded_branch(project_path, spec_id)
    report: dict[str, Any] = {}
    try:
        with contextlib.suppress(_LaterError):  # unreadable: origin may still tell
            report = _report(spec_id, rec)
        if "pushed" in report or not report:
            sha = _landed(project_path, spec_dir, spec_id, rec, report.get("pushed"))
        elif not report.get("kept") or report.get("kind") not in (
            "expired",
            "network",
        ):
            reason = _describe(
                str(report.get("kind") or "refused"),
                kept=bool(report.get("kept")),
                not_kept=str(report.get("not_kept") or ""),
                detail=report["reason"],
            )
            return _failed(spec_dir, run_id, reason, branch=branch)
        else:
            sha = deliver(project_path, spec_dir, spec_id, rec, report)
    except DeliveryRefusedError as exc:
        reason = _describe("rejected", kept=bool(report.get("kept")), detail=str(exc))
        return _failed(spec_dir, run_id, reason, branch=branch)
    except Exception as exc:  # noqa: BLE001 - an unexpected error is no success
        if not isinstance(exc, _LaterError):
            _log.exception("delivery of %s", sanitize_log(spec_id))
            exc = _LaterError("rejected")
        if not last_try and postpone(spec_dir, run_id):
            return Settled("pending")
        kept = bool(report.get("kept"))
        with contextlib.suppress(_LaterError):
            kept = kept or _bundle_exists(spec_id, run_id)
        reason = _describe(exc.kind, kept=kept, detail=str(exc))
        return _failed(spec_dir, run_id, reason, branch=branch)
    _delivered(spec_dir, run_id, sha)
    return Settled("delivered")


def from_marker(spec_dir: Path) -> Settled:
    """A Job's own marker, for a run that has no record here."""
    marker = json.loads((spec_dir / MARKER).read_text())
    detail = str(marker.get("reason") or "")
    kind = workspace_fetch.push_failure_kind(detail)
    return Settled("failed", _describe(kind, kept=False, detail=detail))


def settle_pause(project_path: Path, spec_dir: Path, spec_id: str, reason: str) -> None:
    """A Job stopped for a person: one try now, the rest before the resume.

    Only a question leaves a checkpoint; other pauses stop before any push. The
    need for it is recorded first. The caller calls ``finish`` after the pause is.
    """
    rec = read(spec_dir)
    if rec is None or rec["state"] != "settling":
        return
    run_id = str(rec.get("run_id") or "")
    if reason != "needs_input":
        _update(spec_dir, run_id, state="paused")
        return
    _update(spec_dir, run_id, checkpoint=True)
    settle(project_path, spec_dir, spec_id, last_try=True)


def require_checkpoint(project_path: Path, spec_dir: Path, spec_id: str) -> str:
    """Before a resume: the paused run's commit, delivered. Else the reason."""
    rec = read(spec_dir)
    if rec is None or not rec.get("checkpoint"):
        return ""
    if rec["state"] != "delivered":
        problem = _deliver_kept(project_path, spec_dir, spec_id, finished=True)
        if problem:
            raise DeliveryRefusedError(problem)
        rec = read(spec_dir) or {}
    if rec.get("state") != "delivered":
        raise DeliveryRefusedError(_SENTENCES["unknown"])
    return str(rec.get("sha") or "")


def deliver_kept(
    project_path: Path,
    spec_dir: Path,
    spec_id: str,
    check: Callable[[str], str | None] | None = None,
) -> str | None:
    """``_deliver_kept`` for a request: not while the task starts or ends."""
    rec = read(spec_dir)
    if rec is None or rec["state"] not in ("failed", "settling"):
        return None
    with claim(spec_dir) as mine:
        if not mine:
            return STILL_DELIVERING
        return _deliver_kept(project_path, spec_dir, spec_id, check)


def _deliver_kept(
    project_path: Path,
    spec_dir: Path,
    spec_id: str,
    check: Callable[[str], str | None] | None = None,
    *,
    finished: bool = False,
) -> str | None:
    """Deliver a failed run's kept branch, whatever the Job's push failed on.

    None when there is nothing (left) to do, else why not. ``check`` sees the
    imported commit before the push. The loop then runs the completion, unless
    ``finished``.
    """
    rec = read(spec_dir)
    if rec is None or rec["state"] not in ("failed", "settling"):
        return None
    if rec["state"] == "settling":
        return STILL_DELIVERING
    run_id = str(rec.get("run_id") or "")
    try:
        report = _report(spec_id, rec)
        if "pushed" in report:
            sha = _landed(project_path, spec_dir, spec_id, rec, report["pushed"])
        elif report.get("kept") or _bundle_exists(spec_id, run_id):
            sha = deliver(project_path, spec_dir, spec_id, rec, report, check)
        elif report:
            return str(rec.get("reason") or "")
        else:
            try:
                sha = _landed(project_path, spec_dir, spec_id, rec, None)
            except _LaterError:
                if finished:  # a resume needs the commit
                    raise
                return None  # the branch may be there, the caller looks for it
    except (_LaterError, DeliveryRefusedError) as exc:
        return _clean(str(exc)) or _SENTENCES[getattr(exc, "kind", "rejected")]
    _delivered(spec_dir, run_id, sha, finished=finished)
    return None


# ── the delivery itself ─────────────────────────────────────────────────────


def _git(
    repo: Path,
    *args: str,
    env: dict[str, str] | None = None,
    stdin: Any = None,
    limit: bool = True,
    timeout: int = 300,
) -> subprocess.CompletedProcess[str]:
    """Git with a time limit and, on untrusted objects, one on memory and files.

    The limits come from a shell: ``preexec_fn`` is not safe in a server with
    threads, and the image may not have ``prlimit``.
    """
    try:
        return subprocess.run(  # noqa: S603 - fixed script, arguments apart
            [  # noqa: S607
                "sh",
                "-c",
                'ulimit -v "$1" && ulimit -f "$2" && shift 2 && exec git "$@"',
                "sh",
                str(_MEMORY_KIB) if limit else "unlimited",
                str(_FILE_BLOCKS) if limit else "unlimited",
                "-C",
                str(repo),
                "-c",
                "core.bigFileThreshold=16m",
                *args,
            ],
            env=child_env() if env is None else env,
            stdin=stdin if stdin is not None else subprocess.DEVNULL,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise _LaterError("network", f"git {args[0]} timed out") from exc


def _remote(
    repo: Path, *args: str, env: dict[str, str]
) -> subprocess.CompletedProcess[str]:
    """A git call to origin; raises what its failure means."""
    limit = args[0] == "push"  # only that one reads the bundle's objects
    res: subprocess.CompletedProcess[str] = retry_network(
        lambda: _git(repo, *args, env=env, limit=limit)
    )
    if res.returncode:
        text = f"{res.stdout}\n{res.stderr}".strip()
        if "non-fast-forward" in text or "fetch first" in text:
            raise DeliveryRefusedError(
                "origin's branch has commits that this work does not contain"
            )
        kind = workspace_fetch.push_failure_kind(text)
        if kind == "refused":
            raise DeliveryRefusedError(text)
        raise _LaterError(kind, text)
    return res


def _project_git(project_path: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603 - fixed argv, no shell
        ["git", "-C", str(project_path), *args],  # noqa: S607
        env=child_env(),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    ).stdout.strip()


def _new_repo(project_path: Path, tmp: str) -> Path:
    """An empty bare repository that borrows the project's objects, read-only."""
    repo = Path(tmp) / "repo.git"
    _git(Path(tmp), "init", "-q", "--bare", "--template=", str(repo))
    objects = _project_git(
        project_path, "rev-parse", "--path-format=absolute", "--git-path", "objects"
    )
    shallow = _project_git(project_path, "rev-parse", "--is-shallow-repository")
    if objects and shallow == "false":
        (repo / "objects" / "info").mkdir(parents=True, exist_ok=True)
        (repo / "objects" / "info" / "alternates").write_text(objects + "\n")
    return repo


def _bundle_tip(data: io.BytesIO, branch: str) -> str:
    """Read the bundle's text header; its one commit, when it is for ``branch``."""
    if data.readline(64) != b"# v2 git bundle\n":
        raise DeliveryRefusedError("the kept copy is damaged")
    tips: list[str] = []
    while (line := data.readline(4096)) != b"\n":
        if not line.endswith(b"\n") or data.tell() > _HEADER_BYTES:
            raise DeliveryRefusedError("the kept copy is damaged")
        if tips and not line.startswith(b"-"):
            raise DeliveryRefusedError("the kept copy has more than one branch")
        if not line.startswith(b"-"):  # "-": a commit it builds on
            tips.append(line.decode("utf-8", "replace").rstrip("\n"))
    sha, _, ref = (tips[0] if len(tips) == 1 else "").partition(" ")
    if ref != f"refs/heads/{branch}" or not _SHA.fullmatch(sha):
        raise DeliveryRefusedError("the kept copy is for another branch")
    return sha


def _import(repo: Path, bundle: bytes, branch: str) -> str:
    """Put the bundle's objects, checked, into ``repo``; its commit."""
    data = io.BytesIO(bundle)
    sha = _bundle_tip(data, branch)
    pack = repo.parent / "pack"
    pack.write_bytes(data.read())
    with pack.open("rb") as stream:
        res = _git(
            repo,
            "index-pack",
            "--stdin",
            "--fix-thin",
            "--strict",
            f"--max-input-size={workspace_fetch.BUNDLE_MAX_BYTES}",
            stdin=stream,
        )
    if res.returncode or _git(repo, "cat-file", "-e", f"{sha}^{{commit}}").returncode:
        raise DeliveryRefusedError(f"the kept copy is damaged: {_clean(res.stderr)}")
    return sha


def _task_branch(project_path: Path, spec_dir: Path, spec_id: str) -> tuple[str, str]:
    """``(branch, base)`` from the server's own records, never from the Job."""
    from trusted_plan import _safe_branch  # noqa: PLC0415 - backend path

    branch = recorded_branch(project_path, spec_id)
    try:
        meta = json.loads((spec_dir / "task_metadata.json").read_text())
    except (OSError, ValueError):
        meta = {}
    base = meta.get("base_branch") or meta.get("baseBranch") if meta else None
    base = base if _safe_branch(base) else ""
    if not _safe_branch(branch) or branch == base:
        raise DeliveryRefusedError("the recorded branch is not a task branch")
    return str(branch), str(base or "")


def _runner_token(project_path: Path) -> str:
    """The token a new Job would get, never the server's stronger one."""
    try:
        env = runner_github_env(project_path)
    except Exception as exc:  # GitHub did not mint one now
        raise _LaterError("network", "no GitHub token could be made") from exc
    return env.get("GITHUB_TOKEN") or env.get("GH_TOKEN") or ""


@contextlib.contextmanager
def _origin(project_path: Path) -> Iterator[tuple[Path, str, dict[str, str]]]:
    """An empty repository, origin's address and the environment to reach it."""
    url = _project_git(project_path, "remote", "get-url", "origin")
    if not url:
        raise DeliveryRefusedError("the project has no origin")
    token = _runner_token(project_path)
    with (
        tempfile.TemporaryDirectory(prefix="aif-deliver-") as tmp,
        use_github_token(lambda: token),
        authed_push_url(url) as (origin, env),
    ):
        yield _new_repo(project_path, tmp), origin, env


def _contains(repo: Path, tip: str, sha: str) -> bool:
    return not _git(repo, "merge-base", "--is-ancestor", sha, tip).returncode


def origin_tip(project_path: Path, spec_dir: Path, spec_id: str) -> str | None:
    """Origin's task branch now: its commit, "" without one, None when not known."""
    try:
        branch, _ = _task_branch(project_path, spec_dir, spec_id)
        ref = f"refs/heads/{branch}"
        with _origin(project_path) as (repo, origin, env):
            res = _git(repo, "ls-remote", origin, ref, env=env, limit=False, timeout=30)
    except Exception:  # noqa: BLE001 - a start does not depend on it
        res = None
    if res is None or res.returncode:
        _log.warning("origin's branch of %s is not known", sanitize_log(spec_id))
        return None
    return res.stdout[:40]


def _landed(
    project_path: Path,
    spec_dir: Path,
    spec_id: str,
    rec: dict[str, Any],
    pushed: object,
) -> str:
    """This run's commit on origin's task branch; ``_LaterError`` when not there.

    ``pushed`` is what the Job reported. Without a report (an older image) the
    branch must have moved since the dispatch and contain the start commit.
    """
    branch, _ = _task_branch(project_path, spec_dir, spec_id)
    ref = f"refs/heads/{branch}"
    want = pushed if isinstance(pushed, str) and _SHA.fullmatch(pushed) else ""
    start = str(rec.get("start_sha") or "")
    with _origin(project_path) as (repo, origin, env):
        try:
            tip = _remote(repo, "ls-remote", origin, ref, env=env).stdout[:40]
            if want and tip == want:
                return want
            if tip:
                _remote(repo, "fetch", "-q", "--no-tags", origin, ref, env=env)
        except DeliveryRefusedError as exc:  # a push may be refused, not a look
            raise _LaterError("unknown", str(exc)) from exc
        if want and tip and _contains(repo, tip, want):
            return want
        before = rec.get("origin_tip")
        moved = bool(tip) and before is not None and tip != before
        if pushed is None and moved and start and _contains(repo, tip, start):
            return tip
    if pushed is not None:
        raise _LaterError("missing")
    unsure = "the branch before this build is not known" if before is None else ""
    raise _LaterError("unknown", unsure)


def deliver(  # noqa: PLR0913 - one run's facts
    project_path: Path,
    spec_dir: Path,
    spec_id: str,
    rec: dict[str, Any],
    report: dict[str, Any],
    check: Callable[[str], str | None] | None = None,
) -> str:
    """Push the kept branch to origin; its commit. Raises why it cannot."""
    store = artifact_store.ArtifactStore()
    branch, base = _task_branch(project_path, spec_dir, spec_id)
    with _ONE_AT_A_TIME, _origin(project_path) as (repo, origin, env):
        try:
            bundle = store.get_bytes(
                workspace_fetch.bundle_key(spec_id, str(rec.get("run_id") or "")),
                max_bytes=workspace_fetch.BUNDLE_MAX_BYTES,
            )
        except ValueError as exc:
            raise DeliveryRefusedError("the kept copy is too large") from exc
        except Exception as exc:
            raise _LaterError("unknown", "the kept copy could not be read") from exc
        ref = f"refs/heads/{branch}"
        heads = _remote(repo, "ls-remote", "--symref", origin, "HEAD", ref, env=env)
        if f"ref: {ref}\tHEAD" in heads.stdout:
            raise DeliveryRefusedError("the recorded branch is not a task branch")
        there = f"\t{ref}\n" in heads.stdout
        fetch = [f"+{ref}:refs/remote/task"] if there else []
        fetch += [f"+refs/heads/{base}:refs/remote/base"] if base else []
        fetch = fetch or ["+HEAD:refs/remote/base"]
        _remote(repo, "fetch", "-q", "--no-tags", origin, *fetch, env=env)
        sha = _import(repo, bundle, branch)
        if report.get("sha") not in (None, "", sha):
            raise DeliveryRefusedError("the kept copy is not the reported commit")
        start = str(rec.get("start_sha") or "")
        if not _SHA.fullmatch(start) or not _contains(repo, sha, start):
            raise DeliveryRefusedError(
                "the work does not continue from the commit the build started at"
            )
        if check and (problem := check(sha)):
            raise DeliveryRefusedError(problem)
        # Already there, also below newer commits: an earlier try that got through.
        if not there or not _contains(repo, "refs/remote/task", sha):
            failed: Exception | None = None
            try:
                _remote(repo, "push", "-q", origin, f"{sha}:{ref}", env=env)
            except (DeliveryRefusedError, _LaterError) as exc:
                failed = exc  # another server may have pushed the same commit
            after = _git(repo, "ls-remote", origin, ref, env=env)
            if not after.stdout.startswith(sha):
                raise failed or _LaterError(
                    "network", "the pushed branch was not read back"
                )
        try:
            store.put_bytes(
                workspace_fetch._build_sha_key(spec_id),
                sha.encode(),
                "text/plain",
                role="build",
            )
        except Exception as exc:
            raise _LaterError("unknown", "the commit could not be recorded") from exc
    _log.info("delivered the kept branch of %s at %s", sanitize_log(spec_id), sha[:12])
    return sha
