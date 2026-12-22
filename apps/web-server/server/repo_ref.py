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
_AZURE = "dev.azure.com"
_VS_SUFFIX = ".visualstudio.com"
# the SSH hosts of Azure DevOps: the path starts with ``v3``, not with a project
_AZURE_SSH = ("ssh.dev.azure.com", "vs-ssh.visualstudio.com")


@dataclass(frozen=True)
class RepoRef:
    provider: str
    instance: str
    namespace: str
    match_key: str


def _azure_org(host: str, path: str) -> str | None:
    """Organization an Azure DevOps URL names, lower case; ``None`` elsewhere."""
    if host == _AZURE:
        return next((seg.lower() for seg in path.split("/") if seg), None)
    if host.endswith(_VS_SUFFIX) and host not in _AZURE_SSH:
        return host.removesuffix(_VS_SUFFIX)
    return None


def _split(text: str, allow_userinfo: bool) -> tuple[str, str] | None:
    """``(instance, path)`` of an accepted form, or ``None``."""
    scp = None if "://" in text else _SCP_RE.match(text)
    if scp:
        # an SSH user name is not a credential, and this form has no password
        _user, host, path = scp.groups()
        return host.lower(), re.split(r"[?#]", path, maxsplit=1)[0]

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
    if scheme not in _DEFAULT_PORTS or not parsed.hostname:
        return None
    instance = parsed.hostname.lower()
    ssh_git = scheme == "ssh" and parsed.username == "git" and parsed.password is None
    # Azure's own clone URL names the organization before "@": not a credential.
    # Any other name can be a token (https://<token>@github.com/...).
    azure_org = (
        parsed.username is not None
        and parsed.password is None
        and parsed.username.lower() == _azure_org(instance, parsed.path)
    )
    if not (allow_userinfo or "@" not in parsed.netloc or ssh_git or azure_org):
        return None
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


def _canonical_host(instance: str, segments: list[str]) -> tuple[str, list[str]]:
    """Fold the alias hosts of one service into its main host."""
    if instance == "www.github.com":
        instance = "github.com"
    if instance == "api.github.com":
        instance = "github.com"
        if segments[:1] == ["repos"]:
            segments = segments[1:]
    elif segments[:3] == ["api", "v3", "repos"]:
        segments = segments[3:]
    if instance in _AZURE_SSH:
        # the SSH form of dev.azure.com: one repository, one claim
        instance = _AZURE
        if segments[:1] == ["v3"]:
            segments = segments[1:]
    elif instance.endswith(_VS_SUFFIX):
        # the old host of dev.azure.com: the organization is the subdomain
        if segments[:1] and segments[0].lower() == "defaultcollection":
            segments = segments[1:]
        segments = [instance.removesuffix(_VS_SUFFIX), *segments]
        instance = _AZURE

    return instance, segments


def _repo_segments(provider: str, instance: str, segments: list[str]) -> list[str]:
    """The path segments that name the repository, without what follows it."""
    if provider == "azure_devops":
        segments = [seg for seg in segments if seg != "_git"]
    if instance == "github.com":
        # owner/repo: a browser URL continues with /tree/..., /pull/...
        segments = segments[:2]
    if provider in ("gitlab", "unresolved") and "-" in segments:
        # GitLab reserves "-" for its own routes (/-/tree/...)
        segments = segments[: segments.index("-")]
    if segments:
        last = segments[-1]
        while last.lower().endswith(".git"):
            last = last[:-4]
        segments[-1] = last
    return segments


def parse_repo_ref(
    url_or_ref: str | None,
    *,
    provider_hint: str | None = None,
    allow_userinfo: bool = False,
) -> RepoRef | None:
    """Identity of a repository URL, or ``None`` when it is not one.

    Userinfo is refused unless ``allow_userinfo`` (stored clone URLs and git
    remotes), except an SSH user name and Azure's organization before ``@``;
    it never reaches the result either way. Parsing ``https://<instance>/
    <namespace>`` of a result gives the same result (#2332), unless the
    instance has a port.
    """
    text = (url_or_ref or "").strip()
    if not text or text.startswith(("/", ".", "~")) or text.lower().startswith("file:"):
        return None
    split = _split(text, allow_userinfo)
    if split is None:
        return None
    instance, path = split
    segments = [seg for seg in path.split("/") if seg]

    instance, segments = _canonical_host(instance, segments)
    provider = _provider(instance, provider_hint)
    segments = _repo_segments(provider, instance, segments)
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
