"""Control-plane state store for tasks (Issue #259).

Board column / task status and review status (``reviewReason``) are
*control-plane* state: they are set by humans (kanban drag-drop, plan
approval) and by the web-server's own orchestration (phase->status
mapping at terminal checkpoints). They are NOT agent artifacts.

Historically this state lived inside ``implementation_plan.json`` — the
same file the agent rewrites in its isolated worktree. Every worktree
sync therefore risked clobbering human/system control state, which is
why ``agent_service._sync_worktree_files`` grew a fragile
"merge-during-copy" workaround that preserved ``status`` /
``reviewReason`` and fell back to a raw copy on any error.

This module gives control-plane state a dedicated home —
``.aifactory/specs/<id>/task_control.json`` — that:

  * is written ONLY by the web-server (never by agents),
  * is NEVER part of any worktree sync file list, so an agent's
    worktree copy can no longer reset it,
  * is written atomically (tmp file + ``os.replace``) so a crash
    mid-write can't leave a half-written control file,
  * carries a read-time migration: when the dedicated file is absent
    but a legacy ``implementation_plan.json`` already holds ``status``
    / ``reviewReason``, those are surfaced so existing specs keep
    working without a data migration step.

The store is intentionally tiny and dependency-free so it can be
imported from both route handlers and the agent service.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from factory_common.logsafe import sanitize_log
from fastapi import HTTPException

logger = logging.getLogger(__name__)

# Dedicated control-plane file name. Lives alongside implementation_plan.json
# in the *main* spec dir, and is deliberately excluded from every worktree
# sync file list so agents can never write or overwrite it.
CONTROL_FILE_NAME = "task_control.json"

# The control-plane fields that this store owns. These are the fields that
# must be stripped from any agent-synced artifact so a worktree copy can't
# reset them.
CONTROL_FIELDS = ("status", "reviewReason")
_PLAN_APPROVAL_KEYS = (
    "planApproved",
    "planApprovedBy",
    "planApprovedAt",
    "planApprovedSpec",
    "planApprovedScan",
    "planScanNamed",
)


class ControlUnreadableError(HTTPException):
    """The pause state cannot be read, so it may be a pause (#2376): 409."""

    def __init__(self, detail: str) -> None:
        super().__init__(409, detail)


def control_file_path(spec_dir: Path) -> Path:
    """Return the path to the control-plane file for a spec dir."""
    return spec_dir / CONTROL_FILE_NAME


def control_present(path: Path, detail: str) -> bool:
    """Whether ``path`` has a directory entry; a dangling link counts.

    Only a confirmed missing entry is absent. A lookup that fails otherwise
    could be hiding a pause, so it raises :class:`ControlUnreadableError`.
    """
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    except OSError as e:
        logger.warning(
            "[task_control] Cannot look up %s: %s",
            sanitize_log(path),
            type(e).__name__,
        )
        raise ControlUnreadableError(detail) from e
    return True


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def read_control(spec_dir: Path) -> dict[str, Any]:
    """Read the control-plane state for a spec.

    Raises :class:`ControlUnreadableError` when the control file, or without
    one the legacy plan, is present but cannot be read as a JSON object.

    Returns a dict that may contain ``status``, ``reviewReason``,
    ``updatedAt`` and ``updatedBy``. Returns an empty dict when there is
    no control state to surface.

    Read-time migration: if ``task_control.json`` is absent, fall back to
    any ``status`` / ``reviewReason`` already persisted in the legacy
    ``implementation_plan.json`` so pre-#259 specs keep their human/system
    state. The fallback is read-only — it does not write the new file
    (callers that mutate control state will create it on next write).
    """
    cfile = control_file_path(spec_dir)
    detail = "the task control file cannot be read"
    if control_present(cfile, detail):
        return _read_object(cfile, detail)

    # Backward-compat read-time migration from implementation_plan.json.
    legacy = spec_dir / "implementation_plan.json"
    detail = "the task plan file cannot be read"
    if control_present(legacy, detail):
        plan = _read_object(legacy, detail)
        migrated = {f: plan[f] for f in CONTROL_FIELDS if plan.get(f) is not None}
        if migrated:
            migrated["_migratedFromPlan"] = True
            return migrated

    return {}


def _read_object(path: Path, detail: str) -> dict[str, Any]:
    """The JSON object in ``path``, else :class:`ControlUnreadableError`."""
    try:
        data = json.loads(path.read_text())
        if not isinstance(data, dict):
            raise ValueError("not a JSON object")
    except (OSError, ValueError, RecursionError) as e:
        logger.warning(
            "[task_control] Cannot read %s: %s: %s",
            sanitize_log(path),
            type(e).__name__,
            sanitize_log(e),
        )
        if path.name != CONTROL_FILE_NAME:
            # Where to look (#1069). Parse errors only: an OSError names a full path.
            where = f": {e}" if isinstance(e, ValueError) else ""
            detail = f"{detail} ({path.name}{where})"
        raise ControlUnreadableError(detail) from e
    return data


def write_control(  # noqa: PLR0913 - keyword-only fields of one control record
    spec_dir: Path,
    *,
    status: str | None = None,
    review_reason: str | None = None,
    clear_review_reason: bool = False,
    review_detail: str | None = None,
    updated_by: str = "web_server",
) -> dict[str, Any]:
    """Atomically persist control-plane state for a spec.

    Only the web-server should ever call this. The write merges over any
    existing control state so partial updates (status-only, or
    reviewReason-only) are safe.

    Args:
        spec_dir: The *main* spec dir (never a worktree dir).
        status: New board column / task status. ``None`` leaves it
            unchanged.
        review_reason: New review reason. ``None`` leaves it unchanged
            unless ``clear_review_reason`` is set.
        clear_review_reason: When True, explicitly removes ``reviewReason``
            (used when moving a task out of a human-review column).
        review_detail: One sentence explaining ``review_reason``, stored as
            ``reviewDetail``. A write that sets or clears the reason replaces
            the old detail with this one (or drops it when ``None``).
        (Writing ``review_reason="plan_review"`` also removes the plan approval,
        so every return-to-planning path clears it in one place, #1922. The
        hashes of the spec and scan verdict a person approved stay, #2536.)
        updated_by: Audit tag for who/what made the change.

    Returns the full control-state dict that was written.
    """
    spec_dir.mkdir(parents=True, exist_ok=True)

    try:
        current = read_control(spec_dir)
    except ControlUnreadableError:
        # "done"/"cancelled" record that the task is over, so no pause is left to
        # protect; an agent can break the plan before a control file exists.
        cfile = control_file_path(spec_dir)
        if status not in ("done", "cancelled") or control_present(
            cfile, "the task control file cannot be read"
        ):
            raise
        current = {}
    # Drop the migration marker so it never gets persisted.
    current.pop("_migratedFromPlan", None)

    if status is not None:
        current["status"] = status
    if clear_review_reason:
        current.pop("reviewReason", None)
        current.pop("reviewDetail", None)
    elif review_reason is not None:
        current["reviewReason"] = review_reason
        if review_detail is None:
            current.pop("reviewDetail", None)
        else:
            current["reviewDetail"] = review_detail

    if review_reason == "plan_review":
        # Not planApprovedSpec/Scan: without them scan_held falls back to the
        # review approval, which does not see the scan verdict (#2536).
        for key in ("planApproved", "planApprovedBy", "planApprovedAt"):
            current.pop(key, None)

    if updated_by == "web_user":
        current.pop("delegation", None)  # a person took over (#2422)
    current["updatedAt"] = _now_iso()
    current["updatedBy"] = updated_by

    _atomic_write_json(control_file_path(spec_dir), current)
    return current


def approval_digest(path: Path) -> str | None:
    """Hash of a file a person's approval covered: spec.md or the scan verdict.

    ``"missing"`` when there is no file; None, which matches nothing, when it
    cannot be read as text.
    """
    try:
        return hashlib.sha256(path.read_text(encoding="utf-8").encode()).hexdigest()
    except FileNotFoundError:
        return "missing"
    except (OSError, UnicodeDecodeError):
        return None


def record_plan_approval(
    spec_dir: Path, approved_by: str, scan: str | None = "", *, named: bool = False
) -> dict[str, Any]:
    """Record a human plan approval (#1922). Only the web-server calls this.

    Out of reach of kubejob build agents. NOT of in-pod agents (subprocess
    builds, spec creation): they share the server's uid and can write this file
    (#1932). The approval survives plan edits during coding (subtask status
    updates) and is cleared by reject-plan or any ``plan_review`` write, which
    keeps ``planApprovedSpec`` and ``planApprovedScan`` (#2536).

    ``scan`` is the verdict digest the caller checked; ``""`` reads it now.
    ``named``: a person named that warning; a later approval keeps the note.
    """
    current = read_control(spec_dir)
    current.pop("_migratedFromPlan", None)
    now = _now_iso()
    current.update(
        planApproved=True,
        planApprovedBy=approved_by,
        planApprovedAt=now,
        planApprovedSpec=approval_digest(spec_dir / "spec.md"),
        planApprovedScan=approval_digest(spec_dir / "injection_scan.json")
        if scan == ""
        else scan,
        updatedAt=now,
        updatedBy=approved_by,
    )
    if named:
        current["planScanNamed"] = current["planApprovedScan"]
    _atomic_write_json(control_file_path(spec_dir), current)
    return current


def clear_plan_approval(spec_dir: Path) -> None:
    """Remove any recorded plan approval."""
    current = read_control(spec_dir)
    current.pop("_migratedFromPlan", None)
    if any(k in current for k in _PLAN_APPROVAL_KEYS):
        for key in _PLAN_APPROVAL_KEYS:
            current.pop(key, None)
        _atomic_write_json(control_file_path(spec_dir), current)


def record_planning_only(spec_dir: Path, planning_only: bool) -> None:
    """Note whether the build being started only plans (#2408).

    A Job ends long after its start, maybe after a portal restart. A task that
    never had a planning-only run gets no write.
    """
    current = read_control(spec_dir)
    marker = current.get("delegation")
    if bool(current.get("planningOnly")) == planning_only and not marker:
        return
    current.pop("_migratedFromPlan", None)
    current["planningOnly"] = planning_only
    if marker and planning_only:
        marker.pop("startedAt", None)  # set again once the Job is dispatched
    elif marker:
        del current["delegation"]  # a build replaces the delegation
    _atomic_write_json(control_file_path(spec_dir), current)


def start_planner_clock(spec_dir: Path) -> None:
    """The delegated planning Job was dispatched: its time limit starts (#2422)."""
    current = read_control(spec_dir)
    marker = current.get("delegation")
    if not isinstance(marker, dict):
        return
    current.pop("_migratedFromPlan", None)
    marker["startedAt"] = _now_iso()
    _atomic_write_json(control_file_path(spec_dir), current)


def record_delegation(spec_dir: Path, issue_number: int) -> None:
    """Note that ``issue_number`` is delegated when the planning Job ends (#2422)."""
    current = read_control(spec_dir)
    current.pop("_migratedFromPlan", None)
    current["delegation"] = {**(current.get("delegation") or {}), "issue": issue_number}
    spec_dir.mkdir(parents=True, exist_ok=True)
    _atomic_write_json(control_file_path(spec_dir), current)


def claim_delegation(spec_dir: Path) -> dict[str, Any] | None:
    """Take the pending delegation, so that only one caller acts on it."""
    current = read_control(spec_dir)
    marker = current.pop("delegation", None)
    if not isinstance(marker, dict):
        return None
    current.pop("_migratedFromPlan", None)
    _atomic_write_json(control_file_path(spec_dir), current)
    return marker


def strip_control_fields(plan: dict[str, Any]) -> dict[str, Any]:
    """Remove control-plane fields from an agent artifact dict in place.

    Used on the worktree-sync path: the agent's ``implementation_plan.json``
    may carry stale ``status`` / ``reviewReason`` values (or none at all),
    and we must never let those land in the main spec's plan file where the
    reader might pick them up over the dedicated control store.
    """
    for field in CONTROL_FIELDS:
        plan.pop(field, None)
    return plan


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    """Write JSON atomically: tmp file in the same dir + ``os.replace``.

    Writing to a temp file in the same directory and then replacing the
    target guarantees readers never observe a partially written file, and
    that a crash mid-write leaves the previous good file intact.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent),
        prefix=f".{path.name}.",
        suffix=".tmp",
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    except Exception:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise
