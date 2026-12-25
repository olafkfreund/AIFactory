"""#964: send_pr_attach POSTs the opened PR to TFactory so the verify verdict
posts back (the verifying handoff was sent before the PR existed)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pfactory.tfactory_client as tc
import pytest


@pytest.mark.asyncio
async def test_pr_attach_posts_to_the_spec_pr_route(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TFACTORY_PROJECT_ID", "demo")
    monkeypatch.setattr(
        tc, "tfactory_config", lambda: {"base_url": "http://tf", "token": "tok"}
    )
    seen: dict[str, Any] = {}

    async def fake_poster(
        url: str, payload: dict[str, Any], headers: dict[str, Any]
    ) -> dict[str, Any]:
        seen.update(url=url, payload=payload, headers=headers)
        return {"ok": True, "status": 200}

    out = await tc.send_pr_attach(
        Path("spec"),
        "048-feat",
        383,
        "olafkfreund/aifactory-demo",
        poster=fake_poster,
    )
    assert out["sent"] is True
    assert seen["url"] == "http://tf/api/specs/demo/048-feat/pr"
    assert seen["payload"] == {
        "pr_number": 383,
        "repo_slug": "olafkfreund/aifactory-demo",
    }
    assert seen["headers"]["Authorization"] == "Bearer tok"


@pytest.mark.asyncio
async def test_pr_attach_not_configured_without_base_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(tc, "tfactory_config", lambda: {"base_url": "", "token": ""})
    out = await tc.send_pr_attach(Path("spec"), "048-feat", 1, None)
    assert out == {"sent": False, "reason": "not_configured"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("marker", "env", "project"),
    [
        ({"sent": True, "tfactory_project_id": "2b2e"}, "demo", "2b2e"),
        ({"sent": False, "tfactory_project_id": "2b2e"}, "demo", "demo"),
        (None, "demo", "demo"),
        (None, None, "myproj"),
        ({"sent": True, "tfactory_project_id": "."}, "demo", "demo"),
        ({"sent": True, "tfactory_project_id": ".."}, "demo", "demo"),
    ],
)
async def test_pr_attach_prefers_the_recorded_project(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    marker: dict[str, Any] | None,
    env: str | None,
    project: str,
) -> None:
    """#2450: the PR goes to the project TFactory recorded for the hand-over."""
    if env is None:
        monkeypatch.delenv("TFACTORY_PROJECT_ID", raising=False)
    else:
        monkeypatch.setenv("TFACTORY_PROJECT_ID", env)
    monkeypatch.setattr(tc, "tfactory_config", lambda: {"base_url": "http://tf"})
    spec_dir = tmp_path / "myproj" / ".aifactory" / "specs" / "048-feat"
    spec_dir.mkdir(parents=True)
    if marker is not None:
        (spec_dir / "tfactory_handoff.json").write_text(json.dumps(marker))
    urls: list[str] = []

    async def fake_poster(
        url: str, _payload: dict[str, Any], _headers: dict[str, Any]
    ) -> dict[str, Any]:
        urls.append(url)
        return {"ok": True, "status": 200}

    await tc.send_pr_attach(spec_dir, "048-feat", 1, None, poster=fake_poster)
    assert urls == [f"http://tf/api/specs/{project}/048-feat/pr"]
    # The hand-over is where the record comes from, so it keeps the override.
    payload = tc.build_ingest_payload(spec_dir, "048-feat", contract=None)
    assert payload["project_id"] == (env or "myproj")


@pytest.mark.parametrize("unusable", [".", ".."])
def test_task_calls_ignore_a_dot_project_record(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, unusable: str
) -> None:
    """#2450: "." and ".." are not project ids."""
    monkeypatch.setenv("TFACTORY_PROJECT_ID", "demo")
    monkeypatch.setattr(tc, "tfactory_config", lambda: {"base_url": "http://tf"})
    marker = {"sent": True, "tfactory_project_id": unusable}
    (tmp_path / "tfactory_handoff.json").write_text(json.dumps(marker))
    request = tc._task_request(tmp_path, "048-feat")
    assert request is not None
    assert (request[1], request[3]) == ("", "demo")
