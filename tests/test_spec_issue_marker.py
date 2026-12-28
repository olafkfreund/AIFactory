"""#2542 — issue import takes a spec for an issue only by its own marker."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

_WEB_SERVER = Path(__file__).parent.parent / "apps" / "web-server"
if str(_WEB_SERVER) not in sys.path:
    sys.path.insert(0, str(_WEB_SERVER))

SPECS = (".aifactory", "specs")


def _spec(root, name):
    root.joinpath(*SPECS, name).mkdir(parents=True)


@pytest.mark.asyncio
async def test_import_is_not_fooled_by_a_marker_inside_a_slug(tmp_path, monkeypatch):
    # Importable only after the sys.path insert above.
    from server.routes import github

    _spec(tmp_path, "001-gh7-bump-3-gh2-actions")
    _spec(tmp_path, "001-gh23-other")  # issue 23 is not issue 2
    issue = {"number": 2, "title": "Two", "body": "b", "labels": []}
    monkeypatch.setattr(github, "_resolve_project_path", lambda _p: tmp_path)
    monkeypatch.setattr(
        github,
        "run_gh_command",
        lambda *a, **k: {"success": True, "output": json.dumps(issue)},
    )

    for skipped in (False, True):  # a second import finds its own spec
        result = await github.import_github_issues(
            "p1", github.ImportIssuesRequest(issueNumbers=[2])
        )
        [item] = result["data"]["issues"]
        assert item["specId"] == "002-gh2-two"
        assert item.get("skipped", False) is skipped
