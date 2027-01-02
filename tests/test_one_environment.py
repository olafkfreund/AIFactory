"""Shell, CI and image have the same Python, Node and packages (Factory#4091)."""

import re
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent


def _read(path: str) -> str:
    return (_ROOT / path).read_text(encoding="utf-8")


def _jobs(workflow: str) -> list[str]:
    return re.split(r"^(?=  [a-z0-9-]+:$)", workflow, flags=re.M)


def test_ci_keeps_to_the_versions_of_the_lock() -> None:
    limit = "UV_CONSTRAINT: ${{ github.workspace }}/requirements.lock"
    for path in (".github/workflows/ci.yml", ".github/workflows/runtime-image.yml"):
        head, _, rest = _read(path).partition("\njobs:\n")
        assert limit in head, path
        for job in _jobs(rest):
            if 'python-version: "3.12"' in job:  # the oldest Python a user can run on
                assert 'UV_CONSTRAINT: ""' in job, job.splitlines()[0]
    # With the limit this job would compare the lock with itself.
    compare = next(
        job
        for job in _jobs(_read(".github/workflows/ci.yml"))
        if "  deps-lock-drift:" in job
    )
    assert "unset UV_OVERRIDE UV_CONSTRAINT" in compare


def test_the_shell_has_the_python_and_node_of_the_image() -> None:
    flake = _read("flake.nix")
    node = _read(".nvmrc").strip()
    assert set(re.findall(r"python3(\d\d)", flake)) == {"15"}
    assert set(re.findall(r"nodejs_(\d+)", flake)) == {node}
    assert set(re.findall(r"^FROM \S*node:(\d+)", _read("Dockerfile"), re.M)) == {node}
    assert "--python-version 3.15 " in _read("requirements.lock").split("\n", 2)[1]
    assert "mkShell" not in _read("shell.nix")
