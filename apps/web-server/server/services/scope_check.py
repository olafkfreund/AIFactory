"""Run the declared-scope check for the commit a PR is about to publish (#2277).

``check`` measures ``origin/<base>...<head>`` against the files the task's plan
declares (``artifact_scope.declared_scope``), records the result under
``scopeCheck`` in ``task_metadata.json`` and returns it. It never raises: under
the default ``report`` policy a failed measurement changes nothing, and under
``block`` it withholds the PR (``blocked``). ``scope_note`` renders the findings
for a PR body.
"""

import json
import logging
import re
from collections.abc import Callable, Mapping
from pathlib import Path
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
    """The declared scope and which copy of ``plan/<slug>.md`` it used."""
    ref = approved_head if _is_sha(approved_head) else head if _is_sha(head) else None
    if plan_path and ref:
        shown = runner(["git", "show", f"{ref}:{plan_path}"], cwd)
        if shown.ok:
            try:
                scope = artifact_scope.declared_scope(plan, shown.out)
            except artifact_scope.UnreadableError:
                pass
            else:
                return scope, "approved" if ref is approved_head else "head"
    return artifact_scope.declared_scope(plan, None), "none"


def _measure(  # noqa: PLR0913 - mirrors check()
    result: dict[str, Any],
    spec_dir: Path,
    spec_id: str,
    base: str,
    worktree: Path,
    head: str | None,
    plan_path: str | None,
    approved_head: object,
    runner: Callable[..., Any],
) -> None:
    cwd = str(worktree)
    try:
        plan = json.loads((spec_dir / "implementation_plan.json").read_text())
    except (OSError, ValueError):
        plan = {}
    scope, plan_ref = _declared(plan, plan_path, approved_head, head, runner, cwd)
    result["plan_ref"] = plan_ref
    if scope.files is None:
        return
    # Set before any diff: an error from here on fails closed under ``block``.
    result["declared"] = True
    result["dependencies_checked"] = plan_ref != "none"

    if not _is_sha(head) or base.startswith("-") or re.search(r"\s|\.\.", base):
        return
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
        return
    changed = artifact_scope.changed_paths(names.out)
    diffs: dict[str, str] = {}
    if result["dependencies_checked"]:
        for path in changed:
            if path.startswith(_AUTOMATION):
                one = runner([*diff, rng, "--", path], cwd)
                if not one.ok:
                    return
                diffs[path] = one.out
    found = artifact_scope.findings_for_scope(
        scope,
        changed,
        diffs,
        worktree,
        Path(plan_path).stem if plan_path else spec_id,
        check_dependencies=result["dependencies_checked"],
    )
    result["findings"] = [{"rule": f.rule, "path": f.path} for f in found]
    result["measured"] = True


def _record(spec_dir: Path, result: dict[str, Any]) -> None:
    path = spec_dir / "task_metadata.json"
    try:
        meta = json.loads(path.read_text())
        if isinstance(meta, dict):
            meta["scopeCheck"] = result
            write_json_atomic(path, meta)
    except (OSError, ValueError, TypeError, RecursionError) as exc:
        logger.debug("[scope-check] record not written: %s", type(exc).__name__)


def check(  # noqa: PLR0913 - one record per PR head
    spec_dir: Path,
    spec_id: str,
    base: str,
    worktree: Path,
    head: str | None,
    *,
    plan_path: str | None,
    approved_head: object,
    runner: Callable[..., Any],
) -> dict[str, Any]:
    """Measure, record and return the scope check for *head*; never raises.

    *head* is the commit the caller is about to publish, or ``None`` when it
    resolved none: without a 40-hex SHA nothing is diffed (a branch name can
    move between the check and the push).
    """
    result: dict[str, Any] = {
        "policy": artifact_scope.scope_policy(),
        "head": head,
        "declared": False,
        "measured": False,
        "dependencies_checked": False,
        "plan_ref": "none",
        "blocked": False,
        "findings": [],
    }
    errored = False
    try:
        _measure(
            result,
            spec_dir,
            spec_id,
            base,
            worktree,
            head,
            plan_path,
            approved_head,
            runner,
        )
    except Exception as exc:  # noqa: BLE001 - a report-only measurement must never break the endgame
        errored = True
        result["measured"] = False
        result["findings"] = []
        # Type name only: TimeoutExpired's message and traceback carry argv,
        # and argv carries paths.
        logger.debug("[scope-check] measurement failed: %s", type(exc).__name__)
    result["blocked"] = result["policy"] == "block" and (
        errored
        or (result["declared"] and (bool(result["findings"]) or not result["measured"]))
    )
    _record(spec_dir, result)
    rules = [f["rule"] for f in result["findings"]]
    logger.info(
        "[scope-check] %s: policy=%s declared=%s measured=%s blocked=%s "
        "out-of-plan=%d undeclared-dependency=%d bad-scope-entry=%d",
        sanitize_log(spec_id),
        result["policy"],
        result["declared"],
        result["measured"],
        result["blocked"],
        *(rules.count(rule) for rule in _RULES),
    )
    return result


def scope_note(result: Mapping[str, object] | None) -> str:
    """The PR-body section listing the findings of *result*, or ``""``."""
    findings = result.get("findings") if isinstance(result, Mapping) else None
    if not isinstance(findings, list) or not findings or result is None:
        return ""
    policy = result.get("policy")
    title = f" ({policy})" if policy in ("report", "block") else ""
    verdict = "Blocking." if result.get("blocked") is True else "Not blocking."
    lines = [
        f"**Scope check{title}**",
        "The build changed paths its plan does not declare (AIFactory#2277). "
        + verdict,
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
