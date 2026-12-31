"""PR endgame orchestrator (#71 Phase 4).

On a clean, QA-passed AIFactory build this optionally drives the finish line:

  1. push the worktree branch + open a PR            (gated by AIFACTORY_AUTO_PR)
  2. request a GitHub Copilot review on that PR
  3. watch (bounded) for Copilot's review verdict
  4. on APPROVED, merge it                          (gated by AIFACTORY_AUTO_MERGE)
  5. re-run TFactory against the merged result

Human-stop is the default safety: on CHANGES_REQUESTED, a review timeout, or a
merge conflict the PR is LEFT OPEN for a person — nothing is force-merged. Both
flags default OFF, so this module is completely inert until explicitly enabled.

Every git/gh interaction goes through an injectable ``runner`` so the whole
chain is unit-testable without git, gh, or the network.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import stat
import subprocess
import tempfile
import time
import urllib.parse
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any, cast

from factory_common.logsafe import sanitize_log

from server.services import github_app, project_settings_store, scope_check
from server.services.build_backend import task_repo_dir
from server.services.fixer_claim import FixerClaim
from server.services.project_workspace_service import _git_askpass_env
from server.services.task_branch import resolve_task_branch
from server.utils.subprocess_env import (
    child_env,
    lfs_upload,
    merge_driver_pins,
    project_github_env,
)

# subprocess_env above puts apps/backend on sys.path.
# isort: split
from core.commit_trailers import trailer_block, trailers_enabled
from fastapi import HTTPException

from server.error_ref import client_error
from server.services.question_guards import require_unpaused

logger = logging.getLogger(__name__)

# Copilot's code-review reviewer slug (GitHub's automated PR reviewer). Requesting
# it is best-effort — a human can always review if the slug/rollout differs.
COPILOT_REVIEWER = "copilot-pull-request-reviewer[bot]"

# Strong references to the background verdict-watchers. asyncio keeps only a weak
# reference to a running task, so without this set the watcher can be collected
# mid-flight and the endgame stops with no error anywhere.
_BACKGROUND_TASKS: set[asyncio.Task[Any]] = set()

# How long to wait for Copilot's verdict before handing back to a human.
_POLL_INTERVAL_SECONDS = 30
_MAX_POLL_MINUTES = 20


@dataclass
class CmdResult:
    rc: int
    out: str
    err: str

    @property
    def ok(self) -> bool:
        return self.rc == 0

    # The names retry_network reads (#2653).
    @property
    def returncode(self) -> int:
        return self.rc

    @property
    def stderr(self) -> str:
        return self.err


Runner = Callable[[list[str], "str | None"], CmdResult]


def _default_runner(
    argv: list[str],
    cwd: str | None = None,
    timeout: float = 120,
    before_run: Callable[[], None] | None = None,
) -> CmdResult:
    with project_github_env(cwd, child_env()) as env:
        if before_run is not None:
            before_run()
        p = subprocess.run(
            argv,
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
        )
    return CmdResult(p.returncode, p.stdout.strip(), p.stderr.strip())


def pause_checked(spec_dir: Path, runner: Runner = _default_runner) -> Runner:
    """A runner that refuses (409) to run while the task is paused (#2385)."""
    check = partial(require_unpaused, spec_dir)
    if runner is _default_runner:
        return partial(_default_runner, before_run=check)

    def run(argv: list[str], cwd: str | None = None) -> CmdResult:
        check()
        return runner(argv, cwd)

    return run


def _paused(spec_dir: Path | None) -> bool:
    if spec_dir is None:
        return False
    try:
        require_unpaused(spec_dir)
    except HTTPException:
        return True
    return False


def push_with_lfs(
    push_argv: list[str], ref: str, cwd: str, runner: Runner = _default_runner
) -> CmdResult:
    """Gate LFS upload on attributes, then run ``push_argv`` (#1690, #1721).

    Hooks are off (#1680) so git-lfs's pre-push no longer uploads. The upload
    is best-effort: a failure is logged and the push goes ahead. Only the
    safety-net refusal (no supported endpoint) is returned without pushing.
    """

    def run(argv: list[str], timeout: int) -> tuple[int, str, str]:
        r = (
            cast(Callable[..., CmdResult], runner)(argv, cwd, timeout)
            if getattr(runner, "func", runner) is _default_runner
            else runner(argv, cwd)
        )
        return r.rc, r.out, r.err

    err = lfs_upload(run, ref)
    if err:
        return CmdResult(1, "", err)
    return runner(push_argv, cwd)


# ---------------------------------------------------------------------------
# Flag gates — both default OFF
# ---------------------------------------------------------------------------

_TRUTHY = {"1", "true", "yes", "on"}


def _project_env(project_path: Path | None, key: str) -> str | None:
    """Read ``key`` from a project's in-process settings snapshot (#1795).

    Async entry points populate ``project_settings_store._SNAPSHOT`` from the
    ``project_settings`` database table before invoking ``pr_endgame``. Returns
    ``None`` when ``project_path`` is ``None`` or the key is unset, so the
    caller can fall back to the global env.
    """
    if project_path is None:
        return None
    return project_settings_store.cached_setting(project_path, key)


def _flag(key: str, project_path: Path | None) -> bool:
    """Resolve a boolean flag: per-project setting (Settings UI) wins, else the
    global env var (deployment default). Both default OFF."""
    pv = _project_env(project_path, key)
    if pv is not None:
        return pv.strip().lower() in _TRUTHY
    return os.environ.get(key, "").strip().lower() in _TRUTHY


def is_auto_pr_enabled(project_path: Path | None = None) -> bool:
    return _flag("AIFACTORY_AUTO_PR", project_path)


def is_auto_merge_enabled(project_path: Path | None = None) -> bool:
    # #1795: settings never loaded (DB down since start) -> hold, don't use defaults
    if project_path is not None and not project_settings_store.is_loaded(project_path):
        logger.info("[pr-endgame] auto_merge off: project settings not loaded (#2248)")
        return False
    enabled = _flag("AIFACTORY_AUTO_MERGE", project_path)
    if not enabled:
        # #2248: says where "off" came from, never the value itself.
        logger.info(
            "[pr-endgame] auto_merge off: source=%s",
            "env"
            if _project_env(project_path, "AIFACTORY_AUTO_MERGE") is None
            else "project",
        )
    return enabled


def is_graphiti_enabled(project_path: Path | None = None) -> bool:
    """Is Graphiti memory on FOR THIS PROJECT? (#1210)

    Lives beside the other two flag readers rather than in the route, so the
    Settings-UI value and the deployment default are resolved by the same rule
    everywhere. `routes/context.py` reported `memoryStatus.enabled: True` for
    every project while computing this and discarding it.
    """
    return _flag("GRAPHITI_ENABLED", project_path)


def review_tier_of(meta: object) -> str | None:
    """The RFC-0011 ``reviewTier`` from an already-read task_metadata (#1158).

    Written by ``intake.build_execution_block`` (low -> auto, medium -> async,
    hard -> blocking) and carried into ``task_metadata.json`` by
    ``trusted_plan._EXECUTION_TO_METADATA``. Until now nothing read it back --
    it was contract surface that read as implemented.

    Takes the parsed metadata rather than a directory ON PURPOSE.
    ``gather_pr_context`` already reads that file for ``base_branch``, so
    threading the tier out of the same read means this feature opens no second
    filesystem path built from a request-supplied spec id -- there is nothing
    new for a traversal to get into.

    None for anything that is not a non-blank string, which every caller treats
    as "no opinion".
    """
    if not isinstance(meta, dict):
        return None
    tier = meta.get("reviewTier")
    return tier if isinstance(tier, str) and tier.strip() else None


# Maps a tier onto a LITERAL for the log line. reviewTier comes off disk, and
# interpolating file content into a log record lets a crafted value forge log
# entries (py/log-injection). Returning a constant from this table rather than
# the input itself means nothing from the file ever reaches the log -- a
# `fullmatch` guard would harden it but still return the tainted string, which
# hardens the code without clearing the finding.
_TIER_LOG_LABEL: dict[str, str] = {
    "auto": "auto",
    "async": "async",
    "blocking": "blocking",
    "low": "low",
    "medium": "medium",
    "hard": "hard",
}


def _describe_tier(tier: str | None) -> str:
    """A constant describing the tier, safe to put in a log record."""
    if tier is None:
        return "none"
    return _TIER_LOG_LABEL.get(tier.strip().lower(), "unrecognised")


# The raise is ADVISORY until this is on: it is logged and noted on the PR, but
# the tier that actually gates the merge (and reaches TFactory via
# task_metadata) is left alone. Same rollout shape as `quality_gate`'s
# enabled=False and TFACTORY_PR_STATUS's dry-run -- the path runs on every build
# so the evidence is real, without changing an outcome until an operator says so.
PATH_RISK_FLOOR_ENV = "AIFACTORY_PATH_RISK_FLOOR_ENFORCE"

# What the advisory line says. A CONSTANT prefix, and the tiers themselves go
# through _describe_tier, so nothing read off disk reaches a log record or the
# PR body (py/log-injection -- see _TIER_LOG_LABEL).
PATH_RISK_FLOOR_NOTE = "path-derived risk floor raises reviewTier"


def path_floor_enforced(project_path: Path | None = None) -> bool:
    """Whether the path-derived floor may actually change the merge decision."""
    return _flag(PATH_RISK_FLOOR_ENV, project_path)


def apply_path_risk_floor(  # noqa: PLR0913 - trusted is the required #1667 keyword
    project_path: Path,
    spec_dir: Path,
    spec_id: str,
    base: str,
    tier: str | None,
    *,
    trusted: object,
) -> tuple[str | None, str | None]:
    """Raise *tier* to the floor this task's REAL diff + deployment block demand.

    Returns ``(effective_tier, floor)``. ``floor`` is None when nothing raised
    the tier, so the caller can tell "no floor" from "floored to the same tier".

    Two dark paths meet here (#1456): ``merge_policy.floor_from_paths`` scores
    the actual ``git diff`` against ``review_tier.HIGH_RISK_PATTERNS``, and the
    RFC-0013 ``deployment_block_reasons`` overlay is consulted for the first
    time outside its own tests. Both may only ever TIGHTEN.

    The diff is read through ``cli.workspace_commands._get_changed_files_from_git``
    -- the one differ that already handles the #1089 pushed-ref case -- rather
    than a second implementation that would disagree with it.

    Best-effort: a diff or contract we could not read leaves the tier untouched.
    A measurement that did not happen must never raise a tier, and must never
    break the endgame.
    """
    try:
        from cli.workspace_commands import (  # type: ignore[import-not-found,unused-ignore] # noqa: PLC0415
            _get_changed_files_from_git,
        )
        from merge.merge_policy import (  # type: ignore[import-not-found,unused-ignore] # noqa: PLC0415
            deployment_block_reasons,
            floor_from_paths,
            raise_review_tier,
        )

        from server.services.trusted_contract import (  # noqa: PLC0415
            resolve_contract,
        )
    except ImportError:
        # Fail CLOSED. This block imports the ONLY thing that scores the diff
        # for auth/secrets/migrations/infra/CI risk; if it is not importable the
        # classifier did not run, and "we did not look" is not "we looked and it
        # was fine". Returning the tier untouched silently deleted the floor for
        # every change on a box where the backend package was not on sys.path.
        logger.warning(
            "[pr-endgame] merge policy unavailable; path risk floor fails CLOSED"
        )
        return _path_risk_floor_closed(project_path, spec_dir, spec_id, tier)

    floor = "auto"
    try:
        # origin/<base>: the build pushed its branch, and the differ resolves
        # that pushed ref against the PROJECT repo (#1089), where the local
        # base branch may be stale or checked out elsewhere.
        changed = _get_changed_files_from_git(
            task_repo_dir(project_path, spec_id) or project_path,
            f"origin/{base}",
            project_path,
            spec_id,
        )
        floor = floor_from_paths(changed)
    except Exception:  # noqa: BLE001 - never break the endgame over a diff
        logger.debug("[pr-endgame] path risk floor: diff unreadable", exc_info=True)
    try:
        state, contract = resolve_contract(spec_dir, trusted)
        deployment = contract.get("deployment")
        # ci-green is checked against measured CI at merge time; no CI exists yet (#2248).
        if state == "hold" or deployment_block_reasons(
            deployment, satisfied_gates=(CI_GREEN_GATE,)
        ):
            floor = "blocking"
    except Exception:  # noqa: BLE001 - same: an unreadable contract adds nothing
        logger.debug("[pr-endgame] path risk floor: contract unreadable", exc_info=True)

    raised = raise_review_tier(tier, floor)
    if raised == tier:
        return tier, None
    logger.info(
        "[pr-endgame] %s: %s %s -> %s (enforced=%s)",
        sanitize_log(spec_id),
        PATH_RISK_FLOOR_NOTE,
        sanitize_log(_describe_tier(tier)),
        sanitize_log(_describe_tier(raised)),
        path_floor_enforced(project_path),
    )
    if not path_floor_enforced(project_path):
        # Advisory: record the finding for the audit trail, leave reviewTier --
        # the field the merge gate and TFactory's VAL floor both read -- alone.
        _record_path_risk_floor(spec_dir, raised, enforced=False)
        return tier, raised
    # Enforcing: reviewTier is rewritten in place, so the raise reaches BOTH the
    # merge gate below and TFactory (which picks its VAL floor off the contract
    # this metadata feeds) without a second consumer to keep in step.
    _record_path_risk_floor(spec_dir, raised, enforced=True)
    return raised, raised


def _path_risk_floor_closed(
    project_path: Path,
    spec_dir: Path,
    spec_id: str,
    tier: str | None,
) -> tuple[str | None, str | None]:
    """The floor we could not measure, applied CLOSED (``blocking``).

    ``blocking`` is the top bucket, so raising to it is always the stricter
    choice and never lowers a tier. The advisory/enforcing rollout flag is still
    honoured -- an operator who has not switched the floor on still only gets
    the note, exactly as for a measured floor.
    """
    logger.info(
        "[pr-endgame] %s: %s unmeasurable -> blocking (enforced=%s)",
        sanitize_log(spec_id),
        PATH_RISK_FLOOR_NOTE,
        path_floor_enforced(project_path),
    )
    if not path_floor_enforced(project_path):
        _record_path_risk_floor(spec_dir, "blocking", enforced=False)
        return tier, "blocking"
    _record_path_risk_floor(spec_dir, "blocking", enforced=True)
    return "blocking", "blocking"


def _record_path_risk_floor(spec_dir: Path, floor: str, *, enforced: bool) -> None:
    """Persist the floor onto task_metadata.json. Best-effort, never raises."""
    meta_file = Path(spec_dir) / "task_metadata.json"
    try:
        meta = json.loads(meta_file.read_text())
        if not isinstance(meta, dict):
            return
        meta["pathRiskFloor"] = floor
        if enforced:
            meta["reviewTier"] = floor
        meta_file.write_text(json.dumps(meta, indent=2))
    except (OSError, ValueError):
        logger.debug("[pr-endgame] could not record pathRiskFloor", exc_info=True)


# Mirrors ``merge.merge_policy.AUTO_MERGE``. Duplicated as a literal ONLY so the
# comparison below does not need the lazy import to succeed; ``test_merge_gate``
# asserts the two are equal, so a rename over there fails a test rather than
# silently turning this gate into "never auto-merge".
AUTO_MERGE_DISPOSITION = "auto-merge"
HOLD_BLOCKING_DISPOSITION = "hold-blocking"
CI_GREEN_GATE = "ci-green"

# task_metadata keys carrying the RFC-0011/RFC-0006 gate signals, camel and snake.
_SIGNAL_KEYS: dict[str, tuple[str, ...]] = {
    "tfactory_verdict": ("tfactoryVerdict", "tfactory_verdict"),
    "achieved_val": ("achievedVal", "achieved_val"),
    "val_floor": ("valFloor", "val_floor"),
    "ci_parity": ("ciParity", "ci_parity"),
    "host_ci_green": ("hostCiGreen", "host_ci_green"),
}

# The TFactory handback receipt (``qa.correction._HANDBACK_RECORD``). Its mere
# presence IS a verdict: TFactory handed this build back because verification
# failed.
_HANDBACK_RECEIPT = "handback_received.json"


def _meta_signal(meta: dict[str, object], key: str) -> object:
    for name in _SIGNAL_KEYS[key]:
        if name in meta:
            return meta[name]
    return None


def merge_gate_signals(
    spec_dir: Path, *, fetched: Mapping[str, object] | None = None
) -> dict[str, object]:
    """The RFC-0011 gate signals this task actually recorded, for ``decide_merge``.

    Returns a dict keyed exactly like ``decide_merge``'s keyword arguments.

    Two kinds of value live here and the difference matters:

    * MEASURED and negative -- a TFactory handback receipt on disk, a recorded
      ``ciParity: false``, an ``achievedVal`` below ``valFloor``. These are the
      whole point: the merge is refused.
    * NOT MEASURED -- AIFactory records no host-CI roll-up at PR-open time (the
      checks have not run yet) and no VAL/parity roll-up at all today. An
      unmeasured verdict or host CI means not passed.

    This refuses a merge without a measured pass and never invents a green.

    With ``fetched`` the verdict and host-CI start from those trusted values;
    recorded metadata can only tighten them.
    """
    from merge.merge_policy import _verdict_pass  # noqa: PLC0415

    signals: dict[str, object] = {
        "host_ci_green": False,
        "tfactory_verdict": None,
        # 0, not None: `decide_merge` fails a MISSING achieved level closed, and
        # rightly so. VAL-0 is "nothing verified", which satisfies only the
        # "no floor declared" case -- so a task that records a `valFloor` and no
        # achieved level is still refused.
        "achieved_val": 0,
        "val_floor": None,
        "ci_parity": True,
    }
    if fetched is not None:
        signals["tfactory_verdict"] = fetched.get("tfactory_verdict")
        signals["host_ci_green"] = fetched.get("host_ci_green") is True
    spec_dir = Path(spec_dir)
    if (spec_dir / _HANDBACK_RECEIPT).is_file():
        signals["tfactory_verdict"] = "handback"
    try:
        meta = json.loads((spec_dir / "task_metadata.json").read_text())
    except (OSError, ValueError):
        return signals
    if not isinstance(meta, dict):
        return signals
    for key in ("tfactory_verdict", "achieved_val", "val_floor"):
        recorded = _meta_signal(meta, key)
        if recorded is None:
            continue
        if key == "tfactory_verdict" and _verdict_pass(recorded):
            continue  # metadata can only tighten a verdict
        signals[key] = recorded
    for key in ("ci_parity", "host_ci_green"):
        recorded = _meta_signal(meta, key)
        if not isinstance(recorded, bool):
            continue
        if key == "host_ci_green" and recorded:
            continue
        signals[key] = recorded
    # A recorded handback is never overwritten by a stale metadata verdict.
    if (spec_dir / _HANDBACK_RECEIPT).is_file():
        signals["tfactory_verdict"] = "handback"
    return signals


def _contract_unreadable(spec_dir: Path) -> bool:
    """True when ``context/task_contract.json`` exists but cannot be used (#1658, option A).

    An absent file is back-compat (False): tasks without a contract decide as
    before. ``load_task_contract`` skips unparseable files on purpose, because
    the TFactory handoff relies on that, so the merge path checks separately and
    fails closed rather than treating a corrupt contract as "no deployment".
    """
    path = Path(spec_dir) / "context" / "task_contract.json"
    if not path.exists():
        return False
    try:
        return not isinstance(json.loads(path.read_text()), dict)
    except (OSError, ValueError):
        return True


def _raise_to_signed(tier: str | None, signed: str) -> tuple[str, bool]:
    """``(tier decided on, metadata tier below signed)``; signed is the floor (#1672)."""
    from merge.merge_policy import raise_review_tier  # noqa: PLC0415

    blank = tier is None or not str(tier).strip()
    effective = "low" if blank else str(tier)
    below = not blank and raise_review_tier(tier, signed) != tier
    if _describe_tier(effective) != "unrecognised":
        effective = raise_review_tier(signed, effective) or effective
    return effective, below


def review_tier_note(spec_dir: Path, tier: str | None, *, trusted: object) -> str:
    """The PR-body line for the review tier the merge gate uses (#1698).

    Labels only (``_describe_tier``): the metadata tier is agent-writable.
    Never raises.
    """
    try:
        from server.services.trusted_contract import (  # noqa: PLC0415
            resolve_contract,
        )

        state, contract = resolve_contract(spec_dir, trusted)
        execution = contract.get("execution") if state == "verified" else None
        signed = execution.get("review_tier") if isinstance(execution, dict) else None
        if isinstance(signed, str) and _describe_tier(signed) not in (
            "none",
            "unrecognised",
        ):
            effective, below = _raise_to_signed(tier, signed)
            note = (
                f"Effective review tier: {_describe_tier(effective)} "
                f"(signed floor {_describe_tier(signed)})."
            )
            if below:
                note += (
                    f"\n\n> **Possible tampering:** task metadata reviewTier "
                    f"{_describe_tier(tier)} is below the signed tier "
                    f"{_describe_tier(signed)}; the merge gate decides on "
                    f"{_describe_tier(effective)}."
                )
            return note
    except Exception:  # noqa: BLE001 - a body line must never break the endgame
        logger.debug("[pr-endgame] review tier note fell back", exc_info=True)
    # A blank tier is decided as low (merge_disposition's back-compat rule).
    blank = tier is None or not str(tier).strip()
    label = "none (decided as low)" if blank else _describe_tier(tier)
    return f"Review tier: {label} (not checked against a signed contract)."


_EVIDENCE_START = "<!-- aifactory:verify-evidence -->"
_EVIDENCE_END = "<!-- /aifactory:verify-evidence -->"
_EVIDENCE_LINE = (
    "The verdict is recorded as evidence. The deterministic floor decides: "
    "a pass cannot lift a red floor."
)
_HEAD_SHA = re.compile(r"[0-9a-fA-F]{7,40}")
_FULL_SHA = re.compile(r"[0-9a-fA-F]{40}")
# #2171: the time the stale lookup gets at the watcher's final timeout.
_STALE_MIN_SECONDS = 1.0
_STALE_MAX_SECONDS = 20.0
REVERIFY_BLOCKED = (
    "the task branch AIFactory would hand to TFactory and the pull request head "
    "are not the same commit; update the task branch from the pull request, or "
    "push it, then re-verify"
)
_ARTIFACT_PATH = re.compile(r"(intent|spec|plan)/[A-Za-z0-9][A-Za-z0-9._-]{0,200}\.md")


def _is_count(n: object) -> bool:
    return isinstance(n, int) and not isinstance(n, bool)


def _votes_text(vote: Mapping[str, object] | None) -> str:
    """``3-0 x4, 2-1 x1 (3 calls, 0 failed)`` from validated parts, else not reported."""
    skipped = vote.get("not_run_excluded") if vote else None
    tail = (
        f"; {skipped} not run (excluded)"
        if isinstance(skipped, int) and not isinstance(skipped, bool) and skipped > 0
        else ""
    )
    splits = vote.get("splits") if vote else None
    if not isinstance(splits, dict):
        return "not reported" + tail
    keep = sorted(
        (k, n)
        for k, n in splits.items()
        if isinstance(k, str) and re.fullmatch(r"\d+-\d+", k) and _is_count(n)
    )
    if not keep:
        return "not reported" + tail
    text = ", ".join(f"{k} x{n}" for k, n in keep)
    calls, failed = vote.get("calls"), vote.get("failed_calls")  # type: ignore[union-attr]
    if _is_count(calls) and _is_count(failed):
        text += f" ({calls} calls, {failed} failed)"
    return text + tail


def verify_evidence_block(
    signals: Mapping[str, object],
    vote: Mapping[str, object] | None,
    *,
    head: str | None,
    allowed: bool,
    stale: Mapping[str, object] | None = None,
) -> str:
    """The PR-body section recording the verify verdict, votes and floor (Factory#1963).

    Pure; never raises. Only fixed labels and validated numbers are rendered:
    TFactory's response and agent-written metadata are never echoed.
    """
    try:
        from merge.merge_policy import (  # noqa: PLC0415
            _val_meets_floor,
            _val_rank,
            _verdict_pass,
        )

        raw = signals.get("tfactory_verdict")
        if _verdict_pass(raw):
            verdict = "pass"
        elif isinstance(raw, str) and raw.strip().lower() in ("fail", "handback"):
            verdict = "fail"
        else:
            verdict = "hold"
        at = (
            f" at `{head[:12]}`"
            if isinstance(head, str) and _HEAD_SHA.fullmatch(head)
            else ""
        )
        achieved = _val_rank(signals.get("achieved_val"))
        floor = _val_rank(signals.get("val_floor"))
        met = _val_meets_floor(signals.get("achieved_val"), signals.get("val_floor"))
        got = f"VAL-{achieved}" if achieved is not None else "not recorded"
        want = f"VAL-{floor}" if floor is not None else "none declared"

        def yn(v: object) -> str:
            return "yes" if v is True else "no"

        lines = [
            f"- Verdict: {verdict} (TFactory, model-assisted){at}",
            f"- Votes: {_votes_text(vote)}",
            f"- Floor: host CI green: {yn(signals.get('host_ci_green'))}; "
            f"VAL: {got} (floor {want}): {'met' if met else 'not met'}; "
            f"CI parity: {yn(signals.get('ci_parity'))}",
            f"- Merge gate: {'allowed' if allowed else 'held'}",
        ]
        v, h = (stale or {}).get("verified_sha"), (stale or {}).get("head_sha")
        if (
            isinstance(v, str)
            and _FULL_SHA.fullmatch(v)
            and isinstance(h, str)
            and _FULL_SHA.fullmatch(h)
        ):
            lines.append(
                f"- Verification: stale (verified `{v[:12]}`, head `{h[:12]}`)"
            )
    except Exception:  # noqa: BLE001 - a body section must never break the endgame
        logger.debug("[pr-endgame] verify evidence fell back", exc_info=True)
        lines = ["- Verdict: hold (TFactory, model-assisted)"]
    return "\n".join(
        [_EVIDENCE_START, "### Verify evidence", *lines, _EVIDENCE_LINE, _EVIDENCE_END]
    )


def write_verify_evidence(
    owner: str, repo: str, pr: int, block: str, *, runner: Runner = _default_runner
) -> bool:
    """Put ``block`` in the PR body, replacing the last one. Never raises (#1963)."""
    try:
        slug = f"{owner}/{repo}"
        res = runner(
            [
                "gh",
                "pr",
                "view",
                str(pr),
                "--repo",
                slug,
                "--json",
                "body",
                "--jq",
                ".body",
            ],
            None,
        )
        if not res.ok:
            return False
        body = res.out
        start = body.find(_EVIDENCE_START)
        end = body.find(_EVIDENCE_END, start) if start >= 0 else -1
        if 0 <= start < end:
            body = body[:start] + block + body[end + len(_EVIDENCE_END) :]
        else:
            body = f"{body}\n\n{block}"
        return runner(
            ["gh", "pr", "edit", str(pr), "--repo", slug, "--body", body], None
        ).ok
    except Exception:  # noqa: BLE001
        logger.debug("[pr-endgame] verify evidence write failed", exc_info=True)
        return False


def merge_disposition(  # noqa: PLR0913 - floor is the legacy path floor (#1697)
    spec_dir: Path,
    tier: str | None,
    *,
    trusted: object,
    satisfied_gates: Iterable[str] = (),
    fetch_signals: Callable[[], Mapping[str, object]] | None = None,
    floor: str | None = None,
) -> str:
    """The RFC-0011/RFC-0013 merge disposition for this task (#637).

    THE fix for the hole this module carried: ``merge.merge_policy.decide_merge``
    -- the decision matrix that enforces the TFactory verdict, the RFC-0006 VAL
    floor and RFC-0009 CI parity on top of the tier -- had no production caller
    anywhere. The real merge path asked only ``tier_permits_auto_merge``, which
    checks the tier CEILING and nothing else, so a PR carrying a ``handback``
    verdict or a below-floor VAL auto-merged exactly like a clean one.

    Fails CLOSED: if the policy module cannot be imported we have no decision,
    and no decision is not permission to merge. (It used to return "no opinion",
    i.e. True, so the one failure mode that removes the gate also removed the
    gate's ability to say no.)

    Back-compat: an absent/blank ``reviewTier`` is decided as ``low`` -- the
    tier the task effectively had before RFC-0011 -- rather than as an unknown
    spelling, so a task that never carried a tier still behaves as it did. An
    UNRECOGNISED tier is passed straight through and ``decide_merge`` holds it.
    For a verified trusted task the signed ``execution.review_tier`` is the
    floor; metadata can only raise it, and a verified contract without one
    holds. Legacy tasks also enforce the path floor.

    The RFC-0013 deployment overlay is enforced here, independent of the
    path-floor flag (#1658): a production or high-risk deployment holds, and
    satisfied system gates clear only ``system_gates`` holds. Gate evidence
    comes only from the caller (a GitHub review, #1663) or, for ``ci-green``
    only, from the measured host CI signal; never from the contract or
    task_metadata.

    ``fetch_signals`` supplies the verdict and host-CI for any readable,
    non-hold task; a raise holds.
    """
    try:
        from merge.merge_policy import decide_merge, raise_review_tier  # noqa: PLC0415

        from server.services.trusted_contract import (  # noqa: PLC0415
            host_isolated,
            resolve_contract,
        )
    except ImportError:
        logger.warning(
            "[pr-endgame] merge_policy or task-contract loader unavailable; "
            "auto-merge withheld "
            "(reviewTier=%s)",
            sanitize_log(_describe_tier(tier)),
        )
        return HOLD_BLOCKING_DISPOSITION
    # D4-i (#1667): on a host that does not isolate the agent, the agent can read
    # the web server's keys, so no task is auto-merged.
    if not host_isolated():
        logger.warning(
            "[pr-endgame] host does not isolate the build; auto-merge withheld"
        )
        return HOLD_BLOCKING_DISPOSITION
    effective = tier if tier is not None and str(tier).strip() else "low"
    fetched: Mapping[str, object] | None = None
    try:
        state, contract = resolve_contract(spec_dir, trusted)
        if state == "hold":
            logger.warning(
                "[pr-endgame] task contract not verifiable or build not isolated; "
                "auto-merge withheld"
            )
            return HOLD_BLOCKING_DISPOSITION
        unreadable = state == "legacy" and _contract_unreadable(spec_dir)
        deployment = contract.get("deployment")
        if state == "verified":
            execution = contract.get("execution")
            signed = (
                execution.get("review_tier") if isinstance(execution, dict) else None
            )
            if not isinstance(signed, str) or _describe_tier(signed) in (
                "none",
                "unrecognised",
            ):
                logger.warning(
                    "[pr-endgame] verified contract has no signed review_tier; "
                    "auto-merge withheld"
                )
                return HOLD_BLOCKING_DISPOSITION
            effective, below = _raise_to_signed(tier, signed)
            if below:
                logger.warning(
                    "[pr-endgame] reviewTier %s below signed %s; "
                    "deciding on the stricter tier",
                    sanitize_log(_describe_tier(tier)),
                    sanitize_log(_describe_tier(signed)),
                )
        elif state == "legacy" and _describe_tier(effective) != "unrecognised":
            # An unrecognised tier ranks below auto; raising it would un-hold it.
            effective = raise_review_tier(effective, floor)
        if not unreadable and fetch_signals is not None:
            fetched = fetch_signals()
    except Exception:  # noqa: BLE001 - e.g. RecursionError, UnicodeDecodeError
        # Hold, never raise: an exception here would abort the endgame before
        # the PR is opened, and "we could not read it" is not "not production".
        unreadable = True
    if unreadable:
        logger.warning("[pr-endgame] task contract unreadable; auto-merge withheld")
        return HOLD_BLOCKING_DISPOSITION
    signals = merge_gate_signals(spec_dir, fetched=fetched)
    gates = {g for g in satisfied_gates if str(g).strip().lower() != CI_GREEN_GATE}
    if signals["host_ci_green"] is True:
        gates.add(CI_GREEN_GATE)
    return str(
        decide_merge(
            str(effective),
            **signals,
            deployment=deployment,
            satisfied_gates=sorted(gates),
        )
    )


# Which reviewer gates the merge. "aifactory" = AIFactory's own review engine
# (Claude/Ollama — no Copilot credits, gated on the engine's verdict since GitHub
# forbids self-approving the PR we opened). "copilot" = GitHub Copilot's review.
# "copilot-ruleset" = Copilot review requested by a repository ruleset.
# "any" = any APPROVED GitHub review. Default "aifactory".
_VALID_REVIEWERS = {"aifactory", "copilot", "copilot-ruleset", "any"}


def resolve_pr_reviewer(project_path: Path | None = None) -> str:
    pv = _project_env(project_path, "AIFACTORY_PR_REVIEWER")
    val = (
        (pv if pv is not None else os.environ.get("AIFACTORY_PR_REVIEWER", ""))
        .strip()
        .lower()
    )
    return val if val in _VALID_REVIEWERS else "aifactory"


# ---------------------------------------------------------------------------
# GitHub primitives (all via the injectable runner)
# ---------------------------------------------------------------------------


def push_branch(
    *,
    worktree: Path,
    branch: str,
    base: str,
    expected_head: str | None = None,
    runner: Runner = _default_runner,
) -> bool:
    """The push a new pull request stands on: never forced (#2518).

    False for an unsafe branch name, or when origin does not hold
    ``expected_head`` afterwards. Without it a failed push is only logged.
    """
    from core.git_retry import retry_network  # noqa: PLC0415
    from trusted_plan import _safe_branch  # noqa: PLC0415

    if not _safe_branch(branch) or not _safe_branch(base) or branch == base:
        return False
    # #959: on the kubejob/packed path the build ran in a k8s Job on an ephemeral
    # /work emptyDir and pushed its branch to origin from there
    # (core.workspace_fetch.maybe_push_workspace_branch, #751). THIS control-plane
    # worktree stayed on the base branch and has NO local ref for that branch, so
    # the push below fails "src refspec <branch> does not match any" and gh pr
    # create is left without a present head → no PR opens. Fetch the branch from
    # origin into a local ref first so both the push and gh pr create operate on a
    # branch that exists locally. Fail-safe: on the co-mount path (branch already
    # local) or when origin has no such ref, the fetch is a harmless no-op and we
    # fall through to the existing behaviour. `branch:branch` (non-force) creates
    # the local ref on the packed path where none exists; a divergent local ref
    # just declines the fast-forward, which is fine.
    fetch = retry_network(
        lambda: runner(
            [
                "git",
                "fetch",
                "--",
                "origin",
                f"refs/heads/{branch}:refs/heads/{branch}",
            ],
            str(worktree),
        )
    )
    if not fetch.ok:
        logger.info(
            "[pr-endgame] fetch of %s from origin skipped (%s) — branch may be "
            "local already or not yet on origin",
            branch,
            (fetch.err or fetch.out)[:200],
        )

    push = retry_network(
        lambda: push_with_lfs(
            [
                "git",
                "push",
                "-u",
                "--",
                "origin",
                f"{expected_head or f'refs/heads/{branch}'}:refs/heads/{branch}",
            ],
            branch,
            str(worktree),
            runner,
        )
    )
    if not push.ok and "up-to-date" not in (push.err + push.out).lower():
        logger.warning("[pr-endgame] git push failed: %s", push.err[:300])
        # keep going — the branch may already be pushed

    if expected_head is not None:
        remote = retry_network(
            lambda: runner(
                ["git", "ls-remote", "origin", f"refs/heads/{branch}"], str(worktree)
            )
        )
        if not remote.ok or remote.out.split()[0:1] != [expected_head]:
            logger.warning(
                "[pr-endgame] pushed head differs from reviewed head for %s", branch
            )
            return False
    return True


def create_pr(
    *,
    worktree: Path,
    branch: str,
    base: str,
    title: str,
    body: str,
    expected_head: str | None = None,
    runner: Runner = _default_runner,
) -> int | None:
    """Push the worktree branch and open a PR. Returns the PR number, or None.

    Idempotent-ish: if a PR for the branch already exists, gh reports it and we
    parse the number out.
    """
    if not push_branch(
        worktree=worktree,
        branch=branch,
        base=base,
        expected_head=expected_head,
        runner=runner,
    ):
        return None

    res = runner(
        [
            "gh",
            "pr",
            "create",
            "--base",
            base,
            "--head",
            branch,
            "--title",
            title,
            "--body",
            body,
        ],
        str(worktree),
    )
    text = res.out + "\n" + res.err
    pr = _parse_pr_number(text)
    if pr is None and not res.ok:
        logger.warning("[pr-endgame] gh pr create failed: %s", res.err[:300])
    return pr


def mark_pr_ready(
    owner: str, repo: str, pr: int, *, runner: Runner = _default_runner
) -> bool:
    """Mark an adopted draft PR ready for human review."""
    slug = f"{owner}/{repo}"
    if runner(["gh", "pr", "ready", str(pr), "--repo", slug], None).ok:
        return True
    view = runner(
        [
            "gh",
            "pr",
            "view",
            str(pr),
            "--repo",
            slug,
            "--json",
            "isDraft",
            "--jq",
            ".isDraft",
        ],
        None,
    )
    return view.ok and view.out.strip() == "false"


def mark_pr_draft(
    owner: str, repo: str, pr: int, *, runner: Runner = _default_runner
) -> bool:
    """Convert a PR back to draft (#2178). Never raises: a failure is False."""
    try:
        return runner(
            ["gh", "pr", "ready", str(pr), "--repo", f"{owner}/{repo}", "--undo"],
            None,
        ).ok
    except Exception:  # noqa: BLE001 - the caller must still label needs-human
        return False


def _parse_pr_number(text: str) -> int | None:
    """Pull a PR number out of a gh URL like .../pull/123 (create or 'already exists')."""
    import re

    m = re.search(r"/pull/(\d+)", text or "")
    return int(m.group(1)) if m else None


def _warn_copilot_unconfirmed(
    owner: str, repo: str, pr: int, reason: str, detail: str = ""
) -> None:
    logger.warning(
        "[pr-endgame] Copilot review request for %s PR #%s unconfirmed: %s%s. "
        "The review may not arrive; the endgame will wait and then stop for a human. "
        'Set the repository ruleset "Automatically request Copilot code review" '
        "and reviewer value copilot-ruleset; see docs/docs/concepts/github-app.md",
        sanitize_log(f"{owner}/{repo}"),
        pr,
        reason,
        f" ({sanitize_log(detail)})" if detail else "",
    )


def request_copilot_review(
    owner: str, repo: str, pr: int, *, runner: Runner = _default_runner
) -> bool:
    """Ask GitHub Copilot to review the PR. Best-effort (never fatal)."""
    try:
        res = runner(
            [
                "gh",
                "api",
                "--method",
                "POST",
                f"/repos/{owner}/{repo}/pulls/{pr}/requested_reviewers",
                "-f",
                f"reviewers[]={COPILOT_REVIEWER}",
            ],
            None,
        )
    except (subprocess.SubprocessError, OSError) as exc:
        _warn_copilot_unconfirmed(
            owner, repo, pr, "gh could not be run", type(exc).__name__
        )
        return False
    if not res.ok:
        _warn_copilot_unconfirmed(owner, repo, pr, "gh failed", res.err[:200])
        return False
    try:
        answer = json.loads(res.out)
    except ValueError:
        answer = None
    reviewers = answer.get("requested_reviewers") if isinstance(answer, dict) else None
    if isinstance(reviewers, list) and any(
        isinstance(reviewer, dict)
        and isinstance(reviewer.get("login"), str)
        and "copilot" in reviewer["login"].lower()
        for reviewer in reviewers
    ):
        return True
    _warn_copilot_unconfirmed(owner, repo, pr, "Copilot was not listed in the answer")
    return False


@dataclass
class ReviewState:
    """Copilot-aware view of a PR's reviews."""

    verdict: str  # 'approved' | 'changes_requested' | 'pending'
    copilot_reviewed: bool = False
    copilot_approved: bool = False
    copilot_changes_requested: bool = False
    findings: list = field(default_factory=list)  # for the auto-feedback loop


def _is_copilot(login: str) -> bool:
    return "copilot" in (login or "").lower()


# Severities that block a merge when AIFactory's own engine is the reviewer.
_BLOCKING_SEVERITIES = {"critical", "high", "blocker", "blocking", "error"}


def verdict_from_review_result(result: dict | None) -> ReviewState:
    """Map AIFactory's stored PR-review result to a ReviewState.

    Used when the reviewer is ``aifactory`` (GitHub forbids self-approving the
    PR we opened, so we gate on the engine's verdict, not a GitHub review event).
    A stored ``verdict`` wins; otherwise we derive it from finding severities —
    any blocking/critical/high finding ⇒ changes_requested, else approved. A
    missing/empty result ⇒ pending (review not done yet).
    """
    if not isinstance(result, dict) or not result:
        return ReviewState("pending")
    data = result.get("data") if isinstance(result.get("data"), dict) else result
    raw = str(data.get("verdict") or data.get("recommendation") or "").lower()
    # AIFactory's engine MergeVerdict vocabulary (models.MergeVerdict) + generic
    # synonyms. ready_to_merge == approved; everything else that's a real verdict
    # is changes_requested (the auto-feedback loop will try to resolve it).
    _APPROVE = {"approve", "approved", "ready_to_merge"}
    _CHANGES = {
        "request_changes",
        "changes_requested",
        "reject",
        "rejected",
        "merge_with_changes",
        "needs_revision",
        "blocked",
        "do_not_merge",
    }
    blockers = data.get("blockers")
    if isinstance(blockers, list) and blockers:
        return ReviewState("changes_requested", findings=blockers)
    if raw in _APPROVE:
        return ReviewState("approved")
    if raw in _CHANGES:
        return ReviewState("changes_requested", findings=(data.get("findings") or []))
    findings = data.get("findings")
    if isinstance(findings, list):
        blocking = [
            f
            for f in findings
            if isinstance(f, dict)
            and str(f.get("severity", "")).lower() in _BLOCKING_SEVERITIES
        ]
        if blocking:
            return ReviewState("changes_requested", findings=blocking)
        return ReviewState("approved")
    return ReviewState("pending")


def read_review_verdict(
    owner: str, repo: str, pr: int, *, runner: Runner = _default_runner
) -> ReviewState:
    """Summarize a PR's reviews with Copilot called out explicitly.

    ``verdict`` is the overall latest-per-reviewer signal (CHANGES_REQUESTED
    dominates APPROVED). The ``copilot_*`` fields let the watcher REQUIRE that
    GitHub Copilot's code review actually ran and approved before merging — we
    want to use Copilot's findings, not merge around them.
    """
    res = runner(
        [
            "gh",
            "api",
            f"/repos/{owner}/{repo}/pulls/{pr}/reviews",
            "--jq",
            "[.[] | {state, login: .user.login}]",
        ],
        None,
    )
    if not res.ok:
        return ReviewState("pending")
    try:
        reviews = json.loads(res.out or "[]")
    except (ValueError, TypeError):
        return ReviewState("pending")

    states = {str(r.get("state", "")).upper() for r in reviews if isinstance(r, dict)}
    copilot_states = {
        str(r.get("state", "")).upper()
        for r in reviews
        if isinstance(r, dict) and _is_copilot(r.get("login", ""))
    }
    verdict = (
        "changes_requested"
        if "CHANGES_REQUESTED" in states
        else "approved"
        if "APPROVED" in states
        else "pending"
    )
    return ReviewState(
        verdict=verdict,
        copilot_reviewed=bool(copilot_states),
        copilot_approved="APPROVED" in copilot_states,
        copilot_changes_requested="CHANGES_REQUESTED" in copilot_states,
    )


_DECISIVE_STATES = {"APPROVED", "CHANGES_REQUESTED", "DISMISSED"}


def human_approval_head(
    owner: str, repo: str, pr: int, *, runner: Runner = _default_runner
) -> str | None:
    """The PR head SHA a human has approved, else None (#1663).

    A review counts only if its author is not the PR author and not a Bot, it is
    that reviewer's latest APPROVED/CHANGES_REQUESTED/DISMISSED review (COMMENTED
    is ignored), and its ``commit_id`` equals the current head exactly. Any
    other reviewer's latest CHANGES_REQUESTED blocks. Fails closed: any error
    means no approval.
    """
    base = f"/repos/{owner}/{repo}/pulls/{pr}"
    try:
        # A timeout or transport error is no approval, not a crashed watcher.
        pr_res = runner(
            ["gh", "api", base, "--jq", "{head: .head.sha, author: .user.login}"],
            None,
        )
        rv_res = runner(
            [
                "gh",
                "api",
                "--paginate",
                f"{base}/reviews",
                "--jq",
                ".[] | {state, login: .user.login, type: .user.type, commit_id}",
            ],
            None,
        )
    except Exception:  # noqa: BLE001 - fail closed
        return None
    if not (pr_res.ok and rv_res.ok):
        return None
    try:
        info = json.loads(pr_res.out)
        head, author = info["head"], info["author"]
        # A null author (deleted account) cannot prove "not the author".
        if not (head and isinstance(author, str) and author):
            return None
        latest: dict[str, dict[str, Any]] = {}
        for line in rv_res.out.splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            if row["state"] in _DECISIVE_STATES:
                latest[row["login"]] = row  # oldest first, so the last one wins
    except (ValueError, TypeError, KeyError, AttributeError):
        return None
    # Any other reviewer's standing change request blocks, as on GitHub.
    blocked = any(
        login != author and row["state"] == "CHANGES_REQUESTED"
        for login, row in latest.items()
    )
    for login, row in latest.items():
        if (
            not blocked
            and isinstance(login, str)
            and login
            and login != author
            and row.get("type") == "User"  # a null or ghost user is not a human
            and row["state"] == "APPROVED"
            and row.get("commit_id") == head
        ):
            logger.info(
                "[pr-endgame] pr=%d approved by %s at %s",
                pr,
                sanitize_log(login),
                sanitize_log(head),
            )
            return str(head)
    return None


def _pr_head(owner: str, repo: str, pr: int, runner: Runner) -> str | None:
    """The PR's current head SHA, or None. Never raises (fail closed, #1695)."""
    try:
        res = runner(
            ["gh", "api", f"/repos/{owner}/{repo}/pulls/{pr}", "--jq", ".head.sha"],
            None,
        )
        return (res.out.strip() or None) if res.ok else None
    except Exception:  # noqa: BLE001 - fail closed
        return None


def _same_tree(  # noqa: PLR0913 - one read per commit, runner and cwd injected
    owner: str, repo: str, a: str, b: str, runner: Runner, cwd: str | None = None
) -> bool | None:
    """Whether commits ``a`` and ``b`` have the same git tree (#2171).

    True equal, False measured different, None unknown. Never raises.
    """
    try:
        if not all(isinstance(x, str) and _FULL_SHA.fullmatch(x) for x in (a, b)):
            return None
        trees = []
        for sha in (a, b):
            res = runner(
                [
                    "gh",
                    "api",
                    f"/repos/{owner}/{repo}/git/commits/{sha}",
                    "--jq",
                    ".tree.sha",
                ],
                cwd,
            )
            tree = res.out.strip().lower() if res.ok else ""
            if not _FULL_SHA.fullmatch(tree):
                return None
            trees.append(tree)
        return trees[0] == trees[1]
    except Exception:  # noqa: BLE001 - unknown, never equal
        return None


def stale_verification(  # noqa: PLR0913 - one question, its inputs injected
    spec_dir: Path,
    spec_id: str,
    head: str,
    owner: str,
    repo: str,
    runner: Runner = _default_runner,
    cwd: str | None = None,
) -> dict[str, str] | None:
    """None when ``head`` is covered by TFactory's triaged result (#2171).

    Covered: ``head`` is the verified commit, TFactory's test write-back on
    it, or a commit with the same tree. Also None when no triaged result can
    be read. Otherwise both SHAs and ``compared``: "different" (measured,
    stale) or "unknown" (the trees could not be compared). Never raises.
    """
    try:
        from pfactory.tfactory_client import (  # noqa: PLC0415
            tfactory_verified_sha,
        )

        from server.services.tf_writeback import writeback_base  # noqa: PLC0415

        verified = tfactory_verified_sha(spec_dir, spec_id)
        if (
            not verified
            or verified == head
            or writeback_base(spec_dir, head) == verified
        ):
            return None
        same = _same_tree(owner, repo, verified, head, runner, cwd)
        if same is True:
            return None
        return {
            "verified_sha": verified,
            "head_sha": head,
            "compared": "different" if same is False else "unknown",
        }
    except Exception:  # noqa: BLE001 - nothing readable is not a measured stale
        return None


def _reverify_path(
    spec_dir: Path, spec_id: str, project_id: str | None, head: str | None
) -> str | None:
    """The re-handoff route, only when following it would verify ``head``.

    ``head`` is the pull request head on the remote. The handoff force-pushes
    the local build commit, so any other commit gets no link (#2171).
    """
    try:
        from pfactory.tfactory_client import handover_commit  # noqa: PLC0415

        if project_id and head and handover_commit(Path(spec_dir), spec_id) == head:
            return f"/api/tasks/{project_id}:{spec_id}/handoff-tfactory"
    except Exception:  # noqa: BLE001 - no link is the safe answer
        return None
    return None


_GREEN_CONCLUSIONS = frozenset({"success", "neutral", "skipped"})


def host_ci_green(
    owner: str, repo: str, sha: str, *, runner: Runner = _default_runner
) -> bool | None:
    """Host CI for exactly commit ``sha``: True green, False red, None unknown.

    Read by SHA, not ``gh pr checks``, so it is the head that gets merged. No CI
    at all is None, not green. Never raises; nothing fetched is logged (#1695).
    """
    try:
        runs_res = runner(
            [
                "gh",
                "api",
                "--paginate",
                f"repos/{owner}/{repo}/commits/{sha}/check-runs",
                "--jq",
                ".check_runs[] | {status, conclusion}",
            ],
            None,
        )
        st_res = runner(
            [
                "gh",
                "api",
                f"repos/{owner}/{repo}/commits/{sha}/status",
                "--jq",
                "{state, total_count}",
            ],
            None,
        )
        # A suite that has runs but is not completed means more checks may still
        # land, so a green partial roll-up must not count (#1695).
        suites_res = runner(
            [
                "gh",
                "api",
                "--paginate",
                f"repos/{owner}/{repo}/commits/{sha}/check-suites",
                "--jq",
                ".check_suites[] | {status, n: .latest_check_runs_count}",
            ],
            None,
        )
        if not (runs_res.ok and st_res.ok and suites_res.ok):
            return None
        runs = [json.loads(ln) for ln in runs_res.out.splitlines() if ln.strip()]
        suites = [json.loads(ln) for ln in suites_res.out.splitlines() if ln.strip()]
        status = json.loads(st_res.out)
        state = status["state"]
        total = int(status["total_count"])
        if state in ("failure", "error") or any(
            r["status"] == "completed" and r["conclusion"] not in _GREEN_CONCLUSIONS
            for r in runs
        ):
            return False
        pending = (
            any(r["status"] != "completed" for r in runs)
            or any(x["n"] > 0 and x["status"] != "completed" for x in suites)
            or (total > 0 and state != "success")
            or (not runs and total == 0)
        )
        return None if pending else True
    except Exception:  # noqa: BLE001 - unknown is not green
        return None


def required_checks_green(
    owner: str,
    repo: str,
    base: str,
    sha: str,
    *,
    runner: Runner = _default_runner,
) -> bool | None:
    """Required status checks for ``base`` on commit ``sha`` (#1766).

    Reads both classic branch protection and branch rulesets. Returns None (and
    logs one warning) when protection cannot be read, True when no checks are
    required or all required checks are green, False when any required check is
    red, and None when any required check is missing or pending.
    """
    try:
        br_res = runner(
            [
                "gh",
                "api",
                f"repos/{owner}/{repo}/branches/{base}",
                "--jq",
                ".protection",
            ],
            None,
        )
        rules_res = runner(
            [
                "gh",
                "api",
                "--paginate",
                f"repos/{owner}/{repo}/rules/branches/{base}",
                "--jq",
                '.[] | select(.type == "required_status_checks")'
                " | .parameters.required_status_checks[].context",
            ],
            None,
        )
        try:
            protection = (
                json.loads(br_res.out) if (br_res.ok and rules_res.ok) else None
            )
        except ValueError:
            protection = None
        if not isinstance(protection, dict):
            logger.warning(
                "[pr-endgame] cannot read the required checks of %s; "
                "holding the merge (#1766)",
                sanitize_log(base),
            )
            return None
        rsc = protection.get("required_status_checks")
        classic = (rsc.get("contexts") or []) if isinstance(rsc, dict) else []
        ruleset = [ln.strip() for ln in rules_res.out.splitlines() if ln.strip()]
        required = {c for c in [*classic, *ruleset] if isinstance(c, str) and c}
        if not required:
            return True
        runs_res = runner(
            [
                "gh",
                "api",
                "--paginate",
                f"repos/{owner}/{repo}/commits/{sha}/check-runs",
                "--jq",
                ".check_runs[] | {name, status, conclusion}",
            ],
            None,
        )
        st_res = runner(
            [
                "gh",
                "api",
                f"repos/{owner}/{repo}/commits/{sha}/status",
                "--jq",
                ".statuses[] | {context, state}",
            ],
            None,
        )
        if not (runs_res.ok and st_res.ok):
            return None
        runs = [json.loads(ln) for ln in runs_res.out.splitlines() if ln.strip()]
        statuses = [json.loads(ln) for ln in st_res.out.splitlines() if ln.strip()]
        if any(
            r["name"] in required
            and r["status"] == "completed"
            and r["conclusion"] not in _GREEN_CONCLUSIONS
            for r in runs
        ) or any(
            s["context"] in required and s["state"] in ("failure", "error")
            for s in statuses
        ):
            return False
        green = {
            r["name"]
            for r in runs
            if r["status"] == "completed" and r["conclusion"] in _GREEN_CONCLUSIONS
        } | {s["context"] for s in statuses if s["state"] == "success"}
        pending = (
            not required.issubset(green)
            or any(r["name"] in required and r["status"] != "completed" for r in runs)
            or any(
                s["context"] in required and s["state"] != "success" for s in statuses
            )
        )
        return None if pending else True
    except Exception:  # noqa: BLE001 - unknown is not green
        return None


def _clears_with_human_approval(
    spec_dir: Path,
    tier: str | None,
    trusted: object,
    *,
    fetch_signals: Callable[[], Mapping[str, object]] | None = None,
    floor: str | None = None,
) -> bool:
    """Would the tier auto-merge if only the human-only gates were satisfied?"""
    try:
        from merge.merge_policy import HUMAN_ONLY_GATES  # noqa: PLC0415
    except ImportError:
        return False  # fail closed: auto-merge stays off
    return (
        merge_disposition(
            spec_dir,
            tier,
            trusted=trusted,
            satisfied_gates=HUMAN_ONLY_GATES,
            fetch_signals=fetch_signals,
            floor=floor,
        )
        == AUTO_MERGE_DISPOSITION
    )


def merge_pr(  # noqa: PLR0913 - match_head binds the merge to the approved commit
    owner: str,
    repo: str,
    pr: int,
    *,
    method: str = "squash",
    runner: Runner = _default_runner,
    match_head: str | None = None,
    body: str | None = None,
) -> bool:
    """Merge the PR. Returns True on success. Never force-merges past a conflict.

    ``match_head`` pins the merge to the commit a human approved (#1663).
    ``body`` replaces GitHub's squash body (agent trailers, #1960).

    On a non-clean merge (branch behind base — the common sequential case where
    an earlier auto-merge advanced main), update the PR branch from base once and
    retry, but only when GitHub says it conflicts or is behind (#2502). A TRUE
    line-level conflict (update-branch fails) is left for a human — we never force it.
    """
    flag = {"squash": "--squash", "rebase": "--rebase", "merge": "--merge"}.get(
        method, "--squash"
    )
    full = f"{owner}/{repo}"
    extra = ["--match-head-commit", match_head] if match_head else []
    if body:
        extra += ["--body", body]
    res = runner(["gh", "pr", "merge", str(pr), flag, "--repo", full, *extra], None)
    if res.ok:
        return True

    blob = (res.err + " " + res.out).lower()
    if any(
        s in blob for s in ("not mergeable", "cannot be cleanly", "conflict", "behind")
    ):
        if match_head:
            # A branch update creates a head nobody approved.
            logger.info("[pr-endgame] pr=%d not mergeable at the approved head", pr)
            return False
        # #2502: the error text also covers branch protection; ask GitHub.
        if not _needs_rebase(owner, repo, pr, runner):
            return False
        logger.info(
            "[pr-endgame] pr=%d not cleanly mergeable — updating branch from base", pr
        )
        upd = runner(["gh", "pr", "update-branch", str(pr), "--repo", full], None)
        if upd.ok:
            res2 = runner(
                ["gh", "pr", "merge", str(pr), flag, "--repo", full, *extra], None
            )
            if res2.ok:
                return True
            logger.warning(
                "[pr-endgame] merge retry failed pr=%d: %s", pr, res2.err[:300]
            )
        else:
            logger.info(
                "[pr-endgame] pr=%d has a true conflict update-branch can't resolve — human-stop",
                pr,
            )
        return False
    logger.warning("[pr-endgame] merge failed pr=%d: %s", pr, res.err[:300])
    return False


def _needs_rebase(owner: str, repo: str, pr: int, runner: Runner) -> bool:
    """True only when GitHub says the PR conflicts or is behind its base (#2502).

    Anything else, a failed read included, is not a reason to rewrite the branch.
    """
    try:
        res = runner(
            [
                "gh",
                "pr",
                "view",
                str(pr),
                "--repo",
                f"{owner}/{repo}",
                "--json",
                "mergeable,mergeStateStatus",
            ],
            None,
        )
        view = json.loads(res.out) if res.ok else {}
        return view.get("mergeable") == "CONFLICTING" or view.get(
            "mergeStateStatus"
        ) in {"DIRTY", "BEHIND"}
    except (OSError, subprocess.SubprocessError, ValueError, AttributeError):
        return False


# ---------------------------------------------------------------------------
# True-conflict resolution (#543)
# ---------------------------------------------------------------------------


@dataclass
class ConflictResolution:
    """Outcome of one attempt to rebase a PR branch onto base + resolve conflicts."""

    resolved: bool
    conflicted_files: list[str]
    reason: str = ""


# A fixer takes the list of conflict-marked files + the worktree path and returns
# True once it has resolved the markers in-place (ready to `git add`).
ConflictFixer = Callable[["list[str]", str], bool]


def _resolve_pr_conflicts(  # noqa: PLR0911
    worktree: str,
    base_branch: str,
    *,
    fixer: ConflictFixer,
    runner: Runner = _default_runner,
) -> ConflictResolution:
    """Rebase the PR branch onto ``base_branch`` in ``worktree`` and, on a true
    line-level conflict, hand the conflicted files to ``fixer`` to resolve, then
    continue the rebase (#543).

    Safe-by-construction: every git step that fails leaves the rebase ABORTED
    (worktree clean), so a caller can always fall back to human-stop. This helper
    does NOT push and does NOT bound retries or re-review — the orchestrator owns
    those (push the resolved branch, re-review, cap attempts). Pure + injectable
    (``runner``/``fixer``) so it is unit-testable without real git or an LLM.
    """
    from trusted_plan import _safe_branch  # noqa: PLC0415

    if not _safe_branch(base_branch):
        return ConflictResolution(False, [], "invalid base branch")
    fetch = runner(
        [
            "git",
            "fetch",
            "--",
            "origin",
            f"+refs/heads/{base_branch}:refs/remotes/origin/{base_branch}",
        ],
        worktree,
    )
    if not fetch.ok:
        return ConflictResolution(False, [], f"fetch failed: {fetch.err[:200]}")

    base_ref = f"origin/{base_branch}"
    try:
        pins = merge_driver_pins(
            worktree, run=lambda a: ((r := runner(a, worktree)).rc, r.out)
        )
    except RuntimeError as exc:
        return ConflictResolution(False, [], f"rebase refused: {exc}"[:200])

    was = runner(["git", "rev-parse", "HEAD"], worktree).out.strip()
    branch = runner(["git", "symbolic-ref", "-q", "--short", "HEAD"], worktree)

    def abort() -> None:
        # A fixer that ended the rebase itself left its result on the branch.
        # The rebase started on a clean tree (no autostash), so -f drops only
        # what the fixer did, as --abort does.
        ended = not runner(["git", "rebase", "--abort"], worktree).ok
        if ended and branch.ok and was:
            name = branch.out.strip()
            runner(["git", "checkout", "-qf", "-B", name, was], worktree)

    reb = runner(["git", *pins, "rebase", base_ref, "--no-autostash"], worktree)
    if reb.ok:
        return ConflictResolution(True, [], "rebase clean (no conflict)")

    status = runner(
        [
            "git",
            *pins,
            "diff",
            "--no-ext-diff",
            "--no-textconv",
            "--name-only",
            "--diff-filter=U",
        ],
        worktree,
    )
    conflicted = [f for f in status.out.splitlines() if f.strip()]
    if not conflicted:
        # Rebase failed for some reason other than mergeable conflicts.
        runner(["git", "rebase", "--abort"], worktree)
        return ConflictResolution(
            False, [], f"rebase failed with no conflicted files: {reb.err[:200]}"
        )

    if not fixer(conflicted, worktree):
        abort()
        return ConflictResolution(
            False, conflicted, "fixer did not resolve the conflicts"
        )

    # Re-pin: the fixer ran in this worktree and may have added a driver (#1761).
    try:
        pins = merge_driver_pins(
            worktree, run=lambda a: ((r := runner(a, worktree)).rc, r.out)
        )
    except RuntimeError as exc:
        abort()
        return ConflictResolution(False, conflicted, f"rebase refused: {exc}"[:200])

    runner(["git", *pins, "add", "-u"], worktree)
    # New files too, but never an env file copied into the worktree (#2515).
    runner(["git", *pins, "add", "-A", "--", ".", ":(exclude,glob)**/.env*"], worktree)
    # core.editor=true: non-interactive `rebase --continue` (no $EDITOR prompt).
    cont = runner(
        ["git", *pins, "-c", "core.editor=true", "rebase", "--continue"], worktree
    )
    if not cont.ok:
        abort()
        return ConflictResolution(
            False, conflicted, f"rebase --continue failed: {cont.err[:200]}"
        )
    return ConflictResolution(True, conflicted, "resolved via fixer")


def resolve_pr_conflicts(
    worktree: str,
    base_branch: str,
    *,
    fixer: ConflictFixer,
    runner: Runner = _default_runner,
) -> ConflictResolution:
    """Resolve PR conflicts without leaving a newly created git metadata baseline."""
    from core.git_metadata import baseline_file  # noqa: PLC0415 - backend path shim

    def run(argv: list[str]) -> tuple[int, str]:
        result = runner(argv, worktree)
        return result.rc, result.out

    try:
        baseline = baseline_file(worktree, run=run)
    except RuntimeError as exc:
        return ConflictResolution(False, [], f"rebase refused: {exc}"[:200])
    created = not baseline.exists()
    try:
        return _resolve_pr_conflicts(worktree, base_branch, fixer=fixer, runner=runner)
    finally:
        if created:
            baseline.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------


# RFC-0020 3.5. Imported lazily so this module keeps working when it is loaded
# without the backend path shim (it is reachable from both the web server and the
# agent service), falling back to "treat it as GitHub" — which is exactly what an
# unqualified reference means anyway.
def _parse_repo_ref(repo: str) -> tuple[str, str]:
    """``(provider, bare project path)`` for a possibly-qualified reference."""
    try:
        from repo_ref import parse_repo_ref
    except ImportError:  # pragma: no cover — backend seam absent
        return "github", repo
    return parse_repo_ref(repo) or ("github", repo)


def _is_github(provider: str) -> bool:
    return (provider or "github").strip().lower() == "github"


def _is_gitlab(provider: str) -> bool:
    return (provider or "").strip().lower() == "gitlab"


def _split_repo(repo: str) -> tuple[str, str] | None:
    if repo and "/" in repo:
        owner, name = repo.split("/", 1)
        if owner and name:
            return owner, name
    return None


async def _gated_head(
    merge_gate: Callable[[str], bool],
    match_head: str | None,
    pr_head: Callable[[], str | None],
    pr: int,
    spec_dir: Path | None = None,
) -> str | None:
    """The head to merge when ``merge_gate`` is green for it, else None (#1695)."""
    head = match_head or await asyncio.to_thread(pr_head)
    from . import qa_gate  # noqa: PLC0415

    if (
        head is None
        or (
            spec_dir is not None
            and await asyncio.to_thread(qa_gate.check, spec_dir, head) is not None
        )
        or not await asyncio.to_thread(merge_gate, head)
    ):
        logger.info("[pr-endgame] pr=%d merge gate not green yet", pr)
        return None
    return head


async def watch_and_finish(  # noqa: PLR0911, PLR0915 - merge-gate human-stop (#1695)
    *,
    owner: str,
    repo: str,
    pr: int,
    auto_merge: bool,
    require_copilot: bool = True,
    review_fn: Callable[[], ReviewState] | None = None,
    fix_fn: Callable[[list], bool] | None = None,
    max_fix_cycles: int = 2,
    on_approved_merged: Callable[[], None] | None = None,
    conflict_fixer: ConflictFixer | None = None,
    conflict_ready: Callable[[], bool] | None = None,
    busy: Callable[[], Awaitable[bool]] | None = None,
    claim: Callable[[], Awaitable[FixerClaim | None]] | None = None,
    worktree: str | None = None,
    base_branch: str = "main",
    max_conflict_cycles: int = 1,
    runner: Runner = _default_runner,
    poll_interval: int = _POLL_INTERVAL_SECONDS,
    max_minutes: int = _MAX_POLL_MINUTES,
    human_approval_required: bool = False,
    merge_gate: Callable[[str], bool] | None = None,
    merge_body: str | None = None,
    spec_dir: Path | None = None,
    stale_fn: Callable[[], Mapping[str, object] | None] | None = None,
) -> dict:
    """Poll the PR's reviews and merge only on a CLEAN Copilot approval.

    ``human_approval_required`` additionally waits for a human GitHub approval
    of the head commit (``human_approval_head``) and merges bound to that SHA
    (#1663); until then it keeps polling, and the timeout is the human-stop.
    ``merge_gate`` (#1695): the merge waits until ``merge_gate(head)`` is true
    and merges only that head; an endgame-pushed head holds for a human.

    Merge requires ALL of: ``auto_merge`` on, no CHANGES_REQUESTED, and — when
    ``require_copilot`` (default) — that GitHub Copilot's code review actually ran
    and APPROVED. Copilot finds real problems, so we gate on its verdict rather
    than merging around it: ``changes_requested`` (from anyone, incl. Copilot) is
    a human-stop, and if Copilot never reviews we time out to a human-stop too —
    never a blind merge. Never raises; leaves the PR open on any non-clean path.
    """
    if human_approval_required and not github_app.configured():
        logger.warning(
            "[pr-endgame] human-approval gate but no GitHub App configured; "
            "the PR author is the maintainer, so this PR must be merged by hand"
        )
    # review_fn (AIFactory's own engine verdict) takes precedence over reading
    # GitHub review state — AIFactory can't submit a GitHub approval on a PR it
    # opened (self-approval), so its verdict is read from the engine directly.
    # With review_fn the Copilot-login gate doesn't apply (verdict is the gate).
    if review_fn is not None:
        require_copilot = False

    fix_cycles = 0
    conflict_cycles = 0
    gate_held = False
    merge_failed = False  # refused or errored, with nothing to rebase (#2502)
    paused = False
    held: ReviewState | None = None  # its fix is committed but not pushed yet
    publish = runner if spec_dir is None else pause_checked(spec_dir, runner)
    polls = max(1, (max_minutes * 60) // max(1, poll_interval))
    # #1766: a slow gate or GitHub must not stretch the stop past max_minutes.
    deadline = time.monotonic() + max_minutes * 60
    # #2171: polling stops early enough to leave the stale lookup its time.
    stop = deadline - (_STALE_MAX_SECONDS if stale_fn is not None else 0)
    for _ in range(polls):
        if time.monotonic() >= stop:
            break
        await asyncio.sleep(
            poll_interval
            if stale_fn is None
            else min(poll_interval, stop - time.monotonic())
        )
        # no verdict, fixer, rebase, push or merge while paused, or (#2488)
        # while a build of the task works in the same worktree
        if _paused(spec_dir) or (busy is not None and await busy()):
            logger.info("[pr-endgame] pr=%d task is paused or building; waiting", pr)
            paused = True
            continue
        paused = False
        if held is not None:
            rs = held  # push first: a newer verdict does not cover that fix
        elif review_fn is not None:
            rs = await asyncio.to_thread(review_fn)
        else:
            rs = await asyncio.to_thread(
                read_review_verdict, owner, repo, pr, runner=runner
            )

        merge_failed = False  # only a failure on the latest verdict is reported
        if rs.verdict == "changes_requested":
            who = "copilot" if rs.copilot_changes_requested else "reviewer"
            # Auto-feedback loop (#71 Phase B): route the findings back to the
            # QA-fixer, push the fix, and re-review — bounded. Only when a fix_fn
            # is wired (aifactory reviewer); otherwise human-stop.
            if fix_fn is not None and fix_cycles < max_fix_cycles:
                mine = await claim() if claim is not None else None
                if claim is not None and mine is None:
                    paused = True  # #2489: another agent has the worktree
                    continue
                fix_cycles += 1
                logger.info(
                    "[pr-endgame] pr=%d changes requested by %s — auto-fix cycle %d/%d",
                    pr,
                    who,
                    fix_cycles,
                    max_fix_cycles,
                )
                try:
                    ok = await asyncio.to_thread(fix_fn, rs.findings)
                except HTTPException:
                    fix_cycles -= 1  # a pause does not use up a cycle
                    held = rs
                    paused = True
                    continue
                finally:
                    if mine is not None:
                        await mine.release()
                held = None
                if not ok:
                    return {
                        "pr": pr,
                        "verdict": rs.verdict,
                        "merged": False,
                        "reason": "fix_failed",
                        "fix_cycles": fix_cycles,
                    }
                continue  # re-review on the next poll after the fix lands
            logger.info(
                "[pr-endgame] pr=%d changes requested by %s — handing to a human",
                pr,
                who,
            )
            return {
                "pr": pr,
                "verdict": rs.verdict,
                "merged": False,
                "reason": "changes_requested"
                if fix_cycles == 0
                else "needs_human_after_fixes",
                "fix_cycles": fix_cycles,
                "copilot_changes_requested": rs.copilot_changes_requested,
            }

        # Only consider merging on an approval that satisfies the Copilot gate.
        approved = (
            rs.copilot_approved if require_copilot else (rs.verdict == "approved")
        )
        if approved:
            if not auto_merge:
                return {
                    "pr": pr,
                    "verdict": "approved",
                    "merged": False,
                    "reason": "auto_merge_disabled",
                    "copilot_approved": rs.copilot_approved,
                }
            match_head = None
            if human_approval_required:
                match_head = await asyncio.to_thread(
                    human_approval_head, owner, repo, pr, runner=runner
                )
                if match_head is None:
                    continue  # no human approval of the head commit yet
            if merge_gate is not None:
                if fix_cycles or conflict_cycles:
                    logger.info(
                        "[pr-endgame] pr=%d head was pushed by the endgame and no "
                        "verdict covers it; handing to a human",
                        pr,
                    )
                    return {
                        "pr": pr,
                        "verdict": "approved",
                        "merged": False,
                        "reason": "merge_gate_unverified_head",
                        "fix_cycles": fix_cycles,
                        "conflict_cycles": conflict_cycles,
                    }
                match_head = await _gated_head(
                    merge_gate,
                    match_head,
                    lambda: _pr_head(owner, repo, pr, runner),
                    pr,
                    spec_dir,
                )
                if match_head is None:
                    gate_held = True
                    continue
            try:
                merged = await asyncio.to_thread(
                    merge_pr,
                    owner,
                    repo,
                    pr,
                    runner=publish,
                    match_head=match_head,
                    body=merge_body,
                )
            except HTTPException:
                paused = True
                continue
            except (OSError, subprocess.SubprocessError) as exc:
                logger.warning("[pr-endgame] merge errored pr=%d: %s", pr, exc)
                merged = False
            # #2502: only a conflict or an out-of-date branch is worth a rewrite;
            # anything else is tried again on the next poll.
            if not merged and not await asyncio.to_thread(
                _needs_rebase, owner, repo, pr, runner
            ):
                merge_failed = True
                continue
            # #543: an approved PR that won't merge is usually behind a true
            # line-level conflict. When a conflict_fixer is wired, rebase onto
            # base + resolve the conflicts, push, and RE-REVIEW (loop continues →
            # next poll re-reads the verdict and only merges on a fresh approve).
            # Bounded; falls through to human-stop if unresolved or push fails.
            if (
                not merged
                and conflict_fixer is not None
                and worktree
                and conflict_cycles < max_conflict_cycles
            ):
                mine = await claim() if claim is not None else None
                if claim is not None and mine is None:
                    paused = True  # #2489: another agent has the worktree
                    continue
                try:
                    conflict_cycles += 1
                    logger.info(
                        "[pr-endgame] pr=%d approved but not mergeable — conflict "
                        "resolution cycle %d/%d",
                        pr,
                        conflict_cycles,
                        max_conflict_cycles,
                    )
                    # #2515: the rebase itself must not touch another folder.
                    if conflict_ready is None or await asyncio.to_thread(
                        conflict_ready
                    ):
                        cr = await asyncio.to_thread(
                            resolve_pr_conflicts,
                            worktree,
                            base_branch,
                            fixer=conflict_fixer,
                            runner=runner,
                        )
                    else:
                        cr = ConflictResolution(False, [], "not the task's worktree")
                    if cr.resolved:
                        try:
                            push = await asyncio.to_thread(
                                push_with_lfs,
                                ["git", "push", "--force-with-lease", "origin", "HEAD"],
                                "HEAD",
                                worktree,
                                publish,
                            )
                        except HTTPException:
                            paused = True
                            continue
                        if push.ok:
                            continue  # re-review the rebased+resolved branch next poll
                        logger.warning(
                            "[pr-endgame] pr=%d post-resolve push failed: %s",
                            pr,
                            push.err[:200],
                        )
                    logger.info(
                        "[pr-endgame] pr=%d conflict not auto-resolved (%s) — human-stop",
                        pr,
                        cr.reason,
                    )
                    return {
                        "pr": pr,
                        "verdict": "approved",
                        "merged": False,
                        "reason": "merge_conflict_unresolved",
                        "conflict_cycles": conflict_cycles,
                    }
                finally:
                    if mine is not None:
                        await mine.release()
            if merged and on_approved_merged is not None:
                try:
                    on_approved_merged()
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "[pr-endgame] post-merge re-test hook failed: %s", exc
                    )
            return {
                "pr": pr,
                "verdict": "approved",
                "merged": merged,
                "reason": None if merged else "merge_failed",
                "copilot_approved": rs.copilot_approved,
            }
        # else: pending (or approved-but-not-by-Copilot when require_copilot) → keep waiting

    stale = None
    if gate_held and not paused and stale_fn is not None:
        left = deadline - time.monotonic()
        if left > 0:
            try:
                stale = await asyncio.wait_for(
                    asyncio.to_thread(stale_fn),
                    min(max(left, _STALE_MIN_SECONDS), _STALE_MAX_SECONDS),
                )
            except TimeoutError:
                logger.info("[pr-endgame] pr=%d stale lookup ran out of time", pr)
    if stale:
        logger.info(
            "[pr-endgame] pr=%d TFactory verified %s but the head is %s; "
            "handing to a human",
            pr,
            sanitize_log(stale.get("verified_sha")),
            sanitize_log(stale.get("head_sha")),
        )
    return {
        "pr": pr,
        "verdict": "approved" if merge_failed else "pending",
        "merged": False,
        "reason": "paused_timeout"
        if paused
        else "verification_stale"
        if stale
        else "merge_failed"
        if merge_failed
        else "merge_gate_timeout"
        if gate_held
        else "review_timeout (no Copilot approval)"
        if require_copilot
        else "review_timeout",
        **(stale or {}),
    }


_SCOPE_GIT_TIMEOUT_S = 10
_SCOPE_BUDGET_S = 30


def _within_scope_budget(runner: Runner) -> Runner:
    """*runner* under one deadline for all git calls of a scope check.

    A call never starts after the deadline. The default runner is also cut off
    at the deadline, so a hung git cannot hold the pull request back.
    """
    deadline = time.monotonic() + _SCOPE_BUDGET_S

    def run(argv: list[str], cwd: str | None = None) -> CmdResult:
        left = deadline - time.monotonic()
        if left <= 0:
            raise subprocess.TimeoutExpired(argv, _SCOPE_BUDGET_S)
        if runner is _default_runner:
            return _default_runner(argv, cwd, timeout=min(_SCOPE_GIT_TIMEOUT_S, left))
        return runner(argv, cwd)

    return run


def _artifact_paths(prov: object) -> dict[str, str]:
    """``{stage: path}`` for the first valid source artifact of each stage."""
    if not isinstance(prov, dict):
        return {}
    items = prov.get("source_artifacts")
    if not isinstance(items, list):
        return {}
    paths: dict[str, str] = {}
    for stage in ("intent", "spec", "plan"):
        for item in items:
            if not isinstance(item, dict) or item.get("stage") != stage:
                continue
            path = item.get("path")
            if (
                isinstance(path, str)
                and _ARTIFACT_PATH.fullmatch(path)
                and path.startswith(f"{stage}/")
            ):
                paths[stage] = path
                break
    return paths


def _artifact_lines(prov: object) -> list[str]:
    return [f"- {stage}: `{path}`" for stage, path in _artifact_paths(prov).items()]


def run_scope_check(  # noqa: PLR0913 - one record per PR head
    spec_dir: Path,
    spec_id: str,
    base: str,
    worktree: Path,
    head: str | None,
    runner: Runner = _default_runner,
) -> dict[str, Any] | None:
    """Report the declared-scope check (#2277) for the commit about to be published.

    ``None``, with nothing run or recorded, only for a paused task. Never raises:
    an unexpected error gives an unmeasured result.
    """

    def provenance() -> tuple[str | None, object]:
        try:
            req = json.loads((spec_dir / "requirements.json").read_text())
        except FileNotFoundError:
            return None, None
        prov = req.get("provenance") if isinstance(req, dict) else None
        approved = prov.get("approved_head_sha") if isinstance(prov, dict) else None
        return _artifact_paths(prov).get("plan"), approved

    try:
        if _paused(spec_dir):
            return None
        return scope_check.check(
            spec_dir,
            spec_id,
            base,
            worktree,
            head,
            read_provenance=provenance,
            runner=_within_scope_budget(runner),
        )
    except Exception as exc:  # noqa: BLE001 - report only: never stop the pull request
        logger.warning("[pr-endgame] scope check failed: %s", type(exc).__name__)
        return scope_check.unmeasured(head, exc)


def _pr_title_body(spec_dir: Path, spec_id: str) -> tuple[str, str]:
    title = spec_id
    body = "Automated PR from AIFactory (clean build)."
    issue_number = None
    try:
        req = json.loads((spec_dir / "requirements.json").read_text())
        title = str(req.get("title") or spec_id)[:120]
        desc = req.get("description")
        if desc:
            # The issue text is untrusted: it must not forge the evidence section.
            desc = str(desc).replace(_EVIDENCE_START, "").replace(_EVIDENCE_END, "")
            body = f"{desc}\n\n---\n🤖 AIFactory auto-PR on a clean, QA-passed build."
        # Origin-issue correlation: from_issue stamps the number on both
        # provenance.issue_number and githubIssue.number.
        prov = req.get("provenance")
        gh = req.get("githubIssue")
        if isinstance(prov, dict) and isinstance(prov.get("issue_number"), int):
            issue_number = prov["issue_number"]
        elif isinstance(gh, dict) and isinstance(gh.get("number"), int):
            issue_number = gh["number"]
        # Factory#1960: the agent that authored this PR, and the human behind it;
        # behind the same flag as the commit trailers (#2062).
        # Single printable line: both values are recorded text, not trusted markup.
        who = [
            f"{label}: {v}"
            for label, key in (
                ("Authored by agent", "agent_identity"),
                ("Originator", "originator"),
            )
            if trailers_enabled()
            and isinstance(v := req.get(key), str)
            and v
            and v.isprintable()
        ]
        if who:
            body = body + "\n\n" + "\n".join(who)
        arts = _artifact_lines(prov)
        if arts:
            body = body + "\n\n**Artifacts**\n" + "\n".join(arts)
    except (OSError, ValueError) as exc:
        logger.warning(
            "[pr_endgame] Could not read requirements.json for %s, using default PR title/body: %s",
            sanitize_log(spec_id),
            exc,
        )
    if issue_number is not None:
        # Closing keyword so the origin issue links to (and, on a default-branch
        # merge, closes with) the PR — the whole point of label-driven intake.
        body = f"{body}\n\nFixes #{issue_number}"
    return title, body


def gather_pr_context(  # noqa: PLR0912, PLR0915 - adopted and ordinary PR contexts
    project_path: Path,
    spec_dir: Path,
    spec_id: str,
    *,
    trusted: object,
    runner: Runner = _default_runner,
) -> dict | None:
    """Resolve {worktree, branch, base, repo, provider} for a task, or None.

    Returns None (skip the endgame) when there's no worktree branch or no
    resolvable repo — both required to open a PR.

    ``provider`` is read off the repo reference's RFC-0020 3.5 qualification
    (``gitlab:group/project``), defaulting to ``github`` for an unqualified one.
    ``repo`` is the BARE path with any qualification stripped, because that is
    what ``gh`` and ``_split_repo`` take. The caller uses ``provider`` to decide
    whether the GitHub endgame, the GitLab one, or neither runs — see ``run_pr_endgame``.
    """
    # #1467: the kubejob build clone moved to worktrees/builds/<spec>, so ask
    # for the build repo rather than assuming the task-worktree path.
    worktree = task_repo_dir(project_path, spec_id)
    if worktree is None:
        return None
    from server.services.trusted_contract import adopted_handoff  # noqa: PLC0415

    try:
        adopted = adopted_handoff(spec_dir, trusted)
    except ValueError:
        return None
    head = runner(["git", "rev-parse", "--abbrev-ref", "HEAD"], str(worktree))
    branch = head.out.strip() if head.ok else ""

    # The PR base is the task's integration branch (task_metadata.base_branch,
    # stamped by from_issue / trusted-plan ingest), defaulting to main. Read it
    # UNCONDITIONALLY — it used to live inside the repo fallback below, so any
    # spec whose requirements.json named the repo silently PR'd against main
    # even when the repo integrates via dev. It is also read BEFORE the branch
    # resolution below, which needs to know what this task's base actually is.
    try:
        meta = json.loads((spec_dir / "task_metadata.json").read_text())
    except (OSError, ValueError):
        meta = {}
    if not isinstance(meta, dict):
        meta = {}
    base = meta.get("base_branch") or meta.get("baseBranch") or "main"
    # RFC-0011 tier, out of the SAME read (#1158) — see review_tier_of.
    review_tier = review_tier_of(meta)
    adopted_pr = meta.get("pr_number")
    if adopted_pr and meta.get("source_branch"):
        branch = meta["source_branch"]
    if adopted:
        branch = adopted["source_branch"]
        adopted_pr = adopted["pr_number"]
        base = adopted.get("base_ref") or base

    # On the kubejob path the build runs inside the k8s Job and pushes
    # aifactory/<spec_id>, while THIS control-plane worktree stays on the base
    # branch. Trusting its HEAD makes create_pr open a base->base PR, which gh
    # rejects ("head branch is the same as base"), so the auto-PR never opens
    # (#948, the PR-endgame twin of #938). A base branch is never a valid PR
    # head — use the canonical build branch the Job pushed.
    #
    # #980: this set used to be the literal {"HEAD", "main", "master"}, so on a
    # repo whose base is `dev` the guard never fired: `dev` was taken for the
    # build branch, and create_pr's `git fetch origin dev:dev` was then refused
    # by git ("refusing to fetch into branch 'refs/heads/dev' checked out at
    # ...") because that branch is checked out in this very worktree. The PR
    # never opened. Compare against THIS task's base, keeping main/master as a
    # backstop since a worktree sitting on either is never a valid head.
    if not branch or branch in {"HEAD", "main", "master", base}:
        # #1082: don't hardcode the aifactory/<spec> convention -- this was
        # the second, disagreeing branch resolver. Ask the canonical one
        # (marker first, then ref discovery); keep the convention only as the
        # last-resort backstop when nothing is discoverable, preserving the
        # historical behaviour for specs whose branch was never pushed.
        resolved, _reason = resolve_task_branch(
            worktree_path=worktree,
            project_path=project_path,
            spec_id=spec_id,
            base_branch=base,
        )
        branch = resolved or f"aifactory/{spec_id}"

    repo = ""
    try:
        req = json.loads((spec_dir / "requirements.json").read_text())
        gh = req.get("githubIssue") if isinstance(req, dict) else None
        prov = req.get("provenance") if isinstance(req, dict) else None
        if adopted_pr is None and isinstance(prov, dict):
            adopted_pr = prov.get("pr_number")
        if isinstance(gh, dict):
            repo = gh.get("repo") or gh.get("repository") or ""
        repo = repo or req.get("github_repo") or req.get("repo") or ""
    except (OSError, ValueError) as exc:
        logger.warning(
            "[pr_endgame] Could not read requirements.json for %s to resolve repo: %s",
            sanitize_log(spec_id),
            exc,
        )
    if not repo:
        repo = meta.get("github_repo") or meta.get("githubRepo") or ""
    if adopted:
        repo = adopted["repo"]
    if not repo:
        # Last resort: derive owner/name from the worktree's origin remote.
        url = runner(["git", "remote", "get-url", "origin"], str(worktree))
        if url.ok:
            import re

            m = re.search(r"[:/]([^/]+/[^/]+?)(?:\.git)?$", url.out.strip())
            if m:
                repo = m.group(1)
    if not repo:
        return None
    # The reference may be provider-qualified. Split it BEFORE anything treats it
    # as an owner/name: "gitlab:group/project" would otherwise reach _split_repo
    # and yield the owner "gitlab:group", which is a plausible-looking GitHub
    # repo that does not exist — the failure mode worth ruling out by parsing.
    provider, bare = _parse_repo_ref(repo)
    # #1456: the tier on disk is SELF-DECLARED (it came from a GitHub label).
    # Score the real diff against the high-risk path table before the tier is
    # allowed to gate anything. Advisory by default: `review_tier` is unchanged
    # and `review_tier_floor` carries the finding to the log + PR body.
    review_tier, review_tier_floor = apply_path_risk_floor(
        project_path, spec_dir, spec_id, base, review_tier, trusted=trusted
    )
    return {
        "worktree": worktree,
        "branch": branch,
        "base": base,
        "repo": bare,
        "provider": provider,
        "review_tier": review_tier,
        "review_tier_floor": review_tier_floor,
        "adopted_pr": adopted_pr
        if type(adopted_pr) is int and adopted_pr > 0
        else None,
    }


async def _handback_on_record(spec_dir: Path, spec_id: str) -> bool:
    """A TFactory handback is recorded in the DB (#1696); the QA Fixer can
    delete ``handback_received.json`` but not this row."""
    from .handback_receipt_store import on_record  # noqa: PLC0415

    if not await on_record(spec_dir):
        return False
    logger.info(
        "[pr-endgame] %s: TFactory handback on record; auto-merge withheld",
        sanitize_log(spec_id),
    )
    return True


def _with_receipt_veto(
    gate: Callable[[str], bool] | None,
    spec_dir: Path,
    loop: asyncio.AbstractEventLoop,
) -> Callable[[str], bool] | None:
    if gate is None:
        return None

    def check(head: str) -> bool:
        from .handback_receipt_store import on_record  # noqa: PLC0415

        # Runs in a worker thread: _gated_head uses asyncio.to_thread.
        if asyncio.run_coroutine_threadsafe(on_record(spec_dir), loop).result():
            return False
        return gate(head)

    return check


def _build_merge_gate(  # noqa: PLR0913 - one-shot builder for run_pr_endgame
    spec_dir: Path,
    spec_id: str,
    repo_parts: tuple[str, str],
    trusted: object,
    review_tier: str | None,
    review_tier_floor: str | None,
    human_approval_required: bool,
    runner: Runner,
    base: str,
    *,
    pr: int | None = None,
    verdict_only: bool = False,
    evidence_host: tuple[Callable[[str], bool | None], Callable[[str], bool]]
    | None = None,
) -> Callable[[str], bool]:
    """The merge-time gate for every auto-merge task.

    With ``pr``, each poll records the verify verdict as evidence in the PR body
    (Factory#1963); the verdict never decides, the floor does.

    ``evidence_host`` (``(host_ci, write_evidence)``) is for a non-GitHub host:
    no ``gh``, no write-back mapping, the verdict is for the exact head.
    """
    owner, name = repo_parts
    written: list[str] = []  # the last evidence block this gate wrote

    def gate(head: str) -> bool:
        state: dict[str, Any] = {}

        def fetch() -> dict[str, object]:
            vote: dict[str, Any] = {}
            verified = head
            try:
                from pfactory.tfactory_client import (  # noqa: PLC0415
                    tfactory_verdict,
                    tfactory_verified_sha,
                )

                if evidence_host is None:
                    from server.services.tf_writeback import (  # noqa: PLC0415
                        writeback_base,
                    )

                    verified = writeback_base(spec_dir, head) or head
                verdict = tfactory_verdict(spec_dir, spec_id, head=verified, vote=vote)
                source = (  # tree reuse asks `gh`, so GitHub only
                    tfactory_verified_sha(spec_dir, spec_id)
                    if verdict is None and evidence_host is None
                    else None
                )
                if source and source != verified:
                    same = _same_tree(owner, name, source, head, runner)
                    if same is True:
                        reused: dict[str, Any] = {}
                        # A pass covers an identical tree; nothing else is reused (#2171).
                        if (
                            tfactory_verdict(
                                spec_dir, spec_id, head=source, vote=reused
                            )
                            == "pass"
                        ):
                            verdict, verified = "pass", source
                            vote.update(reused)
                    elif same is False:
                        state["stale"] = {"verified_sha": source, "head_sha": head}
            except ImportError:
                verdict = None
            if evidence_host is not None:
                ci = evidence_host[0](head)
            else:
                ci = (
                    None
                    if verdict_only
                    else host_ci_green(owner, name, head, runner=runner)
                )
                if ci is True:
                    ci = required_checks_green(owner, name, base, head, runner=runner)
            fetched: dict[str, object] = {
                "tfactory_verdict": verdict,
                "host_ci_green": ci,
            }
            state.update(fetched=fetched, vote=vote, verified=verified)
            return fetched

        if verdict_only:
            ok = fetch()["tfactory_verdict"] == "pass"
        elif human_approval_required:
            ok = _clears_with_human_approval(
                spec_dir,
                review_tier,
                trusted,
                fetch_signals=fetch,
                floor=review_tier_floor,
            )
        else:
            ok = (
                merge_disposition(
                    spec_dir,
                    review_tier,
                    trusted=trusted,
                    fetch_signals=fetch,
                    floor=review_tier_floor,
                )
                == AUTO_MERGE_DISPOSITION
            )
        if pr is not None and "fetched" in state:
            try:
                block = verify_evidence_block(
                    merge_gate_signals(spec_dir, fetched=state["fetched"]),
                    state["vote"],
                    head=state.get("verified", head),
                    allowed=ok,
                    stale=state.get("stale"),
                )
                if block not in written and (
                    evidence_host[1](block)
                    if evidence_host is not None
                    else write_verify_evidence(owner, name, pr, block, runner=runner)
                ):
                    written[:] = [block]
            except Exception:  # noqa: BLE001 - evidence never changes the gate
                logger.debug("[pr-endgame] verify evidence skipped", exc_info=True)
        return ok

    return gate


def _after_merge(  # noqa: PLR0913 - one call site, every field is the record
    project_id: str | None,
    spec_id: str,
    owner: str,
    repo: str,
    pr: int,
    branch: str,
    re_test: Callable[[], None] | None,
    runner: Runner,
) -> None:
    """#2054: remember the merge (server-side) for the revert path, then re-test.

    Recording is best-effort and must never skip the re-test.
    """
    if project_id:
        try:
            from .revert_pr import record_pipeline_merge  # noqa: PLC0415

            record_pipeline_merge(project_id, spec_id, owner, repo, pr, branch, runner)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[pr-endgame] merge record skipped: %s", exc)
    if re_test is not None:
        re_test()


def _provenance_issue(spec_dir: Path) -> int | None:
    """The issue a task came from, per ``requirements.json``. Never raises."""
    try:
        req = json.loads((spec_dir / "requirements.json").read_text())
        prov = req.get("provenance") if isinstance(req, dict) else None
        issue = prov.get("issue_number") if isinstance(prov, dict) else None
    except (OSError, ValueError):
        return None
    return issue if type(issue) is int and issue > 0 else None


async def _adopted_issue_label(
    spec_dir: Path, project_id: str | None, repo: str, label: str
) -> None:
    if not project_id:
        return
    try:
        issue = _provenance_issue(spec_dir)
        if issue is None:
            return
        from server.routes.github import _get_project_provider  # noqa: PLC0415

        provider = _get_project_provider(project_id, repo_ref=repo)
        await provider.remove_labels(
            issue,
            [
                "factory:building",
                "factory:verifying",
                "factory:done",
                "factory:needs-human",
            ],
        )
        await provider.apply_labels(issue, [label])
    except Exception:  # noqa: BLE001 - label bookkeeping must not break the PR
        logger.debug("[pr-endgame] adopted issue label skipped", exc_info=True)


async def _github_ready(
    spec_dir: Path, parts: tuple[str, str], pr: int, head: str, runner: Runner
) -> bool | None:
    """Mark the PR ready for ``head``; None: paused or moved, look again."""
    # shortcut: GitHub cannot flip on an expected head, so a head change is only
    # detected after the flip (the PR is briefly ready); use a conditional API
    # when one exists.
    try:
        flipped = await asyncio.to_thread(
            mark_pr_ready, *parts, pr, runner=pause_checked(spec_dir, runner)
        )
    except HTTPException as exc:
        logger.info("[pr-endgame] pr=%d not marked ready: %s", pr, exc.detail)
        return None
    if not flipped:
        return False
    if head == await asyncio.to_thread(_pr_head, *parts, pr, runner):
        return True
    # The head moved during the flip: back to draft, then verify the new head.
    drafted = await asyncio.to_thread(mark_pr_draft, *parts, pr, runner=runner)
    return None if drafted else False


async def _finish_adopted_pr(
    pr: int,
    gate: Callable[[str], bool],
    head: Callable[[], Awaitable[str | None]],
    ready: Callable[[str], Awaitable[bool | None]],
    label: Callable[[str], Awaitable[None]],
) -> dict[str, Any]:
    """Wait for the verdict on the PR head, then mark it ready. Host-neutral.

    ``ready`` answers None when the head must be looked at again.
    """
    await label("factory:verifying")
    for _ in range(max(1, (_MAX_POLL_MINUTES * 60) // _POLL_INTERVAL_SECONDS)):
        current = await head()
        verified = await asyncio.to_thread(gate, current) if current else False
        if current and verified:
            if current != await head():
                continue
            done = await ready(current)
            if done:
                await label("factory:done")
                return {"pr": pr, "ready": True, "merged": False}
            if done is False:
                break
        await asyncio.sleep(_POLL_INTERVAL_SECONDS)
    await label("factory:needs-human")
    return {
        "pr": pr,
        "ready": False,
        "merged": False,
        "reason": "verification_or_ready_failed",
    }


def _gitlab_client(project_id: str | None, repo: str) -> Any | None:
    """The project's GitLab provider client, or None. Never raises."""
    if not project_id:
        return None
    try:
        from server.routes.github import _get_project_provider  # noqa: PLC0415

        client = _get_project_provider(project_id, repo_ref=f"gitlab:{repo}")
        kind = getattr(client.provider_type, "value", str(client.provider_type))
    except Exception:  # noqa: BLE001
        logger.debug("[pr-endgame] gitlab client unavailable", exc_info=True)
        return None
    return client if kind == "gitlab" else None


async def gitlab_mr_head(project_id: str | None, repo: str, iid: int) -> str | None:
    """Head SHA of an adopted GitLab MR, or None on any error. Never raises."""
    client = _gitlab_client(project_id, repo)
    if client is None:
        return None
    try:
        mr = await client.api_get(
            f"/api/v4/projects/{urllib.parse.quote(repo, safe='')}/merge_requests/{iid}"
        )
    except Exception:  # noqa: BLE001
        return None
    sha = mr.get("sha") if isinstance(mr, dict) else None
    return sha if isinstance(sha, str) and sha else None


def _same_https_repo(a: str, b: str) -> bool:
    """True when both URLs name one https host and project (userinfo ignored)."""

    def key(url: str) -> tuple[str, str] | None:
        p = urllib.parse.urlsplit(url)
        if p.scheme != "https" or p.query or p.fragment:
            return None
        path = p.path.strip("/").removesuffix(".git")
        return p.netloc.rpartition("@")[2].casefold(), path.casefold()

    return key(a) is not None and key(a) == key(b)


_SHALLOW_MAX = 64 * 1024


def _shallow_list(path: Path) -> bytes | None:
    """A checkout's shallow file, ``b""`` when none, ``None`` when unsafe to copy.

    The agent can write it: no link, a regular file, 64 KiB at most, commit ids only.
    """
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return b""
    with os.fdopen(fd, "rb") as f:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        data = f.read(_SHALLOW_MAX + 1)
    ids = all(re.fullmatch(rb"[0-9a-f]{40}", line) for line in data.splitlines())
    return data if ids and len(data) <= _SHALLOW_MAX else None


def _push_gitlab_branch(  # noqa: PLR0911, PLR0913 - linear refusals, called once
    spec_dir: Path,
    spec_id: str,
    project_id: str,
    client: Any,
    repo: str,
    branch: str,
    base: str,
    worktree: Path,
    expected_head: str | None,
) -> None:
    """Push this task's local-only branch (a co-mounted build). Never forces.

    Best-effort: any doubt means no push, and opening the MR then decides. The
    worktree's ``.git/config`` is agent-writable, so the token never meets it:
    the push runs in a fresh bare repo that only borrows the worktree's objects,
    to a URL built from the project's GitLab connection. ``repo`` and ``branch``
    come from task files, so both are held to the operator's settings and the
    task's own branch name.
    """
    from trusted_plan import _safe_branch  # noqa: PLC0415

    from server.project_registry import load_projects  # noqa: PLC0415 - tests patch it

    token = getattr(client, "_token", None)
    host = (getattr(client, "_base_url", None) or "").rstrip("/")
    if (
        not token
        or branch != f"aifactory/{spec_id}"
        or branch == base
        or not _safe_branch(branch)
        or (expected_head and not _FULL_SHA.fullmatch(expected_head))
    ):
        logger.info("[pr-endgame] gitlab push skipped: no token, task branch or commit")
        return
    url = f"{host}/{repo}.git"

    def git(*args: str, env: dict[str, str] | None = None) -> tuple[int, str, str]:
        p = subprocess.run(  # noqa: S603
            ["git", *args],  # noqa: S607
            cwd=str(worktree),
            # The agent can write this checkout: never lazy-fetch a missing object
            # (a promisor remote names a program) or honour a replace ref.
            env={
                **(env or child_env()),
                "GIT_NO_LAZY_FETCH": "1",
                "GIT_NO_REPLACE_OBJECTS": "1",
            },
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        return p.returncode, p.stdout.strip(), p.stderr.strip()

    try:
        settings = load_projects().get(project_id, {}).get("settings", {})
        if str(settings.get("gitRepo") or "").casefold() != repo.casefold():
            logger.info("[pr-endgame] gitlab push skipped: not the project's gitRepo")
            return
        merge_driver_pins(worktree)  # raises when the git config drifted
        # Push only to the project this checkout came from.
        if not _same_https_repo(git("config", "--get", "remote.origin.url")[1], url):
            logger.info(
                "[pr-endgame] gitlab push skipped: origin is not %s", sanitize_log(repo)
            )
            return
        rev = f"{expected_head or 'refs/heads/' + branch}^{{commit}}"
        rc, sha, _ = git("rev-parse", "--verify", "--quiet", "--end-of-options", rev)
        if rc != 0:  # not built in this checkout: the build job pushed it
            logger.info("[pr-endgame] gitlab push skipped: no local commit")
            return
        tip = git("rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{branch}")
        ahead = git("merge-base", "--is-ancestor", sha, f"refs/remotes/origin/{base}")
        if tip[1] == sha or ahead[0] == 0:
            logger.info("[pr-endgame] gitlab push skipped: nothing new to push")
            return
        # No LFS upload for GitLab yet: never publish pointers without objects.
        attrs = ":(glob)**/.gitattributes"
        if git("grep", "-q", "-F", "-e", "filter=lfs", sha, "--", attrs)[0] != 1:
            logger.warning("[pr-endgame] gitlab push skipped: the branch uses LFS")
            return
        common = Path(git("rev-parse", "--path-format=absolute", "--git-common-dir")[1])
        shallow = _shallow_list(common / "shallow")
        if shallow is None:
            logger.warning("[pr-endgame] gitlab push skipped: unsafe shallow file")
            return
        with (
            tempfile.TemporaryDirectory(prefix="aif-gl-push-") as tmp,
            _git_askpass_env("oauth2", token) as cred,
        ):
            env = {**child_env(), **cred, "GIT_CONFIG_GLOBAL": os.devnull}
            # git ignores the variable the chart uses for a private CA.
            ca = os.environ.get("GIT_SSL_CAINFO") or os.environ.get("SSL_CERT_FILE")
            if ca:
                env["GIT_SSL_CAINFO"] = ca
            git("init", "--bare", "--quiet", tmp, env=env)
            alternates = Path(tmp, "objects", "info", "alternates")
            alternates.write_text(f"{common / 'objects'}\n")
            if shallow:
                Path(tmp, "shallow").write_bytes(shallow)
            if _paused(spec_dir):
                return
            rc, _, _ = git(
                "--git-dir",
                tmp,
                "-c",
                "http.followRedirects=false",  # a redirect must not get the token
                "-c",
                "credential.helper=",  # a system helper must not see or store it
                "push",
                "--",
                url,
                f"{sha}:refs/heads/{branch}",
                env=env,
            )
        if rc != 0:  # never log git's text: it can quote files of the checkout
            logger.warning("[pr-endgame] gitlab push failed: git exit %d", rc)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        logger.warning("[pr-endgame] gitlab push failed: %s", type(exc).__name__)


async def _gitlab_open_mr(  # noqa: PLR0911, PLR0913 - one linear flow
    client: Any,
    pid: str,
    branch: str,
    base: str,
    spec_dir: Path,
    spec_id: str,
    trusted: object,
    review_tier: str | None,
    review_tier_floor: str | None,
    expected_head: str | None,
) -> tuple[int | None, dict[str, Any] | None]:
    """Create (or recover) the draft MR. Returns (iid, None) or (None, failure)."""
    title, body = _pr_title_body(spec_dir, spec_id)
    body = f"{body}\n\n{review_tier_note(spec_dir, review_tier, trusted=trusted)}"
    if review_tier_floor:
        body = (
            f"{body}\n\n> {PATH_RISK_FLOOR_NOTE} "
            f"{_describe_tier(review_tier)} -> {_describe_tier(review_tier_floor)}."
        )
    # GitLab runs "/quick actions" found in a new MR description (e.g. a
    # `/target_branch` line from issue text): keep every line inert.
    body = re.sub(r"(?m)^([ \t]*)/", "\\1\u200b/", body)
    iid: Any = None
    try:
        created = await client.create_pr(
            source_branch=branch, target_branch=base, title=title, body=body, draft=True
        )
        iid = created.get("number") if isinstance(created, dict) else None
    except Exception as exc:  # noqa: BLE001
        fail = {"ok": False, "reason": "create_pr_error", "error": str(exc)[:300]}
        try:
            found = await client.api_get(
                f"/api/v4/projects/{pid}/merge_requests",
                {"source_branch": branch, "target_branch": base, "state": "opened"},
            )
        except Exception:  # noqa: BLE001
            return None, fail
        same = [
            m
            for m in (found if isinstance(found, list) else [])
            if isinstance(m, dict)
            and m.get("source_branch") == branch
            and m.get("target_branch") == base
            and m.get("source_project_id") == m.get("target_project_id")
            and (m.get("draft") or m.get("work_in_progress"))
        ]
        if len(same) != 1:
            return None, fail
        iid = same[0].get("iid")
    if type(iid) is not int or iid <= 0:
        return None, {"ok": False, "reason": "pr_not_created"}
    try:
        mr = await client.api_get(f"/api/v4/projects/{pid}/merge_requests/{iid}")
        sha = mr.get("sha") if isinstance(mr, dict) else None
    except Exception:  # noqa: BLE001
        sha = None
    if not isinstance(sha, str) or not sha:
        return None, {"ok": False, "reason": "head_unavailable", "pr": iid}
    # Trust the read-back, not the create or list response: right base, still a draft.
    if (
        mr.get("target_branch") != base
        or mr.get("source_branch") != branch
        or not (mr.get("draft") or mr.get("work_in_progress"))
    ):
        return None, {"ok": False, "reason": "create_pr_error", "pr": iid}
    if expected_head and sha != expected_head:
        return None, {"ok": False, "reason": "head_mismatch", "pr": iid}
    return iid, None


@dataclass
class _GitLabMR:
    """The host side of the GitLab watcher: read, note and mark one MR ready."""

    client: Any
    spec_dir: Path
    pid: str
    iid: int
    branch: str
    base: str
    loop: asyncio.AbstractEventLoop
    seen: dict[str, Any] | None = None  # the MR as `head` last read it

    @property
    def path(self) -> str:
        return f"/api/v4/projects/{self.pid}/merge_requests/{self.iid}"

    async def _read(self) -> dict[str, Any] | None:
        try:
            mr = await self.client.api_get(self.path)
        except Exception:  # noqa: BLE001
            return None
        return mr if isinstance(mr, dict) else None

    async def _note(self, body: str) -> None:
        try:
            await self.client.api_post(f"{self.path}/notes", {"body": body})
        except Exception:  # noqa: BLE001 - the read-back decides
            logger.debug("[pr-endgame] gitlab %s note failed", body, exc_info=True)

    async def head(self) -> str | None:
        mr = await self._read()
        if mr is None:
            return None
        self.seen = mr
        sha = mr.get("sha")
        return sha if isinstance(sha, str) and sha else None

    def host_ci(self, sha: str) -> bool | None:  # runs in the gate's worker thread
        pipe = self.seen.get("head_pipeline") if self.seen else None
        if not isinstance(pipe, dict):
            return None
        return pipe.get("sha") == sha and pipe.get("status") == "success"

    def write_evidence(self, block: str) -> bool:  # worker thread -> loop
        try:
            asyncio.run_coroutine_threadsafe(
                self.client.api_post(f"{self.path}/notes", {"body": block}), self.loop
            ).result(60)
            return True
        except Exception:  # noqa: BLE001
            return False

    def _unchanged(self, mr: dict[str, Any], verified: str) -> bool:
        return (
            mr.get("state"),
            mr.get("sha"),
            mr.get("source_branch"),
            mr.get("target_branch"),
        ) == ("opened", verified, self.branch, self.base)

    async def ready(self, verified: str) -> bool | None:
        mr = await self._read()
        if mr is None:
            return None  # look again, as `head` does on a read error
        if not self._unchanged(mr, verified):
            return False
        if _paused(self.spec_dir):  # right before the publish
            return None
        await self._note("/ready")
        mr = await self._read()
        if mr is not None and self._unchanged(mr, verified):
            return not (mr.get("draft") or mr.get("work_in_progress"))
        # Changed or unreadable: GitLab has no conditional ready, so back to draft.
        await self._note("/draft")
        return False

    async def label(self, name: str) -> None:
        issue = _provenance_issue(self.spec_dir)
        if issue is None:
            return
        try:
            await self.client.api_post(
                f"/api/v4/projects/{self.pid}/issues/{issue}/notes",
                {
                    "body": '/unlabel ~"factory:building" ~"factory:verifying" '
                    '~"factory:done" ~"factory:needs-human"\n'
                    f'/label ~"{name}"'
                },
            )
        except Exception:  # noqa: BLE001
            logger.debug("[pr-endgame] gitlab issue label skipped", exc_info=True)


async def _run_gitlab_endgame(  # noqa: PLR0913 - mirrors run_pr_endgame
    *,
    spec_dir: Path,
    spec_id: str,
    trusted: object,
    branch: str,
    base: str,
    repo: str,
    expected_head: str | None,
    review_tier: str | None,
    review_tier_floor: str | None,
    project_id: str | None,
    adopted_pr: int | None,
    runner: Runner,
    background: bool,
    worktree: Path,
) -> dict[str, Any]:
    """GitLab endgame: push a local-only branch, draft MR, verify the exact head,
    mark ready. Never merges, never runs ``gh``. Never raises."""
    client = _gitlab_client(project_id, repo)
    if client is None:
        logger.info(
            "[pr-endgame] %s: no gitlab provider for %s",
            sanitize_log(spec_id),
            sanitize_log(repo),
        )
        return {
            "ok": False,
            "reason": "provider_unavailable",
            "provider": "gitlab",
            "repo": repo,
        }
    if adopted_pr is None and _paused(spec_dir):
        return {"ok": False, "reason": "paused"}
    pid = urllib.parse.quote(repo, safe="")
    if adopted_pr is None:
        await asyncio.to_thread(
            _push_gitlab_branch,
            spec_dir,
            spec_id,
            str(project_id),
            client,
            repo,
            branch,
            base,
            worktree,
            expected_head,
        )
        if _paused(spec_dir):
            return {"ok": False, "reason": "paused"}
        iid, failure = await _gitlab_open_mr(
            client,
            pid,
            branch,
            base,
            spec_dir,
            spec_id,
            trusted,
            review_tier,
            review_tier_floor,
            expected_head,
        )
        if failure is not None or iid is None:
            return failure or {"ok": False, "reason": "pr_not_created"}
    else:
        iid = adopted_pr
    try:
        from pfactory.tfactory_client import send_pr_attach  # noqa: PLC0415

        await send_pr_attach(spec_dir, spec_id, iid, f"gitlab:{repo}")
    except Exception:  # noqa: BLE001 - attach is best-effort
        logger.debug("[pr-endgame] gitlab PR attach skipped", exc_info=True)

    mr = _GitLabMR(client, spec_dir, pid, iid, branch, base, asyncio.get_running_loop())
    gate = _build_merge_gate(
        spec_dir,
        spec_id,
        ("", repo),
        trusted,
        review_tier,
        review_tier_floor,
        False,
        runner,
        base,
        pr=iid,
        verdict_only=True,
        evidence_host=(mr.host_ci, mr.write_evidence),
    )
    coro = _finish_adopted_pr(iid, gate, mr.head, mr.ready, mr.label)
    if background:
        task = asyncio.create_task(coro)
        _BACKGROUND_TASKS.add(task)
        task.add_done_callback(_BACKGROUND_TASKS.discard)
        return {"ok": True, "pr": iid, "watching": True}
    return {"ok": True, "watching": False, **(await coro)}


async def run_pr_endgame(  # noqa: PLR0911, PLR0912, PLR0915 - existing state machine
    *,
    spec_dir: Path,
    spec_id: str,
    trusted: object,
    worktree: Path,
    branch: str,
    expected_head: str | None = None,
    base: str,
    repo: str,
    provider: str = "github",
    auto_merge: bool = False,
    review_tier: str | None = None,
    review_tier_floor: str | None = None,
    reviewer: str = "aifactory",
    review_fn: Callable[[], ReviewState] | None = None,
    fix_fn: Callable[[list], bool] | None = None,
    conflict_fixer: ConflictFixer | None = None,
    conflict_ready: Callable[[], bool] | None = None,
    busy: Callable[[], Awaitable[bool]] | None = None,
    claim: Callable[[], Awaitable[FixerClaim | None]] | None = None,
    on_pr_opened: Callable[[int], None] | None = None,
    re_test: Callable[[], None] | None = None,
    project_id: str | None = None,
    runner: Runner = _default_runner,
    background: bool = True,
    adopted_pr: int | None = None,
) -> dict:
    """Drive the endgame: open a PR, request a Copilot review, then (in the
    background) wait for Copilot's verdict and merge+re-test only on a clean
    Copilot approval when ``auto_merge`` is set.

    Caller guards with ``is_auto_pr_enabled(project_path)`` and resolves
    ``auto_merge`` via ``is_auto_merge_enabled(project_path)``. Returns once the
    PR is opened; the verdict-watch runs as a background task unless
    ``background=False`` (tests await it inline). Never raises.

    ``provider="gitlab"`` opens a draft MR and marks it ready on a verified
    head (a local-only branch is pushed first; no ``gh``, no merge); see ``_run_gitlab_endgame``.
    """
    # RFC-0020 3.5, Factory#366: GitHub runs the `gh` endgame below, GitLab
    # runs `_run_gitlab_endgame` (draft MR, verify, ready, never merge), and any
    # other host is refused loudly: the branch is already pushed, the merge
    # request is the tenant's to open.
    if not _is_github(provider) and not _is_gitlab(provider):
        logger.info(
            "[pr-endgame] skipping the auto-PR for %s: %s is not GitHub, and the "
            "endgame is gh-CLI-driven. Push is done; open the merge request there.",
            sanitize_log(spec_id),
            sanitize_log(provider),
        )
        return {
            "ok": False,
            "reason": "provider_not_github",
            "provider": provider,
            "repo": repo,
        }
    if _is_gitlab(provider):
        auto_merge = False  # GitLab never merges here (spec D1)

    # RFC-0011 / RFC-0013 merge policy (#1158, #637). `AIFACTORY_AUTO_MERGE`
    # stays the master switch; the policy may only ever make it STRICTER, never
    # looser -- the same "may only tighten" rule merge_policy applies to its
    # deployment overlay. So a `factory:hard` task (reviewTier=blocking) cannot
    # auto-merge even with the flag on, and neither can a `factory:low` task
    # whose recorded TFactory verdict is a handback.
    #
    # The decision is made here rather than at the call site because every route
    # into the endgame passes through this function. The tier is READ by
    # `gather_pr_context` (which already parses task_metadata.json for the base
    # branch) and passed in, so this feature adds no second filesystem path
    # built from a request-supplied spec id.
    from server.services.trusted_contract import adopted_handoff  # noqa: PLC0415

    try:
        adopted = adopted_handoff(spec_dir, trusted)
    except ValueError:
        return {"ok": False, "reason": "untrusted_adopted_handoff"}
    if adopted:
        from trusted_plan import _safe_branch  # noqa: PLC0415

        signed_provider, signed_repo = _parse_repo_ref(adopted["repo"])
        if (
            not _safe_branch(base)
            or base == adopted["source_branch"]
            or branch != adopted["source_branch"]
            or repo != signed_repo
            or provider != signed_provider
            or (adopted.get("base_ref") and base != adopted["base_ref"])
            or (adopted_pr is not None and adopted_pr != adopted["pr_number"])
        ):
            return {"ok": False, "reason": "adopted_handoff_mismatch"}
        adopted_pr = adopted["pr_number"]
        auto_merge = False
    elif adopted_pr is None:
        try:
            meta = json.loads((spec_dir / "task_metadata.json").read_text())
            adopted_pr = meta.get("pr_number") if isinstance(meta, dict) else None
        except (OSError, ValueError):
            logger.debug("[pr-endgame] could not read task PR metadata", exc_info=True)
    if type(adopted_pr) is not int or adopted_pr <= 0:
        adopted_pr = None
    auto_merge = (
        False
        if adopted_pr
        else auto_merge and not await _handback_on_record(spec_dir, spec_id)
    )
    human_approval_required = False
    if auto_merge:
        # PR-open policy needs prospective green; the merge gate checks real evidence.
        def _prospective() -> dict[str, object]:
            return {"tfactory_verdict": "pass", "host_ci_green": True}

        disposition = merge_disposition(
            spec_dir,
            review_tier,
            trusted=trusted,
            fetch_signals=_prospective,
            floor=review_tier_floor,
        )
        if disposition != AUTO_MERGE_DISPOSITION and _clears_with_human_approval(
            spec_dir,
            review_tier,
            trusted,
            fetch_signals=_prospective,
            floor=review_tier_floor,
        ):
            logger.info(
                "[pr-endgame] %s: auto-merge waits for a human GitHub approval "
                "of the head commit",
                sanitize_log(spec_id),
            )
            human_approval_required = True
        elif disposition != AUTO_MERGE_DISPOSITION:
            # A CONSTANT, never the raw value: reviewTier comes off disk, and
            # interpolating file content into a log record lets a crafted value
            # forge log entries (py/log-injection). `disposition` is one of
            # merge_policy's three literals, so it is safe as-is.
            logger.info(
                "[pr-endgame] %s: auto-merge withheld, merge policy says %s "
                "(reviewTier=%s; AIFACTORY_AUTO_MERGE is on but the policy is "
                "stricter)",
                sanitize_log(spec_id),
                disposition,
                sanitize_log(_describe_tier(review_tier)),
            )
            auto_merge = False

    if _is_gitlab(provider):
        return await _run_gitlab_endgame(
            spec_dir=spec_dir,
            spec_id=spec_id,
            trusted=trusted,
            branch=branch,
            base=base,
            repo=repo,
            expected_head=expected_head,
            review_tier=review_tier,
            review_tier_floor=review_tier_floor,
            project_id=project_id,
            adopted_pr=adopted_pr,
            runner=runner,
            background=background,
            worktree=worktree,
        )

    parts = _split_repo(repo)
    if parts is None:
        return {"ok": False, "reason": "no_repo", "repo": repo}
    owner, name = parts

    scope = await asyncio.to_thread(
        run_scope_check, spec_dir, spec_id, base, worktree, expected_head, runner
    )

    if adopted_pr:
        # The build handoff owns the leased push; PR endgame only observes origin.
        try:
            from pfactory.tfactory_client import send_pr_attach  # noqa: PLC0415

            await send_pr_attach(spec_dir, spec_id, adopted_pr, repo)
        except Exception:  # noqa: BLE001 - attach is best-effort
            logger.debug("[pr-endgame] adopted PR attach skipped", exc_info=True)
        gate = _build_merge_gate(
            spec_dir,
            spec_id,
            (owner, name),
            trusted,
            review_tier,
            review_tier_floor,
            False,
            runner,
            base,
            pr=adopted_pr,
            verdict_only=True,
        )
        coro = _finish_adopted_pr(
            adopted_pr,
            gate,
            head=lambda: asyncio.to_thread(_pr_head, owner, name, adopted_pr, runner),
            ready=lambda current: _github_ready(
                spec_dir, (owner, name), adopted_pr, current, runner
            ),
            label=lambda lbl: _adopted_issue_label(
                spec_dir, project_id, f"{owner}/{name}", lbl
            ),
        )
        if background:
            task = asyncio.create_task(coro)
            _BACKGROUND_TASKS.add(task)
            task.add_done_callback(_BACKGROUND_TASKS.discard)
            return {"ok": True, "pr": adopted_pr, "watching": True}
        return {"ok": True, "watching": False, **(await coro)}

    title, body = _pr_title_body(spec_dir, spec_id)
    body = f"{body}\n\n{review_tier_note(spec_dir, review_tier, trusted=trusted)}"
    if review_tier_floor:
        # Advisory rollout (#1456): tell the human reviewer what the paths say,
        # even while the floor is not yet allowed to withhold the merge. Both
        # tiers go through _describe_tier, so nothing off disk is echoed.
        body = (
            f"{body}\n\n> {PATH_RISK_FLOOR_NOTE} "
            f"{_describe_tier(review_tier)} -> {_describe_tier(review_tier_floor)}."
        )
    note = scope_check.scope_note(scope)
    if note:
        body = f"{body}\n\n{note}"
    try:
        pr = await asyncio.to_thread(
            lambda: create_pr(
                worktree=worktree,
                branch=branch,
                base=base,
                title=title,
                body=body,
                expected_head=expected_head,
                runner=pause_checked(spec_dir, runner),
            )
        )
    except HTTPException as exc:
        logger.info("[pr-endgame] %s: no PR, %s", sanitize_log(spec_id), exc.detail)
        return {"ok": False, "reason": "paused"}
    except Exception as exc:  # noqa: BLE001 — endgame must never break completion
        error = client_error(logger, "[pr-endgame] create_pr error", exc)
        return {"ok": False, "reason": "create_pr_error", "error": error}
    if pr is None:
        return {"ok": False, "reason": "pr_not_created"}

    merge_gate = (
        _build_merge_gate(
            spec_dir,
            spec_id,
            (owner, name),
            trusted,
            review_tier,
            review_tier_floor,
            human_approval_required,
            runner,
            base,
            pr=pr,
        )
        if auto_merge
        else None
    )
    merge_gate = _with_receipt_veto(merge_gate, spec_dir, asyncio.get_running_loop())

    def _stale() -> dict[str, object] | None:
        try:
            head = _pr_head(owner, name, pr, runner)
            found = (
                stale_verification(spec_dir, spec_id, head, owner, name, runner)
                if head
                else None
            )
            if not found or found.pop("compared") != "different":
                return None  # unknown is not reported as stale
            link = _reverify_path(spec_dir, spec_id, project_id, head)
            if project_id and link is None:
                found["detail"] = REVERIFY_BLOCKED
                logger.info("[pr-endgame] pr=%d: %s", pr, REVERIFY_BLOCKED)
            return {**found, "reverify": link}
        except Exception:  # noqa: BLE001 - the reason is best-effort
            return None

    # Kick off the chosen reviewer now that the PR exists. Copilot is requested
    # via GitHub; the aifactory reviewer is triggered by the caller's
    # on_pr_opened (it has the review engine + project id).
    if reviewer == "copilot":
        await asyncio.to_thread(request_copilot_review, owner, name, pr, runner=runner)
    elif reviewer != "copilot-ruleset" and on_pr_opened is not None:
        try:
            on_pr_opened(pr)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[pr-endgame] on_pr_opened (reviewer trigger) failed: %s", exc
            )
    logger.info(
        "[pr-endgame] opened PR #%s for %s (reviewer=%s, auto_merge=%s)",
        sanitize_log(pr),
        sanitize_log(spec_id),
        sanitize_log(reviewer),
        sanitize_log(auto_merge),
    )

    coro = watch_and_finish(
        owner=owner,
        repo=name,
        pr=pr,
        auto_merge=auto_merge,
        require_copilot=(reviewer in ("copilot", "copilot-ruleset")),
        review_fn=review_fn,
        fix_fn=fix_fn,
        conflict_fixer=conflict_fixer,
        conflict_ready=conflict_ready,
        busy=busy,
        claim=claim,
        worktree=str(worktree),
        base_branch=base,
        on_approved_merged=lambda: _after_merge(
            project_id, spec_id, owner, name, pr, branch, re_test, runner
        ),
        runner=runner,
        human_approval_required=human_approval_required,
        merge_gate=merge_gate,
        merge_body=trailer_block(spec_dir) or None,
        spec_dir=spec_dir,
        stale_fn=_stale if merge_gate is not None else None,
    )
    if background:
        # A strong reference, held until the watcher finishes. The event loop
        # keeps only a WEAK one, so a bare `create_task(coro)` can be garbage
        # collected mid-flight -- silently, with no exception and no log --
        # after this function has already told the caller `watching: true`.
        task = asyncio.create_task(coro)
        _BACKGROUND_TASKS.add(task)
        task.add_done_callback(_BACKGROUND_TASKS.discard)
        return {"ok": True, "pr": pr, "watching": True}
    result = await coro
    return {"ok": True, "pr": pr, "watching": False, **result}
