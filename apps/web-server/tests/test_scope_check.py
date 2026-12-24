"""The declared-scope check before a PR is opened (#2277).

`check` measures the commit the caller is about to publish, never a
ref it discovers itself, and never raises. The call-site tests assert on
`run_pr_endgame`, not on the helper: a helper that nothing calls reports nothing.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

_WS = Path(__file__).resolve().parents[1]
_BACKEND = _WS.parents[0] / "backend"
for _p in (str(_WS), str(_BACKEND)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import server.services.pr_endgame as pe  # noqa: E402
import server.services.scope_check as sc  # noqa: E402
from server.services.scope_check import check, scope_note  # noqa: E402

_HEAD = "b" * 40
_APPROVED = "a" * 40
_PLAN_PATH = "plan/2026-01-01-1-demo.md"
_DIFF = "M\0src/app.py\0A\0src/other.py\0"
_FINDING = {"rule": "out-of-plan", "path": "src/other.py"}


class _Git:
    """Answers `git show`, the name-status diff and per-file diffs; records argv."""

    def __init__(
        self,
        names: str = _DIFF,
        show: str | None = None,
        diff_rc: int = 0,
        raise_on: str | None = None,
        tree: str | None = "",
    ) -> None:
        self.tree = tree
        self.names, self.show, self.diff_rc, self.raise_on = (
            names,
            show,
            diff_rc,
            raise_on,
        )
        self.calls: list[list[str]] = []
        self.cwds: list[str | None] = []

    def __call__(self, argv: list[str], cwd: str | None = None) -> pe.CmdResult:
        self.calls.append(argv)
        self.cwds.append(cwd)
        kind = (
            "show"
            if "show" in argv
            else "tree"
            if "ls-tree" in argv
            else "names"
            if "--name-status" in argv
            else "file"
        )
        if kind == self.raise_on:
            raise subprocess.TimeoutExpired(argv, 120)
        if kind == "show":
            return pe.CmdResult(
                0 if self.show is not None else 128, self.show or "", ""
            )
        if kind == "tree":
            return pe.CmdResult(
                0 if self.tree is not None else 128, self.tree or "", ""
            )
        if kind == "names":
            return pe.CmdResult(self.diff_rc, self.names, "")
        return pe.CmdResult(0, "", "")

    def ran(self, word: str) -> bool:
        return any(word in argv for argv in self.calls)


def _spec(tmp_path: Path, *files: str, metadata: bool = True) -> Path:
    spec_dir = tmp_path / "spec"
    spec_dir.mkdir()
    if files:
        plan = {"phases": [{"subtasks": [{"files_to_modify": list(files)}]}]}
        (spec_dir / "implementation_plan.json").write_text(json.dumps(plan))
    if metadata:
        (spec_dir / "task_metadata.json").write_text(json.dumps({"keep": 1}))
    return spec_dir


def _check(
    spec_dir: Path,
    git: Any,
    head: str | None = _HEAD,
    plan_path: str | None = None,
    approved_head: object = None,
) -> dict[str, Any]:
    result: dict[str, Any] = check(
        spec_dir,
        "001-x",
        "dev",
        spec_dir.parent / "wt",
        head,
        read_provenance=lambda: (plan_path, approved_head),
        runner=git,
    )
    return result


def test_report_records_a_finding_and_keeps_the_metadata(tmp_path: Path) -> None:
    spec_dir = _spec(tmp_path, "src/app.py")
    result = _check(spec_dir, _Git())
    assert result == {
        "head": _HEAD,
        "declared": True,
        "measured": True,
        "dependencies_checked": False,
        "plan_ref": "none",
        "reason": "",
        "findings": [_FINDING],
    }
    meta = json.loads((spec_dir / "task_metadata.json").read_text())
    assert meta == {"keep": 1, "scopeCheck": result}


def test_measures_the_given_head_not_a_ref_it_finds(tmp_path: Path) -> None:
    git = _Git()
    spec_dir = _spec(tmp_path, "src/app.py")
    _check(spec_dir, git)
    (names,) = [argv for argv in git.calls if "--name-status" in argv]
    assert names[-1] == f"origin/dev...{_HEAD}"
    assert set(git.cwds) == {str(tmp_path / "wt")}
    assert not git.ran("for-each-ref")
    assert not any("HEAD" in arg for argv in git.calls for arg in argv)


def test_no_declared_scope_runs_no_diff(tmp_path: Path) -> None:
    git = _Git()
    result = _check(_spec(tmp_path), git)
    assert result["declared"] is False
    assert result["reason"] == "scope not declared"
    assert scope_note(result) == ""
    assert not git.ran("diff")


def test_failed_diff_is_not_measured(tmp_path: Path) -> None:
    result = _check(_spec(tmp_path, "src/app.py"), _Git(diff_rc=1))
    assert (result["measured"], result["findings"]) == (False, [])
    assert result["reason"] == "could not be measured: git diff failed"
    assert scope_note(result) == (
        "**Scope check (report)**\nCould not be measured: git diff failed. "
        "Not blocking."
    )


@pytest.mark.parametrize("raise_on", ["show", "names", "tree"])
def test_a_raising_runner_never_escapes_or_leaks(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, raise_on: str
) -> None:
    caplog.set_level(logging.DEBUG)
    result = _check(
        _spec(tmp_path, "src/app.py"),
        _Git(raise_on=raise_on, show="---\nfiles:\n  - a.py\n---\n"),
        plan_path=_PLAN_PATH,
        approved_head=_APPROVED,
    )
    assert result["measured"] is False
    assert result["reason"] == "could not be measured: TimeoutExpired"
    logged = "\n".join(f"{r.getMessage()}\n{r.exc_text or ''}" for r in caplog.records)
    assert _PLAN_PATH not in logged
    assert "src/other.py" not in logged
    assert all(r.exc_info is None for r in caplog.records)


@pytest.mark.parametrize(
    ("show", "cause"),
    [(None, "UnreadableError"), ("# Plan\n\nno frontmatter\n", "UnreadableError")],
)
def test_a_plan_that_cannot_be_read_is_not_measured(
    tmp_path: Path, show: str | None, cause: str
) -> None:
    git = _Git(show=show)
    result = _check(
        _spec(tmp_path, "src/app.py"),
        git,
        plan_path=_PLAN_PATH,
        approved_head=_APPROVED,
    )
    assert result["reason"] == f"could not be measured: {cause}"
    assert (result["measured"], result["findings"]) == (False, [])
    assert not git.ran("diff")


def test_the_output_of_a_failed_git_show_is_not_read(tmp_path: Path) -> None:
    def git(*_a: Any, **_k: Any) -> pe.CmdResult:
        return pe.CmdResult(128, "---\nfiles:\n  - a.py\n---\n", "")

    result = _check(
        _spec(tmp_path, "src/app.py"),
        git,
        plan_path=_PLAN_PATH,
        approved_head=_APPROVED,
    )
    assert result["reason"] == "could not be measured: UnreadableError"
    assert (result["measured"], result["findings"]) == (False, [])


def test_a_failed_tree_listing_is_not_measured(tmp_path: Path) -> None:
    result = _check(
        _spec(tmp_path, "src/app.py"),
        _Git(tree=None, show="---\nfiles:\n---\n"),
        plan_path=_PLAN_PATH,
        approved_head=_APPROVED,
    )
    assert result["reason"] == "could not be measured: git ls-tree failed"
    assert (result["measured"], result["findings"]) == (False, [])


def test_a_corrupt_implementation_plan_is_not_measured(tmp_path: Path) -> None:
    spec_dir = _spec(tmp_path)
    (spec_dir / "implementation_plan.json").write_text("{not json")
    result = _check(spec_dir, _Git())
    assert result["reason"] == "could not be measured: JSONDecodeError"


@pytest.mark.parametrize(
    "requirements", ["{not json", "[" * 100_000], ids=["corrupt", "too-deep"]
)
def test_unreadable_provenance_is_reported_and_never_raises(
    tmp_path: Path, requirements: str
) -> None:
    spec_dir = _spec(tmp_path, "src/app.py")
    (spec_dir / "requirements.json").write_text(requirements)
    git = _Git()
    result = pe.run_scope_check(spec_dir, "001-x", "dev", tmp_path, _HEAD, git)
    assert result is not None
    assert result["reason"].startswith("could not be measured: ")
    assert result["measured"] is False


def test_an_unexpected_error_never_reaches_the_endgame(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*_a: Any, **_k: Any) -> None:
        raise RuntimeError("x")

    monkeypatch.setattr(pe.scope_check, "check", boom)
    spec_dir = _spec(tmp_path, "src/app.py")
    result = pe.run_scope_check(spec_dir, "001-x", "dev", tmp_path, _HEAD, _Git())
    assert result is not None
    assert (result["measured"], result["findings"]) == (False, [])
    assert result["reason"] == "could not be measured: RuntimeError"


@pytest.mark.parametrize("broken", ["record", "log"])
def test_an_error_while_recording_or_logging_is_not_measured(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, broken: str
) -> None:
    def boom(*_a: Any, **_k: Any) -> None:
        raise RuntimeError("secret")

    if broken == "record":
        monkeypatch.setattr(sc, "write_json_atomic", boom)
    else:
        monkeypatch.setattr(sc.logger, "info", boom)
    result = _check(_spec(tmp_path, "src/app.py"), _Git())
    assert (result["measured"], result["findings"]) == (False, [])
    assert result["reason"] == "could not be measured: RuntimeError"


def _workflows(count: int) -> tuple[str, str]:
    """Name-status output and a plan for *count* changed workflow files."""
    paths = [f".github/workflows/w{i}.yml" for i in range(count)]
    plan = "---\nfiles:\n  - .github/**\ndependencies:\n---\n"
    return "".join(f"M\0{p}\0" for p in paths), plan


def _clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Replace the endgame's clock; the returned one-item list is the time."""
    now = [0.0]
    monkeypatch.setattr(pe, "time", SimpleNamespace(monotonic=lambda: now[0]))
    return now


def _slow_check(tmp_path: Path, runner: Any) -> dict[str, Any] | None:
    spec_dir = _spec(tmp_path, "src/app.py")
    plan = {"stage": "plan", "path": _PLAN_PATH}
    prov = {"source_artifacts": [plan], "approved_head_sha": _APPROVED}
    (spec_dir / "requirements.json").write_text(json.dumps({"provenance": prov}))
    result: dict[str, Any] | None = pe.run_scope_check(
        spec_dir, "001-x", "dev", tmp_path, _HEAD, runner
    )
    return result


def test_one_time_budget_covers_all_git_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = _clock(monkeypatch)
    names, plan = _workflows(50)
    git = _Git(names=names, show=plan)

    def slow(argv: list[str], cwd: str | None = None) -> pe.CmdResult:
        now[0] += 4
        return git(argv, cwd)

    result = _slow_check(tmp_path, slow)
    assert result is not None
    assert result["reason"] == "could not be measured: TimeoutExpired"
    assert (result["measured"], result["findings"]) == (False, [])
    assert len(git.calls) == 8  # started at 0, 4, ... 28 s; none after 30 s


def test_the_default_runner_never_gets_more_than_is_left(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = _clock(monkeypatch)
    names, plan = _workflows(50)
    git = _Git(names=names, show=plan)
    seen: list[float] = []

    def fake_run(argv: list[str], **kw: Any) -> Any:
        seen.append(kw["timeout"])
        now[0] += 9
        done = git(argv)
        return subprocess.CompletedProcess(argv, done.rc, done.out, done.err)

    monkeypatch.setattr(pe.subprocess, "run", fake_run)
    result = _slow_check(tmp_path, pe._default_runner)
    assert seen == [10, 10, 10, 3]
    assert result is not None
    assert result["reason"] == "could not be measured: TimeoutExpired"


@pytest.mark.parametrize("approved", [None, "main"])
def test_a_named_plan_without_a_commit_is_not_measured(
    tmp_path: Path, approved: str | None
) -> None:
    git = _Git()
    result = _check(
        _spec(tmp_path, "src/app.py"),
        git,
        head=None,
        plan_path=_PLAN_PATH,
        approved_head=approved,
    )
    assert result["reason"] == "could not be measured: UnreadableError"
    assert git.calls == []


@pytest.mark.parametrize(
    ("result", "note"),
    [
        (None, ""),
        ({"measured": False, "reason": "scope not declared", "findings": []}, ""),
        (
            {"reason": "could not be measured: OSError", "findings": []},
            "**Scope check (report)**\nCould not be measured: OSError. Not blocking.",
        ),
    ],
    ids=["paused", "not-declared", "unmeasured"],
)
def test_scope_note_says_unmeasured_only_for_a_failed_measurement(
    result: dict[str, Any] | None, note: str
) -> None:
    assert scope_note(result) == note


def test_a_paused_task_is_neither_measured_nor_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pe, "_paused", lambda _d: True)
    git = _Git()
    spec_dir = _spec(tmp_path, "src/app.py")
    assert pe.run_scope_check(spec_dir, "001-x", "dev", tmp_path, _HEAD, git) is None
    assert git.calls == []
    assert json.loads((spec_dir / "task_metadata.json").read_text()) == {"keep": 1}


def test_the_default_runner_gets_a_short_git_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[Any] = []

    def fake_run(argv: list[str], **kw: Any) -> Any:
        seen.append(kw["timeout"])
        return subprocess.CompletedProcess(argv, 1, "", "")

    monkeypatch.setattr(pe.subprocess, "run", fake_run)
    pe.run_scope_check(_spec(tmp_path, "src/app.py"), "001-x", "dev", tmp_path, _HEAD)
    assert seen == [10]


def test_vendored_detection_reads_the_measured_commit(tmp_path: Path) -> None:
    """The pin is committed, then removed from the working tree."""
    repo = tmp_path / "wt"
    env = {
        "HOME": str(tmp_path),
        "PATH": os.environ["PATH"],
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
    }

    def git(*args: str) -> str:
        done = subprocess.run(  # noqa: S603
            ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],  # noqa: S607
            cwd=repo,
            env=env,
            check=True,
            capture_output=True,
            text=True,
        )
        return done.stdout.strip()

    def runner(argv: list[str], **_k: Any) -> pe.CmdResult:
        return pe.CmdResult(0, git(*argv[1:]), "")

    (repo / "vendor").mkdir(parents=True)
    git("init", "-q")
    (repo / "vendor" / ".hub-sha").write_text("abc\n")
    (repo / "vendor" / "a.py").write_text("1\n")
    (repo / _PLAN_PATH).parent.mkdir()
    (repo / _PLAN_PATH).write_text("---\nfiles:\n  - vendor/a.py\n---\n")
    git("add", "-A")
    git("commit", "-qm", "base")
    git("update-ref", "refs/remotes/origin/dev", "HEAD")
    (repo / "vendor" / "a.py").write_text("2\n")
    git("commit", "-qam", "change")
    head = git("rev-parse", "HEAD")
    (repo / "vendor" / ".hub-sha").unlink()

    result = check(
        _spec(tmp_path),
        "001-x",
        "dev",
        repo,
        head,
        read_provenance=lambda: (_PLAN_PATH, None),
        runner=runner,
    )
    assert result["findings"] == [
        {"rule": "undeclared-dependency", "path": "vendor/a.py"}
    ]


@pytest.mark.parametrize("head", [None, "refs/heads/aifactory/001-x"])
def test_head_that_is_not_a_sha_is_not_measured(
    tmp_path: Path, head: str | None
) -> None:
    git = _Git()
    spec_dir = _spec(tmp_path, "src/app.py")
    result = _check(spec_dir, git, head=head)
    assert (result["declared"], result["measured"]) == (True, False)
    assert result["reason"] == "could not be measured: no resolved head commit"
    assert not git.ran("diff")


@pytest.mark.parametrize("base", ["-x", "dev..main", "dev main"])
def test_unsafe_base_is_not_measured(tmp_path: Path, base: str) -> None:
    git = _Git()
    spec_dir = _spec(tmp_path, "src/app.py")
    result = check(
        spec_dir,
        "001-x",
        base,
        tmp_path,
        _HEAD,
        read_provenance=lambda: (None, None),
        runner=git,
    )
    assert result["measured"] is False
    assert not git.ran("diff")


def test_plan_text_at_the_approved_head_adds_files_and_the_dependency_rule(
    tmp_path: Path,
) -> None:
    plan = "---\nstatus: approved\nfiles:\n  - extra.py\ndependencies:\n---\n"
    git = _Git(names="A\0extra.py\0M\0uv.lock\0", show=plan)
    result = _check(
        _spec(tmp_path, "src/app.py"),
        git,
        plan_path=_PLAN_PATH,
        approved_head=_APPROVED,
    )
    (show,) = [argv for argv in git.calls if "show" in argv]
    assert show[-1] == f"{_APPROVED}:{_PLAN_PATH}"
    assert result["findings"] == [
        {"rule": "out-of-plan", "path": "uv.lock"},
        {"rule": "undeclared-dependency", "path": "uv.lock"},
    ]
    assert (result["plan_ref"], result["dependencies_checked"]) == ("approved", True)


def test_plan_text_is_read_at_the_head_without_an_approved_sha(
    tmp_path: Path,
) -> None:
    git = _Git(names="A\0extra.py\0", show="---\nfiles:\n  - extra.py\n---\n")
    result = _check(_spec(tmp_path), git, plan_path=_PLAN_PATH, approved_head="main")
    (show,) = [argv for argv in git.calls if "show" in argv]
    assert show[-1] == f"{_HEAD}:{_PLAN_PATH}"
    assert (result["plan_ref"], result["findings"]) == ("head", [])


def test_changed_workflow_is_diffed_for_the_dependency_rule(tmp_path: Path) -> None:
    workflow = ".github/workflows/ci.yml"
    plan = f"---\nfiles:\n  - {workflow}\ndependencies:\n---\n"
    git = _Git(names=f"M\0{workflow}\0", show=plan)
    result = _check(_spec(tmp_path), git, plan_path=_PLAN_PATH, approved_head=_APPROVED)
    assert [argv[-2:] for argv in git.calls if "--" in argv] == [["--", workflow]]
    assert (result["measured"], result["findings"]) == (True, [])


def test_missing_metadata_file_is_not_created(tmp_path: Path) -> None:
    spec_dir = _spec(tmp_path, "src/app.py", metadata=False)
    assert _check(spec_dir, _Git())["measured"] is True
    assert not (spec_dir / "task_metadata.json").exists()


def test_scope_note_is_empty_without_findings() -> None:
    assert scope_note(None) == ""
    assert scope_note({"findings": []}) == ""


def test_scope_note_lists_findings_and_cleans_paths() -> None:
    result = {
        "findings": [
            {"rule": "out-of-plan", "path": "a`b\nc.py"},
            {"rule": "[x](http://evil)", "path": "d.py"},
        ],
    }
    assert scope_note(result).split("\n") == [
        "**Scope check (report)**",
        "The build changed paths its plan does not declare (AIFactory#2277). "
        "Not blocking.",
        "- out-of-plan: `abc.py`",
        "- finding: `d.py`",
    ]


def test_scope_note_stops_at_fifty_findings() -> None:
    findings = [{"rule": "out-of-plan", "path": f"f{i}.py"} for i in range(60)]
    lines = scope_note({"findings": findings}).split("\n")
    assert len([line for line in lines if line.startswith("- ")]) == 50
    assert lines[-1] == "… and 10 more"


def _endgame(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, result: dict[str, Any], **kw: Any
) -> tuple[Any, ...]:
    """Run the endgame with the check stubbed; returns (result, checks, creates)."""
    checks: list[str | None] = []
    creates: list[dict[str, Any]] = []

    def fake_check(*_a: Any, head: str | None = None, **_k: Any) -> dict[str, Any]:
        checks.append(_a[4] if len(_a) > 4 else head)
        return result

    def fake_create(**k: Any) -> None:
        creates.append(k)

    monkeypatch.setattr(pe.scope_check, "check", fake_check)
    monkeypatch.setattr(pe, "create_pr", fake_create)
    import asyncio  # noqa: PLC0415

    out = asyncio.run(
        pe.run_pr_endgame(
            spec_dir=tmp_path,
            spec_id="001-x",
            worktree=tmp_path,
            branch="factory/1-x",
            base="dev",
            repo="o/r",
            auto_merge=False,
            background=False,
            trusted=None,
            **kw,
        )
    )
    return out, checks, creates


def test_endgame_report_adds_the_note_and_passes_the_head(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    res = {"findings": [_FINDING]}
    out, checks, creates = _endgame(tmp_path, monkeypatch, res, expected_head=_HEAD)
    assert checks == [_HEAD]
    assert out["reason"] == "pr_not_created"
    assert "**Scope check (report)**" in creates[0]["body"]


def test_endgame_without_a_head_still_opens_the_pr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    res: dict[str, Any] = {"findings": []}
    _out, checks, creates = _endgame(tmp_path, monkeypatch, res)
    assert checks == [None] and len(creates) == 1


def test_endgame_adopted_pr_is_measured_and_goes_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "task_metadata.json").write_text(json.dumps({"pr_number": 27}))
    monkeypatch.setattr(
        "server.services.trusted_contract.adopted_handoff",
        lambda *_a: {"source_branch": "factory/1-x", "pr_number": 27, "repo": "o/r"},
    )

    async def _noop(*_a: Any) -> None:
        return None

    monkeypatch.setattr("pfactory.tfactory_client.send_pr_attach", _noop)
    monkeypatch.setattr(pe, "_adopted_issue_label", _noop)
    monkeypatch.setattr(pe, "_build_merge_gate", lambda *_a, **_k: lambda _head: True)
    monkeypatch.setattr(pe, "merge_pr", lambda *_a, **_k: pytest.fail("no merge"))

    def runner(*_a: Any, **_k: Any) -> pe.CmdResult:
        return pe.CmdResult(0, "a" * 40, "")

    res = {"findings": [_FINDING]}
    out, checks, creates = _endgame(tmp_path, monkeypatch, res, runner=runner)
    assert len(checks) == 1 and creates == []
    assert out["ok"] is True
