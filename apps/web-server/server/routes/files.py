"""
File browser and editor routes.

Handles file operations for the Monaco editor:
- Directory listing
- File read/write
- File search
- Git diff viewing
"""

import asyncio
import logging
import mimetypes
import re
import subprocess
import urllib.parse
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from server.auth import (
    _acw_principal,
    _is_legacy_api_token,
    _try_decode_jwt,
    _warn_legacy_api_token_once,
)
from server.database.engine import get_db
from server.error_ref import client_error
from server.pty.access import project_id_for_path
from server.services.argv_safety import (
    assert_not_option,
    assert_safe_git_ref,
    bounded_count,
)
from server.services.http_verdict import honest_status
from server.specpath import browse_roots, registered_project_roots, within_roots
from server.utils.subprocess_env import child_env

from ..config import get_settings
from .project_authz import (
    accessible_project_ids,
    guarded_by,
    require_deployment_admin,
    require_project_access,
    require_project_role,
)

logger = logging.getLogger(__name__)

router = APIRouter()


def _reject_secret_file(path: Path) -> None:
    # .git/config can hold a remote's token
    if ".git" in path.parts or path.name == ".env" or path.name.startswith(".env."):
        raise HTTPException(status_code=404, detail="File not found")


# --------------------------------------------------------------------------
# Models
# --------------------------------------------------------------------------


class FileEntry(BaseModel):
    """Single file or directory entry."""

    name: str
    path: str
    type: Literal["file", "directory"]
    size: int = 0
    modified: str
    extension: str | None = None
    language: str | None = None


class DirectoryListing(BaseModel):
    """Directory listing response."""

    path: str
    entries: list[FileEntry]
    parent: str | None = None


class FileContent(BaseModel):
    """File content response."""

    path: str
    content: str
    size: int
    modified: str
    language: str | None = None
    encoding: str = "utf-8"


class FileWrite(BaseModel):
    """File write request."""

    content: str


class SearchResult(BaseModel):
    """Search result entry."""

    path: str
    line: int
    column: int
    content: str
    match: str


class SearchResponse(BaseModel):
    """Search response."""

    query: str
    results: list[SearchResult]
    total: int
    truncated: bool = False


class GitDiff(BaseModel):
    """Git diff response."""

    path: str
    original: str
    modified: str
    status: Literal["added", "modified", "deleted", "renamed"]


# --------------------------------------------------------------------------
# Helper Functions
# --------------------------------------------------------------------------


LANGUAGE_MAP = {
    ".py": "python",
    ".js": "javascript",
    ".jsx": "javascriptreact",
    ".ts": "typescript",
    ".tsx": "typescriptreact",
    ".json": "json",
    ".md": "markdown",
    ".html": "html",
    ".css": "css",
    ".scss": "scss",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".toml": "toml",
    ".sh": "shell",
    ".bash": "shell",
    ".sql": "sql",
    ".go": "go",
    ".rs": "rust",
    ".java": "java",
    ".c": "c",
    ".cpp": "cpp",
    ".h": "c",
    ".hpp": "cpp",
    ".rb": "ruby",
    ".php": "php",
    ".swift": "swift",
    ".kt": "kotlin",
    ".xml": "xml",
    ".svg": "xml",
    ".vue": "vue",
    ".svelte": "svelte",
}


def _is_app_internal_path(resolved_path: Path) -> bool:
    """Block access to the AIFactory application directory itself.

    Exception: .aifactory/ subtrees (specs, worktrees) are user data and
    must stay reachable when the target project IS AIFactory (dogfooding).
    """
    settings = get_settings()
    app_root = Path(settings.BACKEND_PATH).resolve().parent.parent  # AIFactory root
    try:
        rel = resolved_path.resolve().relative_to(app_root)
    except ValueError:
        return False
    if rel.parts and rel.parts[0] == ".aifactory":
        return False
    return True


def detect_language(path: str) -> str | None:
    """Detect programming language from file extension."""
    ext = Path(path).suffix.lower()
    return LANGUAGE_MAP.get(ext)


def is_binary_file(path: Path) -> bool:
    """Check if a file is binary (not text)."""
    try:
        with open(path, "rb") as f:
            chunk = f.read(8192)
            if b"\x00" in chunk:
                return True
            # Check for high ratio of non-text characters
            text_chars = bytearray({7, 8, 9, 10, 12, 13, 27} | set(range(0x20, 0x100)))
            non_text = sum(1 for b in chunk if b not in text_chars)
            return non_text > len(chunk) * 0.3
    except Exception:
        return True


def resolve_path(project_id: str, relative_path: str) -> Path:
    """Resolve a relative path within a project, with security checks."""
    from server.project_registry import (
        load_projects,  # Local import to avoid circular dependency
    )

    projects = load_projects()

    if project_id not in projects:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Project not found",
        )

    project_path = Path(projects[project_id]["path"]).resolve()

    # Handle empty path as project root
    if not relative_path or relative_path == ".":
        return project_path

    # Join, resolve and confine in one step. Joining and resolving OUTSIDE the
    # containment check is what makes `../../etc/passwd` interesting: the
    # resolved-but-unchecked path is a live value for as long as it exists.
    target = within_roots(
        project_path / relative_path, [project_path], "project directory"
    )
    if project_id_for_path(str(target)) != project_id:
        raise HTTPException(status_code=404, detail="Project not found")
    return target


# --------------------------------------------------------------------------
# Path containment for the absolute-path direct routes (epic #318 / #320)
# --------------------------------------------------------------------------


# ``_registered_project_roots`` / ``_browse_roots`` used to live here. They
# moved to ``server.specpath`` (#1278) because the add-project, git, terminal
# and worktree routes need the same tiers, and a second copy of a root set is
# a second thing to forget to update. Imported above under their public names.


# ``_within_roots`` moved to ``server.specpath.within_roots`` alongside the root
# tiers (#1278) so the git, terminal and worktree routes raise the same 403 with
# the same wording. Call sites below call it directly rather than through a
# module-level alias: an alias is one more indirection for the taint analysis to
# see through, and the barrier registration is the whole point of the helper.


# --------------------------------------------------------------------------
# Routes
# --------------------------------------------------------------------------


# --------------------------------------------------------------------------
# Project Discovery Routes (for adding new projects)
# --------------------------------------------------------------------------


class DiscoveredProject(BaseModel):
    """A discovered project folder."""

    name: str
    path: str
    has_git: bool = False
    has_package_json: bool = False
    has_requirements: bool = False
    has_magestic_ai: bool = False
    has_claude_md: bool = False


_DB_DEP = Depends(get_db)


async def _invisible_project_filter(
    request: Request | None, db: AsyncSession | None, target_path: Path
) -> set[str]:
    """Enforce viewer role if ``target_path`` is inside a registered project,
    and return invisible project IDs to filter out of directory listings."""
    if request is None or not isinstance(db, AsyncSession):
        raise HTTPException(status_code=401, detail="Authentication required")
    pid = project_id_for_path(str(target_path))
    if pid:
        await require_project_role(
            getattr(request.state, "user", None), pid, "viewer", db
        )
    else:
        await require_deployment_admin(request, db)
    from server.project_registry import aload_projects  # noqa: PLC0415

    projects = await aload_projects()
    visible = await accessible_project_ids(request, db, "viewer")
    return set(projects) - visible


@router.get("/discover")
@guarded_by(accessible_project_ids, require_project_role)
@honest_status
async def discover_projects(
    base_path: str = Query(..., description="Base directory to scan for projects"),
    max_depth: int = Query(
        1, description="How deep to scan (1 = direct children only)"
    ),
    request: Request = None,  # type: ignore[assignment]
    db: AsyncSession = _DB_DEP,
):
    """
    Discover potential project folders in a directory.
    Returns folders that look like projects (have .git, package.json, etc).
    """
    # Containment (#320): only scan within browsable roots — no system dirs.
    base = within_roots(base_path, browse_roots(), "browsable directories")
    invisible_ids = await _invisible_project_filter(request, db, base)

    if not base.exists():
        return {
            "success": False,
            "error": f"Path does not exist: {base_path}",
            "data": [],
        }

    if not base.is_dir():
        return {
            "success": False,
            "error": f"Path is not a directory: {base_path}",
            "data": [],
        }

    projects = []

    def scan_directory(dir_path: Path, current_depth: int):
        if current_depth > max_depth:
            return

        try:
            for entry in sorted(dir_path.iterdir(), key=lambda e: e.name.lower()):
                if not entry.is_dir():
                    continue
                if invisible_ids and project_id_for_path(str(entry)) in invisible_ids:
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
                    # Skip the AIFactory app itself
                    if _is_app_internal_path(entry):
                        continue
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
                elif current_depth < max_depth:
                    # Not a project, but scan deeper
                    scan_directory(entry, current_depth + 1)
        except PermissionError:
            pass  # Skip directories we can't read

    scan_directory(base, 1)

    # Return array directly - api-client.ts adds the {success, data} wrapper
    return [p.model_dump() for p in projects]


@router.get("/list")
@guarded_by(accessible_project_ids, require_project_role)
@honest_status
async def list_directory_direct(
    path: str = Query(..., description="Absolute path to directory"),
    show_hidden: bool = Query(False, description="Show hidden files"),
    request: Request = None,  # type: ignore[assignment]
    db: AsyncSession = _DB_DEP,
):
    """List contents of a directory by absolute path."""
    # Containment (#320): only browsable roots (registered projects + home +
    # APP_FILE_BROWSE_ROOTS) may be listed — blocks /etc, /root, /var, etc.
    full_path = within_roots(path, browse_roots(), "browsable directories")
    invisible_ids = await _invisible_project_filter(request, db, full_path)

    if not full_path.exists():
        return {"success": False, "error": "Directory not found", "data": None}

    if not full_path.is_dir():
        return {"success": False, "error": "Path is not a directory", "data": None}

    entries = []
    try:
        for entry in sorted(
            full_path.iterdir(), key=lambda e: (not e.is_dir(), e.name.lower())
        ):
            # Skip hidden files unless requested
            if entry.name.startswith(".") and not show_hidden:
                continue
            if invisible_ids and project_id_for_path(str(entry)) in invisible_ids:
                continue

            try:
                stat = entry.stat()
                file_entry = {
                    "name": entry.name,
                    "path": str(entry),
                    "type": "directory" if entry.is_dir() else "file",
                    "size": stat.st_size if entry.is_file() else 0,
                    "modified": datetime.fromtimestamp(stat.st_mtime, UTC).isoformat(),
                    "extension": entry.suffix.lower() if entry.is_file() else None,
                    "language": detect_language(entry.name)
                    if entry.is_file()
                    else None,
                }
                entries.append(file_entry)
            except (PermissionError, OSError):
                continue  # Skip files we can't access
    except PermissionError:
        return {"success": False, "error": "Permission denied", "data": None}

    parent = str(full_path.parent) if full_path.parent != full_path else None

    # Return raw data - api-client.ts adds {success, data} wrapper
    return {
        "path": str(full_path),
        "entries": entries,
        "parent": parent,
    }


@router.get("/read")
@guarded_by(require_project_role)
@honest_status
async def read_file_direct(
    path: str = Query(..., description="Absolute path to file"),
    request: Request = None,  # type: ignore[assignment]
    db: AsyncSession = _DB_DEP,
):
    """Read file contents by absolute path."""
    # Containment (#320): only files inside a registered project may be read —
    # no expanduser(), so `~`-tricks can't escape. Closes arbitrary host read.
    if request is None or not isinstance(db, AsyncSession):
        raise HTTPException(status_code=401, detail="Authentication required")
    try:
        full_path = within_roots(
            path, registered_project_roots(), "registered project directories"
        )
    except HTTPException:
        raise HTTPException(status_code=404, detail="Project not found") from None
    await require_project_role(
        getattr(request.state, "user", None),
        project_id_for_path(str(full_path)),
        "viewer",
        db,
    )
    _reject_secret_file(full_path)

    if not full_path.exists():
        return {"success": False, "error": "File not found", "data": None}

    if not full_path.is_file():
        return {"success": False, "error": "Path is not a file", "data": None}

    if is_binary_file(full_path):
        return {"success": False, "error": "Cannot read binary file", "data": None}

    # Bytes, not read_text: the editor saves what it got, so CRLF must survive.
    try:
        raw = full_path.read_bytes()
    except PermissionError:
        return {"success": False, "error": "Permission denied", "data": None}
    try:
        content = raw.decode("utf-8")
    except UnicodeDecodeError:
        content = raw.decode("latin-1")

    stat = full_path.stat()

    # Return raw data - api-client.ts adds {success, data} wrapper
    return {
        "path": str(full_path),
        "content": content,
        "size": stat.st_size,
        "modified": datetime.fromtimestamp(stat.st_mtime, UTC).isoformat(),
        "language": detect_language(str(full_path)),
    }


def _set_serve_user(request: Request, user: dict[str, object]) -> bool:
    state = getattr(request, "state", None)
    if state is not None and getattr(state, "user", None) is None:
        state.user = user
    return True


def _validate_serve_token(request: Request, token: str) -> bool:
    """Validate authentication for the /serve endpoint.

    Checks (in order):
    1. Already-authenticated principal on ``request.state.user`` (incl. ``acw_`` keys)
    2. Authorization header (standard Bearer token flow)
    3. ``token`` query param (for rewritten HTML asset URLs)

    Returns True if the request is authenticated.
    """
    settings = get_settings()

    if settings.DISABLE_AUTH:
        return True

    state = getattr(request, "state", None)
    if state is not None and isinstance(getattr(state, "user", None), dict):
        return True

    auth_header = request.headers.get("Authorization")
    header_token = (
        auth_header[7:] if auth_header and auth_header.startswith("Bearer ") else ""
    )
    for candidate in (header_token, token):
        if not candidate:
            continue
        jwt_payload = _try_decode_jwt(candidate)
        if jwt_payload is not None:
            return _set_serve_user(
                request,
                {
                    "id": jwt_payload.get("sub"),
                    "email": jwt_payload.get("email"),
                    "role": jwt_payload.get("role", "user"),
                },
            )
        if _is_legacy_api_token(candidate):
            _warn_legacy_api_token_once()
            return _set_serve_user(
                request,
                {
                    "id": "default",
                    "email": None,
                    "role": "user",
                    "is_service": False,
                    "is_legacy_shared_token": True,
                },
            )

    return False


async def _resolve_serve_acw_token(request: Request, token: str) -> bool:
    """Authenticate an ``acw_`` token for ``/serve`` if not already authenticated."""
    auth_header = request.headers.get("Authorization")
    header_token = (
        auth_header[7:] if auth_header and auth_header.startswith("Bearer ") else ""
    )
    for candidate in (header_token, token):
        if candidate and candidate.startswith("acw_"):
            try:
                from server.mcp_remote.auth import authenticate_rest  # noqa: PLC0415

                key = await authenticate_rest(f"Bearer {candidate}")
                return _set_serve_user(request, _acw_principal(key))
            except Exception:  # noqa: BLE001, S112
                continue
    return False


@router.get("/serve")
@guarded_by(require_project_role)
async def serve_project_file(
    request: Request,
    path: str = Query(..., description="Absolute path to the file to serve"),
    root: str = Query(
        ..., description="Project root directory (for resolving relative URLs)"
    ),
    token: str = Query(default="", description="Bearer token for authentication"),
    db: AsyncSession = _DB_DEP,
):
    """Serve a project file with its correct MIME type.

    For HTML files, rewrites src= and href= attributes so that linked
    CSS/JS/images load through this same endpoint.  External URLs
    (http://, https://, //, data:, #, mailto:) are left untouched.
    """
    # Authenticate: check token from query param or Authorization header
    if not _validate_serve_token(request, token) and not await _resolve_serve_acw_token(
        request, token
    ):
        raise HTTPException(status_code=401, detail="Authentication required")
    # Containment (#320): the attacker-supplied root must itself be a registered
    # project dir, and the file must live inside it. Blocks `&root=/` traversal.
    root_path = within_roots(
        root, registered_project_roots(), "registered project directories"
    )
    file_path = within_roots(path, [root_path], "project root")
    root_project = project_id_for_path(str(root_path))
    target_project = project_id_for_path(str(file_path))
    if not isinstance(db, AsyncSession):
        raise HTTPException(status_code=401, detail="Authentication required")
    await require_project_role(
        getattr(request.state, "user", None), target_project, "viewer", db
    )
    if root_project != target_project:
        raise HTTPException(status_code=404, detail="Project not found")
    if not root_path.is_dir():
        raise HTTPException(status_code=400, detail="Root is not a directory")
    _reject_secret_file(file_path)

    if not file_path.exists() or not file_path.is_file():
        raise HTTPException(status_code=404, detail="File not found")

    # Determine MIME type
    mime_type, _ = mimetypes.guess_type(str(file_path))
    if mime_type is None:
        mime_type = "application/octet-stream"

    # Non-HTML files: serve directly with FileResponse
    if not mime_type.startswith("text/html"):
        return FileResponse(str(file_path), media_type=mime_type)

    # HTML files: rewrite asset URLs so linked resources load correctly
    try:
        html_content = file_path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        html_content = file_path.read_text(encoding="latin-1")

    # Carry the token through to rewritten URLs
    html_dir = file_path.parent

    def _rewrite_url(match: re.Match) -> str:
        attr = match.group(1)  # e.g. src= or href=
        quote = match.group(2)  # quote character (" or ')
        url = match.group(3)  # the URL value

        # Skip external / special URLs
        if url.startswith(
            ("http://", "https://", "//", "data:", "#", "mailto:", "javascript:")
        ):
            return match.group(0)

        # Resolve the URL to an absolute filesystem path
        if url.startswith("/"):
            # Absolute path from project root (e.g., /static/calculator.css)
            resolved = (root_path / url.lstrip("/")).resolve()
        else:
            # Relative path from HTML file's directory
            resolved = (html_dir / url).resolve()

        # Security: must stay within project root
        try:
            resolved.relative_to(root_path)
        except ValueError:
            return match.group(0)  # leave unchanged

        params = urllib.parse.urlencode(
            {
                "path": str(resolved),
                "root": str(root_path),
                "token": token,
            }
        )
        return f"{attr}={quote}/api/files/serve?{params}{quote}"

    # Rewrite src="..." and href="..." (both quote styles)
    rewritten = re.sub(
        r"""(src|href)\s*=\s*(["'])(.*?)\2""",
        _rewrite_url,
        html_content,
    )

    return HTMLResponse(content=rewritten, media_type="text/html")


@router.get("/{project_id}/list", response_model=DirectoryListing)
async def list_directory(
    project_id: str,
    path: str = Query("", description="Relative path within project"),
    show_hidden: bool = Query(False, description="Show hidden files"),
    _access: dict = Depends(require_project_access("viewer")),
):
    """List contents of a directory."""
    full_path = resolve_path(project_id, path)
    _reject_secret_file(full_path)

    if not full_path.exists():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Directory not found",
        )

    if not full_path.is_dir():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Path is not a directory",
        )

    entries = []
    for entry in sorted(
        full_path.iterdir(), key=lambda e: (not e.is_dir(), e.name.lower())
    ):
        if project_id_for_path(str(entry)) != project_id:
            continue
        # Skip hidden files unless requested
        if entry.name.startswith(".") and not show_hidden:
            continue

        stat = entry.stat()
        file_entry = FileEntry(
            name=entry.name,
            path=str(entry.relative_to(resolve_path(project_id, ""))),
            type="directory" if entry.is_dir() else "file",
            size=stat.st_size if entry.is_file() else 0,
            modified=datetime.fromtimestamp(stat.st_mtime, UTC).isoformat(),
            extension=entry.suffix.lower() if entry.is_file() else None,
            language=detect_language(entry.name) if entry.is_file() else None,
        )
        entries.append(file_entry)

    # Calculate parent path
    parent = None
    if path:
        parent_path = Path(path).parent
        parent = str(parent_path) if str(parent_path) != "." else ""

    return DirectoryListing(
        path=path or ".",
        entries=entries,
        parent=parent,
    )


@router.get("/{project_id}/read", response_model=FileContent)
async def read_file(
    project_id: str,
    path: str = Query(..., description="Relative path to file"),
    _access: dict = Depends(require_project_access("viewer")),
):
    """Read file contents."""
    full_path = resolve_path(project_id, path)
    _reject_secret_file(full_path)

    if not full_path.exists():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="File not found",
        )

    if not full_path.is_file():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Path is not a file",
        )

    if is_binary_file(full_path):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot read binary file",
        )

    try:
        content = full_path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        # Try with latin-1 as fallback
        try:
            content = full_path.read_text(encoding="latin-1")
        except Exception:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Unable to decode file",
            )

    stat = full_path.stat()

    return FileContent(
        path=path,
        content=content,
        size=stat.st_size,
        modified=datetime.fromtimestamp(stat.st_mtime, UTC).isoformat(),
        language=detect_language(path),
    )


@router.put("/{project_id}/write")
async def write_file(
    project_id: str,
    path: str = Query(..., description="Relative path to file"),
    file_data: FileWrite = ...,
    _access: dict = Depends(require_project_access("member")),
):
    """Write content to a file."""
    full_path = resolve_path(project_id, path)
    # Containment (#320): never let writes land in .git/ (hooks/config → RCE
    # on the next git operation).
    if ".git" in full_path.parts:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Writing into .git/ is not allowed",
        )
    _reject_secret_file(full_path)

    # Ensure parent directory exists
    full_path.parent.mkdir(parents=True, exist_ok=True)

    try:
        # Writing is always UTF-8, so it would re-encode any other file.
        if full_path.is_file():
            full_path.read_bytes().decode("utf-8")
        full_path.write_text(file_data.content, encoding="utf-8", newline="")
    except UnicodeDecodeError as e:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="File is not UTF-8; saving would change its encoding",
        ) from e
    except Exception as e:
        # An OSError here renders the ABSOLUTE server path it failed on, and
        # this route is reachable by any project member (Factory#718).
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=client_error(logger, "Failed to write file", e),
        ) from e

    return {"success": True, "path": path}


@router.delete("/{project_id}/delete")
async def delete_file(
    project_id: str,
    path: str = Query(..., description="Relative path to file or directory"),
    _access: dict = Depends(require_project_access("admin")),
):
    """Delete a file or directory."""
    full_path = resolve_path(project_id, path)
    from server.project_registry import load_projects  # noqa: PLC0415

    if any(
        pid != project_id
        and project.get("path")
        and full_path in Path(project["path"]).resolve().parents
        for pid, project in load_projects().items()
    ):
        raise HTTPException(status_code=404, detail="Project not found")

    # Containment (#320): never delete inside .git/ (corrupting the repo).
    if ".git" in full_path.parts:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Deleting inside .git/ is not allowed",
        )

    if not full_path.exists():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Path not found",
        )

    try:
        if full_path.is_dir():
            import shutil

            shutil.rmtree(full_path)
        else:
            full_path.unlink()
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=client_error(logger, "Failed to delete", e),
        ) from e

    return {"success": True}


@router.get("/{project_id}/search", response_model=SearchResponse)
async def search_files(
    project_id: str,
    _access: dict = Depends(require_project_access("viewer")),
    query: str = Query(..., description="Search query (literal, case-insensitive)"),
    path: str = Query("", description="Directory to search in"),
    file_pattern: str = Query("*", description="File glob pattern"),
    max_results: int = Query(100, description="Maximum results to return"),
):
    """Search for text in files using ripgrep or fallback."""
    full_path = resolve_path(project_id, path)
    _reject_secret_file(full_path)

    # Security (#323 H5): reject argument injection (a leading '-' turns the
    # positional query/glob into an rg flag, e.g. `--pre=/bin/sh`) and bound the
    # query length.
    #
    # The checks are the same ones this endpoint has always made; they now run
    # through the shared helpers in services/argv_safety.py so every value that
    # reaches the argv below is asserted by a named validator rather than by an
    # ad-hoc condition (#1267).
    #
    # Separately, the query is matched LITERALLY, not as a regex (CodeQL
    # py/regex-injection). ripgrep's engine is linear-time, but the Python
    # fallback below is the path that actually runs in the shipped image (rg is
    # not installed there), and `re` backtracks: a caller-supplied `(a+)+$`
    # would hang the worker. Both paths use fixed-string, case-insensitive
    # matching so they agree.
    try:
        query = assert_not_option(query, "query")
        file_pattern = assert_not_option(file_pattern, "file_pattern")
        max_results = bounded_count(max_results, 10000, "max_results")
        search_root = assert_not_option(str(full_path), "path")
    except ValueError as exc:
        # argv_safety raises InputRejectedError, whose developer-written text
        # client_error hands back verbatim. Any OTHER ValueError reaching here
        # was written by the stdlib and gets a reference id instead.
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=client_error(logger, "Invalid request parameter", exc),
        ) from exc
    if len(query) > 1000:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="query too long",
        )

    if not full_path.exists():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Directory not found",
        )

    results = []
    truncated = False

    # Try ripgrep first
    try:
        cmd = [
            "rg",
            "--json",
            "--fixed-strings",
            "--ignore-case",
            "--max-count",
            str(max_results),
            "--glob",
            file_pattern,
            "--glob",
            "!.env*",
            "--glob",
            "!**/.git/**",
            "--",  # no flags past here — query/path are positional (#323 H5)
            query,
            search_root,
        ]
        proc = subprocess.run(
            cmd, capture_output=True, text=True, timeout=30, env=child_env()
        )

        for line in proc.stdout.strip().split("\n"):
            if not line:
                continue
            try:
                data = __import__("json").loads(line)
                if (
                    data.get("type") == "match"
                    and project_id_for_path(
                        str(Path(data["data"]["path"]["text"]).resolve())
                    )
                    == project_id
                    and not Path(data["data"]["path"]["text"])
                    .resolve()
                    .name.startswith(".env")
                    and ".git" not in Path(data["data"]["path"]["text"]).resolve().parts
                ):
                    match_data = data["data"]
                    results.append(
                        SearchResult(
                            path=str(
                                Path(match_data["path"]["text"]).relative_to(full_path)
                            ),
                            line=match_data["line_number"],
                            column=match_data["submatches"][0]["start"]
                            if match_data.get("submatches")
                            else 0,
                            content=match_data["lines"]["text"].rstrip(),
                            match=match_data["submatches"][0]["match"]["text"]
                            if match_data.get("submatches")
                            else query,
                        )
                    )
            except Exception:
                continue

    except (FileNotFoundError, subprocess.TimeoutExpired):
        # Fallback to Python search
        needle = query.lower()
        for file_path in full_path.rglob(file_pattern):
            if len(results) >= max_results:
                truncated = True
                break

            if (
                file_path.resolve().name == ".env"
                or file_path.resolve().name.startswith(".env.")
                or ".git" in file_path.resolve().parts
                or project_id_for_path(str(file_path.resolve())) != project_id
                or not file_path.is_file()
                or is_binary_file(file_path)
            ):
                continue

            try:
                content = file_path.read_text(encoding="utf-8", errors="ignore")
                for i, line in enumerate(content.split("\n"), 1):
                    column = line.lower().find(needle)
                    if column >= 0:
                        results.append(
                            SearchResult(
                                path=str(file_path.relative_to(full_path)),
                                line=i,
                                column=column,
                                content=line.rstrip(),
                                match=line[column : column + len(query)],
                            )
                        )
                        if len(results) >= max_results:
                            truncated = True
                            break
            except Exception:
                continue

    return SearchResponse(
        query=query,
        results=results,
        total=len(results),
        truncated=truncated,
    )


@router.get("/{project_id}/diff")
async def get_git_diff(
    project_id: str,
    path: str = Query("", description="Path to get diff for (empty for all)"),
    base: str = Query("HEAD", description="Base commit/branch"),
    _access: dict = Depends(require_project_access("viewer")),
):
    """Get git diff for files."""
    project_path = resolve_path(project_id, "")

    if not (project_path / ".git").exists():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Not a git repository",
        )

    # Security (#323 M3): `base` is a ref before `--`; reject a leading '-'
    # (option injection like `--output=...`). `path` goes after `--` so it's
    # always treated as a pathspec, never a flag -- asserted anyway, so the
    # safety of both argv operands is stated by a named validator (#1267).
    try:
        base = assert_safe_git_ref(base, "base")
        path = assert_not_option(path, "path")
        if path:
            resolve_path(project_id, path)
    except ValueError as exc:
        # argv_safety raises InputRejectedError, whose developer-written text
        # client_error hands back verbatim. Any OTHER ValueError reaching here
        # was written by the stdlib and gets a reference id instead.
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=client_error(logger, "Invalid request parameter", exc),
        ) from exc

    try:
        cmd = [
            "git",
            "diff",
            "--no-ext-diff",
            "--no-textconv",
            "--name-status",
            base,
            "--",
        ]
        if path:
            cmd.append(path)

        proc = await asyncio.to_thread(
            subprocess.run,
            cmd,
            cwd=str(project_path),
            capture_output=True,
            text=True,
            timeout=30,
            env=child_env(),
        )

        if proc.returncode != 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Git error: {proc.stderr}",
            )

        diffs = []
        for line in proc.stdout.strip().split("\n"):
            if not line:
                continue
            parts = line.split("\t")
            status_code = parts[0]
            file_path = parts[1] if len(parts) > 1 else ""
            if (
                project_id_for_path(str((project_path / file_path).resolve()))
                != project_id
            ):
                continue

            status_map = {
                "A": "added",
                "M": "modified",
                "D": "deleted",
                "R": "renamed",
            }

            diffs.append(
                {
                    "path": file_path,
                    "status": status_map.get(status_code[0], "modified"),
                }
            )

        return {"base": base, "diffs": diffs}

    except subprocess.TimeoutExpired:
        raise HTTPException(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            detail="Git operation timed out",
        )
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=client_error(logger, "Git operation failed", e),
        ) from e


# --------------------------------------------------------------------------
# Files Insights Router
# --------------------------------------------------------------------------

insights_router = APIRouter()


def _get_project_path(project_id: str) -> Path:
    """Get project path from project ID (delegates to the canonical resolver)."""
    # Import here to avoid circular import.
    from server.project_registry import resolve_project_path

    return resolve_project_path(project_id)


@insights_router.delete(
    "",
    dependencies=[Depends(require_project_access("member"))],
)
async def clear_insights_session(projectId: str):
    """
    Clear current files insights session and create a new one.

    This endpoint:
    - Deletes the current active session (if it exists)
    - Creates a new empty session
    - Sets the new session as active
    - Returns the newly created session data

    Args:
        projectId: The project ID

    Returns:
        Success response with the newly created session data

    Raises:
        HTTPException: 404 if project not found
        HTTPException: 500 if session clearing fails
    """
    try:
        # Get project path (raises 404 if project not found)
        project_path = _get_project_path(projectId)

        # Get insights service
        from ..services.insights_service import get_insights_service

        service = get_insights_service()

        # Clear current session and create new one
        # This deletes the old session and returns the newly created session
        new_session = service.clear_session(project_path, projectId)

        # Return success with new session data (similar to new_insights_session endpoint)
        return {
            "success": True,
            "message": "Files insights session cleared successfully",
            "data": {
                "id": new_session.id,
                "projectId": new_session.project_id,
                "title": new_session.title,
                "messageCount": len(new_session.messages),
                "createdAt": new_session.created_at,
                "updatedAt": new_session.updated_at,
            },
        }
    except HTTPException:
        # Re-raise HTTP exceptions (like 404 from _get_project_path)
        raise
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=client_error(logger, "Failed to clear files insights session", e),
        ) from e
