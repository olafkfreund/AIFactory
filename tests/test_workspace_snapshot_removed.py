"""The workspace snapshot upload is gone (#2540).

It copied the whole project folder, ``.env`` included, to a bucket, and nothing
ever restored it. Installs that still set its settings must keep working.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).parent.parent
_WEB_SERVER = _ROOT / "apps" / "web-server"
if str(_WEB_SERVER) not in sys.path:
    sys.path.insert(0, str(_WEB_SERVER))


from server import config, project_registry
from server.services import agent_emit


@pytest.mark.parametrize(
    "status", ["coding", "review_pending", "completed", "failed", "in_progress"]
)
async def test_status_change_uploads_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, status: str
) -> None:
    bucket = tmp_path / "bucket"
    project = tmp_path / "project"
    project.mkdir()
    (project / ".env").write_text("TOKEN=not-a-real-token")
    monkeypatch.setenv("APP_WORKSPACE_S3_URI_BASE", f"file://{bucket}")
    monkeypatch.setattr(config, "settings", config.Settings())
    monkeypatch.setattr(
        project_registry, "load_projects", lambda: {"p1": {"path": str(project)}}
    )
    sent: list[str] = []

    async def emit(task_id: str, status: str, review_reason: str | None = None) -> None:
        sent.append(status)

    monkeypatch.setattr(agent_emit, "emit_task_status", emit)

    await agent_emit.EmitMixin()._safe_emit_task_status("p1:001-x", status)
    # The upload ran on its own thread: give one the time to write.
    for _ in range(20):
        if bucket.exists():
            break
        await asyncio.sleep(0.02)

    assert sent == [status]
    assert not bucket.exists()


def test_old_settings_still_start(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    old = {
        "APP_WORKSPACE_S3_URI_BASE": "s3://old/workspaces",
        "WORKSPACE_S3_URI_BASE": "s3://old/workspaces",
        "AIFACTORY_S3_ENDPOINT_URL": "http://old.invalid",
        "AIFACTORY_S3_ADDRESSING_STYLE": "path",
    }
    env_file = tmp_path / ".env"
    env_file.write_text("".join(f"{k}={v}\n" for k, v in old.items()))
    for name, value in old.items():
        monkeypatch.setenv(name, value)

    settings = config.Settings(_env_file=str(env_file))

    assert not hasattr(settings, "WORKSPACE_S3_URI_BASE")
