"""Lifespan wrapper for the RFC-0011 intake poller (#636).

Wires the pure loop logic in ``intake.poller`` to real collaborators (the
GitProvider abstraction for fetch/label/comment, HTTP for routing) and runs it
as a background asyncio task, modeled on ``services/outbox.py::relay_loop`` +
the web-server lifespan.

Env-gated and **off by default**:
  AIFACTORY_INTAKE_POLLER   "true" to enable (default off).
  AIFACTORY_INTAKE_REPOS    JSON list of
      {"provider","repo","project_id"[,"change_mode"][,"base_branch"]}: the
      list for repositories without a ``.factory.yml``. A GitHub repository
      with one on its default branch is watched for the project it names
      (#2174); discovery runs every 5 minutes and on a signed webhook.
  AIFACTORY_INTAKE_WEBHOOK_SECRET  HMAC secret of POST /api/intake/webhook/github
      (404 when unset), which only asks for an early discovery pass.
  AIFACTORY_INTAKE_INTERVAL_S   poll interval seconds (default 30).
  AIFACTORY_URL                 base URL for the /api/tasks/from-issue route.
  PFACTORY_INGEST_URL           PFactory ingest endpoint for hard-tier routing.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import dataclasses
import json
import logging
import os
import re
import sys
import threading
import time
from collections.abc import Awaitable, Callable, Coroutine, Mapping, Sequence
from contextlib import AbstractContextManager
from contextvars import ContextVar
from pathlib import Path
from typing import Any, TypeVar

# Backend seams (intake.poller, providers) — mirror execution.py's path shim.
_BACKEND_DIR = Path(__file__).resolve().parents[3] / "backend"
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from factory_common.logsafe import sanitize_log  # noqa: E402
from intake import factory_yml, processed_store  # noqa: E402
from intake.factory_yml import FactoryYmlError  # noqa: E402
from intake.poller import (  # noqa: E402
    IntakeIssue,
    PollerDeps,
    ProjectMissingError,
    RepoConfig,
    TerminalIntakeError,
    poll_once,
)
from pfactory.tiers import Tier, classify_tier  # noqa: E402
from runners.github.providers.protocol import as_issue_int  # noqa: E402

from server.config import get_settings  # noqa: E402
from server.project_registry import ProjectNotFoundError  # noqa: E402
from server.services.issue_specs import (  # noqa: E402
    qualified_repo,
    repo_form,
    same_repo,
)

logger = logging.getLogger(__name__)

_T = TypeVar("_T")

__all__ = [
    "poller_enabled",
    "load_repo_configs",
    "discover_repo_configs",
    "merge_repo_configs",
    "resolve_repo_configs",
    "interval_s",
    "build_deps",
    "poller_loop",
    "request_refresh",
    "intake_health",
    "is_watched",
]


class _WatchState:
    """Which watched repos (by position) have no project. Only the loop writes it."""

    def __init__(self) -> None:
        self.reset(())

    def reset(self, repos: Sequence[RepoConfig]) -> None:
        self.repos = repos
        self.missing: set[int] = set()

    def follow(self, repos: Sequence[RepoConfig]) -> None:
        """Take over a changed list; an entry still in it stays missing."""
        gone = {(self.repos[i].project_id, self.repos[i].repo) for i in self.missing}
        self.repos = repos
        self.missing = {
            i for i, cfg in enumerate(repos) if (cfg.project_id, cfg.repo) in gone
        }

    def update(self, found: dict[int, bool]) -> None:
        """Take in one completed pass; log only what changed since the last one."""
        for index, exists in found.items():
            if exists == (index not in self.missing):
                continue
            cfg = self.repos[index]
            if exists:
                self.missing.discard(index)
                logger.info("intake project for %s is back", sanitize_log(cfg.repo))
            else:
                self.missing.add(index)
                logger.warning(
                    "intake project %s for %s does not exist; its issues are not "
                    "picked up until AIFACTORY_INTAKE_REPOS or the repository's "
                    ".factory.yml is corrected",
                    sanitize_log(cfg.project_id),
                    sanitize_log(cfg.repo),
                )


_watch_state = _WatchState()


def intake_health() -> dict[str, bool | int]:
    """Counts only: ``/api/health`` is public, so no repo or project is named."""
    return {
        "enabled": poller_enabled(),
        "watched": len(_watch_state.repos),
        "missing_projects": len(_watch_state.missing),
    }


def is_watched(project_id: str) -> bool:
    """Whether the running poller watches a repo for this project."""
    return any(cfg.project_id == project_id for cfg in _watch_state.repos)


def watched_repos(project_id: str) -> list[str]:
    """The repos the running poller watches for this project."""
    return [c.repo for c in _watch_state.repos if c.project_id == project_id]


def owns_issue(project_id: str, repo: str, labels: list[str]) -> bool:
    """Whether intake starts this issue, so Auto-Fix must not (#2541)."""
    # A queued hard-tier issue is in PFactory, with no spec here to show it.
    if any(label.lower() == "factory:queued" for label in labels):
        return True
    if classify_tier(labels) is None or not is_watched(project_id):
        return False
    # An unknown repo counts as watched: a waiting issue beats a double start.
    return not repo or any(
        cfg.project_id == project_id and same_repo(cfg.repo, repo, bare="")
        for cfg in _watch_state.repos
    )


def poller_enabled() -> bool:
    """Whether the intake poller is turned on (default off)."""
    return (os.environ.get("AIFACTORY_INTAKE_POLLER") or "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def interval_s() -> float:
    try:
        return max(5.0, float(os.environ.get("AIFACTORY_INTAKE_INTERVAL_S", "30")))
    except (TypeError, ValueError):
        return 30.0


def requeue_after_s() -> float:
    """Grace before a build-less factory:queued issue is re-dispatched (#941).

    Floored at 60s so a build that is merely slow to write its spec is never
    re-opened out from under itself.
    """
    try:
        return max(
            60.0, float(os.environ.get("AIFACTORY_INTAKE_REQUEUE_AFTER_S", "600"))
        )
    except (TypeError, ValueError):
        return 600.0


def load_repo_configs() -> list[RepoConfig]:
    """Parse AIFACTORY_INTAKE_REPOS (JSON). Returns [] on any error."""
    raw = (os.environ.get("AIFACTORY_INTAKE_REPOS") or "").strip()
    if not raw:
        return []
    try:
        items = json.loads(raw)
    except json.JSONDecodeError:
        logger.error("AIFACTORY_INTAKE_REPOS is not valid JSON; poller idle")
        return []
    out: list[RepoConfig] = []
    for it in items if isinstance(items, list) else []:
        if not isinstance(it, dict):
            continue
        repo = it.get("repo")
        project_id = it.get("project_id")
        if not repo or not project_id:
            continue
        out.append(
            RepoConfig(
                provider=str(it.get("provider", "github")),
                repo=str(repo),
                project_id=str(project_id),
                change_mode=it.get("change_mode"),
                base_branch=it.get("base_branch"),
            )
        )
    return out


# --------------------------------------------------------------------------
# Real collaborators
# --------------------------------------------------------------------------


def _provider_for(cfg: RepoConfig):
    """The provider for THIS repo config — from the declaration, not the default.

    RFC-0020 3.5. This used to be a bare ``_get_project_provider(cfg.project_id)``,
    which read the AIFactory project's own ``gitProvider`` setting and defaulted
    it to ``github``. A ``RepoConfig`` that plainly said ``"provider": "gitlab"``
    was therefore polled through a GitHub client, and RFC-0011 label intake
    ignored the tenant's declaration entirely.

    ``cfg.repo`` is the provider-qualified reference; where it carries no
    qualification, ``cfg.provider`` (the older per-repo hint in
    ``AIFACTORY_INTAKE_REPOS``) supplies the host, so a deployment configured
    before phase 5 keeps working. The project's settings still supply the
    credential.
    """
    from ..routes.github import _get_project_provider

    # The reference's OWN qualification wins; cfg.provider only fills a gap.
    # Reversing this would let the field's "github" default silently override an
    # explicit gitlab: reference, which is the whole bug.
    try:
        return _get_project_provider(cfg.project_id, repo_ref=_declared_ref(cfg))
    except ProjectNotFoundError as exc:
        raise ProjectMissingError(str(exc)) from exc


def _declared_ref(cfg: RepoConfig) -> str:
    """``cfg``'s repo reference, qualified from ``cfg.provider`` if it is not."""
    return qualified_repo(cfg.repo, cfg.provider)


def _run_async(coro: Coroutine[Any, Any, _T]) -> _T:
    """Run a coroutine to completion from the (sync) poller thread."""
    return asyncio.run(coro)


# --------------------------------------------------------------------------
# Repo discovery by .factory.yml (#2174)
# --------------------------------------------------------------------------

FACTORY_YML = ".factory.yml"
_NOT_REGULAR = "must be a regular file of at most 64 KiB"
_HTTP_NOT_FOUND = 404

# project_id -> the last reason warned about, so an invalid file or a read error
# costs one log line, not one per pass. Written only by the single discovery
# pass that ``_discovery_lock`` admits, like ``_last_found``.
_discovery_warned: dict[str, str] = {}
# What the files alone gave on the last pass that succeeded.
_last_found: list[RepoConfig] = []
# One discovery pass per process, even when a lifespan restart leaves an old
# worker thread behind (a cancelled ``to_thread`` task keeps running).
_discovery_lock = threading.Lock()


# The gh client logs every failed command itself, so an unreadable repo would be
# logged on each pass. During a discovery read ``_warn_once`` reports it instead.
_reading_file: ContextVar[bool] = ContextVar("reading_factory_yml", default=False)


def _not_a_discovery_read(_record: logging.LogRecord) -> bool:
    return not _reading_file.get()


logging.getLogger("runners.github.gh_client").addFilter(_not_a_discovery_read)


class RepoNotReadableError(FactoryYmlError):
    """This project's credential cannot see the repository; another's may."""


def _warn_once(cfg: RepoConfig, outcome: str, reason: str) -> None:
    if _discovery_warned.get(cfg.project_id) == reason:
        return
    _discovery_warned[cfg.project_id] = reason
    logger.warning(
        "intake discovery: %s (%s) %s: %s",
        sanitize_log(cfg.project_id),
        sanitize_log(cfg.repo),
        outcome,
        sanitize_log(reason),
    )


def _candidates(projects: Mapping[str, Any]) -> dict[str, list[str]]:
    """GitHub repo -> the ids of the projects bound to it, in id order."""
    out: dict[str, list[str]] = {}
    for project_id, project in sorted(projects.items()):
        host, _, repo = str(project.get("repo_identity") or "").partition("/")
        if (
            host == "github.com"
            and repo
            and any(
                row.get("primary") and row.get("status") != "conflict"
                for row in project.get("repositories") or []
            )
        ):
            out.setdefault(repo, []).append(project_id)
    return out


def _onboard(
    reader: RepoConfig,
    text: str,
    candidates: Sequence[str],
    accepts: Callable[[RepoConfig], bool],
) -> RepoConfig:
    """The config a file asks for; ``FactoryYmlError`` when it cannot have it."""
    parsed = factory_yml.parse(text)
    cfg = dataclasses.replace(
        reader,
        project_id=parsed.project,
        change_mode=parsed.change_mode,
        base_branch=parsed.base_branch,
    )
    if parsed.project not in candidates or not accepts(cfg):
        raise FactoryYmlError("file names a project that cannot take this repository")
    return cfg


def _discover_one(
    repo: str,
    candidates: Sequence[str],
    read_file: Callable[[RepoConfig], str | None],
    previous: Sequence[RepoConfig],
    accepts: Callable[[RepoConfig], bool],
) -> RepoConfig | None:
    """The one project ``repo`` is onboarded for, or None.

    The first candidate that can read the repository decides for all of them.
    """
    failed = False
    for project_id in candidates:
        cfg = RepoConfig(provider="github", repo=repo, project_id=project_id)
        try:
            text = read_file(cfg)
            found = None if text is None else _onboard(cfg, text, candidates, accepts)
        except RepoNotReadableError as exc:
            _warn_once(cfg, "could not be checked", str(exc))
        except FactoryYmlError as exc:
            _warn_once(cfg, "not onboarded", str(exc))
            return None
        except Exception as exc:  # noqa: BLE001 — one bad repo never stops the pass
            # Type name only: a provider error can quote a URL or a header.
            _warn_once(cfg, "could not be checked", type(exc).__name__)
            failed = True
        else:
            _discovery_warned.pop(project_id, None)
            return found
    if not failed:
        return None
    return next(
        (
            entry
            for entry in previous
            if entry.project_id in candidates
            and _declared_ref(entry).lower() == repo.lower()
        ),
        None,
    )


def discover_repo_configs(
    projects: Mapping[str, Any],
    read_file: Callable[[RepoConfig], str | None],
    previous: Sequence[RepoConfig] = (),
    accepts: Callable[[RepoConfig], bool] = lambda _cfg: True,
) -> list[RepoConfig]:
    """The repos onboarded by a valid ``.factory.yml``, one project each.

    No I/O of its own: ``read_file(cfg)`` returns the file's text, ``None`` when
    the repo has no such file, raises ``FactoryYmlError`` when what is there
    cannot be used, and raises anything else for a read that failed. An invalid
    file drops the repo; a failed read keeps its entry from ``previous``, so a
    transient error never drops a working repo. ``accepts(cfg)`` says whether
    the named project may take the repo.
    """
    # shortcut: up to two GETs per GitHub-bound project per pass, in sequence;
    # batch or cache by ETag when the fleet passes ~100 projects
    found = (
        _discover_one(repo, candidates, read_file, previous, accepts)
        for repo, candidates in _candidates(projects).items()
    )
    return [cfg for cfg in found if cfg is not None]


def _accepts(cfg: RepoConfig) -> bool:
    """Whether ``/api/tasks/from-issue`` would take ``cfg``'s repo for its project."""
    from fastapi import HTTPException  # noqa: PLC0415

    from server.routes.from_issue import (  # noqa: PLC0415 - cycle
        _check_declared_repo,
        _resolve_project_path,
    )

    path = _resolve_project_path(cfg.project_id)
    if path is None:
        return False
    try:
        _check_declared_repo(cfg.project_id, path, _declared_ref(cfg))
    except HTTPException:
        return False
    return True


def _repo_key(cfg: RepoConfig) -> tuple[str, str]:
    """``(provider, path)``: equal for ``o/r``, ``github:O/R`` and a github.com URL."""
    provider, _, path = repo_form(_declared_ref(cfg))
    return provider, path


def merge_repo_configs(
    discovered: Sequence[RepoConfig],
    env_repos: Sequence[RepoConfig],
    spelling: Callable[[str], str | None] = lambda _repo: None,
) -> list[RepoConfig]:
    """Discovered repos, then the env repos discovery did not find.

    ``processed_store`` keys claims by the exact repo string, so a discovered
    repo keeps the spelling its claims already carry: the env entry's when it
    is in both, else ``spelling(repo)`` (its latest claim), else its own.
    """
    env_entries = [(_repo_key(cfg), cfg) for cfg in env_repos]
    env_by_key = dict(env_entries)
    out: list[RepoConfig] = []
    found: set[tuple[str, str]] = set()
    for cfg in discovered:
        key = _repo_key(cfg)
        found.add(key)
        env = env_by_key.get(key)
        repo = env.repo if env is not None else (spelling(cfg.repo) or cfg.repo)
        out.append(dataclasses.replace(cfg, repo=repo))
    out.extend(cfg for key, cfg in env_entries if key not in found)
    return out


def _is_not_found(exc: BaseException) -> bool:
    """A 404 from httpx (``exc.response``) or from the gh CLI (its stderr text)."""
    status = getattr(getattr(exc, "response", None), "status_code", None)
    return status == _HTTP_NOT_FOUND or "HTTP 404" in str(exc)


def _api_getter(provider: Any) -> Callable[[str], Awaitable[Any]]:
    """An ``async get(endpoint)`` for ``provider`` that returns decoded JSON."""
    if hasattr(provider, "api_get"):
        getter: Callable[[str], Awaitable[Any]] = provider.api_get
        return getter
    if hasattr(provider, "_client"):

        async def get(endpoint: str) -> Any:
            # shortcut: reaches into HttpGitHubProvider._client because the vendored
            # provider has no api_get; switch to it when the Factory hub adds one.
            async with provider._client() as client:
                resp = await client.get(endpoint)
                resp.raise_for_status()
                return resp.json()

        return get
    raise NotImplementedError(type(provider).__name__)


def _read_factory_yml(cfg: RepoConfig) -> str | None:
    """The text of ``cfg``'s ``.factory.yml`` on its default branch, or None.

    Two GETs: the root listing, then the blob by the listing's sha. A contents
    read of the path would follow a symlink, and would be a logged 404 on every
    pass for every repo without the file.
    """

    async def _go() -> str | None:
        _reading_file.set(True)  # asyncio.run gives this its own context
        provider = _provider_for(cfg)
        get = _api_getter(provider)
        base = f"/repos/{provider.repo}"
        try:
            # No ref: GitHub lists the default branch. Never add one.
            listing = await get(f"{base}/contents")
        except Exception as exc:
            if _is_not_found(exc):
                raise RepoNotReadableError(
                    "repository not found or not readable"
                ) from None
            raise
        entries = listing if isinstance(listing, list) else []
        entry = next(
            (
                e
                for e in entries
                if isinstance(e, dict) and e.get("name") == FACTORY_YML
            ),
            None,
        )
        if entry is None:
            return None
        sha, size = entry.get("sha"), entry.get("size")
        if (
            entry.get("type") != "file"  # the listing reports a symlink as "symlink"
            or type(size) is not int
            or size > factory_yml.MAX_BYTES
            or not isinstance(sha, str)
            or not re.fullmatch(r"[0-9a-f]{40,64}", sha)
        ):
            raise FactoryYmlError(_NOT_REGULAR)
        try:
            blob = await get(f"{base}/git/blobs/{sha}")
        except Exception as exc:
            if _is_not_found(exc):  # a submodule entry has no blob
                raise FactoryYmlError(_NOT_REGULAR) from None
            raise
        if not isinstance(blob, dict) or blob.get("encoding") != "base64":
            raise FactoryYmlError("unexpected blob encoding")
        try:
            return base64.b64decode(blob.get("content") or "").decode("utf-8")
        except ValueError:  # binascii.Error and UnicodeDecodeError
            raise FactoryYmlError("not UTF-8 text") from None

    return _run_async(_go())


_DISCOVERY_TTL_S = 300.0
_refresh_requested = threading.Event()


def request_refresh() -> None:
    """Ask the poller to re-discover repos on its next tick (thread-safe)."""
    _refresh_requested.set()


def resolve_repo_configs(env_repos: Sequence[RepoConfig]) -> list[RepoConfig]:
    """One discovery pass: registry projects, their files, merged with the env.

    Blocking (registry DB, provider calls, the processed store): run it in a
    worker thread, never on the event loop. Raises ``RuntimeError`` when a pass
    is already running, and lets a store error through, so the caller keeps the
    list it has instead of polling a repo under a new spelling.
    """
    from server import project_registry  # noqa: PLC0415

    if not _discovery_lock.acquire(blocking=False):
        raise RuntimeError("intake discovery is already running")
    try:
        found = discover_repo_configs(
            project_registry.load_projects(), _read_factory_yml, _last_found, _accepts
        )
        merged = merge_repo_configs(found, env_repos, processed_store.repo_spelling)
        _last_found[:] = found
        return merged
    finally:
        _discovery_lock.release()


def _fetch_issues(cfg: RepoConfig) -> list[IntakeIssue]:
    """Fetch open factory:* issues via the provider.

    Includes ``factory:queued`` issues (the guard-2 marker) so the self-heal can
    see an orphaned dispatch (#941); the pure poller still skips a queued issue
    for *routing* unless it is build-less past the grace. ponytail: this stats
    the control plane once per queued issue per tick — cheap at fleet volume; add
    a fetch-side "queued but recent" filter only if a repo ever has thousands.
    """
    from runners.github.providers.protocol import IssueFilters

    from .auto_fix_service import open_issue_limit  # noqa: PLC0415 - cycle

    async def _go() -> list[IntakeIssue]:
        provider = _provider_for(cfg)
        # The provider OR-matches labels; we post-filter to factory:* (queued
        # issues are kept so the self-heal can re-open a build-less one).
        # Past the newest 100, or an old waiting issue drops out of view (#2541).
        limit = open_issue_limit(_declared_ref(cfg).partition(":")[0])
        raw = await provider.fetch_issues(IssueFilters(state="open", limit=limit))
        out: list[IntakeIssue] = []
        for iss in raw:
            labels = list(getattr(iss, "labels", []) or [])
            if not any(label.lower().startswith("factory:") for label in labels):
                continue
            out.append(
                IntakeIssue(
                    number=as_issue_int(iss.number),
                    labels=labels,
                    title=getattr(iss, "title", "") or "",
                    body=getattr(iss, "body", "") or "",
                    url=getattr(iss, "url", "") or "",
                )
            )
        return out

    return _run_async(_go())


# Colors for the factory:* labels the intake system owns and applies. Used only
# when a label is missing and has to be created on demand (#861).
_FACTORY_LABEL_COLORS = {"factory:queued": "0e8a16", "factory:failed": "b60205"}


def _apply_label(cfg: RepoConfig, number: int, label: str) -> None:
    async def _go():
        provider = _provider_for(cfg)
        try:
            await provider.apply_labels(number, [label])
        except Exception:  # noqa: BLE001
            # #861: gh fails the whole apply if the label doesn't exist in the
            # repo yet, so an intake target that was never seeded with
            # ``factory:queued`` left every routed issue stuck at ``factory:low``
            # (and #870 harder to spot). The intake system OWNS its own
            # ``factory:*`` labels on repos it was explicitly pointed at, so
            # create the missing one (idempotent --force) and retry once. If the
            # create ALSO fails (e.g. no label permission) the caller's ``_safe``
            # wrapper degrades it to a best-effort no-op — routing already
            # succeeded and must not be undone by cosmetic bookkeeping.
            from runners.github.providers.protocol import LabelData  # noqa: PLC0415

            await provider.create_label(
                LabelData(name=label, color=_FACTORY_LABEL_COLORS.get(label, "ededed"))
            )
            await provider.apply_labels(number, [label])

    _run_async(_go())


def _comment(cfg: RepoConfig, number: int, body: str) -> None:
    async def _go():
        provider = _provider_for(cfg)
        await provider.add_comment(number, body)

    _run_async(_go())


def _api_token() -> str | None:
    """Bearer for the AIFactory API that ``_post_json`` calls.

    #847: this used to fall back to ``GH_TOKEN`` — but ``_post_json`` calls our
    OWN API (``/api/tasks/from-issue``), and a GitHub PAT is never a valid
    credential for it, so that branch could only ever produce a 401 (exactly the
    one #844 hit). Fall back to the API's own token instead.
    """
    return os.environ.get("AIFACTORY_TOKEN") or os.environ.get("APP_API_TOKEN")


def _pfactory_token() -> str | None:
    """Bearer for PFactory's API (hard-tier ingest, #874).

    A *sibling's* API, so ``AIFACTORY_TOKEN`` (our own) is not a valid credential
    for it — same reasoning as #847. Mirrors the established sibling convention
    (``tfactory_client.tfactory_config``): a dedicated token, else the shared
    ``APP_API_TOKEN`` every factory pod carries.
    """
    return os.environ.get("PFACTORY_TOKEN") or os.environ.get("APP_API_TOKEN")


def _http_detail(exc: object, limit: int = 300) -> str:
    """The readable reason out of an HTTPError body, as ``": <detail>"`` or "".

    FastAPI reports it as ``{"detail": ...}``; anything else falls back to the
    raw body. Best-effort — a body that cannot be read must never mask the
    status code it is decorating.
    """
    try:
        raw = exc.read().decode("utf-8", "replace").strip()  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001 — the status code is the load-bearing part
        return ""
    if not raw:
        return ""
    try:
        detail = json.loads(raw).get("detail", raw)
    except (ValueError, AttributeError):
        detail = raw
    text = str(detail).strip().replace("\n", " ")
    return f": {text[:limit]}" if text else ""


def _post_json(
    url: str, payload: dict, timeout: float = 10.0, token: str | None = None
) -> None:
    """POST JSON; raise TerminalIntakeError on 4xx, generic on transport/5xx."""
    import urllib.error
    import urllib.request

    token = token or _api_token()
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
            resp.read()
    except urllib.error.HTTPError as exc:
        # 4xx is a bad request (won't fix on retry) -> terminal; 5xx -> transient.
        if 400 <= exc.code < 500:
            # Carry the server's reason, not just the status. A terminal error
            # becomes the issue comment, and "HTTP 400" alone tells the human who
            # filed the issue nothing they can act on — the detail (e.g. "no
            # acceptance criteria found") is the whole point of refusing loudly.
            raise TerminalIntakeError(
                f"{url} -> HTTP {exc.code}{_http_detail(exc)}"
            ) from exc
        raise RuntimeError(f"{url} -> HTTP {exc.code}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"{url} unreachable: {exc}") from exc


def _route_low_medium(cfg: RepoConfig, issue: IntakeIssue, tier: Tier) -> None:
    base = (os.environ.get("AIFACTORY_URL") or "").rstrip("/")
    if not base:
        raise TerminalIntakeError("AIFACTORY_URL unset; cannot route low/medium")
    _post_json(
        f"{base}/api/tasks/from-issue",
        {
            "project_id": cfg.project_id,
            "provider": cfg.provider,
            "repo": cfg.repo,
            "issue_number": issue.number,
            "labels": issue.labels,
            "change_mode": cfg.change_mode,
            # Integration branch for repos that do not merge via their default
            # branch (the fleet repos integrate via dev): the worktree is cut
            # from it AND the eventual auto-PR targets it.
            "base_branch": cfg.base_branch,
        },
    )


def _route_hard(cfg: RepoConfig, issue: IntakeIssue, tier: Tier) -> None:
    """Route a hard-tier issue into full PFactory planning (RFC-0011, #874).

    PFactory's ``POST /api/plan/sessions/from-issue`` accepts this exact payload
    and turns it into a plan session keyed on ``issue_number`` (the RFC-0001
    correlation key), so the resulting plan -> code -> verify chain threads back
    to the issue a human filed.

    ``PFACTORY_INGEST_URL`` remains the gate (#843). Unset, this still refuses
    LOUDLY with a maintainer-actionable message (which becomes the issue comment
    via the terminal path) rather than silently dropping the issue — an
    unconfigured deployment must degrade honestly, not quietly.
    """
    from server.routes.from_issue import (  # noqa: PLC0415 - cycle
        _find_existing_spec,
        _resolve_project_path,
        _start_was_lost,
    )

    # Planning is paid too: Auto-Fix or an earlier build may have the issue (#2541).
    path = _resolve_project_path(cfg.project_id)
    if path is not None:
        spec_id = _find_existing_spec(path, issue.number, _declared_ref(cfg))
        if spec_id is not None and not _start_was_lost(path, spec_id):
            logger.info(
                "intake: %s#%s has spec %s, not sent to PFactory",
                sanitize_log(cfg.repo),
                issue.number,
                sanitize_log(spec_id),
            )
            return
    url = (os.environ.get("PFACTORY_INGEST_URL") or "").rstrip("/")
    if not url:
        raise TerminalIntakeError(
            "this issue is tagged for the hard (full-planning) tier, but "
            "PFACTORY_INGEST_URL is not configured for this deployment, so it "
            "cannot be routed to PFactory automatically — a maintainer should "
            "run PFactory planning for it manually. Low/medium-tier issues are "
            "built automatically."
        )
    _post_json(
        url,
        {
            "project_id": cfg.project_id,
            "base_branch": cfg.base_branch,
            "repo": cfg.repo,
            "provider": cfg.provider,
            "issue_number": issue.number,
            "title": issue.title,
            "body": issue.body,
            "labels": issue.labels,
            "autonomy_tier": tier.value,
            "change_mode": cfg.change_mode,
        },
        token=_pfactory_token(),
    )


def _build_exists(cfg: RepoConfig, issue_number: int) -> bool:
    """Whether a build already exists for this issue on the control plane (#941).

    The reliable, conservative signal is the spec dir ``/api/tasks/from-issue``
    writes synchronously (stamped with ``provenance.issue_number``) before it
    dispatches — so its absence, or no record of a start on it (#2496), means no
    build was created. Reuses the exact
    idempotency lookup from-issue itself uses (#878). An unresolvable project is
    treated as "exists" so a lookup failure never triggers a re-dispatch.
    """
    from server.routes.from_issue import (
        _check_declared_repo,
        _find_existing_spec,
        _resolve_project_path,
        _start_was_lost,
    )

    project_path = _resolve_project_path(cfg.project_id)
    if project_path is None:
        return True
    try:
        spec_id = _find_existing_spec(
            project_path,
            issue_number,
            # The same spelling from-issue stores, or another repo's #N answers.
            _check_declared_repo(cfg.project_id, project_path, _declared_ref(cfg)),
        )
        if spec_id is None:
            # A renamed repo's spec keeps the old name: any #N of intake's own
            # counts then. Auto-Fix's and imports would be another repo's (#2541).
            spec_id = _find_existing_spec(project_path, issue_number, intake_only=True)
        # #2496: a spec whose build never started is not a build.
        return spec_id is not None and not _start_was_lost(project_path, spec_id)
    except Exception:  # noqa: BLE001 - unknown is "exists": never re-dispatch on a guess
        logger.warning(
            "intake: cannot tell whether %s#%s has a build",
            sanitize_log(cfg.repo),
            issue_number,
            exc_info=True,
        )
        return True


def _requeue(cfg: RepoConfig, issue_number: int) -> None:
    """Re-open an orphaned queued issue: drop the guard + release the claim.

    Removing ``factory:queued`` re-exposes the issue to the next poll, and
    deleting the (confirmed) processed row lets that poll claim + route it fresh.
    """

    async def _go():
        provider = _provider_for(cfg)
        await provider.remove_labels(issue_number, ["factory:queued"])

    _run_async(_go())
    processed_store.unmark_processed(cfg.repo, issue_number)


def _round_lock(cfg: RepoConfig) -> AbstractContextManager[object]:
    """Auto-Fix's round lock for this repo's project."""
    from server.routes.from_issue import _resolve_project_path  # noqa: PLC0415 - cycle

    from .auto_fix_service import round_lock  # noqa: PLC0415 - cycle

    path = _resolve_project_path(cfg.project_id)
    if path is None:
        raise ProjectMissingError(f"project {cfg.project_id} does not exist")
    return round_lock(path)


def build_deps() -> PollerDeps:
    """Assemble PollerDeps wired to the real provider + HTTP collaborators."""
    return PollerDeps(
        fetch_issues=_fetch_issues,
        apply_label=_apply_label,
        comment=_comment,
        route_low_medium=_route_low_medium,
        route_hard=_route_hard,
        mark_processed=processed_store.mark_processed,
        unmark_processed=processed_store.unmark_processed,
        confirm_processed=processed_store.confirm_processed,
        build_exists=_build_exists,
        claimed_at=processed_store.claimed_at,
        requeue=_requeue,
        requeue_after_s=requeue_after_s(),
        max_starts=get_settings().AUTO_FIX_MAX_STARTS_PER_ROUND,
        round_lock=_round_lock,
    )


def _advance_discovery(
    discovery: asyncio.Task[list[RepoConfig]] | None,
    started: float | None,
    repos: Sequence[RepoConfig],
    env_repos: Sequence[RepoConfig],
) -> tuple[asyncio.Task[list[RepoConfig]] | None, float | None, Sequence[RepoConfig]]:
    """Collect a finished discovery pass and start the next one when due."""
    if discovery is not None and discovery.done():
        try:
            found = discovery.result()
        except Exception:  # noqa: BLE001 — discovery must never kill the poller
            logger.warning(
                "intake discovery failed; keeping %d repos", len(repos), exc_info=True
            )
        else:
            if found != repos:
                if len(found) != len(repos):
                    logger.info("intake discovery: %d repos", len(found))
                repos = found
                _watch_state.follow(repos)
        discovery = None
    if discovery is None and (
        started is None
        or _refresh_requested.is_set()
        or time.monotonic() - started >= _DISCOVERY_TTL_S
    ):
        _refresh_requested.clear()  # at start: a request during a pass re-runs
        started = time.monotonic()
        # One pass at a time, off the loop; polling does not wait for it.
        discovery = asyncio.create_task(
            asyncio.to_thread(resolve_repo_configs, env_repos)
        )
    return discovery, started, repos


async def poller_loop(
    *, interval=None, stop=None, deps=None, repos=None, poll_timeout=None
) -> None:
    """Background loop: one poll pass every ``interval`` seconds until stopped.

    Mirrors outbox.relay_loop: blocking provider/HTTP work runs in a worker
    thread; ``stop`` (asyncio.Event) ends the loop at the next tick; a tick error
    never kills the loop.
    """
    stop = stop or asyncio.Event()
    deps = deps or build_deps()
    discover = repos is None
    env_repos = load_repo_configs() if discover else []
    repos = env_repos if discover else repos
    _watch_state.reset(repos)
    discovery: asyncio.Task[list[RepoConfig]] | None = None
    discovery_started: float | None = None
    poll_interval = interval if interval is not None else interval_s()
    # #868: a single poll must not be able to wedge the loop forever. poll_once
    # runs blocking provider/HTTP work (``_fetch_issues`` has no hard timeout of
    # its own), so bound each tick — a hung fetch is abandoned (its worker thread
    # is left to finish/die on its own) and the loop keeps ticking rather than
    # going permanently silent. Generous, so a merely-slow poll never trips it.
    # Injectable for tests.
    poll_timeout = (
        poll_timeout if poll_timeout is not None else max(poll_interval * 4, 120.0)
    )
    # #868: emit an idle heartbeat every ~5 min so "started but never polls" is
    # visible — otherwise a healthy poller that only ever sees already-queued
    # issues logs nothing (routed/failed both 0) and is indistinguishable from a
    # dead one, which is exactly how this looked.
    heartbeat_every = max(1, round(300 / poll_interval))
    logger.info(
        "intake poller started (interval=%.0fs, repos=%d)", poll_interval, len(repos)
    )
    tick = 0
    try:
        while not stop.is_set():
            if discover:
                discovery, discovery_started, repos = _advance_discovery(
                    discovery, discovery_started, repos, env_repos
                )
            tick += 1
            # One dict per pass: an abandoned pass keeps writing to one nobody reads.
            project_found: dict[int, bool] = {}
            try:
                counts = await asyncio.wait_for(
                    asyncio.to_thread(
                        poll_once, repos, deps, project_found=project_found
                    ),
                    timeout=poll_timeout,
                )
                _watch_state.update(project_found)
                if (
                    counts.get("routed")
                    or counts.get("failed")
                    or counts.get("requeued")
                ):
                    logger.info("intake poll: %s", counts)
                elif tick % heartbeat_every == 0:
                    logger.info("intake poll heartbeat (idle): %s", counts)
            except TimeoutError:
                logger.warning(
                    "intake poll exceeded %.0fs and was abandoned this tick — a "
                    "provider/network call likely hung; continuing to the next tick",
                    poll_timeout,
                )
            except Exception:  # noqa: BLE001 — never let the poller die
                logger.exception("intake poll tick failed (best-effort)")
            # ponytail: timeout is the normal loop tick, not an error -- it just
            # means the stop event hasn't fired yet
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=poll_interval)
    finally:
        if discovery is not None:
            discovery.cancel()
    logger.info("intake poller stopped")
