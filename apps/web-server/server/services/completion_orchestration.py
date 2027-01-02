"""Terminal-completion orchestration — extracted from agent_service.py (#556).

The fire-once terminal-completion side-effects, lifted out of
``AgentService._update_plan_status`` so the gating is isolated and testable.
``run_terminal_completion`` is called once per status update with decoupled
booleans (so this module needs no TaskPhase import -> no circular import with
agent_service):

  - ``is_terminal``  (COMPLETED or FAILED): write the ``.terminal_completion_emitted``
    fire-once marker and emit the RFC-0001 completion event (status=terminal_status).
  - ``is_completed`` (COMPLETED only): write the ``.terminal_side_effects_done``
    fire-once marker and run the TFactory handoff + PR endgame.

A COMPLETED build must show its work first (#1070): see ``_build_wrote_nothing``.

Behaviour is otherwise unchanged from the inlined version; see
tests/test_terminal_completion_characterization.py.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from contextlib import nullcontext
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any

from factory_common.logsafe import sanitize_log
from fastapi import HTTPException

from server.background import spawn
from server.services.review_redrive_service import (
    sync_spec_file_from_worktree,
    worktree_spec_dir,
)

from . import project_settings_store
from .fixer_claim import MAX_FIXER_SECONDS
from .task_control import ControlUnreadableError, write_control
from .task_phase import is_qa_incomplete
from .trusted_contract import handoff_contract
from .trusted_contract_store import lookup


async def _task_has_build(task_id: str) -> bool:
    """A build of the task runs or waits for a slot (#2488)."""
    from .agent_service import get_agent_service  # noqa: PLC0415 - import cycle

    service = get_agent_service()
    # Queued first: a task only moves from queued to running.
    return (
        await service.is_queued_anywhere(task_id)
        or await service.is_running_anywhere(task_id)
        or await service.fixer_works(task_id)  # #2489: a correction's fixer
    )


async def _run_fixer_limited(spec_dir: Path, tree: Path) -> bool:
    """Run the watcher's QA fixer, cancelled when it hangs (#2491).

    Its caller's thread and claim end only after the cancelled agent has closed.
    """
    from qa.correction import _run_fixer_bg  # noqa: PLC0415

    return bool(
        await asyncio.wait_for(_run_fixer_bg(spec_dir, tree=tree), MAX_FIXER_SECONDS)
    )


def _own_worktree(
    spec_dir: Path,
    cwd: str,
    branch: str,
    logger: Any,
    *,
    rebasing: bool = False,
) -> Path | None:
    """``cwd`` when the watcher's fixer may run in it, else None and why (#2515).

    Only the task's own worktree, never the main checkout or a build clone.
    ``rebasing``: HEAD is detached, so the branch is the one being rebased.
    """
    from qa.correction import _git_run, _head  # noqa: PLC0415 - backend path shim

    def on_branch() -> str:
        name = str(_head(tree)[0])
        if name or not rebasing:
            return name
        for state in ("rebase-merge", "rebase-apply"):
            where = _git_run(tree, "rev-parse", "--git-path", f"{state}/head-name")
            head = tree / where.stdout.strip()
            if head.is_file():
                return str(head.read_text()).strip().removeprefix("refs/heads/")
        return ""

    spec_id = spec_dir.name
    tree = spec_dir.parents[1] / "worktrees/tasks" / spec_id
    # Without its own .git, git would answer for the project around it, and a
    # link may lead to the main checkout.
    own = Path(cwd) == tree and not tree.is_symlink() and (tree / ".git").exists()
    if own and on_branch() == branch:
        return tree
    logger.warning(
        "[pr-endgame] no fixer for %s: %s is not the task's worktree on its branch",
        sanitize_log(spec_id),
        sanitize_log(str(cwd)),
    )
    return None


async def _run_watcher_fixer(
    spec_dir: Path,
    tree: Path,
    branch: str,
    logger: Any,
    *,
    rebasing: bool = False,
) -> None:
    """Run the fixer in ``tree``; raise unless it fixed and stayed on the branch."""
    from qa.correction import _git_run, _head, _set_aside  # noqa: PLC0415 - path shim

    def stopped_at() -> str:
        ref = ("rev-parse", "-q", "--verify", "REBASE_HEAD")
        return str(_git_run(tree, *ref).stdout).strip() if rebasing else ""

    def untracked() -> set[str]:
        ls = ("ls-files", "-z", "-o", "--exclude-standard", "--", ".")
        out = str(_git_run(tree, *ls, ":(exclude,glob)**/.env*").stdout)
        return {name for name in out.split("\0") if name}

    spec_id = spec_dir.name
    before, step = _head(tree)[1], stopped_at()
    had = untracked() if rebasing else set()
    try:
        if not await _run_fixer_limited(spec_dir, tree):
            logger.warning(
                "[pr-endgame] the fixer for %s reported no fix; nothing is pushed, see %s",
                sanitize_log(spec_id),
                sanitize_log(str(tree)),
            )
            raise RuntimeError("fixer failed")
        if not _own_worktree(spec_dir, str(tree), branch, logger, rebasing=rebasing):
            raise RuntimeError("fixer left the branch")
        # A fixer that moved the rebase on: a reset would drop replayed commits.
        if stopped_at() != step:
            logger.warning(
                "[pr-endgame] the fixer for %s continued the rebase; nothing is pushed",
                sanitize_log(spec_id),
            )
            raise RuntimeError("fixer continued the rebase")
        # A commit the fixer made in a stopped rebase would replace the replayed one,
        # with its message and author. Keep the changes, let the rebase commit them.
        name, head = _head(tree)
        if (
            rebasing
            and not name
            and head != before
            and _git_run(tree, "reset", "-q", "--soft", before).returncode
        ):
            raise RuntimeError("could not undo the fixer's commit")
    except BaseException:
        if not rebasing:
            _set_aside(spec_dir, tree, spec_id, branch, before)
        raise
    finally:
        # Known to git, so an abort of the rebase drops new files like the other
        # edits, also when the caller refuses a reported fix.
        if rebasing and (added := sorted(untracked() - had)):
            _git_run(tree, "--literal-pathspecs", "add", "-N", "--", *added)


async def _claim_fixer(task_id: str) -> Any:
    """The watcher's claim on the worktree for its own fixer (#2489)."""
    from .agent_service import get_agent_service  # noqa: PLC0415 - import cycle

    return await get_agent_service().claim_fixer(task_id)


def _build_wrote_nothing(
    spec_dir: Path, spec_id: str, backend_path: Path | None, logger: Any
) -> bool:
    """True only when the build DEMONSTRABLY produced no commit (#1070).

    The evidence gate. A build is allowed to report COMPLETED — which the board
    renders as "built, awaiting a person" and which fires the TFactory handoff
    and the PR endgame — only once it can show a commit. Its own subtask
    statuses do not count: #1070 spent 898k tokens, wrote a plan document and no
    source file, exited 0, advanced to human_review and handed TFactory a branch
    identical to main, because nothing on the path ever asked the cheapest
    question there is. (Same principle as the #851 honesty gate, one stage
    earlier: no green checkbox without the thing it claims.)

    Fails OPEN. Only a MEASURED zero blocks; ``None`` means the question could
    not be answered here, and failing a build we merely could not measure would
    be worse than the bug it prevents. The memory tree is fetched first because
    on the packed path the build's commit ledger is still in object storage at
    this point (#1038) — emit_terminal_completion fetches it too, a few lines
    below, but the answer is needed BEFORE the status is decided.
    """
    try:
        if backend_path and str(backend_path) not in sys.path:
            sys.path.insert(0, str(backend_path))
        # Deferred: both live under backend_path, which is only on sys.path
        # from the line above — so mypy cannot resolve them from here either.
        # (``unused-ignore`` too: the cq-ratchet runs mypy with
        # --ignore-missing-imports, where the ignore above is redundant.)
        from core.workspace_fetch import (  # type: ignore[import-not-found,unused-ignore] # noqa: PLC0415
            maybe_fetch_memory,
        )
        from pfactory.tfactory_client import build_commit_count  # noqa: PLC0415

        maybe_fetch_memory(spec_dir, spec_id)
        return bool(build_commit_count(spec_dir, spec_id) == 0)
    except Exception:  # noqa: BLE001 — unmeasurable is not empty
        logger.debug("build-evidence check unavailable", exc_info=True)
        return False


def _qa_did_not_approve(spec_dir: Path) -> bool:
    """True when the plan records a QA run without approval; else False."""
    try:
        plan = json.loads((spec_dir / "implementation_plan.json").read_text())
    except (OSError, ValueError):
        return False
    return is_qa_incomplete(plan)


async def _publish_build(  # noqa: PLR0913 - run_terminal_completion's own inputs
    spec_dir: Path,
    project_path: Path,
    spec_id: str,
    backend_path: Path | None,
    trusted: object,
    logger: Any,
) -> dict[str, Any]:
    """#2518: push the build before its completion event, and name it there.

    Only a task that pushes anyway pushes here: a TFactory hand-over, or a new
    GitHub pull request the QA gate lets through, and only the head it checked.
    A paused
    or held task does not, nor one whose hand-over or endgame already ran.
    Best-effort: the hand-over and the PR endgame push again and report failures.
    """
    adopted: dict[str, Any] | None = None
    named: dict[str, Any] = {}
    try:
        if backend_path and str(backend_path) not in sys.path:
            sys.path.insert(0, str(backend_path))
        # Imported late: the backend is only on the path now, and to avoid cycles.
        from pfactory import (  # type: ignore[import-not-found,unused-ignore] # noqa: PLC0415
            tfactory_client as tf,
        )

        from server.project_registry import org_id_for_path  # noqa: PLC0415

        from . import github_app, qa_gate  # noqa: PLC0415
        from .merger import resolve_task_head  # noqa: PLC0415
        from .pr_endgame import (  # noqa: PLC0415
            _default_runner,
            _is_github,
            _split_repo,
            gather_pr_context,
            is_auto_pr_enabled,
            pause_checked,
            push_branch,
        )
        from .question_guards import held_reason  # noqa: PLC0415
        from .task_control import read_control  # noqa: PLC0415
        from .trusted_contract import (  # noqa: PLC0415
            adopted_handoff,
            handoff_contract,
        )

        adopted = adopted_handoff(spec_dir, trusted)
        free = not held_reason(spec_dir, read_control(spec_dir))
        # An empty build never gets here: it is no longer is_completed (#1070).
        handoff = (
            free
            and not (spec_dir / ".terminal_side_effects_done").exists()
            and tf.wants_auto_handoff(spec_dir)
        )
        # The endgame pushes only for a pull request it opens itself.
        if (
            free
            and not handoff
            and not adopted
            and not (spec_dir / ".pr_endgame_done").exists()
            and is_auto_pr_enabled(project_path)
        ):
            try:
                org = org_id_for_path(project_path)
                with github_app.org_github_token(org):
                    await github_app.warm_org_token(org)
                    ctx = await asyncio.to_thread(
                        gather_pr_context,
                        project_path,
                        spec_dir,
                        spec_id,
                        trusted=trusted,
                    )
                    # The endgame pushes only on GitHub, and only with a repo.
                    if (
                        ctx
                        and not ctx.get("adopted_pr")
                        and _is_github(ctx.get("provider", "github"))
                        and _split_repo(ctx["repo"])
                    ):
                        head = await asyncio.to_thread(
                            resolve_task_head,
                            Path(ctx["worktree"]),
                            ctx["branch"],
                            _default_runner,
                        )
                        # The endgame's own push: never forced, and each of its
                        # commands asks again for a pause or hold.
                        if (
                            head
                            and qa_gate.check(spec_dir, head) is None
                            and await asyncio.to_thread(
                                partial(
                                    push_branch,
                                    worktree=ctx["worktree"],
                                    branch=ctx["branch"],
                                    base=ctx["base"],
                                    expected_head=head,
                                    runner=pause_checked(spec_dir),
                                )
                            )
                        ):
                            named = {"branch": ctx["branch"], "source_sha": head}
            except Exception:  # noqa: BLE001 - a Job's push is still named below
                logger.warning(
                    "auto PR push before the completion event failed for %s",
                    sanitize_log(spec_id),
                    exc_info=True,
                )
        if not named:  # the hand-over's push, or what a build Job already pushed
            # The hand-over keeps the token it pushes with today. Reading a Job's
            # push needs the project's, which may be another installation's.
            with (
                nullcontext()
                if handoff
                else github_app.project_github_token(project_path)
            ):
                named = await asyncio.to_thread(
                    tf.publish_build,
                    spec_dir,
                    spec_id,
                    handoff_contract(spec_dir, trusted),
                    push=handoff,
                    # A pause or hold can land during the upload.
                    held=lambda: held_reason(spec_dir, read_control(spec_dir)),
                )
    except Exception:  # noqa: BLE001 - the event goes out either way
        logger.warning(
            "build not published before the completion event for %s",
            sanitize_log(spec_id),
            exc_info=True,
        )
    if adopted and adopted.get("pr_number"):  # known even if nothing was pushed
        named["pr_number"] = adopted["pr_number"]
    return named


def _sent_event(spec_dir: Path, run_id: str) -> str | None:
    """The event this run has sent, as the marker names it (#2666: per run).

    Only a build without a record accepts a marker that names no run.
    """
    try:
        words = (spec_dir / ".terminal_completion_emitted").read_text().split()
    except OSError:
        return None
    if run_id and words[2:3] != [run_id]:
        return None
    return "".join(words[:1])


def _event_due(spec_dir: Path, run_id: str) -> bool:
    """True while this build's "completed" event has not gone out."""
    sent = _sent_event(spec_dir, run_id)
    return sent is None or sent.endswith((":qa", ":push"))


async def run_terminal_completion(
    *,
    spec_dir: Path,
    project_path: Path,
    spec_id: str,
    task_id: str,
    backend_path: Path | None,
    is_terminal: bool,
    is_completed: bool,
    terminal_status: str,
    logger: Any,
) -> str:
    """Fire-once terminal-completion emission + side-effects (see module docstring).

    Returns the EFFECTIVE terminal status, which is not always the one passed in:
    the evidence gate below downgrades ``completed`` to ``failed`` when the build
    wrote nothing. Callers must record what this decided rather than what they
    asked for, or the plan says "completed" for a build this function already
    ruled failed (#1430).
    """
    try:
        # #1795: fresh settings for this project before the sync pr_endgame reads.
        await project_settings_store.get_settings(project_path)
    except Exception:  # noqa: BLE001 - never break the completion path
        logger.warning(
            "project-settings load failed before terminal completion", exc_info=True
        )

    if (spec_dir / ".terminal_completion_emitted").exists():
        from core.workspace_fetch import (  # noqa: PLC0415 - completion-only import
            maybe_fetch_qa_evidence,
        )

        maybe_fetch_qa_evidence(spec_dir, spec_id)

    from . import branch_delivery  # noqa: PLC0415 - needs the backend path

    run_id = branch_delivery.current_run(spec_dir)
    # #2666: where the build's branch is, delivering it when the Job could not.
    push = await asyncio.to_thread(
        branch_delivery.settle, project_path, spec_dir, spec_id
    )
    if push.state == "none":  # no record of this run: the Job's marker, as before
        from core.workspace_fetch import maybe_fetch_push_failure  # noqa: PLC0415

        if maybe_fetch_push_failure(spec_dir, spec_id):
            push = branch_delivery.from_marker(spec_dir)
    if push.state == "pending":
        # Not known yet, and not a success: the reconcile loop comes back.
        try:
            write_control(
                spec_dir,
                status="in_progress",
                clear_review_reason=True,
                updated_by="branch_delivery",
            )
        except ControlUnreadableError as e:
            logger.error("[AgentService] delivery not recorded: %s", e.detail)
        return "in_progress"
    if push.state == "failed":
        logger.error(
            "[AgentService] branch push failed for %s: %s",
            sanitize_log(spec_id),
            sanitize_log(push.reason),
        )
        try:
            write_control(
                spec_dir,
                status="human_review",
                review_reason="branch_push_failed",
                review_detail=push.reason,
                updated_by="web_server",
            )
        except ControlUnreadableError as e:
            logger.error("[AgentService] push failure not recorded: %s", e.detail)
        is_completed = False
        terminal_status = "failed"  # #2666: CFactory reads human_review as no end

    # #1550: on the co-mount Job path the gate marker is written into the task
    # worktree's spec dir and nothing else brings it home (the packed path's
    # object-store fetch is a no-op here). Copy it before anything reads it --
    # the merger (#1566) runs below. Newer-only and never raises, so a repeat,
    # a retried completion or a missing worktree is a no-op.
    try:
        sync_spec_file_from_worktree(
            spec_dir, worktree_spec_dir(project_path, spec_id), ".trailing_gates_done"
        )
    except Exception:  # noqa: BLE001 - never break the completion path
        logger.debug("gate-marker copy-back failed", exc_info=True)

    # Evidence gate (#1070): a build with nothing to show is a FAILED build, not
    # a review request. Downgrading here covers both build backends at once —
    # the in-pod subprocess path and the kubejob path both finish through this
    # function — and, because it lands before the emit below, the RFC-0001 event,
    # the board status and the TFactory handoff all tell the same true story.
    if is_completed and _build_wrote_nothing(spec_dir, spec_id, backend_path, logger):
        logger.error(
            "[AgentService] %s reported completed with no commit on its branch; "
            "recording it as a failed build instead of a review request, and "
            "skipping the TFactory handoff + PR endgame (#1070)",
            sanitize_log(spec_id),
        )
        is_completed = False
        terminal_status = "failed"
        try:
            # The established needs-attention pair (#287): a failed build is
            # human_review/errors, never human_review/completed. Without this the
            # board keeps reading the agent's own "completed" out of the plan /
            # task_logs the Job pushed back.
            write_control(
                spec_dir,
                status="human_review",
                review_reason="errors",
                updated_by="evidence_gate",
            )
        except Exception:  # noqa: BLE001 — never break the completion path
            logger.debug("evidence-gate control write failed", exc_info=True)

    # QA gate (#2499): the CLI exits 0 when QA does not approve. Same downgrade
    # as above, so the Job path cannot announce or ship a rejected build.
    if is_completed and _qa_did_not_approve(spec_dir):
        is_completed = False
        terminal_status = "failed"
        try:
            write_control(
                spec_dir,
                status="human_review",
                review_reason="qa_rejected",
                updated_by="qa_gate",
            )
        except Exception:  # noqa: BLE001 — never break the completion path
            logger.debug("qa-gate control write failed", exc_info=True)

    _trusted_cache: list[object] = []

    async def _get_trusted() -> object:
        if not _trusted_cache:
            _trusted_cache.append(await lookup(spec_dir))
        return _trusted_cache[0]

    # #2518: the branch is on the remote before the event names it. This awaits,
    # so it stays ahead of the marker check below (two callers, one event).
    published: dict[str, Any] = {}
    if is_terminal and is_completed and _event_due(spec_dir, run_id):
        published = await _publish_build(
            spec_dir,
            project_path,
            spec_id,
            backend_path,
            await _get_trusted(),
            logger,
        )

    if is_terminal:
        _completion_marker = spec_dir / ".terminal_completion_emitted"
        # #2499: fire once, except around a QA rejection or a failed push (#2666):
        # the marker tags that event, so a different end before or after it still
        # reaches CFactory.
        _tag = (
            ":push"
            if push.state == "failed"
            else ":qa"
            if _qa_did_not_approve(spec_dir)
            else ""
        )
        _rejected = bool(_tag)
        _sent = _sent_event(spec_dir, run_id)
        _after = (_sent or "").partition(":")[2]
        _after_rejection = _after in ("qa", "push")
        # The tag stays until "completed" has gone out: an errored run in between
        # must not stop that later approval from being announced.
        if not _tag and _after_rejection and terminal_status != "completed":
            _tag = f":{_after}"
        _mark = f"{terminal_status}{_tag}"
        if _sent is None or (_sent != _mark and (_rejected or _after_rejection)):
            # The marker is written AFTER a confirmed delivery, never before
            # (#1407). Writing it first made it a tombstone: the first failure
            # -- transient or not -- permanently suppressed every later attempt,
            # because the emit only runs when the marker is absent. Six of seven
            # specs carried the marker while CFactory had received two POSTs in
            # 24 hours, one of them a probe. "We tried once" was being recorded
            # as "done", and nothing retried or complained.
            try:
                from .completion import emit_terminal_completion

                project_id = (
                    task_id.split(":", 1)[0] if ":" in task_id else project_path.name
                )
                _extra: dict[str, Any] = {"published": published} if published else {}
                if push.state == "failed":
                    _extra["halt_reason"] = f"branch_push_failed: {push.reason}"
                _event = emit_terminal_completion(
                    spec_dir,
                    task_id=task_id,
                    project_id=project_id,
                    spec_id=spec_id,
                    status=terminal_status,
                    **_extra,
                )
                if _event.get("_delivered", True):
                    try:
                        _completion_marker.write_text(
                            f"{_mark} {datetime.now(UTC).isoformat()} {run_id}"
                        )
                    except OSError as e:
                        logger.warning(
                            "terminal-completion marker write failed for %s; the "
                            "event was delivered and will be re-sent next call: %s",
                            sanitize_log(spec_id),
                            sanitize_log(str(e)),
                        )
                else:
                    # No marker: the next terminal call retries instead of
                    # skipping. CFactory dedups by
                    # (service, correlation_key, status), so a re-send is safe.
                    logger.warning(
                        "completion event for %s was not delivered; leaving no "
                        "marker so the next terminal call retries",
                        sanitize_log(spec_id),
                    )
            except Exception:
                logger.warning(
                    "completion emit failed for %s; no marker written, will retry",
                    sanitize_log(spec_id),
                    exc_info=True,
                )

    # Terminal completion side-effects: hand off to TFactory + run the PR
    # endgame. Gated on COMPLETED only — NOT on emit_events. emit_events
    # controls WS double-emission (Issue #14) and is False on the
    # _monitor_process terminal path, so gating side-effects on it meant
    # they NEVER fired on a real completion (#71). A fire-once marker
    # makes this idempotent across the multiple COMPLETED call paths
    # (lines ~1972 emit_events=True and ~2269 emit_events=False).
    if is_completed:
        _seffx_marker = spec_dir / ".terminal_side_effects_done"
        _endgame_marker = spec_dir / ".pr_endgame_done"

        if not _seffx_marker.exists():
            try:
                _seffx_marker.write_text(datetime.now(UTC).isoformat())
            except OSError as e:
                logger.debug(
                    "terminal-side-effects marker write failed (may re-run next call): %s",
                    sanitize_log(str(e)),
                )

            # #1456: score the REAL diff against the high-risk path table and
            # raise reviewTier BEFORE the handoff below — TFactory picks its VAL
            # floor off the contract this metadata feeds, so a raise landing
            # afterwards would verify at the self-declared rigor. Advisory
            # unless AIFACTORY_PATH_RISK_FLOOR_ENFORCE is on (it then rewrites
            # reviewTier, which both TFactory and the PR endgame already read).
            # Same helper the endgame calls; idempotent, best-effort.
            # #1667: one lookup of the signed record, passed to every merge-path
            # consumer below. A failed read is LOOKUP_FAILED, which holds.
            trusted = await _get_trusted()
            try:
                from .pr_endgame import apply_path_risk_floor  # noqa: PLC0415

                _meta_file = spec_dir / "task_metadata.json"
                _meta = json.loads(_meta_file.read_text())
                apply_path_risk_floor(
                    project_path,
                    spec_dir,
                    spec_id,
                    str(_meta.get("base_branch") or _meta.get("baseBranch") or "main"),
                    _meta.get("reviewTier"),
                    trusted=trusted,
                )
            except Exception:  # noqa: BLE001 — never blocks completion
                logger.debug("path risk floor skipped (best-effort)", exc_info=True)

            # Auto-handover the finished build to TFactory when the task
            # opted in (task_metadata `auto_handover_tfactory`, #496) and
            # TFactory is configured. Best-effort: never blocks completion.
            try:
                if str(backend_path) not in sys.path:
                    sys.path.insert(0, str(backend_path))
                from pfactory.tfactory_client import maybe_auto_handoff_tfactory

                handoff = await maybe_auto_handoff_tfactory(
                    spec_dir,
                    spec_id,
                    contract=handoff_contract(spec_dir, trusted),
                    task_id=task_id,
                )
                if handoff.get("sent"):
                    logger.info(
                        "[AgentService] Auto-handed off %s to TFactory for testing",
                        sanitize_log(spec_id),
                    )
                elif handoff.get("reason") not in (
                    None,
                    "not_requested",
                    "not_configured",
                    "already_sent",
                ):
                    logger.warning(
                        "[AgentService] TFactory auto-handoff for %s did not send: %s",
                        sanitize_log(spec_id),
                        sanitize_log(handoff),
                    )
            except Exception:
                logger.debug(
                    "tfactory auto-handoff failed (best-effort)", exc_info=True
                )

        if not _endgame_marker.exists():
            # PR endgame (#71 Phase 4): on a clean build, optionally open
            # a PR, request a Copilot review, and (only on Copilot's
            # APPROVAL) auto-merge + re-test. Toggled per-project from the
            # Settings UI (auto_pr / auto_merge in .aifactory/.env), env as
            # fallback. Both default OFF; human-stop on changes-requested,
            # no-Copilot-review, or timeout.
            try:
                from server.project_registry import org_id_for_path  # noqa: PLC0415

                from . import github_app, qa_gate  # noqa: PLC0415
                from .merger import resolve_task_head  # noqa: PLC0415
                from .pr_endgame import (
                    _default_runner,
                    _is_gitlab,
                    _pr_head,
                    _split_repo,
                    gather_pr_context,
                    gitlab_mr_head,
                    is_auto_merge_enabled,
                    is_auto_pr_enabled,
                    resolve_pr_reviewer,
                    run_pr_endgame,
                    verdict_from_review_result,
                )

                trusted = await _get_trusted()
                _org = org_id_for_path(project_path)
                with github_app.org_github_token(_org):
                    verified = handoff_contract(spec_dir, trusted)
                    adopted = bool(
                        verified and verified.get("provenance", {}).get("pr_number")
                    )
                    if is_auto_pr_enabled(project_path) or adopted:
                        await github_app.warm_org_token(_org)
                        # Sync git/gh reads: off the loop, so a mint waits in a thread.
                        ctx = await asyncio.to_thread(
                            gather_pr_context,
                            project_path,
                            spec_dir,
                            spec_id,
                            trusted=trusted,
                        )
                        gate_reason = None
                        if ctx:
                            try:
                                fd = os.open(
                                    _endgame_marker,
                                    os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                                    0o600,
                                )
                            except FileExistsError:
                                ctx = None
                            else:
                                os.close(fd)

                        gitlab_head = None
                        if (
                            ctx
                            and ctx.get("adopted_pr")
                            and _is_gitlab(ctx.get("provider", "github"))
                        ):
                            gitlab_head = await gitlab_mr_head(
                                task_id.split(":", 1)[0] if ":" in task_id else "",
                                ctx["repo"],
                                ctx["adopted_pr"],
                            )
                        if ctx:

                            def _check_gate(
                                context: dict[str, Any],
                            ) -> tuple[str | None, str | None]:
                                adopted_pr = context.get("adopted_pr")
                                if adopted_pr and _is_gitlab(
                                    context.get("provider", "github")
                                ):
                                    head = gitlab_head
                                elif adopted_pr:
                                    parts = _split_repo(context.get("repo", ""))
                                    head = (
                                        _pr_head(
                                            parts[0],
                                            parts[1],
                                            adopted_pr,
                                            _default_runner,
                                        )
                                        if parts
                                        else None
                                    )
                                else:
                                    head = resolve_task_head(
                                        Path(context["worktree"]),
                                        context["branch"],
                                        _default_runner,
                                    )
                                return qa_gate.check(spec_dir, head), head

                            gate_reason, checked_head = await asyncio.to_thread(
                                _check_gate, ctx
                            )
                            if gate_reason is not None:
                                _endgame_marker.unlink(missing_ok=True)
                                logger.info(
                                    "[AgentService] PR endgame skipped for %s "
                                    "(QA gate: %s)",
                                    sanitize_log(spec_id),
                                    sanitize_log(gate_reason),
                                )
                                ctx = None
                        if ctx:

                            async def _re_test() -> None:
                                from pfactory.tfactory_client import (
                                    maybe_auto_handoff_tfactory,
                                )

                                await maybe_auto_handoff_tfactory(
                                    spec_dir,
                                    spec_id,
                                    contract=handoff_contract(spec_dir, trusted),
                                    task_id=task_id,
                                )

                            def _re_test_sync() -> None:
                                spawn(_re_test())

                            # Reviewer gating (#71 Phase A). "aifactory" uses
                            # AIFactory's own review engine (Claude/Ollama, no
                            # Copilot credits): on PR-open, trigger the engine
                            # and gate the merge on its stored verdict (GitHub
                            # forbids self-approving the PR we opened).
                            _reviewer = resolve_pr_reviewer(project_path)
                            _proj_id = (
                                task_id.split(":", 1)[0] if ":" in task_id else ""
                            )
                            _review_fn = None
                            _on_pr_opened = None
                            _fix_fn = None
                            _conflict_fixer = None
                            _conflict_ready = None
                            if _reviewer == "aifactory":
                                from . import pr_endgame  # noqa: PLC0415
                                from .pr_data_service import get_pr_data_service
                                from .pr_endgame import ReviewState
                                from .pr_review_service import get_pr_review_service

                                _pr_box: dict = {}
                                _wt = ctx["worktree"]

                                def _on_pr_opened(prn: int) -> None:
                                    _pr_box["pr"] = prn
                                    spawn(
                                        get_pr_review_service().start_review(
                                            _proj_id, prn, project_path
                                        )
                                    )
                                    # Back-fill the PR onto the TFactory verify task so
                                    # its triager posts the verdict to this PR — the
                                    # handoff was sent before the PR existed (#964).
                                    try:
                                        from pfactory.tfactory_client import (
                                            send_pr_attach,
                                        )

                                        spawn(
                                            send_pr_attach(
                                                spec_dir, spec_id, prn, ctx.get("repo")
                                            )
                                        )
                                    except Exception:  # noqa: BLE001 — best-effort
                                        logger.debug(
                                            "tfactory PR-attach failed (best-effort)",
                                            exc_info=True,
                                        )

                                def _review_fn() -> ReviewState:
                                    prn = _pr_box.get("pr")
                                    if not prn:
                                        return ReviewState("pending")
                                    res = get_pr_data_service().get_review(
                                        project_path, prn
                                    )
                                    return verdict_from_review_result(res)

                                def _fix_fn(findings) -> bool:
                                    # Phase B: route review findings to the QA-fixer,
                                    # push the fix to the PR branch, then re-review.
                                    # Runs in a worker thread (no running loop), so
                                    # asyncio.run is safe. Best-effort.
                                    prn = _pr_box.get("pr")
                                    try:
                                        import asyncio as _aio

                                        from qa.correction import (
                                            _head,
                                            _hold_paused,
                                            apply_correction,
                                            environment_refused,
                                            land_correction,
                                        )

                                        tree = _own_worktree(
                                            spec_dir,
                                            _wt,
                                            ctx["branch"],
                                            logger,
                                        )
                                        if tree is None:
                                            return False

                                        md = (
                                            "## Pre-merge review findings (auto-fix)\n\n"
                                            + "\n".join(
                                                f"- [{(f or {}).get('severity', 'note')}] "
                                                f"{(f or {}).get('title') or (f or {}).get('message') or f}"
                                                for f in (findings or [])
                                            )
                                        )

                                        # Run the QA-fixer TO COMPLETION (not the
                                        # default fire-and-forget background task) so
                                        # the fix actually lands BEFORE we push +
                                        # re-review — otherwise we'd re-review the
                                        # un-fixed code and waste the cycle budget.
                                        async def _fixer_to_completion(_spec):
                                            await _run_watcher_fixer(
                                                _spec,
                                                tree,
                                                ctx["branch"],
                                                logger,
                                            )
                                            return {
                                                "status": "qa_fixed",
                                                "completed": True,
                                            }

                                        # A commit a pause held back is only pushed.
                                        unpushed = _pr_box.pop("unpushed", None)
                                        before = unpushed or _head(tree)[1]
                                        if not unpushed:
                                            _aio.run(
                                                apply_correction(
                                                    spec_dir,
                                                    md,
                                                    confirm=True,
                                                    fixer_fn=_fixer_to_completion,
                                                    correlation_key=f"pr-{prn}",
                                                )
                                            )
                                            # What the fixer left uncommitted.
                                            if not land_correction(
                                                spec_dir, tree, push=False
                                            ):
                                                return False
                                        # Also after a pause: the branch may have moved on.
                                        if why := environment_refused(spec_dir, tree):
                                            _hold_paused(
                                                spec_dir,
                                                tree,
                                                ctx["branch"],
                                                before,
                                                why,
                                            )
                                            return False
                                        _pr_box["unpushed"] = before
                                        push = pr_endgame.push_with_lfs(
                                            ["git", "push", "origin", "HEAD"],
                                            "HEAD",
                                            str(_wt),
                                            pr_endgame.pause_checked(spec_dir),
                                        )
                                        del _pr_box["unpushed"]
                                        if not push.ok:
                                            logger.warning(
                                                "[pr-endgame] fix push failed: %s",
                                                push.err[:200],
                                            )
                                            return False
                                        # Re-review the FIXED code and wait for the
                                        # fresh result before returning, so the loop
                                        # doesn't re-read the stale (pre-fix) verdict
                                        # and burn a cycle. Bounded; best-effort.
                                        if prn:
                                            import time as _t

                                            _ds = get_pr_data_service()
                                            _before = (
                                                (
                                                    _ds.get_review(project_path, prn)
                                                    or {}
                                                ).get("data", {})
                                                or {}
                                            ).get("reviewedAt")
                                            _aio.run(
                                                get_pr_review_service().start_review(
                                                    _proj_id, prn, project_path
                                                )
                                            )
                                            for _ in range(40):  # ~6 min cap
                                                _t.sleep(9)
                                                _now = (
                                                    (
                                                        _ds.get_review(
                                                            project_path, prn
                                                        )
                                                        or {}
                                                    ).get("data", {})
                                                    or {}
                                                ).get("reviewedAt")
                                                if _now and _now != _before:
                                                    break
                                        return True
                                    except HTTPException:
                                        raise  # paused: the watcher waits
                                    except Exception:  # noqa: BLE001
                                        logger.debug(
                                            "PR endgame fix_fn failed", exc_info=True
                                        )
                                        return False

                                # The rebase runs before the fixer (#2515).
                                def _conflict_ready() -> bool:
                                    tree = _own_worktree(
                                        spec_dir,
                                        str(_wt),
                                        ctx["branch"],
                                        logger,
                                    )
                                    return tree is not None

                                def _conflict_fixer(conflicted_files, wt) -> bool:
                                    # #543: resolve git conflict markers in-place via
                                    # the QA-fixer. resolve_pr_conflicts owns the
                                    # rebase/add/continue + the orchestrator owns the
                                    # push + re-review, so this only needs to make the
                                    # markers disappear. Verify none remain before
                                    # returning True (the fixer is general-purpose, so
                                    # never blindly trust it resolved them). Runs in a
                                    # worker thread (no loop), so asyncio.run is safe.
                                    from pathlib import Path as _P

                                    try:
                                        import asyncio as _aio

                                        from qa.correction import (
                                            apply_correction,
                                        )

                                        tree = _own_worktree(
                                            spec_dir,
                                            wt,
                                            ctx["branch"],
                                            logger,
                                            rebasing=True,
                                        )
                                        if tree is None:
                                            return False

                                        md = (
                                            "## Auto-resolve merge conflicts\n\n"
                                            "Resolve the git conflict markers "
                                            "(<<<<<<<, =======, >>>>>>>) in these "
                                            "files, keeping BOTH sides' intent where "
                                            "possible. The result must contain NO "
                                            "conflict markers. Do not run "
                                            "git rebase --continue or --abort; "
                                            "the server does that:\n"
                                            + "\n".join(
                                                f"- {f}" for f in conflicted_files
                                            )
                                        )

                                        async def _fixer_to_completion(_spec):
                                            await _run_watcher_fixer(
                                                _spec,
                                                tree,
                                                ctx["branch"],
                                                logger,
                                                rebasing=True,
                                            )
                                            return {
                                                "status": "qa_fixed",
                                                "completed": True,
                                            }

                                        _aio.run(
                                            apply_correction(
                                                spec_dir,
                                                md,
                                                confirm=True,
                                                fixer_fn=_fixer_to_completion,
                                                correlation_key=f"pr-conflict-{spec_id}",
                                            )
                                        )
                                    except Exception:  # noqa: BLE001
                                        logger.debug(
                                            "PR endgame conflict_fixer failed",
                                            exc_info=True,
                                        )
                                        return False
                                    # Only report resolved if NO markers remain.
                                    for rel in conflicted_files:
                                        try:
                                            txt = (_P(wt) / rel).read_text()
                                        except OSError:
                                            return False
                                        if (
                                            "<<<<<<<" in txt
                                            or ">>>>>>>" in txt
                                            or "\n=======\n" in txt
                                        ):
                                            return False
                                    return True

                            endgame = await run_pr_endgame(
                                spec_dir=spec_dir,
                                spec_id=spec_id,
                                trusted=trusted,
                                worktree=ctx["worktree"],
                                branch=ctx["branch"],
                                expected_head=checked_head,
                                base=ctx["base"],
                                repo=ctx["repo"],
                                # RFC-0020 3.5: the tenant's declared host. The
                                # endgame: GitLab gets its own draft-MR path;
                                # other hosts are refused.
                                provider=ctx.get("provider", "github"),
                                auto_merge=is_auto_merge_enabled(project_path),
                                # RFC-0011 tier (#1158) — read by
                                # gather_pr_context from the same
                                # task_metadata.json it reads the base from.
                                review_tier=ctx.get("review_tier"),
                                # #1456 advisory rollout: what the CHANGED PATHS
                                # say the tier should be, noted on the PR for the
                                # human even while it may not withhold the merge.
                                review_tier_floor=ctx.get("review_tier_floor"),
                                reviewer=_reviewer,
                                review_fn=_review_fn,
                                fix_fn=_fix_fn,
                                conflict_fixer=_conflict_fixer,
                                conflict_ready=_conflict_ready,
                                busy=lambda: _task_has_build(task_id),
                                claim=lambda: _claim_fixer(task_id),
                                on_pr_opened=_on_pr_opened,
                                re_test=_re_test_sync,
                                project_id=_proj_id or None,
                                adopted_pr=ctx.get("adopted_pr"),
                            )
                            if endgame.get("reason") == "paused":
                                _endgame_marker.unlink(missing_ok=True)
                            logger.info(
                                f"[AgentService] PR endgame for {sanitize_log(spec_id)} "
                                f"(reviewer={sanitize_log(_reviewer)}): {sanitize_log(endgame)}"
                            )
                        elif gate_reason is None:
                            logger.info(
                                "[AgentService] PR endgame skipped for %s "
                                "(no worktree branch / repo)",
                                sanitize_log(spec_id),
                            )
            except Exception:
                logger.debug("PR endgame failed (best-effort)", exc_info=True)

        # Factory#2586: land the work even when the endgame did not run
        # (no clean-build context). A build QA did not approve is not completed
        # and so does not get here (#2499). The merger is idempotent,
        # so after an endgame PR it only sees `already_open` and records
        # `awaiting_merge`; otherwise it pushes the branch and opens the
        # PR. Runs after the endgame on purpose, never instead of it.
        try:
            from .merger import process_one  # noqa: PLC0415

            landed = await asyncio.to_thread(
                process_one,
                task_id.split(":", 1)[0] if ":" in task_id else project_path.name,
                project_path,
                spec_dir,
            )
            logger.info(
                "[AgentService] merger for %s: %s",
                sanitize_log(spec_id),
                sanitize_log(landed),
            )
        except Exception:  # noqa: BLE001 - landing never breaks completion
            logger.debug("merger landing failed (best-effort)", exc_info=True)
    return terminal_status
