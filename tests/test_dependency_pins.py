#!/usr/bin/env python3
"""A build cannot finish with a new package that has no version constraint (#2614)."""

import subprocess
from pathlib import Path

import pytest
from agents.dependency_pins import dependency_pin_gate
from core.git_metadata import record_base_sha

# What the second proof run delivered.
_PROOF_RUN = """[project]
name = "stockroom"
dependencies = ["fastapi", "uvicorn"]
[project.optional-dependencies]
test = ["pytest", "httpx"]
"""


def _git(repo: Path, *args: str) -> None:
    cmd = ["git", "-c", "user.name=t", "-c", "user.email=t@example.test", *args]
    subprocess.run(cmd, cwd=repo, check=True, capture_output=True)


def _commit(repo: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "--allow-empty", "-m", "c")


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q")
    return root


def _findings(repo: Path, before: dict[str, str], after: dict[str, str]) -> str:
    """What the gate prints, or "" without a gate."""
    _commit(repo, before)
    record_base_sha(repo)
    _commit(repo, after)
    gate = dependency_pin_gate(repo)
    if gate is None:
        return ""
    done = subprocess.run(gate.command, capture_output=True, text=True, check=False)
    assert done.returncode == 1
    return done.stderr


def test_the_proof_run_fails(repo):
    out = _findings(repo, {"README.md": "x"}, {"pyproject.toml": _PROOF_RUN})
    for name in ("fastapi", "uvicorn", "pytest", "httpx"):
        assert f"{name} in pyproject.toml" in out


@pytest.mark.parametrize(
    ("path", "text"),
    [
        ("requirements.txt", "flask\n"),
        ("api/requirements-dev.txt", "Flask[async] ; python_version > '3.8'\n"),
        ("pyproject.toml", '[tool.poetry.dependencies]\nflask = ""\n'),
        ("package.json", '{"dependencies": {"flask": "latest"}}'),
        ("web/package.json", '{"devDependencies": {"flask": "*"}}'),
    ],
)
def test_a_package_without_a_constraint_is_named(repo, path, text):
    assert f"flask in {path}" in _findings(repo, {}, {path: text})


@pytest.mark.parametrize(
    "after",
    [
        {"requirements.txt": "-r base.txt\n# note\nflask>=3,<4\n"},
        {"pyproject.toml": '[project]\ndependencies = ["flask[async]~=3.0"]\n'},
        {"pyproject.toml": '[tool.poetry.dependencies]\npython = "*"\n'},
        {"pyproject.toml": '[tool.poetry.dependencies]\nflask = {path = "../f"}\n'},
        {"package.json": '{"dependencies": {"react": "^19.0.0"}}'},
        {"go.mod": "module x\n"},
        {"main.py": "import flask\n"},
    ],
)
def test_no_gate_when_every_new_package_has_one(repo, after):
    assert _findings(repo, {"README.md": "x"}, after) == ""


def test_only_the_packages_of_this_build_count(repo):
    before = {"requirements.txt": "old\nloose>=1\n"}
    after = {"requirements.txt": "old\nloose\nnew>=2\n"}
    out = _findings(repo, before, after)
    assert "loose in" in out
    assert "old in" not in out


@pytest.mark.parametrize(
    ("path", "text"),
    [
        ("pyproject.toml", "[project"),
        ("pyproject.toml", "project = 1\ntool = 2\n"),
        ("pyproject.toml", "[project]\ndependencies = 3\noptional-dependencies = 4\n"),
        ("pyproject.toml", "[tool]\npoetry = 5\n"),
        ("package.json", "[1]"),
        ("package.json", '{"dependencies": ["a"]}'),
        ("package.json", "{"),
    ],
)
def test_a_broken_manifest_never_raises(repo, path, text):
    assert _findings(repo, {}, {path: text}) == ""


def test_a_link_is_not_followed(repo, tmp_path):
    (tmp_path / "secret").write_text("flask\n")
    _commit(repo, {})
    record_base_sha(repo)
    (repo / "requirements.txt").symlink_to(tmp_path / "secret")
    _commit(repo, {})
    gate = dependency_pin_gate(repo)
    assert gate is None or "flask" not in " ".join(gate.command)


def test_without_a_start_commit_the_main_branch_counts(repo):
    _git(repo, "checkout", "-q", "-b", "main")
    _commit(repo, {"requirements.txt": "old\n"})
    _git(repo, "checkout", "-q", "-b", "task")
    _commit(repo, {"requirements.txt": "old\nflask\n"})
    gate = dependency_pin_gate(repo)
    assert gate is not None
    assert "flask in" in gate.command[-1]
    assert "old in" not in gate.command[-1]


def test_no_gate_without_anything_to_compare_with(repo, tmp_path):
    _git(repo, "checkout", "-q", "-b", "task")
    _commit(repo, {"requirements.txt": "flask\n"})
    assert dependency_pin_gate(repo) is None
    assert dependency_pin_gate(tmp_path) is None
