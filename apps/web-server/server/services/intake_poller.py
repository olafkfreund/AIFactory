"""Lifespan wrapper for the RFC-0011 intake poller (#636).

Wires the pure loop logic in ``intake.poller`` to real collaborators (the
GitProvider abstraction for fetch/label/comment, HTTP for routing) and runs it
as a background asyncio task, modeled on ``services/outbox.py::relay_loop`` +
the web-server lifespan.

Env-gated and **off by default**:
  AIFACTORY_INTAKE_POLLER   "true" to enable (default off).
  AIFACTORY_INTAKE_REPOS    DEPRECATED. JSON list of
      {"provider","repo","project_id"[,"change_mode"][,"base_branch"]}.
      Onboard a GitHub repo with a ``.factory.yml`` on its default branch
      instead (#2174); discovery runs every 5 minutes and on a webhook.
  AIFACTORY_INTAKE_WEBHOOK_SECRET  HMAC secret for POST /api/intake/webhook/github
      (404 when unset); it only asks for an early re-discovery.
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
from pathlib import Path
from typing import Any

# Backend seams (intake.poller, providers) — mirror execution.py's path shim.
_BACKEND_DIR = Path(__file__).resolve().parents[3] / "backend"
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from intake import factory_yml, processed_store  # noqa: E402
from intake.factory_yml import FactoryYmlError  # noqa: E402
from intake.poller import (  # noqa: E402
    IntakeIssue,
    PollerDeps,
    RepoConfig,
    TerminalIntakeError,
    poll_once,
)
from pfactory.tiers import Tier  # noqa: E402
from repo_ref import parse_repo_ref, qualify_repo  # noqa: E402
from runners.github.providers.protocol import as_issue_int  # noqa: E402

logger = logging.getLogger(__name__)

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
]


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
    return _get_project_provider(cfg.project_id, repo_ref=_declared_ref(cfg))


def _declared_ref(cfg: RepoConfig) -> str:
    """``cfg``'s repo reference, qualified from ``cfg.provider`` if it is not."""
    provider, project = parse_repo_ref(cfg.repo) or ("github", "")
    if provider == "github" and ":" not in (cfg.repo or ""):
        provider = (cfg.provider or "github").strip().lower()
    return qualify_repo(provider, project)


def _run_async(coro: Any) -> Any:
    """Run a coroutine to completion from the (sync) poller thread."""
    import asyncio

    return asyncio.run(coro)


# --------------------------------------------------------------------------
# Repo discovery by .factory.yml (#2174)
# --------------------------------------------------------------------------

FACTORY_YML = ".factory.yml"
_NOT_REGULAR = "must be a regular file of at most 64 KiB"
_HTTP_NOT_FOUND = 404

# project_id -> the last "not onboarded" message warned about, so an invalid
# file costs one log line, not one per pass. Written only by the single
# discovery pass that ``_discovery_lock`` admits.
_discovery_warned: dict[str, str] = {}
# One discovery pass per process, even when a lifespan restart leaves an old
# worker thread behind (a cancelled ``to_thread`` task keeps running).
_discovery_lock = threading.Lock()


def discover_repo_configs(
    projects: Any, read_file: Any, previous: Any = ()
) -> list[RepoConfig]:
    """The registry projects onboarded by a valid ``.factory.yml``.

    No I/O of its own: ``read_file(cfg)`` returns the file's text, ``None`` when
    the repo has no such file, raises ``FactoryYmlError`` when what is there
    cannot be used, and raises anything else for a read that failed. An invalid
    file drops the repo; a failed read keeps its entry from ``previous``, so a
    transient error never drops a working repo. One bad repo never stops the pass.
    """
    from factory_common.logsafe import sanitize_log  # noqa: PLC0415

    out: list[RepoConfig] = []
    seen: dict[str, str] = {}
    # shortcut: up to two GETs per GitHub-bound project per pass, in sequence;
    # batch or cache by ETag when the fleet passes ~100 projects
    for project_id, project in sorted(projects.items()):
        identity = project.get("repo_identity") if isinstance(project, dict) else None
        if not isinstance(identity, str) or not identity.startswith("github.com/"):
            continue
        repo = identity.removeprefix("github.com/")
        if not repo:
            continue
        if repo in seen:
            logger.warning(
                "intake discovery: %s is bound to projects %s and %s; using %s",
                sanitize_log(repo),
                sanitize_log(seen[repo]),
                sanitize_log(project_id),
                sanitize_log(seen[repo]),
            )
            continue
        seen[repo] = project_id
        cfg = RepoConfig(provider="github", repo=repo, project_id=project_id)
        try:
            text = read_file(cfg)
            if text is not None:
                parsed = factory_yml.parse(text)
                out.append(
                    dataclasses.replace(
                        cfg,
                        change_mode=parsed.change_mode,
                        base_branch=parsed.base_branch,
                    )
                )
            _discovery_warned.pop(project_id, None)
        except FactoryYmlError as exc:
            message = str(exc)
            if _discovery_warned.get(project_id) != message:
                _discovery_warned[project_id] = message
                logger.warning(
                    "intake discovery: %s (%s) not onboarded: %s",
                    sanitize_log(project_id),
                    sanitize_log(repo),
                    sanitize_log(message),
                )
        except Exception as exc:  # noqa: BLE001 — one bad repo never stops the pass
            # Type name only: a provider error can quote a URL or a header.
            logger.warning(
                "intake discovery: could not read %s for %s (%s); keeping previous state",
                FACTORY_YML,
                sanitize_log(repo),
                type(exc).__name__,
            )
            key = _declared_ref(cfg).lower()
            kept = next(
                (
                    entry
                    for entry in previous
                    if entry.project_id == project_id
                    and _declared_ref(entry).lower() == key
                ),
                None,
            )
            if kept is not None:
                out.append(kept)
    return out


def _no_spelling(_repo: Any) -> None:
    return None


def merge_repo_configs(
    discovered: Any, env_repos: Any, spelling: Any = _no_spelling
) -> list[RepoConfig]:
    """Discovered repos, then the env repos discovery did not find.

    ``processed_store`` keys claims by the exact repo string, so a discovered
    repo keeps the spelling its claims already carry: the env entry's when it
    is in both, else ``spelling(repo)`` (its latest claim), else its own.
    """
    env_by_key = {_declared_ref(cfg).lower(): cfg for cfg in env_repos}
    out: list[RepoConfig] = []
    found: set[str] = set()
    for cfg in discovered:
        key = _declared_ref(cfg).lower()
        found.add(key)
        env = env_by_key.get(key)
        repo = env.repo if env is not None else (spelling(cfg.repo) or cfg.repo)
        out.append(dataclasses.replace(cfg, repo=repo))
    out.extend(cfg for key, cfg in env_by_key.items() if key not in found)
    return out


def _is_not_found(exc: BaseException) -> bool:
    """A 404 from httpx (``exc.response``) or from the gh CLI (its stderr text)."""
    status = getattr(getattr(exc, "response", None), "status_code", None)
    return status == _HTTP_NOT_FOUND or "HTTP 404" in str(exc)


def _api_getter(provider: Any) -> Any:
    """An ``async get(endpoint)`` for ``provider`` that returns decoded JSON."""
    if hasattr(provider, "api_get"):
        return provider.api_get
    if hasattr(provider, "_client"):

        async def get(endpoint: str) -> Any:
            # shortcut: reaches into HttpGitHubProvider._client because the vendored
            # provider has no api_get; switch to it when the Factory hub adds one.
            async with provider._client() as client:  # noqa: SLF001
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
        provider = _provider_for(cfg)
        get = _api_getter(provider)
        base = f"/repos/{provider.repo}"
        try:
            # No ref: GitHub lists the default branch. Never add one (spec D2).
            listing = await get(f"{base}/contents")
        except Exception as exc:
            if _is_not_found(exc):
                raise FactoryYmlError("repository not found or not readable") from None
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


def resolve_repo_configs(env_repos: Any, previous: Any = ()) -> list[RepoConfig]:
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
        projects = project_registry.load_projects()
        found = discover_repo_configs(projects, _read_factory_yml, previous)
        return merge_repo_configs(found, env_repos, processed_store.repo_spelling)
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

    async def _go() -> list[IntakeIssue]:
        provider = _provider_for(cfg)
        # The provider OR-matches labels; we post-filter to factory:* (queued
        # issues are kept so the self-heal can re-open a build-less one).
        raw = await provider.fetch_issues(IssueFilters(state="open"))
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
    dispatches — so its ABSENCE means no build was created. Reuses the exact
    idempotency lookup from-issue itself uses (#878). An unresolvable project is
    treated as "exists" so a lookup failure never triggers a re-dispatch.
    """
    from ..routes.from_issue import _find_existing_spec, _resolve_project_path

    project_path = _resolve_project_path(cfg.project_id)
    if project_path is None:
        return True
    return _find_existing_spec(project_path, issue_number) is not None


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
    )


def _advance_discovery(
    discovery: Any, started: Any, repos: Any, env_repos: Any
) -> tuple[Any, Any, Any]:
    """Collect a finished discovery pass and start the next one when due."""
    if discovery is not None and discovery.done():
        try:
            found = discovery.result()
        except Exception:  # noqa: BLE001 — discovery must never kill the poller
            logger.warning(
                "intake discovery failed; keeping %d repos", len(repos), exc_info=True
            )
        else:
            if len(found) != len(repos):
                logger.info("intake discovery: %d repos", len(found))
            repos = found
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
            asyncio.to_thread(resolve_repo_configs, env_repos, tuple(repos))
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
    import asyncio

    stop = stop or asyncio.Event()
    deps = deps or build_deps()
    discover = repos is None
    env_repos = load_repo_configs() if discover else []
    if env_repos:
        logger.warning(
            "AIFACTORY_INTAKE_REPOS is deprecated and will be removed in the next "
            "release; onboard repos with a .factory.yml on their default branch"
        )
    repos = list(env_repos) if discover else repos
    discovery: asyncio.Task[Any] | None = None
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
            try:
                counts = await asyncio.wait_for(
                    asyncio.to_thread(poll_once, repos, deps), timeout=poll_timeout
                )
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
            except Exception:
                logger.exception("intake poll tick failed (best-effort)")
            # ponytail: timeout is the normal loop tick, not an error -- it just
            # means the stop event hasn't fired yet
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=poll_interval)
    finally:
        if discovery is not None:
            discovery.cancel()
    logger.info("intake poller stopped")
