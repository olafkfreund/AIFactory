"""#2364: a task reports a repository only from the project's records."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

_WEB_SERVER = Path(__file__).resolve().parents[1]
if str(_WEB_SERVER) not in sys.path:
    sys.path.insert(0, str(_WEB_SERVER))

from server.routes.task_service import project_repo  # noqa: E402

_HOSTS = {
    "github": "github.com",
    "gitlab": "gitlab.com",
    "azure_devops": "dev.azure.com",
}


def _record(
    namespace: str | None,
    primary: bool = True,
    status: str = "ok",
    provider: str = "github",
    instance: str | None = None,
) -> dict[str, Any]:
    return {
        "namespace": namespace,
        "primary": primary,
        "status": status,
        "provider": provider,
        "instance": instance or _HOSTS.get(provider, "evil.example"),
    }


def test_free_text_is_never_reported():
    free_text = {
        "settings": {"gitRepo": "o/r", "gitOrg": "o", "gitProject": "r"},
        "gitUrl": "https://github.com/o/r.git",
        "clonedFrom": "https://github.com/o/r.git",
    }
    assert project_repo(free_text) is None
    assert project_repo(free_text, "o/r") is None
    real = free_text | {"repositories": [_record("o/real")]}
    assert project_repo(real) == "o/real"


@pytest.mark.parametrize(
    ("record", "expected"),
    [
        (_record("o/r"), "o/r"),
        (_record("g/p", provider="gitlab"), "gitlab:g/p"),
        (_record("o/p/r", provider="azure_devops"), "azure_devops:o/p/r"),
        (_record("o/r", status="conflict"), None),
        (_record("o/r", status="unresolved", provider="unresolved"), None),
        # an unknown host that a gitProvider setting turned into "github"
        (_record("o/r", instance="evil.example"), None),
    ],
)
def test_only_a_usable_record_is_reported(record, expected):
    assert project_repo({"repositories": [record]}) == expected


def test_issue_repo_counts_only_when_recorded():
    project = {
        "repositories": [
            _record("o/main"),
            _record("o/Lib", primary=False),
            _record("g/p", primary=False, provider="gitlab"),
        ]
    }
    assert project_repo(project, "o/lib") == "o/Lib"
    assert project_repo(project, "github:o/lib") == "o/Lib"
    assert project_repo(project, "GitHub:o/lib") == "o/Lib"
    assert project_repo(project, "gitlab:g/p") == "gitlab:g/p"
    assert project_repo(project, "victim/app") == "o/main"
    assert project_repo(project, "g/p") == "o/main"
