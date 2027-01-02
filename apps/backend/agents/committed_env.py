"""The lock files that a build commits with its app (Factory#4091).

Only for a contract with ``environment.provisioning.committed``. Hub spec:
``spec/2026-12-30-4091-reproducible-apps.md``.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import shlex
import subprocess
import tomllib
import zlib
from collections.abc import Callable
from pathlib import Path
from typing import Any

from core.child_env import child_env
from core.nix_provisioner import (
    _COMMITTED_ALIASES,
    COMMITTED_PLAYWRIGHT,
    Manifest,
    _needs_browser,
)

Runner = Callable[[list[str], Path], tuple[int | None, str]]

FLAKE_FILES = ("flake.nix", "flake.lock")
# language -> (command that makes or updates the lock, the files it may change).
# Each keeps the versions that are locked already.
_LOCKS = {
    "python": ("uv lock", ("uv.lock",)),
    "node": (
        "npm install --package-lock-only --ignore-scripts --no-audit --no-fund",
        ("package-lock.json",),
    ),
    "go": ("go mod tidy", ("go.mod", "go.sum")),
    "rust": ("cargo metadata --format-version 1 >/dev/null", ("Cargo.lock",)),
}
_MAX_LOCK_BYTES = 30_000_000
_ERROR_CHARS = 3000
_PRINTED = re.compile(r"^@@lock (\S+) ([0-9a-f]{64})\n([A-Za-z0-9+/=\n]*)@@end$", re.M)


class LockError(RuntimeError):
    """Why the build cannot commit its lock files."""


def is_committed(env: dict[str, Any] | None) -> bool:
    return ((env or {}).get("provisioning") or {}).get("committed") is True


def _language(env: dict[str, Any]) -> str:
    declared = str(env.get("language") or "python").lower()
    return str(_COMMITTED_ALIASES.get(declared, declared))


def _lock_command(language: str) -> list[str]:
    """Make the lock in a copy of the code and print each file with its hash."""
    command, files = _LOCKS[language]
    script = (
        "set -e; d=$(mktemp -d); trap 'cd / && rm -rf \"$d\"' EXIT; "
        f'cp -R . "$d/app"; cd "$d/app"; {command}; '
        f"for f in {shlex.join(files)}; do "
        '[ -f "$f" ] || continue; '
        'printf "\\n@@lock %s %s\\n" "$f" "$(sha256sum < "$f" | cut -c1-64)"; '
        'gzip -9nc "$f" | base64; echo "@@end"; done'
    )
    return ["bash", "-c", script]


def _read_locks(output: str, allowed: tuple[str, ...]) -> dict[str, bytes]:
    """The printed files. The job ran the app's code: trust neither name nor size."""
    found: dict[str, bytes] = {}
    for name, digest, text in _PRINTED.findall(output.replace("\r\n", "\n")):
        if name not in allowed:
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
    if name == "uv.lock":
        packages = tomllib.loads(data.decode("utf-8")).get("package", [])
        return {p.get("version") for p in packages if p.get("name") == "playwright"}
    if name == "package-lock.json":
        packages = json.loads(data).get("packages", {})
        wanted = ("node_modules/playwright", "node_modules/@playwright/test")
        return {packages[p].get("version") for p in wanted if p in packages}
    return set()


def write_locks(env: dict[str, Any], project_dir: Path, run: Runner) -> list[str]:
    """Make and write the language's lock files; returns their names."""
    language = _language(env)
    allowed = _LOCKS[language][1]
    code, output = run(_lock_command(language), project_dir)
    if code != 0:
        raise LockError(f"{_LOCKS[language][0]} failed:\n{output[-_ERROR_CHARS:]}")
    locks = _read_locks(output, allowed)
    if allowed[0] not in locks:
        raise LockError(f"{_LOCKS[language][0]} made no {allowed[0]}")
    if _needs_browser(Manifest.from_contract(env)):
        for name, data in locks.items():
            other = _playwright_versions(name, data) - {COMMITTED_PLAYWRIGHT}
            if other:
                raise LockError(
                    f"{name} has Playwright {', '.join(sorted(map(str, other)))}, but the "
                    f"environment's browsers need exactly {COMMITTED_PLAYWRIGHT}"
                )
    for name, data in locks.items():
        target = project_dir / name
        if target.is_symlink():
            raise LockError(f"{name} is a symbolic link")
        target.write_bytes(data)
    return list(locks)


def commit_files(project_dir: Path, names: list[str]) -> None:
    """Commit exactly these files, also when the app's .gitignore names them."""

    def git(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(  # noqa: S603 - fixed argv, no shell
            ["git", *args],  # noqa: S607
            cwd=project_dir,
            env=child_env(),
            capture_output=True,
            text=True,
            check=False,
        )

    message = "build: environment and lock files of the app"
    for args in (["add", "-f", "--", *names], ["commit", "-m", message, "--", *names]):
        if args[0] == "commit":
            same = git("diff", "--cached", "--no-ext-diff", "--quiet", "--", *names)
            if same.returncode == 0:
                return
        done = git(*args)
        if done.returncode != 0:
            raise LockError(
                f"git {args[0]} failed: {(done.stderr or done.stdout).strip()}"
            )
