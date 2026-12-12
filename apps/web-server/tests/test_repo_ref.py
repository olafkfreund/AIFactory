"""parse_repo_ref: accepted forms, rejections and the claim key (#2194)."""

from __future__ import annotations

import dataclasses

import pytest
from server.project_identity import normalize_repo_identity
from server.repo_ref import PROVIDERS, ROLES, RepoRef, parse_repo_ref


_GH = ("github", "github.com", "Acme/Widgets")
_AZ = ("azure_devops", "dev.azure.com", "org/proj/repo")


@pytest.mark.parametrize(
    ("url", "provider", "instance", "namespace"),
    [
        ("https://github.com/Acme/Widgets.git", "github", "github.com", "Acme/Widgets"),
        ("http://github.com/acme/widgets/", "github", "github.com", "acme/widgets"),
        ("git://github.com/acme/widgets.git", "github", "github.com", "acme/widgets"),
        (
            "ssh://git@github.com/acme/widgets.git",
            "github",
            "github.com",
            "acme/widgets",
        ),
        (
            "ssh://git@github.com:22/acme/widgets",
            "github",
            "github.com",
            "acme/widgets",
        ),
        ("git@github.com:acme/widgets.git", "github", "github.com", "acme/widgets"),
        ("github.com/acme/widgets", "github", "github.com", "acme/widgets"),
        (
            "https://api.github.com/repos/acme/widgets",
            "github",
            "github.com",
            "acme/widgets",
        ),
        (
            "https://ghe.example.com/api/v3/repos/acme/widgets",
            "unresolved",
            "ghe.example.com",
            "acme/widgets",
        ),
        (
            "https://gitlab.com/grp/sub/deep/repo.git",
            "gitlab",
            "gitlab.com",
            "grp/sub/deep/repo",
        ),
        (
            "https://git.example.com:8443/gitlab/grp/sub/repo.git",
            "unresolved",
            "git.example.com:8443",
            "gitlab/grp/sub/repo",
        ),
        (
            "git.example.com:8443/grp/repo",
            "unresolved",
            "git.example.com:8443",
            "grp/repo",
        ),
        (
            "https://git.example.com:443/grp/repo",
            "unresolved",
            "git.example.com",
            "grp/repo",
        ),
        (
            "https://dev.azure.com/org/proj/_git/repo",
            "azure_devops",
            "dev.azure.com",
            "org/proj/repo",
        ),
        (
            "git@ssh.dev.azure.com:v3/org/proj/repo",
            "azure_devops",
            "dev.azure.com",
            "org/proj/repo",
        ),
        (
            "https://org.visualstudio.com/proj/_git/repo",
            "azure_devops",
            "dev.azure.com",
            "org/proj/repo",
        ),
        # one repository, one identity (#2332)
        ("https://github.com/Acme/Widgets/tree/main", *_GH),
        ("https://github.com/Acme/Widgets/pull/3", *_GH),
        ("https://www.github.com/Acme/Widgets", *_GH),
        ("https://github.com/Acme/Widgets.GIT", *_GH),
        ("https://github.com/Acme/Widgets.git.git", *_GH),
        (
            "git@github.com:acme/widgets.git?ref=main",
            "github",
            "github.com",
            "acme/widgets",
        ),
        (
            "git@github.com:acme/widgets.git#readme",
            "github",
            "github.com",
            "acme/widgets",
        ),
        ("org-123@github.com:org/repo.git", "github", "github.com", "org/repo"),
        ("deploy@github.com:acme/widgets", "github", "github.com", "acme/widgets"),
        (
            "https://gitlab.com/grp/sub/repo/-/tree/main",
            "gitlab",
            "gitlab.com",
            "grp/sub/repo",
        ),
        (
            "https://git.example.com/grp/repo/-/merge_requests/2",
            "unresolved",
            "git.example.com",
            "grp/repo",
        ),
        ("https://org.visualstudio.com/DefaultCollection/proj/_git/repo", *_AZ),
        ("https://Org@dev.azure.com/org/proj/_git/repo", *_AZ),
        ("https://org@org.visualstudio.com/proj/_git/repo", *_AZ),
    ],
)
def test_accepted_forms(url: str, provider: str, instance: str, namespace: str) -> None:
    ref = parse_repo_ref(url)
    assert ref == RepoRef(
        provider, instance, namespace, f"{instance}/{namespace.lower()}"
    )


@pytest.mark.parametrize(
    "url",
    [
        None,
        "",
        "   ",
        "/srv/repos/widgets",
        "./widgets",
        "../acme/widgets",
        "~/code/widgets",
        "file:///srv/repos/acme/widgets",
        "https://user:secret@github.com/acme/widgets",
        "https://token@github.com/acme/widgets",
        "ssh://deploy@github.com/acme/widgets",
        "ssh://git:secret@github.com/acme/widgets",
        "user:secret@github.com/acme/widgets",
        "org-123:pw@github.com:org/repo.git",
        "https://org:pw@dev.azure.com/org/proj/_git/repo",
        "https://other@dev.azure.com/org/proj/_git/repo",
        "https://org@github.com/org/repo",
        "https://github.com/acme",
        "https://github.com/",
        "github.com",
        "acme/widgets",
        "ftp://github.com/acme/widgets",
        "https://github.com:notaport/acme/widgets",
        "https://github.com/acme/" + "w" * 512,
        "https://" + "h" * 252 + ".com/acme/widgets",
    ],
)
def test_rejected(url: str | None) -> None:
    assert parse_repo_ref(url) is None


def test_legacy_azure_ssh_host_is_not_an_organization() -> None:
    ref = parse_repo_ref(
        "org@vs-ssh.visualstudio.com:v3/org/proj/repo", allow_userinfo=True
    )
    assert ref == RepoRef(*_AZ, "dev.azure.com/org/proj/repo")


def test_a_self_hosted_server_marked_github_is_not_cut() -> None:
    ref = parse_repo_ref("https://git.example.com/pre/org/repo", provider_hint="github")
    assert ref is not None and ref.namespace == "pre/org/repo"


def test_the_ssh_user_name_is_not_stored() -> None:
    ref = parse_repo_ref("org-123@github.com:org/repo.git")
    assert ref is not None and ref == parse_repo_ref("git@github.com:org/repo.git")
    for value in dataclasses.astuple(ref):
        assert "org-123" not in value and "@" not in value


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/Acme/Widgets/tree/main",
        "https://github.com/Acme/Widgets.git.git",
        "https://gitlab.com/grp/sub/deep/repo.git",
        "https://gitlab.com/grp/sub/repo/-/tree/main",
        "https://git.example.com/grp/repo/-/merge_requests/2",
        "https://org.visualstudio.com/DefaultCollection/proj/_git/repo",
        "git@ssh.dev.azure.com:v3/org/proj/repo",
        "org-123@github.com:org/repo.git",
    ],
)
def test_a_second_parse_changes_nothing(url: str) -> None:
    ref = parse_repo_ref(url)
    assert ref is not None
    again = parse_repo_ref(
        f"https://{ref.instance}/{ref.namespace}", provider_hint=ref.provider
    )
    assert again == ref


def test_match_key_folds_case_and_namespace_keeps_it() -> None:
    upper = parse_repo_ref("https://GitHub.com/Acme/Widgets")
    lower = parse_repo_ref("git@github.com:acme/widgets.git")
    assert upper is not None and lower is not None
    assert upper.namespace == "Acme/Widgets"
    assert upper.match_key == lower.match_key == "github.com/acme/widgets"


def test_port_makes_a_different_claim() -> None:
    with_port = parse_repo_ref("https://git.example.com:8443/grp/repo.git")
    without = parse_repo_ref("https://git.example.com/grp/repo.git")
    assert with_port is not None and without is not None
    assert with_port.match_key != without.match_key


def test_provider_hint_only_for_unknown_hosts() -> None:
    hinted = parse_repo_ref("https://git.example.com/grp/repo", provider_hint="gitlab")
    assert hinted is not None and hinted.provider == "gitlab"
    bogus = parse_repo_ref("https://git.example.com/grp/repo", provider_hint="svn")
    assert bogus is not None and bogus.provider == "unresolved"
    known = parse_repo_ref("https://github.com/acme/widgets", provider_hint="gitlab")
    assert known is not None and known.provider == "github"


@pytest.mark.parametrize(
    "url",
    [
        "https://user:s3cret-token@github.com/acme/widgets.git",
        "https://s3cret-token@git.example.com:8443/acme/widgets",
        "ssh://deploy:s3cret-token@github.com/acme/widgets",
        "deploy@github.com:acme/widgets",
        "user:s3cret-token@github.com/acme/widgets",
    ],
)
def test_allow_userinfo_drops_it(url: str) -> None:
    ref = parse_repo_ref(url, allow_userinfo=True)
    assert ref is not None
    assert ref.namespace == "acme/widgets"
    for value in dataclasses.astuple(ref):
        assert "s3cret" not in value
        assert "user" not in value
        assert "deploy" not in value
        assert "@" not in value


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/Acme/Widgets.git",
        "git@github.com:acme/widgets.git",
        "ssh://git@github.com/acme/widgets",
        "https://git.example.com:8443/grp/sub/repo.git",
        "https://dev.azure.com/org/proj/_git/repo",
        "/srv/repos/widgets",
        "file:///srv/repos/widgets",
    ],
)
def test_normalize_repo_identity_is_unchanged(url: str) -> None:
    expected = {
        "https://github.com/Acme/Widgets.git": "github.com/acme/widgets",
        "git@github.com:acme/widgets.git": "github.com/acme/widgets",
        "ssh://git@github.com/acme/widgets": "github.com/acme/widgets",
        "https://git.example.com:8443/grp/sub/repo.git": "git.example.com/grp/sub/repo",
        "https://dev.azure.com/org/proj/_git/repo": "dev.azure.com/org/proj/_git/repo",
        "/srv/repos/widgets": None,
        "file:///srv/repos/widgets": None,
    }
    assert normalize_repo_identity(url) == expected[url]


def test_constants() -> None:
    assert PROVIDERS == ("github", "gitlab", "azure_devops")
    assert ROLES == ("primary", "service", "lib", "docs", "infra")


def test_the_derived_key_fits_the_columns_it_is_stored_in():
    """`match_key` and the legacy identity derived from it are 512 wide."""
    fits = "o/" + "r" * 499  # github.com/ + 501 = 512
    assert len(parse_repo_ref(f"https://github.com/{fits}").match_key) == 512
    assert parse_repo_ref(f"https://github.com/{fits}r") is None
    # lowercasing can lengthen: the key is measured, not the input
    growing = "o/" + "\u0130" * 300
    assert len(growing) <= 512 < len(f"github.com/{growing.lower()}")
    assert parse_repo_ref(f"https://github.com/{growing}") is None
