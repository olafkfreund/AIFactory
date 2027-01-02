"""Make ``server`` importable for the co-located web-server tests (#903).

These tests import the app as ``from server.routes import execution`` and patch
targets like ``server.routes.gitlab.run_glab_command``. That only resolves when
``apps/web-server`` is on ``sys.path``.

Several test files insert it themselves (``Path(__file__).resolve().parents[1]``),
and the ones that don't used to work by accident: pytest collects files in
alphabetical order, so an earlier file's insert leaked into later ones. Run such
a file on its own and it fails with ``ModuleNotFoundError: No module named
'server'``. Doing it once here makes the import deterministic and independent of
collection order.

Note the directory is ``web-server`` with a hyphen, so there is no importable
``apps.web-server`` package path — ``server.*`` (with this dir on sys.path) is
the only form that works. Patch targets written as ``apps.web-server.server.*``
never resolved; see #903.
"""

from __future__ import annotations

import importlib
import sys
from collections.abc import Iterator
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[3] / "scripts"))
importlib.import_module("temp_home")  # sets HOME (#2388)

WEB_SERVER = Path(__file__).resolve().parents[1]

if str(WEB_SERVER) not in sys.path:
    sys.path.insert(0, str(WEB_SERVER))
# The fixtures below import services that need the backend's ``core``.
sys.path.append(str(WEB_SERVER.parent / "backend"))

# ``tests/`` itself, so ``verdict_helpers`` imports by name from any test file
# rather than each one re-deriving how to unwrap an ``honest_status`` refusal.
# pytest's default ``prepend`` import mode already inserts each test file's own
# directory, but doing it here too means a test module that is imported (rather
# than collected) still resolves it -- and it does not depend on which file
# pytest happened to collect first (#903 again).
TESTS_DIR = Path(__file__).resolve().parent

if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

import pytest  # noqa: E402


@pytest.fixture(autouse=True, scope="session")
def _no_built_frontend() -> Iterator[None]:
    """A local frontend build adds a "/" route; the tests see an unbuilt one."""
    from server import main  # noqa: PLC0415

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(main, "STATIC_DIR", WEB_SERVER / "no-static")
        yield


@pytest.fixture(autouse=True)
def _no_handback_receipt(monkeypatch: pytest.MonkeyPatch) -> None:
    """No DB handback receipt (#1696) unless a test sets one.

    Many tests patch ``store_enabled`` to True; without this the merge gate
    would read the developer's default database.
    """

    async def _none(_spec_dir: object) -> bool:
        return False

    monkeypatch.setattr("server.services.handback_receipt_store.on_record", _none)


@pytest.fixture(autouse=True)
def _no_pr_evidence_write(monkeypatch: pytest.MonkeyPatch) -> None:
    """The verify-evidence PR edit (Factory#1963) must not run a real ``gh``."""
    monkeypatch.setattr(
        "server.services.pr_endgame.write_verify_evidence", lambda *_a, **_k: True
    )


@pytest.fixture(autouse=True)
def _git_baseline_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Isolate git metadata baselines (#1746) from the developer's home dir."""
    monkeypatch.setenv("AIFACTORY_GIT_BASELINE_DIR", str(tmp_path / "git-baselines"))


@pytest.fixture(autouse=True)
def _isolated_project_registry(tmp_path_factory, monkeypatch):
    """Every test gets its own empty project registry DB and projects.json dir (#2157)."""
    # Outside the test's own tmp_path, which some tests assert stays empty.
    data_dir = tmp_path_factory.mktemp("registry")
    monkeypatch.setenv(
        "AIFACTORY_REGISTRY_URL", f"sqlite+aiosqlite:///{data_dir / 'registry.db'}"
    )
    monkeypatch.setenv("AIFACTORY_REGISTRY_CREATE_SCHEMA", "1")
    monkeypatch.setenv("AIFACTORY_REGISTRY_DATA_DIR", str(data_dir))
    store = sys.modules.get("server.project_store")
    if store is not None:
        store.configure()
    yield
    store = sys.modules.get("server.project_store")
    if store is not None:
        store.configure()


@pytest.fixture(autouse=True)
def _fresh_agent_service():
    """Each test gets its own ``AgentService``, built before the test fakes anything.

    The service is cached and reads ``store_enabled()`` once: built under a test
    that fakes it True, it uses a database with no tables, for that test and every
    later one (#2671).
    """
    from server.services.agent_service import get_agent_service  # noqa: PLC0415

    get_agent_service.cache_clear()
    get_agent_service()
    yield
    get_agent_service.cache_clear()
