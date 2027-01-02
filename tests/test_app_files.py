"""A build gives the app a container and a workflow that run its tests (Factory#4091)."""

from __future__ import annotations

import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).parent.parent / "apps" / "backend"))

from agents import app_files, committed_env  # noqa: E402
from agents.app_files import CI, DOCKERFILE, IGNORE, write_app_files  # noqa: E402
from core.nix_env import is_ours, materialize_flake_into  # noqa: E402

ENV = {"provisioning": {"method": "nix", "committed": True}}
# language -> (project file, its text, the install, the test command)
APPS = {
    "python": (
        "pyproject.toml",
        '[project]\nname = "a"\n[tool.pytest.ini_options]\n',
        "uv sync --locked --all-extras",
        "python -m pytest -q",
    ),
    "typescript": (
        "package.json",
        '{"scripts": {"test": "node --test"}}',
        "npm ci",
        "npm test --if-present",
    ),
    "go": ("go.mod", "module a\n", "go mod verify", "go test ./..."),
    "rust": ("Cargo.toml", "[package]\n", "cargo fetch --locked", "test --locked"),
}


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603
        ["git", *args],  # noqa: S607
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def _app(tmp_path: Path, language: str = "python", folder: str = ".") -> Path:
    root = tmp_path / "app"
    (root / folder).mkdir(parents=True)
    _git(root, "init", "-q")
    _git(root, "config", "user.name", "t")
    _git(root, "config", "user.email", "t@example.test")
    name, text, *_ = APPS[language]
    (root / folder / name).write_text(text)
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "app")
    assert materialize_flake_into(root, _env(language))
    return root


def _env(language: str) -> dict:
    return {"language": language, **ENV}


@pytest.fixture
def ci(monkeypatch):
    monkeypatch.setenv(app_files.SETTING, "1")


@pytest.fixture(autouse=True)
def _no_setting(monkeypatch):
    monkeypatch.delenv(app_files.SETTING, raising=False)


@pytest.mark.parametrize("language", APPS)
@pytest.mark.parametrize("folder", [".", "services/api"])
def test_container_and_workflow_install_the_lock_and_test(
    tmp_path, ci, language, folder
):
    root = _app(tmp_path, language, folder)
    assert write_app_files(_env(language), root) == [IGNORE, DOCKERFILE, CI]
    docker = (root / DOCKERFILE).read_text()
    _, _, install, test = APPS[language]
    assert "FROM nixos/nix:" in docker
    assert "@sha256:" in docker
    assert install in docker
    assert test in docker
    assert f"WORKDIR {'/app' if folder == '.' else '/app/services/api'}\n" in docker
    job = yaml.safe_load((root / CI).read_text())["jobs"]["tests"]
    assert len(job["strategy"]["matrix"]["os"]) == 3
    assert "private" in job["if"]
    run = job["steps"][-1]["run"]
    assert install in run
    assert test in run
    assert ("services/api" in run) == (folder != ".")


def test_the_workflow_has_few_rights_and_fixed_actions(tmp_path, ci):
    root = _app(tmp_path)
    write_app_files(_env("python"), root)
    workflow = yaml.safe_load((root / CI).read_text())
    assert workflow["permissions"] == {"contents": "read"}
    for step in workflow["jobs"]["tests"]["steps"][:-1]:
        assert len(step["uses"].partition("@")[2]) == 40
    assert "secrets" not in (root / CI).read_text()


def test_python_packages_are_active_for_every_command(tmp_path):
    root = _app(tmp_path, folder="services/api")
    write_app_files(_env("python"), root)
    entry = (root / DOCKERFILE).read_text().split("ENTRYPOINT ")[1]
    assert ". /app/services/api/.venv/bin/activate" in entry


def test_without_the_setting_there_is_no_workflow(tmp_path):
    root = _app(tmp_path)
    assert write_app_files(_env("python"), root) == [IGNORE, DOCKERFILE]
    assert not (root / ".github").exists()


def test_another_host_gets_no_workflow(tmp_path, ci):
    root = _app(tmp_path)
    _git(root, "remote", "add", "origin", "https://gitlab.com/a/b.git")
    assert CI not in write_app_files(_env("python"), root)


def test_an_app_without_tests_gets_the_container_only(tmp_path, ci, capsys):
    root = _app(tmp_path, "typescript")
    (root / "package.json").write_text("{}")
    assert write_app_files(_env("typescript"), root) == [IGNORE, DOCKERFILE]
    assert "npm test" not in (root / DOCKERFILE).read_text()
    assert "no test command" in capsys.readouterr().out


@pytest.mark.parametrize("own", [DOCKERFILE, IGNORE])
def test_one_own_docker_file_keeps_both_out(tmp_path, own):
    root = _app(tmp_path)
    (root / own).write_text("mine\n")
    assert write_app_files(_env("python"), root) == []
    assert (root / own).read_text() == "mine\n"
    assert (root / DOCKERFILE).exists() + (root / IGNORE).exists() == 1


@pytest.mark.parametrize("name", [IGNORE, DOCKERFILE, CI])
def test_a_changed_file_is_kept_at_the_next_build(tmp_path, ci, name):
    root = _app(tmp_path)
    write_app_files(_env("python"), root)
    assert is_ours(root / name)
    text = (root / name).read_text() + "# mine\n"
    (root / name).write_text(text)
    assert name not in write_app_files(_env("python"), root)
    assert (root / name).read_text() == text


def test_a_second_build_updates_our_files(tmp_path, ci):
    root = _app(tmp_path)
    write_app_files(_env("python"), root)
    (root / "pyproject.toml").write_text(
        APPS["python"][1] + "[dependency-groups]\ntest = []\n"
    )
    assert write_app_files(_env("python"), root) == [IGNORE, DOCKERFILE, CI]
    assert "--group test" in (root / CI).read_text()


def test_an_app_with_its_own_flake_gets_nothing(tmp_path, ci):
    root = _app(tmp_path)
    (root / "flake.nix").write_text("{ }\n")
    assert write_app_files(_env("python"), root) == []


@pytest.mark.parametrize("name", [DOCKERFILE, CI])
def test_nothing_is_written_through_a_link(tmp_path, ci, name):
    root = _app(tmp_path)
    outside = tmp_path / "outside"
    outside.write_text("x")
    (root / name).parent.mkdir(parents=True, exist_ok=True)
    (root / name).symlink_to(outside)
    assert name not in write_app_files(_env("python"), root)
    assert outside.read_text() == "x"


def test_a_linked_folder_is_not_followed(tmp_path, ci):
    root = _app(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (root / ".github").symlink_to(outside)
    assert CI not in write_app_files(_env("python"), root)
    assert list(outside.iterdir()) == []


def test_occupied_places_are_skipped(tmp_path, ci):
    root = _app(tmp_path)
    (root / ".github").write_text("a file")
    (root / DOCKERFILE).mkdir()
    assert write_app_files(_env("python"), root) == []


def _commit(root: Path, monkeypatch) -> list[str]:
    def locks(_env, root, _run):
        (root / "uv.lock").write_text("lock")
        return ["uv.lock"]

    monkeypatch.setattr(committed_env, "write_locks", locks)
    env = _env("python")
    names = committed_env.commit_environment(env, root, lambda *_: (0, ""))
    return names + app_files.commit_app_files(env, root)


def test_the_build_commits_them(tmp_path, ci, monkeypatch):
    root = _app(tmp_path)
    names = _commit(root, monkeypatch)
    assert names == ["flake.nix", "flake.lock", "uv.lock", IGNORE, DOCKERFILE, CI]
    assert set(names) <= set(_git(root, "ls-files").split())
    assert _git(root, "status", "--porcelain") == ""


def test_an_error_here_never_loses_the_locks(tmp_path, monkeypatch, capsys):
    root = _app(tmp_path)

    def broken(*_):
        raise OSError("disk full")

    monkeypatch.setattr(app_files, "_texts", broken)
    assert _commit(root, monkeypatch) == ["flake.nix", "flake.lock", "uv.lock"]
    assert "uv.lock" in _git(root, "ls-files")
    assert "disk full" in capsys.readouterr().out


def test_secrets_of_the_computer_stay_out_and_tracked_examples_in(tmp_path):
    root = _app(tmp_path)
    (root / "services").mkdir()
    (root / "services" / ".env.example").write_text("A=\n")
    _git(root, "add", "-A")
    write_app_files(_env("python"), root)
    rules = (root / IGNORE).read_text().splitlines()
    assert rules.index("**/.env*") < rules.index("!services/.env.example")


def test_ignore_rules_for_the_dockerfile_alone_are_the_apps_too(tmp_path):
    root = _app(tmp_path)
    (root / "Dockerfile.dockerignore").write_text("dist\n")
    assert write_app_files(_env("python"), root) == []


def test_the_mark_is_not_looked_for_behind_a_link_or_in_a_pipe(tmp_path):
    root = _app(tmp_path)
    (tmp_path / "ours").write_text((root / "flake.nix").read_text())
    (root / "link").symlink_to(tmp_path / "ours")
    os.mkfifo(root / "pipe")
    assert not is_ours(root / "link")
    assert not is_ours(root / "pipe")  # reading it would wait forever


def test_no_dockerfile_without_its_ignore_rules(tmp_path, monkeypatch):
    root = _app(tmp_path)
    write = Path.write_text

    def full(self, *args, **kwargs):
        if self.name == IGNORE:
            raise OSError("disk full")
        return write(self, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", full)
    with pytest.raises(OSError, match="disk full"):
        write_app_files(_env("python"), root)
    assert not (root / DOCKERFILE).exists()


def test_a_folder_with_a_space(tmp_path, ci):
    root = _app(tmp_path, folder="services/My App")
    assert write_app_files(_env("python"), root) == [IGNORE, DOCKERFILE, CI]
    docker = (root / DOCKERFILE).read_text()
    assert "WORKDIR /app/services/My App\n" in docker
    assert ". '/app/services/My App/.venv/bin/activate'" in docker
    run = yaml.safe_load((root / CI).read_text())["jobs"]["tests"]["steps"][-1]["run"]
    words = shlex.split(run)
    assert shlex.split(words[-1])[:2] == ["cd", "services/My App"]
