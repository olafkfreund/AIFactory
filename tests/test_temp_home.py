"""The tests never use the real home folder (#2388)."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).parent.parent / "scripts"


def test_this_tree_uses_the_temporary_home():
    # Not a plain import: that would make this pass by itself.
    assert "temp_home" in sys.modules
    temp_home = sys.modules["temp_home"]
    assert Path.home() == Path(temp_home.HOME)
    assert Path.home() != Path(temp_home.REAL_HOME)


def _child(code: str, home: Path, **env: str) -> dict:
    """Import ``temp_home`` in a fresh process whose real home is ``home``."""
    base = {"PATH": os.environ["PATH"], "HOME": str(home), "USERPROFILE": str(home)}
    out = subprocess.run(
        [sys.executable, "-c", f"import json, os, temp_home\n{code}"],
        cwd=_SCRIPTS,
        env=base | env,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return json.loads(out)


@pytest.mark.parametrize("url", ["", "sqlite+aiosqlite:///data.db"])
def test_a_dotenv_file_cannot_bring_a_database_back(tmp_path, url):
    (tmp_path / ".env").write_text("DATABASE_URL=sqlite+aiosqlite:////real/data.db\n")
    seen = _child(
        "from dotenv import load_dotenv\n"
        f"load_dotenv({str(tmp_path / '.env')!r})\n"
        "print(json.dumps(os.environ['DATABASE_URL']))",
        tmp_path,
        **({"DATABASE_URL": url} if url else {}),
    )
    assert seen == ""


def test_settings_that_point_into_the_real_home_are_dropped(tmp_path):
    env = {
        "DATABASE_URL": f"sqlite+aiosqlite:///{tmp_path}/.aifactory/data.db",
        "DEBUG_LOG_FILE": f"{tmp_path}/debug.log",
        "APP_SKILLS_PATH": f"{tmp_path}/skills",
        "CODEX_HOME": "/elsewhere",
        "APP_DISABLE_AUTH": "true",
    }
    seen = _child("print(json.dumps(dict(os.environ)))", tmp_path, **env)
    assert not {"DEBUG_LOG_FILE", "APP_SKILLS_PATH", "CODEX_HOME"} & seen.keys()
    assert seen["DATABASE_URL"] == ""
    assert seen["APP_DISABLE_AUTH"] == "true"
    assert not [v for v in seen.values() if str(tmp_path) in v]


def test_a_postgres_url_is_kept(tmp_path):
    url = "postgresql+asyncpg://localhost/test"
    seen = _child("print(json.dumps(dict(os.environ)))", tmp_path, DATABASE_URL=url)
    assert seen["DATABASE_URL"] == url


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs fork")
def test_only_the_owner_removes_the_folder(tmp_path):
    seen = _child(
        "import sys\n"
        "pid = os.fork()\n"
        "if pid == 0: sys.exit(0)\n"
        "os.waitpid(pid, 0)\n"
        "print(json.dumps([temp_home.HOME, os.path.isdir(temp_home.HOME)]))",
        tmp_path,
    )
    folder, there_after_the_child = seen
    assert there_after_the_child
    assert not Path(folder).exists()
