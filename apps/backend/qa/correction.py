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
from typing import Any

from core.child_env import child_env
from core.git_credentials import authed_push_url
from trusted_plan import _safe_branch

from .assertion_guard import snapshot_test_assertions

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


async def publish_correction(  # noqa: PLR0911, PLR0912 - distinct refusal and retry outcomes
    spec_dir: Path, project_dir: Path, branch: str, paths: list[str] | None = None
) -> bool:
    """Commit a fixed task branch, push it, then report its new head."""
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

    def git(
        *args: str, env: dict[str, str] | None = None, check: bool = True
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(  # noqa: S603
            ["git", *args],  # noqa: S607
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
        git("add", "-A", "--", *(paths if paths is not None else ["."]))
        diff = git(
            "diff", "--no-ext-diff", "--no-textconv", "--cached", "--quiet", check=False
        ).returncode
        if diff == 0:
            return False
        if diff != 1:
            return False
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
        _log.warning("correction commit preparation failed")
        return False
    try:
        git(
            "-c",
            "user.name=AIFactory",
            "-c",
            "user.email=aifactory@localhost",
            "commit",
            "-m",
            "fix: apply TFactory correction",
        )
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
        "assertion_baseline": baseline,
    }
    try:
        (spec_dir / _HANDBACK_RECORD).write_text(json.dumps(record, indent=2))
    except OSError:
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
    record["assertion_baseline"] = snapshot_test_assertions(workspace)
    receipt.write_text(json.dumps(record, indent=2))


async def _run_fixer_bg(spec_dir: Path) -> bool:  # noqa: PLR0912, PLR0915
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
        adopted = False
        if handback:
            from core.contract_trust import trusted_contract

            state, contract, _ = trusted_contract(spec_dir)
            adopted = state == "verified" and bool(
                (contract or {}).get("provenance", {}).get("source_branch")
            )
        if handback and not job_fixer:
            from pfactory.tfactory_client import _build_branch  # noqa: PLC0415

            task_worktree = project_dir / ".aifactory/worktrees/tasks" / spec_dir.name
            if task_worktree.is_dir():
                project_dir = task_worktree
            elif adopted:
                return False
            await asyncio.to_thread(_checkout_handback_branch, spec_dir, project_dir)
        if handback and not job_fixer:
            snapshot_correction_workspace(spec_dir, project_dir)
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
        async with client:
            status, _ = await run_qa_fixer_session(
                client, spec_dir, 0, False, project_dir=project_dir
            )
        fixed = status == "fixed"
        if fixed and handback and not job_fixer:
            from pfactory.tfactory_client import _build_branch  # noqa: PLC0415

            fixed = check_fix_cycle_assertions(spec_dir, project_dir)["ok"]
            if fixed:
                fixed = await publish_correction(
                    spec_dir, project_dir, _build_branch(spec_dir.name, spec_dir)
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
        if not handback or job_fixer or not fixed:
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
    task = asyncio.create_task(_run_fixer_bg(spec_dir))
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
        correlation_key: RFC-0001 key for keyed logging/observability.
        retry: ``True`` skips the stale ``tested_sha`` check (#2178); only the
            rejected-approval retry passes it.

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
