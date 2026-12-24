"""Cover for the out-of-plan file and undeclared dependency rules (Factory#3950, AIFactory#2277)."""

from __future__ import annotations

from pathlib import Path, PurePosixPath

# apps/backend is put on sys.path by tests/conftest.py.
import artifact_scope as scope
import pytest

_SLUG = "2026-01-01-1-demo"
_WORKFLOW = ".github/workflows/ci.yml"
_ACTION = ".github/actions/setup/action.yml"


def _plan(
    files: str = "  - src/app.py\n", dependencies: str = "", body: str = ""
) -> str:
    head = f"---\nstatus: draft\nfiles:\n{files}dependencies:\n{dependencies}---\n"
    return f"{head}\n# Plan\n\n{body}"


def _findings(
    plan: str,
    *changed: str,
    diffs: dict[str, str] | None = None,
    head: Path = Path("/nonexistent"),
) -> list[tuple[str, str]]:
    found = scope.scope_findings(plan, changed, diffs or {}, head, _SLUG)
    return [(f.rule, f.path) for f in found]


def _diff(*lines: str) -> str:
    return "\n".join(["--- a/f", "+++ b/f", "@@ -1 +1 @@", *lines])


def test_declared_file_passes_and_undeclared_is_out_of_plan() -> None:
    assert _findings(_plan(), "src/app.py", "src/other.py") == [
        ("out-of-plan", "src/other.py")
    ]


def test_last_segment_glob_does_not_cross_directories() -> None:
    plan = _plan("  - scripts/*.py\n  - tests/test_?.py\n  - web/[id].tsx\n")
    assert _findings(plan, "scripts/a.py", "tests/test_a.py", "web/[id].tsx") == []
    assert _findings(plan, "scripts/e2e/stages.py", "web/i.tsx") == [
        ("out-of-plan", "scripts/e2e/stages.py"),
        ("out-of-plan", "web/i.tsx"),
    ]


@pytest.mark.parametrize(
    "entry",
    [
        "*",
        "**",
        "*/*",
        "src/**",
        "src/*",
        "s*/a.py",
        "../x",
        "a/../x",
        "/x",
        "src/",
        "a b",
    ],
)
def test_bad_entry_is_a_finding_and_never_widens(entry: str) -> None:
    for plan in (_plan(f"  - {entry}\n"), _plan(dependencies=f"  - {entry}\n")):
        assert ("bad-scope-entry", f"plan/{_SLUG}.md") in _findings(plan)
    assert ("out-of-plan", "src/x") in _findings(_plan(f"  - {entry}\n"), "src/x")


def test_flow_style_list_is_refused_and_empty_list_is_declared() -> None:
    flow = "---\nfiles: [a.py, b.py]\n---\n"
    assert [rule for rule, _ in _findings(flow, "a.py")] == [
        "bad-scope-entry",
        "out-of-plan",
    ]
    assert _findings("---\nfiles: []\n---\n", "a.py") == [("out-of-plan", "a.py")]


def test_frontmatter_items_take_comments_and_quotes() -> None:
    plan = _plan(
        '  # why\n  - a.py  # new\n\n- "b.py"\n', "  - flake.lock  # nixpkgs bump\n"
    )
    assert scope.parse_scope(plan) == scope.Scope(("a.py", "b.py"), ("flake.lock",), ())


def test_other_frontmatter_lists_are_not_scope() -> None:
    plan = "---\nfiles:\n  - a.py\nreviewers:\n  - codex\n---\n"
    assert scope.parse_scope(plan).files == ("a.py",)


def test_plan_without_files_is_not_checked() -> None:
    plan = "---\nstatus: draft\n---\n\n## Deviations\n\nfiles:\n- a.py\n"
    assert scope.parse_scope(plan).files is None
    assert _findings(plan, "anything.py", "uv.lock") == []


def test_deviation_files_widen_scope() -> None:
    body = "## Deviations\n\n- Step 1 needed more.\n\nfiles:\n- src/extra.py  # helper\n- uv.lock\n"
    assert _findings(_plan(body=body), "src/extra.py", "uv.lock") == [
        ("undeclared-dependency", "uv.lock")
    ]


@pytest.mark.parametrize(
    "body",
    [
        "## Deviations\n\n```\nfiles:\n- fake.py\n```\n",
        "## Deviations\n\n<!--\nfiles:\n- fake.py\n-->\n",
        "## Deviations\n\n<!-- a --> text <!-- b\nfiles:\n- fake.py\n-->\n",
        "```\n## Deviations\n```\n\nfiles:\n- fake.py\n",
        "## Steps\n\nfiles:\n- fake.py\n",
        "## Deviations\n\nnote\n\n## Tests\n\nfiles:\n- fake.py\n",
    ],
)
def test_files_outside_a_real_deviation_list_are_ignored(body: str) -> None:
    assert _findings(_plan(body=body), "fake.py") == [("out-of-plan", "fake.py")]


@pytest.mark.parametrize(
    "path",
    [
        "uv.lock",
        "flake.nix",
        "svc/requirements-dev.txt",
        "web/package.json",
        "std/.hub-sha",
    ],
)
def test_dependency_file_needs_declaring(path: str) -> None:
    assert _findings(_plan(f"  - {path}\n"), path) == [("undeclared-dependency", path)]
    assert _findings(_plan(f"  - {path}\n", f"  - {path}\n"), path) == []


@pytest.mark.parametrize("path", [_WORKFLOW, _ACTION])
@pytest.mark.parametrize(
    "line",
    [
        "+      - uses: actions/checkout@abc123",
        "-        uses: actions/checkout@def456",
        "+  HUB_SHA: abc123",
        '+          echo "HUB_SHA=abc123" >> "$GITHUB_ENV"',
        "+      - {name: x, uses: a/b@v2}",
        "+            owner/action@0123abc",
    ],
)
def test_workflow_pin_change_is_a_dependency(path: str, line: str) -> None:
    assert _findings(_plan(f"  - {path}\n"), path, diffs={path: _diff(line)}) == [
        ("undeclared-dependency", path)
    ]


def test_workflow_change_without_pins_is_not_a_dependency() -> None:
    diff = _diff(
        "       - uses: actions/checkout@abc123",
        "-      - run: echo old",
        "+      - run: echo reuses excuses",
        '+      - run: echo "$GITHUB_SHA"',
    )
    assert (
        _findings(_plan(f"  - {_WORKFLOW}\n"), _WORKFLOW, diffs={_WORKFLOW: diff}) == []
    )


def test_workflow_without_a_diff_is_a_caller_error() -> None:
    with pytest.raises(KeyError):
        _findings(_plan(), _WORKFLOW)


def test_vendored_directory_change_is_a_dependency(tmp_path: Path) -> None:
    (tmp_path / "vendor").mkdir()
    (tmp_path / "vendor" / ".hub-sha").write_text("abc\n", encoding="utf-8")
    changed = ("vendor/lib/a.py", "vendored/b.py")
    assert scope.dependency_paths(changed, {}, tmp_path) == {"vendor/lib/a.py"}


def test_removed_pin_still_marks_its_directory(tmp_path: Path) -> None:
    changed = ("old/.hub-sha", "old/a.py", "b.py")
    assert scope.dependency_paths(changed, {}, tmp_path) == {"old/.hub-sha", "old/a.py"}


def test_rename_counts_both_paths() -> None:
    changed = scope.changed_paths("M\0src/app.py\0R087\0old.py\0new.py\0D\0gone.py\0")
    assert changed == ["src/app.py", "old.py", "new.py", "gone.py"]
    assert _findings(_plan("  - new.py\n"), *changed[1:3]) == [
        ("out-of-plan", "old.py")
    ]


def test_own_artifacts_and_changelog_pass() -> None:
    own = [f"{stage}/{_SLUG}.md" for stage in scope.STAGES]
    other = "plan/2026-01-01-2-other.md"
    assert _findings(_plan(), *own, "CHANGELOG.md", other) == [("out-of-plan", other)]


# AIFactory additions (#2277)


def _impl(*subtasks: object) -> dict[str, object]:
    return {"phases": [{"subtasks": list(subtasks)}]}


def test_declared_scope_is_the_union_of_subtask_files() -> None:
    plan = {
        "phases": [
            {
                "subtasks": [
                    {"files_to_create": ["a.py"], "files_to_modify": ["b.py", 7]}
                ]
            },
            {"subtasks": ["not a dict", {"files_to_modify": ["a.py"]}]},
            "not a phase",
        ]
    }
    assert scope.declared_scope(plan, None) == scope.Scope(("a.py", "b.py"), (), ())


def test_declared_scope_adds_the_plan_text() -> None:
    text = "---\nfiles:\n  - c.py\ndependencies:\n  - uv.lock\n---\n"
    found = scope.declared_scope(_impl({"files_to_modify": ["a.py"]}), text)
    assert found == scope.Scope(("a.py", "c.py"), ("uv.lock",), ())


@pytest.mark.parametrize("plan", [{}, _impl({"files_to_modify": []}), "nonsense", None])
def test_nothing_declared_is_not_checked(plan: object) -> None:
    assert scope.declared_scope(plan, None).files is None


def test_invalid_subtask_entry_is_an_error_not_a_file() -> None:
    found = scope.declared_scope(
        _impl({"files_to_create": ["./a.py", "src/", "ok.py"]}), None
    )
    assert found == scope.Scope(("ok.py",), (), ("./a.py", "src/"))
    findings = scope.findings_for_scope(
        found, ["ok.py"], {}, Path("/nonexistent"), _SLUG
    )
    assert [(f.rule, f.path) for f in findings] == [
        ("bad-scope-entry", f"plan/{_SLUG}.md")
    ] * 2


def test_dependency_rule_can_be_switched_off() -> None:
    declared = scope.Scope(("uv.lock", _WORKFLOW), (), ())
    changed = ["uv.lock", _WORKFLOW]
    head = Path("/nonexistent")
    assert (
        scope.findings_for_scope(
            declared, changed, {}, head, _SLUG, check_dependencies=False
        )
        == []
    )
    with pytest.raises(KeyError):
        scope.findings_for_scope(declared, changed, {}, head, _SLUG)


def test_non_list_phases_are_skipped() -> None:
    from artifact_scope import _subtask_entries  # noqa: PLC0415

    assert _subtask_entries({"phases": 1}) == []


def test_given_pins_replace_the_checkout(tmp_path: Path) -> None:
    (tmp_path / "vendor").mkdir()
    (tmp_path / "vendor" / ".hub-sha").write_text("abc\n", encoding="utf-8")
    changed = ("vendor/a.py", "lib/b.py")
    pinned = {PurePosixPath("lib")}
    assert scope.dependency_paths(changed, {}, tmp_path, pinned) == {"lib/b.py"}
    assert scope.dependency_paths(changed, {}, tmp_path, set()) == set()


_DEVIATION = "## Deviations\n\nfiles:\n- extra.py\n"


def test_deviation_list_without_top_level_files_declares_no_scope() -> None:
    """The hub drops such a list, so the subtask files alone are not checked."""
    plan = f"---\nstatus: approved\n---\n\n{_DEVIATION}"
    impl = {"phases": [{"subtasks": [{"files_to_modify": ["src/app.py"]}]}]}
    assert scope.declared_scope(impl, plan).files is None
    assert scope.declared_scope(impl, "---\nstatus: approved\n---\n").files == (
        "src/app.py",
    )
