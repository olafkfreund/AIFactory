"""The specs an issue already has: one lookup for every way a task is made (#2546)."""

from __future__ import annotations

import contextlib
import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

# Where each writer records the number: from-issue and intake, POST /tasks,
# import, Auto-Fix.
_NUMBERS = (
    ("provenance", "issue_number"),
    ("metadata", "githubIssueNumber"),
    ("githubIssue", "number"),
    ("issue", "number"),
)
# A declared repo first; import and Auto-Fix record only the issue's URL.
_REPOS = (
    ("provenance", "repo"),
    ("githubIssue", "repo"),
    ("githubIssue", "url"),
    ("issue", "url"),
)
# The issue a spec folder is named for: only right after the spec number, as a
# slug may hold "-gh2-" too. gh=github, mr=gitlab, wi=ado.
_MARKER = re.compile(r"\d+-(gh|mr|wi)(\d+)(?:-|$)")
_ISSUE_PAGE = re.compile(r"(?:/-)?/(?:issues|work_items)/\d+/?$")
# A webhook's ``url`` is the API address of the issue, not its page.
_GITHUB_API = re.compile(r"api\.github\.com/repos/|(?<=/)api/v3/repos/", re.I)
# Work item and API addresses that carry no repository path.
_NO_REPO = re.compile(r"/(?:_?workitems|_apis/wit|api/v4/projects)/", re.I)
_PREFIX = re.compile(r"(github|gitlab|azure_devops):", re.I)
# Hosts whose provider is unambiguous; self-hosted hosts derive nothing.
HOST_PROVIDER = {
    "github.com": "github",
    "gitlab.com": "gitlab",
    "dev.azure.com": "azure_devops",
}

Found = dict[int, list[tuple[str, str]]]


def spec_marker(name: str) -> tuple[str, int] | None:
    """``(prefix, issue number)`` of a spec folder name, or None."""
    marker = _MARKER.match(name)
    return (marker[1], int(marker[2])) if marker else None


def issue_specs(project_path: Path) -> Found:
    """``{issue number: [(spec id, repo it records, or "")]}``, by spec id."""
    found: Found = {}
    specs_dir = project_path / ".aifactory" / "specs"
    for d in sorted(specs_dir.iterdir()) if specs_dir.is_dir() else []:
        if not d.is_dir():
            continue
        # A bad file or field hides nothing else: the folder name still counts.
        req: Any = {}
        with contextlib.suppress(OSError, ValueError):
            req = json.loads((d / "requirements.json").read_text())
        numbers: set[int] = set()
        for block, key in _NUMBERS:
            with contextlib.suppress(KeyError, TypeError, ValueError):
                # int or digit string, as as_issue_int takes; True is neither.
                value = str(req[block][key])
                if value.isascii() and value.isdigit():
                    numbers.add(int(value))
        # A recorded number beats the name: a title can look like a marker (#2541).
        if not numbers and (marker := spec_marker(d.name)):
            numbers.add(marker[1])
        repo = ""
        for block, key in _REPOS:
            with contextlib.suppress(KeyError, TypeError):
                if isinstance(value := req[block][key], str) and value:
                    repo = value
                    break
        for number in numbers:
            found.setdefault(number, []).append((d.name, repo))
    return found


def issue_repo(url: str) -> str | None:
    """The repository address in an issue's page URL; None when it names none."""
    repo, page = _ISSUE_PAGE.subn("", url)
    return repo if page else None


def _split_prefix(value: str | None) -> tuple[str, str]:
    """``(provider prefix or "", the rest)``."""
    raw = (value or "").strip()
    if match := _PREFIX.match(raw):
        return match[1].lower(), raw[match.end() :].lstrip()
    return "", raw


def repo_id(
    value: str | None, base: tuple[str, str] = ("", ""), *, fold: bool = True
) -> tuple[str, str]:
    """``(host, path)`` of a repo path or git URL; host is "" for a bare path.

    Without a provider prefix, ``.git``, query or edge slashes, lowercased if
    ``fold``. Azure forms collapse to ``dev.azure.com`` + ``org/project/repo``.
    ``base`` is the project's own ``(host, subpath)``: a self-hosted instance
    under a subpath drops it.
    """
    raw = _split_prefix(value)[1]
    host = ""
    if "://" in raw:
        url = urlparse(raw)
        host, raw = url.hostname or "", url.path
    elif "@" in raw.partition(":")[0]:  # scp-like git@host:owner/repo.git
        user_host, _, raw = raw.partition(":")
        host = user_host.rpartition("@")[2]
    host = host.lower()
    path = re.split(r"[?#]", raw)[0].strip("/").removesuffix(".git")
    path = path.lower() if fold else path  # fold to compare; keep case to store
    if host in {"ssh.dev.azure.com", "vs-ssh.visualstudio.com"}:
        host, path = "dev.azure.com", path.removeprefix("v3/")
    elif host.endswith(".visualstudio.com"):  # org.visualstudio.com/proj/_git/repo
        host, path = "dev.azure.com", f"{host.split('.')[0]}/{path}"
    path = path.replace("/_git/", "/")
    base_host, base_path = base
    if base_path and host == base_host:
        path = path.removeprefix(f"{base_path}/")
    return host, path


def qualified_repo(repo: str | None, hint: str | None) -> str:
    """``repo`` tagged with its provider: its prefix, else its host, else ``hint``."""
    prefix, rest = _split_prefix(repo)
    if not rest:
        return ""
    provider = prefix or HOST_PROVIDER.get(repo_id(rest)[0])
    provider = provider or (hint or "github").strip().lower()
    return rest if provider == "github" else f"{provider}:{rest}"


def repo_form(value: str, *, bare: str = "github") -> tuple[str, str, str]:
    """``(provider, host, path)`` of any repository or issue address, to compare.

    ``bare`` is the provider of an unprefixed path. Provider "" is unknown (a
    self-hosted address); path "" names no repository.
    """
    prefix, rest = _split_prefix(unquote(value))
    if _NO_REPO.search(rest):
        return "", "", ""
    api = "github.com/" if "api.github." in rest.lower() else ""
    host, path = repo_id(_GITHUB_API.sub(api, rest))
    head, _, tail = path.partition("/")
    if not host and head in HOST_PROVIDER:  # github.com/o/r, no scheme
        host, path = head, tail
    path = _ISSUE_PAGE.sub("", path)
    return prefix or HOST_PROVIDER.get(host, "" if host else bare), host, path


def same_repo(one: str, other: str, *, bare: str = "github") -> bool:
    """Whether two forms of repository may name the same one."""
    a, b = repo_form(one, bare=bare), repo_form(other, bare=bare)
    if not (a[2] and b[2]):
        return True  # one names none: it cannot say "another repository"
    if (a[0] and b[0] and a[0] != b[0]) or (a[1] and b[1] and a[1] != b[1]):
        return False
    short, long = sorted((a, b), key=lambda form: len(form[2]))
    if short[2] == long[2]:
        return True
    # Only a bare name, or an instance subpath before a self-hosted path, is extra.
    subpath = not short[1] and long[1] not in ("", *HOST_PROVIDER)
    return long[2].endswith(f"/{short[2]}") and ("/" not in short[2] or subpath)


def specs_of(found: Found, number: int, repo: str | None = None) -> list[str]:
    """Spec ids of one issue, leaving out those of a known other repository."""
    return [
        spec_id
        for spec_id, stored in found.get(number, [])
        if not (repo and stored) or same_repo(stored, repo)
    ]
