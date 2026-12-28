"""
Project management routes.

Handles CRUD operations for projects (git repositories that Magestic AI manages).
"""

import asyncio
import contextlib
import json
import logging
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from server.error_ref import InputRejectedError, client_error

# The registry helpers now live one layer down (#1317). Imported here rather
# than left defined here so this module keeps its own `load_projects(...)`
# call sites unchanged -- and so `patch("server.routes.projects.load_projects")`
# still works for tests that drive THIS module's handlers.
from server.project_registry import (
    aload_projects,
    asave_projects,
    load_projects,
    overlaps_other_org,
    save_projects,
)
from server.project_store import (
    ProjectScope,
    ProjectScopeChangedError,
    RepoClaimConflictError,
    RepoRuleError,
    SlugConflictError,
    aadd_repository,
    aarchive_project,
    alist_repositories,
    aremove_repository,
    arepo_claimed,
    aset_primary_repository,
    aupdate_repository,
)
from server.pty.access import project_id_for_path
from server.repo_ref import parse_repo_ref
from server.routes.project_authz import visible_project_roles
from server.services import (
    github_app,
    project_settings_store,
    project_workspace_service,
)
from server.services.audit_service import (
    ACTION_PROJECT_REPO_ADD,
    ACTION_PROJECT_REPO_PRIMARY,
    ACTION_PROJECT_REPO_REMOVE,
    ACTION_PROJECT_REPO_UPDATE,
    ACTION_TASK_CREATE,
    audit_task_action,
    log_audit_event,
)
from server.services.http_verdict import honest_status
from server.services.originator import principal_attribution
from server.specpath import (
    browse_roots,
    contained_path,
    safe_spec_component,
    within_roots,
)
from server.utils.subprocess_env import child_env

from ..database.engine import DEFAULT_ORG_ID, get_db

# --------------------------------------------------------------------------
# Type Definitions for Validation
# --------------------------------------------------------------------------

# BUG-1.2-003: Memory backend must be one of these values
MemoryBackendType = Literal["graphiti", "file"]

# #320: "regulated" makes the outbound PII scrub mandatory.
DataClassification = Literal["public", "internal", "confidential", "regulated"]


from ..tenancy import (
    multi_tenant_enabled,
    project_in_tenant,
    resolve_tenant,
    spec_tenant,
    stamp_spec_tenant,
)
from . import changelog, context, files, git, github
from .project_authz import (
    ProjectAccess,
    accessible_project_ids,
    authorize_project_for_user,
    guarded_by,
    is_deployment_admin,
    require_admin_for_host_path,
    require_deployment_admin,
    require_project_access,
    require_project_role,
    resolve_owner_org_id,
)

logger = logging.getLogger(__name__)

router = APIRouter()
_DB_DEP = Depends(get_db)


@router.get("/default-location")
def get_default_project_location() -> dict[str, str | None]:
    try:
        return {
            "path": str(
                contained_path(
                    project_workspace_service.workspace_root(),
                    browse_roots(),
                    "browsable directories",
                )
            )
        }
    except (OSError, ValueError, RuntimeError):
        return {"path": None}


# Registered before the ``/{projectId}/...`` sub-routers so a project whose slug
# equals one of their path segments (``github``, ``files``) cannot be shadowed.
@router.get("/by-slug/{slug}")
@guarded_by(visible_project_roles, authorize_project_for_user)
async def get_project_by_slug(
    slug: str,
    request: Request,
    org_id: str | None = None,
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> dict[str, Any]:
    """Resolve a slug among the projects the caller can see, then authorize it."""
    items = await _visible_projects(request, db)
    hits = [(pid, p) for pid, p in items if p.get("slug") == slug]
    if org_id:
        hits = [(pid, p) for pid, p in hits if p.get("org_id") == org_id]
    if not hits:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Project not found"
        )
    if len(hits) > 1:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Slug exists in several organizations; pass org_id",
        )
    pid, data = hits[0]
    user = getattr(request.state, "user", None)
    await authorize_project_for_user(user, pid, db, "viewer")
    body = project_to_response(pid, data)
    # a new endpoint: never hand stored credentials to a viewer
    body["settings"] = {
        k: v
        for k, v in body["settings"].items()
        if k not in ("gitToken", "githubToken")
    }
    return body


# Include project-specific sub-routers
# These will be available under /api/projects/{projectId}/...
router.include_router(
    github.project_router, prefix="/{projectId}/github", tags=["GitHub"]
)
router.include_router(
    changelog.router, prefix="/{projectId}/changelog", tags=["Changelog"]
)
router.include_router(
    changelog.insights_router, prefix="/{projectId}/insights", tags=["Insights"]
)
router.include_router(
    files.insights_router, prefix="/{projectId}/files/insights", tags=["Files Insights"]
)
router.include_router(context.project_router, prefix="/{projectId}", tags=["Context"])
router.include_router(git.project_router, prefix="", tags=["Git"])
router.include_router(
    git.releases_router, prefix="/{projectId}/releases", tags=["Releases"]
)


# --------------------------------------------------------------------------
# Models
# --------------------------------------------------------------------------


class ProjectBase(BaseModel):
    """Base project model."""

    path: str = Field(..., description="Absolute path to the project directory")
    name: str | None = Field(None, description="Display name for the project")


class ProjectCreate(BaseModel):
    """Model for creating a new project.

    Two mutually exclusive shapes (#82 PR-A):

    1. **Local path** (laptop installs) — set ``path``. Existing
       behaviour: the directory is registered as-is.
    2. **Git URL** (SaaS/K8s installs) — set ``gitUrl`` (alias of
       ``git_url``), optionally ``branch``. The portal clones the
       repository into ``PROJECT_WORKSPACE_ROOT`` (defaults to
       ``~/.aifactory/workspaces/``) and registers the clone's path.
       This is the path that unblocks shared-host deployment shapes
       where the user's repo isn't on the portal's filesystem.

    Exactly one of ``path`` or ``gitUrl`` must be provided.
    """

    model_config = ConfigDict(populate_by_name=True)

    path: str | None = Field(
        None, description="Absolute path to the project directory (local mode)"
    )
    name: str | None = Field(None, description="Display name for the project")
    gitUrl: str | None = Field(
        None,
        alias="git_url",
        description="Git URL to clone (HTTPS or SSH). Triggers the portal-managed clone path.",
    )
    slug: str | None = Field(
        None,
        description="URL slug (lowercase a-z0-9 and '-'); derived from the name when omitted",
    )
    branch: str | None = Field(
        None,
        description="Branch to checkout after clone. Defaults to the remote's HEAD.",
    )
    gitCredentialId: str | None = Field(
        None,
        alias="git_credential_id",
        description="Reference to a stored git credential. Reserved for PR-C; ignored in PR-A.",
    )

    @field_validator("path", mode="after")
    @classmethod
    def _normalize_path(cls, v: str | None) -> str | None:
        return v.strip() if isinstance(v, str) and v.strip() else None

    @field_validator("gitUrl", mode="after")
    @classmethod
    def _normalize_git_url(cls, v: str | None) -> str | None:
        if not isinstance(v, str) or not v.strip():
            return None
        v = v.strip()
        # Security (#323 C5): reject git transport / argument injection. Only
        # https / ssh / scp-like (git@host:path) are allowed; no `ext::`/`fd::`
        # transport helpers, no `::`, no leading '-' (arg injection on clone).
        lowered = v.lower()
        if (
            v.startswith("-")
            or "::" in v
            or lowered.startswith(("ext::", "fd::", "file://"))
        ):
            raise ValueError("Unsupported or unsafe git URL")
        is_https = lowered.startswith(("https://", "ssh://"))
        is_scp = bool(re.match(r"^[A-Za-z0-9._-]+@[A-Za-z0-9._-]+:", v))
        if not (is_https or is_scp):
            raise ValueError("git URL must be https://, ssh://, or git@host:path")
        return v

    @field_validator("branch", mode="after")
    @classmethod
    def _validate_branch(cls, v: str | None) -> str | None:
        if not isinstance(v, str) or not v.strip():
            return None
        v = v.strip()
        # Security (#323 C5): branch flows into `git clone --branch <v>`; reject
        # a leading '-' (arg injection) and anything outside git's ref charset.
        # `fullmatch`: the anchored `match` form also accepts a trailing
        # newline, and this value reaches a git argv.
        if v.startswith("-") or not re.fullmatch(r"[A-Za-z0-9._/-]+", v):
            raise ValueError("Invalid branch name")
        return v

    @model_validator(mode="after")
    def _require_exactly_one_source(self):
        if not self.path and not self.gitUrl:
            raise ValueError(
                "Either 'path' (local mode) or 'gitUrl' (clone mode) must be provided"
            )
        if self.path and self.gitUrl:
            raise ValueError(
                "'path' and 'gitUrl' are mutually exclusive — provide one or the other"
            )
        return self


class ProjectUpdate(BaseModel):
    """Body of ``PUT /projects/{id}``: any of path, name, slug (rename keeps the id)."""

    path: str | None = None
    name: str | None = None
    slug: str | None = None

    @model_validator(mode="after")
    def _require_a_change(self) -> "ProjectUpdate":
        if not (self.path or self.name or self.slug):
            raise ValueError("Provide at least one of 'path', 'name' or 'slug'")
        return self


class NotificationSettings(BaseModel):
    """Notification settings model - BUG-1.2-004: Now properly typed."""

    onTaskComplete: bool = Field(default=True)
    onTaskFailed: bool = Field(default=True)
    onReviewNeeded: bool = Field(default=True)
    sound: bool = Field(default=True)
    emailEnabled: bool = Field(default=False)


class ProjectSettings(BaseModel):
    """Project settings model matching frontend expectations."""

    model_config = ConfigDict(populate_by_name=True)

    model: str = Field(default="claude-sonnet-4-5-20250929")
    # BUG-1.2-003: Validate memoryBackend against allowed values
    memoryBackend: MemoryBackendType = Field(default="file", alias="memory_backend")
    # BUG-1.2-004: notifications now properly typed
    notifications: NotificationSettings = Field(default_factory=NotificationSettings)
    graphitiMcpEnabled: bool = Field(default=False, alias="graphiti_mcp_enabled")
    graphitiMcpUrl: str | None = Field(default=None, alias="graphiti_mcp_url")
    mainBranch: str | None = Field(default=None, alias="main_branch")
    useClaudeMd: bool = Field(default=True, alias="use_claude_md")
    gitProvider: str = Field(default="github", alias="git_provider")
    gitToken: str | None = Field(default=None, alias="git_token", repr=False)
    gitBaseUrl: str | None = Field(default=None, alias="git_base_url")
    gitOrg: str | None = Field(default=None, alias="git_org")
    gitProject: str | None = Field(default=None, alias="git_project")
    gitRepo: str | None = Field(default=None, alias="git_repo")

    @field_validator("memoryBackend", mode="before")
    @classmethod
    def validate_memory_backend(cls, v):
        """Validate memoryBackend for backward compatibility."""
        if v is None:
            return "file"
        valid_backends = ["graphiti", "file"]
        if v not in valid_backends:
            # Fall back to file for invalid values (backward compatibility)
            return "file"
        return v

    @field_validator("notifications", mode="before")
    @classmethod
    def validate_notifications(cls, v):
        """Convert dict to NotificationSettings for backward compatibility."""
        if v is None:
            return NotificationSettings()
        if isinstance(v, dict):
            return NotificationSettings(**v)
        return v


class Project(ProjectBase):
    """Full project model with computed fields."""

    model_config = ConfigDict(populate_by_name=True)

    id: str = Field(..., description="Unique project ID")
    name: str = Field(..., description="Display name")
    createdAt: str = Field(
        ..., alias="created_at", description="ISO timestamp when project was added"
    )
    updatedAt: str = Field(
        ...,
        alias="updated_at",
        description="ISO timestamp when project was last updated",
    )
    autoBuildPath: str | None = Field(
        None, alias="auto_build_path", description="Path to .aifactory if initialized"
    )
    settings: ProjectSettings = Field(default_factory=ProjectSettings)


# --------------------------------------------------------------------------
# Helper Functions
# --------------------------------------------------------------------------


def analyze_project(path: str) -> dict:
    """Analyze a project directory for git and Magestic AI status."""
    project_path = Path(path)

    # Check if it's a git repository
    is_git_repo = (project_path / ".git").exists()

    # Check for .aifactory directory
    magestic_ai_dir = project_path / ".aifactory"
    has_magestic_ai = magestic_ai_dir.exists()

    # Count specs/tasks
    task_count = 0
    specs_dir = magestic_ai_dir / "specs"
    if specs_dir.exists():
        task_count = len([d for d in specs_dir.iterdir() if d.is_dir()])

    return {
        "is_git_repo": is_git_repo,
        "has_magestic_ai": has_magestic_ai,
        "task_count": task_count,
    }


_REPO_TAKEN = "Repository already belongs to another project in this organization"


def _repo_response(repo: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": repo["id"],
        "provider": repo["provider"],
        "instance": repo["instance"],
        "namespace": repo["namespace"],
        "defaultBranch": repo["default_branch"],
        "role": repo["role"],
        "primary": repo["primary"],
        "status": repo["status"],
    }


def project_to_response(project_id: str, project_data: dict) -> dict:
    """Convert stored project data to response dict matching frontend expectations."""
    analysis = analyze_project(project_data["path"])

    # Convert has_magestic_ai to autoBuildPath (string path or empty string)
    auto_build_path = ".aifactory" if analysis["has_magestic_ai"] else ""

    # Build settings: start with defaults, then overlay saved settings
    default_settings = {
        "model": "claude-sonnet-4-5-20250929",
        "memoryBackend": "file",
        "notifications": {
            "onTaskComplete": True,
            "onTaskFailed": True,
            "onReviewNeeded": True,
            "sound": True,
        },
        "graphitiMcpEnabled": False,
        "graphitiMcpUrl": None,
        "mainBranch": None,
        "useClaudeMd": True,
    }
    # Merge saved settings from projects.json (written by update_project_settings)
    saved_settings = project_data.get("settings", {})
    if saved_settings:
        # Merge notifications separately to preserve individual keys
        if "notifications" in saved_settings:
            default_settings["notifications"].update(saved_settings["notifications"])
            saved_settings = {
                k: v for k, v in saved_settings.items() if k != "notifications"
            }
        default_settings.update(saved_settings)
    default_settings.pop("gitToken", None)
    default_settings.pop("githubToken", None)

    return {
        "id": project_id,
        "path": project_data["path"],
        "name": project_data.get("name", Path(project_data["path"]).name),
        "createdAt": project_data.get("created_at", datetime.now(UTC).isoformat()),
        "updatedAt": project_data.get("updated_at", datetime.now(UTC).isoformat()),
        "autoBuildPath": auto_build_path,
        "settings": default_settings,
        "slug": project_data.get("slug"),
        "teamId": project_data.get("team_id"),
        "repoIdentity": project_data.get("repo_identity"),
        "repositories": [
            _repo_response(r) for r in project_data.get("repositories") or []
        ],
    }


# --------------------------------------------------------------------------
# Routes
# --------------------------------------------------------------------------


async def _resolve_git_credential(
    cred_id: str, user: dict[str, Any]
) -> tuple[str, str] | None:
    """Look up a stored Git credential by id and return (username, token).

    Only one of an organisation the caller belongs to; an administrator may use any.

    Returns ``None`` (rather than raising) if the credential doesn't
    exist or its kind isn't supported — the caller falls back to an
    unauthenticated clone, which will give a clearer error if the
    remote actually needs auth. Used by ``add_project`` (#82 PR-C).
    """
    from sqlalchemy import select

    from server.database import GitCredential, OrgMember

    from ..database.engine import get_db

    async for session in get_db():
        query = select(GitCredential).where(GitCredential.id == cred_id)
        if not await is_deployment_admin(user, session):
            mine = select(OrgMember.org_id).where(OrgMember.user_id == user.get("id"))
            query = query.where(GitCredential.org_id.in_(mine))
            if user.get("org_id"):  # a key works in its own organisation only
                query = query.where(GitCredential.org_id == user["org_id"])
        result = await session.execute(query)
        cred = result.scalar_one_or_none()
        if cred is None:
            return None
        if cred.kind != "pat":
            # Deploy Keys + GitHub App tokens are out of scope for V1.
            return None
        return (cred.username or "oauth2", cred.token)
    return None


async def _visible_project_roles(
    request: Request, db: AsyncSession
) -> list[tuple[str, dict[str, Any], str]]:
    """Active projects the caller may see, with the caller's role on each."""
    projects = await aload_projects()
    roles = await visible_project_roles(request, db)
    # Multi-tenancy (#925): scope to the caller's tenant when the flag is on;
    # a project with no stamp belongs to the default tenant.
    return [
        (pid, p, roles[pid])
        for pid, p in projects.items()
        if pid in roles and project_in_tenant(p.get("tenant_id"), request)
    ]


async def _visible_projects(
    request: Request, db: AsyncSession
) -> list[tuple[str, dict[str, Any]]]:
    """Active projects the caller may see (org filter, then tenant filter)."""
    return [(pid, p) for pid, p, _ in await _visible_project_roles(request, db)]


@router.get("")
@guarded_by(visible_project_roles)
async def list_projects(
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """List registered projects visible to the caller (#319).

    Service principal (local UI / M2M) sees all; a human user sees only
    projects owned by an org they belong to. Returns the array directly
    (the frontend api-client.ts adds the {success, data} wrapper).
    """
    return [
        {**project_to_response(pid, pdata), "role": role}
        for pid, pdata, role in await _visible_project_roles(request, db)
    ]


class DiscoveredProject(BaseModel):
    """A discovered project folder."""

    name: str
    path: str
    has_git: bool = False
    has_package_json: bool = False
    has_requirements: bool = False
    has_magestic_ai: bool = False
    has_claude_md: bool = False


class ScanProjectsRequest(BaseModel):
    """Request model for scanning filesystem for projects."""

    basePath: str = Field(..., description="Base directory to scan for projects")
    maxDepth: int = Field(
        default=1, ge=1, le=5, description="Maximum scan depth (1-5, default 1)"
    )


def _refuse_clone_overlap(git_url: str) -> None:
    """Before any git work: a clone would fetch and reset the other org's copy."""
    from server.services.project_workspace_service import (  # noqa: PLC0415
        slug_from_git_url,
        workspace_root,
    )

    with contextlib.suppress(InputRejectedError):  # the clone reports it as 400
        destination = workspace_root() / slug_from_git_url(git_url)
        _refuse_registered(load_projects(), destination)


def _refuse_registered(projects: dict[str, Any], path: Path) -> None:
    resolved = path.resolve()
    if any(
        resolved == Path(p["path"]).resolve()
        for p in projects.values()
        if p.get("path")
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Project already registered",
        )


def _confine_new_path(path: str) -> Path:
    """`within_roots` for a new project, then the overlap check (both before any mkdir)."""
    confined = within_roots(
        path, browse_roots(), "browsable directories", expand_user=True
    )
    return confined


async def _authorize_registration_overlap(
    request: Request, db: AsyncSession, path: Path, org_id: str
) -> None:
    """Permit nested projects only to a member of the same owning team."""
    resolved = path.resolve()
    team_id = None
    for pid, project in (await aload_projects()).items():
        if not project.get("path"):
            continue
        root = Path(project["path"]).resolve()
        if (
            root not in resolved.parents
            and resolved not in root.parents
            and root != resolved
        ):
            continue
        access = await require_project_role(
            getattr(request.state, "user", None), pid, "member", db
        )
        if access.org_id != org_id or (team_id and team_id != access.team_id):
            raise HTTPException(status_code=404, detail="Project not found")
        team_id = access.team_id


def _refuse_overlap(org_id: str | None, path: Path, skip: str | None = None) -> None:
    """409 when, with org installations on, ``path`` overlaps another org's project."""
    if github_app.multi_installation() and overlaps_other_org(
        path.resolve(), org_id, load_projects(), skip
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Path overlaps a project of another organization",
        )


@router.post("/scan", dependencies=[Depends(require_deployment_admin)])
@guarded_by(accessible_project_ids)
async def scan_for_projects(
    request: ScanProjectsRequest,
    http_request: Request,
    db: AsyncSession = Depends(get_db),
):
    """
    Scan filesystem for Magestic AI projects.

    Recursively scans a directory tree to find potential project directories.
    Identifies projects by looking for indicators like:
    - .git directory (version control)
    - package.json (Node.js projects)
    - requirements.txt or pyproject.toml (Python projects)
    - .aifactory directory (Magestic AI initialized projects)
    - CLAUDE.md file (Claude project documentation)

    Args:
        request: ScanProjectsRequest with basePath and optional maxDepth

    Returns:
        List of DiscoveredProject objects with project metadata

    Raises:
        HTTPException: 400 if path doesn't exist or isn't a directory
    """
    await resolve_owner_org_id(http_request, db)
    visible = await accessible_project_ids(http_request, db)
    try:
        # Confine, then check existence (#1278). The old order asked "is it
        # there" and never asked "is it allowed", so this endpoint would happily
        # walk /etc or /root five levels deep and report every directory in it.
        base = within_roots(
            request.basePath,
            browse_roots(),
            "browsable directories",
            expand_user=True,
        )
        base_project = project_id_for_path(str(base))
        if base_project and base_project not in visible:
            raise HTTPException(status_code=404, detail="Project not found")

        if not base.exists():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Path does not exist: {request.basePath}",
            )

        if not base.is_dir():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Path is not a directory: {request.basePath}",
            )

        projects = []

        def scan_directory(dir_path: Path, current_depth: int):
            """Recursively scan directory for projects."""
            if current_depth > request.maxDepth:
                return

            try:
                # Sort entries for consistent ordering
                for entry in sorted(dir_path.iterdir(), key=lambda e: e.name.lower()):
                    if not entry.is_dir():
                        continue
                    entry_project = project_id_for_path(str(entry))
                    if entry_project and entry_project not in visible:
                        continue

                    # Skip hidden directories and common non-project dirs
                    if entry.name.startswith(".") or entry.name in (
                        "node_modules",
                        "__pycache__",
                        "venv",
                        ".venv",
                        "dist",
                        "build",
                        "target",
                        ".git",
                        "eggs",
                        ".eggs",
                        ".pytest_cache",
                        ".tox",
                        "htmlcov",
                        "coverage",
                    ):
                        continue

                    # Check for project indicators
                    has_git = (entry / ".git").exists()
                    has_package = (entry / "package.json").exists()
                    has_requirements = (entry / "requirements.txt").exists() or (
                        entry / "pyproject.toml"
                    ).exists()
                    has_magestic_ai = (entry / ".aifactory").exists()
                    has_claude_md = (entry / "CLAUDE.md").exists()

                    # If it looks like a project, add it
                    if has_git or has_package or has_requirements:
                        projects.append(
                            DiscoveredProject(
                                name=entry.name,
                                path=str(entry),
                                has_git=has_git,
                                has_package_json=has_package,
                                has_requirements=has_requirements,
                                has_magestic_ai=has_magestic_ai,
                                has_claude_md=has_claude_md,
                            )
                        )
                    elif current_depth < request.maxDepth:
                        # Not a project, but scan deeper if we haven't reached max depth
                        scan_directory(entry, current_depth + 1)

            except PermissionError:
                # Skip directories we can't read
                pass
            except Exception:
                # Skip directories that cause other errors (symlinks, etc)
                pass

        # Start scanning from base path at depth 1
        scan_directory(base, 1)

        # Return list directly - frontend api-client.ts adds {success, data} wrapper
        return [p.model_dump() for p in projects]

    except HTTPException:
        # Re-raise HTTP exceptions
        raise
    except Exception as e:
        # Handle unexpected errors
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=client_error(logger, "Failed to scan for projects", e),
        )


def _slug_error(exc: SlugConflictError) -> HTTPException:
    if exc.invalid:
        return HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid slug: use lowercase letters, digits and '-' (max 64)",
        )
    return HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail="Slug is already used in this organization",
    )


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
)
@guarded_by(authorize_project_for_user, require_project_role)
async def add_project(  # noqa: PLR0912, PLR0915 - one flow: clone or local, then register
    project: ProjectCreate,
    request: Request = None,  # noqa: RUF013 — FastAPI injects; None lets direct callers omit
    db: AsyncSession = _DB_DEP,
):
    """Add a new project. Two paths (#82 PR-A):

    1. **Local path** (``path`` set) — register an existing directory
       as-is. The legacy behaviour, unchanged.
    2. **Git URL** (``gitUrl`` set) — clone the repository into the
       portal's workspace root and register the local clone's path.
       Used for SaaS/K8s deployments where the user's repo isn't on the
       portal's filesystem.

    Returns project dict directly (not wrapped) because
    the frontend api-client.ts adds the {success, data} wrapper automatically.
    """
    created_directory = False
    # Resolve the owner before cloning so its installation supplies git auth.
    org_id = DEFAULT_ORG_ID
    if request is not None and isinstance(db, AsyncSession):
        org_id = await resolve_owner_org_id(request, db)
    else:
        raise HTTPException(status_code=401, detail="Authentication required")
    # Checked here, not on the route: the stdio-MCP proxy calls this handler.
    if project.path:
        await require_deployment_admin(request, db)

    if project.gitUrl:
        # Clone mode — defer to project_workspace_service.
        # Absolute, not `..services`: TID252, and the ratchet counts it per name.
        from server.services.project_workspace_service import (
            GitOperationError,
            clone_or_update,
            slug_from_git_url,
            workspace_root,
        )

        with contextlib.suppress(InputRejectedError):
            destination = workspace_root() / slug_from_git_url(project.gitUrl)
            await _authorize_registration_overlap(request, db, destination, org_id)
            existing_id = project_id_for_path(str(destination))
            if existing_id:
                await authorize_project_for_user(
                    getattr(request.state, "user", None), existing_id, db, "viewer"
                )

        # Stored credential lookup (#82 PR-C). When the caller passes
        # gitCredentialId, fetch the (username, token) tuple from the
        # git_credentials table and pass it to the clone service.
        credential: tuple[str, str] | None = None
        if project.gitCredentialId:
            credential = await _resolve_git_credential(
                project.gitCredentialId, getattr(request.state, "user", None) or {}
            )
        # before the clone: a repo another project of the org holds is refused
        claimed_ref = parse_repo_ref(project.gitUrl, allow_userinfo=True)
        if claimed_ref and await arepo_claimed(org_id, claimed_ref.match_key):
            raise HTTPException(status.HTTP_409_CONFLICT, detail=_REPO_TAKEN)
        _refuse_clone_overlap(project.gitUrl)
        try:
            await asyncio.to_thread(github_app.token_for_org, org_id)
        except Exception as e:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=client_error(logger, "Clone failed", e),
            ) from e
        try:
            with github_app.org_github_token(org_id):
                cloned_path = await clone_or_update(
                    git_url=project.gitUrl,
                    branch=project.branch,
                    credential=credential,
                )
        except (GitOperationError, InputRejectedError) as e:
            # InputRejectedError: the gitUrl's path is not a usable workspace
            # directory name (#1313). Its message is developer-written, so
            # `client_error` hands it back verbatim instead of a reference id.
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=client_error(logger, "Clone failed", e),
            )
        # The third registry `path` writer, confined like the other two (#1313).
        # The root is the WORKSPACE root, not `browse_roots()`: a clone that
        # landed anywhere else is a bug in the clone service, whatever else the
        # host happens to allow browsing. Stricter than the local-mode tier on
        # purpose — it also means a clone-mode entry can never widen
        # `browse_roots()` beyond the one directory the operator configured.
        project_path = within_roots(
            cloned_path, [workspace_root()], "project workspace root"
        )
        created_directory = True
    else:
        # Local mode — register the existing directory.
        assert project.path is not None  # model_validator guarantees this
        project_path = _confine_new_path(project.path)
        existing_id = project_id_for_path(str(project_path))
        if existing_id:
            await authorize_project_for_user(
                getattr(request.state, "user", None), existing_id, db, "viewer"
            )
        # Confine BEFORE the mkdir below, not after (#1278). This is the write
        # that makes projects.json a trust boundary: every downstream consumer
        # reads a path back out of the registry and uses it unchecked, so the
        # registry is only as trustworthy as this one line. Unconfined, the
        # route would `mkdir -p` and register any directory the server process
        # can reach — /etc/cron.d, ~/.ssh, /var/lib/anything.
        # `browse_roots`, not `registered_project_roots`: the whole point of
        # adding a project is that it is not registered yet.
        await _authorize_registration_overlap(request, db, project_path, org_id)

        if not project_path.exists():
            try:
                project_path.mkdir(parents=True, exist_ok=True)
                created_directory = True
            except OSError as e:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=client_error(logger, "Cannot create directory:  ()", e),
                )

        if not project_path.is_dir():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Path is not a directory: {project.path}",
            )

    # Check if already registered
    projects = await aload_projects()
    _refuse_registered(projects, project_path)

    # Create project entry
    project_id = str(uuid4())
    now = datetime.now(UTC).isoformat()
    project_data = {
        "path": str(project_path.resolve()),
        "name": project.name or project_path.name,
        "org_id": org_id,
        "created_at": now,
        "updated_at": now,
    }
    # Multi-tenancy (#925): record the creating tenant (flag-on only, so the
    # single-tenant record shape is unchanged).
    if multi_tenant_enabled():
        project_data["tenant_id"] = resolve_tenant(request)
    # Clone-mode (#82 PR-A) — persist the source URL + branch so the
    # Auto-Fix pull-on-poll hook (PR-B) can fast-forward the workspace
    # before each poll cycle. Local-mode projects don't carry these.
    if project.gitUrl:
        project_data["clonedFrom"] = project.gitUrl
        if project.branch:
            project_data["clonedBranch"] = project.branch
    if project.slug:
        project_data["slug"] = project.slug

    projects[project_id] = project_data
    try:
        await asave_projects(projects, strict_repo_claim=True)
    except ProjectScopeChangedError as e:
        raise _project_changed() from e
    except SlugConflictError as e:
        raise _slug_error(e) from e
    except RepoClaimConflictError as e:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=_REPO_TAKEN) from e

    response = project_to_response(project_id, project_data)
    if created_directory:
        response["createdDirectory"] = True
    return response


def _still_in_org(
    projects: dict[str, Any], project_id: str, access: ProjectAccess
) -> bool:
    """The project as loaded now is still in the org the caller was authorized in.

    An overwrite import can move a project between the access check and this
    load; its repositories and settings then belong to the other org.
    """
    project = projects.get(project_id)
    if not isinstance(access, ProjectAccess):
        # called in-process without the dependency: there was no access check
        return project is not None
    return project is not None and project.get("org_id") == access.org_id


@router.get("/{project_id}")
async def get_project(
    project_id: str,
    _access: ProjectAccess = Depends(require_project_access("viewer")),
):
    """Get a specific project by ID."""
    projects = load_projects()
    if not _still_in_org(projects, project_id, _access):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Project not found",
        )

    return project_to_response(project_id, projects[project_id])


@router.put("/{project_id}", dependencies=[Depends(require_admin_for_host_path)])
async def update_project(
    project_id: str,
    project: ProjectUpdate,
    _access: ProjectAccess = Depends(require_project_access("member")),
):
    """Update a project's metadata."""
    projects = load_projects()
    if not _still_in_org(projects, project_id, _access):
        raise _project_changed()

    # Update fields
    project_data = projects[project_id]
    if project.path:
        # The second registry write (#1278). Repointing an existing project is
        # the same trust decision as registering a new one, so it takes the
        # same tier — otherwise the containment on `add_project` is a formality
        # you get around with a PUT.
        project_path = within_roots(
            project.path, browse_roots(), "browsable directories", expand_user=True
        )
        if not project_path.exists():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Path does not exist: {project.path}",
            )
        _refuse_overlap(project_data.get("org_id"), project_path, skip=project_id)
        project_data["path"] = str(project_path)

    if project.name:
        project_data["name"] = project.name
    if project.slug:
        project_data["slug"] = project.slug

    project_data["updated_at"] = datetime.now(UTC).isoformat()

    projects[project_id] = project_data
    try:
        save_projects(projects, authorized={project_id: _project_scope(_access)})
    except ProjectScopeChangedError as e:
        raise _project_changed() from e
    except SlugConflictError as e:
        raise _slug_error(e) from e

    return project_to_response(project_id, project_data)


@router.delete("/{project_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_project(
    project_id: str,
    _access: ProjectAccess = Depends(require_project_access("admin")),
):
    """Archive a project: it leaves every list and lookup, files and history stay."""
    from factory_common.logsafe import sanitize_log  # noqa: PLC0415

    from server.services.agent_service import get_agent_service  # noqa: PLC0415
    from server.services.intake_poller import is_watched  # noqa: PLC0415

    service = get_agent_service()
    try:
        # Queued first: a task only moves from queued to running (#2434).
        active = await service.admitted_task_ids()
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Could not check the build queue; the project was not removed",
        ) from e
    active = active.union(service.get_running_task_ids())
    count = sum(t.startswith(f"{project_id}:") for t in active)
    if count:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Project has {count} running or queued task(s); stop them first",
        )
    try:
        await aarchive_project(project_id, scope=_project_scope(_access))
    except ProjectScopeChangedError as e:
        raise _project_changed() from e
    if is_watched(project_id):
        logger.warning(
            "removed project %s is still watched by AIFACTORY_INTAKE_REPOS",
            sanitize_log(project_id),
        )


# --------------------------------------------------------------------------
# Repositories of a project (#2194). The store owns the rules; these routes
# authorize, translate errors and audit.
# --------------------------------------------------------------------------

_SecondaryRole = Literal["service", "lib", "docs", "infra"]
_Provider = Literal["github", "gitlab", "azure_devops"]


class RepositoryCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str = Field(min_length=1, max_length=2048)
    role: _SecondaryRole | None = None
    default_branch: str | None = Field(default=None, min_length=1, max_length=255)
    provider: _Provider | None = None


class RepositoryUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: _SecondaryRole | None = None
    default_branch: str | None = Field(default=None, min_length=1, max_length=255)
    provider: _Provider | None = None


def _project_changed() -> HTTPException:
    return HTTPException(status.HTTP_409_CONFLICT, detail="Project changed; retry")


def _repo_error(exc: Exception) -> HTTPException:
    if isinstance(exc, ProjectScopeChangedError):
        return _project_changed()
    if isinstance(exc, RepoClaimConflictError):
        return HTTPException(status.HTTP_409_CONFLICT, detail=_REPO_TAKEN)
    if isinstance(exc, RepoRuleError):
        return HTTPException(status.HTTP_409_CONFLICT, detail=exc.message)
    return HTTPException(status.HTTP_404_NOT_FOUND, detail="Repository not found")


_REPO_ERRORS = (
    ProjectScopeChangedError,
    RepoClaimConflictError,
    RepoRuleError,
    LookupError,
)
_REPO_VIEWER = Depends(require_project_access("viewer", tenant_scoped=True))
_REPO_ADMIN = Depends(require_project_access("admin", tenant_scoped=True))


def _project_scope(access: ProjectAccess) -> ProjectScope:
    return ProjectScope(
        access.org_id, access.stored_team_id, access.tenant_id, access.archived
    )


def _human_id(principal: dict[str, object]) -> str | None:
    """The caller's user id; None for an API key or a service principal."""
    if (
        principal.get("api_key_id")
        or principal.get("is_service")
        or principal.get("scoped_service")
    ):
        return None
    user_id = principal.get("id")
    return str(user_id) if user_id else None


async def _audit_repo_change(
    db: AsyncSession, access: ProjectAccess, action: str, repo: dict[str, Any]
) -> None:
    details: dict[str, Any] = {
        "project_id": access.project_id,
        "match_key": repo["match_key"],
    }
    if access.principal.get("api_key_id"):
        details["api_key_id"] = access.principal["api_key_id"]
    await log_audit_event(
        db,
        user_id=_human_id(access.principal),
        org_id=access.org_id,
        action=action,
        resource_type="project_repository",
        resource_id=repo["id"],
        details=details,
    )
    await db.commit()


@router.get("/{project_id}/repositories")
async def list_project_repositories(
    project_id: str,
    _access: ProjectAccess = _REPO_VIEWER,
) -> list[dict[str, Any]]:
    repos = await alist_repositories(project_id, scope=_project_scope(_access))
    return [_repo_response(r) for r in repos]


@router.post("/{project_id}/repositories", status_code=status.HTTP_201_CREATED)
async def add_project_repository(
    project_id: str,
    body: RepositoryCreate,
    db: AsyncSession = _DB_DEP,
    _access: ProjectAccess = _REPO_ADMIN,
) -> dict[str, Any]:
    # userinfo is refused: a credential typed here is never stored
    ref = parse_repo_ref(body.url, provider_hint=body.provider)
    if ref is None:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Unrecognized repository URL"
        )
    try:
        repo = await aadd_repository(
            project_id,
            ref,
            scope=_project_scope(_access),
            role=body.role,
            default_branch=body.default_branch,
            created_by=_human_id(_access.principal),
        )
    except _REPO_ERRORS as e:
        raise _repo_error(e) from e
    await _audit_repo_change(db, _access, ACTION_PROJECT_REPO_ADD, repo)
    return _repo_response(repo)


@router.patch("/{project_id}/repositories/{repo_id}")
async def update_project_repository(
    project_id: str,
    repo_id: str,
    body: RepositoryUpdate,
    db: AsyncSession = _DB_DEP,
    _access: ProjectAccess = _REPO_ADMIN,
) -> dict[str, Any]:
    try:
        repo = await aupdate_repository(
            project_id,
            repo_id,
            scope=_project_scope(_access),
            role=body.role,
            default_branch=body.default_branch,
            provider=body.provider,
        )
    except _REPO_ERRORS as e:
        raise _repo_error(e) from e
    await _audit_repo_change(db, _access, ACTION_PROJECT_REPO_UPDATE, repo)
    return _repo_response(repo)


@router.post("/{project_id}/repositories/{repo_id}:primary")
async def set_primary_project_repository(
    project_id: str,
    repo_id: str,
    db: AsyncSession = _DB_DEP,
    _access: ProjectAccess = _REPO_ADMIN,
) -> dict[str, Any]:
    try:
        repo = await aset_primary_repository(
            project_id, repo_id, scope=_project_scope(_access)
        )
    except _REPO_ERRORS as e:
        raise _repo_error(e) from e
    await _audit_repo_change(db, _access, ACTION_PROJECT_REPO_PRIMARY, repo)
    return _repo_response(repo)


@router.delete(
    "/{project_id}/repositories/{repo_id}", status_code=status.HTTP_204_NO_CONTENT
)
async def remove_project_repository(
    project_id: str,
    repo_id: str,
    db: AsyncSession = _DB_DEP,
    _access: ProjectAccess = _REPO_ADMIN,
) -> None:
    try:
        repo = await aremove_repository(
            project_id, repo_id, scope=_project_scope(_access)
        )
    except _REPO_ERRORS as e:
        raise _repo_error(e) from e
    await _audit_repo_change(db, _access, ACTION_PROJECT_REPO_REMOVE, repo)


@router.post("/{project_id}/initialize")
# #1126, the rest of the Factory#460 class. This handler's `except` returns
# `{"success": False, ...}` inside an HTTP 200, so a client judging the call on
# its status line — the normal thing to do — reads a failed initialisation as a
# success. The decorator translates that body to 409 and leaves the JSON
# byte-identical, so anything already reading `success` is unaffected.
#
# Only this handler in this module: it is the module's single `success: False`
# return site. The others raise HTTPException already.
@honest_status
async def initialize_project(
    project_id: str,
    _access: ProjectAccess = Depends(require_project_access("member")),
):
    """Initialize Magestic AI in a project (create .aifactory directory).

    Returns InitializationResult format expected by frontend.
    """
    projects = load_projects()
    if project_id not in projects:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Project not found",
        )

    project_data = projects[project_id]
    project_path = Path(project_data["path"])

    try:
        # Create .aifactory directory structure
        magestic_ai_dir = project_path / ".aifactory"
        (magestic_ai_dir / "specs").mkdir(parents=True, exist_ok=True)

        # Update timestamp and autoBuildPath
        project_data["updated_at"] = datetime.now(UTC).isoformat()
        project_data["autoBuildPath"] = ".aifactory"
        projects[project_id] = project_data
        save_projects(projects)

        # Return nested format expected by frontend
        return {"success": True, "data": {"success": True}}
    except ProjectScopeChangedError as e:
        raise _project_changed() from e
    except Exception as e:
        return {
            "success": False,
            "error": client_error(logger, "initialize project failed", e),
        }


@router.get("/{project_id}/version")
async def check_project_version(
    project_id: str,
    _access: ProjectAccess = Depends(require_project_access("viewer")),
):
    """Check Magestic AI version info for a project."""
    projects = load_projects()
    if project_id not in projects:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Project not found",
        )

    project_data = projects[project_id]
    project_path = Path(project_data["path"])
    magestic_ai_dir = project_path / ".aifactory"

    return {
        "success": True,
        "data": {"isInitialized": magestic_ai_dir.exists(), "updateAvailable": False},
    }


class NotificationSettingsUpdate(BaseModel):
    """Model for updating notification settings."""

    onTaskComplete: bool | None = None
    onTaskFailed: bool | None = None
    onReviewNeeded: bool | None = None
    sound: bool | None = None
    emailEnabled: bool | None = None


class ProjectSettingsUpdate(BaseModel):
    """Model for updating project settings.

    BUG-1.2-005: Added notifications field to allow updating notification preferences.
    BUG-1.2-003: Added memoryBackend validation.
    """

    model_config = ConfigDict(populate_by_name=True)

    model: str | None = None
    # BUG-1.2-003: Validate memoryBackend against allowed values
    memoryBackend: MemoryBackendType | None = None
    # BUG-1.2-005: Added notifications field so preferences can be updated via API
    notifications: NotificationSettingsUpdate | None = None
    graphitiMcpEnabled: bool | None = None
    graphitiMcpUrl: str | None = None
    mainBranch: str | None = None
    useClaudeMd: bool | None = None
    gitProvider: str | None = Field(default=None, alias="git_provider")
    gitToken: str | None = Field(default=None, alias="git_token", repr=False)
    gitBaseUrl: str | None = Field(default=None, alias="git_base_url")
    gitOrg: str | None = Field(default=None, alias="git_org")
    gitProject: str | None = Field(default=None, alias="git_project")
    gitRepo: str | None = Field(default=None, alias="git_repo")
    # When true, every NEW task in this project gets ``enableRemoteControl: true``
    # in its task_metadata.  Per-task overrides win — this is just the default
    # when the user creates a task without flipping the wizard toggle.
    remoteControlByDefault: bool | None = Field(
        default=None, alias="remote_control_by_default"
    )
    # When true, every NEW task in this project gets ``enableDelegation: true``
    # in its task_metadata. Only effective on GitHub projects — V1.5 (#98)
    # extends to GitLab Duo Workflow. Per-task overrides win.
    delegateByDefault: bool | None = Field(default=None, alias="delegate_by_default")
    # PR endgame (#71): when true, a clean build auto-opens a PR + requests a
    # Copilot review (autoPr), and — only on Copilot's APPROVAL — auto-merges +
    # re-tests (autoMerge). autoMerge has no effect without autoPr. Both default
    # OFF. Stored as AIFACTORY_AUTO_PR / AIFACTORY_AUTO_MERGE in .aifactory/.env.
    autoPr: bool | None = Field(default=None, alias="auto_pr")
    autoMerge: bool | None = Field(default=None, alias="auto_merge")
    # Which reviewer gates the auto-merge: "aifactory" (its own Claude/Ollama
    # review engine — no Copilot credits), "copilot", "copilot-ruleset" (Copilot
    # gates the merge, a repo ruleset requests the review), or "any". Default aifactory.
    prReviewer: str | None = Field(default=None, alias="pr_reviewer")
    # #320: data classification; treated as "internal" when unset. A bad value is a 422.
    dataClassification: DataClassification | None = Field(  # noqa: N815
        default=None, alias="data_classification"
    )

    @field_validator("memoryBackend", mode="before")
    @classmethod
    def validate_memory_backend(cls, v):
        """Validate memoryBackend for backward compatibility."""
        if v is None:
            return None
        valid_backends = ["graphiti", "file"]
        if v not in valid_backends:
            # Return None for invalid values (won't update)
            return None
        return v


@router.patch("/{project_id}/settings")
async def update_project_settings(
    project_id: str,
    settings: ProjectSettingsUpdate,
    _access: ProjectAccess = Depends(require_project_access("admin")),
):
    """Update project settings."""
    projects = load_projects()
    if project_id not in projects:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Project not found",
        )

    try:
        project_data = projects[project_id]
        project_path = Path(project_data["path"])

        existing = await project_settings_store.get_settings(project_path)

        # Map ProjectSettingsUpdate fields to environment variables
        # Only update non-None values
        settings_dict = settings.model_dump(exclude_none=True)

        env_mapping = {
            "model": "AI_FACTORY_MODEL",
            "memoryBackend": "MEMORY_BACKEND",
            "graphitiMcpUrl": "GRAPHITI_MCP_URL",
            "mainBranch": "MAIN_BRANCH",
            "gitProvider": "GIT_PROVIDER",
            "gitToken": "GIT_TOKEN",
            "gitBaseUrl": "GIT_BASE_URL",
            "gitOrg": "GIT_ORG",
            "gitProject": "GIT_PROJECT",
            "gitRepo": "GIT_REPO",
            "prReviewer": "AIFACTORY_PR_REVIEWER",
            "dataClassification": "AIFACTORY_DATA_CLASSIFICATION",
        }

        # Handle boolean settings with "true"/"false" string values
        bool_mapping = {
            "graphitiMcpEnabled": "GRAPHITI_ENABLED",
            "useClaudeMd": "USE_CLAUDE_MD",
            "remoteControlByDefault": "REMOTE_CONTROL_BY_DEFAULT",
            "delegateByDefault": "DELEGATE_BY_DEFAULT",
            "autoPr": "AIFACTORY_AUTO_PR",
            "autoMerge": "AIFACTORY_AUTO_MERGE",
        }

        # Update string/value settings
        for settings_key, env_key in env_mapping.items():
            if settings_key in settings_dict:
                existing[env_key] = str(settings_dict[settings_key])

        # Mirror for backwards compatibility
        if "gitToken" in settings_dict and settings_dict["gitToken"]:
            existing["GITHUB_TOKEN"] = str(settings_dict["gitToken"])
        if "gitRepo" in settings_dict and settings_dict["gitRepo"]:
            existing["GITHUB_REPO"] = str(settings_dict["gitRepo"])

        # Update boolean settings
        for settings_key, env_key in bool_mapping.items():
            if settings_key in settings_dict:
                existing[env_key] = "true" if settings_dict[settings_key] else "false"

        await project_settings_store.put_settings(project_path, existing)

        # Also update settings in projects.json
        if "settings" not in project_data:
            project_data["settings"] = {}

        # BUG-1.2-005: Handle notifications field specially to merge with existing values
        if "notifications" in settings_dict:
            notifications_update = settings_dict.pop("notifications")
            if notifications_update:
                # Ensure notifications dict exists
                if "notifications" not in project_data["settings"]:
                    project_data["settings"]["notifications"] = {
                        "onTaskComplete": True,
                        "onTaskFailed": True,
                        "onReviewNeeded": True,
                        "sound": True,
                    }
                # Merge the update into existing notifications
                project_data["settings"]["notifications"].update(notifications_update)

        project_data["settings"].update(settings_dict)
        project_data["updated_at"] = datetime.now(UTC).isoformat()

        save_projects(projects)

        return {"success": True, "message": "Project settings updated successfully"}

    except ProjectScopeChangedError as e:
        raise _project_changed() from e
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=client_error(logger, "Failed to update project settings", e),
        )


@router.get("/{project_id}/worktrees")
async def list_project_worktrees(
    project_id: str,
    _access: ProjectAccess = Depends(require_project_access("viewer")),
):
    """List worktrees for a project with detailed stats."""
    import subprocess

    projects = load_projects()
    if project_id not in projects:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Project not found",
        )

    project_data = projects[project_id]
    project_path = Path(project_data["path"])

    # Get the base branch (current branch of main repo)
    try:
        base_result = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            cwd=str(project_path),
            capture_output=True,
            text=True,
            timeout=5,
            env=child_env(),
        )
        base_branch = (
            base_result.stdout.strip() if base_result.returncode == 0 else "main"
        )
    except Exception:
        base_branch = "main"

    # List worktrees using git
    try:
        result = subprocess.run(
            ["git", "worktree", "list", "--porcelain"],
            cwd=str(project_path),
            capture_output=True,
            text=True,
            timeout=10,
            env=child_env(),
        )
        if result.returncode != 0:
            return {"worktrees": []}

        # Parse git worktree list output
        raw_worktrees = []
        current = {}
        for line in result.stdout.split("\n"):
            if line.startswith("worktree "):
                if current:
                    raw_worktrees.append(current)
                current = {"path": line[9:]}
            elif line.startswith("branch "):
                current["branch"] = line[7:]
            elif line == "bare":
                current["bare"] = True
        if current:
            raw_worktrees.append(current)

        # Filter to only aifactory spec worktrees and enrich with stats
        enriched_worktrees = []
        for wt in raw_worktrees:
            wt_path = wt.get("path", "")
            branch = wt.get("branch", "")

            # Skip main worktree and bare repos
            if wt.get("bare") or wt_path == str(project_path):
                continue

            # Extract spec name from path (e.g., .aifactory/worktrees/tasks/001-feature)
            # Pattern: aifactory worktrees are in .aifactory/worktrees/tasks/{spec-name}
            spec_match = re.search(r"/\.aifactory/worktrees/tasks/([^/]+)$", wt_path)
            if not spec_match:
                continue

            spec_name = spec_match.group(1)

            # Get diff stats between base branch and worktree branch
            try:
                # Get commit count
                commit_result = subprocess.run(
                    ["git", "rev-list", "--count", f"{base_branch}..{branch}"],
                    cwd=wt_path,
                    capture_output=True,
                    text=True,
                    timeout=5,
                    env=child_env(),
                )
                commit_count = (
                    int(commit_result.stdout.strip())
                    if commit_result.returncode == 0
                    else 0
                )

                # Get diff stats
                diff_result = subprocess.run(
                    [
                        "git",
                        "diff",
                        "--no-ext-diff",
                        "--no-textconv",
                        "--shortstat",
                        f"{base_branch}...{branch}",
                    ],
                    cwd=wt_path,
                    capture_output=True,
                    text=True,
                    timeout=10,
                    env=child_env(),
                )

                files_changed = 0
                additions = 0
                deletions = 0

                if diff_result.returncode == 0 and diff_result.stdout.strip():
                    stat_line = diff_result.stdout.strip()
                    # Parse "X files changed, Y insertions(+), Z deletions(-)"
                    files_match = re.search(r"(\d+) files? changed", stat_line)
                    add_match = re.search(r"(\d+) insertions?\(\+\)", stat_line)
                    del_match = re.search(r"(\d+) deletions?\(-\)", stat_line)

                    files_changed = int(files_match.group(1)) if files_match else 0
                    additions = int(add_match.group(1)) if add_match else 0
                    deletions = int(del_match.group(1)) if del_match else 0

                enriched_worktrees.append(
                    {
                        "specName": spec_name,
                        "path": wt_path,
                        "branch": branch.replace("refs/heads/", ""),
                        "baseBranch": base_branch,
                        "commitCount": commit_count,
                        "filesChanged": files_changed,
                        "additions": additions,
                        "deletions": deletions,
                    }
                )
            except Exception:
                # Still include the worktree with default stats
                enriched_worktrees.append(
                    {
                        "specName": spec_name,
                        "path": wt_path,
                        "branch": branch.replace("refs/heads/", ""),
                        "baseBranch": base_branch,
                        "commitCount": 0,
                        "filesChanged": 0,
                        "additions": 0,
                        "deletions": 0,
                    }
                )

        return {"worktrees": enriched_worktrees}
    except Exception as e:
        return {
            "worktrees": [],
            "error": client_error(logger, "list project worktrees failed", e),
        }


@router.get("/{project_id}/tasks")
async def list_project_tasks(
    project_id: str,
    raw_request: Request = None,  # noqa: RUF013 — FastAPI injects; None lets direct callers omit
    _access: ProjectAccess = Depends(require_project_access("viewer")),
):
    """List all tasks for a specific project.

    Returns tasks array directly (not wrapped) because
    the frontend api-client.ts adds the {success, data} wrapper automatically.
    """
    # Import here to avoid circular import
    from . import tasks as tasks_module

    projects = load_projects()
    if project_id not in projects:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Project not found",
        )

    project_path = Path(projects[project_id]["path"])
    spec_dirs = tasks_module.listable_spec_dirs(project_path)

    # Multi-tenancy (#925): scope to the caller's tenant when the flag is on.
    if multi_tenant_enabled():
        tenant = resolve_tenant(raw_request)
        spec_dirs = [d for d in spec_dirs if spec_tenant(d) == tenant]

    tasks = [tasks_module.spec_to_task(project_id, spec_dir) for spec_dir in spec_dirs]

    # W5 (Factory #218): stamp the target repo on every task for cross-portal tracking.
    for task, spec_dir in zip(tasks, spec_dirs, strict=True):
        task.repo = tasks_module.task_repo(spec_dir, projects[project_id])

    # W2 (Factory #218): correct any task left at the stale ``backlog`` default
    # with the authoritative durable lifecycle so the portal mirrors CFactory.
    await tasks_module.overlay_durable_status(tasks)

    all_tasks = [tasks_module.task_to_dict(task) for task in tasks]

    # Sort by created_at descending
    all_tasks.sort(key=lambda t: t.get("createdAt", ""), reverse=True)

    return all_tasks


class TaskCreateRequest(BaseModel):
    """Request model for creating a task via project endpoint."""

    title: str = Field(
        default="", description="Task title (optional, auto-generated if empty)"
    )
    description: str = Field(
        ..., min_length=1, description="Task description (required)"
    )
    metadata: dict | None = Field(default=None, description="Optional task metadata")


@router.post("/{project_id}/tasks")
async def create_project_task(
    project_id: str,
    task_data: TaskCreateRequest,
    raw_request: Request = None,  # noqa: RUF013 — FastAPI injects; None lets direct callers omit
    _access: ProjectAccess = Depends(require_project_access("member")),
):
    """Create a new task in a project.

    This endpoint delegates to the tasks module for actual creation.
    """
    from datetime import UTC, datetime

    from . import tasks as tasks_module

    projects = load_projects()
    if project_id not in projects:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Project not found",
        )

    # Auto-generate title from description if empty
    title = task_data.title.strip()
    if not title:
        # Generate title from first line/sentence of description
        desc_lines = task_data.description.strip().split("\n")
        first_line = desc_lines[0].strip()
        # Truncate to reasonable length
        title = first_line[:80] + ("..." if len(first_line) > 80 else "")
        if not title:
            title = "New Task"

    # Use the create_task logic
    project_path = Path(projects[project_id]["path"])

    # Ensure .aifactory/specs exists
    specs_dir = project_path / ".aifactory" / "specs"
    specs_dir.mkdir(parents=True, exist_ok=True)

    # Generate spec ID and create directory
    spec_id = tasks_module.get_next_spec_id(project_path, title)
    spec_dir = specs_dir / spec_id
    spec_dir.mkdir()

    # Create initial spec.md
    spec_content = f"""# {title}

{task_data.description}

## Acceptance Criteria

- [ ] Feature works as described
- [ ] Tests pass
- [ ] Code review approved

## Notes

Created via Magestic AI Web UI
"""
    (spec_dir / "spec.md").write_text(spec_content)

    # Create requirements.json
    requirements = {
        "title": title,
        "description": task_data.description,
        "created_at": datetime.now(UTC).isoformat(),
        **principal_attribution(_access),
    }
    if task_data.metadata:
        requirements["metadata"] = task_data.metadata
    (spec_dir / "requirements.json").write_text(json.dumps(requirements, indent=2))

    # Create task_metadata.json for phase_config.py to read model/thinking settings
    # This file is read by the backend to determine per-phase model and thinking levels
    task_metadata = {}
    if task_data.metadata:
        # Copy model-related fields that phase_config.py expects
        # Also include 'mode' for Quick Mode prompt selection and 'requireReviewBeforeCoding' for approval gate
        # Also include selectedSkills so agent_service.py can inject skill context
        model_fields = [
            "model",
            "thinkingLevel",
            "isAutoProfile",
            "phaseModels",
            "phaseThinking",
            "mode",
            "requireReviewBeforeCoding",
            "selectedSkills",
            "enableRemoteControl",
            "enableDelegation",
            "auto_handover_tfactory",
        ]
        for field in model_fields:
            if field in task_data.metadata:
                task_metadata[field] = task_data.metadata[field]

    # Stamp the soloMode flag so the backend solo-mode resolver picks it up (#281).
    # solo_mode.is_solo_mode_enabled_for_spec() reads task_metadata.json["soloMode"];
    # a per-task override in metadata wins, otherwise fall back to the saved global
    # app setting. Falsy/absent on both -> nothing written -> unchanged (non-solo)
    # behavior. The AIFACTORY_SOLO_MODE env var still overrides this in the resolver.
    solo_mode_enabled = None
    if task_data.metadata and "soloMode" in task_data.metadata:
        solo_mode_enabled = bool(task_data.metadata["soloMode"])
    else:
        try:
            from .settings import load_app_settings

            solo_mode_enabled = bool(load_app_settings().soloMode)
        except Exception:
            solo_mode_enabled = None
    if solo_mode_enabled:
        task_metadata["soloMode"] = True

    if task_metadata:
        (spec_dir / "task_metadata.json").write_text(
            json.dumps(task_metadata, indent=2)
        )

    # Multi-tenancy (#925): record the creating tenant (no-op unless enabled).
    stamp_spec_tenant(spec_dir, resolve_tenant(raw_request))

    task = tasks_module.spec_to_task(project_id, spec_dir)
    # #1466: this is the web UI's create path; it never goes through
    # routes.tasks.create_task, so it audits the same row itself.
    await audit_task_action(
        _access, ACTION_TASK_CREATE, f"{project_id}:{spec_dir.name}", raw_request
    )
    return tasks_module.task_to_dict(task)


@router.post("/{project_id}/tasks/{spec_id}/logs/watch")
async def watch_project_task_logs(
    project_id: str,
    spec_id: str,
    _access: ProjectAccess = Depends(require_project_access("viewer")),
):
    """
    Start watching task logs (stub endpoint for frontend compatibility).

    Note: Log streaming is handled via WebSocket, this endpoint is a no-op
    that prevents 404 errors in the frontend.
    """
    return {"success": True, "message": "Log watching handled via WebSocket"}


@router.post("/{project_id}/tasks/{spec_id}/logs/unwatch")
async def unwatch_project_task_logs(
    project_id: str,
    spec_id: str,
    _access: ProjectAccess = Depends(require_project_access("viewer")),
):
    """
    Stop watching task logs (stub endpoint for frontend compatibility).

    Note: Log streaming is handled via WebSocket, this endpoint is a no-op
    that prevents 404 errors in the frontend.
    """
    return {"success": True, "message": "Log unwatching handled via WebSocket"}


@router.get("/{project_id}/tasks/{spec_id}/logs")
async def get_project_task_logs(
    project_id: str,
    spec_id: str,
    _access: ProjectAccess = Depends(require_project_access("viewer")),
):
    """Get logs for a task (delegates to tasks router)."""
    from . import tasks as tasks_module

    task_id = f"{project_id}:{spec_id}"
    return await tasks_module.get_task_logs(task_id)


# --------------------------------------------------------------------------
# Task Archive Routes
# --------------------------------------------------------------------------


class ArchiveTasksRequest(BaseModel):
    """Request to archive tasks."""

    taskIds: list[str] = Field(..., description="List of task IDs to archive")
    version: str | None = Field(
        None, description="Version tag for the archive (e.g., 'v1.2.0')"
    )


class UnarchiveTasksRequest(BaseModel):
    """Request to unarchive tasks."""

    taskIds: list[str] = Field(..., description="List of task IDs to unarchive")


async def _busy(service: Any, project_id: str, spec_id: str) -> str | None:
    """Why this task must not be archived now, None when nothing works on it."""
    if await service.is_running_anywhere(f"{project_id}:{spec_id}"):
        return f"Task {spec_id} is running; stop it first"
    if await service.fixer_works(f"{project_id}:{spec_id}"):  # #2491
        return f"Task {spec_id} has a fixer working or its spec being written; try again later"
    return None


@router.post("/{project_id}/tasks/archive")
async def archive_tasks(
    project_id: str,
    request: ArchiveTasksRequest,
    _access: ProjectAccess = Depends(require_project_access("member")),
):
    """Archive completed tasks.

    Adds archivedAt timestamp and optional version to task metadata.
    Archived tasks remain in their spec directories but are hidden from
    the default Kanban view.
    """
    projects = load_projects()

    if project_id not in projects:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Project not found",
        )

    project_path = Path(projects[project_id]["path"])
    specs_dir = project_path / ".aifactory" / "specs"

    from server.services.agent_service import get_agent_service  # noqa: PLC0415
    from server.services.delegation_runner import drop_delegation  # noqa: PLC0415

    archived_count = 0
    errors = []
    unreadable = False

    for task_id in request.taskIds:
        # Task ID format is "project_id:spec_id"
        if ":" in task_id:
            _, spec_id = task_id.split(":", 1)
        else:
            spec_id = task_id

        # Barrier BEFORE the join (#1056). BOTH branches carry request data -
        # the bare-id branch is not safer, it just skips the split.
        try:
            spec_id = safe_spec_component(spec_id)
        except ValueError:
            errors.append("Task not found")
            continue

        spec_dir = specs_dir / spec_id
        if not spec_dir.exists():
            errors.append(f"Task {spec_id} not found")
            continue

        # An archived task must not start from the queue later (#2434).
        service = get_agent_service()
        try:
            await service.remove_queued(f"{project_id}:{spec_id}")
        except Exception:  # noqa: BLE001
            logger.warning("Could not dequeue a task before archiving", exc_info=True)
            errors.append(f"Task {spec_id}: could not check the build queue")
            unreadable = True
            continue
        # Checked after the dequeue: a drain may have started it in between.
        if busy := await _busy(service, project_id, spec_id):
            errors.append(busy)
            continue

        # Update implementation_plan.json with archive metadata
        plan_file = spec_dir / "implementation_plan.json"
        plan = {}
        if plan_file.exists():
            try:
                plan = json.loads(plan_file.read_text())
            except json.JSONDecodeError:
                plan = {}

        # Add archive metadata
        drop_delegation(f"{project_id}:{spec_id}")  # archived: nothing is posted
        plan["archivedAt"] = datetime.now(UTC).isoformat()
        if request.version:
            plan["archivedInVersion"] = request.version

        plan_file.write_text(json.dumps(plan, indent=2))
        archived_count += 1

    if errors and archived_count == 0:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE
            if unreadable
            else status.HTTP_400_BAD_REQUEST,
            detail="; ".join(errors),
        )

    return {
        "success": True,
        "archivedCount": archived_count,
        "errors": errors if errors else None,
    }


@router.post("/{project_id}/tasks/unarchive")
async def unarchive_tasks(
    project_id: str,
    request: UnarchiveTasksRequest,
    _access: ProjectAccess = Depends(require_project_access("member")),
):
    """Unarchive tasks.

    Removes archivedAt and archivedInVersion from task metadata,
    making them visible in the Kanban board again.
    """
    projects = load_projects()

    if project_id not in projects:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Project not found",
        )

    project_path = Path(projects[project_id]["path"])
    specs_dir = project_path / ".aifactory" / "specs"

    unarchived_count = 0
    errors = []

    for task_id in request.taskIds:
        # Task ID format is "project_id:spec_id"
        if ":" in task_id:
            _, spec_id = task_id.split(":", 1)
        else:
            spec_id = task_id

        # Barrier BEFORE the join (#1056). BOTH branches carry request data -
        # the bare-id branch is not safer, it just skips the split.
        try:
            spec_id = safe_spec_component(spec_id)
        except ValueError:
            errors.append("Task not found")
            continue

        spec_dir = specs_dir / spec_id
        if not spec_dir.exists():
            errors.append(f"Task {spec_id} not found")
            continue

        # Update implementation_plan.json to remove archive metadata
        plan_file = spec_dir / "implementation_plan.json"
        if not plan_file.exists():
            errors.append(f"Task {spec_id} has no plan file")
            continue

        try:
            plan = json.loads(plan_file.read_text())
        except json.JSONDecodeError:
            errors.append(f"Task {spec_id} has invalid plan file")
            continue

        # Remove archive metadata
        plan.pop("archivedAt", None)
        plan.pop("archivedInVersion", None)

        plan_file.write_text(json.dumps(plan, indent=2))
        unarchived_count += 1

    if errors and unarchived_count == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="; ".join(errors),
        )

    return {
        "success": True,
        "unarchivedCount": unarchived_count,
        "errors": errors if errors else None,
    }
