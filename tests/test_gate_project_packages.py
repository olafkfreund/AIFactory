"""A gate in the Nix shell runs with the project's own packages (#2618).

The shell holds the tools only, so ``pytest`` died importing the app's first
dependency, and a gate that cannot start judges nothing.
"""

import subprocess

import pytest
from agents.gate_runner import _with_project_packages

PYPROJECT = """
[project]
name = "demo"
version = "1"
dependencies = ["fastapi>=0.115,<1"]
[project.optional-dependencies]
test = ["pytest"]
docs = ["sphinx"]
"""


def _script(command, root):
    argv = _with_project_packages(command, root)
    assert argv[:2] == ["bash", "-c"]
    subprocess.run(["bash", "-n", "-c", argv[2]], check=True)
    return argv[2]


def test_a_python_project_is_installed_with_its_test_extra(tmp_path):
    (tmp_path / "pyproject.toml").write_text(PYPROJECT)
    script = _script(["pytest", "-q"], tmp_path)
    assert "-e '.[test]'" in script
    assert "sphinx" not in script
    # an app that cannot be installed still gets its packages
    assert (
        "|| python -m pip install -q --disable-pip-version-check 'fastapi>=0.115,<1' pytest"
        in script
    )
    assert script.endswith("&& python -m pytest -q")


def test_requirements_files_and_dependency_groups_are_installed(tmp_path):
    (tmp_path / "requirements.txt").write_text("flask>=3\n")
    assert "-r requirements.txt &&" in _script(["pytest"], tmp_path)
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "x"\nversion = "1"\n[dependency-groups]\ndev = ["pytest"]\n'
    )
    assert "-e . --group dev" in _script(["pytest"], tmp_path)


@pytest.mark.parametrize("text", [None, "[tool.pytest.ini_options]\n", "not toml ["])
def test_nothing_to_install_leaves_the_gate_alone(tmp_path, text):
    if text:
        (tmp_path / "pyproject.toml").write_text(text)
    assert _with_project_packages(["pytest", "-q"], tmp_path) == ["pytest", "-q"]
    assert _with_project_packages(["npm", "test"], tmp_path) == ["npm", "test"]
    assert _with_project_packages(["go", "test"], tmp_path) == ["go", "test"]


def test_a_node_project_uses_its_lock_file(tmp_path):
    (tmp_path / "package.json").write_text("{}")
    assert "npm install --no-audit" in _script(["npm", "test"], tmp_path)
    (tmp_path / "package-lock.json").write_text("{}")
    assert "npm ci --no-audit" in _script(["npx", "tsc"], tmp_path)


def test_a_setup_py_or_poetry_project_is_installed(tmp_path):
    (tmp_path / "setup.py").write_text("")
    assert "-q --disable-pip-version-check -e . &&" in _script(["pytest"], tmp_path)
    (tmp_path / "setup.py").unlink()
    (tmp_path / "pyproject.toml").write_text('[build-system]\nrequires = ["x"]\n')
    assert "-q --disable-pip-version-check -e . &&" in _script(["pytest"], tmp_path)


def test_names_from_the_project_are_quoted(tmp_path):
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "x"\nversion = "1"\ndependencies = ["a; touch pwned"]\n'
    )
    assert "'a; touch pwned'" in _script(["pytest"], tmp_path)


def test_a_failed_install_fails_the_gate_and_the_build_is_unchanged(tmp_path):
    (tmp_path / "package.json").write_text("{}")
    tools = tmp_path.parent / f"{tmp_path.name}-bin"
    tools.mkdir()
    npm = tools / "npm"
    npm.write_text(
        '#!/bin/sh\ntouch made-by-npm\n[ "$1" = test ] || { echo no network; exit 7; }\n'
    )
    npm.chmod(0o755)
    temp = tmp_path.parent / f"{tmp_path.name}-temp"
    temp.mkdir()
    argv = _with_project_packages(["npm", "test"], tmp_path)
    done = subprocess.run(
        argv,
        cwd=tmp_path,
        env={
            "PATH": f"{tools}:/usr/bin:/bin:/run/current-system/sw/bin",
            "TMPDIR": str(temp),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert (done.returncode, done.stdout.strip()) == (7, "no network")
    assert [p.name for p in tmp_path.iterdir()] == ["package.json"]
    assert list(temp.iterdir()) == []


def test_the_route_check_gets_the_packages_and_keeps_its_command(tmp_path):
    """It imports the app, so without them it can only say "not checked" (#2636)."""
    (tmp_path / "pyproject.toml").write_text(PYPROJECT)
    script = _script(["python3", "-c", "import demo", "demo:app", "/health"], tmp_path)
    assert "-e '.[test]'" in script
    assert script.endswith("&& python3 -c 'import demo' demo:app /health")
