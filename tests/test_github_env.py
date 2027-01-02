"""The GitHub token rides in a per-call GH_CONFIG_DIR, not the child env (#1688)."""

from __future__ import annotations

import ast
import asyncio
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

_REQ = type("Req", (), {"state": type("State", (), {"user": None})()})()
_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "apps" / "backend"))
sys.path.insert(0, str(_ROOT / "apps" / "web-server"))

from core import child_env as ce  # noqa: E402
from core import git_credentials as gc  # noqa: E402

TOKEN = "ghp_1688FakeTokenSentinelDoNotLeak"  # gitleaks:allow
HELPER_KEY = "credential.https://github.com.helper"
HELPER_VALUE = "!gh auth git-credential"
_SERVER = _ROOT / "apps" / "web-server" / "server"


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_PERSONAL_ACCESS_TOKEN", raising=False)
    monkeypatch.delenv("AIFACTORY_AGENT_GITHUB_TOKEN", raising=False)
    for k in ("GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0"):
        monkeypatch.delenv(k, raising=False)
    # Without this the sweep tests delete a running dev server's real dirs.
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))


@pytest.fixture(autouse=True)
def _open_umask() -> Iterator[None]:
    # A strict umask would hide a too-wide mode passed to os.open.
    old = os.umask(0)
    yield
    os.umask(old)


def _mode(p: Path) -> int:
    return stat.S_IMODE(p.stat().st_mode)


def test_token_rides_in_owner_only_hosts_file() -> None:
    with gc.github_env(ce.child_env()) as env:
        d = Path(env["GH_CONFIG_DIR"])
        assert d.name.startswith("aif-gh-")
        assert _mode(d) == 0o700
        assert _mode(d / "hosts.yml") == 0o600
        entry = json.loads((d / "hosts.yml").read_text())["github.com"]
        assert entry["oauth_token"] == TOKEN
        assert entry["user"] == "x-access-token"
        assert entry["git_protocol"] == "https"
        assert all(TOKEN not in v for v in env.values())
        for k in ("GITHUB_TOKEN", "GH_TOKEN", "GIT_PASS"):
            assert k not in env


def test_control_plane_keeps_own_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "cp-a")
    monkeypatch.setenv("AIFACTORY_AGENT_GITHUB_TOKEN", "agent-x")
    with gc.github_env(ce.child_env()) as env:
        entry = json.loads((Path(env["GH_CONFIG_DIR"]) / "hosts.yml").read_text())
        assert entry["github.com"]["oauth_token"] == "cp-a"  # noqa: S105
        assert "AIFACTORY_AGENT_GITHUB_TOKEN" not in env
        assert "agent-x" not in env.values()


def _file_token() -> str:
    with gc.github_env(ce.child_env()) as env:
        if "GH_CONFIG_DIR" not in env:
            return ""
        return json.loads((Path(env["GH_CONFIG_DIR"]) / "hosts.yml").read_text())[
            "github.com"
        ]["oauth_token"]


def test_provider_overrides_ambient_and_resets() -> None:
    provided = "ghs_provider_unique_1700"
    with gc.use_github_token(lambda: f" {provided} "):
        assert _file_token() == provided
        with gc.use_github_token(lambda: ""):
            assert _file_token() == ""
        assert _file_token() == provided
    assert _file_token() == TOKEN
    with (
        pytest.raises(RuntimeError),
        gc.use_github_token(lambda: "ghs_other_unique_1700"),
    ):
        raise RuntimeError("stop")
    assert _file_token() == TOKEN


def test_provider_context_across_tasks_and_thread() -> None:
    async def read(value: str) -> None:
        with gc.use_github_token(lambda: value):
            for _ in range(3):
                assert _file_token() == value
                await asyncio.sleep(0)
            assert await asyncio.to_thread(_file_token) == value

    async def run() -> None:
        async def delayed_read() -> str:
            await asyncio.sleep(0)
            return _file_token()

        before = asyncio.create_task(delayed_read())
        with gc.use_github_token(lambda: "later"):
            after = asyncio.create_task(delayed_read())
        assert await before == TOKEN
        assert await after == "later"
        await asyncio.gather(
            read("ghs_acme_unique_1700"), read("ghs_globex_unique_1700")
        )

    asyncio.run(run())


def test_inherited_github_credentials_are_stripped() -> None:
    base = {
        "PATH": "/usr/bin",
        "GITHUB_TOKEN": "old",
        "GH_TOKEN": "old2",
        "GIT_PASS": "p",
    }
    with gc.github_env(base) as env:
        for k in ("GITHUB_TOKEN", "GH_TOKEN", "GIT_PASS"):
            assert k not in env


@pytest.mark.parametrize("how", ["ok", "error", "timeout"])
def test_dir_removed(how: str, tmp_path: Path) -> None:
    d = ""
    if how == "ok":
        with gc.github_env(ce.child_env()) as env:
            d = env["GH_CONFIG_DIR"]
    elif how == "error":
        with pytest.raises(RuntimeError), gc.github_env(ce.child_env()) as env:
            d = env["GH_CONFIG_DIR"]
            raise RuntimeError("boom")
    else:
        with (
            pytest.raises(subprocess.TimeoutExpired),
            gc.github_env(ce.child_env()) as env,
        ):
            d = env["GH_CONFIG_DIR"]
            subprocess.run(["sleep", "5"], timeout=0.1, env=env, check=False)  # noqa: S603, S607
    assert d
    assert not Path(d).exists()
    assert list(tmp_path.glob("aif-gh-*")) == []


def test_helper_entries_follow_hooks_path_and_existing_entry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "user.name")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "x")
    with gc.github_env(ce.child_env()) as env:
        assert env["GIT_CONFIG_KEY_0"] == "user.name"
        assert env["GIT_CONFIG_KEY_1"] == "core.hooksPath"
        assert env["GIT_CONFIG_KEY_2"] == "core.fsmonitor"  # #1689 pins
        assert env["GIT_CONFIG_KEY_3"] == "protocol.ext.allow"
        assert env["GIT_CONFIG_KEY_4"] == "core.sshCommand"  # #1717 pins
        assert env["GIT_CONFIG_KEY_5"] == "core.pager"
        assert env["GIT_CONFIG_KEY_6"] == "core.editor"
        assert env["GIT_CONFIG_KEY_7"] == "core.askPass"  # #1745 pins
        assert env["GIT_CONFIG_KEY_8"] == "credential.helper"
        assert env["GIT_CONFIG_KEY_9"] == HELPER_KEY
        assert env["GIT_CONFIG_KEY_10"] == "sequence.editor"
        assert env["GIT_CONFIG_KEY_11"] == HELPER_KEY
        assert env["GIT_CONFIG_KEY_12"] == HELPER_KEY
        assert env["GIT_CONFIG_VALUE_11"] == ""
        assert env["GIT_CONFIG_VALUE_12"] == HELPER_VALUE
        assert env["GIT_CONFIG_COUNT"] == "13"


def test_malformed_config_count_does_not_raise() -> None:
    with gc.github_env({"PATH": "/usr/bin", "GIT_CONFIG_COUNT": "x"}) as env:
        assert env["GIT_CONFIG_KEY_0"] == HELPER_KEY
        assert env["GIT_CONFIG_KEY_1"] == HELPER_KEY
        assert env["GIT_CONFIG_COUNT"] == "2"


def test_token_in_extra_fails_closed(tmp_path: Path) -> None:
    with (
        pytest.raises(RuntimeError),
        gc.github_env(ce.child_env(extra={"AIF_PROBE": f"pre{TOKEN}"})),
    ):
        pass
    assert list(tmp_path.glob("aif-gh-*")) == []


def test_no_token_passes_base_env_through(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("GITHUB_TOKEN")
    base = ce.child_env()
    with gc.github_env(base) as env:
        assert env is base
        assert "GH_CONFIG_DIR" not in env
    assert list(tmp_path.glob("aif-gh-*")) == []


_STUB_GH = """#!/bin/sh
# Test stub: reads the token from the managed hosts.yml (JSON), never the host.
tok=$(sed -n 's/.*"oauth_token": *"\\([^"]*\\)".*/\\1/p' "$GH_CONFIG_DIR/hosts.yml")
case "$1 $2 $3" in
  "auth token "*) printf '%s\\n' "$tok" ;;
  "auth git-credential get")
    printf 'protocol=https\\nhost=github.com\\nusername=x-access-token\\npassword=%s\\n' "$tok" ;;
esac
"""


def _redact(s: str) -> str:
    return f"<{len(s)} chars, token={'yes' if TOKEN in s else 'no'}>"


def _isolate(
    env: dict[str, str], root: Path, gitconfig: str = "/dev/null"
) -> dict[str, str]:
    """Env that cannot see the host's gh login, keyring or git config."""
    bin_dir = root / "bin"
    bin_dir.mkdir(exist_ok=True)
    gh = bin_dir / "gh"
    gh.write_text(_STUB_GH)
    gh.chmod(0o755)
    home = root / "home"
    home.mkdir(exist_ok=True)
    return {
        **env,
        "PATH": f"{bin_dir}{os.pathsep}{env.get('PATH', '')}",
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "GIT_CONFIG_GLOBAL": gitconfig,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
    }


@pytest.mark.skipif(not shutil.which("git"), reason="needs git and gh")
def test_helper_reset_keeps_store_from_saving_token(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    gitconfig = home / ".gitconfig"
    gitconfig.write_text("[credential]\n\thelper = store\n")
    with gc.github_env(ce.child_env()) as env:
        env = _isolate(env, tmp_path, str(gitconfig))
        req = "protocol=https\nhost=github.com\n\n"
        fill = subprocess.run(  # noqa: S603
            ["git", "credential", "fill"],  # noqa: S607
            input=req,
            capture_output=True,
            text=True,
            env=env,
            cwd=tmp_path,
            check=False,
        )
        assert fill.returncode == 0
        has_token = TOKEN in fill.stdout  # bool first: pytest would echo operands
        assert has_token, _redact(fill.stdout)
        approve = subprocess.run(  # noqa: S603
            ["git", "credential", "approve"],  # noqa: S607
            input=fill.stdout,
            capture_output=True,
            text=True,
            env=env,
            cwd=tmp_path,
            check=False,
        )
        assert approve.returncode == 0
    assert not (home / ".git-credentials").exists()


def test_stub_gh_reads_token_without_rewriting_hosts(tmp_path: Path) -> None:
    # _isolate puts a sh stub named gh first on PATH, so this checks the hosts.yml
    # contract the real gh reads, not the real binary.
    with gc.github_env(ce.child_env()) as env:
        env = _isolate(env, tmp_path)
        d = Path(env["GH_CONFIG_DIR"])
        before = (d / "hosts.yml").read_bytes()
        r = subprocess.run(  # noqa: S603
            ["gh", "auth", "token"],  # noqa: S607
            capture_output=True,
            text=True,
            env=env,
            cwd=tmp_path,
            check=False,
        )
        same = r.stdout.strip() == TOKEN
        assert same, _redact(r.stdout)
        assert sorted(p.name for p in d.iterdir()) == ["hosts.yml"]
        assert (d / "hosts.yml").read_bytes() == before


def test_sweep_removes_only_aif_gh_entries(tmp_path: Path) -> None:
    (tmp_path / "aif-gh-old").mkdir()
    (tmp_path / "aif-gh-old" / "hosts.yml").write_text("x")
    (tmp_path / "keep-me").mkdir()
    gc.sweep_github_dirs()
    assert not (tmp_path / "aif-gh-old").exists()
    assert (tmp_path / "keep-me").is_dir()


def test_sweep_does_not_follow_symlink(tmp_path: Path) -> None:
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "f").write_text("x")
    (tmp_path / "aif-gh-link").symlink_to(victim, target_is_directory=True)
    gc.sweep_github_dirs()
    assert (victim / "f").exists()


def test_askpass_reads_password_from_file() -> None:
    from server.services import project_workspace_service as pws

    secret = "workspace-secret-1688"  # gitleaks:allow
    with pws._git_askpass_env("oauth2", secret) as e:
        assert "GIT_PASS" not in e
        script = Path(e["GIT_ASKPASS"])
        pass_file = Path(e["GIT_PASS_FILE"])
        d = script.parent
        assert d.name.startswith("aif-gh-")
        assert pass_file.read_text() == secret
        assert _mode(pass_file) == 0o600
        assert _mode(script) == 0o700
        assert _mode(d) == 0o700
        run_env = {**ce.child_env(), **e}

        def ask(prompt: str) -> str:
            return subprocess.run(  # noqa: S603
                [str(script), prompt],
                capture_output=True,
                text=True,
                env=run_env,
                check=False,
            ).stdout

        assert ask("Password for 'https://h'") == secret
        assert ask("Username for 'https://h'") == "oauth2"
    assert not d.exists()


def _non_test_sources() -> Iterator[Path]:
    for root in (_SERVER, _ROOT / "apps" / "backend"):
        for p in sorted(root.rglob("*.py")):
            # skip dot-dirs: CI keeps the venv at apps/backend/.venv
            if any(x.startswith(".") for x in p.relative_to(root).parts):
                continue
            if "tests" in p.parts or p.name == "conftest.py":
                continue
            if p.name.startswith("test_"):
                continue
            yield p


def test_web_server_has_no_env_token_path() -> None:
    needles = (
        "keep=GITHUB_KEEP",
        "runner_github_env(",
        '"setup-git"',
        'GIT_PASS"',
        '"GIT_PASS":',
    )
    hits = {
        (str(p.relative_to(_ROOT)), line.strip())
        for p in _non_test_sources()
        for line in p.read_text().splitlines()
        if any(s in line for s in needles)
    }
    allowed = {
        (
            "apps/web-server/server/utils/subprocess_env.py",
            "def runner_github_env(project_path: str | Path | None = None) -> dict[str, str]:",
        ),
        (
            "apps/web-server/server/utils/subprocess_env.py",
            "env.update(runner_github_env(project_path))",
        ),
        (
            "apps/web-server/server/services/build_backend.py",
            "github = runner_github_env(project_path)",
        ),
        (  # #2666: the server pushes a Job's kept branch with a Job's token
            "apps/web-server/server/services/branch_delivery.py",
            "env = runner_github_env(project_path)",
        ),
        (
            "apps/backend/core/git_credentials.py",
            '_STRIPPED = ("GITHUB_TOKEN", "GH_TOKEN", "GIT_PASS")',
        ),
    }
    assert hits == allowed


def test_every_backend_agent_options_call_passes_env() -> None:
    # AST, not grep: several docstrings mention ``ClaudeAgentOptions(``.
    missing = []
    for p in _non_test_sources():
        if "backend" not in p.parts:
            continue
        for n in ast.walk(ast.parse(p.read_text())):
            if not isinstance(n, ast.Call):
                continue
            name = getattr(n.func, "id", getattr(n.func, "attr", ""))
            # arg is None means ``**kwargs`` (core/client.py passes env that way)
            if name == "ClaudeAgentOptions" and not any(
                k.arg in ("env", None) for k in n.keywords
            ):
                missing.append(f"{p.relative_to(_ROOT)}:{n.lineno}")
    assert missing == []


@pytest.mark.asyncio
async def test_login_route_spawns_nothing_when_token_set() -> None:
    from server.routes import github as github_routes

    spawn = AsyncMock(side_effect=AssertionError("must not spawn"))
    with (
        patch("server.routes.github.shutil.which", return_value="/usr/bin/gh"),
        patch("server.routes.github.asyncio.create_subprocess_exec", spawn),
    ):
        r = await github_routes.start_github_auth(_REQ)  # type: ignore[no-untyped-call]
    assert r["data"]["success"] is True
    assert "GITHUB_TOKEN" in r["data"]["message"]
    spawn.assert_not_awaited()


@pytest.mark.asyncio
async def test_login_route_uses_managed_gh_config_dir(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from server.routes import github as github_routes
    from server.services import github_app

    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setattr(github_app, "_managed_gh_dir", lambda: tmp_path / "aif-gh")
    seen: list[dict[str, str]] = []
    argvs: list[tuple[object, ...]] = []

    async def spawn(*a: object, **kw: dict[str, str]) -> None:
        seen.append(kw["env"])
        argvs.append(a)
        raise RuntimeError("recorded")

    with (
        patch("server.routes.github.shutil.which", return_value="/usr/bin/gh"),
        patch("server.routes.github.asyncio.create_subprocess_exec", spawn),
    ):
        await github_routes.start_github_auth(_REQ)  # type: ignore[no-untyped-call]
    assert seen[0]["GH_CONFIG_DIR"] == str(tmp_path / "aif-gh")
    assert "--insecure-storage" in argvs[0]  # token lands in the managed hosts.yml


class _EofStream:
    async def readline(self) -> bytes:
        return b""


class _ExitedProc:
    returncode = 0
    stdout = stderr = _EofStream()
    stdin = None

    async def wait(self) -> int:
        return 0


def _status_seen_by_load(
    monkeypatch: pytest.MonkeyPatch, routes: object
) -> list[object]:
    """Patch load_web_login to record the auth status at the moment it runs."""
    from server.services import github_app

    seen: list[object] = []
    monkeypatch.setattr(
        github_app,
        "load_web_login",
        lambda: seen.append(routes._gh_auth_status),
    )
    return seen


@pytest.mark.asyncio
async def test_monitor_publishes_the_token_before_reporting_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from server.routes import github as github_routes

    seen = _status_seen_by_load(monkeypatch, github_routes)
    monkeypatch.setattr(github_routes, "_gh_auth_status", None)
    await github_routes._monitor_gh_auth(_ExitedProc())  # type: ignore[arg-type]
    assert seen == [None], "load_web_login must run before success is set"
    assert github_routes._gh_auth_status == {"complete": True, "success": True}


@pytest.mark.asyncio
async def test_already_authenticated_exit_publishes_before_success(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from server.routes import github as github_routes
    from server.services import github_app

    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setattr(github_app, "_managed_gh_dir", lambda: tmp_path / "aif-gh")
    seen = _status_seen_by_load(monkeypatch, github_routes)

    async def spawn(*_a: object, **_k: object) -> _ExitedProc:
        return _ExitedProc()

    with (
        patch("server.routes.github.shutil.which", return_value="/usr/bin/gh"),
        patch("server.routes.github.asyncio.create_subprocess_exec", spawn),
    ):
        r = await github_routes.start_github_auth(_REQ)  # type: ignore[no-untyped-call]
    assert r["data"]["message"] == "Already authenticated with GitHub."
    assert seen == [None], "load_web_login must run before success is set"
    assert github_routes._gh_auth_status == {"complete": True, "success": True}


def test_run_gh_command_fails_closed_when_tmp_unwritable() -> None:
    from server.services import gh

    def boom(*_a: object, **_k: object) -> str:
        raise PermissionError("tmp unwritable")

    def no_run(*_a: object, **_k: object) -> None:
        raise AssertionError("gh must not run without a config dir")

    with (
        patch.object(tempfile, "mkdtemp", boom),
        patch("server.services.gh.subprocess.run", no_run),
    ):
        assert gh.run_gh_command(["pr", "list"])["success"] is False
