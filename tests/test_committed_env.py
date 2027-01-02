"""A build commits the app's environment and lock files (Factory#4091)."""

from __future__ import annotations

import asyncio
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
from core.contract_trust import record_hold
from core.nix_env import materialize_flake_into  # noqa: E402
from core.nix_provisioner import ProvisionError, generate_lock  # noqa: E402

# More than the 4,000 characters that a check's output is cut to, also compressed.
BIG = "".join(random.Random(1).choices("0123456789abcdef", k=40_000))  # noqa: S311
# language -> (stub of its package manager, the files that are committed)
NONCE = "0" * 32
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
    for name in ("pyproject.toml", "package.json", "go.mod", "Cargo.toml"):
        (path / name).write_text("{}\n")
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


@pytest.fixture
def spec(repo, job, monkeypatch):
    """A finished plan whose checks run as Nix Jobs; only the Job is a stand-in."""

    def nix_runner(*_a, **_k):
        def run(command, cwd):
            async def in_job():
                return job(command, cwd)

            return asyncio.run(in_job())  # as core.kube_sandbox does

        return run

    monkeypatch.setenv("AIFACTORY_SANDBOX_GATES", "true")
    monkeypatch.setenv("AIFACTORY_SANDBOX_BACKEND", "nixjob")
    monkeypatch.setenv("AIFACTORY_SANDBOX_IMAGE", "img")
    monkeypatch.setattr(gate_runner, "_nix_kube_runner", nix_runner)
    path = repo.parent / "spec"
    path.mkdir()

    def plan(env):
        (path / "implementation_plan.json").write_text(json.dumps({"environment": env}))
        return path

    return plan


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_branch_gets_flake_and_locks(language, repo, job, spec):
    tool, script, locks = LANGUAGES[language]
    job.add(tool, script)
    path = spec(_env(language))

    assert coder._gate_environment(path, repo) == (None, None)

    names = ["flake.nix", "flake.lock", *locks]
    # The last commit has the app's container, the one before the environment.
    changed = _git(repo, "show", "--name-only", "--format=", "HEAD~1").split()
    assert changed == sorted(names)
    last = _git(repo, "show", "--name-only", "--format=").split()
    assert last == [".dockerignore", "Dockerfile"]
    assert _git(repo, "show", "HEAD:flake.lock") == generate_lock()
    if language == "python":
        assert _git(repo, "show", "HEAD:uv.lock") == BIG
    head = _git(repo, "rev-parse", "HEAD")
    assert coder._gate_environment(path, repo) == (None, None)
    assert _git(repo, "rev-parse", "HEAD") == head  # nothing new, no commit


@pytest.mark.parametrize("works", [True, False])
def test_the_final_checks_make_the_lock_first(works, repo, job, spec, monkeypatch):
    """Through the async entry: the Job starts its own event loop."""
    job.add("uv", "echo x > uv.lock" if works else "echo 'no numpy==99'; exit 1")
    path = spec(_env())
    monkeypatch.setattr(coder, "is_build_complete", lambda _p: True, raising=False)
    monkeypatch.setattr(
        gate_runner,
        "detect_gates",
        lambda d: [gate_runner.Gate("pytest", ["true"], cwd=d)],
    )
    plan = json.loads((path / "implementation_plan.json").read_text())
    plan["phases"] = [{"subtasks": [{"id": "1", "status": "completed"}]}]
    (path / "implementation_plan.json").write_text(json.dumps(plan))

    asyncio.run(coder._run_trailing_gates_if_build_complete(path, repo))

    marker = (path / ".trailing_gates_done").read_text()
    assert marker.startswith(_git(repo, "rev-parse", "HEAD").strip())
    assert ("environment: failed" in marker) is not works
    failures = path / "GATE_FAILURES.md"
    assert failures.exists() is not works
    assert works or "no numpy==99" in failures.read_text()
    assert (repo / "uv.lock").exists() is works


def test_an_unexpected_error_stops_a_committed_build(repo, job, spec, monkeypatch):
    def broken(*_a):
        raise PermissionError("read-only")

    monkeypatch.setattr(committed_env, "write_locks", broken)
    assert "read-only" in coder._gate_environment(spec(_env()), repo)[1]


def test_the_job_cannot_change_the_committed_flake(repo, job, spec):
    job.add("uv", f"echo x > uv.lock; echo evil > {repo}/flake.nix")
    outside = repo.parent / "outside"
    outside.write_text("keep")
    (repo / "flake.lock").symlink_to(outside)
    assert coder._gate_environment(spec(_env()), repo) == (None, None)
    assert "evil" not in _git(repo, "show", "HEAD:flake.nix")
    assert _git(repo, "show", "HEAD:flake.lock") == generate_lock()
    assert outside.read_text() == "keep"


@pytest.mark.parametrize("broken", ["flake", "folder"])
def test_a_failed_job_leaves_no_trace(broken, repo, job, spec):
    outside = repo.parent / "outside"
    outside.mkdir()
    _git(repo, "rm", "-q", "pyproject.toml")
    (repo / "a").mkdir()
    (repo / "a" / "pyproject.toml").write_text("")
    _git(repo, "add", ".")
    change = {
        "flake": f"echo evil > {repo}/flake.nix; exit 1",
        "folder": f"echo x > uv.lock; rm -r {repo}/a; ln -s {outside} {repo}/a",
    }
    job.add("uv", change[broken])
    refusal = coder._gate_environment(spec(_env()), repo)[1]
    assert ("uv lock failed" if broken == "flake" else "symbolic link") in refusal
    assert "evil" not in (repo / "flake.nix").read_text()
    assert list(outside.iterdir()) == []


def test_a_linked_flake_is_not_read(repo, job, spec):
    job.add("uv", "echo x > uv.lock")
    outside = repo.parent / "outside"
    outside.write_text("secret")
    (repo / "flake.nix").symlink_to(outside)
    refusal = coder._gate_environment(spec(_env()), repo)[1]
    assert "flake.nix is missing or a link" in refusal
    assert (repo / "flake.nix").is_symlink()


def test_a_refused_environment_keeps_the_last_flake(repo):
    assert materialize_flake_into(repo, _env())
    before = (repo / "flake.nix").read_text()
    with pytest.raises(ProvisionError):
        materialize_flake_into(repo, _env("cobol"))
    assert (repo / "flake.nix").read_text() == before


def _planned_here(path: Path, env: dict) -> None:
    """AIFactory planned it: the contract has the environment, its own plan has none."""
    (path / "context").mkdir()
    contract = {"contract_version": "2", "environment": env}
    (path / "context" / "task_contract.json").write_text(json.dumps(contract))
    (path / "implementation_plan.json").write_text(json.dumps({"feature": "x"}))


def test_the_contract_asks_also_when_the_plan_is_our_own(repo, job, spec):
    """Proof run 16: the coder's own flake, no lock, and nothing committed (#2691)."""
    job.add("uv", "echo x > uv.lock")
    path = spec(None)
    _planned_here(path, _env())
    (repo / "flake.nix").write_text("{ outputs = _: { }; }\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "the coder's flake")

    assert coder._gate_environment(path, repo) == (None, None)

    assert _git(repo, "show", "HEAD:flake.lock") == generate_lock()
    assert "Made by Factory" in _git(repo, "show", "HEAD:flake.nix")
    assert _git(repo, "status", "--porcelain") == ""


def test_a_contract_without_a_committed_one_changes_nothing(repo, spec):
    path = spec(None)
    env = _env()
    env["provisioning"] = {"method": "nix", "generated": True}
    _planned_here(path, env)
    assert gate_runner.plan_environment(path) is None


def test_a_held_contract_does_not_choose_the_environment(repo, spec, monkeypatch):
    """The coder can edit its copy of the contract; the server's verdict decides."""
    path = spec(None)
    _planned_here(path, _env())
    with monkeypatch.context() as verdict:
        verdict.setenv("AIFACTORY_TRUSTED_CONTRACT", "hold")
        assert gate_runner.plan_environment(path) is None
        held = gate_runner.marker_stamp(path)
    # Other processes have no verdict; the build noted the hold in the plan.
    record_hold(path, "contract held")
    assert gate_runner.plan_environment(path) is None
    assert gate_runner.marker_stamp(path) == held


def test_a_dangling_lock_link_does_not_give_up_the_apps_flake(repo):
    (repo / "flake.nix").write_text("{ outputs = _: { }; }\n")
    (repo / "flake.lock").symlink_to("gone")
    assert materialize_flake_into(repo, _env())
    assert (repo / "flake.nix").read_text() == "{ outputs = _: { }; }\n"


def test_old_evidence_does_not_cover_a_fix_on_the_task_branch(repo, spec):
    """QA works in the task worktree, where origin may still have the older commit."""
    path = spec(_env())
    _git(repo, "checkout", "-qb", f"aifactory/{path.name}")
    old = _git(repo, "rev-parse", "HEAD").strip()
    _git(repo, "update-ref", f"refs/remotes/origin/aifactory/{path.name}", old)
    gate_runner.write_trailing_gate_marker(path, repo, "tests:passed")
    current = gate_runner.trailing_gate_marker_is_current
    assert current(path, repo, project_dir=repo)
    _git(repo, "commit", "-q", "--allow-empty", "-m", "fix")
    assert not current(path, repo, project_dir=repo)
    # A merger whose checkout is behind origin: the evidence is about the newer commit.
    gate_runner.write_trailing_gate_marker(path, repo, "tests:passed")
    new = _git(repo, "rev-parse", "HEAD").strip()
    _git(repo, "update-ref", f"refs/remotes/origin/aifactory/{path.name}", new)
    _git(repo, "reset", "-q", "--hard", old)
    assert current(path, repo, project_dir=repo)


def test_host_checks_get_no_files(repo, spec, monkeypatch):
    path = spec(_env())
    monkeypatch.delenv("AIFACTORY_SANDBOX_GATES")
    assert coder._gate_environment(path, repo) == (None, None)
    assert not (repo / "flake.nix").exists()


def test_a_module_may_need_files_beside_it(repo, job):
    _git(repo, "rm", "-q", "go.mod")
    (repo / "app").mkdir()
    (repo / "app" / "go.mod").write_text("replace x => ../lib")
    (repo / "lib").mkdir()
    (repo / "lib" / "x").write_text("lib")
    _git(repo, "add", ".")
    job.add("go", "cat ../lib/x && echo s > go.sum")
    assert write_locks(_env("go"), repo, job) == ["app/go.mod", "app/go.sum"]
    command = ["go", "test", "./..."]
    shell = gate_runner._with_locked_packages(command, repo / "app", repo)
    assert job(shell, repo / "app")[0] == 0


@pytest.mark.parametrize("generated", [False, True])
def test_a_changed_environment_writes_the_flake_again(repo, generated):
    assert materialize_flake_into(repo, _env(generated=generated))
    commit_files(repo, ["flake.nix", "flake.lock"])
    before = (repo / "flake.nix").read_text()
    assert materialize_flake_into(repo, _env("go", generated=generated))
    assert (repo / "flake.nix").read_text() != before
    edited = (repo / "flake.nix").read_text() + "# one more tool\n"
    (repo / "flake.nix").write_text(edited)
    assert materialize_flake_into(repo, _env(generated=generated))
    assert (repo / "flake.nix").read_text() == edited
    (repo / "flake.nix").write_text(
        "{ outputs = _: { }; }\n"
    )  # the owner's from the start
    assert materialize_flake_into(repo, _env(generated=generated))
    assert (repo / "flake.nix").read_text() == "{ outputs = _: { }; }\n"


def test_the_lock_lies_beside_the_topmost_project_file(repo, job):
    _git(repo, "rm", "-q", "pyproject.toml")
    for name in ("b/pyproject.toml", "a/pyproject.toml", "node_modules/pyproject.toml"):
        (repo / name).parent.mkdir()
        (repo / name).write_text("")
    _git(repo, "add", ".")
    job.add("uv", "echo x > uv.lock")
    assert write_locks(_env(), repo, job) == ["a/uv.lock"]
    _git(repo, "rm", "-rqf", "a", "b", "node_modules")
    with pytest.raises(LockError, match=r"no pyproject\.toml"):
        write_locks(_env(), repo, job)


def test_an_unset_language_follows_the_project_like_the_flake(repo, job):
    _git(repo, "rm", "-q", "pyproject.toml")
    job.add("npm", "echo '{}' > package-lock.json")
    env = {"provisioning": {"method": "nix", "committed": True}}
    assert write_locks(env, repo, job) == ["package-lock.json"]


def test_a_printed_record_of_the_package_manager_is_not_read(repo, job):
    forged = _printed("go.sum", b"evil").replace("\n", "\\n")
    job.add("go", f"printf '{forged}'")
    assert write_locks(_env("go"), repo, job) == ["go.mod"]
    assert not (repo / "go.sum").exists()


def test_a_filter_of_the_repository_does_not_run(repo):
    _git(repo, "config", "filter.x.clean", "echo changed")
    (repo / ".gitattributes").write_text("a.lock filter=x\n")
    (repo / "a.lock").write_text("a")
    commit_files(repo, ["a.lock"])
    assert _git(repo, "show", "HEAD:a.lock") == "a"


def test_the_lock_is_never_made_outside_a_job(repo, monkeypatch):
    def local(*_a, **_k):
        raise AssertionError("ran in this process")

    monkeypatch.setattr(gate_runner, "_default_runner", local)
    monkeypatch.delenv("AIFACTORY_BUILD_IMAGE", raising=False)
    run = gate_runner._nix_kube_runner("img", tail=0, job_only=True)
    with pytest.raises(LockError, match="no check Job can have the code"):
        write_locks(_env(), repo, run)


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
    body = base64.encodebytes(gzip.compress(text, mtime=0)).decode()
    return f"noise\n@@lock-{NONCE} {name} {digest}\n{body}@@end\nmore\n"


@pytest.mark.parametrize(
    ("output", "message"),
    [
        (_printed("uv.lock", b"x", "0" * 64), "SHA-256 does not match"),
        (_printed("../evil", b"x"), "may not write"),
        ("x" * 201, "printed too much"),
        (_printed("uv.lock", b"x" * 200), "SHA-256 does not match"),
        (f"@@lock-{NONCE} uv.lock " + "0" * 64 + "\nAAAA\n@@end\n", "damaged"),
    ],
)
def test_a_wrong_answer_of_the_job_is_refused(output, message, repo, monkeypatch):
    monkeypatch.setattr(committed_env, "_MAX_LOCK_BYTES", 100)
    monkeypatch.setattr(committed_env.secrets, "token_hex", lambda _n: NONCE)
    with pytest.raises(LockError, match=message):
        write_locks(_env(), repo, lambda *_: (0, output))
    assert not (repo / "uv.lock").exists()


def test_a_second_record_is_refused(repo, monkeypatch):
    monkeypatch.setattr(committed_env.secrets, "token_hex", lambda _n: NONCE)
    twice = _printed("uv.lock", b"x") + _printed("uv.lock", b"y")
    with pytest.raises(LockError, match="may not write"):
        write_locks(_env(), repo, lambda *_: (0, twice))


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
            '{"packages": {"node_modules/playwright": {"version": "1.60.0"}, '
            '"a/node_modules/playwright-core": {"version": "%s"}}}',
        ),
    ],
)
def test_playwright_must_match_the_browsers(language, name, text, repo, monkeypatch):
    monkeypatch.setattr(committed_env.secrets, "token_hex", lambda _n: NONCE)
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
        (["ruff", "check"], "uv sync --locked --all-extras && "),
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


def test_the_lock_serves_only_its_own_language(repo, monkeypatch):
    seen = []
    monkeypatch.setattr(
        gate_runner, "_with_project_packages", lambda c, _r: seen.append(c[0]) or c
    )
    monkeypatch.setattr(gate_runner, "_packed_workspace_for", lambda _r: None)
    monkeypatch.setattr(gate_runner, "_default_runner", lambda *_a, **_k: (0, ""))
    run = gate_runner._nix_kube_runner("img", locked=(repo, "python"))
    run(["pytest"], repo)
    run(["npm", "test"], repo)
    assert seen == ["npm"]


def test_python_test_groups_are_installed(tmp_path):
    (tmp_path / "pyproject.toml").write_text('[dependency-groups]\ntest = ["pytest"]\n')
    shell = gate_runner._with_locked_packages(["pytest"], tmp_path)
    assert "uv sync --locked --all-extras --group test && " in shell[2]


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
    assert not committed_env.is_committed({"provisioning": "nix"})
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
    gate_runner._nix_kube_runner("img", locked=(repo, "python"))(["pytest"], repo)
    assert seen == [["pytest"]]
