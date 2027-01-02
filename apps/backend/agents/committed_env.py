"""The lock files that a build commits with its app (Factory#4091).

Only for a contract with ``environment.provisioning.committed``. Hub spec:
``spec/2026-12-30-4091-reproducible-apps.md``.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets
import shlex
import subprocess
import tomllib
import zlib
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import Any

from core.child_env import child_env, merge_driver_pins
from core.nix_env import _with_language_from_project
from core.nix_provisioner import (
    _COMMITTED_ALIASES,
    COMMITTED_PLAYWRIGHT,
    Manifest,
    _needs_browser,
)
from ui import print_status

Runner = Callable[[list[str], Path], tuple[int | None, str]]

FLAKE_FILES = ("flake.nix", "flake.lock")
# language -> (command that makes or updates the lock, the files it may change,
# the project file that the lock lies beside).
# Each keeps the versions that are locked already.
_LOCKS = {
    "python": ("uv lock", ("uv.lock",), "pyproject.toml"),
    "node": (
        "npm install --package-lock-only --ignore-scripts --no-audit --no-fund",
        ("package-lock.json",),
        "package.json",
    ),
    "go": ("go mod tidy", ("go.mod", "go.sum"), "go.mod"),
    "rust": ("cargo metadata --format-version 1", ("Cargo.lock",), "Cargo.toml"),
}
_MAX_LOCK_BYTES = 30_000_000
_ERROR_CHARS = 3000
_SKIP = frozenset({"node_modules", "vendor", "target", "dist", "build"})
_PLAYWRIGHT_NPM = frozenset({"playwright", "playwright-core", "@playwright/test"})


class LockError(RuntimeError):
    """Why the build cannot commit its lock files."""


def is_committed(env: dict[str, Any] | None) -> bool:
    provisioning = (env or {}).get("provisioning")
    return isinstance(provisioning, dict) and provisioning.get("committed") is True


def _language(env: dict[str, Any], root: Path) -> str:
    """The language of the flake's shell, so the lock is made with its tools."""
    declared = str(
        _with_language_from_project(env, root).get("language") or "python"
    ).lower()
    return str(_COMMITTED_ALIASES.get(declared, declared))


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(  # noqa: S603 - fixed argv, no shell
            ["git", *merge_driver_pins(cwd), *args],  # noqa: S607
            cwd=cwd,
            env=child_env(),
            capture_output=True,
            text=True,
            errors="surrogateescape",
            check=False,
        )
    except (OSError, RuntimeError) as exc:
        raise LockError(f"git {args[0]} failed: {exc}") from exc


def lock_place(env: dict[str, Any], root: Path) -> tuple[Path, str]:
    """The folder of the topmost project file, and its language.

    Of the files that git tracks: the fewest folders, then the first by name.
    TFactory finds the lock by the same rule.
    """
    language = _language(env, root)
    if language not in _LOCKS:
        raise LockError(f"no lock file is known for {language}")
    project_file = _LOCKS[language][2]
    listed = _git(root, "ls-files", "-z")
    if listed.returncode != 0:
        raise LockError(f"git ls-files failed: {listed.stderr.strip()}")
    found = [
        path
        for path in map(PurePosixPath, listed.stdout.split("\0"))
        if path.name == project_file
        and not any(p in _SKIP or p.startswith(".") for p in path.parts[:-1])
    ]
    if not found:
        raise LockError(f"the app has no {project_file}, so no lock can be made")
    top = min(found, key=lambda p: (len(p.parts), str(p)))
    return root / top.parent, language


def _lock_command(language: str, nonce: str, folder: str) -> list[str]:
    """Make the lock in a copy of the code and print each file with its hash.

    The package manager's own output goes to a file: it can hold the app's text.
    """
    command, files, _ = _LOCKS[language]
    script = (
        "d=$(mktemp -d) && trap 'cd / && rm -rf \"$d\"' EXIT && "
        f'cp -R . "$d/app" && cd "$d/app/"{shlex.quote(folder)} || exit 1; '
        f'({command}) >"$d/log" 2>&1 || {{ tail -c {_ERROR_CHARS} "$d/log"; exit 1; }}; '
        f"for f in {shlex.join(files)}; do "
        '[ -f "$f" ] && [ ! -L "$f" ] || continue; '
        f'[ "$(stat -c %s "$f")" -le {_MAX_LOCK_BYTES} ] || '
        '{ echo "$f is too large"; exit 1; }; '
        f'printf "\\n@@lock-{nonce} %s %s\\n" "$f" "$(sha256sum < "$f" | cut -c1-64)"; '
        'gzip -9nc "$f" | base64; echo "@@end"; done'
    )
    return ["bash", "-c", script]


def _read_locks(output: str, allowed: tuple[str, ...], nonce: str) -> dict[str, bytes]:
    """The printed files. The job ran the app's code: trust neither name nor size."""
    if len(output) > 2 * _MAX_LOCK_BYTES:
        raise LockError("the lock step printed too much")
    printed = re.compile(
        rf"^@@lock-{nonce} (\S+) ([0-9a-f]{{64}})\n([A-Za-z0-9+/=\n]*)@@end$", re.M
    )
    found: dict[str, bytes] = {}
    for name, digest, text in printed.findall(output.replace("\r\n", "\n")):
        if name not in allowed or name in found:
            raise LockError(f"the lock step printed a file it may not write: {name!r}")
        try:
            packed = zlib.decompressobj(31)
            data = packed.decompress(base64.b64decode(text), _MAX_LOCK_BYTES)
        except (ValueError, zlib.error) as exc:
            raise LockError(f"{name} came back damaged: {exc}") from exc
        if not packed.eof or hashlib.sha256(data).hexdigest() != digest:
            raise LockError(f"{name} came back incomplete: its SHA-256 does not match")
        found[name] = data
    return found


def _playwright_versions(name: str, data: bytes) -> set[str]:
    try:
        if name == "uv.lock":
            packages = tomllib.loads(data.decode("utf-8")).get("package", [])
            return {p.get("version") for p in packages if p.get("name") == "playwright"}
        if name == "package-lock.json":
            packages = json.loads(data).get("packages", {})
            return {
                package.get("version")
                for path, package in packages.items()
                if path.rpartition("node_modules/")[2] in _PLAYWRIGHT_NPM
            }
    except (ValueError, AttributeError) as exc:
        raise LockError(f"{name} cannot be read: {exc}") from exc
    return set()


def write_locks(env: dict[str, Any], project_dir: Path, run: Runner) -> list[str]:
    """Make and write the language's lock files; returns their paths."""
    folder, language = lock_place(env, project_dir)
    inside = folder.relative_to(project_dir)
    command, allowed, _ = _LOCKS[language]
    nonce = secrets.token_hex(16)
    code, output = run(_lock_command(language, nonce, str(inside)), project_dir)
    if code != 0:
        raise LockError(f"{command} failed:\n{output[-_ERROR_CHARS:]}")
    locks = _read_locks(output, allowed, nonce)
    if allowed[0] not in locks:
        raise LockError(f"{command} made no {allowed[0]}")
    if _needs_browser(Manifest.from_contract(env)):
        for name, data in locks.items():
            other = _playwright_versions(name, data) - {COMMITTED_PLAYWRIGHT}
            if other:
                raise LockError(
                    f"{name} has Playwright {', '.join(sorted(map(str, other)))}, but the "
                    f"environment's browsers need exactly {COMMITTED_PLAYWRIGHT}"
                )
    for name, data in locks.items():
        # The Job could write here: neither the folder nor the file may be a link.
        if folder.resolve() != project_dir.resolve() / inside:
            raise LockError(f"{inside} is a symbolic link")
        target = folder / name
        if target.is_symlink():
            raise LockError(f"{name} is a symbolic link")
        target.write_bytes(data)
    return [str(inside / name) for name in locks]


def _read_flake(project_dir: Path) -> dict[str, bytes]:
    for path in (project_dir / name for name in FLAKE_FILES):
        if path.is_symlink() or not path.is_file():
            raise LockError(f"the app's own {path.name} is missing or a link")
    return {name: (project_dir / name).read_bytes() for name in FLAKE_FILES}


def _restore(project_dir: Path, files: dict[str, bytes]) -> None:
    """Undo what the lock Job did to these files: it can write to the folder."""
    for name, data in files.items():
        (project_dir / name).unlink(missing_ok=True)
        (project_dir / name).write_bytes(data)


def commit_files(project_dir: Path, names: list[str]) -> None:
    """Commit exactly these files, also when the app's .gitignore names them."""
    message = "build: environment and lock files of the app"
    for args in (["add", "-f", "--", *names], ["commit", "-m", message, "--", *names]):
        if args[0] == "commit":
            same = _git(
                project_dir,
                *("diff", "--cached", "--no-ext-diff", "--no-textconv", "--quiet"),
                *("--", *names),
            )
            if same.returncode == 0:
                return
        done = _git(project_dir, *args)
        if done.returncode != 0:
            raise LockError(
                f"git {args[0]} failed: {(done.stderr or done.stdout).strip()}"
            )


def commit_environment(env: dict[str, Any], root: Path, run: Runner) -> list[str]:
    """Make the locks beside the flake that is there, commit both, return the names.

    Then the container and the workflow: an error there never fails the build.
    """
    flake = _read_flake(root)
    try:
        names = [*flake, *write_locks(env, root, run)]
    finally:
        _restore(root, flake)
    commit_files(root, names)
    from .app_files import write_app_files  # noqa: PLC0415 - it imports this module

    try:
        extra = write_app_files(env, root)
        if extra:
            commit_files(root, extra)
    except (LockError, OSError, ValueError) as exc:
        print_status(f"No container for the app: {exc}", "warning")
        return names
    return names + extra
