"""#2639: right Rust, Go and TypeScript apps pass the final checks.

The outputs below are trimmed from real runs; every green one has a red twin.
"""

import subprocess

import pytest
from agents.gate_runner import detect_gates
from agents.test_evidence import looks_failed, read_test_evidence, record_test_run
from core.worktree import _ensure_artifact_gitignore, commit_artifact_gitignore

_MANIFESTS = {"rust": "Cargo.toml", "go": "go.mod", "ts": "package.json"}
_PY_MARKERS = ("pyproject.toml", "setup.py", "setup.cfg", "requirements.txt")


def _names(path):
    return [g.name for g in detect_gates(path)]


@pytest.mark.parametrize("lang", _MANIFESTS)
def test_tests_folder_without_python_adds_no_pytest(tmp_path, lang):
    (tmp_path / _MANIFESTS[lang]).write_text("{}" if lang == "ts" else "")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "cli.rs").write_text("")
    assert "pytest" not in _names(tmp_path)


@pytest.mark.parametrize("marker", _PY_MARKERS + ("requirements-dev.txt",))
def test_python_project_with_tests_folder_keeps_pytest(tmp_path, marker):
    (tmp_path / marker).write_text("")
    (tmp_path / "tests").mkdir()
    assert "pytest" in _names(tmp_path)


def test_python_test_file_in_tests_folder_keeps_pytest(tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_a.py").write_text("")
    assert "pytest" in _names(tmp_path)


_GREEN = {
    "cargo": "running 1 test\ntest it ... ok\n\ntest result: ok. 1 passed; 0 failed; 0 ignored\n",
    "go": "?   \texample.com/todo/cmd\t[no test files]\nok  \texample.com/todo/store\t0.004s\n",
    "vitest": " ✓ tests/a.test.ts > returns 400 when parse failed\n\n Test Files  1 passed (1)\n      Tests  1 passed (1)\n",
    "ctest": "100% tests passed, 0 tests failed out of 3\n",
    "dotnet": "Passed!  - Failed:     0, Passed:     3\n",
}
_RED = {
    "cargo": "running 1 test\ntest it ... FAILED\n\ntest result: FAILED. 0 passed; 1 failed; 0 ignored\nerror: test failed, to rerun pass `--lib`\n",
    "cargo-count-only": "1 failed; 0 ignored",
    "ten": "test result: 0 passed; 10 failed",
    "go": "--- FAIL: TestAdd (0.00s)\n    store_test.go:7: bad\nFAIL\nFAIL\texample.com/todo/store\t0.004s\n",
    "go-build": "# x\nmain.go:2:8: missing go.sum entry\nFAIL\tx [setup failed]\nFAIL\n",
    "vitest": " FAIL  tests/a.test.ts > add\nAssertionError: expected 3 to be 4\n\n Test Files  1 failed (1)\n      Tests  1 failed (1)\n",
    "vitest-count-only": "\n      Tests\n1 failed (1)\n",
    "ctest": "67% tests passed, 1 tests failed out of 3\n",
    "dotnet": "Failed!  - Failed:     1, Passed:     2\n",
}


def _shapes(text):
    """As a plain string, and as the dict the Bash hook gets."""
    return (text, {"stdout": text, "stderr": ""})


@pytest.mark.parametrize("name", _GREEN)
def test_green_output_reads_as_passed(name):
    assert [looks_failed(o) for o in _shapes(_GREEN[name])] == [False, False]


@pytest.mark.parametrize("name", _RED)
def test_red_output_reads_as_failed(name):
    assert [looks_failed(o) for o in _shapes(_RED[name])] == [True, True]


@pytest.mark.parametrize(
    "command,output",
    [
        ("go test ./...", "bash: line 1: go: command not found"),
        ("cargo test", "Exit code 127\n/bin/bash: line 1: cargo: command not found"),
        ("npm test", "> vitest run\n\nsh: 1: vitest: not found\n"),
        ("npm test", "> vitest run\n\nsh: line 1: vitest: command not found\n"),
        ("pytest -q", "bash: pytest: command not found"),
        ("python -m pytest", "/usr/bin/python: No module named pytest"),
    ],
)
def test_missing_runner_is_not_a_test_run(tmp_path, command, output):
    record_test_run(tmp_path, command, {"stdout": "", "stderr": output})
    assert read_test_evidence(tmp_path, "1")["ran"] is False


@pytest.mark.parametrize(
    "output",
    [
        # a test about a missing command, in a suite that did run
        "--- FAIL: TestShell\n    sh: 1: node: not found\nFAIL\n",
        "sh: 1: node: not found\ntest result: ok. 3 passed; 0 failed\n",
        "sh: 1: frobnicate: not found\n",
        "ModuleNotFoundError: No module named pytest_asyncio",
    ],
)
def test_other_not_found_output_still_counts(tmp_path, output):
    record_test_run(tmp_path, "go test ./...", output)
    assert read_test_evidence(tmp_path, "1")["ran"] is True


def _git(repo, *args):
    return subprocess.run(
        ["git", "-c", "user.email=a@b", "-c", "user.name=a", *args],
        cwd=repo,
        capture_output=True,
        text=True,
    )


def _ignored(repo, path):
    return _git(repo, "check-ignore", "--no-index", "-q", path).returncode == 0


def test_rust_project_ignores_target(tmp_path):
    _git(tmp_path, "init", "-q")
    (tmp_path / "Cargo.toml").write_text("[package]\n")
    _ensure_artifact_gitignore(tmp_path)
    assert _ignored(tmp_path, "target/debug/x")


def test_rust_workspace_in_a_subfolder_ignores_target(tmp_path):
    _git(tmp_path, "init", "-q")
    (tmp_path / "package.json").write_text("{}")
    (tmp_path / "core").mkdir()
    (tmp_path / "core" / "Cargo.toml").write_text("[package]\n")
    _ensure_artifact_gitignore(tmp_path)
    assert _ignored(tmp_path, "core/target/debug/x")


def test_new_repository_ignores_target_before_cargo_toml_exists(tmp_path):
    _git(tmp_path, "init", "-q")
    (tmp_path / "README.md").write_text("new app\n")
    _ensure_artifact_gitignore(tmp_path)
    assert _ignored(tmp_path, "target/debug/x")


@pytest.mark.parametrize(
    "marker", ("go.mod", "package.json", "pyproject.toml", "pom.xml")
)
def test_other_project_keeps_its_target_folder(tmp_path, marker):
    _git(tmp_path, "init", "-q")
    (tmp_path / marker).write_text("")
    _ensure_artifact_gitignore(tmp_path)
    assert not _ignored(tmp_path, "target/debug/x")


@pytest.mark.parametrize("marker", ("Cargo.toml", "README.md"))
def test_tracked_target_folder_is_never_ignored(tmp_path, marker):
    _git(tmp_path, "init", "-q")
    (tmp_path / marker).write_text("")
    (tmp_path / "target").mkdir()
    (tmp_path / "target" / "board.txt").write_text("real file\n")
    _git(tmp_path, "add", ".")
    _ensure_artifact_gitignore(tmp_path)
    assert not _ignored(tmp_path, "target/new.txt")


def test_rust_block_is_committed_for_parallel_merges(tmp_path, monkeypatch):
    tmp_path = tmp_path / "repo"
    tmp_path.mkdir()
    for var in ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"):
        monkeypatch.setenv(var, "a")
    for var in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
        monkeypatch.setenv(var, "a@b")
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "a@b")
    _git(tmp_path, "config", "user.name", "a")
    (tmp_path / "Cargo.toml").write_text("[package]\n")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-qm", "init")
    _ensure_artifact_gitignore(tmp_path)
    commit_artifact_gitignore(tmp_path)
    assert _git(tmp_path, "status", "--porcelain").stdout == ""
