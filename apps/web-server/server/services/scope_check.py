"""Run the declared-scope check for the commit a PR is about to publish (#2277).

``check`` measures ``origin/<base>...<head>`` against the files the task's plan
declares (``artifact_scope.declared_scope``), records the result under
``scopeCheck`` in ``task_metadata.json`` and returns it. It only reports: it
never raises and never withholds a PR. A failed measurement is recorded with its
``reason``. ``scope_note`` renders the result for a PR body.
"""

import json
import logging
import re
from collections.abc import Callable, Mapping
from pathlib import Path, PurePosixPath
from typing import Any

from factory_common.logsafe import sanitize_log

import server.utils.subprocess_env  # noqa: F401 - puts apps/backend on sys.path

# isort: split
import artifact_scope
from core.file_utils import write_json_atomic

logger = logging.getLogger(__name__)

_SHA = re.compile(r"[0-9a-fA-F]{40}")
_AUTOMATION = (".github/workflows/", ".github/actions/")
_RULES = ("out-of-plan", "undeclared-dependency", "bad-scope-entry")
_NOTE_LIMIT = 50
_PATH_LIMIT = 300
_NOT_DECLARED = "scope not declared"
_UNMEASURED = "could not be measured: "


def _is_sha(value: object) -> bool:
    return isinstance(value, str) and bool(_SHA.fullmatch(value))


def _declared(  # noqa: PLR0913 - the plan and where to read its text
    plan: object,
    plan_path: str | None,
    approved_head: object,
    head: str | None,
    runner: Callable[..., Any],
    cwd: str,
) -> tuple[artifact_scope.Scope, str]:
    """The declared scope and which copy of ``plan/<slug>.md`` it used.

    A plan the task names but that cannot be read or parsed raises, also when
    there is no commit to read it at.
    """
    if not plan_path:
        return artifact_scope.declared_scope(plan, None), "none"
    ref = approved_head if _is_sha(approved_head) else head if _is_sha(head) else None
    if not ref:
        raise artifact_scope.UnreadableError("no commit to read the plan at")
    plan_ref = "approved" if ref is approved_head else "head"
    shown = runner(["git", "show", f"{ref}:{plan_path}"], cwd)
    if not shown.ok:
        raise artifact_scope.UnreadableError(f"plan not readable at {plan_ref}")
    return artifact_scope.declared_scope(plan, shown.out), plan_ref


def _pinned_dirs(
    head: str, runner: Callable[..., Any], cwd: str
) -> set[PurePosixPath] | None:
    """Directories holding a vendored-copy pin in the commit *head*."""
    tree = runner(
        ["git", "ls-tree", "-r", "-z", "--name-only", "--full-tree", head], cwd
    )
    if not tree.ok:
        return None
    paths = map(PurePosixPath, tree.out.split("\0"))
    return {p.parent for p in paths if p.name == ".hub-sha"}


def _measure(  # noqa: PLR0911, PLR0913 - one return per reason; mirrors check()
    result: dict[str, Any],
    spec_dir: Path,
    spec_id: str,
    base: str,
    worktree: Path,
    head: str | None,
    read_provenance: Callable[[], tuple[str | None, object]],
    runner: Callable[..., Any],
) -> str:
    """Fill *result*; return why nothing was measured, or ``""``."""
    cwd = str(worktree)
    plan_path, approved_head = read_provenance()
    try:
        plan = json.loads((spec_dir / "implementation_plan.json").read_text())
    except FileNotFoundError:
        plan = {}
    scope, plan_ref = _declared(plan, plan_path, approved_head, head, runner, cwd)
    result["plan_ref"] = plan_ref
    if scope.files is None:
        return _NOT_DECLARED
    result["declared"] = True
    result["dependencies_checked"] = plan_ref != "none"

    if not _is_sha(head):
        return _UNMEASURED + "no resolved head commit"
    if base.startswith("-") or re.search(r"\s|\.\.", base):
        return _UNMEASURED + "unsafe base branch name"
    rng = f"origin/{base}...{head}"
    diff = [
        "git",
        "--literal-pathspecs",
        "diff",
        "--no-ext-diff",
        "--no-textconv",
        "--text",
    ]
    names = runner([*diff, "--name-status", "-M", "-z", rng], cwd)
    if not names.ok:
        return _UNMEASURED + "git diff failed"
    changed = artifact_scope.changed_paths(names.out)
    diffs: dict[str, str] = {}
    pinned: set[PurePosixPath] | None = set()
    if result["dependencies_checked"]:
        pinned = _pinned_dirs(str(head), runner, cwd)
        if pinned is None:
            return _UNMEASURED + "git ls-tree failed"
        for path in changed:
            if path.startswith(_AUTOMATION):
                one = runner([*diff, rng, "--", path], cwd)
                if not one.ok:
                    return _UNMEASURED + "git diff failed"
                diffs[path] = one.out
    found = artifact_scope.findings_for_scope(
        scope,
        changed,
        diffs,
        worktree,
        Path(plan_path).stem if plan_path else spec_id,
        check_dependencies=result["dependencies_checked"],
        pinned=pinned,
    )
    result["findings"] = [{"rule": f.rule, "path": f.path} for f in found]
    result["measured"] = True
    return ""


def _record(spec_dir: Path, result: dict[str, Any]) -> None:
    path = spec_dir / "task_metadata.json"
    try:
        meta = json.loads(path.read_text())
        if isinstance(meta, dict):
            meta["scopeCheck"] = result
            write_json_atomic(path, meta)
    except (OSError, ValueError, TypeError, RecursionError) as exc:
        logger.debug("[scope-check] record not written: %s", type(exc).__name__)


def _blank(head: str | None) -> dict[str, Any]:
    return {
        "head": head,
        "declared": False,
        "measured": False,
        "dependencies_checked": False,
        "plan_ref": "none",
        "reason": "",
        "findings": [],
    }


def unmeasured(head: str | None, exc: Exception) -> dict[str, Any]:
    """The result for an unexpected error: the type name only, never its message."""
    return _blank(head) | {"reason": _UNMEASURED + type(exc).__name__}


def check(  # noqa: PLR0913 - one record per PR head
    spec_dir: Path,
    spec_id: str,
    base: str,
    worktree: Path,
    head: str | None,
    *,
    read_provenance: Callable[[], tuple[str | None, object]],
    runner: Callable[..., Any],
) -> dict[str, Any]:
    """Measure, record and return the scope check for *head*; never raises.

    *head* is the commit the caller is about to publish, or ``None`` when it
    resolved none: without a 40-hex SHA nothing is diffed (a branch name can
    move between the check and the push). *read_provenance* returns the task's
    plan path and approved head; it is called inside the error boundary.
    """
    result = _blank(head)
    try:
        result["reason"] = _measure(
            result,
            spec_dir,
            spec_id,
            base,
            worktree,
            head,
            read_provenance,
            runner,
        )
    except Exception as exc:  # noqa: BLE001 - a report-only measurement must never break the endgame
        # Type name only: TimeoutExpired's message and traceback carry argv,
        # and argv carries paths.
        result["reason"] = _UNMEASURED + type(exc).__name__
    try:
        _record(spec_dir, result)
        rules = [f["rule"] for f in result["findings"]]
        logger.info(
            "[scope-check] %s: declared=%s measured=%s reason=%s "
            "out-of-plan=%d undeclared-dependency=%d bad-scope-entry=%d",
            sanitize_log(spec_id),
            result["declared"],
            result["measured"],
            sanitize_log(result["reason"] or "-"),
            *(rules.count(rule) for rule in _RULES),
        )
    except Exception as exc:  # noqa: BLE001 - as above: recording is report-only too
        return unmeasured(head, exc)
    return result


def scope_note(result: Mapping[str, object] | None) -> str:
    """The PR-body section for *result*, or ``""`` when there is nothing to say."""
    if not isinstance(result, Mapping):
        return ""
    findings = result.get("findings")
    reason = str(result.get("reason", ""))
    title = "**Scope check (report)**"
    if reason.startswith(_UNMEASURED):
        return f"{title}\n{reason[0].upper()}{reason[1:]}. Not blocking."
    if not isinstance(findings, list) or not findings:
        return ""
    lines = [
        title,
        "The build changed paths its plan does not declare (AIFactory#2277). "
        "Not blocking.",
    ]
    for finding in findings[:_NOTE_LIMIT]:
        item = finding if isinstance(finding, Mapping) else {}
        rule = item.get("rule")
        path = re.sub(r"[`\x00-\x1f\x7f]", "", str(item.get("path", "")))
        lines.append(
            f"- {rule if rule in _RULES else 'finding'}: `{path[:_PATH_LIMIT]}`"
        )
    if len(findings) > _NOTE_LIMIT:
        lines.append(f"… and {len(findings) - _NOTE_LIMIT} more")
    return "\n".join(lines)
