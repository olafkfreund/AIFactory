"""GitLab path of the PR endgame: draft MR, verify, ready, never merge (#2173).

The GitLab path talks to the vendored provider only. Every test hands the
endgame a runner that records calls and asserts it stayed empty: no ``gh`` and
no ``git`` may run for a GitLab project.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

_BACKEND = Path(__file__).resolve().parents[2] / "backend"
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

import server.services.completion_orchestration as orch  # noqa: E402
from pfactory import tfactory_client  # noqa: E402
from server.routes import github  # noqa: E402
from server.services import pr_endgame as pe  # noqa: E402
from test_merge_paused_guard import _pause  # noqa: E402
from test_pr_endgame import FakeRunner  # noqa: E402
from test_qa_gate import _write_gate_files  # noqa: E402

HEAD = "c" * 40
OTHER = "d" * 40
REPO = "group/sub/project"
PROJECT = "/api/v4/projects/group%2Fsub%2Fproject"
MR_NOTES = f"{PROJECT}/merge_requests/7/notes"
ISSUE_NOTES = f"{PROJECT}/issues/12/notes"
BRANCH = "aifactory/001-gl"


def _mr(
    sha: str = HEAD, *, draft: bool = True, pipeline: Any = "success"
) -> dict[str, Any]:
    mr: dict[str, Any] = {
        "iid": 7,
        "state": "opened",
        "sha": sha,
        "draft": draft,
        "source_branch": BRANCH,
        "target_branch": "main",
    }
    if pipeline is not None:
        mr["head_pipeline"] = {"sha": sha, "status": pipeline}
    return mr


def _open_mr(**over: Any) -> dict[str, Any]:
    return {
        "iid": 7,
        "source_branch": BRANCH,
        "target_branch": "main",
        "source_project_id": 3,
        "target_project_id": 3,
        "draft": True,
        **over,
    }


class FakeGitLab:
    """The three provider methods the GitLab endgame is allowed to use."""

    provider_type = SimpleNamespace(value="gitlab")

    def __init__(self, *mrs: dict[str, Any]) -> None:
        self.mrs = list(mrs) or [_mr()]  # scripted reads; the last one repeats
        self.opened: list[dict[str, Any]] = []  # the merge_requests collection
        self.posts: list[tuple[str, Any]] = []
        self.created: list[dict[str, Any]] = []
        self.flip = True  # `/ready` clears the draft flag
        self.move_on_ready = False  # `/ready` also lands on a new head
        self.create_error = False
        self.get_error = False
        self.on_ready: dict[str, Any] = {}  # what else changes with `/ready`
        self.lose_read_back = False  # reads fail after `/ready`
        self.gets: list[str] = []
        self.on_get: Any = None  # called with the number of each MR read

    async def api_get(self, endpoint: str, _params: Any = None) -> Any:
        self.gets.append(endpoint)
        if endpoint.endswith("/merge_requests"):
            return self.opened
        if self.get_error:
            raise RuntimeError("gitlab unavailable")
        if self.on_get:
            self.on_get(len(self.gets))
        return self.mrs.pop(0) if len(self.mrs) > 1 else self.mrs[0]

    async def api_post(self, endpoint: str, data: Any = None) -> Any:
        self.posts.append((endpoint, data))
        if (data or {}).get("body") == "/ready" and self.flip:
            for mr in self.mrs:
                mr["draft"] = False
                mr.update(self.on_ready)
                if self.move_on_ready:
                    mr["sha"] = OTHER
        if (data or {}).get("body") == "/ready" and self.lose_read_back:
            self.get_error = True
        return {}

    async def create_pr(self, **kw: Any) -> dict[str, Any]:
        self.created.append(kw)
        if self.create_error:
            raise RuntimeError("409 another open merge request already exists")
        return {"number": 7}

    def bodies(self, endpoint: str) -> list[str]:
        return [data["body"] for at, data in self.posts if at == endpoint]


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    spec_dir = tmp_path / "spec"
    spec_dir.mkdir()
    (spec_dir / "requirements.json").write_text(
        json.dumps({"provenance": {"issue_number": 12}})
    )
    w = SimpleNamespace(
        spec_dir=spec_dir,
        client=FakeGitLab(),
        refs=[],
        heads=[],
        attached=[],
        verdict={HEAD: "pass"},
        runner=FakeRunner({}),
    )

    def provider(_project_id: str, *, repo_ref: str | None = None) -> FakeGitLab:
        w.refs.append(repo_ref)
        client: FakeGitLab = w.client
        return client

    def verdict(_spec: Path, _id: str, *, head: str, **_vote: Any) -> Any:
        w.heads.append(head)
        return w.verdict.get(head)

    async def attach(
        _spec: Path, _id: str, pr: int, repo: str | None
    ) -> dict[str, Any]:
        w.attached.append((pr, repo))
        return {"sent": True}

    monkeypatch.setattr(github, "_get_project_provider", provider)
    monkeypatch.setattr(tfactory_client, "tfactory_verdict", verdict)
    monkeypatch.setattr(tfactory_client, "send_pr_attach", attach)
    monkeypatch.setattr(pe, "_pr_title_body", lambda *_a: ("title", "body"))
    monkeypatch.setattr(pe, "review_tier_note", lambda *_a, **_k: "")
    # One loop iteration and a 1 ms sleep for every run that does not end ready.
    monkeypatch.setattr(pe, "_MAX_POLL_MINUTES", 0)
    monkeypatch.setattr(pe, "_POLL_INTERVAL_SECONDS", 0.001)
    return w


async def _run(w: SimpleNamespace, **over: Any) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "spec_dir": w.spec_dir,
        "spec_id": "001-gl",
        "trusted": None,
        "worktree": w.spec_dir,
        "branch": BRANCH,
        "base": "main",
        "repo": REPO,
        "provider": "gitlab",
        "auto_merge": True,
        "project_id": "p1",
        "runner": w.runner,
        "background": False,
        **over,
    }
    result: dict[str, Any] = await pe.run_pr_endgame(**kwargs)
    return result


def _held(w: SimpleNamespace, res: dict[str, Any]) -> None:
    assert res["ready"] is False
    assert res["merged"] is False
    labels = w.client.bodies(ISSUE_NOTES)
    assert '/label ~"factory:needs-human"' in labels[-1]
    assert not any('/label ~"factory:done"' in body for body in labels)
    assert w.runner.calls == []


async def test_adopted_mr_is_verified_marked_ready_and_never_merged(world):
    res = await _run(world, adopted_pr=7)

    assert res["ok"] is True
    assert res["pr"] == 7
    assert res["ready"] is True
    assert res["merged"] is False
    assert world.runner.calls == []
    assert set(world.refs) == {f"gitlab:{REPO}"}
    assert all(at.startswith(f"{PROJECT}/") for at, _ in world.client.posts)
    notes = world.client.bodies(MR_NOTES)
    assert notes.count("/ready") == 1
    evidence = [body for body in notes if "### Verify evidence" in body]
    assert len(evidence) == 1
    assert "host CI green: yes" in evidence[0]
    assert '/label ~"factory:done"' in world.client.bodies(ISSUE_NOTES)[-1]
    assert world.client.created == []
    assert world.attached == [(7, f"gitlab:{REPO}")]


async def test_a_new_task_opens_a_draft_mr(world):
    res = await _run(world)

    assert len(world.client.created) == 1
    created = world.client.created[0]
    assert created["draft"] is True
    assert created["source_branch"] == BRANCH
    assert created["target_branch"] == "main"
    assert res["pr"] == 7
    assert res["ready"] is True
    assert res["merged"] is False
    assert world.runner.calls == []


async def test_a_head_that_moves_after_the_verdict_is_not_marked_ready(world):
    world.client = FakeGitLab(_mr(HEAD), _mr(OTHER))

    res = await _run(world, adopted_pr=7)

    _held(world, res)
    assert "/ready" not in world.client.bodies(MR_NOTES)


async def test_an_mr_that_stays_a_draft_is_not_ready(world):
    world.client.flip = False

    res = await _run(world, adopted_pr=7)

    _held(world, res)
    assert world.client.bodies(MR_NOTES).count("/ready") == 1


async def test_a_new_mr_on_another_head_than_the_reviewed_one_is_refused(world):
    res = await _run(world, expected_head=OTHER)

    assert res == {"ok": False, "reason": "head_mismatch", "pr": 7}
    assert "/ready" not in world.client.bodies(MR_NOTES)
    assert world.runner.calls == []


async def test_no_project_means_no_provider_and_no_command(world):
    res = await _run(world, project_id=None)

    assert res["ok"] is False
    assert res["reason"] == "provider_unavailable"
    assert world.runner.calls == []
    assert world.client.posts == []


async def test_a_head_that_moves_during_ready_goes_back_to_draft(world):
    world.client.move_on_ready = True

    res = await _run(world, adopted_pr=7)

    _held(world, res)
    notes = world.client.bodies(MR_NOTES)
    assert notes.index("/draft") > notes.index("/ready")


async def test_an_unavailable_verdict_holds_and_says_so(world):
    """The expected live result until TFactory can verify a GitLab project."""
    world.verdict = {}

    res = await _run(world, adopted_pr=7)

    _held(world, res)
    notes = world.client.bodies(MR_NOTES)
    assert "/ready" not in notes
    assert len(notes) == 1
    assert "Verdict: hold" in notes[0]
    assert "Merge gate: held" in notes[0]


@pytest.mark.parametrize("pipeline", ["failed", None])
async def test_the_pipeline_is_evidence_and_does_not_decide(world, pipeline):
    world.client = FakeGitLab(_mr(pipeline=pipeline))

    res = await _run(world, adopted_pr=7)

    assert res["ready"] is True
    evidence = [b for b in world.client.bodies(MR_NOTES) if "Verify evidence" in b]
    assert "host CI green: no" in evidence[0]


async def test_the_verdict_is_asked_for_the_exact_mr_head(world, monkeypatch):
    def no_writeback(*_a: Any, **_k: Any) -> None:
        raise AssertionError("writeback_base must not run for a GitLab MR")

    monkeypatch.setattr("server.services.tf_writeback.writeback_base", no_writeback)

    res = await _run(world, adopted_pr=7)

    assert res["ready"] is True
    assert world.heads == [HEAD]


async def test_a_failed_create_continues_with_the_one_matching_draft_mr(world):
    world.client.create_error = True
    world.client.opened = [_open_mr()]

    res = await _run(world)

    assert res["pr"] == 7
    assert res["ready"] is True


@pytest.mark.parametrize(
    "opened",
    [
        [],
        [_open_mr(), _open_mr(iid=8)],
        [_open_mr(target_branch="release")],
        [_open_mr(source_project_id=4)],
        [_open_mr(draft=False)],
    ],
    ids=["none", "two", "other-base", "fork", "already-ready"],
)
async def test_a_failed_create_adopts_nothing_ambiguous(world, opened):
    world.client.create_error = True
    world.client.opened = opened

    res = await _run(world)

    assert res["ok"] is False
    assert res["reason"] == "create_pr_error"
    assert world.client.posts == []


async def test_a_new_mr_read_back_on_another_base_or_ready_is_refused(world):
    world.client = FakeGitLab({**_mr(), "target_branch": "release"})
    res = await _run(world)
    assert res["reason"] == "create_pr_error"
    assert world.client.posts == []

    world.client = FakeGitLab(_mr(draft=False))
    res = await _run(world)
    assert res["reason"] == "create_pr_error"
    assert world.client.posts == []


async def test_quick_actions_in_the_description_are_inert(world, monkeypatch):
    monkeypatch.setattr(
        pe, "_pr_title_body", lambda *_: ("t", "x\n/target_branch evil")
    )
    await _run(world)
    lines = world.client.created[0]["body"].splitlines()
    assert not any(line.lstrip().startswith("/") for line in lines)


async def test_an_unreadable_new_mr_is_head_unavailable(world):
    world.client.get_error = True

    res = await _run(world)

    assert res == {"ok": False, "reason": "head_unavailable", "pr": 7}
    assert world.client.posts == []


@pytest.mark.parametrize("head", ["head-sha-1", None])
async def test_completion_reads_an_adopted_gitlab_head_without_gh(
    tmp_path: Path, head: str | None
) -> None:
    spec_id = "025-endgame"
    spec_dir = tmp_path / ".aifactory" / "specs" / spec_id
    _write_gate_files(spec_dir, head_sha="head-sha-1")
    (spec_dir / "implementation_plan.json").write_text(
        json.dumps({"phases": [{"name": "build", "subtasks": []}]})
    )
    (spec_dir / "memory").mkdir(exist_ok=True)
    (spec_dir / "memory" / "build_commits.json").write_text(
        json.dumps({"commits": [{"hash": "head-sha-1", "subtask_id": "1.1"}]})
    )
    endgame = AsyncMock(return_value={"ok": True, "pr": 17})
    mr_head = AsyncMock(return_value=head)

    def no_gh(*_a: Any, **_k: Any) -> None:
        raise AssertionError("gh must not read a GitLab MR head")

    ctx = {
        "worktree": tmp_path,
        "branch": BRANCH,
        "base": "main",
        "repo": REPO,
        "provider": "gitlab",
        "adopted_pr": 17,
    }
    with (
        patch("server.services.completion.emit_terminal_completion"),
        patch(
            "pfactory.tfactory_client.maybe_auto_handoff_tfactory",
            new=AsyncMock(return_value={"sent": False}),
        ),
        patch(
            "server.services.completion_orchestration.handoff_contract",
            return_value={"provenance": {"pr_number": 17}},
        ),
        patch.object(pe, "is_auto_pr_enabled", return_value=False),
        patch.object(pe, "gather_pr_context", return_value=ctx),
        patch.object(pe, "gitlab_mr_head", mr_head, create=True),
        patch.object(pe, "_pr_head", no_gh),
        patch("server.services.merger._ref_sha", return_value="head-sha-1"),
        patch.object(pe, "resolve_pr_reviewer", return_value="copilot"),
        patch.object(pe, "run_pr_endgame", endgame),
        patch(
            "server.services.merger.process_one",
            lambda *_a, **_k: {"action": "skipped", "reason": "qa_missing"},
        ),
    ):
        await orch.run_terminal_completion(
            spec_dir=spec_dir,
            project_path=tmp_path,
            spec_id=spec_id,
            task_id=f"proj:{spec_id}",
            backend_path=_BACKEND,
            is_terminal=True,
            is_completed=True,
            terminal_status="completed",
            logger=logging.getLogger(__name__),
        )

    mr_head.assert_awaited_once_with("proj", REPO, 17)
    if head is None:
        endgame.assert_not_awaited()
        return
    endgame.assert_awaited_once()
    assert endgame.await_args is not None
    assert endgame.await_args.kwargs["provider"] == "gitlab"
    assert endgame.await_args.kwargs["expected_head"] == "head-sha-1"


CHANGED = [{"target_branch": "release"}, {"source_branch": "other"}]


CLOSED = [{"state": "closed"}, {"state": "merged"}, {"state": None}]


@pytest.mark.parametrize("change", [*CHANGED, *CLOSED, {"sha": OTHER}])
async def test_an_mr_changed_after_the_verdict_is_not_marked_ready(world, change):
    # reads: head, head again, then the read right before `/ready`
    world.client = FakeGitLab(_mr(), _mr(), {**_mr(), **change})

    res = await _run(world, adopted_pr=7)

    _held(world, res)
    assert "/ready" not in world.client.bodies(MR_NOTES)


@pytest.mark.parametrize("change", CHANGED)
async def test_a_branch_changed_during_ready_goes_back_to_draft(world, change):
    world.client.on_ready = change

    res = await _run(world, adopted_pr=7)

    _held(world, res)
    notes = world.client.bodies(MR_NOTES)
    assert notes.index("/draft") > notes.index("/ready")


async def test_an_unreadable_mr_after_ready_goes_back_to_draft(world):
    world.client.lose_read_back = True

    res = await _run(world, adopted_pr=7)

    _held(world, res)
    assert "/draft" in world.client.bodies(MR_NOTES)


async def test_a_paused_task_is_not_marked_ready(world):
    _pause(world.spec_dir, "needs_input")

    res = await _run(world, adopted_pr=7)

    _held(world, res)
    assert "/ready" not in world.client.bodies(MR_NOTES)


async def test_a_paused_task_opens_no_mr(world):
    _pause(world.spec_dir, "needs_input")

    res = await _run(world)

    assert res == {"ok": False, "reason": "paused"}
    assert world.client.created == []


async def test_another_verified_commit_is_never_compared_with_gh(world, monkeypatch):
    """#2171 compares trees through ``gh``; a GitLab MR holds instead."""
    world.verdict = {}
    monkeypatch.setattr(tfactory_client, "tfactory_verified_sha", lambda *_a: OTHER)

    res = await _run(world, adopted_pr=7)

    _held(world, res)


async def test_a_comment_approval_releases_nothing(world):
    """No verdict: nobody is asked who commented, so no comment can approve."""
    world.verdict = {}

    res = await _run(world, adopted_pr=7, review_tier="human")

    _held(world, res)
    assert "/ready" not in world.client.bodies(MR_NOTES)
    assert set(world.client.gets) == {f"{PROJECT}/merge_requests/7"}


def _poll_again(monkeypatch: pytest.MonkeyPatch, on_sleep: Any = None) -> None:
    """Let the watcher poll for a minute, without waiting."""
    real = asyncio.sleep

    async def sleep(_seconds: float) -> None:
        if on_sleep:
            on_sleep()
        await real(0)

    monkeypatch.setattr(pe, "_MAX_POLL_MINUTES", 1)
    monkeypatch.setattr(pe, "_POLL_INTERVAL_SECONDS", 20)
    monkeypatch.setattr(pe.asyncio, "sleep", sleep)


async def test_one_failed_read_before_ready_is_retried(world, monkeypatch):
    _poll_again(monkeypatch)

    def fail_third(n: int) -> None:  # head, head again, read before `/ready`
        if n == 3:
            raise RuntimeError("gitlab unavailable")

    world.client.on_get = fail_third

    res = await _run(world, adopted_pr=7)

    assert res["ready"] is True
    assert world.client.bodies(MR_NOTES).count("/ready") == 1


async def test_a_pause_during_the_last_read_holds_ready_until_lifted(
    world, monkeypatch
):
    ready_while_paused: list[bool] = []

    def lift() -> None:
        ready_while_paused.append("/ready" in world.client.bodies(MR_NOTES))
        (world.spec_dir / "task_control.json").unlink(missing_ok=True)

    _poll_again(monkeypatch, lift)

    def pause_on_third_read(n: int) -> None:
        if n == 3:
            _pause(world.spec_dir, "needs_input")

    world.client.on_get = pause_on_third_read

    res = await _run(world, adopted_pr=7)

    assert ready_while_paused[0] is False
    assert res["ready"] is True
    assert world.client.bodies(MR_NOTES).count("/ready") == 1


async def test_a_pipeline_of_another_commit_is_not_green(world):
    mr = _mr()
    mr["head_pipeline"]["sha"] = OTHER
    world.client = FakeGitLab(mr)

    await _run(world, adopted_pr=7)

    notes = world.client.bodies(MR_NOTES)
    assert any("host CI green: no" in body for body in notes)
