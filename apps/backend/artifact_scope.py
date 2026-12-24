"""Does a PR stay inside the files and dependencies its plan declares? (Factory#3950)

A plan declares its scope in two frontmatter lists, both covered by the approval
digest: ``files:`` (repo-relative paths the PR may change) and ``dependencies:``
(manifests, lockfiles and pins it may change). In the last segment of an entry
``*`` and ``?`` are wildcards; nowhere else, ``*`` never crosses ``/``, and
``**``, a segment that is only ``*``, a leading ``/`` and ``..`` are refused as
``bad-scope-entry``. A deviation section widens ``files:`` (never
``dependencies:``) with a ``files:`` line followed directly by ``- <path>``
items, outside fenced code.

Findings: ``out-of-plan`` for a changed path no ``files:`` entry matches (the
plan's own intent/spec/plan files and ``CHANGELOG.md`` are always allowed), and
``undeclared-dependency`` for a dependency change no ``dependencies:`` entry
names. A plan without a ``files:`` key is not checked at all.

WHAT IT CANNOT DO. It checks what the plan declares, not what it means: a
declared file may still be changed for an undeclared reason, a lockfile is not
parsed, and deviation sections are outside the digest, so whoever edits one
widens the scope.

PORT. This is a port of Factory's ``scripts/artifact_scope.py`` (Factory#3950)
for AIFactory#2277. The helpers it imported from Factory's
``scripts/check_artifact_approvals.py`` are inlined below (``STAGES``,
``UnreadableError``, ``Finding``, ``split_frontmatter``, ``strip_comment``,
``deviation_lines`` and the Markdown scanner behind it). AIFactory has no
approval digest, so nothing here proves a plan was approved.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath

# --- inlined from Factory's scripts/check_artifact_approvals.py ---

STAGES = ("intent", "spec", "plan")
_DEVIATION_LEVEL = 2
_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)")
_ATX = re.compile(r" {0,3}(#{1,2})(?:[ \t]+(.*))?")
_SETEXT = re.compile(r" {0,3}(=+|-+)[ \t]*")
# List item, quote, table row, other heading or thematic break: never Setext text.
_NOT_TEXT = re.compile(
    r" {0,3}(?:[-+*](?:[ \t]|$)|\d{1,9}[.)](?:[ \t]|$)|[>|]|#{1,6}(?:[ \t]|$)"
    r"|([-*_])(?:[ \t]*\1){2,}[ \t]*$)"
)


class UnreadableError(Exception):
    """The subject cannot be read, so no verdict is possible (exit 2)."""


@dataclass(frozen=True)
class Finding:
    path: str
    rule: str
    detail: str

    def __str__(self) -> str:
        return f"{self.path}: {self.rule}: {self.detail}"


def split_frontmatter(text: str) -> tuple[list[str], int]:
    """Lines of *text* and the index of the line closing the frontmatter."""
    lines = text.split("\n")
    if lines[0] != "---" or "---" not in lines[1:]:
        raise UnreadableError("frontmatter must open on line 1 and close")
    return lines, lines.index("---", 1)


def strip_comment(value: str) -> str:
    """A frontmatter value without its trailing ``#`` comment."""
    return re.split(r"(?:^|\s)#", value)[0].strip()


def _next_fence(fence: str, line: str) -> str:
    """The fence still open after *line*, given the one open before it."""
    match = _FENCE.fullmatch(line)
    if not match:
        return fence
    marker, info = match.groups()
    if fence:
        return "" if marker.startswith(fence) and not info.strip() else fence
    return "" if marker[0] == "`" and "`" in info else marker


def _is_text(line: str, in_paragraph: bool) -> bool:
    indented_code = not in_paragraph and line.startswith(("    ", "\t"))
    return bool(line.strip()) and not indented_code and not _NOT_TEXT.match(line)


def _heading(line: str, paragraph: str | None) -> tuple[int, str] | None:
    """Level and title if *line* is a level-1/2 ATX heading or underlines *paragraph*."""
    atx = _ATX.fullmatch(line)
    if atx:
        return len(atx.group(1)), (atx.group(2) or "").strip()
    underline = _SETEXT.fullmatch(line)
    if underline and paragraph is not None:
        return 1 if underline.group(1)[0] == "=" else 2, paragraph.strip()
    return None


def _next_comment(comment: bool, line: str) -> bool:
    """Is an HTML comment open after *line*, given whether one was open before it?"""
    while True:
        _, found, line = line.partition("-->" if comment else "<!--")
        if not found:
            return comment
        comment = not comment


def _scan(lines: Sequence[str]) -> tuple[list[bool], list[bool]]:
    """Per line: is it outside every deviation section, and is it code or comment?"""
    keep: list[bool] = []
    code: list[bool] = []
    fence = ""
    comment = False  # inside a multi-line <!-- ... --> block
    hidden = False
    start: int | None = None  # first line of the open paragraph
    for index, line in enumerate(lines):
        was_open, fence = fence, _next_fence(fence, line)
        in_code = bool(was_open or fence)
        if not in_code:
            was_comment, comment = comment, _next_comment(comment, line)
            in_code = was_comment or comment
        paragraph = None if start is None else lines[start]
        heading = None if in_code else _heading(line, paragraph)
        if heading:
            # Only an ATX `## Deviation…` opens a section (the approved rule);
            # every level-1/2 heading form closes one.
            hidden = bool(
                _ATX.fullmatch(line)
                and heading[0] == _DEVIATION_LEVEL
                and heading[1].startswith("Deviation")
            )
            if start is not None and not _ATX.fullmatch(line):
                # A Setext heading begins at its text, not at the underline.
                keep[start:] = [not hidden] * (index - start)
            start = None
        elif in_code or not _is_text(line, start is not None):
            start = None
        elif start is None:
            start = index
        keep.append(not hidden)
        code.append(in_code)
    return keep, code


def deviation_lines(lines: Sequence[str]) -> list[str]:
    """Lines of the deviation sections; fenced code and comment lines come back empty."""
    return [
        "" if in_code else line
        for line, kept, in_code in zip(lines, *_scan(lines), strict=True)
        if not kept
    ]


# --- Factory's scripts/artifact_scope.py ---

_MANIFESTS = (
    "flake.nix",
    "flake.lock",
    "pyproject.toml",
    "uv.lock",
    "poetry.lock",
    "requirements*.txt",
    "package.json",
    "package-lock.json",
    "pnpm-lock.yaml",
    "yarn.lock",
    "go.mod",
    "go.sum",
    "Cargo.toml",
    "Cargo.lock",
)
_PIN_FILE = ".hub-sha"
_AUTOMATION = (".github/workflows/", ".github/actions/")
# Deliberately broad: flow-style YAML and multiline scalars hide an action ref
# from a ``uses:`` match, so any changed line that could carry one counts.
_PIN_LINE = re.compile(r"[+-].*(?:\buses\b|@|\bHUB_SHA\b)")
_LIST_KEY = re.compile(r"(files|dependencies):(.*)")
_ITEM = re.compile(r"\s*-\s+(.*)")
_DEVIATION_FILES = re.compile(r" {0,3}files:\s*")
_OUT_OF_PLAN_FIX = (
    "add it to the plan's `files:` (or a deviation's `files:`) or revert it"
)
_DEPENDENCY_FIX = "declare it under `dependencies:`"


@dataclass(frozen=True)
class Scope:
    """``files`` is ``None`` when the plan declares no scope."""

    files: tuple[str, ...] | None
    dependencies: tuple[str, ...]
    errors: tuple[str, ...]


def _valid(entry: str) -> bool:
    parts = entry.split("/")
    last = parts[-1]
    return not (
        re.search(r"\s", entry)
        or "**" in entry
        or any(part in ("", ".", "..") for part in parts)
        or any("*" in part or "?" in part for part in parts[:-1])
        or ("*" in last and not last.strip("*?"))
    )


def _entry(value: str) -> str:
    return strip_comment(value).strip("\"'`")


def _frontmatter_lists(lines: Sequence[str]) -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    current: list[str] | None = None
    for line in lines:
        key = _LIST_KEY.fullmatch(line)
        item = _ITEM.fullmatch(line)
        if key:
            current = found.setdefault(key.group(1), [])
            inline = strip_comment(key.group(2))
            if inline not in ("", "[]"):
                current.append(inline)  # flow style: refused as an entry, never dropped
        elif item and current is not None:
            current.append(_entry(item.group(1)))
        elif line.strip() and not line.lstrip().startswith("#"):
            current = None
    return found


def _deviation_files(lines: Sequence[str]) -> list[str]:
    found: list[str] = []
    listing = False
    for line in lines:
        item = _ITEM.fullmatch(line)
        if listing and item:
            found.append(_entry(item.group(1)))
        else:
            listing = bool(_DEVIATION_FILES.fullmatch(line))
    return found


def parse_scope(plan_text: str) -> Scope:
    lines, end = split_frontmatter(plan_text)
    lists = _frontmatter_lists(lines[1:end])
    declared = "files" in lists
    files = lists.get("files", []) + _deviation_files(deviation_lines(lines[end:]))
    dependencies = lists.get("dependencies", [])
    errors = [e for e in files + dependencies if not _valid(e)]
    return Scope(
        tuple(filter(_valid, files)) if declared else None,
        tuple(filter(_valid, dependencies)),
        tuple(errors) if declared else (),
    )


def matches(entry: str, path: str) -> bool:
    """Does the valid scope *entry* cover *path*?"""
    *dirs, last = entry.split("/")
    *path_dirs, name = path.split("/")
    # ``[`` is literal in a path (``[id].tsx``), not an fnmatch character class.
    return dirs == path_dirs and fnmatchcase(name, last.replace("[", "[[]"))


def changed_paths(name_status: str) -> list[str]:
    """Every path in ``git diff --name-status -M -z`` output, both sides of a rename."""
    fields = iter(name_status.split("\0"))
    paths: list[str] = []
    for status in fields:
        if status:
            sides = 2 if status[0] in "RC" else 1
            paths += [next(fields) for _ in range(sides)]
    return paths


def _changes_pin(diff: str) -> bool:
    lines = diff.split("\n")
    hunks = next(
        (i for i, line in enumerate(lines) if line.startswith("@@")), len(lines)
    )
    return any(_PIN_LINE.match(line) for line in lines[hunks:])


def dependency_paths(
    changed: Iterable[str],
    diffs: Mapping[str, str],
    head: Path,
    pinned: Collection[PurePosixPath] | None = None,
) -> set[str]:
    """The changed paths that change a dependency.

    *diffs* must hold the unified diff of every changed workflow and action file
    (a missing one raises ``KeyError``); *head* is the PR's tree. *pinned*, when
    given, is the directories holding a pin file in the measured commit, and the
    checkout is not read (AIFactory's change: it measures a commit, not a tree).
    """
    paths = set(changed)
    # A pin file the PR removes still marks its directory as vendored.
    removed = {
        PurePosixPath(p).parent for p in paths if PurePosixPath(p).name == _PIN_FILE
    }

    def has_pin(directory: PurePosixPath) -> bool:
        if pinned is None:
            return (head / directory / _PIN_FILE).is_file()
        return directory in pinned

    def is_dependency(path: str) -> bool:
        pure = PurePosixPath(path)
        return (
            pure.name == _PIN_FILE
            or any(fnmatchcase(pure.name, pattern) for pattern in _MANIFESTS)
            or any(d in removed or has_pin(d) for d in pure.parents)
            or (path.startswith(_AUTOMATION) and _changes_pin(diffs[path]))
        )

    return set(filter(is_dependency, paths))


def findings_for_scope(  # noqa: PLR0913 - one argument per input of the rule
    scope: Scope,
    changed: Iterable[str],
    diffs: Mapping[str, str],
    head: Path,
    slug: str,
    *,
    check_dependencies: bool = True,
    pinned: Collection[PurePosixPath] | None = None,
) -> list[Finding]:
    """Findings for the *changed* paths against an already parsed *scope*."""
    if scope.files is None:
        return []
    paths = sorted(set(changed))
    allowed = {"CHANGELOG.md", *(f"{stage}/{slug}.md" for stage in STAGES)}
    findings = [
        Finding(
            f"plan/{slug}.md",
            "bad-scope-entry",
            f"{entry!r} is not a valid scope entry",
        )
        for entry in scope.errors
    ]
    findings += [
        Finding(path, "out-of-plan", _OUT_OF_PLAN_FIX)
        for path in paths
        if path not in allowed and not any(matches(e, path) for e in scope.files)
    ]
    if check_dependencies:
        findings += [
            Finding(path, "undeclared-dependency", _DEPENDENCY_FIX)
            for path in sorted(dependency_paths(paths, diffs, head, pinned))
            if not any(matches(e, path) for e in scope.dependencies)
        ]
    return findings


def scope_findings(
    plan_text: str,
    changed: Iterable[str],
    diffs: Mapping[str, str],
    head: Path,
    slug: str,
) -> list[Finding]:
    """Findings for the *changed* paths of the PR implementing plan *slug*."""
    return findings_for_scope(parse_scope(plan_text), changed, diffs, head, slug)


# AIFactory additions (#2277)


def _subtask_entries(implementation_plan: object) -> list[str]:
    if not isinstance(implementation_plan, dict):
        return []
    entries: list[str] = []
    phases = implementation_plan.get("phases")
    for phase in phases if isinstance(phases, list) else []:
        subtasks = phase.get("subtasks") if isinstance(phase, dict) else None
        for subtask in subtasks if isinstance(subtasks, list) else []:
            if not isinstance(subtask, dict):
                continue
            for key in ("files_to_create", "files_to_modify"):
                listed = subtask.get(key)
                if isinstance(listed, list):
                    entries += [entry for entry in listed if isinstance(entry, str)]
    return entries


def declared_scope(implementation_plan: object, plan_text: str | None) -> Scope:
    """The union of every subtask's files and the scope of ``plan/<slug>.md``.

    ``files`` is ``None`` when neither declares a file list. Dependencies come
    from *plan_text* only. ``UnreadableError`` from *plan_text* propagates.

    A plan with no top-level ``files:`` but with a deviation file list declares
    no scope: the hub drops such a list, and checking the subtask files alone
    would report the very paths the deviation names.
    """
    entries = _subtask_entries(implementation_plan)
    plan = parse_scope(plan_text) if plan_text is not None else Scope(None, (), ())
    unlisted = False
    if plan_text is not None and plan.files is None:
        lines, end = split_frontmatter(plan_text)
        unlisted = bool(_deviation_files(deviation_lines(lines[end:])))
    if unlisted or (not entries and plan.files is None):
        return Scope(None, plan.dependencies, plan.errors)
    files = dict.fromkeys([*filter(_valid, entries), *(plan.files or ())])
    errors = [e for e in entries if not _valid(e)]
    return Scope(tuple(files), plan.dependencies, (*errors, *plan.errors))
