"""A build commits the app's environment and lock files (Factory#4091)."""

from __future__ import annotations

import json
import os
import random
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "apps" / "backend"))

from agents import coder, committed_env, gate_runner  # noqa: E402
from agents.committed_env import LockError, commit_files, write_locks  # noqa: E402
from core.nix_env import materialize_flake_into  # noqa: E402
from core.nix_provisioner import generate_lock  # noqa: E402

# More than the 4,000 characters that a check's output is cut to, also compressed.
BIG = "".join(random.Random(1).choices("0123456789abcdef", k=40_000))  # noqa: S311
# language -> (stub of its package manager, the files that are committed)
LANGUAGES = {
    "python": ("uv", "printf '%s' \"$BIG\" > uv.lock", ["uv.lock"]),
    "typescript": ("npm", "echo '{}' > package-lock.json", ["package-lock.json"]),
    "go": ("go", "echo m > go.mod; echo s > go.sum", ["go.mod", "go.sum"]),
    "rust": ("cargo", "echo c > Cargo.lock", ["Cargo.lock"]),
}


def _env(language: str = "python", **provisioning) -> dict:
    return {
        "language": language,
        "provisioning": {"method": "nix", "committed": True, **provisioning},
    }


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(  # noqa: S603
        ["git", *args],  # noqa: S607
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout


@pytest.fixture
def repo(tmp_path):
    path = tmp_path / "app"
    path.mkdir()
    _git(path, "init", "-q")
    _git(path, "config", "user.name", "t")
    _git(path, "config", "user.email", "t@example.test")
    (path / ".gitignore").write_text("*.lock\n")
    _git(path, "add", ".")
    _git(path, "commit", "-qm", "start")
    return path


@pytest.fixture
def job(tmp_path, monkeypatch):
    """The check job: runs the command in the repository, with stub tools."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    monkeypatch.setenv("BIG", BIG)

    def add(tool: str, script: str) -> None:
        (bin_dir / tool).write_text(f"#!/bin/sh\n{script}\n")
        (bin_dir / tool).chmod(0o755)

    def run(command, cwd):
        done = subprocess.run(  # noqa: S603
            command, cwd=cwd, capture_output=True, text=True, check=False
        )
        return done.returncode, done.stdout + done.stderr

    run.add = add
    return run


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_branch_gets_flake_and_locks(language, repo, job, monkeypatch):
    tool, script, locks = LANGUAGES[language]
    job.add(tool, script)
    monkeypatch.setenv("AIFACTORY_SANDBOX_GATES", "true")
    monkeypatch.setenv("AIFACTORY_SANDBOX_BACKEND", "nixjob")
    monkeypatch.setenv("AIFACTORY_SANDBOX_IMAGE", "img")
    monkeypatch.setattr(gate_runner, "_nix_kube_runner", lambda *_a, **_k: job)
    spec = repo.parent / "spec"
    spec.mkdir()
    (spec / "implementation_plan.json").write_text(
        json.dumps({"environment": _env(language)})
    )

    assert coder._gate_environment(spec, repo) == (None, None)

    names = ["flake.nix", "flake.lock", *locks]
    assert _git(repo, "show", "--name-only", "--format=").split() == sorted(names)
    assert _git(repo, "show", "HEAD:flake.lock") == generate_lock()
    if language == "python":
        assert _git(repo, "show", "HEAD:uv.lock") == BIG
    head = _git(repo, "rev-parse", "HEAD")
    assert coder._gate_environment(spec, repo) == (None, None)
    assert _git(repo, "rev-parse", "HEAD") == head  # nothing new, no commit


def test_a_lock_that_cannot_be_made_is_refused_with_the_message(repo, job):
    job.add("uv", "echo 'No solution found for numpy==99' >&2; exit 1")
    with pytest.raises(LockError, match="No solution found for numpy==99"):
        write_locks(_env(), repo, job)
    job.add("uv", "true")
    with pytest.raises(LockError, match=r"made no uv\.lock"):
        write_locks(_env(), repo, job)
    assert not (repo / "uv.lock").exists()


def _printed(name: str, text: bytes, digest: str | None = None) -> str:
    import base64
    import gzip
    import hashlib

    digest = digest or hashlib.sha256(text).hexdigest()
    body = base64.encodebytes(gzip.compress(text)).decode()
    return f"noise\n@@lock {name} {digest}\n{body}@@end\nmore\n"


@pytest.mark.parametrize(
    ("output", "message"),
    [
        (_printed("uv.lock", b"x", "0" * 64), "SHA-256 does not match"),
        (_printed("../evil", b"x"), "may not write"),
        (_printed("uv.lock", b"x" * 200), "SHA-256 does not match"),
        ("@@lock uv.lock " + "0" * 64 + "\nAAAA\n@@end\n", "damaged"),
    ],
)
def test_a_wrong_answer_of_the_job_is_refused(output, message, repo, monkeypatch):
    monkeypatch.setattr(committed_env, "_MAX_LOCK_BYTES", 100)
    with pytest.raises(LockError, match=message):
        write_locks(_env(), repo, lambda *_: (0, output))
    assert not (repo / "uv.lock").exists()


def test_a_link_is_not_followed(repo, job):
    job.add("uv", "rm uv.lock; echo x > uv.lock")
    outside = repo.parent / "outside"
    outside.write_text("keep")
    (repo / "uv.lock").symlink_to(outside)
    with pytest.raises(LockError, match="symbolic link"):
        write_locks(_env(), repo, job)
    assert outside.read_text() == "keep"


@pytest.mark.parametrize(
    ("language", "name", "text"),
    [
        ("python", "uv.lock", '[[package]]\nname = "playwright"\nversion = "%s"\n'),
        (
            "typescript",
            "package-lock.json",
            '{"packages": {"node_modules/@playwright/test": {"version": "%s"}}}',
        ),
    ],
)
def test_playwright_must_match_the_browsers(language, name, text, repo):
    env = {**_env(language), "verify_commands": ["npx playwright test"]}

    def job(version):
        return lambda *_: (0, _printed(name, (text % version).encode()))

    assert write_locks(env, repo, job("1.60.0")) == [name]
    with pytest.raises(LockError, match=r"1\.55\.0.*need exactly 1\.60\.0"):
        write_locks(env, repo, job("1.55.0"))


def test_only_the_named_files_are_committed(repo):
    (repo / "a.lock").write_text("a")
    (repo / "other.py").write_text("b")
    _git(repo, "add", "other.py")
    commit_files(repo, ["a.lock"])
    assert _git(repo, "show", "--name-only", "--format=").split() == ["a.lock"]
    assert "A  other.py" in _git(repo, "status", "--porcelain")


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        (["pytest", "-q"], "uv sync --locked --all-extras && "),
        (["npm", "test"], "npm ci "),
        (["go", "test", "./..."], "go mod tidy -diff && go mod verify && "),
    ],
)
def test_checks_install_from_the_lock(command, expected, tmp_path):
    (tmp_path / "package.json").write_text("{}")
    shell = gate_runner._with_locked_packages(command, tmp_path)
    assert shell[:2] == ["bash", "-c"]
    assert expected in shell[2]
    assert "pip install" not in shell[2]
    assert "npm install" not in shell[2]


def test_cargo_gets_locked(tmp_path):
    locked = gate_runner._with_locked_packages
    assert locked(["cargo", "test", "-q"], tmp_path) == [
        "cargo",
        "test",
        "--locked",
        "-q",
    ]
    assert locked(["cargo", "fmt", "--check"], tmp_path) == ["cargo", "fmt", "--check"]


def test_nothing_changes_without_the_switch(repo, monkeypatch):
    env = {"language": "python", "provisioning": {"method": "nix"}}
    assert not committed_env.is_committed(env)
    assert not committed_env.is_committed(None)
    assert materialize_flake_into(repo, env)
    assert not (repo / "flake.lock").exists()
    assert "GENERATED" in (repo / "flake.nix").read_text()
    seen = []
    monkeypatch.setattr(
        gate_runner, "_with_project_packages", lambda c, _r: seen.append(c) or c
    )
    monkeypatch.setattr(gate_runner, "_packed_workspace_for", lambda _r: None)
    monkeypatch.setattr(gate_runner, "_default_runner", lambda *_a, **_k: (0, ""))
    monkeypatch.setenv("AIFACTORY_BUILD_IMAGE", "img")
    gate_runner._nix_kube_runner("img")(["pytest"], repo)
    assert seen == [["pytest"]]
    gate_runner._nix_kube_runner("img", locked=True)(["pytest"], repo)
    assert seen == [["pytest"]]
