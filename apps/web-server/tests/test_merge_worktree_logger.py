"""POST /api/tasks/{id}/worktree/merge beside a local ``.aifactory-status``.

The route once deleted that file first, and logging the removal raised a
``NameError`` (HTTP 500). It deletes nothing now (#2381); this keeps checking
that it answers with a result and leaves the file.
"""

import asyncio
import json
import subprocess
from pathlib import Path

from fastapi.responses import JSONResponse
from server.project_registry import save_projects
from server.services.http_verdict import REFUSED_STATUS


def _git(args: list[str], cwd: Path) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)


def _init_repo(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    _git(["init", "-b", "main"], path)
    _git(["config", "user.email", "t@t.t"], path)
    _git(["config", "user.name", "t"], path)
    (path / "seed.txt").write_text("seed\n")
    _git(["add", "."], path)
    _git(["commit", "-m", "seed"], path)


def test_merge_worktree_does_not_nameerror_on_blocker(tmp_path: Path) -> None:
    from server.routes import worktree_merge

    project_id, spec_id = "proj-1", "041-feat"
    project_path = tmp_path / "repo"
    _init_repo(project_path)
    # spec dir + a worktree git repo (HEAD must resolve for rev-parse).
    (project_path / ".aifactory" / "specs" / spec_id).mkdir(parents=True)
    worktree_path = project_path / ".aifactory" / "worktrees" / "tasks" / spec_id
    _init_repo(worktree_path)
    # #1073: the worktree must be on the TASK branch, not on the base branch.
    # It was on `main` -- same as the project -- and merge now refuses that
    # outright, because a worktree sitting on the base branch is the kubejob
    # case where the work lives elsewhere and merging would be a no-op merge of
    # main into itself.
    _git(["checkout", "-q", "-b", f"aifactory/{spec_id}"], worktree_path)
    (project_path / ".aifactory-status").write_text("x")

    save_projects({project_id: {"path": str(project_path), "name": project_id}})
    result = asyncio.run(
        worktree_merge.merge_worktree(f"{project_id}:{spec_id}", _access={})
    )

    # Factory#460 changed the SHAPE of a refusal, not whether one is returned:
    # a `{"success": False}` body now leaves as a 409 JSONResponse rather than a
    # 200-wrapped dict. Unwrap it so this test keeps asserting what it is for.
    if isinstance(result, JSONResponse):
        assert result.status_code == REFUSED_STATUS
        result = json.loads(bytes(result.body))
    assert isinstance(result, dict)
    assert "success" in result
    assert (project_path / ".aifactory-status").read_text() == "x"
