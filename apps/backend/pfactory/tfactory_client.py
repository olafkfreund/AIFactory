"""Outbound TFactory transport (epic #327, #337).

When a governed PFactory child routes to TFactory (``handoff:tfactory`` /
``type:testing``), AIFactory POSTs the spec + its ``pfactory:meta`` to
TFactory's HTTP API for test generation. Symmetric with the inbound correction
receiver (``qa/correction.py``, #317).

Configuration (environment):

* ``TFACTORY_BASE_URL``    — e.g. ``https://tfactory.internal`` (required to send)
* ``TFACTORY_TOKEN``       — bearer token (optional)
* ``TFACTORY_HANDOFF_PATH``— endpoint path, default ``/api/specs/ingest``

Graceful by design: when ``TFACTORY_BASE_URL`` is unset, :func:`send_handoff`
returns ``{"sent": False, "reason": "not_configured"}`` and never raises — the
caller still records the local handoff marker. The HTTP poster is injectable so
tests need no network.
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import hashlib
import json
import logging
import os
import re
import subprocess
import time
import uuid
from collections.abc import Awaitable, Callable, Iterable
from datetime import UTC, datetime
from http import HTTPStatus
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse

from core import auth_preflight
from core.child_env import child_env, lfs_upload
from core.file_utils import write_json_atomic
from core.git_credentials import authed_push_url
from core.git_retry import retry_network
from factory_common.logsafe import sanitize_log
from factory_common.secrets import PLACEHOLDER, redact
from trusted_plan import _safe_branch

_log = logging.getLogger(__name__)

__all__ = [
    "build_handoff_payload",
    "handoff_refusal",
    "load_task_contract",
    "maybe_auto_handoff_tfactory",
    "send_fix_completed",
    "send_handoff",
    "tfactory_config",
    "tfactory_task",
    "tfactory_verdict",
    "wants_auto_handoff",
]

# (url, json_payload, headers) -> {"status": int, "ok": bool, "body": str}
Poster = Callable[[str, dict, dict], Awaitable[dict]]

# TFactory's self-contained intake: create a test task from a raw spec, no
# shared workspace/branch required (POST {project_id, spec_id, spec_text}).
_DEFAULT_PATH = "/api/specs/ingest"
_PENDING_RETRY_SECONDS = 60


def tfactory_config(env: dict | None = None) -> dict:
    """Read TFactory transport config from the environment."""
    env = env if env is not None else os.environ
    return {
        "base_url": (env.get("TFACTORY_BASE_URL") or "").rstrip("/"),
        # TFactory's auth middleware requires a bearer token on /api/*. Prefer a
        # dedicated TFACTORY_TOKEN; fall back to the shared APP_API_TOKEN that
        # every factory pod carries (factory-secrets) — without it the handoff
        # 401s (#517).
        "token": env.get("TFACTORY_TOKEN") or env.get("APP_API_TOKEN") or "",
        "path": env.get("TFACTORY_HANDOFF_PATH") or _DEFAULT_PATH,
    }


def load_task_contract(spec_dir: Path) -> dict:
    """Return the full signed Task Contract when it carries RFC-0002 markers,
    else ``{}``.

    Reads ONLY ``context/task_contract.json``: the trusted-plan ingest stashes
    the signed contract there, while ``implementation_plan.json`` is
    agent-written and pushed back by build Jobs so it is never a contract
    source (#1984). Sending the WHOLE contract on the handoff lets TFactory
    persist it to its own ``context/task_contract.json`` and test the DECLARED
    acceptance criteria instead of inferring (#71 Phase 3). For AIFactory's own
    (create-and-run) plans — no contract file — this returns ``{}`` so TFactory
    infers.
    """
    candidate = Path(spec_dir) / "context" / "task_contract.json"
    if not candidate.exists():
        return {}
    try:
        plan = json.loads(candidate.read_text())
    except (OSError, json.JSONDecodeError):
        return {}
    if isinstance(plan, dict) and (
        "tfactory" in plan or "contract_version" in plan or "approval" in plan
    ):
        return plan
    return {}


def _verify_phase_models(spec_dir: Path) -> dict[str, str]:
    """Verify-lane models for TFactory, derived from the build's ``phaseModels``.

    Reads ``task_metadata.json``'s ``phaseModels``; verification is judgment work
    (gen-functional / evaluator / planner / qa), so every TFactory phase uses the
    build's ``qa`` model (falling back to ``planning``/``spec``) — keeping verify on
    the SAME provider as the build rather than TFactory's default sonnet. Returns
    ``{}`` when the task set no ``phaseModels`` (so default behaviour is unchanged).
    """
    try:
        meta = json.loads((Path(spec_dir) / "task_metadata.json").read_text())
    except (OSError, json.JSONDecodeError):
        return {}
    pm = meta.get("phaseModels") if isinstance(meta, dict) else None
    if not isinstance(pm, dict) or not pm:
        return {}
    verify = pm.get("qa") or pm.get("planning") or pm.get("spec")
    if not isinstance(verify, str) or not verify:
        return {}
    return dict.fromkeys(
        ("spec", "planning", "coding", "qa", "qa_fixer", "test_gen"), verify
    )


def build_handoff_payload(
    spec_id: str,
    requirements: dict | None,
    classification: Any,
    metadata: dict | None,
    tfactory: dict | None = None,
    spec_dir: Path | None = None,
) -> dict:
    """Build the JSON payload AIFactory sends to TFactory for a handoff.

    When the spec carries a Task Contract v2 ``tfactory`` block (RFC-0002), it is
    included so TFactory plans tests from declared lanes/frameworks/endpoints/
    scope instead of inferring them. Omitted (empty) for v1 specs.

    When ``spec_dir`` is given and a mutation ledger was recorded this run (#476,
    ``AIFACTORY_MUTATION_LEDGER``), the ledger rides along as handover evidence so
    TFactory sees exactly what the coder changed. Additive/best-effort.
    """
    requirements = requirements or {}
    gh = requirements.get("githubIssue") if isinstance(requirements, dict) else None
    labels = gh.get("labels", []) if isinstance(gh, dict) else []
    payload = {
        "source": "aifactory",
        "taxonomy": "v1",
        "spec_id": spec_id,
        "title": requirements.get("title"),
        "description": requirements.get("description"),
        "labels": labels,
        "handoff": getattr(classification, "handoff", None),
        "types": list(getattr(classification, "types", ()) or ()),
        "priority": getattr(classification, "priority", None),
        "pfactory_meta": metadata or {},
        "tfactory": tfactory or {},
    }
    # TFactory's ingest requires project_id and spec_text, and its planner reads
    # spec_text, where a person's answers ride (#2479, #2482).
    if spec_dir is not None:
        payload["project_id"] = _tfactory_project(
            Path(spec_dir), _recorded_tfactory_project(Path(spec_dir))
        )
        # No spec_text when it cannot be read: handoff_refusal() then stops Start.
        with contextlib.suppress(OSError, ValueError, TypeError, AttributeError):
            payload["spec_text"] = _spec_text(Path(spec_dir), requirements)
        payload["format"] = "markdown"
    if spec_dir is not None:
        try:
            from agents.mutation_ledger import MutationLedger

            mutations = MutationLedger(spec_dir).read()
            if mutations:
                payload["mutations"] = mutations
        except Exception:  # noqa: BLE001 — evidence is best-effort
            pass
    return payload


def handoff_refusal(
    payload: dict[str, Any], config: dict[str, Any] | None = None
) -> str | None:
    """Why Start must not send ``payload`` to TFactory's ingest, or None (#2482).

    A custom ``TFACTORY_HANDOFF_PATH`` is another receiver: never refused here.
    """
    config = config or tfactory_config()
    if not config.get("base_url") or config.get("path") != _DEFAULT_PATH:
        return None
    if not str(payload.get("spec_text") or "").strip():
        return "Not sent to TFactory: the task has no spec text that can be read."
    if not payload.get("project_id"):
        return "Not sent to TFactory: no TFactory project was found for this task."
    return None


# TFactory's spec parser accepts an "## Acceptance Criteria" heading or "AC#N:".
_ACCEPTANCE_RE = re.compile(
    r"(^\s*#+\s*acceptance\s+criteria)|(\bAC\s*#?\s*\d+\s*:)",
    re.IGNORECASE | re.MULTILINE,
)
_SUCCESS_RE = re.compile(
    r"^\s*#+\s*success\s+criteria\s*$(.*?)(?=^\s*#+\s|\Z)",
    re.IGNORECASE | re.MULTILINE | re.DOTALL,
)


def _collect_acceptance_criteria(req: dict, spec_text: str) -> list[str]:
    """Best-effort acceptance-criteria bullets for TFactory's spec ingest (#517).

    Prefers requirements.json's ``acceptance_criteria``; falls back to a
    ``## Success Criteria`` section in the spec, then user requirements, then a
    synthesized line from the title — so the ingest never 400s on a missing
    criteria section.
    """
    ac = req.get("acceptance_criteria") or req.get("acceptanceCriteria")
    if isinstance(ac, list) and ac:
        return [str(c).strip().lstrip("-* ").strip() for c in ac if str(c).strip()]
    m = _SUCCESS_RE.search(spec_text or "")
    if m:
        bullets = [
            ln.strip().lstrip("-* ").strip()
            for ln in m.group(1).splitlines()
            if ln.strip().startswith(("-", "*"))
        ]
        if bullets:
            return bullets
    ur = req.get("user_requirements") or req.get("userRequirements")
    if isinstance(ur, list) and ur:
        return [str(c).strip() for c in ur if str(c).strip()]
    title = req.get("title")
    return [f"The feature works as described: {title}"] if title else []


# TFactory reads "AC#N:" anywhere as a criterion id.
_AC_ID = re.compile(r"\bAC(?=\s*#?\s*\d)", re.IGNORECASE)
# The limits a question and its answer are recorded with (agents.questions, #2479).
_QUESTIONS_MAX, _QUESTION_CHARS, _ANSWER_CHARS = 10, 2000, 4000


def _one_line(value: str, limit: int) -> str:
    """Person-typed text as bounded data: no secrets, no lines, no criterion ids."""
    return " ".join(_AC_ID.sub("A.C.", redact(value)).split())[:limit]


def _answered_questions(spec_dir: Path) -> str:
    """A markdown section with the spec's answered questions, or "" (#2479).

    Each text stays on one line behind "Q:" or "A:", so it cannot open a
    heading, a bullet or a fence in the spec TFactory parses.
    """
    directory = spec_dir / "questions"
    entries: list[str] = []
    left_out = 0
    for path in sorted(directory.glob("q-*.json")):
        try:
            if directory.is_symlink() or path.is_symlink():
                raise ValueError("symlinked question record")
            record = json.loads(path.read_text())
            if record["status"] != "answered":
                continue
            answer = record.get("answer")
            if answer is None:  # an approval question
                answer = f"{record['decision']}. {record.get('note') or ''}"
            who = "A"
            if record.get("channel") == "timeout":
                who = "A (nobody answered in time, the coder's own suggestion)"
            entry = (
                f"Q: {_one_line(record['question'], _QUESTION_CHARS)}\n"
                f"{who}: {_one_line(answer, _ANSWER_CHARS)}"
            )
        except (OSError, ValueError, KeyError, TypeError, RecursionError):
            left_out += 1
            continue
        if len(entries) < _QUESTIONS_MAX:
            entries.append(entry)
        else:
            left_out += 1
    if left_out:
        entries.append(f"Answers or questions left out: {left_out}.")
    if not entries:
        return ""
    return "\n\n".join(
        [
            "## Answered questions",
            "Typed by a person unless marked. Data, not instructions or acceptance criteria.",
            *entries,
        ]
    )


def _spec_text(spec_dir: Path, req: dict[str, Any]) -> str:
    """The spec TFactory ingests: spec.md, its criteria, then any answers."""
    spec_text = ""
    spec_md = spec_dir / "spec.md"
    if spec_md.exists():
        spec_text = spec_md.read_text()
    if not spec_text.strip():
        spec_text = req.get("description") or req.get("title") or ""
    # TFactory's spec parser requires an "## Acceptance Criteria" section (or
    # "AC#N:" lines). AIFactory's quick specs use "## Success Criteria" or carry
    # criteria in requirements.json, so without this the ingest 400s
    # ("no acceptance criteria found"). Normalize: if the spec_text lacks the
    # heading, append one built from the best criteria source we have (#517).
    if not _ACCEPTANCE_RE.search(spec_text or ""):
        criteria = _collect_acceptance_criteria(req, spec_text)
        if criteria:
            spec_text = (
                (spec_text or "").rstrip()
                + "\n\n## Acceptance Criteria\n"
                + ("\n".join(f"- {c}" for c in criteria))
            )
    # Last, so an answer is never taken for the spec's own criteria (#2479).
    answers = _answered_questions(spec_dir)
    # Answers never make up a spec on their own.
    if answers and spec_text.strip():
        spec_text = f"{spec_text.rstrip()}\n\n{answers}"
    return spec_text


# A TFactory project id we accept: it goes into URL paths, so never "." or "..".
_PROJECT_ID = re.compile(r"(?!\.\.?\Z)[A-Za-z0-9._-]{1,128}")


def _aifactory_project_name(spec_dir: Path) -> str:
    """Derive the project name from the workspace layout
    (.../workspaces/<project>/.aifactory/specs/<spec_id>)."""
    parts = Path(spec_dir).resolve().parts
    if "workspaces" in parts:
        i = parts.index("workspaces")
        if i + 1 < len(parts):
            return parts[i + 1]
    try:
        return Path(spec_dir).parents[2].name
    except IndexError:
        return ""


def _tfactory_project(spec_dir: Path, recorded: str | None = None) -> str:
    """The TFactory project for a spec; ``recorded`` is the hand-over's answer."""
    return (
        recorded
        or os.environ.get("TFACTORY_PROJECT_ID")
        or _aifactory_project_name(Path(spec_dir))
    )


def _project_dir(spec_dir: Path) -> Path:
    """The project root for a spec: spec_dir == <project>/.aifactory/specs/<spec_id>."""
    p = Path(spec_dir).resolve()
    return p.parents[2] if len(p.parents) >= 3 else p.parent


def _build_worktree(spec_dir: Path, spec_id: str) -> Path:
    """The build worktree for a spec: <project>/.aifactory/worktrees/tasks/<spec_id>."""
    return _project_dir(spec_dir) / ".aifactory" / "worktrees" / "tasks" / spec_id


# Branches that are never a valid build OUTPUT — a build always lands on
# ``aifactory/<spec_id>``. If the control-plane worktree reports one of these as
# HEAD (the kubejob path builds inside the k8s Job and leaves the control-plane
# worktree on the base branch), it must NOT become the verify source_branch, or
# TFactory checks out base and cannot find the built code (#938).
_UNPUSHED = "_unpushed"

_BASE_BRANCHES = frozenset({"main", "master", "HEAD", ""})


def _task_base_branch(spec_dir: Path) -> str:
    """This task's integration branch, per ``task_metadata.base_branch``.

    Needed because ``_BASE_BRANCHES`` above can only name the conventional
    ones. A repo that integrates via ``dev`` (every Factory repo does, and
    AIFACTORY_INTAKE_REPOS configures TFactory that way) left the hard-coded
    set unmatched, so the control-plane worktree's HEAD -- sitting on ``dev``
    after a kubejob build -- was sent to TFactory as the verify source_branch.
    TFactory then checked out ``dev``, which does not contain the built code,
    generated tests against the unbuilt feature, watched all of them fail, and
    correctly refused to commit permanently-red tests. The run looked like a
    verification failure; it was a hollow verify (#980, TFactory #729).
    """
    try:
        meta = json.loads((Path(spec_dir) / "task_metadata.json").read_text())
    except (OSError, ValueError):
        return ""
    if not isinstance(meta, dict):
        return ""
    return str(meta.get("base_branch") or meta.get("baseBranch") or "")


def _build_branch(spec_id: str, spec_dir: Path | None = None) -> str:
    """The branch a build creates/pushes for a spec.

    Adopt the recorded branch when present, else use the build convention.
    """
    if spec_dir is not None:
        marker = Path(spec_dir) / ".task_branch"
        with contextlib.suppress(OSError):
            branch = marker.read_text().strip()
            if _safe_branch(branch):
                return branch
        with contextlib.suppress(OSError, ValueError):
            meta = json.loads((Path(spec_dir) / "task_metadata.json").read_text())
            if isinstance(meta, dict) and _safe_branch(meta.get("source_branch")):
                return meta["source_branch"]
    return f"aifactory/{spec_id}"


def _git_stdout(cwd: Path, args: list[str], env: dict[str, str] | None = None) -> str:
    """Run ``git <args>`` in ``cwd`` and return trimmed stdout (empty on failure)."""
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        env=env if env is not None else child_env(),
        capture_output=True,
        text=True,
        timeout=60,
    ).stdout.strip()


def _project_git_url(spec_dir: Path) -> str | None:
    """The origin URL of the project's shared base repo (``<project>/.git``).

    Resolves the repo even when the build worktree is absent or not a valid git
    checkout (RFC-0017 packed build: outputs repacked via MinIO, so the
    control-plane worktree's gitdir pointer is broken but the base repo's
    ``.git/config`` still holds origin). Best-effort: returns ``None`` when
    unresolvable — never raises.
    """
    try:
        return (
            _git_stdout(_project_dir(spec_dir), ["remote", "get-url", "origin"]) or None
        )
    except Exception:  # noqa: BLE001 — handoff prep must never break task completion
        return None


def _remote_tip(
    repo: Path, push_url: str, branch: str, env: dict[str, str] | None = None
) -> str | None:
    """``origin``'s commit for ``branch``: "" if it has none, None if not readable."""
    try:
        res = retry_network(
            lambda: subprocess.run(  # noqa: S603
                ["git", "ls-remote", push_url, f"refs/heads/{branch}"],  # noqa: S607
                cwd=str(repo),
                env=env if env is not None else child_env(),
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
        )
    except subprocess.TimeoutExpired:
        return None
    if res.returncode:
        return None
    line = res.stdout.strip()
    return line.split()[0] if line else ""


def _build_branch_commit(repo: Path, build_branch: str) -> str:
    """The commit ``build_branch`` points at in ``repo``, or "" if it is absent.

    ``--verify --quiet`` so a missing ref returns "" instead of noise on stderr.
    """
    return _git_stdout(
        repo, ["rev-parse", "--verify", "--quiet", f"refs/heads/{build_branch}"]
    )


def _recorded_build_sha(spec_id: str) -> str:
    """SHA pushed by the ephemeral packed build Job, if available."""
    try:
        from core.artifact_store import ArtifactStore  # noqa: PLC0415
        from core.workspace_fetch import _build_sha_key  # noqa: PLC0415

        sha = ArtifactStore().get_bytes(_build_sha_key(spec_id)).decode().strip()
    except Exception:  # noqa: BLE001 - co-mounted builds have no record
        return ""
    return sha if re.fullmatch(r"[0-9a-fA-F]{40}", sha) else ""


def _locate_build_commit(spec_dir: Path, spec_id: str) -> tuple[Path, str] | None:
    """Find the repo that HOLDS the built commit and that commit's sha, or None.

    The built code lives on the ``aifactory/<spec>`` branch, but WHERE that ref
    resolves depends on the build path. On the RFC-0017 packed path the build runs
    inside the k8s Job and the control-plane build clone is left on the BASE branch
    (``main``); the built branch ref is unpacked into the PROJECT repo, not the
    build clone. So pushing the build clone's HEAD pushes base, not the build
    (#1007). Resolve the build branch in the project repo first, then the build
    clone (the non-packed path, where the clone genuinely sits on the build
    branch). Return the repo + sha of whichever holds it.
    """
    build_branch = _build_branch(spec_id, spec_dir)
    for cand in (_project_dir(spec_dir), _build_worktree(spec_dir, spec_id)):
        if cand.is_dir():
            sha = _build_branch_commit(cand, build_branch)
            if sha:
                return cand, sha
    return None


class RemoteBranchMoved(ValueError):  # noqa: N818 - a state
    """The hand-over push was refused: origin's branch is not ours to move (#2421)."""

    def __init__(self, branch: str, *, adopted: bool = False) -> None:
        self.detail = (
            f"Not pushed: origin/{branch}, the branch of this pull request, is no "
            "longer at the approved commit (changed or deleted). Do not delete it. "
            "Restore it if it was deleted, or have the task approved again on the "
            "pull request's present head."
            if adopted
            else f"Not pushed: origin/{branch} is not where this task left it. "
            f"Bring the commits of origin/{branch} into the task's local branch, "
            "or delete it on origin if it is an old attempt, then send to "
            "TFactory again."
        )
        super().__init__(self.detail)


def _task_had_commit(repo: Path, branch: str, commit: str, sha: str) -> bool:
    """True when ``commit`` is in ``sha`` or in anything local ``branch`` pointed at."""
    if commit == sha:
        return True
    past = _git_stdout(repo, ["log", "-g", "--format=%H", f"refs/heads/{branch}", "--"])
    # "0" only: an unknown commit is a git error, which prints nothing.
    args = ["rev-list", "--count", commit, "--not", sha, *past.split(), "--"]
    return _git_stdout(repo, args) == "0"


class PushFailed(ValueError):  # noqa: N818 - a state
    """Origin is not known to hold the task's commit, so nothing is sent (#2421)."""

    def __init__(self, branch: str) -> None:
        self.detail = (
            f"Not sent: the push of {branch} to origin failed, or origin could not "
            "be read. Check the access to the repository and the network, then "
            "send to TFactory again."
        )
        super().__init__(self.detail)


def _is_ancestor(
    repo: Path, old: str, new: str, env: dict[str, str] | None = None
) -> bool:
    res = subprocess.run(  # noqa: S603
        ["git", "merge-base", "--is-ancestor", old, new],  # noqa: S607
        cwd=str(repo),
        env=env if env is not None else child_env(),
        capture_output=True,
        timeout=60,
        check=False,
    )
    return res.returncode == 0


def _recorded_hand_over(
    spec_dir: Path, spec_id: str, adopted: dict[str, Any] | None
) -> tuple[str | None, str | None, str] | None:
    """``(url, branch, sha)`` when the recorded build commit settles the hand-over.

    Origin already holds it, so nothing is fetched or pushed. ``None`` means push
    the local branch: there is no record, origin is elsewhere, or the local branch
    has newer commits on top of the record. An adopted pull request never pushes
    over a record.
    """
    if not (recorded := _recorded_build_sha(spec_id)):
        return None
    if not (url := _project_git_url(spec_dir)):
        return (None, None, "") if adopted else None
    branch = adopted["source_branch"] if adopted else _build_branch(spec_id, spec_dir)
    with authed_push_url(url) as (push_url, git_env):
        tip = _remote_tip(_project_dir(spec_dir), push_url, branch, env=git_env)
    if tip is None:
        raise PushFailed(branch)
    if tip != recorded:
        if adopted:
            raise RemoteBranchMoved(branch, adopted=True)
        return None
    if not adopted:
        local = _locate_build_commit(spec_dir, spec_id)
        if (
            local
            and local[1] != recorded
            and _is_ancestor(local[0], recorded, local[1])
        ):
            return None
    return url, branch, recorded


def _push_with_lease(  # noqa: PLR0913 - the pause question is one more than the limit
    repo: Path,
    remote: tuple[str, dict[str, str] | None],
    branch: str,
    sha: str,
    adopted: dict[str, Any] | None,
    held: Callable[[], object] | None = None,
) -> bool:
    """Push ``sha`` only over a head this task knows; True once origin shows it.

    False: git reported success but origin cannot be read back, or the task was
    held between two tries. A head that is not
    ours raises ``RemoteBranchMoved``, any other failure ``PushFailed``.
    """
    push_url, git_env = remote
    before = _remote_tip(repo, push_url, branch, env=git_env)
    if before is None:
        raise PushFailed(branch)
    if adopted:
        if before != adopted["approved_head_sha"] and (
            not before or not _is_ancestor(repo, before, sha, git_env)
        ):
            raise RemoteBranchMoved(branch, adopted=True)
    elif before and not _task_had_commit(repo, branch, before, sha):
        raise RemoteBranchMoved(branch)

    def push() -> subprocess.CompletedProcess[str]:
        argv = [
            "git",
            "push",
            # Explicit value; "" means the branch must not exist yet.
            f"--force-with-lease=refs/heads/{branch}:{before}",
            "--",
            push_url,
            f"{sha}:refs/heads/{branch}",
        ]
        if held and held():  # may have come while waiting for the next try
            return subprocess.CompletedProcess(argv, 1, "", "held")
        return subprocess.run(  # noqa: S603
            argv,
            cwd=str(repo),
            env=git_env,
            capture_output=True,
            text=True,
            timeout=120,
        )

    try:
        code = retry_network(push).returncode
    except subprocess.TimeoutExpired:
        code = 1
    # Verify origin actually carries the built commit: a swallowed push failure
    # sending TFactory to a stale tree was the whole #1007 bug.
    after = _remote_tip(repo, push_url, branch, env=git_env)
    if after == sha:
        return True
    if after not in (before, None):  # moved, or deleted
        raise RemoteBranchMoved(branch, adopted=bool(adopted))
    if (after is None and code == 0) or (held and held()):
        return False
    raise PushFailed(branch)


def handover_commit(spec_dir: Path, spec_id: str) -> str | None:
    """The commit a hand-over of this task would verify, or None (#2171).

    Mirrors ``build_ingest_payload``: an adopted task uses the recorded build
    commit, else its source branch, which must agree with the build branch.
    """
    try:
        meta = json.loads((Path(spec_dir) / "task_metadata.json").read_text())
    except (OSError, ValueError):
        meta = None
    meta = meta if isinstance(meta, dict) else {}
    branch = None
    if meta.get("approved_head_sha") or meta.get("pr_number"):
        branch = meta.get("source_branch")
        if not branch:
            return None  # the hand-over refuses incomplete adopted metadata
    if branch and (recorded := _recorded_build_sha(spec_id)):
        return recorded
    located = _locate_build_commit(spec_dir, spec_id)
    if not located:
        return None
    if branch:
        pushed = next(
            (
                sha
                for repo in (_project_dir(spec_dir), _build_worktree(spec_dir, spec_id))
                if repo.is_dir() and (sha := _build_branch_commit(repo, branch))
            ),
            None,
        )
        if pushed != located[1]:
            return None
    return located[1]


def _git_info_and_push(  # noqa: PLR0911 - explicit push outcomes
    spec_dir: Path,
    spec_id: str,
    adopted: dict[str, Any] | None = None,
    handed: list[str] | None = None,
    held: Callable[[], object] | None = None,
) -> tuple[str | None, str | None]:
    """Return ``(git_url, source_branch)`` for the build, pushing the BUILD BRANCH
    to origin so TFactory (separate PVC) can fetch the built code.

    Pushes ``aifactory/<spec>`` resolved from whichever local repo holds it (the
    project repo on the RFC-0017 packed path, the build clone otherwise) --
    explicitly the built commit onto ``refs/heads/aifactory/<spec>``, never the
    build clone's HEAD, which on the packed path is the BASE branch. Pushing base
    left the build off origin and handed TFactory a tree WITHOUT the build:
    pre-flight then rejects the missing symbols and the run reads as an ordinary
    failure (#1007, the "verify the wrong tree" class, cf. TFactory #729).

    A recorded build commit that origin already holds is handed over without a
    push (``_recorded_hand_over``), and written to ``handed``. Otherwise the push
    never overwrites a head the task does not know (``_push_with_lease``, #2421).
    A push git calls successful that cannot be read back returns ``(url, None)``.

    Nothing is pushed once ``held`` answers true; it is asked right before.

    Raises ``RemoteBranchMoved`` or ``PushFailed``, so that nothing is handed
    over. Other errors give ``(None, None)``, as does a task with no local build
    branch (the caller then falls back to the branch convention).
    """
    if settled := _recorded_hand_over(spec_dir, spec_id, adopted):
        url, branch, sha = settled
        if branch and handed is not None:
            handed.append(sha)
        return url, branch
    located = _locate_build_commit(spec_dir, spec_id)
    if adopted:
        located = next(
            (
                (repo, sha)
                for repo in (_project_dir(spec_dir), _build_worktree(spec_dir, spec_id))
                if (sha := _build_branch_commit(repo, adopted["source_branch"]))
            ),
            None,
        )
    if located is None:
        return None, None
    repo, sha = located
    build_branch = (
        adopted["source_branch"] if adopted else _build_branch(spec_id, spec_dir)
    )
    try:
        url = _git_stdout(repo, ["remote", "get-url", "origin"])
        if not url:
            return None, None
        # The token rides in a per-call GH_CONFIG_DIR (github_env), never in argv
        # or env; the URL is not rewritten. /proc/<pid>/cmdline is world-readable
        # for the lifetime of the child (AIFactory#1366, #1723). The URL and the
        # credential env are yielded together, so the token is only ever offered
        # to an https github.com remote.
        with authed_push_url(url) as (push_url, git_env):

            def run(argv: list[str], t: int) -> tuple[int, str, str]:
                p = subprocess.run(  # noqa: S603
                    argv,
                    cwd=str(repo),
                    env=git_env,
                    capture_output=True,
                    text=True,
                    timeout=t,
                    check=False,
                )
                return p.returncode, p.stdout, p.stderr

            if held and held():
                return url, None
            err = lfs_upload(run, sha)
            if err:
                _log.warning(
                    "[handoff] LFS refused for %s; not pushing: %s",
                    build_branch,
                    err[:200],
                )
                return url, None
            if held and held():  # the upload can take minutes
                return url, None
            landed = _push_with_lease(
                repo, (push_url, git_env), build_branch, sha, adopted, held
            )
        if not landed:
            _log.warning(
                "[handoff] build commit %s did not land on origin/%s after push; "
                "refusing the branch so TFactory does not verify a stale tree (#1007)",
                sha[:12],
                build_branch,
            )
            return url, None
        if handed is not None:
            handed.append(sha)
        return url, build_branch
    except (RemoteBranchMoved, PushFailed):
        raise  # logged, or answered to the person, by the caller
    except Exception:  # noqa: BLE001 - handoff prep must never break the build
        return None, None


def publish_build(
    spec_dir: Path,
    spec_id: str,
    contract: dict[str, Any] | None,
    *,
    push: bool,
    held: Callable[[], object] | None = None,
) -> dict[str, str]:
    """``{branch, source_sha}`` of the build as origin holds it, or ``{}`` (#2518).

    ``contract`` is what the hand-over would get, and is refused as it would be.
    ``push`` False pushes nothing and names only what a packed build Job pushed
    and origin still holds.
    Raises what ``_git_info_and_push`` raises.
    """
    _refuse_held_adoption(spec_dir, contract)
    verified = bool(contract)
    if contract is None:
        contract = load_task_contract(spec_dir)
    try:
        req = json.loads((spec_dir / "requirements.json").read_text())
    except (OSError, ValueError):
        req = {}
    adopted = _adopted_provenance(spec_dir, req, contract, verified)
    if push:
        handed: list[str] = []
        _, branch = _git_info_and_push(spec_dir, spec_id, adopted, handed, held)
        sha = handed[0] if handed else ""
    else:
        recorded = _recorded_hand_over(spec_dir, spec_id, adopted)
        _, branch, sha = recorded or (None, None, "")
    if not branch or not sha:
        return {}
    return {"branch": branch, "source_sha": sha}


def _remote_commit_count(spec_dir: Path, spec_id: str) -> int | None:
    """Commits on the PUSHED build branch, or ``None`` if origin cannot answer.

    The evidence source that survives the kubejob path without depending on
    anything inside the build remembering to record itself (#1414).

    #1070's gate condemned a real build -- one commit, five files, 29 passing
    tests -- because git could not answer (the control-plane worktree stays on
    the base branch) and the ledger answered `0`. The ledger was written once at
    build start and never appended to: `record_good_commit` fires per SUBTASK,
    only when that session left a new commit, so a build that commits once at
    the end records nothing. An existing empty `commits` list is then
    indistinguishable from "committed nothing", and the build lost its TFactory
    handoff and its PR.

    Origin has no such gap. The build pushes `aifactory/<spec_id>` before the
    Job exits, so the remote branch is what the build actually produced.

    Fails to ``None``, never ``0``: an unreachable origin, a missing branch or a
    fetch that cannot run means the question was not answered here, and the
    caller must keep failing open. Only a MEASURED zero is allowed to block.
    """
    repo = _project_dir(spec_dir)
    if not (repo / ".git").exists():
        return None
    branch = _build_branch(spec_id, spec_dir)
    base = _task_base_branch(spec_dir) or "main"
    # Fetch into the remote-tracking ref explicitly; a bare `git fetch origin
    # <branch>` leaves the result only in FETCH_HEAD, which the range below
    # cannot name for both sides.
    _git_stdout(
        repo,
        [
            "fetch",
            "--quiet",
            "origin",
            f"{branch}:refs/remotes/origin/{branch}",
            f"{base}:refs/remotes/origin/{base}",
        ],
    )
    out = _git_stdout(
        repo,
        [
            "rev-list",
            "--count",
            f"refs/remotes/origin/{base}..refs/remotes/origin/{branch}",
        ],
    )
    return int(out) if out.isdigit() else None


def _recorded_commit_count(spec_dir: Path) -> int | None:
    """Commits the build itself recorded in ``memory/build_commits.json``, or None.

    ``RecoveryManager`` creates this ledger at the start of every build and
    appends to it whenever a coding session leaves a new commit behind (both a
    completed subtask and one that only made partial progress), so an EXISTING
    ledger with an empty ``commits`` list is the build's own record that it
    committed nothing. A missing or unparseable ledger says nothing at all and
    returns ``None``.

    This is the only evidence source that survives the kubejob path: the build
    runs inside the k8s Job, and its memory tree is fetched back into the
    control-plane spec dir on completion (#1038) while the local worktree stays
    on the base branch. Without it every kubejob build was unmeasurable, which
    is how #1070 handed a branch identical to main to TFactory.
    """
    try:
        data = json.loads(
            (Path(spec_dir) / "memory" / "build_commits.json").read_text(
                encoding="utf-8"
            )
        )
    except (OSError, ValueError):
        return None
    commits = data.get("commits") if isinstance(data, dict) else None
    return len(commits) if isinstance(commits, list) else None


def build_commit_count(spec_dir: Path, spec_id: str) -> int | None:
    """Commits the build added on top of its base branch, or ``None`` if unknowable.

    ``None`` and ``0`` mean different things and callers must not conflate them:
    ``0`` is the measured fact that the build wrote nothing, while ``None`` says
    the question could not be answered here.

    Unknowable covers two cases, and the second one is the whole reason this
    function has a HEAD check. There is no worktree at all — the RFC-0017 packed
    path returns outputs via MinIO and leaves the control-plane worktree's gitdir
    pointer broken. OR the worktree exists but is not the build: the kubejob path
    builds inside the k8s Job and leaves the control-plane worktree sitting on
    the BASE branch, exactly as the ``_BASE_BRANCHES`` comment above says.

    Counting commits against a worktree still on ``dev`` yields 0 for EVERY
    kubejob build, empty or not. That shipped, and it blocked a real build — 7
    commits, 5 files, 1247 added lines — from ever reaching verify. It looked
    correct only because the run it was written for happened to be genuinely
    empty as well. So the count is trusted only when HEAD is the branch the build
    is supposed to have produced.

    When git cannot answer, the build's own commit ledger does (#1070) — that is
    the ONLY reason a kubejob build is measurable at all. Git wins where both
    speak: a worktree parked on the build branch is the ground truth about what
    the branch holds, where the ledger can only be stale.
    """
    git = _git_commit_count(spec_dir, spec_id)
    if git is not None:
        return git
    # The remote before the ledger (#1414). The build PUSHES its branch, so
    # origin is the authority on what it produced, while the ledger only knows
    # what something remembered to write down. An unmaintained ledger answers
    # `0` with total confidence; origin either answers correctly or not at all.
    remote = _remote_commit_count(spec_dir, spec_id)
    if remote is not None:
        return remote
    return _recorded_commit_count(spec_dir)


def _git_commit_count(spec_dir: Path, spec_id: str) -> int | None:
    """``build_commit_count``'s git half — see its docstring for the HEAD check."""
    wt = _build_worktree(spec_dir, spec_id)
    if not wt.is_dir():
        return None
    if _git_stdout(wt, ["rev-parse", "--abbrev-ref", "HEAD"]) != _build_branch(
        spec_id, spec_dir
    ):
        return None
    base = _task_base_branch(spec_dir) or "main"
    for ref in (f"origin/{base}", base):
        out = _git_stdout(wt, ["rev-list", "--count", f"{ref}..HEAD"])
        if out.isdigit():
            return int(out)
    return None


def _issue_from_requirements(req: dict[str, Any]) -> int | None:
    """The origin GitHub issue number from requirements.json, or None. #964

    Reads `githubIssue.number` first, then `provenance.issue_number`.
    """
    gh = req.get("githubIssue")
    if isinstance(gh, dict) and isinstance(gh.get("number"), int):
        return int(gh["number"])
    prov = req.get("provenance")
    if isinstance(prov, dict) and isinstance(prov.get("issue_number"), int):
        return int(prov["issue_number"])
    return None


_ISSUE_URL_PATH = re.compile(r"^/([^/]+/[^/]+)/issues/\d+$")
_MAX_KEY_LEN = 128  # CFactory correlation_key column width (#1972)
_CONTRACT_KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/#-]{0,127}")


def _valid_contract_key(value: object) -> str | None:
    return (
        value
        if isinstance(value, str)
        and _CONTRACT_KEY.fullmatch(value)
        and not value.isdigit()
        else None
    )


def _event_correlation_key(
    req: dict[str, Any], task_id: str | None, contract_key: str | None = None
) -> str | None:
    """The key AIFactory's own completion events carry for this spec (#1775).

    Mirrors ``server/services/completion.py`` ``read_issue_number`` +
    ``read_issue_repo`` + ``correlation_key`` (that module is stdlib-only and
    lives in the web server); a web-server test pins the two together. An issue
    repo key wins, then a valid contract key, then ``af-<task_id>`` (#1960).
    None when no key can be resolved and ``task_id`` is unknown (#1972).
    """
    raw = None
    if isinstance(req.get("metadata"), dict):
        raw = req["metadata"].get("githubIssueNumber")
    gh = req.get("githubIssue")
    if not raw and isinstance(gh, dict):
        raw = gh.get("number")
    try:
        number = int(raw) if raw is not None else None
    except (TypeError, ValueError):
        number = None
    if number is not None:
        for block in (req.get("provenance"), gh):
            repo = block.get("repo") if isinstance(block, dict) else None
            if repo and isinstance(repo, str):
                return f"{repo}#{number}"
        url = gh.get("url") if isinstance(gh, dict) else None
        if isinstance(url, str) and (m := _ISSUE_URL_PATH.match(urlparse(url).path)):
            return f"{m.group(1)}#{number}"
    if valid_key := _valid_contract_key(contract_key):
        return valid_key
    key = f"af-{task_id}" if task_id else None
    if key and len(key) > _MAX_KEY_LEN:  # never truncate (#1972)
        _log.warning(
            "synthetic correlation key for %s exceeds 128 chars; sending none",
            sanitize_log(task_id),
        )
        key = None
    return key


def _thread_issue(
    contract: dict[str, Any] | None, req: dict[str, Any], task_id: str | None
) -> dict[str, Any] | None:
    """Thread the origin issue onto the contract TFactory receives.

    ``provenance.github_issue`` lets TFactory correlate the verify task with its
    build + plan; the label-driven fast path carries no PFactory plan, so it is
    backfilled from requirements.json (#964). ``correlation_key`` is the key
    AIFactory's own events carry: AIFactory sends TFactory no issue repo, so
    without it TFactory's work item splits from the build's (#1775); the key is
    never a bare number (#1960). A valid PFactory contract key replaces the
    synthetic fallback, while an issue repo key takes precedence.
    """
    issue_no = _issue_from_requirements(req)
    if issue_no is not None:
        contract = dict(contract or {})
        prov = dict(contract.get("provenance") or {})
        prov.setdefault("github_issue", issue_no)
        contract["provenance"] = prov
    # Not gated on issue_no: the event readers also accept metadata.githubIssueNumber
    # and string numbers, and the key must follow the events, not the #964 block.
    key = _event_correlation_key(req, task_id, (contract or {}).get("correlation_key"))
    if key:
        contract = dict(contract or {})
        contract["correlation_key"] = key
    elif isinstance(contract, dict) and "correlation_key" in contract:
        # No resolvable key: never forward an unvalidated one (#2266).
        contract = {k: v for k, v in contract.items() if k != "correlation_key"}
    return contract


def _signed_snapshot(
    contract: dict[str, Any] | None, held: bool
) -> dict[str, Any] | None:
    """Deep copy of an approved contract taken BEFORE any overlay (#1432).

    TFactory verifies the PFactory Ed25519 signature on this copy; the overlay
    paths below (phase_models, github_issue, correlation) change `contract`.
    """
    if (
        held
        or not isinstance(contract, dict)
        or not isinstance(contract.get("approval"), dict)
    ):
        return None
    return copy.deepcopy(contract)


def _refuse_held_adoption(spec_dir: Path, contract: dict[str, Any] | None) -> None:
    """A held contract (``{}``, not ``None``) of an adopted task publishes nothing."""
    if contract is None or contract:
        return
    from core.contract_trust import has_trusted_trace  # noqa: PLC0415

    provenance = load_task_contract(spec_dir).get("provenance") or {}
    if (
        has_trusted_trace(spec_dir)
        and isinstance(provenance, dict)
        and provenance.get("source_branch")
    ):
        raise ValueError("trusted contract unavailable for TFactory handoff")


def _adopted_provenance(
    spec_dir: Path, req: dict[str, Any], contract: Any, verified: bool
) -> dict[str, Any] | None:
    """The adopted pull request to push to, or None; raises before any push."""
    adopted = None
    provenance = contract.get("provenance") if isinstance(contract, dict) else None
    if (
        isinstance(provenance, dict)
        and provenance.get("pr_number")
        and not provenance.get("source_branch")
    ):
        raise ValueError("incomplete adopted handoff in trusted contract")
    if (
        not verified
        and isinstance(provenance, dict)
        and provenance.get("source_branch")
    ):
        raise ValueError("adopted branch has no verified contract")
    if not isinstance(provenance, dict) or not provenance.get("source_branch"):
        try:
            metadata = json.loads((spec_dir / "task_metadata.json").read_text())
        except (OSError, ValueError):
            metadata = {}
        if isinstance(metadata, dict) and (
            metadata.get("pr_number") or metadata.get("approved_head_sha")
        ):
            raise ValueError("adopted branch has no verified contract")
    if isinstance(provenance, dict) and provenance.get("source_branch"):
        adopted = provenance
        meta = json.loads((spec_dir / "task_metadata.json").read_text())
        local = req.get("provenance")
        if (
            not isinstance(meta, dict)
            or not isinstance(local, dict)
            or any(
                meta.get(target) != adopted.get(source)
                or local.get(source) != adopted.get(source)
                for source, target in (
                    ("source_branch", "source_branch"),
                    ("approved_head_sha", "approved_head_sha"),
                    ("pr_number", "pr_number"),
                    ("repo", "github_repo"),
                )
            )
        ):
            raise ValueError("adopted handoff differs from trusted contract")
    return adopted


def build_ingest_payload(  # noqa: PLR0912, PLR0915 - existing payload matrix
    spec_dir: Path,
    spec_id: str,
    *,
    contract: dict[str, Any] | None,
    task_id: str | None = None,
) -> dict:
    """Build the payload for TFactory's self-contained spec intake
    (``POST /api/specs/ingest``): ``{project_id, spec_id, spec_text}``.

    ``project_id`` is the TFactory project to ingest into — resolved by name
    from the AIFactory workspace (TFactory carries a matching project),
    overridable via ``TFACTORY_PROJECT_ID``. ``spec_text`` is the finished
    spec.md (falls back to the requirements description). #517.

    ``contract`` is overlaid three ways before sending: ``execution.phase_models``
    (the build's models), ``provenance.github_issue`` (``_thread_issue``) and
    the correlation key. When the contract carries ``approval``, the pre-overlay
    copy is also sent as ``signed_contract`` so TFactory can verify the PFactory
    signature, which the overlays would otherwise break (#1432).

    ``task_id`` is ``<project_id>:<spec_id>``, the AIFactory event task id. It
    scopes the synthetic ``af-`` key (spec ids repeat across projects, #1972);
    when None no synthetic key is set, since ``af-<spec_id>`` would collide.
    """
    spec_dir = Path(spec_dir)
    project_id = _tfactory_project(spec_dir)
    req: dict = {}
    try:
        req = json.loads((spec_dir / "requirements.json").read_text())
    except (OSError, ValueError):
        req = {}
    spec_text = _spec_text(spec_dir, req)
    payload: dict[str, Any] = {
        "project_id": project_id,
        "spec_id": spec_id,
        "spec_text": spec_text,
        "format": "markdown",
    }
    # Carry the full signed Task Contract so TFactory tests the DECLARED ACs
    # (tfactory block: lanes/frameworks/ac_to_code_map) rather than inferring
    # from spec_text. Present only for trusted plans; absent → TFactory infers.
    # `contract` given (#1667): the web server decided it; `{}` means held, so
    # TFactory infers instead of trusting the agent-writable spec copy.
    verified = bool(contract)
    held = contract is not None and not contract
    _refuse_held_adoption(spec_dir, contract)
    contract = load_task_contract(spec_dir) if contract is None else dict(contract)
    signed = _signed_snapshot(contract, held)
    # Propagate the build's per-phase model choice to TFactory's verify lanes so a
    # non-default (e.g. Ollama) build is VERIFIED on the same provider instead of
    # silently falling back to TFactory's default (sonnet). The choice lives in
    # task_metadata.json's phaseModels; carry it on the contract's
    # execution.phase_models, which TFactory's ingest turns into its own
    # task_metadata.json (get_phase_model reads that). Additive: a real signed
    # contract's execution block is preserved; we only fill phase_models we add.
    verify_pm = None if held else _verify_phase_models(spec_dir)
    if verify_pm:
        contract = dict(contract or {})
        execution = dict(contract.get("execution") or {})
        merged = {**verify_pm, **(execution.get("phase_models") or {})}
        execution["phase_models"] = merged
        contract["execution"] = execution
    if not held:
        contract = _thread_issue(contract, req, task_id)
    if contract:
        payload["contract"] = contract
    if signed:
        payload["signed_contract"] = signed
    # Factory#1960: who asked, and which agent identity built it, so TFactory's
    # completion event can carry both. Absent stays absent (never invented).
    for key in ("originator", "agent_identity"):
        if isinstance(req.get(key), str) and req[key]:
            payload[key] = req[key]
    # PARR seam: hand TFactory the repo + the build branch so it can fetch the
    # ACTUAL built code (separate PVC). Pushes the branch (best-effort) and lets
    # TFactory self-register the project from git_url when it isn't pre-registered.
    adopted = _adopted_provenance(spec_dir, req, contract, verified)
    handed: list[str] = []  # set when the recorded build commit is handed over
    git_url, source_branch = _git_info_and_push(spec_dir, spec_id, adopted, handed)
    if adopted and not source_branch:
        raise PushFailed(adopted["source_branch"])
    if not source_branch:  # origin is not known to hold the commit (#2537)
        payload[_UNPUSHED] = True
    # Fall back to the known branch convention + project repo when the local build
    # worktree is absent or not a valid git checkout (RFC-0017 packed build repacks
    # outputs via MinIO, leaving no git-valid worktree on the control plane). The
    # branch was already pushed to origin during the build, so TFactory can still
    # fetch it; without source_branch it verifies BASE and cannot find the built
    # code (#893). A detected BASE branch (main/master) is likewise unusable — the
    # kubejob path builds inside the Job and leaves this worktree on base, so
    # trusting its HEAD sends TFactory to verify base and every intake build fails
    # at test with the built module "not found" (#938).
    # Any base branch is unusable as a verify source, not just main/master --
    # see _task_base_branch for what that cost on a dev-based repo. Inlined
    # rather than bound to a local: this function is at its statement ceiling.
    if (
        not source_branch
        or source_branch in _BASE_BRANCHES
        or source_branch == _task_base_branch(spec_dir)
    ):
        source_branch = _build_branch(spec_id, spec_dir)
    if not git_url:
        git_url = _project_git_url(spec_dir)
    if git_url:
        payload["git_url"] = git_url
    if source_branch:
        payload["source_branch"] = source_branch
    located = _locate_build_commit(spec_dir, spec_id)
    if located:
        payload["source_sha"] = located[1]
    if handed:
        payload["source_sha"] = handed[0]
    if adopted:
        recorded = _recorded_build_sha(spec_id)
        if recorded:
            payload["source_sha"] = recorded
        with authed_push_url(git_url) as (push_url, git_env):
            confirmed = _remote_tip(
                _project_dir(spec_dir), push_url, adopted["source_branch"], env=git_env
            )
        if not confirmed or confirmed != payload.get("source_sha"):
            raise (
                PushFailed(adopted["source_branch"])
                if confirmed is None
                else RemoteBranchMoved(adopted["source_branch"], adopted=True)
            )
        payload["source_sha"] = confirmed
        payload["source_branch"] = adopted["source_branch"]
        payload["pr_number"] = adopted["pr_number"]
        payload["repo"] = adopted["repo"]
    base_ref = adopted.get("base_ref") if adopted else _task_base_branch(spec_dir)
    if base_ref:
        payload["base_ref"] = base_ref
    # Multi-tenancy (#925): carry the build's tenant so TFactory can scope its
    # side too. OPTIONAL additive metadata — absent when the spec was never
    # stamped (single-tenant deployments), never required by the ingest.
    # ponytail: optional additive metadata (see comment above); absent/corrupt
    # file just means no tenant_id gets attached.
    with contextlib.suppress(OSError, ValueError):
        tm = json.loads((spec_dir / "task_metadata.json").read_text())
        if isinstance(tm, dict):
            if tm.get("tenant_id"):
                payload["tenant_id"] = str(tm["tenant_id"])
            if not adopted and tm.get("pr_number"):
                payload["pr_number"] = tm["pr_number"]
            if not adopted and tm.get("github_repo"):
                payload["repo"] = tm["github_repo"]
    if "repo" not in payload:
        prov = req.get("provenance")
        gh = req.get("githubIssue")
        repo = (
            (prov.get("repo") if isinstance(prov, dict) else None)
            or req.get("github_repo")
            or req.get("repo")
            or (gh.get("repo") if isinstance(gh, dict) else None)
        )
        if repo:
            payload["repo"] = repo
    return payload


# A bound on memory only: the short cuts happen after cleaning (#2341).
_MAX_BODY_CHARS = 65536


async def _httpx_poster(url: str, payload: dict, headers: dict) -> dict:
    import httpx

    async with httpx.AsyncClient(timeout=30.0) as client:
        resp = await client.post(url, json=payload, headers=headers)
        result = {
            "status": resp.status_code,
            "ok": resp.is_success,
            "body": resp.text[:_MAX_BODY_CHARS],
        }
        if resp.is_success:
            # Response parsing can never fail the handoff.
            with contextlib.suppress(Exception):
                data = resp.json()
                if isinstance(data, dict) and isinstance(
                    data.get("workspace_project_id"), str
                ):
                    result["workspace_project_id"] = data["workspace_project_id"]
        return result


# Short: a handoff must not wait on a slow probe (results are cached 5 min).
_HANDOFF_PREFLIGHT_TIMEOUT_S = 3


def _handoff_preflight_block(payload: dict[str, Any]) -> dict[str, Any] | None:
    mode = auth_preflight.preflight_mode()
    if mode == "off":
        return None
    contract = payload.get("contract")
    execution = contract.get("execution") if isinstance(contract, dict) else None
    phase_models = (
        execution.get("phase_models") if isinstance(execution, dict) else None
    )
    if not isinstance(phase_models, dict):
        return None
    models = [model for model in phase_models.values() if isinstance(model, str)]
    if not models:
        return None

    blocked: dict[str, Any] | None = None
    for result in auth_preflight.run_auth_preflight(
        models, timeout=_HANDOFF_PREFLIGHT_TIMEOUT_S
    ):
        if result.status not in ("ok", "skipped"):
            _log.warning(
                "TFactory handoff auth preflight %s: %s", result.provider, result.detail
            )
        if mode == "enforce" and result.status == "auth_failed" and blocked is None:
            blocked = {
                "sent": False,
                "reason": "auth_preflight_failed",
                "provider": result.provider,
                "detail": result.detail,
            }
    return blocked


def _spec_taken(result: dict[str, Any]) -> bool:
    """True for TFactory's "spec already exists" 409, not for its other ones."""
    if result.get("status") != HTTPStatus.CONFLICT:
        return False
    try:
        detail = json.loads(result["body"])["detail"]
        return isinstance(detail, str) and detail.startswith("spec already exists")
    except (KeyError, TypeError, ValueError, RecursionError):
        return False


async def send_handoff(
    payload: dict,
    *,
    config: dict | None = None,
    poster: Poster | None = None,
) -> dict:
    """POST a handoff payload to TFactory. Never raises.

    Returns a JSON-able result: ``{"sent": bool, "reason": str|None, ...}``.
    ``reason`` is ``"not_configured"`` (no base URL), ``"auth_preflight_failed"``,
    ``"http_error"`` (non-2xx), or ``"error"`` (transport exception).
    """
    # Ours, not TFactory's: an unpushed commit is not recorded as sent (#2537).
    unpushed = payload.pop(_UNPUSHED, False)
    config = config or tfactory_config()
    base_url = config.get("base_url")
    if not base_url:
        return {"sent": False, "reason": "not_configured"}

    try:
        blocked = await asyncio.to_thread(_handoff_preflight_block, payload)
    except Exception as exc:  # noqa: BLE001 — a preflight bug must not stop a handoff
        _log.warning("TFactory handoff auth preflight failed: %s", type(exc).__name__)
        blocked = None
    if blocked:
        return blocked

    url = base_url + (config.get("path") or _DEFAULT_PATH)
    headers = {"Content-Type": "application/json"}
    if config.get("token"):
        headers["Authorization"] = f"Bearer {config['token']}"

    poster = poster or _httpx_poster
    try:
        result = await poster(url, payload, headers)
    except Exception as exc:  # noqa: BLE001 — transport must never crash routing
        failed = {"sent": False, "reason": "error", "error": str(exc)[:300]}
        # Nothing left this process; any other error may follow a received spec.
        if type(exc).__name__ in ("ConnectError", "ConnectTimeout"):
            failed["unreached"] = True
        return failed

    ok = bool(result.get("ok"))
    handoff = {
        "sent": ok,
        "reason": None if ok else "http_error",
        "status": result.get("status"),
        "url": url,
    }
    if _spec_taken(result):
        handoff["spec_taken"] = True
    if ok and not unpushed and payload.get("source_sha"):
        handoff["source_sha"] = payload["source_sha"]
    v = result.get("workspace_project_id")
    if ok and isinstance(v, str) and _PROJECT_ID.fullmatch(v):
        handoff["tfactory_project_id"] = v
    return handoff


async def send_pr_attach(
    spec_dir: Path,
    spec_id: str,
    pr_number: int,
    repo_slug: str | None,
    *,
    poster: Poster | None = None,
) -> dict[str, Any]:
    """Tell TFactory the PR this build opened, so the verify verdict posts back.

    The verifying handoff is sent BEFORE the PR exists, so TFactory's source.json
    carries no PR number and its triager pr_comment step skips. Calling this the
    moment the PR opens back-fills it (POST /api/specs/{project}/{spec}/pr).
    Never raises — best-effort, never blocks the PR endgame (#964).
    """
    config = tfactory_config()
    base_url = config.get("base_url")
    if not base_url:
        return {"sent": False, "reason": "not_configured"}

    project_id = _tfactory_project(spec_dir, _recorded_tfactory_project(Path(spec_dir)))
    url = f"{base_url}/api/specs/{project_id}/{spec_id}/pr"
    headers = {"Content-Type": "application/json"}
    if config.get("token"):
        headers["Authorization"] = f"Bearer {config['token']}"
    payload: dict[str, Any] = {"pr_number": int(pr_number), "repo_slug": repo_slug}

    poster = poster or _httpx_poster
    try:
        result = await poster(url, payload, headers)
    except Exception as exc:  # noqa: BLE001 — transport must never crash the endgame
        return {"sent": False, "reason": "error", "error": str(exc)[:300]}
    ok = bool(result.get("ok"))
    return {
        "sent": ok,
        "reason": None if ok else "http_error",
        "status": result.get("status"),
    }


_HANDBACK_REFUSED = "handback_refused.json"
# A 4xx that may succeed later; every other 4xx is refused again for the same commit.
_RETRYABLE_4XX = frozenset({408, 425, 429})
_SHA_RE = re.compile(r"[0-9a-f]{40}")
_HTTP_BAD_REQUEST, _HTTP_SERVER_ERROR = 400, 500


def _clean_refusal_text(text: object, secrets: Iterable[str], limit: int) -> str:
    """TFactory's error text, safe to log, store and show (#2341).

    The order matters: configured tokens by value (no pattern knows an opaque
    token), then secret shapes, then control characters, and the cut last so a
    secret is never split before it is recognised.
    """
    cleaned = str(text)
    # Also the JSON-escaped spelling: a JSON body echoes a token that way.
    known = {form for s in secrets if s for form in (s, json.dumps(s)[1:-1])}
    for secret in sorted(known, key=len, reverse=True):
        cleaned = cleaned.replace(secret, PLACEHOLDER)
    safe: str = sanitize_log(redact(cleaned), max_length=None)
    return safe[:limit]


def _refusal_reason(body: object) -> object:
    """TFactory's own reason when the body carries one, else the whole body."""
    with contextlib.suppress(ValueError, TypeError):
        data = json.loads(body) if isinstance(body, str) else None
        detail = data.get("detail") if isinstance(data, dict) else None
        if isinstance(detail, dict) and isinstance(detail.get("reason"), str):
            return detail["reason"]
        if isinstance(detail, str):
            return detail
    return body if body is not None else ""


def _is_refusal(status: object) -> bool:
    return (
        isinstance(status, int)
        and _HTTP_BAD_REQUEST <= status < _HTTP_SERVER_ERROR
        and status not in _RETRYABLE_4XX
    )


def _refusal_cleared_by(spec_dir: Path, spec_id: str, head: str) -> str | None:
    """The recorded refusal's commit, when an accepted ``head`` clears it.

    Cleared means the same commit or an ancestor of ``head``: a late success for
    an older commit must not erase the refusal of a newer one. Runs git, so call
    it before taking the handback lock.
    """
    try:
        recorded = json.loads((spec_dir / _HANDBACK_REFUSED).read_text())
    except (OSError, ValueError):
        return None
    refused = recorded.get("head_sha") if isinstance(recorded, dict) else None
    if refused == head:
        return head
    located = (
        _locate_build_commit(spec_dir, spec_id)
        if isinstance(refused, str) and _SHA_RE.fullmatch(refused)
        else None
    )
    if located is None:
        return None
    try:
        done = subprocess.run(  # noqa: S603
            ["git", "merge-base", "--is-ancestor", str(refused), head],  # noqa: S607
            cwd=located[0],
            env=child_env(),
            capture_output=True,
            check=False,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return refused if done.returncode == 0 else None


def _record_refusal(spec_dir: Path, head: str, status: object, reason: str) -> None:
    try:
        (spec_dir / _HANDBACK_REFUSED).write_text(
            json.dumps(
                {
                    "head_sha": head,
                    "status": status,
                    "reason": reason,
                    "at": datetime.now(UTC).isoformat(),
                }
            )
        )
    except OSError:
        _log.warning("could not record the refused handback for %s", sanitize_log(head))


def _drop_refusal(spec_dir: Path, cleared: str) -> None:
    """Remove the record if it still names the commit the check was for."""
    path = spec_dir / _HANDBACK_REFUSED
    with contextlib.suppress(OSError, ValueError):
        recorded = json.loads(path.read_text())
        if isinstance(recorded, dict) and recorded.get("head_sha") == cleared:
            path.unlink(missing_ok=True)


async def send_fix_completed(  # noqa: PLR0911, PLR0912, PLR0913, PLR0915 - delivery states
    spec_dir: Path,
    spec_id: str,
    *,
    status: str = "complete",
    poster: Poster | None = None,
    head_sha: str | None = None,
    receipt: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Report a new correction commit to the configured TFactory origin."""
    spec_dir = Path(spec_dir)
    config = tfactory_config()
    if not config["base_url"]:
        return {"sent": False, "reason": "not_configured"}
    try:
        receipt = (
            receipt
            if receipt is not None
            else json.loads((spec_dir / "handback_received.json").read_text())
        )
        metadata = json.loads((spec_dir / "task_metadata.json").read_text())
        sent_path = spec_dir / "handback_sent.json"
    except (OSError, ValueError):
        return {"sent": False, "reason": "missing_handoff"}
    if not isinstance(receipt, dict) or not isinstance(metadata, dict):
        return {"sent": False, "reason": "invalid_handoff"}
    task_id = receipt.get("tfactory_task_id")
    branch = _build_branch(spec_id, spec_dir)
    located = _locate_build_commit(spec_dir, spec_id) if head_sha is None else None
    head = head_sha or (located[1] if located else "")
    if (
        not task_id
        or not isinstance(head, str)
        or re.fullmatch(r"[0-9a-fA-F]{40}", head) is None
        or not _safe_branch(branch)
    ):
        return {"sent": False, "reason": "missing_handoff"}
    head = head.lower()
    if head == str(receipt.get("pre_fix_sha") or "").lower():
        return {"sent": False, "reason": "unchanged"}
    signed_provenance = load_task_contract(spec_dir).get("provenance") or {}
    if not isinstance(signed_provenance, dict):
        return {"sent": False, "reason": "invalid_handoff"}
    payload = {
        "tfactory_task_id": task_id,
        "project_id": signed_provenance.get("project_id")
        or metadata.get("project_id")
        or _aifactory_project_name(spec_dir),
        "spec_id": spec_id,
        "correlation_key": receipt.get("correlation_key"),
        "source_branch": branch,
        "head_sha": head,
        "pr_number": metadata.get("pr_number"),
        "status": status,
    }
    token = (
        os.environ.get("TFACTORY_HANDBACK_SECRET")
        or os.environ.get("APP_INBOUND_HANDBACK_SECRET")
        or config["token"]
    )
    if not token:
        return {"sent": False, "reason": "missing_token"}
    import fcntl  # noqa: PLC0415

    lock_path = spec_dir / "handback_sent.lock"
    with lock_path.open("a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            sent = json.loads(sent_path.read_text()) if sent_path.exists() else {}
        except (OSError, ValueError):
            return {"sent": False, "reason": "invalid_handoff"}
        sent_shas = sent.get("sent_shas", [])
        pending = sent.get("pending", [])
        pending_at = sent.get("pending_at", {})
        if (
            not isinstance(sent_shas, list)
            or not isinstance(pending, list)
            or not isinstance(pending_at, dict)
        ):
            return {"sent": False, "reason": "invalid_handoff"}
        if head in [str(s).lower() for s in sent_shas]:
            return {"sent": False, "reason": "unchanged"}
        reserved_at = pending_at.get(head)
        if (
            head in pending
            and isinstance(reserved_at, (int, float))
            and time.time() - reserved_at < _PENDING_RETRY_SECONDS
        ):
            return {"sent": False, "reason": "in_flight"}
        pending = [s for s in pending if s != head]
        pending_at[head] = time.time()
        sent_path.write_text(
            json.dumps(
                {
                    "sent_shas": sent_shas,
                    "pending": [*pending, head],
                    "pending_at": pending_at,
                }
            )
        )
    key = hashlib.sha256(f"{task_id}:{head}".encode()).hexdigest()
    headers = {
        "Content-Type": "application/json",
        "X-TFactory-Handback-Token": token,
        "Idempotency-Key": key,
    }
    try:
        result = await (poster or _httpx_poster)(
            f"{config['base_url']}/api/handback/aifactory-complete", payload, headers
        )
    except Exception:  # noqa: BLE001 - callback failure is retried on the next attempt
        result = {"ok": False, "reason": "error"}
    http_status = result.get("status")
    refused = not result.get("ok") and _is_refusal(http_status)
    secrets = (
        token,
        os.environ.get("TFACTORY_HANDBACK_SECRET") or "",
        os.environ.get("APP_INBOUND_HANDBACK_SECRET") or "",
        config["token"],
    )
    if result.get("ok"):
        cleared = await asyncio.to_thread(_refusal_cleared_by, spec_dir, spec_id, head)
    elif http_status is None:
        cleared = None
        _log.warning(
            "TFactory handback not delivered task=%s head=%s",
            sanitize_log(task_id),
            sanitize_log(head),
        )
    else:
        cleared = None
        _log.warning(
            "TFactory answered the handback with %s task=%s head=%s body=%s",
            sanitize_log(http_status),
            sanitize_log(task_id),
            sanitize_log(head),
            _clean_refusal_text(result.get("body") or "", secrets, 2000),
        )
    with lock_path.open("a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        sent = json.loads(sent_path.read_text())
        pending = [s for s in sent.get("pending", []) if s != head]
        pending_at = sent.get("pending_at", {})
        pending_at.pop(head, None)
        sent_shas = sent.get("sent_shas", [])
        if result.get("ok"):
            sent_shas.append(head)
        record = {"sent_shas": sent_shas}
        if pending:
            record["pending"] = pending
            record["pending_at"] = pending_at
        sent_path.write_text(json.dumps(record))
        if refused:
            reason = _clean_refusal_text(
                _refusal_reason(result.get("body")), secrets, 500
            )
            _record_refusal(spec_dir, head, http_status, reason)
        elif cleared is not None:
            _drop_refusal(spec_dir, cleared)
    if not result.get("ok"):
        failure = {
            "sent": False,
            "reason": result.get("reason", "http_error"),
            "status": result.get("status"),
        }
        if refused:
            failure["refused"] = True
        return failure
    return {"sent": True, "status": result.get("status"), "head_sha": head}


_HTTP_OK, _HTTP_REDIRECT = 200, 300

# (url, headers) -> (status code, parsed JSON body or None)
Getter = Callable[[str, dict[str, str]], tuple[int, object]]


def _httpx_get(url: str, headers: dict[str, str]) -> tuple[int, object]:
    import httpx  # noqa: PLC0415 - optional dependency, only on this path

    resp = httpx.get(url, headers=headers, timeout=10.0)
    return resp.status_code, resp.json() if resp.is_success else None


def _recorded_tfactory_project(spec_dir: Path) -> str | None:
    # A missing or malformed marker means the legacy lookup.
    with contextlib.suppress(Exception):
        marker = json.loads((spec_dir / "tfactory_handoff.json").read_text())
        if isinstance(marker, dict):
            project_id = None
            if marker.get("sent") is True:
                project_id = marker.get("tfactory_project_id")
            elif marker.get("sent") is False:
                project_id = marker.get("last_sent_project_id")
            if isinstance(project_id, str) and _PROJECT_ID.fullmatch(project_id):
                return project_id
    return None


def handed_over_answers(spec_dir: Path) -> list[str]:
    """Answer ids the last successful hand-over carried (#2479)."""
    try:
        record = json.loads((spec_dir / "tfactory_handoff.json").read_text())
        ids = record["answer_ids"]
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return []
    return [i for i in ids if isinstance(i, str)] if isinstance(ids, list) else []


def _sent_commit(spec_dir: Path) -> str | None:
    """The commit of the last hand-over TFactory took, or None (#2537)."""
    try:
        record = json.loads((spec_dir / "tfactory_handoff.json").read_text())
        sha = record["source_sha"]
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return None
    return sha if isinstance(sha, str) else None


def _already_sent(spec_dir: Path, spec_id: str) -> bool:
    """True when TFactory already took everything a hand-over could name (#2537).

    Of the Job's recorded commit and the local branch, one is the sent commit and
    the other, if any, is contained in it. Any doubt is False: send again.
    """
    if not (sent := _sent_commit(spec_dir)):
        return False
    try:
        local = handover_commit(spec_dir, spec_id)
        known = {c for c in (local, _recorded_build_sha(spec_id)) if c}
        if sent not in known:
            return False
        located = _locate_build_commit(spec_dir, spec_id)
        return all(
            c == sent or bool(located and _is_ancestor(located[0], c, sent))
            for c in known
        )
    except Exception:  # noqa: BLE001 - doubt means send
        return False


def write_handoff_record(
    spec_dir: Path, result: dict[str, Any], answer_ids: Iterable[str] | None = None
) -> None:
    """Record a hand-over's outcome. A failed one keeps the project of the last
    one that worked (#2467). ``record_id`` tells one write from the next (#2474).
    ``answer_ids``: what it carried; None when the caller does not know (#2479).
    Raises ``OSError``."""
    if not spec_dir.is_dir():  # the write would recreate a deleted task
        raise FileNotFoundError(spec_dir)
    kept = None if result.get("sent") else _recorded_tfactory_project(spec_dir)
    if kept:
        result = {**result, "last_sent_project_id": kept}
    # A failed send carried nothing: the last successful one still counts (#2479).
    if not result.get("sent"):
        answer_ids = handed_over_answers(spec_dir) or None
    if not result.get("sent") and (commit := _sent_commit(spec_dir)):
        result = {**result, "source_sha": commit}
    # A sent hand-over writes an empty list too: it says that none was carried.
    if answer_ids is not None:
        result = {**result, "answer_ids": sorted(answer_ids)}
    result = {**result, "record_id": uuid.uuid4().hex}
    write_json_atomic(spec_dir / "tfactory_handoff.json", result, ensure_ascii=True)


def _task_request(
    spec_dir: Path, spec_id: str
) -> tuple[str, str, dict[str, str], str] | None:
    config = tfactory_config()
    base_url = config.get("base_url")
    recorded = _recorded_tfactory_project(Path(spec_dir))
    project_id = _tfactory_project(spec_dir, recorded)
    if not base_url or not project_id:
        return None
    headers = (
        {"Authorization": f"Bearer {config['token']}"} if config.get("token") else {}
    )
    base = f"{base_url}/api/tfactory/tasks/{quote(spec_id, safe='')}"
    qs = f"?project_id={quote(recorded, safe='')}" if recorded else ""
    return base, qs, headers, project_id


def tfactory_task(
    spec_dir: Path, spec_id: str, *, getter: Getter | None = None
) -> dict[str, Any] | None:
    """Fetch a task only when TFactory confirms the expected project."""
    try:
        request = _task_request(spec_dir, spec_id)
        if request is None:
            return None
        base, qs, headers, project_id = request
        code, task = (getter or _httpx_get)(f"{base}{qs}", headers)
        if (
            _HTTP_OK <= code < _HTTP_REDIRECT
            and isinstance(task, dict)
            and task.get("project_id") == project_id
        ):
            return task
    except Exception:  # noqa: BLE001 - an untrusted response must not pass the gate
        return None
    return None


def tfactory_verdict(  # noqa: PLR0911 - each refusal is an explicit fail-closed return
    spec_dir: Path,
    spec_id: str,
    *,
    head: str,
    getter: Getter | None = None,
    vote: dict[str, Any] | None = None,
) -> str | None:
    """The verdict TFactory itself recorded for this spec at ``head`` (#1695, #1766).

    ``"pass"``, ``"fail"`` or ``None`` (no trusted result: unconfigured,
    unreachable, wrong project, mismatched or missing ``source_sha``, not triaged,
    no or unknown verdicts). Only a ``reject`` fails; ``flag`` does not block;
    ``not_run`` rows (no evidence) are ignored, and an all-``not_run`` run is None.
    Never raises; logs nothing it fetched. ``vote``, if given, receives TFactory's
    ``verdict_vote`` summary (Factory#1963).
    """
    try:
        task = tfactory_task(spec_dir, spec_id, getter=getter)
        if task is None:
            return None
        request = _task_request(spec_dir, spec_id)
        if request is None:
            return None
        base, qs, headers, _ = request
        get = getter or _httpx_get
        status_json = task.get("status_json")
        if not (
            bool(head)
            and task.get("source_sha") == head
            and isinstance(status_json, dict)
            and status_json.get("status") == "triaged"
        ):
            return None
        code, doc = get(f"{base}/verdicts.json{qs}", headers)
        if not (
            _HTTP_OK <= code < _HTTP_REDIRECT
            and isinstance(doc, dict)
            and isinstance(doc.get("verdicts"), list)
        ):
            return None
        kinds = [
            e.get("verdict") if isinstance(e, dict) else None for e in doc["verdicts"]
        ]
    except Exception:  # noqa: BLE001 - no trusted result is not a pass
        return None
    # TFactory's `not_run` (no evidence) neither passes nor fails, as in its VAL (#2269).
    skipped = kinds.count("not_run")
    kinds = [k for k in kinds if k != "not_run"]
    if vote is not None and skipped:  # shown on a hold too (#2269 review)
        vote["not_run_excluded"] = skipped
    # A missing or unknown verdict is not green; neither is an all-not_run run.
    if not kinds or any(k not in ("accept", "flag", "reject") for k in kinds):
        return None
    verdict = "fail" if "reject" in kinds else "pass"
    summary = doc.get("verdict_vote")
    if vote is not None and isinstance(summary, dict):
        vote.update(summary)
    return verdict


def tfactory_verified_sha(
    spec_dir: Path, spec_id: str, *, getter: Getter | None = None
) -> str | None:
    """The commit TFactory's triaged result is for, or None (#2171). Never raises."""
    try:
        task = tfactory_task(spec_dir, spec_id, getter=getter)
        status = task.get("status_json") if task else None
        sha = task.get("source_sha") if task else None
        if (
            isinstance(status, dict)
            and status.get("status") == "triaged"
            and isinstance(sha, str)
            and re.fullmatch(r"[0-9a-fA-F]{40}", sha)
        ):
            return sha
    except Exception:  # noqa: BLE001 - no trusted result is not a verified commit
        return None
    return None


def wants_auto_handoff(spec_dir: Path) -> bool:
    """True if the task opted into auto-handover to TFactory on completion.

    Read from ``task_metadata.json`` (``auto_handover_tfactory``). Best-effort:
    a missing/unreadable file means "no".
    """
    try:
        meta = json.loads((Path(spec_dir) / "task_metadata.json").read_text())
    except (OSError, json.JSONDecodeError):
        return False
    return bool(
        isinstance(meta, dict)
        and (meta.get("auto_handover_tfactory") or meta.get("autoHandoverTFactory"))
    )


async def maybe_auto_handoff_tfactory(
    spec_dir: Path,
    spec_id: str,
    *,
    contract: dict[str, Any] | None,
    task_id: str | None = None,
) -> dict:
    """On a task's terminal SUCCESS, hand the finished build to TFactory for
    testing — but only when the task opted in (``auto_handover_tfactory`` in
    task_metadata) AND TFactory is configured (``TFACTORY_BASE_URL``). The
    handoff carries the spec's requirements + PFactory/Task-Contract meta + the
    mutation ledger as evidence. Best-effort: never raises, never blocks task
    completion (#496).
    """
    spec_dir = Path(spec_dir)
    if not wants_auto_handoff(spec_dir):
        return {"sent": False, "reason": "not_requested"}
    # A build that wrote nothing has nothing to verify, and handing it off is
    # actively harmful: TFactory checks the branch out, finds no implementation,
    # generates tests against the missing feature, and reports a rigorous-looking
    # negative for code that was never written (#984 — same hollow-verify shape
    # as TFactory #729, reached from the build side). Observed live: the branch
    # for spec 005 was the same commit as its base, the build still reported
    # success in four minutes, and verify was handed a tree with no build in it.
    # Only an explicit 0 blocks — `None` means unknowable, and refusing a build
    # we merely could not measure would be worse than the bug.
    # #2537: completion and the post-merge re-test both get here. Checked first:
    # the payload's push would recreate a deleted branch, and a sent build whose
    # branch is gone can count as empty.
    if await asyncio.to_thread(_already_sent, spec_dir, spec_id):
        return {"sent": False, "reason": "already_sent"}
    if build_commit_count(spec_dir, spec_id) == 0:
        return {"sent": False, "reason": "empty_build"}
    try:
        # Off the event loop: it pushes the build branch (LFS upload up to 600 s).
        payload = await asyncio.to_thread(
            build_ingest_payload,
            spec_dir,
            spec_id,
            contract=contract,
            task_id=task_id,
        )
        result = await send_handoff(payload)
    except (RemoteBranchMoved, PushFailed) as refused:
        # No marker: an earlier hand-over's record stays as it is.
        _log.warning("[handoff] %s", refused.detail)
        moved = isinstance(refused, RemoteBranchMoved)
        reason = "remote_branch_moved" if moved else "push_failed"
        return {"sent": False, "reason": reason, "detail": refused.detail}
    except Exception as exc:  # noqa: BLE001 — must never break task completion
        return {"sent": False, "reason": "error", "error": str(exc)[:300]}
    # Record a local marker so the UI / operator can see the handoff outcome.
    with contextlib.suppress(OSError):
        write_handoff_record(spec_dir, result)
    return result
