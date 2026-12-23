"""Give the test process its own home folder (#2388).

Imported by the conftest of each test tree before any product module: many of
those fix their paths under ``Path.home()`` when they are imported, so a fixture
would be too late.
"""

import atexit
import os
import shutil
import tempfile
from pathlib import Path

REAL_HOME = str(Path.home())
HOME = tempfile.mkdtemp(prefix="aifactory-test-home-")
_OWNER = os.getpid()


@atexit.register
def _remove() -> None:
    # A forked child inherits this handler, and the folder is not its own.
    if os.getpid() == _OWNER:
        shutil.rmtree(HOME, ignore_errors=True)


for _name in (
    "XDG_CONFIG_HOME",
    "XDG_DATA_HOME",
    "XDG_STATE_HOME",
    "XDG_CACHE_HOME",
    "CLAUDE_CONFIG_DIR",
    "CODEX_HOME",
    "GH_CONFIG_DIR",
    "DEBUG_LOG_FILE",
):
    os.environ.pop(_name, None)

# Any setting of ours that points into the real home.
for _name, _value in list(os.environ.items()):
    if REAL_HOME in _value and (
        _name.startswith(("AIFACTORY_", "APP_", "FACTORY_", "GRAPHITI_"))
        or _name == "PROJECT_WORKSPACE_ROOT"
    ):
        del os.environ[_name]

# Empty, not removed: a `.env` file would fill them again. Empty means the default
# under the home folder. Only the Postgres URL of the CI jobs is kept.
if not os.environ.get("DATABASE_URL", "").startswith("postgres"):
    os.environ["DATABASE_URL"] = ""
os.environ["APP_PROJECTS_DATA_DIR"] = ""
os.environ["APP_DATABASE_URL"] = ""

os.environ["HOME"] = os.environ["USERPROFILE"] = HOME
