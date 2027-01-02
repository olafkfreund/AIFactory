"""Files with which an app runs its tests without Nix and on other computers (Factory#4091).

A container and, when the operator wants it, a GitHub workflow. Both use the
app's committed flake and lock, and the commands of our own checks.
"""

from __future__ import annotations

import json
import os
import re
import shlex
from pathlib import Path
from typing import Any

from core.nix_env import is_ours, with_mark
from ui import print_status

from .committed_env import LockError, _git, commit_files, lock_place
from .gate_runner import detect_gates, locked_steps

SETTING = "AIFACTORY_APP_CI"
DOCKERFILE, IGNORE = "Dockerfile", ".dockerignore"
CI = ".github/workflows/locked-environment.yml"

_IMAGE = (
    "nixos/nix:2.34.1"
    "@sha256:1d59121e0c361076b4f23c158d236702f2f045b3b477b51075b81ceb6188d34a"
)
_TESTS = {"python": "pytest", "node": "test", "go": "go-test", "rust": "cargo-test"}
# The install runs alone in the container, also when the app has no tests.
_INSTALL = {
    "python": ["pytest"],
    "node": ["npm", "test"],
    "go": ["go", "test"],
    "rust": ["cargo", "test"],
}
_PLAIN_PATH = re.compile(r"[\w./ -]+", re.ASCII)

_IGNORED = """\
.git
.aifactory
**/.venv
**/node_modules
**/target
**/.env*
"""


def _dockerfile(folder: str, install: str, test: str, python: bool) -> str:
    place = "/app" if folder == "." else f"/app/{folder}"
    activate = shlex.quote(f"{place}/.venv/bin/activate")
    enter = f'. {activate} && exec "$@"' if python else 'exec "$@"'
    entry = json.dumps(
        ["nix", "develop", "path:/env", "-c", "bash", "-c", enter, "bash"]
    )
    tests = f"#   docker run --rm app {test}\n" if test else ""
    return f"""\
# The app in the same environment as `nix develop`, for a computer without Nix.
#   docker build -t app .
{tests}#   docker run --rm -it app        (a shell with the app's packages)
FROM {_IMAGE}
ENV NIX_CONFIG="experimental-features = nix-command flakes"
COPY flake.nix flake.lock /env/
RUN nix develop path:/env -c true
COPY . /app
WORKDIR {place}
RUN {json.dumps(["nix", "develop", "path:/env", "-c", "bash", "-c", install])}
ENTRYPOINT {entry}
CMD ["bash"]
"""


def _workflow(folder: str, install: str, test: str) -> str:
    go_to = "" if folder == "." else f"cd {shlex.quote(folder)} && "
    script = shlex.quote(f"{go_to}{install} && {test}")
    return f"""\
# The app's tests with the packages of its lock file, on three kinds of computer.
name: Locked environment
on:
  pull_request:
  workflow_dispatch:
permissions:
  contents: read
jobs:
  tests:
    # These computers are free for public repositories only.
    if: ${{{{ !github.event.repository.private }}}}
    name: Tests on ${{{{ matrix.os }}}}
    runs-on: ${{{{ matrix.os }}}}
    timeout-minutes: 30
    strategy:
      fail-fast: false
      matrix:
        os: [ubuntu-24.04, ubuntu-24.04-arm, macos-15]
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with:
          persist-credentials: false
      - uses: cachix/install-nix-action@f0447bf06aa65bf41cbcb8dc59be1676534b620c # v32.1.1
      - name: Install from the lock and run the tests
        run: |
          nix develop -c bash -c {script}
"""


def _texts(env: dict[str, Any], root: Path) -> dict[str, str]:
    """The files for this app; the test command is empty when it has none."""
    place, language = lock_place(env, root)
    folder = place.relative_to(root).as_posix()
    if not _PLAIN_PATH.fullmatch(folder):
        print_status(f"No container for the app: unusual folder {folder!r}", "warning")
        return {}
    test = ""
    install = (locked_steps(_INSTALL[language], place) or ("true", []))[0]
    for gate in detect_gates(place):
        if gate.name == _TESTS[language]:
            install, command = locked_steps(gate.command, place) or (install, [])
            test = shlex.join(command)
    files = {  # the ignore rules first: no moment with a Dockerfile that copies all
        IGNORE: _IGNORED + _tracked_env_files(root),
        DOCKERFILE: _dockerfile(folder, install, test, language == "python"),
    }
    if not test:
        print_status("The app has no test command: its container has none", "warning")
    elif _wants_workflow(root):
        files[CI] = _workflow(folder, install, test)
    return files


def _tracked_env_files(root: Path) -> str:
    """Rules that let in the .env files of the repository, such as an example."""
    names = _git(root, "ls-files", "-z", "--", ":(glob)**/.env*").stdout.split("\0")
    return "".join(f"!{name}\n" for name in names if _PLAIN_PATH.fullmatch(name))


def _wants_workflow(root: Path) -> bool:
    if os.environ.get(SETTING, "").strip().lower() not in ("1", "true", "yes", "on"):
        return False
    origin = _git(root, "remote", "get-url", "origin").stdout
    return "github" in origin or not ("://" in origin or "@" in origin)


def _free(root: Path, name: str) -> bool:
    """True when *name* is missing or still as we wrote it, with no link on the way."""
    path = root / name
    for parent in path.relative_to(root).parents:
        folder = root / parent
        if folder.is_symlink() or (folder.exists() and not folder.is_dir()):
            return False
    return not (path.exists() or path.is_symlink()) or is_ours(path)


def write_app_files(env: dict[str, Any], root: Path) -> list[str]:
    """Write the files that the app does not have itself; returns their names."""
    if not is_ours(root / "flake.nix"):
        print_status("The app has its own flake: no container is made for it", "info")
        return []
    files = _texts(env, root)
    kept = {name for name in files if not _free(root, name)}
    # Docker prefers the second name to .dockerignore.
    own_rules = os.path.lexists(root / f"{DOCKERFILE}{IGNORE}")
    if own_rules or kept & {DOCKERFILE, IGNORE}:
        kept |= files.keys() & {
            DOCKERFILE,
            IGNORE,
        }  # foreign rules could let secrets in
    written = [name for name in files if name not in kept]
    for name in written:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(with_mark(files[name]), encoding="utf-8")
    if kept:
        print_status(f"Left as they are: {', '.join(sorted(kept))}", "info")
    return written


def commit_app_files(env: dict[str, Any], root: Path) -> list[str]:
    """Write and commit the files; an error here never fails the build."""
    try:
        names = write_app_files(env, root)
        if names:
            commit_files(root, names)
    except (LockError, OSError, ValueError) as exc:
        print_status(f"No container for the app: {exc}", "warning")
        return []
    return names
