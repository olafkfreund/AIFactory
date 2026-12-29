"""Governed tier-driven ingest from a labelled issue (RFC-0011, #635).

``POST /api/tasks/from-issue`` is the endpoint the label poller (and the GH
Actions ``aifactory-task.yml`` fast path, which referenced a non-existent
``/from-github-issue``) call to turn a labelled issue into a build.

Flow:
  1. Resolve the issue body + labels — either from the request ``payload`` /
     ``labels`` directly, or by fetching via the project's ``GitProvider``
     (provider-agnostic: GitHub / GitLab / Azure DevOps).
  2. Classify the RFC-0011 difficulty tier (``classify_tier`` / ``tier_for``),
     forcing ``hard`` for a ``migration`` rewrite.
  3. Build the tier ``execution`` block (model / skip_planning / review_tier /
     complexity / autonomy_tier) via ``intake.build_execution_block``.
  4. Create a spec (mirroring ``import_github_issues``), apply the execution
     profile to ``task_metadata.json`` (reusing ``apply_execution_profile`` from
     the trusted-plan path), stamp the issue number for RFC-0001 correlation,
     and start the build.

Low/medium ride the skip-planning fast path; hard keeps full planning. Heavy
deps (the agent SDK) are imported lazily so the module stays unit-testable.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import sys
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from server import project_registry
from server.database.engine import get_db
from server.error_ref import client_error
from server.routes.git import run_git_command
from server.routes.project_authz import authorize_project_for_user, guarded_by
from server.services import task_control
from server.services.audit_service import ACTION_TASK_CREATE, audit_task_action
from server.services.build_backend import BuildBackendUnavailableError
from server.services.completion import (
    correlation_key,
    read_contract_key,
    read_issue_repo,
)
from server.services.issue_specs import (
    HOST_PROVIDER,
    issue_specs,
    qualified_repo,
    repo_id,
    same_repo,
    specs_of,
)
from server.services.originator import issue_originator, principal_attribution
from server.services.trusted_contract_store import (
    TrustedContractStore,
    spec_key_for_dir,
)
from server.specpath import safe_spec_component

from ..tenancy import resolve_tenant, stamp_spec_tenant

# Add the backend dir to sys.path so backend seams resolve (mirrors execution.py).
_BACKEND_DIR = Path(__file__).resolve().parents[3] / "backend"
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from intake import build_execution_block  # noqa: E402 — needs sys.path above
from pfactory.tiers import classify_parallel, classify_tier, tier_for  # noqa: E402
from repo_ref import parse_repo_ref, qualify_repo  # noqa: E402
from runners.github.providers.protocol import as_issue_int  # noqa: E402
from trusted_plan import (  # noqa: E402
    TrustedPlanVerification,
    apply_execution_profile,
    install_contract,
    verify_trusted_plan,
)

logger = logging.getLogger(__name__)

router = APIRouter()


# #2401: the only agents a caller may name, and the model the server runs for
# each. "claude" has no entry: it keeps the tier's Claude model.
_AGENT_MODELS = {"codex": "codex", "antigravity": "antigravity"}


class FromIssueRequest(BaseModel):
    """Request to ingest a labelled issue as a tier-driven build."""

    project_id: str = Field(..., description="Target AIFactory project id")
    provider: str | None = Field(
        None, description="Git provider hint (github|gitlab|azure_devops)"
    )
    repo: str | None = Field(
        None,
        description=(
            "The task contract's repo reference, optionally provider-qualified "
            "(RFC-0020 3.5): 'owner/repo' | 'gitlab:group/project' | "
            "'azure_devops:org/project/repo'. Decides which git HOST this build "
            "belongs to, outranking the project's gitProvider setting, and is "
            "recorded on the spec so the PR endgame honours it too."
        ),
    )
    issue_number: int | None = Field(
        None, description="Issue/work-item number to fetch via the provider"
    )
    payload: dict | None = Field(
        None, description="Pre-fetched issue dict (title/body/labels); skips fetch"
    )
    labels: list[str] | None = Field(
        None, description="Label names override (e.g. from a webhook)"
    )
    change_mode: str | None = Field(
        None, description="change-mode; 'migration' forces the hard tier"
    )
    auto_continue: bool = Field(True, description="Auto-continue to next phase")
    base_branch: str | None = Field(None, description="Base branch for the worktree")
    agent: Literal["claude", "codex", "antigravity"] | None = Field(
        None,
        description=(
            "Coding agent for this build's planning, coding and QA-fix phases. "
            "Omitted: the tier's model, as before. codex and antigravity need "
            "AIFACTORY_RUNTIMES and a login, else 422 agent_unavailable."
        ),
    )
    contract: dict[str, Any] | None = Field(
        None,
        description=(
            "The approved plan's signed Task Contract (RFC-0002). It is verified and "
            "becomes the build's trusted contract. AIFactory still plans its own steps."
        ),
    )


def _require_agent_available(agent: str | None) -> None:
    """422 unless a requested ``agent`` is operator-enabled and logged in (#2401).

    claude is always enabled, and its login comes from the profile pool and is
    checked by the build's own auth pre-flight, so it is not checked here.
    """
    model = _AGENT_MODELS.get(agent or "")
    if agent is None or model is None:
        return
    from core.runtime_gating import is_runtime_enabled  # noqa: PLC0415
    from qa.independence import is_configured  # noqa: PLC0415

    from server.services.build_backend import build_receives_login  # noqa: PLC0415

    try:
        enabled = is_runtime_enabled(agent)
    except ValueError:  # bad AIFACTORY_RUNTIMES: the build would refuse it too
        enabled = False
    if not enabled:
        reason = "is not enabled on this deployment (AIFACTORY_RUNTIMES)"
    elif not (is_configured(model) and build_receives_login(agent)):
        reason = "has no CLI, or no login a build would receive"
    else:
        return
    raise HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        detail={
            "error": "agent_unavailable",
            "message": f"Agent '{agent}' {reason}.",
        },
    )


def _apply_agent(execution: dict[str, Any], agent: str | None) -> None:
    """Run planning, coding and QA-fix on ``agent`` (#2401).

    ``model`` stays a Claude model: it is what QA reviews on, and what keeps the
    non-Claude-to-Sonnet retry (process_monitor) from swapping the agent out.
    """
    if agent is None:
        return
    from phase_config import infer_provider_from_model  # noqa: PLC0415

    if infer_provider_from_model(execution["model"]) != "claude":
        execution["model"] = "sonnet"  # e.g. an ollama low tier
    model = _AGENT_MODELS.get(agent, execution["model"])
    execution["phase_models"] = dict.fromkeys(("planning", "coding", "qa_fixer"), model)


async def _record_agent(
    spec_dir: Path, task_id: str, agent: str | None, raw_request: Request | None
) -> None:
    """Keep the requested agent with the task and write the audit row (#2401)."""
    if agent is None:
        return
    _set_task_metadata_flag(spec_dir, "requestedAgent", agent)
    if raw_request is not None:
        await audit_task_action(
            getattr(raw_request.state, "user", None) or {"id": None},
            ACTION_TASK_CREATE,
            task_id,
            raw_request,
            details={"agent": agent},
        )


def _normalize_issue(payload: dict | None, issue_number: int | None = None) -> dict:
    """Pull title/body/number/labels/url out of a provider/gh issue dict.

    ``issue_number`` is the request's own field, used only when the payload
    carries no number of its own. A caller that sends BOTH a pre-fetched payload
    and the number it fetched it by used to lose the number here, and a spec
    written without one correlates on the synthetic ``af-<task_id>`` key that
    nothing else joins on — which is how a build's whole token spend landed on
    an orphan work item and the cockpit reported $0.00 (#1418).
    """
    payload = payload or {}
    raw_labels = payload.get("labels") or []
    label_names = [
        lbl.get("name", "") if isinstance(lbl, dict) else str(lbl) for lbl in raw_labels
    ]
    number = payload.get("number")
    return {
        "number": issue_number if number is None else number,
        "title": payload.get("title", "") or "",
        "body": payload.get("body", "") or "",
        "url": payload.get("url", "") or payload.get("htmlUrl", "") or "",
        "state": (payload.get("state", "") or "").lower(),
        "labels": [name for name in label_names if name],
    }


def _declared_repo(request: FromIssueRequest) -> str:
    """This request's provider-qualified repo reference (RFC-0020 3.5).

    ``repo``'s own qualification wins; the older ``provider`` hint fills a gap in
    an unqualified one, so a caller written before phase 5 keeps working. The
    other order would let ``provider``'s default silently override an explicit
    ``gitlab:`` reference, which is the bug Factory#366 closes.
    """
    return qualified_repo(request.repo, request.provider)


_PROVIDER_HOST = {v: k for k, v in HOST_PROVIDER.items()}


def _origin_url(project_path: Path) -> str:
    """The checkout's ``origin`` URL; "" when it cannot be read (local, no network)."""
    result = run_git_command(["remote", "get-url", "origin"], str(project_path))
    return result.get("output", "") if result["success"] else ""


@dataclass(frozen=True)
class _OwnRepo:
    """What a project says its own repository is (#1900)."""

    provider: str | None  # gitProvider, else derived from the own host
    paths: frozenset[str]
    hosts: frozenset[str]
    base: tuple[str, str]  # (host, subpath) of gitBaseUrl


def _project_repos(project_id: str, project_path: Path) -> _OwnRepo:
    """The project's own repo: ``gitRepo``, ``clonedFrom``, then checkout origin."""
    project = project_registry.load_projects().get(project_id) or {}
    settings = project.get("settings") or {}
    base = repo_id(settings.get("gitBaseUrl"))
    candidates = (
        settings.get("gitRepo"),
        project.get("clonedFrom"),
        _origin_url(project_path),
    )
    own = [repo_id(c, base) for c in candidates if c]
    hosts = [h for h, _ in own if h] + ([base[0]] if base[0] else [])
    provider = (settings.get("gitProvider") or "").strip().lower() or next(
        (HOST_PROVIDER[h] for h in hosts if h in HOST_PROVIDER),
        None if hosts else "github",  # nothing hosted: what the provider defaults to
    )
    if not hosts and provider in _PROVIDER_HOST:
        hosts = [_PROVIDER_HOST[provider]]
    return _OwnRepo(
        provider=provider,
        paths=frozenset(p for _, p in own if p),
        hosts=frozenset(hosts),
        base=base,
    )


def _check_declared_repo(project_id: str, project_path: Path, repo_ref: str) -> str:
    """#1900: a declared repo must be the project's own (its gitToken goes there).

    A declared host must be the project's host; a bare ``owner/repo`` compares
    by path. The declared provider must match the project's; when it cannot be
    derived, a non-GitHub prefix needs ``gitBaseUrl`` so the token never goes
    to a public default host. Returns the normalised ``[provider:]owner/repo``
    to store and pass on ("" when nothing is declared).
    """
    declared = parse_repo_ref(repo_ref)
    if declared is None:
        return ""
    prefix, project = declared
    own = _project_repos(project_id, project_path)
    host, path = repo_id(project, own.base)
    provider_ok = (
        prefix == own.provider
        if own.provider
        else prefix == "github" or bool(own.base[0])
    )
    if path not in own.paths or (host and host not in own.hosts) or not provider_ok:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"repo {repo_ref!r} is not this project's repository",
        )
    normalised: str = qualify_repo(prefix, repo_id(project, own.base, fold=False)[1])
    return normalised


def _check_contract(
    request: FromIssueRequest, project_path: Path, contract: dict[str, Any]
) -> TrustedPlanVerification:
    """422 unless this is a signed, complete plan for this repository (#2605)."""
    verdict = verify_trusted_plan(contract)
    reasons = list(verdict.reasons)
    if verdict.ok:
        provenance = contract.get("provenance") or {}
        baseline = contract.get("baseline")
        if provenance.get("source_branch"):
            reasons.append("the plan belongs to a pull request; send it to from-plan")
        if request.base_branch not in (None, _signed_base(contract)) and _signed_base(
            contract
        ):
            reasons.append("the plan was approved for another base branch")
        for block in (provenance, baseline if isinstance(baseline, dict) else {}):
            if block.get("repo") and not _is_own_repo(
                request.project_id, project_path, str(block["repo"])
            ):
                reasons.append("the plan is for another repository")
    if reasons or not verdict.ok:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"message": "Contract rejected", "reasons": reasons},
        )
    return verdict


def _signed_base(contract: dict[str, Any] | None) -> str | None:
    base = ((contract or {}).get("provenance") or {}).get("base_ref")
    return str(base) if base else None


def _is_own_repo(project_id: str, project_path: Path, signed: str) -> bool:
    try:
        return bool(_check_declared_repo(project_id, project_path, signed))
    except HTTPException:
        return False


def _approved_text(contract: dict[str, Any]) -> str:
    """The approved criteria, for the planner that reads the spec."""
    criteria = contract.get("final_acceptance")
    if not isinstance(criteria, list) or not criteria:
        return ""
    lines = "\n".join(f"- {str(c).strip()}" for c in criteria if str(c).strip())
    return (
        "\n\n## Approved plan\n\nA person approved these acceptance criteria. "
        f"They replace any other list of criteria above.\n\n{lines}\n"
    )


async def _fetch_issue_via_provider(
    project_id: str, issue_number: int, *, repo_ref: str | None = None
) -> dict:
    """Fetch an issue through the project's GitProvider (provider-agnostic).

    ``repo_ref`` carries the declared host, so an issue is FETCHED from the same
    place the build will be pushed to. Without it the fetch used the project's
    default provider while the rest of the run used the declaration, which is a
    worse failure than either alone: the issue reads fine and the work lands
    somewhere else.
    """
    from .github import _get_project_provider

    provider = _get_project_provider(project_id, repo_ref=repo_ref)
    issue = await provider.fetch_issue(issue_number)
    kind = getattr(provider, "provider_type", None)
    kind = getattr(kind, "value", kind)
    return {
        "number": as_issue_int(issue.number),
        "title": issue.title,
        "body": issue.body,
        "url": issue.url,
        "state": issue.state,
        "labels": list(issue.labels),
        # Trusted only here: the provider read it from the host. A caller's
        # payload could name anyone, so the payload path records no originator.
        "originator": issue_originator(
            kind if isinstance(kind, str) else None, issue.author
        ),
    }


def _write_spec(
    project_path: Path,
    spec_id: str,
    issue: dict,
    execution: dict,
    tier_value: str,
    tenant: str = "default",
    repo_ref: str | None = None,
    principal: object = None,
    originator: str | None = None,
    approved: str = "",
    verdict: TrustedPlanVerification | None = None,
) -> Path:
    """Create the spec dir, write requirements.json + apply the execution profile."""
    specs_dir = project_path / ".aifactory" / "specs"
    specs_dir.mkdir(parents=True, exist_ok=True)
    spec_dir = specs_dir / spec_id
    spec_dir.mkdir(parents=True, exist_ok=True)

    requirements: dict = {
        "title": issue.get("title") or f"Issue #{issue.get('number')}",
        "description": issue.get("body", ""),
        "source": "rfc0011-intake",
        "created_at": datetime.now(UTC).isoformat(),
        "intake": {"tier": tier_value, "autonomy_tier": tier_value},
        "githubIssue": {
            "number": issue.get("number"),
            "url": issue.get("url", ""),
            "state": issue.get("state", ""),
            "labels": issue.get("labels", []),
            # The provider-qualified reference (RFC-0020 3.5). Recorded HERE
            # because gather_pr_context already reads githubIssue.repo to find
            # the repository, so the host arrives on the endgame's existing path
            # rather than through a new one it would have to be taught. The key
            # name is a legacy of when GitHub was the only host; the value is
            # not GitHub-specific any more.
            "repo": repo_ref or "",
        },
    }
    requirements.update(principal_attribution(principal))
    requirements["originator"] = originator
    # RFC-0001 correlation: stamp the issue number on first write so the cockpit
    # threads plan->code->test instead of minting an orphan card.
    number = issue.get("number")
    provenance: dict = {}
    if isinstance(number, int):
        provenance["issue_number"] = number
    if repo_ref:
        # Mirrors the contract's own provenance.repo, so a spec created from an
        # issue and one created from a signed plan describe their target the
        # same way.
        provenance["repo"] = repo_ref
    if verdict is not None:
        provenance["approved_by"] = verdict.approved_by
        provenance["approval_timestamp"] = verdict.approval_timestamp
        provenance["trusted_plan"] = True
    if provenance:
        requirements["provenance"] = provenance

    card = _read_requirements(spec_dir)
    if _is_imported_card(card):
        # #2546: the build takes over the card: keep its text and markers.
        kept = {k: card[k] for k in ("title", "description") if card.get(k)}
        link = {k: v for k, v in requirements["githubIssue"].items() if v}
        requirements = {**card, **requirements, **kept}
        requirements["githubIssue"] = {**card["githubIssue"], **link}
        requirements["originator"] = originator or card.get("originator")

    requirements["description"] = f"{requirements['description']}{approved}"
    (spec_dir / "requirements.json").write_text(json.dumps(requirements, indent=2))

    # #806: run.py's find_spec only recognizes a spec dir that contains
    # spec.md, and _start_build spawns run.py directly (it never passes the
    # execution.py simple fast path that generates one). Without this file
    # every from-issue tier dies at spawn with "Spec not found".
    spec_md = spec_dir / "spec.md"
    if not spec_md.exists():
        spec_md.write_text(
            f"# {requirements['title']}\n\n{requirements['description']}\n"
        )
    elif approved:
        spec_md.write_text(spec_md.read_text().rstrip() + approved)

    # Reuse the trusted-plan execution-profile writer: maps the snake_case
    # execution block into task_metadata.json (model/skipPlanning/reviewTier/...).
    apply_execution_profile(spec_dir, {"execution": execution})

    # Opt intake builds into the TFactory auto-handoff so a finished autonomous
    # build is INDEPENDENTLY verified — the fleet's whole point. The handoff
    # (maybe_auto_handoff_tfactory) reads auto_handover_tfactory from
    # task_metadata and is itself a no-op unless TFACTORY_BASE_URL is configured,
    # so this is safe when TFactory is absent. Default on; opt out per deployment
    # with AIFACTORY_INTAKE_AUTO_HANDOFF in {0,false,no,off}.
    if _intake_auto_handoff_enabled():
        _set_task_metadata_flag(spec_dir, "auto_handover_tfactory", True)
    # Multi-tenancy (#925): record the creating tenant (no-op unless enabled).
    stamp_spec_tenant(spec_dir, tenant)
    return spec_dir


def _hands_over(spec_dir: Path) -> bool:
    """Whether the finished build goes to TFactory from here, so that a caller does
    not start a second test run (#2603)."""
    from pfactory.tfactory_client import (  # noqa: PLC0415 - backend path
        _sent_commit,
        tfactory_config,
        wants_auto_handoff,
    )

    # It happened, whatever the settings say now. The last send, or one before it:
    # a send can be taken without a confirmed commit.
    if (_read_json(spec_dir / "tfactory_handoff.json").get("sent") is True) or (
        _sent_commit(spec_dir)
    ):
        return True
    return wants_auto_handoff(spec_dir) and bool(tfactory_config()["base_url"])


def _url_names_other_repo(url: str, repo_ref: str | None) -> bool:
    """Whether an issue URL belongs to another repo than ``repo_ref``."""
    return bool(repo_ref and "://" in url) and not same_repo(
        url, repo_ref or "", bare=""
    )


def _spec_is_of_another(
    spec_dir: Path, issue_number: int, repo_ref: str | None, watched: list[str]
) -> bool:
    """Whether a spec records another issue, or another ``watched`` repo (#2541).

    A URL cannot tell a renamed repo from a different one, so a repo intake does
    not watch is taken for this one: building the issue twice costs a paid run.
    """
    try:
        requirements = json.loads((spec_dir / "requirements.json").read_text())
    except (OSError, ValueError):
        return False
    for key in ("issue", "githubIssue"):
        record = requirements.get(key)
        if isinstance(record, dict):
            if str(record.get("number")) != str(issue_number):
                return True
            if url := str(record.get("url") or ""):
                return _url_names_other_repo(url, repo_ref) and any(
                    not _url_names_other_repo(url, w) for w in watched
                )
            break  # a webhook without a URL: the provenance names the repo
    provenance = requirements.get("provenance")
    if not isinstance(provenance, dict) or not provenance.get("issue_number"):
        return False
    stored = provenance.get("repo")
    return str(provenance["issue_number"]) != str(issue_number) or bool(
        repo_ref
        and stored
        and not same_repo(str(stored), repo_ref, bare="")
        and any(same_repo(str(stored), w, bare="") for w in watched)
    )


def _find_existing_spec(
    project_path: Path,
    issue_number: int,
    repo_ref: str | None = None,
    *,
    intake_only: bool = False,
) -> str | None:
    """Return the spec id this issue already has, if any (#878, #2546).

    So a redelivered, imported or Auto-Fixed issue keeps its one spec. A spec of
    another repo than ``repo_ref`` (a reference or the issue's URL) does not
    match (#1775), nor does one whose Auto-Fix start failed before any build.
    Of several matches, a built one wins, then a started one (#2496).
    ``intake_only`` counts from-issue's own record alone (#2541).
    """
    found = issue_specs(project_path)
    in_repo = specs_of(found, issue_number, repo_ref)
    specs_dir = project_path / ".aifactory" / "specs"
    matches: list[str] = []
    for spec_id, _ in found.get(issue_number, []):
        spec_dir = specs_dir / spec_id
        requirements = _read_requirements(spec_dir)
        provenance = requirements.get("provenance")
        provenance = provenance if isinstance(provenance, dict) else {}
        # int or digit string, as issue_specs takes them; True is neither.
        own = str(provenance.get("issue_number")) == str(issue_number)
        if intake_only and not own:
            continue
        if requirements.get("startFailed") and not _has_build_records(spec_dir):
            continue
        if spec_id not in in_repo:
            continue
        matches.append(spec_id)
    if len(matches) > 1:
        for spec_id in matches:
            if _has_build_records(specs_dir / spec_id):
                return spec_id
        for spec_id in matches:
            if not _start_was_lost(project_path, spec_id):
                return spec_id
    return matches[0] if matches else None


def _has_build_records(spec_dir: Path, *, worktree: bool = True) -> bool:
    """A build was spawned, planned, queued or stopped for this spec (#2496).

    The bare task worktree proves nothing: a kubejob dispatch makes it before
    the Job create. ``worktree=False`` for a new spec, whose id may be reused.
    """
    dirs = [spec_dir]
    if worktree:
        tree = spec_dir.parents[1] / "worktrees" / "tasks" / spec_dir.name
        dirs.append(tree / ".aifactory" / "specs" / spec_dir.name)
    return any(
        (d / name).exists()
        for d in dirs
        for name in ("task_logs.json", "implementation_plan.json")
        # Unreadable control raises: refuse rather than guess.
    ) or bool(task_control.read_control(spec_dir).get("status"))


def _is_imported_card(requirements: object) -> bool:
    """A backlog card written by GitHub import: nothing has started it yet."""
    return (
        isinstance(requirements, dict)
        and requirements.get("source") == "github"
        and isinstance(requirements.get("githubIssue"), dict)
    )


def _read_json(path: Path) -> dict[str, Any]:
    try:
        found = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def _read_requirements(spec_dir: Path) -> dict[str, Any]:
    return _read_json(spec_dir / "requirements.json")


def _start_was_lost(project_path: Path, spec_id: str) -> bool:
    """True for a from-issue or imported spec with no record of a build (#2496)."""
    spec_dir = project_path / ".aifactory" / "specs" / safe_spec_component(spec_id)
    requirements = _read_requirements(spec_dir)
    return (
        requirements.get("source") == "rfc0011-intake"
        or _is_imported_card(requirements)
    ) and not _has_build_records(spec_dir)


def _intake_auto_handoff_enabled() -> bool:
    """Whether intake builds auto-hand off to TFactory (default on)."""
    return (
        os.environ.get("AIFACTORY_INTAKE_AUTO_HANDOFF") or ""
    ).strip().lower() not in {"0", "false", "no", "off"}


def _set_task_metadata_flag(spec_dir: Path, key: str, value: object) -> None:
    """Merge a single flag into task_metadata.json (best-effort)."""
    tm_file = spec_dir / "task_metadata.json"
    try:
        tm = json.loads(tm_file.read_text()) if tm_file.exists() else {}
    except (OSError, json.JSONDecodeError):
        tm = {}
    if isinstance(tm, dict):
        tm[key] = value
        with contextlib.suppress(OSError):
            tm_file.write_text(json.dumps(tm, indent=2))


@contextlib.asynccontextmanager
async def _one_delivery(project_id: str, issue_number: object) -> AsyncIterator[None]:
    """One from-issue delivery of an issue at a time, also across replicas (#2496).

    The repo is not in the key: it is optional in a request, so two deliveries of
    one issue could miss each other.
    """
    if not isinstance(issue_number, int):  # no dedup either: every call is new
        yield
        return
    # Lazy, like _start_build: tests patch it on the agent_service module.
    from server.services.agent_service import get_agent_service  # noqa: PLC0415 - above

    claim = await get_agent_service().claim_fixer(f"{project_id}#issue-{issue_number}")
    if claim is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Another request is taking in this issue, or the build store "
            "cannot be read; retry.",
        )
    try:
        yield
    finally:
        await claim.release()


@router.post("/from-issue")
@guarded_by(authorize_project_for_user)
async def create_from_issue(
    request: FromIssueRequest,
    raw_request: Request = None,  # FastAPI injects; None lets direct callers omit
    db: Annotated[AsyncSession | None, Depends(get_db)] = None,
):
    """Ingest a labelled issue and start a tier-driven governed build.

    One spec per issue: an issue that already has one is answered with it. An
    imported card that was never built is built in place.
    """
    # #1898: project_id is in the body, so require_project_access (path/query)
    # cannot see it; apply its shared rule here. Service token and auth-disabled
    # pass; raw_request is None only for in-process callers (#1466).
    if raw_request is not None:
        if db is None:  # FastAPI always injects it; never skip authz silently
            raise HTTPException(status_code=500, detail="Authorization unavailable")
        await authorize_project_for_user(
            getattr(raw_request.state, "user", None), request.project_id, db, "member"
        )

    projects_path = _resolve_project_path(request.project_id)
    if projects_path is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Project {request.project_id} not found",
        )
    repo_ref = _check_declared_repo(
        request.project_id, projects_path, _declared_repo(request)
    )
    verdict = (
        _check_contract(request, projects_path, request.contract)
        if request.contract is not None
        else None
    )

    # 1. Resolve the issue: explicit payload wins; otherwise fetch via provider.
    originator: str | None = None
    if request.payload is not None:
        issue = _normalize_issue(request.payload, request.issue_number)
    elif request.issue_number is not None:
        try:
            fetched = await _fetch_issue_via_provider(
                request.project_id,
                request.issue_number,
                repo_ref=repo_ref,
            )
        except Exception as exc:  # noqa: BLE001 — surface a clean 502
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=client_error(
                    logger, f"Failed to fetch issue #{request.issue_number}", exc
                ),
            ) from exc
        issue = _normalize_issue(fetched)
        originator = fetched.get("originator")
    else:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Provide either payload or issue_number",
        )

    async with _one_delivery(request.project_id, issue.get("number")):
        return await _ingest_issue(
            request, raw_request, projects_path, repo_ref, issue, originator, verdict
        )


async def _ingest_issue(  # noqa: PLR0913 - what create_from_issue already resolved
    request: FromIssueRequest,
    raw_request: Request | None,
    projects_path: Path,
    repo_ref: str,
    issue: dict[str, Any],
    originator: str | None,
    verdict: TrustedPlanVerification | None,
) -> dict[str, Any]:
    """Answer for the existing spec, or write one and start its build."""
    from .tasks import get_next_spec_id

    # Idempotency by issue number (#878): a redelivered issue (e.g. reclaim
    # after a crash between task creation and claim confirmation) must not
    # mint a duplicate spec/build — no-op onto the existing one.
    issue_number = issue.get("number")
    existing_spec_id, card = None, False
    if isinstance(issue_number, int):
        existing_spec_id = _find_existing_spec(
            projects_path, issue_number, repo_ref or None
        )
        if existing_spec_id is not None:
            existing_dir = projects_path / ".aifactory" / "specs" / existing_spec_id
            # #2546: an unstarted imported card is built below, in place. A card
            # with a job row, live or ended, goes the lost-start way: no rewrite.
            if _is_imported_card(_read_requirements(existing_dir)) and _start_was_lost(
                projects_path, existing_spec_id
            ):
                # Lazy, like _start_build: tests patch it on agent_service.
                from server.services.agent_service import (  # noqa: PLC0415
                    get_agent_service,
                )

                card = not await get_agent_service().prior_build(
                    f"{request.project_id}:{existing_spec_id}"
                )
        if existing_spec_id is not None and not card:
            from phase_config import load_task_metadata  # noqa: PLC0415

            metadata = load_task_metadata(existing_dir) or {}
            # The existing task's agent, not this request's; only when asked.
            stored = metadata.get("requestedAgent")
            hands_over = _hands_over(existing_dir)  # before a start that must not fail
            # #2496: the first start failed, so this retry is the start.
            if _start_was_lost(projects_path, existing_spec_id):
                _require_agent_available(stored)
                await _start_build(
                    task_id=f"{request.project_id}:{existing_spec_id}",
                    project_path=projects_path,
                    spec_id=existing_spec_id,
                    execution={"skip_planning": metadata.get("skipPlanning")},
                    auto_continue=request.auto_continue,
                    base_branch=metadata.get("base_branch"),
                    retry=True,
                )
            return {
                **({"agent": stored} if request.agent else {}),
                "success": True,
                "task_id": f"{request.project_id}:{existing_spec_id}",
                "spec_id": existing_spec_id,
                "deduplicated": True,
                "tfactory_handoff": hands_over,
                "issue_number": issue_number,
                # The stored spec's repo is the truth for a dedup (#1775).
                "correlation_key": correlation_key(
                    f"{request.project_id}:{existing_spec_id}",
                    issue_number,
                    read_issue_repo(existing_dir),
                    read_contract_key(existing_dir),
                ),
                "message": (
                    f"Issue #{issue_number} already ingested as spec "
                    f"{existing_spec_id}; not creating a duplicate."
                ),
            }

    _require_agent_available(request.agent)

    # Label override (e.g. from a webhook) takes precedence over the issue's own.
    if request.labels is not None:
        issue["labels"] = list(request.labels)

    # 2. Classify the tier (highest-wins), migration forces hard.
    labelled_tier = classify_tier(issue["labels"])

    class _Carrier:
        tier = labelled_tier

    # The build treats a signed migration as one, so its tier must too (#2605).
    signed_mode = (request.contract or {}).get("change_mode")
    change_mode = "migration" if signed_mode == "migration" else request.change_mode
    tier = tier_for(_Carrier(), change_mode=change_mode)

    # 2b. Parallelism is a separate axis: factory:parallel / factory:serial
    # (opt-out wins), factory:workers=N tunes the cap. Unlabelled => the
    # AIFACTORY_INTAKE_PARALLEL deployment default (off).
    parallel, workers = classify_parallel(issue["labels"])

    # 3. Build the tier execution block. parallel/workers land in
    # task_metadata.json via apply_execution_profile, where the agent service
    # reads them back when it starts the build.
    execution = build_execution_block(
        tier,
        change_mode=change_mode,
        parallel=parallel,
        workers=workers,
    )
    _apply_agent(execution, request.agent)

    # 4. Create the spec + apply the profile + start the build.
    project_path = projects_path
    spec_id = existing_spec_id or get_next_spec_id(
        project_path, issue["title"] or "intake-task"
    )
    if request.contract is not None:
        # No record, no build (#1667). The record and the copy come before the spec: a
        # retry finds a spec by its requirements, so it never finds one without them.
        planned_dir = (
            project_path / ".aifactory" / "specs" / safe_spec_component(spec_id)
        )
        try:
            await TrustedContractStore().put(
                spec_key_for_dir(planned_dir), spec_id, request.contract
            )
        except Exception as exc:
            logger.exception("from-issue: trusted contract record not written")
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Trusted contract record could not be stored",
            ) from exc
        install_contract(planned_dir, request.contract)
        if base := _signed_base(request.contract):  # a retry reads it from here
            _set_task_metadata_flag(planned_dir, "base_branch", base)
    spec_dir = _write_spec(
        project_path,
        spec_id,
        issue,
        execution,
        tier.value,
        tenant=resolve_tenant(raw_request),
        repo_ref=repo_ref,
        principal=getattr(raw_request.state, "user", None) if raw_request else None,
        originator=originator,
        approved=_approved_text(request.contract or {}),
        verdict=verdict,
    )
    # Persist the integration branch so the PR endgame targets it too —
    # gather_pr_context reads task_metadata.base_branch; without this a fleet
    # repo that integrates via dev would get its auto-PR opened against main.
    base_branch = request.base_branch or _signed_base(request.contract)
    if base_branch:
        _set_task_metadata_flag(spec_dir, "base_branch", base_branch)

    task_id = f"{request.project_id}:{spec_id}"
    hands_over = _hands_over(spec_dir)
    await _record_agent(spec_dir, task_id, request.agent, raw_request)
    await _start_build(
        task_id=task_id,
        project_path=project_path,
        spec_id=spec_id,
        execution=execution,
        auto_continue=request.auto_continue,
        base_branch=base_branch,
    )

    return {
        "success": True,
        "task_id": task_id,
        "spec_id": spec_id,
        "tier": tier.value,
        "execution": execution,
        "tfactory_handoff": hands_over,
        **({"agent": request.agent} if request.agent else {}),
        "issue_number": issue.get("number"),
        "correlation_key": correlation_key(
            task_id,
            issue.get("number"),
            read_issue_repo(spec_dir),
            read_contract_key(spec_dir),
        ),
        "message": (
            f"Ingested issue as {tier.value}-tier build "
            f"({request.agent or execution['model']})."
        ),
    }


def _resolve_project_path(project_id: str) -> Path | None:
    """Resolve a project id to its filesystem path (lazy import of projects)."""
    from server.project_registry import load_projects

    projects = load_projects()
    if project_id not in projects:
        return None
    return Path(projects[project_id]["path"])


async def _start_build(
    *,
    task_id: str,
    project_path: Path,
    spec_id: str,
    execution: dict,
    auto_continue: bool,
    base_branch: str | None,
    retry: bool = False,
) -> None:
    """Start the build via the agent service, unless it already started (#2496).

    The caller holds the issue's ``_one_delivery`` claim.
    """
    from server.project_registry import load_projects  # noqa: PLC0415 - test seam

    from ..services.agent_service import get_agent_service
    from ..services.delegation_runner import delegation_issue  # noqa: PLC0415, TID252
    from ..services.task_phase import should_pass_force  # noqa: PLC0415, TID252
    from ..websockets.events import emit_task_status

    agent_service = get_agent_service()
    # skip_planning fast path => force past the plan-review gate; hard keeps it.
    skip_planning = bool(execution.get("skip_planning"))
    try:
        spec_dir = project_path / ".aifactory" / "specs" / safe_spec_component(spec_id)
        prior = await agent_service.prior_build(task_id)
        if prior == "live" or _has_build_records(spec_dir, worktree=retry):
            return
        # An old job row only counts on a retry: a new spec may reuse an id.
        if retry and prior == "ended":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="An earlier start of this build ended and left no record; "
                "nothing is running. Check it and press Start.",
            )
        # #2589: a ticked task that cannot be handed over is not built here.
        project_id = task_id.partition(":")[0]
        delegation_issue(project_id, load_projects().get(project_id, {}), spec_dir)
        await agent_service.start_task_execution(
            task_id=task_id,
            project_path=project_path,
            spec_id=spec_id,
            auto_continue=auto_continue,
            base_branch=base_branch,
            mode="full",
            # A card or an edited task may ask for plan review: keep it (#2546).
            force=skip_planning and should_pass_force(spec_dir, False),
        )
        await emit_task_status(task_id, "in_progress")
    except (BuildBackendUnavailableError, HTTPException):
        raise
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=client_error(logger, "Failed to start build from issue", exc),
        ) from exc
