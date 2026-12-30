"""No finished build with a new package that has no version constraint (#2614).

The rule is TFactory's: ``agents/dependency_review.py`` there fails such a build
and hands it to a person. Keep the two the same.
"""

from __future__ import annotations

import json
import logging
import re
import subprocess
import tomllib
from pathlib import Path, PurePosixPath
from typing import Any

from core.child_env import child_env
from core.git_metadata import read_base_sha

from .gate_runner import Gate

logger = logging.getLogger(__name__)

GATE_NAME = "dependency-versions"
_REQUIREMENT = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*(?:\[[^\]]*\])?\s*(.*)$")
_NPM_UNPINNED = frozenset({"", "*", "latest", "x"})
# As in TFactory. Only a build Job that made its own worktree has a recorded start.
_BASE_REFS = ("origin/HEAD", "origin/main", "origin/master", "main", "master")
_NPM_SECTIONS = ("dependencies", "devDependencies", "optionalDependencies")


def _git(repo: Path, *args: str) -> str | None:
    try:
        done = subprocess.run(  # noqa: S603 - fixed argv
            ["git", *args],  # noqa: S607 - git from PATH
            cwd=repo,
            capture_output=True,
            text=True,
            errors="replace",
            env=child_env(),
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode == 0 else None


def _table(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _requirements(lines: list[Any]) -> dict[str, str]:
    """``{package: constraint}`` of PEP 508 lines; pip options are left out."""
    out = {}
    for line in lines:
        if not isinstance(line, str):
            continue
        spec = line.split(";", 1)[0].split("#", 1)[0]
        if match := _REQUIREMENT.match(spec):
            out[_norm(match[1])] = match[2].strip()
    return out


def _pyproject(text: str) -> dict[str, str]:
    doc = tomllib.loads(text)
    project = _table(doc.get("project"))
    extras = _table(project.get("optional-dependencies")).values()
    groups = [project.get("dependencies"), *extras]
    out = _requirements([r for g in groups if isinstance(g, list) for r in g])
    poetry = _table(_table(doc.get("tool")).get("poetry")).get("dependencies")
    for name, spec in _table(poetry).items():
        if _norm(name) != "python":
            # A table without a version is a git, path or url source: fixed by itself.
            source = _table(spec).get("version") or "source"
            out[_norm(name)] = spec.strip() if isinstance(spec, str) else str(source)
    return out


def _packages(path: str, text: str) -> dict[str, str]:
    """``{package: constraint}`` as written, for one manifest."""
    name = PurePosixPath(path).name
    try:
        if name == "pyproject.toml":
            return _pyproject(text)
        if name == "package.json":
            doc = _table(json.loads(text))
            specs = [i for s in _NPM_SECTIONS for i in _table(doc.get(s)).items()]
            return {name: str(spec).strip() for name, spec in specs}
    except (ValueError, RecursionError):  # the project's own tools report it
        return {}
    return _requirements(text.splitlines())


def _has_version(path: str, constraint: str) -> bool:
    npm = PurePosixPath(path).name == "package.json"
    return constraint.lower() not in _NPM_UNPINNED if npm else bool(constraint)


def _is_manifest(path: str) -> bool:
    name = PurePosixPath(path).name
    return name in {"pyproject.toml", "package.json"} or (
        name.startswith("requirements") and name.endswith(".txt")
    )


def _changed_manifests(repo: Path) -> list[tuple[str, str, str]] | None:
    """``(path, text before, text now)`` since the build left its base.

    None when git cannot tell. By object id, so a file that is new differs from
    one that could not be read, and a link is seen as a link and left out.
    """
    for ref in (read_base_sha(repo), *_BASE_REFS):
        fork = ref and _git(repo, "merge-base", ref, "HEAD")
        if fork:
            break
    else:
        return None
    raw = _git(
        repo,
        "diff-tree",
        "--no-ext-diff",
        "--no-textconv",
        "--no-renames",
        "-r",
        "-z",
        fork.strip(),
        "HEAD",
    )
    if raw is None:
        return None
    fields = raw.split("\0")
    out = []
    for meta, path in zip(fields[::2], fields[1::2], strict=False):
        old_mode, mode, old_id, new_id, _status = meta.lstrip(":").split()
        if not _is_manifest(path) or not mode.startswith("100"):
            continue
        is_new = not old_mode.startswith("100")
        before = "" if is_new else _git(repo, "cat-file", "blob", old_id)
        now = _git(repo, "cat-file", "blob", new_id)
        if before is None or now is None:
            return None
        out.append((path, before, now))
    return out


def dependency_pin_gate(repo: Path) -> Gate | None:
    """A failing gate when this build adds a package without a constraint, else None.

    None and not a passing gate: that would count as an executed check, and QA
    needs a real one (#1496). Both sides come from git, never from the folder.
    """
    manifests = _changed_manifests(repo)
    if manifests is None:
        logger.warning("dependency versions not checked: git gave no diff in %s", repo)
        return None
    found = []
    for path, before, now in manifests:
        old = _packages(path, before)
        found += [
            f"{name} in {path}"
            for name, constraint in _packages(path, now).items()
            if old.get(name) != constraint and not _has_version(path, constraint)
        ]
    if not found:
        return None
    msg = (
        "New packages without a version constraint: "
        + ", ".join(found)
        + ". Give each one a constraint that fits the version you installed and "
        "tested, for example fastapi>=0.115,<1. TFactory fails a build without it."
    )
    return Gate(GATE_NAME, ["sh", "-c", 'printf "%s\\n" "$0" >&2; exit 1', msg])
