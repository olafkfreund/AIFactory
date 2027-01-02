"""RFC-0017 Stage E (#190) consumer — materialize ``/work`` from object storage.

The build_backend producer (``apps/web-server``) packs the populated build
worktree to object storage and sets the Job's ``WORKSPACE_URI`` env when
``AIFACTORY_PACK_WORKSPACE`` is on. On the Job side, run.py must reconstitute
``/work`` from that archive BEFORE it resolves the spec and builds — replacing the
single-node RWO co-mount that pins a Job to one node (the multi-node scale-out
path, ``apis/concurrency-conventions.md`` §2.3).

Inert by default: ``WORKSPACE_URI`` is only set on a packed-workspace Job, so on
the co-mount path (and every non-Job invocation) ``maybe_unpack_workspace`` is a
no-op and today's behaviour is unchanged.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import itertools
import json
import logging
import os
import re
import signal
import stat
import subprocess
import sys
import tempfile
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agents.questions import (
    RUN_ID_RE,
    RUN_QUESTION_LIMIT,
    list_questions,
    validate_question,
)
from core import artifact_store, process_hardening
from core.child_env import child_env, lfs_upload
from core.git_credentials import authed_push_url
from core.git_retry import is_network_error, retry_network

_log = logging.getLogger(__name__)

_USAGE_MAX_BYTES = 1 << 20
_QA_FILES = ("qa_evidence.json", "model_identities.json", "qa_evidence_report.md")
_QA_RUN_FILE = ".qa_evidence_run"
_QA_RUN_ENV = "AIFACTORY_QA_RUN_ID"
_PUSH_FAILURE_MAX_BYTES = 4 << 10
BUNDLE_MAX_BYTES = 100 << 20
# A pointer's only changing line; a bundle does not hold the file behind it.
_LFS_POINTER_LINE = "^oid sha256:[0-9a-f]{64}$"
_QUESTION_TRANSFER_MAX_BYTES = 64 << 10

WORKSPACE_URI_ENV = "WORKSPACE_URI"


def _questions_key(spec_id: str, run_id: str) -> str:
    if not RUN_ID_RE.fullmatch(run_id):
        raise ValueError("invalid question run id")
    return str(
        artifact_store.ArtifactRef(
            service="aifactory",
            job_id=spec_id,
            role="build",
            path=f"questions/{run_id}.json",
        ).key()
    )


def push_questions(spec_dir: Path, spec_id: str, run_id: str) -> bool:
    """Transfer only this run's question records from an ephemeral build."""
    records = [
        q
        for q in list_questions(spec_dir)
        if q.get("run_id") == run_id and q.get("status") == "open"
    ]
    if not records:
        return False
    try:
        artifact_store.ArtifactStore().put_bytes(
            _questions_key(spec_id, run_id),
            json.dumps(records).encode(),
            "application/json",
            role="build",
        )
        return True
    except Exception as exc:  # noqa: BLE001 - caller must fail closed
        _log.error("[workspace_fetch] question transfer failed: %s", type(exc).__name__)
        return False


def fetch_questions(spec_id: str, run_id: str) -> list[dict[str, Any]]:
    """Read and validate a run's question records before pause confirmation."""
    try:
        raw = artifact_store.ArtifactStore().get_bytes(
            _questions_key(spec_id, run_id), max_bytes=_QUESTION_TRANSFER_MAX_BYTES
        )
        if len(raw) > _QUESTION_TRANSFER_MAX_BYTES:
            raise ValueError("question transfer too large")
        records = json.loads(raw)
        if not isinstance(records, list) or len(records) > RUN_QUESTION_LIMIT:
            raise ValueError("invalid question list")
        return [validate_question(record, run_id=run_id) for record in records]
    except Exception as exc:
        raise ValueError("invalid question transfer") from exc


def _mark_git_safe_directory(dest: Path) -> None:
    """Tell git the unpacked repo is trusted (RFC-0017 #190).

    The packed workspace is unpacked into ``/work``, whose emptyDir mount root is
    created ``root``-owned by the kubelet while the build runs as nonroot. git
    then refuses every repo op with ``detected dubious ownership in repository at
    '/work'`` (caught in live #190 validation, downstream of a *successful*
    unpack). The single-node co-mount path never hit this — its PVC subPath was
    created by the nonroot control plane, so ownership already matched. Marking
    the dir safe is correct for a single-shot, single-tenant build container.

    Best-effort: a failure here is logged, not raised — the unpack already
    succeeded, and any genuine git problem still surfaces in the build itself.
    """
    # S603/S607 suppressed below: fixed `git` argv (no shell, no untrusted input);
    # `git` by name matches every other git call site in core/ (worktree.py) and
    # the build image puts it on PATH.
    for path in {str(dest), str(dest.resolve())}:
        try:
            subprocess.run(  # noqa: S603
                ["git", "config", "--global", "--add", "safe.directory", path],  # noqa: S607
                check=True,
                capture_output=True,
                env=child_env(),
            )
        except (OSError, subprocess.CalledProcessError) as exc:
            _log.warning("[workspace_fetch] could not mark %s git-safe: %s", path, exc)


def maybe_unpack_workspace(project_dir: str | os.PathLike[str]) -> bool:
    """Materialize ``project_dir`` (``/work``) from the packed ``WORKSPACE_URI``.

    Returns ``True`` when an unpack happened, ``False`` (no-op) when
    ``WORKSPACE_URI`` is absent — today's single-node co-mount path is unchanged.

    Fail-LOUD: unlike the producer (which can fall back to the co-mount), once a
    Job is on the URI path it has no other source for ``/work``, so a fetch /
    extract error propagates rather than letting the build run on an empty tree.
    The extract itself is path-traversal-guarded by ``unpack_workspace`` —
    a poisoned archive is refused before anything is written.
    """
    uri = os.environ.get(WORKSPACE_URI_ENV, "").strip()
    if not uri:
        return False
    # Deferred import — keep boto3 off the import path of every non-Job run; core.*
    # is on sys.path at startup (the cli entrypoint adds the backend dir).
    from core.artifact_store import ArtifactStore, unpack_workspace  # noqa: PLC0415

    dest = Path(project_dir)
    _log.info(
        "[workspace_fetch] unpacking packed workspace %s -> %s (RFC-0017 #190)",
        uri,
        dest,
    )
    unpack_workspace(ArtifactStore(), uri, dest)
    # The unpacked repo lives on a root-owned emptyDir mount but the build runs
    # nonroot → git "dubious ownership". Mark it trusted before run.py touches git.
    _mark_git_safe_directory(dest)
    return True


def maybe_push_workspace_branch(  # noqa: PLR0911 - one early return per refusal
    project_dir: str | os.PathLike[str], spec_id: str
) -> bool:
    """Push the built worktree branch to origin on the packed path (RFC-0017 #190).

    Symmetric to :func:`maybe_unpack_workspace`. On the packed (multi-node) path the
    build worktree lives on the Job's ephemeral ``/work`` emptyDir, which is GONE
    once the Job exits — so the control-plane handoff/PR-endgame push
    (``tfactory_client._git_info_and_push`` / ``create-pr``), which reads the
    control-plane data-PVC worktree, finds nothing and degrades to ``main`` (the
    produced code is lost). Pushing the branch HERE, from inside the Job where
    ``/work`` still holds the self-contained clone (origin + ``GITHUB_TOKEN``),
    persists the build output to GitHub before the Job dies.

    No-op (returns ``False``) when ``WORKSPACE_URI`` is absent — the co-mount path
    keeps ``/work`` on the data PVC, so the existing control-plane push is unchanged.
    Best-effort: never raises (a push failure must not fail an otherwise-green build).
    """
    if not os.environ.get(WORKSPACE_URI_ENV, "").strip():
        return False
    wt = Path(project_dir) / ".aifactory" / "worktrees" / "tasks" / spec_id
    if not wt.is_dir():
        _log.warning("[workspace_fetch] no worktree at %s; nothing to push", wt)
        _push_failure(spec_id, "", f"no worktree at {wt}")
        return False
    if (
        process_hardening.in_build_job()
        and not process_hardening.kill_stray_processes()
    ):
        _log.error("agent-started processes survived; refusing to push (#1724)")
        _push_failure(spec_id, "", "agent-started processes survived; refusing to push")
        return False

    def _git(*args: str) -> str:
        return subprocess.run(  # noqa: S603
            ["git", *args],  # noqa: S607
            cwd=str(wt),
            env=child_env(),
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        ).stdout.strip()

    branch = ""
    try:
        branch = _git("rev-parse", "--abbrev-ref", "HEAD")
        url = _git("remote", "get-url", "origin")
        if not branch or not url:
            _log.warning("[workspace_fetch] worktree has no branch/origin; skip push")
            _push_failure(spec_id, branch, "worktree has no branch/origin")
            return False
        # The token rides in a per-call GH_CONFIG_DIR (github_env), never in argv
        # or env; the URL is not rewritten. /proc/<pid>/cmdline is world-readable
        # for the lifetime of the child (AIFactory#1366, #1723).
        with authed_push_url(url) as (push_url, git_env):

            def run(argv: list[str], t: int) -> tuple[int, str, str]:
                p = subprocess.run(  # noqa: S603
                    argv,
                    cwd=str(wt),
                    env=git_env,
                    capture_output=True,
                    text=True,
                    timeout=t,
                    check=False,
                )
                return p.returncode, p.stdout, p.stderr

            # Best-effort upload; only the safety-net refusal skips the push.
            sha = ""
            err = lfs_upload(run, "HEAD")
            if err:
                err = f"LFS upload: {err}"
            else:
                res = retry_network(
                    lambda: subprocess.run(  # noqa: S603
                        ["git", "push", push_url, f"HEAD:{branch}"],  # noqa: S607
                        cwd=str(wt),
                        env=git_env,
                        capture_output=True,
                        text=True,
                        timeout=180,
                        check=False,
                    )
                )
                err = (
                    (res.stdout + "\n" + res.stderr).strip()
                    if res.returncode != 0
                    else None
                )
                sha = (
                    run(["git", "rev-parse", "HEAD"], 120)[1].strip()
                    if err is None
                    else ""
                )
        if err is not None:
            _log.warning("[workspace_fetch] branch push failed: %s", err)
            keep_branch(wt, spec_id, branch, err)
            return False
        report_push(spec_id, {"pushed": sha})
        _log.info(
            "[workspace_fetch] pushed build branch %s to origin (packed path)", branch
        )
        if re.fullmatch(r"[0-9a-fA-F]{40}", sha):
            try:
                from core.artifact_store import ArtifactStore  # noqa: PLC0415

                ArtifactStore().put_bytes(
                    _build_sha_key(spec_id), sha.encode(), "text/plain", role="build"
                )
            except Exception:  # noqa: BLE001 - a record failure must not fail the build
                _log.warning("[workspace_fetch] could not record packed build SHA")
        return True
    except (OSError, subprocess.SubprocessError) as exc:  # never break a green build
        _log.warning("[workspace_fetch] branch push errored: %s", exc)
        keep_branch(wt, spec_id, branch, str(exc))
        return False


def _build_sha_key(spec_id: str) -> str:
    from core.artifact_store import ArtifactRef  # noqa: PLC0415

    return str(
        ArtifactRef(
            service="aifactory", job_id=spec_id, role="build", path="build_sha"
        ).key()
    )


_USAGE_FILE = "token_usage.json"


def _usage_key(spec_id: str) -> str:
    """Deterministic object key for a task's token_usage.json (RFC-0017 #190).

    Both the Job (producer) and the control plane (consumer) derive the SAME key
    from ``spec_id`` alone — no URI threading needed.
    """
    from core.artifact_store import ArtifactRef  # noqa: PLC0415

    return str(
        ArtifactRef(
            service="aifactory", job_id=spec_id, role="build", path=_USAGE_FILE
        ).key()
    )


def maybe_push_usage(spec_dir: str | os.PathLike[str], spec_id: str) -> bool:
    """Push the Job's ``token_usage.json`` to object storage on the packed path.

    Same propagation gap as :func:`maybe_push_workspace_branch`: the build writes
    ``token_usage.json`` into the Job's ephemeral ``/work`` spec dir, but the
    completion-event emitter runs on the CONTROL PLANE and reads the data-PVC spec
    dir — never populated on the packed path — so CFactory shows zero token usage.
    Uploading it here (keyed by ``spec_id``) lets the control plane fetch it.

    No-op off the packed path (``WORKSPACE_URI`` unset) where the spec dir is on
    the data PVC already. Best-effort: never raises.
    """
    if not os.environ.get(WORKSPACE_URI_ENV, "").strip():
        return False
    src = Path(spec_dir) / _USAGE_FILE
    if not src.is_file():
        _log.warning("[workspace_fetch] no %s to push", _USAGE_FILE)
        return False
    try:
        from core.artifact_store import ArtifactStore  # noqa: PLC0415

        ArtifactStore().put_bytes(
            _usage_key(spec_id), src.read_bytes(), "application/json", role="build"
        )
        _log.info(
            "[workspace_fetch] pushed %s to object store (packed path)", _USAGE_FILE
        )
        return True
    except Exception as exc:  # noqa: BLE001 - must never break a green build
        _log.warning("[workspace_fetch] usage push failed: %s", exc)
        return False


def _total_tokens(raw: bytes) -> float | None:
    """``totalTokens`` of a usage document, or None when it is not a JSON object."""
    try:
        doc = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(doc, dict):
        return None
    total = doc.get("totalTokens", 0)
    return total if isinstance(total, int | float) else 0


def maybe_fetch_usage(spec_dir: str | os.PathLike[str], spec_id: str) -> bool:
    """Control-plane counterpart to :func:`maybe_push_usage`.

    Fetches the ``token_usage.json`` the Job pushed and writes it locally so
    ``completion.read_usage`` and the completion event carry real token usage.
    The object is always fetched (a failed or stopped build may have pushed a
    higher total than a stale local copy) but written only when the local copy is
    missing, unreadable, or has a strictly lower ``totalTokens`` (#1633). Objects
    over 1 MiB, or that are not a JSON object, are skipped.

    Returns True only when a write happened (new spend to report). With no object
    store, or nothing pushed, the local file is kept and False is returned.
    Best-effort: never raises.
    """
    dest = Path(spec_dir) / _USAGE_FILE
    try:
        from core.artifact_store import ArtifactStore  # noqa: PLC0415

        data = ArtifactStore().get_bytes(_usage_key(spec_id))
    except Exception as exc:  # noqa: BLE001 - no pushed usage / store unreachable
        _log.debug("[workspace_fetch] no pushed usage to fetch: %s", exc)
        return False
    if len(data) > _USAGE_MAX_BYTES:
        _log.warning("[workspace_fetch] pushed usage skipped: %d bytes", len(data))
        return False
    fetched = _total_tokens(data)
    if fetched is None:
        _log.warning("[workspace_fetch] pushed usage skipped: not a JSON object")
        return False
    try:
        local = _total_tokens(dest.read_bytes())
    except OSError:
        local = None  # missing/unreadable local: accept any valid object
    if local is not None and fetched <= local:
        return False
    tmp = ""
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=dest.parent)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        Path(tmp).replace(dest)
        _log.info(
            "[workspace_fetch] fetched %s from object store (packed path)", _USAGE_FILE
        )
        return True
    except OSError as exc:
        _log.warning("[workspace_fetch] could not write fetched usage: %s", exc)
        if tmp:
            Path(tmp).unlink(missing_ok=True)
        return False


_TASK_LOGS_FILE = "task_logs.json"


def _task_logs_key(spec_id: str) -> str:
    """Deterministic object key for a task's task_logs.json (W1, Factory #218).

    Same producer/consumer key derivation as :func:`_usage_key`.
    """
    from core.artifact_store import ArtifactRef  # noqa: PLC0415

    return str(
        ArtifactRef(
            service="aifactory", job_id=spec_id, role="build", path=_TASK_LOGS_FILE
        ).key()
    )


def maybe_push_task_logs(spec_dir: str | os.PathLike[str], spec_id: str) -> bool:
    """Push the Job's ``task_logs.json`` to object storage on the packed path.

    ``task_logs.json`` is the authoritative per-phase status file
    (planning/coding/qa → running/done/failed). On the packed path the build
    writes it into the Job's ephemeral ``/work`` spec dir, but ``spec_to_task``
    runs on the CONTROL PLANE and reads the data-PVC spec dir — never populated —
    so the task list defaults to ``backlog`` and CFactory shows ``queued`` forever
    even after a task built/merged/deployed (Factory #218). Uploading it here
    (keyed by ``spec_id``) lets the control plane fetch the real status.

    No-op off the packed path (``WORKSPACE_URI`` unset). Best-effort: never raises.
    """
    if not os.environ.get(WORKSPACE_URI_ENV, "").strip():
        return False
    src = Path(spec_dir) / _TASK_LOGS_FILE
    if not src.is_file():
        _log.warning("[workspace_fetch] no %s to push", _TASK_LOGS_FILE)
        return False
    try:
        from core.artifact_store import ArtifactStore  # noqa: PLC0415

        ArtifactStore().put_bytes(
            _task_logs_key(spec_id), src.read_bytes(), "application/json", role="build"
        )
        _log.info(
            "[workspace_fetch] pushed %s to object store (packed path)", _TASK_LOGS_FILE
        )
        return True
    except Exception as exc:  # noqa: BLE001 - must never break a green build
        _log.warning("[workspace_fetch] task_logs push failed: %s", exc)
        return False


def _transcript_ref(spec_id: str, name: str = "x") -> Any:
    from core.artifact_store import ArtifactRef  # noqa: PLC0415

    return ArtifactRef(
        service="aifactory",
        job_id=spec_id,
        role="evidence",
        path=f"transcripts/{name}",
    )


def maybe_push_transcripts(spec_id: str) -> int:
    """Upload this run's redacted transcript (#2034) and drop the local copy.

    ``role="evidence"`` puts it under the MinIO 90-day ILM rule. Gated on
    ``S3_ENDPOINT`` so local runs without object storage keep the local file.
    Best-effort: never raises. Returns the number of files uploaded.
    """
    if not os.environ.get("S3_ENDPOINT", "").strip():
        return 0
    count = 0
    # The Job's JOB_ID is "<project>:<spec>"; spec ids repeat across projects (#2059).
    job_id = os.environ.get("JOB_ID", "").strip() or spec_id
    try:
        from core.artifact_store import ArtifactStore  # noqa: PLC0415
        from task_logger import transcript  # noqa: PLC0415

        store = ArtifactStore()
        for path in transcript.written_files():
            store.put_bytes(
                str(_transcript_ref(job_id, path.name).key()),
                path.read_bytes(),
                "application/x-ndjson",
                role="evidence",
            )
            path.unlink(missing_ok=True)
            count += 1
    except Exception as exc:  # noqa: BLE001 - must never break a build
        _log.warning("[workspace_fetch] transcript push failed: %s", exc)
    return count


def install_sigterm_upload(spec_id: str) -> None:
    """On SIGTERM, try the transcript upload, then exit 143 (#2059).

    ``atexit`` does not run when SIGTERM kills the process. The upload runs in the
    main thread (the transcript lock is re-entrant there) under a SIGALRM bound of
    ``AIFACTORY_TRANSCRIPT_SIGTERM_SECONDS`` (default 20, inside the 30 s grace),
    and the exit is hard: unwinding asyncio and SDK cleanup could outlast the grace.
    """

    def _exit(*_a: object) -> None:
        os._exit(143)

    def _on_term(*_a: object) -> None:
        try:
            bound = max(
                1, int(os.environ.get("AIFACTORY_TRANSCRIPT_SIGTERM_SECONDS") or 20)
            )
        except ValueError:
            bound = 20
        signal.signal(signal.SIGALRM, _exit)
        signal.alarm(bound)
        try:
            maybe_push_transcripts(spec_id)
            with contextlib.suppress(Exception):
                sys.stdout.flush()
                sys.stderr.flush()
        finally:
            os._exit(143)

    with contextlib.suppress(ValueError):  # not the main thread: keep the default
        signal.signal(signal.SIGTERM, _on_term)


def transcript_uris(job_id: str, since: str | None = None) -> list[str]:
    """Sorted ``s3://`` URIs of a task's stored transcripts, ``[]`` on any error.

    ``job_id`` is the task id (``<project>:<spec>``) that the build Job got as ``JOB_ID``.
    ``since`` is a UTC stamp (``%Y%m%dT%H%M%S_%fZ``): only transcripts whose file name
    sorts at or after it are kept, so an earlier run's objects are not linked (#2059).
    A heuristic across clocks, not proof.
    """
    if not os.environ.get("S3_ENDPOINT", "").strip():
        return []
    try:
        from core.artifact_store import ArtifactStore  # noqa: PLC0415

        store = ArtifactStore()
        ref = _transcript_ref(job_id)
        prefix = str(ref.key()).removesuffix("x")
        keys = sorted(
            k
            for k in store.list_artifacts(ref, role_scoped=True)
            if k.startswith(prefix) and (not since or k[len(prefix) :] >= since)
        )
        return [f"s3://{store.config.bucket}/{k}" for k in keys]
    except Exception as exc:  # noqa: BLE001 - must never break the event
        _log.warning("[workspace_fetch] transcript listing failed: %s", exc)
        return []


def maybe_fetch_task_logs(spec_dir: str | os.PathLike[str], spec_id: str) -> bool:
    """Control-plane counterpart to :func:`maybe_push_task_logs`.

    If the data-PVC spec dir has no ``task_logs.json`` (the packed path never
    wrote it there), fetch the one the Job pushed and write it locally so
    ``spec_to_task`` reports the real per-phase status (running/done/failed)
    instead of falling back to ``backlog``. No-op when the file already exists
    (co-mount path) or no pushed copy exists. Best-effort: never raises.
    """
    dest = Path(spec_dir) / _TASK_LOGS_FILE
    if dest.is_file():
        return False
    try:
        from core.artifact_store import ArtifactStore  # noqa: PLC0415

        data = ArtifactStore().get_bytes(_task_logs_key(spec_id))
    except Exception as exc:  # noqa: BLE001 - no pushed logs / store unreachable
        _log.debug("[workspace_fetch] no pushed task_logs to fetch: %s", exc)
        return False
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        _log.info(
            "[workspace_fetch] fetched %s from object store (packed path)",
            _TASK_LOGS_FILE,
        )
        return True
    except OSError as exc:
        _log.warning("[workspace_fetch] could not write fetched task_logs: %s", exc)
        return False


_PLAN_FILE = "implementation_plan.json"


def _plan_key(spec_id: str) -> str:
    """Deterministic object key for a task's implementation_plan.json (#852).

    Same derivation as :func:`_usage_key` / :func:`_task_logs_key`: both sides
    compute it from ``spec_id`` alone, so no URI threading is needed.
    """
    from core.artifact_store import ArtifactRef  # noqa: PLC0415

    return str(
        ArtifactRef(
            service="aifactory", job_id=spec_id, role="build", path=_PLAN_FILE
        ).key()
    )


def maybe_push_plan(spec_dir: str | os.PathLike[str], spec_id: str) -> bool:
    """Push the Job's ``implementation_plan.json`` to object storage (#852).

    The third file with the same propagation gap as
    :func:`maybe_push_workspace_branch` / :func:`maybe_push_usage` — and the most
    consequential. The build marks each subtask ``completed`` in the plan inside
    its ephemeral ``/work``, but the control plane counts completed subtasks from
    the data-PVC spec dir, which the packed path never populates. It therefore
    sees 0 completed and applies the #287 guard — "a clean exit with no successful
    subtask is emitted as FAILED" — so EVERY successful packed build escalated to
    human_review + errors, blocking the TFactory handoff behind a bookkeeping gap
    (Factory#253 "output propagation").

    No-op off the packed path (``WORKSPACE_URI`` unset) where the spec dir is on
    the data PVC already. Best-effort: never raises — a push failure must not turn
    a green build red.
    """
    if not os.environ.get(WORKSPACE_URI_ENV, "").strip():
        return False
    src = Path(spec_dir) / _PLAN_FILE
    if not src.is_file():
        _log.warning("[workspace_fetch] no %s to push", _PLAN_FILE)
        return False
    try:
        from core.artifact_store import ArtifactStore  # noqa: PLC0415

        ArtifactStore().put_bytes(
            _plan_key(spec_id), src.read_bytes(), "application/json", role="build"
        )
        _log.info(
            "[workspace_fetch] pushed %s to object store (packed path)", _PLAN_FILE
        )
        return True
    except Exception as exc:  # noqa: BLE001 - must never break a green build
        _log.warning("[workspace_fetch] plan push failed: %s", exc)
        return False


def maybe_fetch_plan(spec_dir: str | os.PathLike[str], spec_id: str) -> bool:
    """Control-plane counterpart to :func:`maybe_push_plan` (#852).

    Unlike its siblings this OVERWRITES an existing local file. The others fetch
    artifacts the control plane never has; the plan is different — the control
    plane wrote the ORIGINAL (all subtasks ``pending``) before dispatch, so a
    bail-if-present guard would keep the stale pre-build copy and preserve the
    exact bug this fixes. The Job's copy is authoritative: it is the same file,
    advanced.

    No-op off the packed path or when nothing was pushed. Best-effort: never
    raises.
    """
    try:
        from core.artifact_store import ArtifactStore  # noqa: PLC0415

        data = ArtifactStore().get_bytes(_plan_key(spec_id))
    except Exception as exc:  # noqa: BLE001 - no pushed plan / store unreachable
        _log.debug("[workspace_fetch] no pushed plan to fetch: %s", exc)
        return False
    dest = Path(spec_dir) / _PLAN_FILE
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        _log.info(
            "[workspace_fetch] fetched %s from object store (packed path)", _PLAN_FILE
        )
        return True
    except OSError as exc:
        _log.warning("[workspace_fetch] could not write fetched plan: %s", exc)
        return False


def _qa_evidence_key(spec_id: str, run_id: str) -> str:
    from core.artifact_store import ArtifactRef  # noqa: PLC0415

    if not re.fullmatch(r"[0-9a-f]{32}", run_id):
        raise ValueError("Invalid QA run id")
    return str(
        ArtifactRef(
            service="aifactory",
            job_id=spec_id,
            role="build",
            path=f"qa-evidence/{run_id}.json",
        ).key()
    )


def push_report_key(spec_id: str, run_id: str) -> str:
    """Where this run reports its push; the name is older than the good outcome."""
    return _qa_evidence_key(spec_id, run_id).replace(
        "/qa-evidence/", "/build-push-failed/"
    )


def bundle_key(spec_id: str, run_id: str) -> str:
    """Where this run keeps the branch it could not push (#2666)."""
    return (
        _qa_evidence_key(spec_id, run_id)
        .replace("/qa-evidence/", "/build-bundle/")
        .removesuffix(".json")
    )


def report_push(spec_id: str, payload: dict[str, Any]) -> bool:
    """Tell the server how this run's push ended (#2666). Never raises."""
    try:
        from core.artifact_store import ArtifactStore  # noqa: PLC0415

        ArtifactStore().put_bytes(
            push_report_key(spec_id, os.environ.get(_QA_RUN_ENV, "")),
            json.dumps(payload).encode(),
            "application/json",
            role="build",
        )
        return True
    except Exception as exc:  # noqa: BLE001 - keep the build's original outcome
        _log.warning("[workspace_fetch] could not record the branch push: %s", exc)
        return False


def _push_failure(spec_id: str, branch: str, reason: str, **more: Any) -> bool:
    payload = {
        "branch": branch,
        "reason": reason.encode("utf-8")[:2048].decode("utf-8", "ignore"),
        "at": datetime.now(UTC).isoformat(),
        **more,
    }
    # JSON can make a character six bytes long; a longer report is not read.
    while len(json.dumps(payload)) > _PUSH_FAILURE_MAX_BYTES and payload["reason"]:
        payload["reason"] = payload["reason"][: len(payload["reason"]) // 2]
    return report_push(spec_id, payload)


_EXPIRED_RE = re.compile(
    r"invalid username or (?:token|password)|authentication failed|bad credentials"
    r"|returned error: 401",
    re.IGNORECASE,
)


def push_failure_kind(reason: str) -> str:
    """``expired``, ``network`` or ``refused`` for what git said about a push."""
    if _EXPIRED_RE.search(reason):
        return "expired"
    # "timed out after": subprocess.TimeoutExpired, git itself said nothing.
    if is_network_error(reason) or "timed out after" in reason:
        return "network"
    return "refused"


def _upload_bundle(wt: Path, spec_id: str, branch: str) -> tuple[str, str]:
    """Upload the branch's new commits; ``(sha, why nothing was kept)``."""

    def git(*args: str) -> str:
        return subprocess.run(  # noqa: S603
            ["git", *args],  # noqa: S607
            cwd=wt,
            env=child_env(),
            capture_output=True,
            text=True,
            timeout=300,
            check=True,
        ).stdout.strip()

    new = (f"refs/heads/{branch}", "--not", "--remotes=origin")
    sha = git("rev-parse", "--verify", new[0])
    if not git("rev-list", "-n1", *new):
        return sha, "empty"
    if git("log", "-n1", "--format=%H", "--no-textconv", "-G", _LFS_POINTER_LINE, *new):
        return sha, "lfs"
    with tempfile.TemporaryDirectory() as tmp:
        bundle = Path(tmp) / "branch.bundle"
        git("bundle", "create", "-q", str(bundle), *new)
        if bundle.stat().st_size > BUNDLE_MAX_BYTES:
            return sha, "size"
        artifact_store.ArtifactStore().put_bytes(
            bundle_key(spec_id, os.environ.get(_QA_RUN_ENV, "")),
            bundle.read_bytes(),
            "application/octet-stream",
            role="build",
        )
    return sha, ""


def keep_branch(wt: Path, spec_id: str, branch: str, reason: str) -> bool:
    """Keep a branch that could not be pushed, for the server to deliver (#2666).

    The bundle first, the report last: a report that says ``kept`` is true.
    False when nothing was kept. Without its report the server still finds the
    bundle. Never raises.
    """
    sha, not_kept = "", "error"
    try:
        sha, not_kept = _upload_bundle(wt, spec_id, branch)
    except Exception as exc:  # noqa: BLE001 - the build's outcome stays as it is
        _log.warning("[workspace_fetch] could not keep the branch: %s", exc)
    _push_failure(
        spec_id,
        branch,
        reason,
        kind=push_failure_kind(reason),
        kept=not not_kept,
        not_kept=not_kept,
        sha=sha,
    )
    return not not_kept


def fetch_push_report(spec_id: str, run_id: str) -> dict[str, Any]:
    """This run's own report of its push. Raises when it cannot be read."""
    raw = artifact_store.ArtifactStore().get_bytes(
        push_report_key(spec_id, run_id), max_bytes=_PUSH_FAILURE_MAX_BYTES
    )
    report = json.loads(raw)
    if not isinstance(report, dict) or not (
        isinstance(report.get("pushed"), str) or isinstance(report.get("reason"), str)
    ):
        raise ValueError("Invalid push report")
    return report


def maybe_fetch_push_failure(spec_dir: str | os.PathLike[str], spec_id: str) -> bool:
    """Fetch this run's push failure, clearing any previous run's marker."""
    destination = Path(spec_dir) / "build_push_failed.json"
    try:
        destination.unlink(missing_ok=True)
        from core.artifact_store import ArtifactStore  # noqa: PLC0415

        run_id = (Path(spec_dir) / _QA_RUN_FILE).read_text().strip()
        raw = ArtifactStore().get_bytes(
            push_report_key(spec_id, run_id), max_bytes=_PUSH_FAILURE_MAX_BYTES
        )
        marker = json.loads(raw)
        if not isinstance(marker, dict) or any(
            not isinstance(marker.get(name), str) for name in ("branch", "reason", "at")
        ):
            raise ValueError("Invalid push failure marker")
        destination.write_bytes(raw)
        return True
    except Exception as exc:  # noqa: BLE001 - absent marker is normal
        _log.debug("[workspace_fetch] no current push failure marker: %s", exc)
        return False


def maybe_push_qa_evidence(spec_dir: str | os.PathLike[str], spec_id: str) -> bool:
    """Push this run's protected QA files, including an explicit absent verdict."""
    if not os.environ.get(WORKSPACE_URI_ENV, "").strip():
        return False
    run_id = os.environ.get(_QA_RUN_ENV, "")
    try:
        from core.artifact_store import ArtifactStore  # noqa: PLC0415

        source = Path(spec_dir)
        payload = {
            name: base64.b64encode((source / name).read_bytes()).decode("ascii")
            if (source / name).is_file()
            else None
            for name in _QA_FILES
        }
        ArtifactStore().put_bytes(
            _qa_evidence_key(spec_id, run_id),
            json.dumps(payload).encode(),
            "application/json",
            role="build",
        )
        return True
    except Exception as exc:  # noqa: BLE001 - best-effort upload
        _log.warning("[workspace_fetch] QA evidence push failed: %s", exc)
        return False


def maybe_fetch_qa_evidence(spec_dir: str | os.PathLike[str], spec_id: str) -> bool:
    """Replace local QA files with this run's upload; absent files stay absent."""
    destination = Path(spec_dir)
    if not (destination / _QA_RUN_FILE).is_file():
        return False
    try:
        run_id = (destination / _QA_RUN_FILE).read_text().strip()
        from core.artifact_store import ArtifactStore  # noqa: PLC0415

        raw = ArtifactStore().get_bytes(_qa_evidence_key(spec_id, run_id))
        if len(raw) > 8 << 20:
            raise ValueError("QA evidence upload exceeds 8 MiB")
        payload = json.loads(raw)
        if not isinstance(payload, dict) or set(payload) != set(_QA_FILES):
            raise ValueError("Invalid QA evidence upload")
        files = {
            name: base64.b64decode(payload[name], validate=True)
            if isinstance(payload[name], str)
            else None
            for name in _QA_FILES
        }
    except Exception as exc:  # noqa: BLE001 - missing upload means no current evidence
        _log.debug("[workspace_fetch] QA evidence unavailable: %s", exc)
        for name in _QA_FILES:
            (destination / name).unlink(missing_ok=True)
        return False
    try:
        destination.mkdir(parents=True, exist_ok=True)
        for name, data in files.items():
            path = destination / name
            if data is None:
                path.unlink(missing_ok=True)
            else:
                path.write_bytes(data)
        return True
    except OSError as exc:
        _log.warning("[workspace_fetch] QA evidence fetch failed: %s", exc)
        for name in _QA_FILES:
            (destination / name).unlink(missing_ok=True)
        return False


_GATE_MARKER_FILE = ".trailing_gates_done"


def _gate_marker_key(spec_id: str) -> str:
    """Deterministic object key for a task's gate-evidence marker (#1550)."""
    from core.artifact_store import ArtifactRef  # noqa: PLC0415

    return str(
        ArtifactRef(
            service="aifactory", job_id=spec_id, role="build", path=_GATE_MARKER_FILE
        ).key()
    )


def gate_marker_spec_dir(
    project_dir: str | os.PathLike[str], spec_dir: str | os.PathLike[str]
) -> Path:
    """The spec dir the build actually wrote its gate marker into (#1550).

    In isolated mode ``handle_build_command`` builds from a copy of the spec
    INSIDE the task worktree (``copy_spec_to_worktree``:
    ``<worktree>/.aifactory/specs/<spec>``, worktree
    ``.aifactory/worktrees/tasks/<spec>`` as in ``gate_dir_for``) and the
    trailing gates write the marker there. The caller's ``spec_dir`` is the
    SOURCE copy, which no sync brings the marker back to. Prefer the worktree
    copy when it holds a marker; otherwise (direct mode) keep ``spec_dir``.
    """
    spec = Path(spec_dir)
    worktree_spec = (
        Path(project_dir)
        / ".aifactory"
        / "worktrees"
        / "tasks"
        / spec.name
        / ".aifactory"
        / "specs"
        / spec.name
    )
    if (worktree_spec / _GATE_MARKER_FILE).is_file():
        return worktree_spec
    return spec


def maybe_push_gate_marker(spec_dir: str | os.PathLike[str], spec_id: str) -> bool:
    """Push the Job's trailing-gate evidence marker to object storage (#1550).

    Same packed-path gap as the plan: the marker is written into the Job's
    ephemeral ``/work`` and died with it, so the merger's PR body and the QA
    guard on the control plane never saw the gates that DID run. No marker
    (gates never ran) pushes nothing -- absence stays absence. No-op off the
    packed path. Best-effort: never raises.
    """
    if not os.environ.get(WORKSPACE_URI_ENV, "").strip():
        return False
    src = Path(spec_dir) / _GATE_MARKER_FILE
    if not src.is_file():
        return False
    try:
        from core.artifact_store import ArtifactStore  # noqa: PLC0415

        ArtifactStore().put_bytes(
            _gate_marker_key(spec_id), src.read_bytes(), "text/plain", role="build"
        )
        _log.info("[workspace_fetch] pushed %s (packed path)", _GATE_MARKER_FILE)
        return True
    except Exception as exc:  # noqa: BLE001 - must never break a green build
        _log.warning("[workspace_fetch] gate marker push failed: %s", exc)
        return False


def maybe_fetch_gate_marker(spec_dir: str | os.PathLike[str], spec_id: str) -> bool:
    """Control-plane counterpart to :func:`maybe_push_gate_marker` (#1550).

    OVERWRITES, like :func:`maybe_fetch_plan`: a marker the control plane holds
    from worktree setup or an earlier run is stale by definition, and the Job's
    copy is the one bound to the tree that was actually gated. No-op when
    nothing was pushed. Best-effort: never raises.
    """
    try:
        from core.artifact_store import ArtifactStore  # noqa: PLC0415

        data = ArtifactStore().get_bytes(_gate_marker_key(spec_id))
    except Exception as exc:  # noqa: BLE001 - nothing pushed / store unreachable
        _log.debug("[workspace_fetch] no pushed gate marker to fetch: %s", exc)
        return False
    dest = Path(spec_dir) / _GATE_MARKER_FILE
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        _log.info("[workspace_fetch] fetched %s (packed path)", _GATE_MARKER_FILE)
        return True
    except OSError as exc:
        _log.warning("[workspace_fetch] could not write fetched gate marker: %s", exc)
        return False


# ── memory (#1038) ───────────────────────────────────────────────────────────
#
# The FIFTH artefact with the same packed-path propagation gap as the branch,
# the usage file, the task logs and the plan — and the last one that was still
# missing. It cost three wrong fixes (#1031, #1036, #1037) before anyone traced
# the mechanism, because every one of them assumed `/work` was durable.
#
# It is not, and the manifest builder says so outright
# (``core/job_dispatch.py``): a Job gets the data-PVC co-mounted at ``/work``
# ONLY when ``data_pvc`` and ``worktree_subpath`` are both set. On the packed
# path (``WORKSPACE_URI`` present) it gets an ``emptyDir`` instead, and the
# workspace is unpacked into it at start. So the Job's filesystem is
# write-once-and-discard: CODE escapes via ``git push``, and anything else
# written to disk escapes only if it is explicitly pushed HERE.
#
# Memory is a DIRECTORY, unlike the four single-file artefacts above, so it
# travels as a tar.gz rather than raw bytes.

_MEMORY_DIR = "memory"
_MEMORY_ARCHIVE = "memory.tar.gz"


def _memory_key(spec_id: str) -> str:
    """Deterministic object key for a task's memory tree (#1038).

    Same derivation as :func:`_plan_key`: both sides compute it from ``spec_id``
    alone, so no URI threading is needed.
    """
    from core.artifact_store import ArtifactRef  # noqa: PLC0415

    return str(
        ArtifactRef(
            service="aifactory", job_id=spec_id, role="build", path=_MEMORY_ARCHIVE
        ).key()
    )


def _memory_source(spec_dir: Path) -> Path | None:
    """The spec's non-empty ``memory/``, or None.

    Prefers the spec dir itself, which is where
    :func:`agents.utils.sync_memory_to_source` files it at the end of each
    session. Falls back to the WORKTREE copy the build actually wrote into.

    The fallback is not belt-and-braces: a build that exits early or degrades
    (this happened live — a branch push rejected non-fast-forward and the
    worktree reset to main) may never run that sync, and the insights would then
    be stranded in a directory about to be deleted with the pod. Pushing what is
    there beats pushing nothing.
    """
    direct = spec_dir / _MEMORY_DIR
    if direct.is_dir() and any(direct.rglob("*")):
        return direct
    # <project>/.aifactory/specs/<id> -> <project>/.aifactory/worktrees/tasks/*/
    aifactory = spec_dir.parent.parent
    worktrees = aifactory / "worktrees" / "tasks"
    if not worktrees.is_dir():
        return None
    for wt in sorted(worktrees.iterdir()):
        cand = wt / ".aifactory" / "specs" / spec_dir.name / _MEMORY_DIR
        if cand.is_dir() and any(cand.rglob("*")):
            _log.info("[workspace_fetch] memory found in the worktree copy: %s", cand)
            return cand
    return None


def maybe_push_memory(spec_dir: str | os.PathLike[str], spec_id: str) -> bool:
    """Push the Job's ``memory/`` tree to object storage (#1038).

    Without this, every session insight a packed build produces dies with the
    pod, so the fleet's memory never accumulates and the second pass over a
    codebase costs exactly what the first did.

    No-op off the packed path (``WORKSPACE_URI`` unset) where the spec dir is on
    the data PVC already. Best-effort: never raises — a push failure must not
    turn a green build red.
    """
    if not os.environ.get(WORKSPACE_URI_ENV, "").strip():
        return False
    src = _memory_source(Path(spec_dir))
    if src is None:
        # INFO, not debug (#1038 follow-up). This early return is the single
        # most likely outcome when memory fails to propagate, and at debug level
        # it said nothing at all — so a failed run was indistinguishable from a
        # run that never tried. Two builds were spent unable to tell those apart.
        # The path is included because "which directory did you look in" was
        # exactly the question that could not be answered from the logs.
        _log.info(
            "[workspace_fetch] nothing to push: no non-empty memory/ under %s",
            spec_dir,
        )
        return False
    try:
        import io  # noqa: PLC0415
        import tarfile  # noqa: PLC0415

        from core.artifact_store import ArtifactStore  # noqa: PLC0415

        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            tar.add(str(src), arcname=_MEMORY_DIR)
        ArtifactStore().put_bytes(
            _memory_key(spec_id), buf.getvalue(), "application/gzip", role="build"
        )
        _log.info(
            "[workspace_fetch] pushed %s to object store (packed path)", _MEMORY_DIR
        )
        return True
    except Exception as exc:  # noqa: BLE001 - best-effort telemetry of state
        _log.warning("[workspace_fetch] could not push memory: %s", exc)
        return False


def maybe_fetch_memory(spec_dir: str | os.PathLike[str], spec_id: str) -> bool:
    """Restore the Job's pushed ``memory/`` tree into the control-plane spec dir.

    MERGES into whatever is already there — never clears it. The destination
    accumulates across sessions and, once pooled, across specs; a fetch that
    replaced it would discard exactly what this whole chain exists to keep.

    No-op off the packed path or when nothing was pushed. Best-effort.
    """
    try:
        from core.artifact_store import ArtifactStore  # noqa: PLC0415

        data = ArtifactStore().get_bytes(_memory_key(spec_id))
    except Exception as exc:  # noqa: BLE001 - nothing pushed / store unreachable
        _log.debug("[workspace_fetch] no pushed memory to fetch: %s", exc)
        return False
    try:
        import io  # noqa: PLC0415
        import tarfile  # noqa: PLC0415

        dest = Path(spec_dir)
        dest.mkdir(parents=True, exist_ok=True)
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
            # #1984: the Job can push any archive; only memory/ may land.
            members = [
                m
                for m in tar.getmembers()
                # normpath: "memory/../task_control.json" must not pass the prefix.
                if Path(os.path.normpath(m.name)).parts[:1] == (_MEMORY_DIR,)
                and (m.isfile() or m.isdir())
            ]
            # filter="data" refuses absolute paths and ".." members, so a crafted
            # archive cannot write outside the spec dir.
            tar.extractall(path=str(dest), members=members, filter="data")
        _log.info(
            "[workspace_fetch] fetched %s from object store (packed path)", _MEMORY_DIR
        )
        return True
    except Exception as exc:  # noqa: BLE001 - best-effort
        _log.warning("[workspace_fetch] could not write fetched memory: %s", exc)
        return False


SPEC_FETCH_ID_ENV = "AIFACTORY_SPEC_FETCH_ID"
SPEC_FETCH_FILES = (
    "spec.md",
    "implementation_plan.json",
    "context.json",
    "project_index.json",
    "research.json",
    "complexity_assessment.json",
    "critique_report.json",
    "graph_hints.json",
    "architecture.md",
)
_SPEC_FILE_MAX_BYTES = 8 << 20
# QA and contract verdicts the build's gates read from the plan. A spec session
# has no business writing them, and the approval hash does not cover them.
_PLAN_VERDICT_KEYS = frozenset(
    {"qa_signoff", "qa_iteration_history", "qa_stats", "qa_incomplete", "contractHold"}
)
# Progress the control plane owns: a Job's snapshot must not set or overwrite it.
_PLAN_STATUS_KEYS = ("status", "planStatus", "reviewReason")
_MISSING_CODES = frozenset({"NoSuchKey", "404", "NotFound"})


def _checked_spec_json(
    name: str, data: bytes, local: dict[str, Any] | None = None
) -> bytes:
    """Validate a fetched JSON file; a plan comes back without verdict keys.

    A plan also loses the Job's progress: the top-level status keys come from
    ``local`` (the control plane's plan, if any) and subtasks restart pending.
    """
    doc = json.loads(data)
    if not isinstance(doc, dict | list):
        raise ValueError("not a JSON object or array")
    if name != "implementation_plan.json":
        return data
    if not isinstance(doc, dict):
        raise ValueError("plan is not a JSON object")
    before = json.dumps(doc, sort_keys=True)
    for key in _PLAN_VERDICT_KEYS | set(_PLAN_STATUS_KEYS):
        doc.pop(key, None)
    for key in _PLAN_STATUS_KEYS:
        if local and key in local:
            doc[key] = local[key]
    for phase in doc.get("phases") or []:
        for sub in (phase.get("subtasks") or []) if isinstance(phase, dict) else []:
            if isinstance(sub, dict) and "status" in sub:
                sub["status"] = "pending"
    if json.dumps(doc, sort_keys=True) == before:
        return data
    return json.dumps(doc, indent=2).encode()


def _local_json(path: Path) -> dict[str, Any] | None:
    with contextlib.suppress(OSError, ValueError):
        doc = json.loads(path.read_bytes())
        return doc if isinstance(doc, dict) else None
    return None


def _is_missing(exc: Exception) -> bool:
    """True when the object was never pushed, not when the read failed."""
    code = (getattr(exc, "response", None) or {}).get("Error", {}).get("Code")
    return str(code) in _MISSING_CODES


def _spec_file_key(fetch_id: str, name: str) -> str:
    from core.artifact_store import ArtifactRef  # noqa: PLC0415

    return str(
        ArtifactRef(
            service="aifactory", job_id=fetch_id, role="doc", path=f"spec/{name}"
        ).key()
    )


def maybe_push_spec_files(spec_dir: str | os.PathLike[str]) -> int:
    """Best-effort upload of allowlisted spec files from a spec creation Job."""
    fetch_id = os.environ.get(SPEC_FETCH_ID_ENV, "").strip()
    if not fetch_id:
        return 0
    count = 0
    try:
        from core.artifact_store import ArtifactStore  # noqa: PLC0415

        store = ArtifactStore()
    except Exception as exc:  # noqa: BLE001 - never fail spec creation
        _log.warning("[workspace_fetch] spec file store unavailable: %s", exc)
        return 0
    for name in SPEC_FETCH_FILES:
        try:
            src = Path(spec_dir) / name
            if src.is_symlink() or not src.is_file():
                continue
            if src.stat().st_size > _SPEC_FILE_MAX_BYTES:
                _log.warning("[workspace_fetch] spec file too large: %s", name)
                continue
            data = src.read_bytes()
            if len(data) > _SPEC_FILE_MAX_BYTES:
                _log.warning("[workspace_fetch] spec file too large: %s", name)
                continue
            store.put_bytes(
                _spec_file_key(fetch_id, name),
                data,
                "application/json" if name.endswith(".json") else "text/markdown",
                role="doc",
            )
            count += 1
        except Exception as exc:  # noqa: BLE001 - continue with remaining files
            _log.warning("[workspace_fetch] could not push spec file %s: %s", name, exc)
    return count


def fetch_spec_files(
    spec_dir: str | os.PathLike[str],
    fetch_id: str,
    failed: list[str] | None = None,
    cancel: threading.Event | None = None,
) -> list[str]:
    """Restore validated spec documents without replacing local files on failure.

    ``failed`` collects files that exist but could not be read or were rejected
    (a missing file is not a failure). Once ``cancel`` is set no more files are
    read or written.
    """
    written: list[str] = []
    failed = [] if failed is None else failed
    try:
        from core.artifact_store import ArtifactStore  # noqa: PLC0415

        store = ArtifactStore()
    except Exception as exc:  # noqa: BLE001 - store may be unavailable
        _log.warning("[workspace_fetch] spec file store unavailable: %s", exc)
        return written
    dest_dir = Path(spec_dir)
    for name in SPEC_FETCH_FILES:
        if cancel is not None and cancel.is_set():
            break
        tmp = ""
        try:
            try:
                data = store.get_bytes(
                    _spec_file_key(fetch_id, name), max_bytes=_SPEC_FILE_MAX_BYTES
                )
            except ValueError:
                failed.append(name)
                _log.warning("[workspace_fetch] fetched spec file too large: %s", name)
                continue
            except Exception as exc:  # noqa: BLE001 - missing is optional
                if not _is_missing(exc):
                    failed.append(name)
                _log.debug("[workspace_fetch] no spec file %s: %s", name, exc)
                continue
            if cancel is not None and cancel.is_set():
                break
            if name.endswith(".json"):
                data = _checked_spec_json(name, data, _local_json(dest_dir / name))
            else:
                data.decode("utf-8")
            dest_dir.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=dest_dir)
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
            # mkstemp makes 0600; the subprocess path writes 0644 and a build
            # Job may run as another uid.
            Path(tmp).chmod(0o644)
            Path(tmp).replace(dest_dir / name)
            written.append(name)
        except Exception as exc:  # noqa: BLE001 - invalid, or unwritable
            failed.append(name)
            _log.warning("[workspace_fetch] rejected spec file %s: %s", name, exc)
        finally:
            if tmp:
                with contextlib.suppress(OSError):
                    Path(tmp).unlink(missing_ok=True)
    return written


# --- PR review result (A4, #1932) ------------------------------------------------
# A PR review Job returns exactly one file: .aifactory/github/pr/review_{N}.json.
PR_REVIEW_FETCH_ID_ENV = "AIFACTORY_REVIEW_FETCH_ID"
_PR_REVIEW_MAX_BYTES = 8 << 20
_PR_REVIEW_DIR = Path(".aifactory") / "github" / "pr"


def _pr_review_key(fetch_id: str, pr_number: int) -> str:
    from core.artifact_store import ArtifactRef  # noqa: PLC0415

    return str(
        ArtifactRef(
            service="aifactory",
            job_id=fetch_id,
            role="doc",
            path=f"pr-review/{int(pr_number)}.json",
        ).key()
    )


def maybe_push_pr_review(pr_number: int, project_dir: str | os.PathLike[str]) -> bool:
    """Upload ``review_{N}.json`` from a PR review Job. Best effort; False if absent."""
    fetch_id = os.environ.get(PR_REVIEW_FETCH_ID_ENV, "").strip()
    if not fetch_id:
        return False
    try:
        from core.artifact_store import ArtifactStore  # noqa: PLC0415

        src = Path(project_dir) / _PR_REVIEW_DIR / f"review_{int(pr_number)}.json"
        if src.is_symlink() or not src.is_file():
            return False
        if src.stat().st_size > _PR_REVIEW_MAX_BYTES:
            _log.warning("[workspace_fetch] PR review result too large")
            return False
        ArtifactStore().put_bytes(
            _pr_review_key(fetch_id, pr_number),
            src.read_bytes(),
            "application/json",
            role="doc",
        )
    except Exception as exc:  # noqa: BLE001 - the Job's exit code stays the review's
        _log.warning("[workspace_fetch] could not push PR review: %s", exc)
        return False
    return True


def _checked_pr_review_dest(project_path: Path) -> Path:
    """The review directory, refusing symlinked ancestors or an escape from the project."""
    root = project_path.resolve()
    current = project_path
    for part in _PR_REVIEW_DIR.parts:
        current = current / part
        if current.is_symlink():
            raise ValueError(f"{part} is a symlink")
    dest = project_path / _PR_REVIEW_DIR
    dest.mkdir(parents=True, exist_ok=True)
    if not dest.resolve().is_relative_to(root):
        raise ValueError("review directory leaves the project")
    return dest


def fetch_pr_review(
    project_path: str | os.PathLike[str],
    fetch_id: str,
    pr_number: int,
    cancel: threading.Event | None = None,
) -> bool:
    """Restore the Job's review result; True only when a valid object was written."""
    from core.artifact_store import ArtifactStore  # noqa: PLC0415

    data = ArtifactStore().get_bytes(
        _pr_review_key(fetch_id, pr_number), max_bytes=_PR_REVIEW_MAX_BYTES
    )
    if cancel is not None and cancel.is_set():
        return False
    if not isinstance(json.loads(data), dict):
        raise ValueError("review result is not a JSON object")
    dest = _checked_pr_review_dest(Path(project_path))
    fd, tmp = tempfile.mkstemp(dir=dest)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        Path(tmp).chmod(0o644)
        if cancel is not None and cancel.is_set():  # a stopped review must not land
            return False
        Path(tmp).replace(dest / f"review_{int(pr_number)}.json")
    finally:
        with contextlib.suppress(OSError):
            Path(tmp).unlink(missing_ok=True)
    return True


CORRECTION_FETCH_ID_ENV = "AIFACTORY_CORRECTION_FETCH_ID"
_CORRECTION_MAX_BYTES = 8 << 20
_CORRECTION_MAX_ENTRIES = 500
_CORRECTION_LOCK = threading.Lock()


def _correction_key(fetch_id: str) -> str:
    from core.artifact_store import ArtifactRef  # noqa: PLC0415

    return str(
        ArtifactRef(
            service="aifactory",
            job_id=fetch_id,
            role="doc",
            path="correction/result.json",
        ).key()
    )


def maybe_push_correction(  # noqa: PLR0912 - one refusal per check, kept flat
    project_dir: str | os.PathLike[str], base: str
) -> bool:
    """Upload changed regular files from a correction Job, including committed edits."""
    fetch_id = os.environ.get(CORRECTION_FETCH_ID_ENV, "").strip()
    if not fetch_id:
        return False
    try:
        from core.artifact_store import ArtifactStore  # noqa: PLC0415

        root = Path(project_dir)

        def git(*args: str) -> bytes:
            return subprocess.run(  # noqa: S603
                ["git", *args],  # noqa: S607
                cwd=root,
                env=child_env(),
                check=True,
                capture_output=True,
            ).stdout

        changes = git(
            "diff",
            "--no-ext-diff",
            "--no-textconv",
            "--name-status",
            "--no-renames",
            "-z",
            base,
        ).split(b"\0")
        paths: dict[str, str] = {}
        for raw_status, raw_path in zip(changes[0::2], changes[1::2], strict=False):
            if raw_status and raw_path:
                paths[raw_path.decode()] = raw_status.decode()[:1]
        for raw_path in git("ls-files", "-o", "--exclude-standard", "-z").split(b"\0"):
            if raw_path:
                paths.setdefault(raw_path.decode(), "A")
        paths = {
            path: status
            for path, status in paths.items()
            if not ({".git", ".aifactory"} & set(Path(path).parts))
        }
        if len(paths) > _CORRECTION_MAX_ENTRIES:
            raise ValueError("too many correction files")
        files: dict[str, dict[str, Any]] = {}
        deleted: dict[str, str] = {}
        total = 0
        for path, status in paths.items():
            src = root / path
            if status not in {"A", "M", "D"}:
                raise ValueError("unsupported correction change")
            if src.is_symlink() or any(
                root.joinpath(*Path(path).parts[:i]).is_symlink()
                for i in range(1, len(Path(path).parts))
            ):
                raise ValueError("correction contains symlink")
            old_entry = git("ls-tree", "-z", base, "--", path)
            if old_entry and not old_entry.startswith((b"100644 ", b"100755 ")):
                raise ValueError("correction contains non-regular base file")
            old = subprocess.run(  # noqa: S603
                ["git", "cat-file", "--filters", f"{base}:{path}"],  # noqa: S607  # checkout form
                cwd=root,
                env=child_env(),
                capture_output=True,
                check=False,
            )
            old_hash = (
                hashlib.sha256(old.stdout).hexdigest() if old.returncode == 0 else None
            )
            if status == "D":
                if old_hash is None or src.exists():
                    raise ValueError("invalid correction deletion")
                deleted[path] = old_hash
                continue
            if not src.is_file():
                raise ValueError("correction contains non-regular file")
            data = src.read_bytes()
            total += len(data)
            if total > _CORRECTION_MAX_BYTES:
                raise ValueError("correction files too large")
            files[path] = {
                "b64": base64.b64encode(data).decode("ascii"),
                "base_sha256": old_hash,
                "exec": bool(src.stat().st_mode & stat.S_IXUSR),
            }
        ArtifactStore().put_bytes(
            _correction_key(fetch_id),
            json.dumps({"files": files, "deleted": deleted}).encode(),
            "application/json",
            role="doc",
        )
        return True
    except Exception as exc:  # noqa: BLE001 - Job reports a failed handback
        _log.warning("[workspace_fetch] could not push correction: %s", exc)
        return False


def fetch_correction(  # noqa: PLR0912, PLR0915 - validate everything, then apply
    project_path: str | os.PathLike[str],
    fetch_id: str,
    cancel: threading.Event | None = None,
    applied_paths: list[str] | None = None,
) -> bool:
    """Validate and apply one correction result with rollback on failure."""
    from core.artifact_store import ArtifactStore  # noqa: PLC0415

    data = ArtifactStore().get_bytes(_correction_key(fetch_id), max_bytes=12 << 20)
    if cancel is not None and cancel.is_set():
        return False
    doc = json.loads(data)
    if (
        not isinstance(doc, dict)
        or not isinstance(doc.get("files"), dict)
        or not isinstance(doc.get("deleted"), dict)
    ):
        raise ValueError("invalid correction result")
    files, deleted = doc["files"], doc["deleted"]
    names = list(files) + list(deleted)
    if files.keys() & deleted.keys():
        raise ValueError("correction path both written and deleted")
    if len(names) > _CORRECTION_MAX_ENTRIES:
        raise ValueError("too many correction files")
    root = Path(project_path)
    resolved_root = root.resolve()
    contents: dict[str, bytes] = {}
    execs: dict[str, bool] = {}
    targets: dict[str, Path] = {}
    expected: dict[str, str | None] = {}
    total = 0
    for name in names:
        if (
            not isinstance(name, str)
            or not name
            or name.startswith("/")
            or "\\" in name
            or "\0" in name
        ):
            raise ValueError("invalid correction path")
        parts = name.split("/")
        if any(part in ("", ".", "..", ".git", ".aifactory") for part in parts):
            raise ValueError("invalid correction path")
        target = root.joinpath(*parts)
        for i in range(1, len(parts)):
            ancestor = root.joinpath(*parts[:i])
            if ancestor.is_symlink() or (ancestor.exists() and not ancestor.is_dir()):
                raise ValueError("invalid correction ancestor")
        if (
            not target.resolve().is_relative_to(resolved_root)
            or target.is_symlink()
            or (target.exists() and not target.is_file())
        ):
            raise ValueError("invalid correction target")
        value = files[name] if name in files else deleted[name]
        if name in files:
            if (
                not isinstance(value, dict)
                or not isinstance(value.get("b64"), str)
                or "base_sha256" not in value
            ):
                raise ValueError("invalid correction file")
            try:
                content = base64.b64decode(value["b64"], validate=True)
            except ValueError as exc:  # binascii.Error is a ValueError
                raise ValueError("invalid correction base64") from exc
            if not isinstance(value.get("exec", False), bool):
                raise ValueError("invalid correction mode")
            execs[name] = value.get("exec", False)
            total += len(content)
            if total > _CORRECTION_MAX_BYTES:
                raise ValueError("correction files too large")
            contents[name] = content
            base_hash = value["base_sha256"]
        else:
            base_hash = value
        if base_hash is not None and (
            not isinstance(base_hash, str)
            or re.fullmatch(r"[0-9a-fA-F]{64}", base_hash) is None
        ):
            raise ValueError("invalid correction base hash")
        targets[name] = target
        expected[name] = base_hash.lower() if base_hash is not None else None
    ordered = sorted(names)
    if any(b.startswith(a + "/") for a, b in itertools.pairwise(ordered)):
        raise ValueError("overlapping correction paths")

    with _CORRECTION_LOCK:
        originals: dict[str, tuple[bytes, int] | None] = {}
        for name, target in targets.items():
            if target.is_symlink() or (target.exists() and not target.is_file()):
                raise ValueError("invalid correction target")
            old = target.read_bytes() if target.exists() else None
            actual = hashlib.sha256(old).hexdigest() if old is not None else None
            if actual != expected[name]:
                raise ValueError("correction base hash conflict")
            originals[name] = (
                (old, stat.S_IMODE(target.stat().st_mode)) if old is not None else None
            )
        temps: dict[str, Path] = {}
        made_dirs: list[Path] = []
        applied: list[str] = []
        try:
            for name, content in contents.items():
                target = targets[name]
                missing = []
                parent = target.parent
                while not parent.exists():
                    missing.append(parent)
                    parent = parent.parent
                for directory in reversed(missing):
                    directory.mkdir()
                    made_dirs.append(directory)
                fd, tmp = tempfile.mkstemp(dir=target.parent)
                temps[name] = Path(tmp)
                with os.fdopen(fd, "wb") as fh:
                    fh.write(content)
                orig = originals[name]
                mode = orig[1] if orig else 0o644
                temps[name].chmod(mode | 0o111 if execs[name] else mode & ~0o111)
            for name, target in targets.items():
                if cancel is not None and cancel.is_set():
                    raise InterruptedError("correction cancelled")
                if name in contents:
                    temps[name].replace(target)
                elif target.exists():
                    target.unlink()
                applied.append(name)
            if applied_paths is not None:
                applied_paths.extend(names)
            return True
        except Exception as exc:  # noqa: BLE001 - restore every applied path
            for name in reversed(applied):
                target = targets[name]
                original = originals[name]
                if original is None:
                    target.unlink(missing_ok=True)
                else:
                    target.write_bytes(original[0])
                    target.chmod(original[1])
            _log.warning("[workspace_fetch] could not apply correction: %s", exc)
            return False
        finally:
            for tmp_path in temps.values():
                tmp_path.unlink(missing_ok=True)
            for directory in reversed(made_dirs):
                with contextlib.suppress(OSError):
                    directory.rmdir()
