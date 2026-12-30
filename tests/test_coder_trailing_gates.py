#!/usr/bin/env python3
"""Trailing gate runs against the task worktree, not the project root (#597).

The in-cluster (and docker) verification gate silently no-op'd in real builds
because ``detect_gates`` ran at the primary checkout, which has no go.mod /
package.json — the build's code lives in the per-task worktree. These tests pin
the fix: gates are detected+run in the worktree, the run is once-only, and a
"no gates" outcome is recorded visibly rather than skipped silently.
"""

import json
import subprocess
from pathlib import Path

import agents.gate_runner as gate_runner
import analysis.ci_discovery as ci_discovery
import pytest
from agents.coder import _run_trailing_gates_if_build_complete
from analysis.ci_discovery import HAS_YAML
from core.git_metadata import record_base_sha

requires_yaml = pytest.mark.skipif(not HAS_YAML, reason="PyYAML not installed")


# "e2e" is what the planner prompt offers, "later" a type nobody knows: neither
# may switch the gates off (#2618).
_DONE_PLAN = json.dumps(
    {
        "phases": [
            {
                "phase": 1,
                "name": "p",
                "subtasks": [
                    {
                        "id": t,
                        "description": t,
                        "status": "completed",
                        "verification": {"type": t},
                    }
                    for t in ("e2e", "later")
                ],
            }
        ]
    }
)


def _setup(tmp_path: Path, *, go_in_worktree: bool, go_in_root: bool):
    project_dir = tmp_path / "proj"
    spec_id = "001-demo"
    spec_dir = project_dir / ".aifactory" / "specs" / spec_id
    worktree = project_dir / ".aifactory" / "worktrees" / "tasks" / spec_id
    spec_dir.mkdir(parents=True)
    worktree.mkdir(parents=True)
    (spec_dir / "implementation_plan.json").write_text(_DONE_PLAN)
    if go_in_worktree:
        (worktree / "go.mod").write_text("module example.com/x\n")
    if go_in_root:
        (project_dir / "go.mod").write_text("module example.com/x\n")
    return project_dir, spec_dir, worktree


@pytest.mark.asyncio
async def test_gate_runs_in_worktree_not_root(tmp_path, monkeypatch):
    project_dir, spec_dir, worktree = _setup(
        tmp_path, go_in_worktree=True, go_in_root=False
    )
    seen = {}

    async def fake_run_gates(cwd, gates, **kw):
        seen["cwd"] = Path(cwd)
        seen["gates"] = [g.name for g in gates]
        return []  # no failures

    monkeypatch.setattr(gate_runner, "run_gates", fake_run_gates)

    await _run_trailing_gates_if_build_complete(spec_dir, project_dir)

    # The fix: gates detected + run in the WORKTREE (where go.mod is), not the root.
    assert seen.get("cwd") == worktree
    assert "go-test" in seen["gates"]
    assert (spec_dir / ".trailing_gates_done").exists()


@pytest.mark.asyncio
async def test_runs_only_once(tmp_path, monkeypatch):
    project_dir, spec_dir, _ = _setup(tmp_path, go_in_worktree=True, go_in_root=False)
    calls = {"n": 0}

    async def fake_run_gates(cwd, gates, **kw):
        calls["n"] += 1
        return []

    monkeypatch.setattr(gate_runner, "run_gates", fake_run_gates)

    await _run_trailing_gates_if_build_complete(spec_dir, project_dir)
    await _run_trailing_gates_if_build_complete(
        spec_dir, project_dir
    )  # serial + parallel both reach here
    assert calls["n"] == 1  # run-once marker dedupes


@pytest.mark.asyncio
async def test_route_wiring_gate_joins_the_trailing_run(tmp_path, monkeypatch):
    """#1123: the merged tree is checked against the service's real entrypoint.

    This is the only point in a build where every wave has merged and nothing is
    pending — the tree that ships. The gate must be detected here, against the
    worktree, or a router nobody registered ships as a 404.
    """
    project_dir, spec_dir, worktree = _setup(
        tmp_path, go_in_worktree=True, go_in_root=False
    )
    (spec_dir / "implementation_plan.json").write_text(
        '{"phases": [{"subtasks": [{"status": "completed", "description": "Add POST /api/quote"}]}]}'
    )
    (worktree / "tests").mkdir()
    (worktree / "tests" / "test_root.py").write_text("from app.main import app\n")
    seen = {}

    async def fake_run_gates(cwd, gates, **kw):
        seen["cwd"] = Path(cwd)
        seen["gates"] = [g.name for g in gates]
        return []

    monkeypatch.setattr(gate_runner, "run_gates", fake_run_gates)

    await _run_trailing_gates_if_build_complete(spec_dir, project_dir)

    assert seen["cwd"] == worktree
    assert "route-wiring" in seen["gates"]


@pytest.mark.asyncio
async def test_a_package_without_a_version_fails_the_trailing_run(
    tmp_path, monkeypatch
):
    """#2614: the finding is in the marker, and QA cannot approve over it."""
    project_dir, spec_dir, worktree = _setup(
        tmp_path, go_in_worktree=False, go_in_root=False
    )
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.test"]
    for args in (["init", "-q"], ["commit", "-q", "--allow-empty", "-m", "a"]):
        subprocess.run([*git, *args], cwd=worktree, check=True)
    record_base_sha(worktree)
    (worktree / "requirements.txt").write_text("fastapi\n")
    for args in (["add", "-A"], ["commit", "-q", "-m", "b"]):
        subprocess.run([*git, *args], cwd=worktree, check=True)

    await _run_trailing_gates_if_build_complete(spec_dir, project_dir)

    assert "fastapi in requirements.txt" in (spec_dir / "GATE_FAILURES.md").read_text()
    evidence = gate_runner.trailing_gate_evidence(spec_dir, project_dir)
    assert gate_runner.gate_outcomes_include_a_failure(evidence)


@pytest.mark.asyncio
async def test_no_route_wiring_gate_when_the_plan_has_no_http_path(
    tmp_path, monkeypatch
):
    """A gate that fires on correct work gets switched off — so a CLI/library
    build never sees it."""
    project_dir, spec_dir, worktree = _setup(
        tmp_path, go_in_worktree=True, go_in_root=False
    )
    (spec_dir / "implementation_plan.json").write_text(
        '{"phases": [{"subtasks": [{"status": "completed", "description": "Add slugify()"}]}]}'
    )
    (worktree / "tests").mkdir()
    (worktree / "tests" / "test_root.py").write_text("from app.main import app\n")
    seen = {}

    async def fake_run_gates(cwd, gates, **kw):
        seen["gates"] = [g.name for g in gates]
        return []

    monkeypatch.setattr(gate_runner, "run_gates", fake_run_gates)

    await _run_trailing_gates_if_build_complete(spec_dir, project_dir)

    assert "route-wiring" not in seen["gates"]
    assert "go-test" in seen["gates"]  # the ordinary gates still ran


@pytest.mark.asyncio
async def test_no_gates_is_recorded_not_silent(tmp_path, monkeypatch):
    # Neither worktree nor root has a recognizable project -> no gates. The fix
    # records this visibly (honest) instead of returning with no trace.
    project_dir, spec_dir, _ = _setup(tmp_path, go_in_worktree=False, go_in_root=False)

    async def boom(*a, **k):  # must never run when no gates
        raise AssertionError("run_gates called with no gates detected")

    monkeypatch.setattr(gate_runner, "run_gates", boom)

    await _run_trailing_gates_if_build_complete(spec_dir, project_dir)

    marker = spec_dir / ".trailing_gates_done"
    assert marker.exists()
    assert "no gates detected" in marker.read_text()


def _ci(worktree: Path, run: str) -> None:
    d = worktree / ".github" / "workflows"
    d.mkdir(parents=True)
    (d / "ci.yml").write_text(
        f"name: CI\njobs:\n  build:\n    steps:\n      - run: {run}\n"
    )


def _fake_gates(monkeypatch, *names: str) -> None:
    async def fake_run_gates(cwd, gates, **kw):
        return [gate_runner.GateResult(name=n, passed=True) for n in names]

    monkeypatch.setattr(gate_runner, "run_gates", fake_run_gates)


def _evidence(spec_dir: Path) -> str:
    return (spec_dir / ".trailing_gates_done").read_text().splitlines()[1]


@requires_yaml
@pytest.mark.asyncio
async def test_ci_linter_without_gate_recorded_skipped(tmp_path, monkeypatch):
    project_dir, spec_dir, worktree = _setup(
        tmp_path, go_in_worktree=True, go_in_root=False
    )
    _ci(worktree, "golangci-lint run")
    _fake_gates(monkeypatch, "go-test")

    await _run_trailing_gates_if_build_complete(spec_dir, project_dir)

    ev = _evidence(spec_dir)
    assert ev.endswith("go-test: passed, golangci-lint: skipped")
    assert not (spec_dir / "GATE_FAILURES.md").exists()
    assert gate_runner.evidence_shows_an_executed_gate(ev)
    assert set(gate_runner.gate_outcomes(ev)) <= {"passed", "failed", "skipped"}


@requires_yaml
@pytest.mark.asyncio
async def test_ci_text_never_reaches_evidence(tmp_path, monkeypatch):
    project_dir, spec_dir, worktree = _setup(
        tmp_path, go_in_worktree=True, go_in_root=False
    )
    _ci(worktree, "ktlint --reporter=plain,a:b")
    _fake_gates(monkeypatch, "go-test")

    await _run_trailing_gates_if_build_complete(spec_dir, project_dir)

    ev = _evidence(spec_dir)
    assert ev == "go-test: passed, ktlint: skipped"
    assert "a:b" not in ev
    assert "plain" not in ev
    assert gate_runner.gate_outcomes(ev) == ["passed", "skipped"]


@requires_yaml
@pytest.mark.asyncio
async def test_eslint_covered_by_npm_lint(tmp_path, monkeypatch):
    project_dir, spec_dir, worktree = _setup(
        tmp_path, go_in_worktree=False, go_in_root=False
    )
    (worktree / "package.json").write_text('{"scripts": {"lint": "eslint ."}}')
    _ci(worktree, "npx eslint .")
    _fake_gates(monkeypatch, "lint")

    await _run_trailing_gates_if_build_complete(spec_dir, project_dir)

    ev = _evidence(spec_dir)
    assert ev == "lint: passed"
    assert "eslint" not in ev


@requires_yaml
@pytest.mark.asyncio
async def test_marker_written_when_detection_raises(tmp_path, monkeypatch):
    project_dir, spec_dir, worktree = _setup(
        tmp_path, go_in_worktree=True, go_in_root=False
    )
    _ci(worktree, "ktlint")
    _fake_gates(monkeypatch, "go-test")

    def boom(*a, **k):
        raise RuntimeError("boom")

    monkeypatch.setattr(ci_discovery, "discover_ci", boom)

    await _run_trailing_gates_if_build_complete(spec_dir, project_dir)

    assert (spec_dir / ".trailing_gates_done").exists()
    assert _evidence(spec_dir) == "go-test: passed"


@requires_yaml
@pytest.mark.asyncio
async def test_lint_gate_runs_when_enabled(tmp_path, monkeypatch):
    monkeypatch.setenv("AIFACTORY_REPO_LINT_GATE", "1")
    project_dir, spec_dir, worktree = _setup(
        tmp_path, go_in_worktree=True, go_in_root=False
    )
    _ci(worktree, "ktlint")
    seen = {}

    async def fake_run_gates(cwd, gates, **kw):
        seen["gates"] = [g.name for g in gates]
        return [
            gate_runner.GateResult(name="go-test", passed=True),
            gate_runner.GateResult(name="ktlint", passed=True),
        ]

    monkeypatch.setattr(gate_runner, "run_gates", fake_run_gates)

    await _run_trailing_gates_if_build_complete(spec_dir, project_dir)

    assert "ktlint" in seen["gates"]
    assert _evidence(spec_dir) == "go-test: passed, ktlint: passed"


@requires_yaml
@pytest.mark.asyncio
async def test_failed_lint_gate_writes_gate_failures(tmp_path, monkeypatch):
    monkeypatch.setenv("AIFACTORY_REPO_LINT_GATE", "1")
    project_dir, spec_dir, worktree = _setup(
        tmp_path, go_in_worktree=True, go_in_root=False
    )
    _ci(worktree, "ktlint")

    async def fake_run_gates(cwd, gates, **kw):
        return [
            gate_runner.GateResult(name="go-test", passed=True),
            gate_runner.GateResult(
                name="ktlint",
                passed=False,
                exit_code=1,
                output_tail="Foo.kt:1:1 x",
            ),
        ]

    monkeypatch.setattr(gate_runner, "run_gates", fake_run_gates)

    await _run_trailing_gates_if_build_complete(spec_dir, project_dir)

    failures_file = spec_dir / "GATE_FAILURES.md"
    assert failures_file.exists()
    assert "## ktlint (exit 1)" in failures_file.read_text()


@requires_yaml
@pytest.mark.asyncio
async def test_skipped_lint_gate_listed_once(tmp_path, monkeypatch):
    monkeypatch.setenv("AIFACTORY_REPO_LINT_GATE", "1")
    project_dir, spec_dir, worktree = _setup(
        tmp_path, go_in_worktree=True, go_in_root=False
    )
    _ci(worktree, "ktlint")

    async def fake_run_gates(cwd, gates, **kw):
        return [
            gate_runner.GateResult(name="go-test", passed=True),
            gate_runner.GateResult(name="ktlint", passed=True, skipped=True),
        ]

    monkeypatch.setattr(gate_runner, "run_gates", fake_run_gates)

    await _run_trailing_gates_if_build_complete(spec_dir, project_dir)

    assert _evidence(spec_dir) == "go-test: passed, ktlint: skipped"


@requires_yaml
@pytest.mark.asyncio
async def test_lint_gate_off_by_default(tmp_path, monkeypatch):
    monkeypatch.delenv("AIFACTORY_REPO_LINT_GATE", raising=False)
    project_dir, spec_dir, worktree = _setup(
        tmp_path, go_in_worktree=True, go_in_root=False
    )
    _ci(worktree, "ktlint")
    seen = {}

    async def fake_run_gates(cwd, gates, **kw):
        seen["gates"] = [g.name for g in gates]
        return [gate_runner.GateResult(name="go-test", passed=True)]

    monkeypatch.setattr(gate_runner, "run_gates", fake_run_gates)

    await _run_trailing_gates_if_build_complete(spec_dir, project_dir)

    assert "ktlint" not in seen["gates"]


@pytest.mark.asyncio
async def test_a_gate_step_that_fails_says_so(tmp_path, monkeypatch, capsys):
    """It went to a debug line, so nobody saw a build without gates (#2618)."""
    project_dir, spec_dir, _ = _setup(tmp_path, go_in_worktree=True, go_in_root=False)

    async def broken(*_a, **_k):
        raise RuntimeError("no runner")

    monkeypatch.setattr(gate_runner, "run_gates", broken)
    await _run_trailing_gates_if_build_complete(spec_dir, project_dir)
    assert "Trailing gates did not run: no runner" in capsys.readouterr().out


@pytest.mark.asyncio
async def test_a_layout_conflict_is_part_of_the_result(tmp_path, monkeypatch):
    """It was only in GATE_FAILURES.md, so QA approved over it (#2618)."""
    import agents.build_layout as build_layout

    project_dir, spec_dir, _ = _setup(tmp_path, go_in_worktree=True, go_in_root=False)

    async def passing(*_a, **_k):
        return [gate_runner.GateResult(name="go-test", passed=True)]

    monkeypatch.setattr(gate_runner, "run_gates", passing)
    monkeypatch.setattr(
        build_layout, "detect_import_layout_conflicts", lambda _d: ["app is shadowed"]
    )
    await _run_trailing_gates_if_build_complete(spec_dir, project_dir)
    assert _evidence(spec_dir) == "go-test: passed, build-layout: failed"


@pytest.mark.parametrize("last,complete", [("completed", True), ("pending", False)])
def test_an_old_plan_with_chunks_is_counted(tmp_path, last, complete):
    from core.progress import is_build_complete

    plan = {
        "phases": [
            {"subtasks": [{"status": "completed"}]},
            {"chunks": [{"status": last}]},
        ]
    }
    (tmp_path / "implementation_plan.json").write_text(json.dumps(plan))
    assert is_build_complete(tmp_path) is complete
