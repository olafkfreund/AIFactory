"""The declared-scope check before a PR is opened (#2277).

`check` measures the commit the caller is about to publish, never a
ref it discovers itself, and never raises. The call-site tests assert on
`run_pr_endgame`, not on the helper: a helper that nothing calls reports nothing.
"""

from __future__ import annotations

import json
import logging
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

_WS = Path(__file__).resolve().parents[1]
_BACKEND = _WS.parents[0] / "backend"
for _p in (str(_WS), str(_BACKEND)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from server.services import pr_endgame as pe  # noqa: E402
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
    ) -> None:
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
            "show" if "show" in argv else "names" if "--name-status" in argv else "file"
        )
        if kind == self.raise_on:
            raise subprocess.TimeoutExpired(argv, 120)
        if kind == "show":
            return pe.CmdResult(
                0 if self.show is not None else 128, self.show or "", ""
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
    git: _Git,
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
        plan_path=plan_path,
        approved_head=approved_head,
        runner=git,
    )
    return result


@pytest.fixture(autouse=True)
def _report_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AIFACTORY_SCOPE_POLICY", raising=False)


def _block(monkeypatch: pytest.MonkeyPatch, policy: str) -> None:
    monkeypatch.setenv("AIFACTORY_SCOPE_POLICY", policy)


def test_report_records_a_finding_and_keeps_the_metadata(tmp_path: Path) -> None:
    spec_dir = _spec(tmp_path, "src/app.py")
    result = _check(spec_dir, _Git())
    assert result == {
        "policy": "report",
        "head": _HEAD,
        "declared": True,
        "measured": True,
        "dependencies_checked": False,
        "plan_ref": "none",
        "blocked": False,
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
    assert result["blocked"] is False
    assert not git.ran("diff")


@pytest.mark.parametrize(("policy", "blocked"), [("report", False), ("block", True)])
def test_failed_diff_is_not_measured(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, policy: str, blocked: bool
) -> None:
    _block(monkeypatch, policy)
    result = _check(_spec(tmp_path, "src/app.py"), _Git(diff_rc=1))
    assert (result["measured"], result["findings"]) == (False, [])
    assert result["blocked"] is blocked


@pytest.mark.parametrize(("policy", "blocked"), [("report", False), ("block", True)])
def test_runner_raising_on_the_diff_never_escapes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, policy: str, blocked: bool
) -> None:
    _block(monkeypatch, policy)
    result = _check(_spec(tmp_path, "src/app.py"), _Git(raise_on="names"))
    assert (result["declared"], result["measured"]) == (True, False)
    assert result["blocked"] is blocked


@pytest.mark.parametrize(("policy", "blocked"), [("report", False), ("block", True)])
def test_runner_raising_before_the_scope_is_known_blocks_under_block(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    policy: str,
    blocked: bool,
) -> None:
    _block(monkeypatch, policy)
    caplog.set_level(logging.DEBUG)
    git = _Git(raise_on="show")
    result = _check(
        _spec(tmp_path, "src/app.py"),
        git,
        plan_path=_PLAN_PATH,
        approved_head=_APPROVED,
    )
    assert result["blocked"] is blocked
    assert result["measured"] is False
    logged = "\n".join(f"{r.getMessage()}\n{r.exc_text or ''}" for r in caplog.records)
    assert _PLAN_PATH not in logged
    assert "src/other.py" not in logged
    assert all(r.exc_info is None for r in caplog.records)


@pytest.mark.parametrize("head", [None, "refs/heads/aifactory/001-x"])
def test_head_that_is_not_a_sha_is_not_measured(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, head: str | None
) -> None:
    git = _Git()
    spec_dir = _spec(tmp_path, "src/app.py")
    result = _check(spec_dir, git, head=head)
    assert (result["declared"], result["measured"]) == (True, False)
    assert result["blocked"] is False
    assert not git.ran("diff")
    _block(monkeypatch, "block")
    assert _check(spec_dir, git, head=head)["blocked"] is True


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
        plan_path=None,
        approved_head=None,
        runner=git,
    )
    assert result["measured"] is False
    assert not git.ran("diff")


def test_block_with_a_finding_blocks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _block(monkeypatch, "block")
    result = _check(_spec(tmp_path, "src/app.py"), _Git())
    assert result["findings"] == [_FINDING]
    assert result["blocked"] is True


def test_block_without_findings_does_not_block(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _block(monkeypatch, "block")
    result = _check(_spec(tmp_path, "src/app.py"), _Git(names="M\0src/app.py\0"))
    assert (result["measured"], result["blocked"]) == (True, False)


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


def test_plan_text_without_frontmatter_falls_back_to_the_subtasks(
    tmp_path: Path,
) -> None:
    git = _Git(show="# Plan\n\nno frontmatter\n")
    result = _check(
        _spec(tmp_path, "src/app.py"),
        git,
        plan_path=_PLAN_PATH,
        approved_head=_APPROVED,
    )
    assert (result["plan_ref"], result["dependencies_checked"]) == ("none", False)
    assert result["findings"] == [_FINDING]


def test_missing_metadata_file_is_not_created(tmp_path: Path) -> None:
    spec_dir = _spec(tmp_path, "src/app.py", metadata=False)
    assert _check(spec_dir, _Git())["measured"] is True
    assert not (spec_dir / "task_metadata.json").exists()


def test_scope_note_is_empty_without_findings() -> None:
    assert scope_note(None) == ""
    assert scope_note({"policy": "report", "findings": []}) == ""


def test_scope_note_lists_findings_and_cleans_paths() -> None:
    result = {
        "policy": "report",
        "blocked": False,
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
    blocked = scope_note({**result, "policy": "nonsense", "blocked": True})
    assert blocked.startswith("**Scope check**\n")
    assert blocked.split("\n")[1].endswith(" Blocking.")


def test_scope_note_stops_at_fifty_findings() -> None:
    findings = [{"rule": "out-of-plan", "path": f"f{i}.py"} for i in range(60)]
    lines = scope_note({"policy": "report", "findings": findings}).split("\n")
    assert len([line for line in lines if line.startswith("- ")]) == 50
    assert lines[-1] == "… and 10 more"


def _endgame(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, result: dict, **kw):
    """Run the endgame with the check stubbed; returns (result, checks, creates)."""
    checks: list[str | None] = []
    creates: list[dict[str, Any]] = []

    def fake_check(*_a: Any, head: str | None = None, **_k: Any) -> dict:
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
    res = {"policy": "report", "blocked": False, "findings": [_FINDING]}
    out, checks, creates = _endgame(tmp_path, monkeypatch, res, expected_head=_HEAD)
    assert checks == [_HEAD]
    assert out["reason"] == "pr_not_created"
    assert "**Scope check (report)**" in creates[0]["body"]


def test_endgame_without_a_head_still_opens_the_pr_in_report_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    res = {"policy": "report", "blocked": False, "findings": []}
    out, checks, creates = _endgame(tmp_path, monkeypatch, res)
    assert checks == [None] and len(creates) == 1


def test_endgame_blocked_withholds_the_pr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    res = {"policy": "block", "blocked": True, "findings": [_FINDING]}
    out, _checks, creates = _endgame(tmp_path, monkeypatch, res, expected_head=_HEAD)
    assert out == {"ok": False, "reason": "out_of_scope", "findings": 1}
    assert creates == []


def test_endgame_adopted_pr_is_measured_but_never_blocked(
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
    monkeypatch.setattr(pe, "_build_merge_gate", lambda *_a, **_k: lambda head: True)
    monkeypatch.setattr(pe, "merge_pr", lambda *_a, **_k: pytest.fail("no merge"))

    def runner(argv: list[str], cwd: str | None = None) -> pe.CmdResult:
        return pe.CmdResult(0, "a" * 40, "")

    res = {"policy": "block", "blocked": True, "findings": [_FINDING]}
    out, checks, creates = _endgame(tmp_path, monkeypatch, res, runner=runner)
    assert len(checks) == 1 and creates == []
    assert out.get("reason") != "out_of_scope"
