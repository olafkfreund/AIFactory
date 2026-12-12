"""Parse a repository URL into the identity a project claims (#2194).

Pure: no I/O, and the raw input is never logged because it may carry a token.
``project_identity.normalize_repo_identity`` stays the source of the legacy
``projects.repo_identity`` value; this module adds the port-aware form.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlsplit

PROVIDERS = ("github", "gitlab", "azure_devops")
ROLES = ("primary", "service", "lib", "docs", "infra")

INSTANCE_MAX = 255
NAMESPACE_MAX = 512
# ``projects.repo_identity`` is 512 wide and derived from the same text, and
# lowercasing can lengthen a string: bound the derived key, not only its parts.
MATCH_KEY_MAX = 512

_DEFAULT_PORTS = {"http": 80, "https": 443, "ssh": 22, "git": 9418}
_SCP_RE = re.compile(r"^([^@/:\s]+)@([^@/:\s]+):(.+)$")
_MIN_SEGMENTS = 2


@dataclass(frozen=True)
class RepoRef:
    provider: str
    instance: str
    namespace: str
    match_key: str


def _split(text: str, allow_userinfo: bool) -> tuple[str, str] | None:
    """``(instance, path)`` of an accepted form, or ``None``."""
    scp = None if "://" in text else _SCP_RE.match(text)
    if scp:
        user, host, path = scp.groups()
        return (host.lower(), path) if user == "git" or allow_userinfo else None

    if "://" not in text:
        first = text.split("/", 1)[0]
        # bare host/path: the first segment must look like a host
        text = f"https://{text}" if "." in first or ":" in first else ""
    try:
        parsed = urlsplit(text)
        port = parsed.port
    except ValueError:
        return None
    scheme = parsed.scheme.lower()
    ssh_git = scheme == "ssh" and parsed.username == "git" and parsed.password is None
    userinfo_ok = allow_userinfo or "@" not in parsed.netloc or ssh_git
    if scheme not in _DEFAULT_PORTS or not parsed.hostname or not userinfo_ok:
        return None
    instance = parsed.hostname.lower()
    if port is not None and port != _DEFAULT_PORTS[scheme]:
        instance = f"{instance}:{port}"
    return instance, parsed.path


def _provider(instance: str, provider_hint: str | None) -> str:
    host = instance.rsplit(":", 1)[0] if ":" in instance else instance
    if host == "github.com":
        return "github"
    if host == "gitlab.com":
        return "gitlab"
    if host == "dev.azure.com" or host.endswith(".visualstudio.com"):
        return "azure_devops"
    return provider_hint if provider_hint in PROVIDERS else "unresolved"


def parse_repo_ref(
    url_or_ref: str | None,
    *,
    provider_hint: str | None = None,
    allow_userinfo: bool = False,
) -> RepoRef | None:
    """Identity of a repository URL, or ``None`` when it is not one.

    Userinfo is refused unless ``allow_userinfo`` (stored clone URLs and git
    remotes); it never reaches the result either way.
    """
    text = (url_or_ref or "").strip()
    if not text or text.startswith(("/", ".", "~")) or text.lower().startswith("file:"):
        return None
    split = _split(text, allow_userinfo)
    if split is None:
        return None
    instance, path = split
    segments = [seg for seg in path.split("/") if seg]

    if instance == "api.github.com":
        instance = "github.com"
        if segments[:1] == ["repos"]:
            segments = segments[1:]
    elif segments[:3] == ["api", "v3", "repos"]:
        segments = segments[3:]
    if instance == "ssh.dev.azure.com":
        # the SSH form of dev.azure.com: one repository, one claim
        instance = "dev.azure.com"
        if segments[:1] == ["v3"]:
            segments = segments[1:]

    provider = _provider(instance, provider_hint)
    if provider == "azure_devops":
        segments = [seg for seg in segments if seg != "_git"]
    if segments:
        segments[-1] = segments[-1].removesuffix(".git")
    segments = [seg for seg in segments if seg]
    namespace = "/".join(segments)
    match_key = f"{instance}/{namespace.lower()}"
    if (
        len(segments) < _MIN_SEGMENTS
        or len(namespace) > NAMESPACE_MAX
        or len(instance) > INSTANCE_MAX
        or len(match_key) > MATCH_KEY_MAX
    ):
        return None
    return RepoRef(
        provider=provider,
        instance=instance,
        namespace=namespace,
        match_key=match_key,
    )
