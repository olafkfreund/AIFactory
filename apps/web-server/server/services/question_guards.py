"""Control-plane guards for tasks paused on questions."""

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path

from agents.questions import QID_RE, update_question
from core.file_utils import write_json_atomic
from fastapi import HTTPException

from .task_control import (
    approval_digest,
    control_file_path,
    control_present,
    read_control,
    write_control,
)

APPROVAL_PENDING = "approval question pending: answer it in the portal"
# The pauses a build can stop with; a Job may claim only these (#1984).
REVIEW_PAUSE_REASONS = ("plan_review", "injection_scan", "needs_input")


def paused_reason(control: dict[str, object]) -> str | None:
    reason = control.get("reviewReason")
    if reason in (*REVIEW_PAUSE_REASONS, "approval_rejected"):
        return str(reason)
    return None


def _held_by_record(
    control: dict[str, object], seen: tuple[str, str], *, named_counts: bool
) -> bool | None:
    """What the recorded approval says of this (spec, scan); None: nothing."""
    # approve-plan covers the spec and the warning a person saw, nothing newer.
    if "planApprovedScan" not in control:
        return None
    if (control.get("planApprovedSpec"), control["planApprovedScan"]) != seen:
        return True
    if control.get("planApproved"):
        return False
    # Sent back to review (#2536): the kept record releases only the next plan
    # approval, and only a warning a person named. The build's own gate wants
    # that approval, so everything else is decided as without the record.
    if (
        named_counts
        and control.get("reviewReason") == "plan_review"
        and control.get("planScanNamed") == seen[1]
    ):
        return False
    return None


def scan_held(
    spec_dir: Path, control: dict[str, object], *, at_approval: bool = False
) -> bool:
    """The content scan flagged the task and no approval covers it (#2435).

    Subprocess mode records no scan pause in the control state, and the worktree
    sync strips it from the plan, so this reads the scan's own verdict.
    ``at_approval``: asked for a person approving on the task page or approve-plan.
    """
    verdict = spec_dir / "injection_scan.json"
    repeatable = False
    try:
        result = json.loads(verdict.read_text(encoding="utf-8"))
        if (result["verdict"], result["mode"]) != ("flagged", "on"):
            return False
        # A scanner crash records no content, so two crashes read the same (#2536).
        repeatable = bool(result.get("content"))
    except FileNotFoundError:
        return False
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        pass  # an unreadable verdict may be a flagged one
    spec, scan = approval_digest(spec_dir / "spec.md"), approval_digest(verdict)
    if spec is None or scan is None:
        return True
    held = _held_by_record(
        control, (spec, scan), named_counts=at_approval and repeatable
    )
    if held is not None:
        return held
    if spec == "missing":  # the review hash cannot tell one unread spec from another
        return True
    from review.state import ReviewState  # noqa: PLC0415 - backend path

    state = ReviewState.load(spec_dir)
    # As the build's gate decides: a named approval releases that warning only.
    return not (state.is_approval_valid(spec_dir) and state.releases_scan(scan))


def scan_warning(
    spec_dir: Path, control: dict[str, object]
) -> dict[str, object] | None:
    """What a held task's scan found, for a person to read before approving (#2447).

    ``digest`` is what approve-plan takes to approve exactly this warning.
    """
    if not scan_held(spec_dir, control, at_approval=True):
        return None
    try:
        text = (spec_dir / "injection_scan.json").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return {"findings": [], "digest": None}
    try:
        matched = json.loads(text)["matched"]
        findings = [{"pattern": m["pattern"], "file": m["file"]} for m in matched]
        # The scanner never flags without a finding, or with anything but names.
        if not findings or not all(
            isinstance(value, str) for item in findings for value in item.values()
        ):
            raise TypeError("wrongly shaped verdict")
    except (ValueError, KeyError, TypeError, RecursionError):
        return {"findings": [], "digest": None}  # nothing to show: nothing to approve
    # One read, hashed as ``approval_digest`` does: the list shown is this digest's.
    return {"findings": findings, "digest": hashlib.sha256(text.encode()).hexdigest()}


def held_reason(spec_dir: Path, control: dict[str, object]) -> str | None:
    """``paused_reason``, or the content scan hold the control state cannot show."""
    if reason := paused_reason(control):
        return reason
    return "injection_scan" if scan_held(spec_dir, control) else None


def require_unpaused(spec_dir: Path, *, retry_rejected: bool = False) -> None:
    """Refuse with 409 while the task is paused for a person, or may be.

    ``retry_rejected`` lets a rejected approval through; any other hold counts.
    """
    control = read_control(spec_dir)
    if retry_rejected and approval_rejected(spec_dir):
        control = {**control, "reviewReason": None}
    if reason := held_reason(spec_dir, control):
        raise HTTPException(409, f"task is paused: {reason}")


def _rejected_questions(spec_dir: Path, *, allow_rejected: bool) -> list[str]:
    directory = spec_dir / "questions"
    if directory.is_symlink():
        raise ValueError("invalid questions directory")
    try:
        paths = list(directory.iterdir())
    except FileNotFoundError:
        return []

    rejected = []
    for path in paths:
        if path.suffix != ".json" or not QID_RE.fullmatch(path.stem):
            continue
        if path.is_symlink() or not path.is_file():
            raise ValueError("invalid question file")
        record = json.loads(path.read_text(encoding="utf-8"))
        if (
            not isinstance(record, dict)
            or not isinstance(record.get("needs_approval"), bool)
            or record.get("status") not in ("open", "expired", "answered", "rejected")
        ):
            raise ValueError("invalid question record")
        if record["needs_approval"] and record["status"] in ("open", "expired"):
            raise ValueError("pending approval question")
        if record["status"] == "rejected" and "closed_at" not in record:
            if not allow_rejected:
                raise ValueError("unclosed approval rejection")
            rejected.append(path.stem)
    return rejected


def approval_rejected(spec_dir: Path) -> bool:
    control = read_control(spec_dir)
    return (
        "_migratedFromPlan" not in control
        and control.get("reviewReason") == "approval_rejected"
    )


def approval_blocked(spec_dir: Path, *, retry_rejected: bool = False) -> bool:
    """Check the authored spec, allowing rejection only on a confirmed retry."""
    try:
        rejected = approval_rejected(spec_dir)
        if rejected and not retry_rejected:
            return True
        _rejected_questions(spec_dir, allow_rejected=rejected and retry_rejected)
    except (OSError, ValueError, RecursionError):
        return True
    return False


def require_approval_clear(spec_dir: Path, *, retry_rejected: bool = False) -> None:
    if approval_blocked(spec_dir, retry_rejected=retry_rejected):
        raise HTTPException(status_code=409, detail=APPROVAL_PENDING)


def require_recover_clear(spec_dir: Path) -> None:
    """Recover rebuilds a broken plan, so that damage alone does not stop it."""
    cfile = control_file_path(spec_dir)
    if control_present(cfile, "the task control file cannot be read"):
        require_approval_clear(spec_dir)
        return
    # Without a control file only the approval questions can block.
    try:
        _rejected_questions(spec_dir, allow_rejected=False)
    except (OSError, ValueError, RecursionError) as exc:
        raise HTTPException(status_code=409, detail=APPROVAL_PENDING) from exc


def _clear_review_marker(spec_dir: Path) -> None:
    path = spec_dir / "review_state.json"
    if path.is_symlink():
        raise ValueError("invalid review state file")
    try:
        review = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return
    if isinstance(review, dict) and review.get("reason") in (
        "needs_input",
        "approval_rejected",
    ):
        review.pop("reason")
        review.pop("qid", None)
        write_json_atomic(path, review)


def close_approval_rejection(spec_dir: Path) -> None:
    """Close rejected questions immediately before the validated retry runs."""
    try:
        rejected = approval_rejected(spec_dir)
        qids = _rejected_questions(spec_dir, allow_rejected=rejected)
        if not rejected:
            return
        closed_at = (
            datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
        )
        for qid in qids:
            if (
                update_question(
                    spec_dir,
                    qid,
                    expected_status="rejected",
                    changes={"closed_at": closed_at},
                )
                is None
            ):
                raise ValueError("approval question changed during retry")
        _clear_review_marker(spec_dir)
        write_control(spec_dir, clear_review_reason=True, updated_by="web_user")
    except (OSError, ValueError, KeyError, RecursionError) as exc:
        raise HTTPException(status_code=409, detail=APPROVAL_PENDING) from exc


def guard_task_status(spec_dir: Path, new_status: str | None) -> None:
    if new_status is None:
        return
    control = read_control(spec_dir)
    reason = control.get("reviewReason")
    if (
        "_migratedFromPlan" not in control
        and reason in ("needs_input", "approval_rejected")
        and not new_status == control.get("status") == "human_review"
    ):
        raise HTTPException(status_code=409, detail=f"task is paused: {reason}")
