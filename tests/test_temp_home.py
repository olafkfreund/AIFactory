"""The tests never use the real home folder (#2388)."""

import json
import os
import subprocess
import sys
from pathlib import Path

_ROOT = Path(__file__).parent.parent


def test_this_tree_uses_the_temporary_home():
    # Not a plain import: that would make this pass by itself.
    assert "temp_home" in sys.modules
    temp_home = sys.modules["temp_home"]
    assert Path.home() == Path(temp_home.HOME)
    assert Path.home() != Path(temp_home.REAL_HOME)


def _child(code: str, home: Path, **env: str) -> dict:
    """Import ``temp_home`` in a fresh process whose real home is ``home``."""
    base = {"PATH": os.environ["PATH"], "HOME": str(home)}
    out = subprocess.run(
        [sys.executable, "-c", f"import json, os, temp_home\n{code}"],
        cwd=_ROOT,
        env=base | env,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return json.loads(out)


def test_settings_that_point_into_the_real_home_are_dropped(tmp_path):
    env = {
        "DATABASE_URL": f"sqlite+aiosqlite:///{tmp_path}/.aifactory/data.db",
        "APP_SKILLS_PATH": f"{tmp_path}/skills",
        "CODEX_HOME": "/elsewhere",
        "APP_DISABLE_AUTH": "true",
    }
    seen = _child("print(json.dumps(dict(os.environ)))", tmp_path, **env)
    assert not {"DATABASE_URL", "APP_SKILLS_PATH", "CODEX_HOME"} & seen.keys()
    assert seen["APP_DISABLE_AUTH"] == "true"
    assert not [v for v in seen.values() if str(tmp_path) in v]


def test_a_postgres_url_is_kept(tmp_path):
    url = "postgresql+asyncpg://localhost/test"
    seen = _child("print(json.dumps(dict(os.environ)))", tmp_path, DATABASE_URL=url)
    assert seen["DATABASE_URL"] == url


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
