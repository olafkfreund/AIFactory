"""The web-server tests never use the real home folder (#2388)."""

import sys
from pathlib import Path

import pytest


def test_this_tree_uses_the_temporary_home():
    # Not a plain import: that would make this pass by itself.
    assert "temp_home" in sys.modules
    temp_home = sys.modules["temp_home"]
    assert Path.home() == Path(temp_home.HOME)
    assert Path.home() != Path(temp_home.REAL_HOME)


def test_server_paths_are_under_the_temporary_home():
    from server import paths
    from server.database import engine

    assert paths.AI_FACTORY_DIR.is_relative_to(Path.home())
    # The CI Postgres jobs set their own.
    if not engine.DATABASE_URL.startswith("postgres"):
        assert str(Path.home()) in engine.DATABASE_URL


def test_a_dotenv_file_does_not_lead_back(tmp_path, monkeypatch: pytest.MonkeyPatch):
    from server.config import Settings

    (tmp_path / ".env").write_text(
        "APP_PROJECTS_DATA_DIR=/real/data\n"
        "APP_DATABASE_URL=sqlite+aiosqlite:////real/data.db\n"
    )
    monkeypatch.chdir(tmp_path)

    settings = Settings()

    assert Path(settings.PROJECTS_DATA_DIR).is_relative_to(Path.home())
    assert str(Path.home()) in settings.DATABASE_URL
