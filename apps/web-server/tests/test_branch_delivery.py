"""#2666: a build that could not push is delivered by the server.

Real git against a real bare repository; only the object store is in memory.
"""

from __future__ import annotations

import asyncio
import errno
import hashlib
import io
import json
import logging
import os
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

import pytest
import server.services.branch_delivery as bd
import server.services.completion_orchestration as orch
from core import artifact_store, workspace_fetch
from fastapi import HTTPException
from server.project_registry import save_projects
from server.routes import pr
from server.services import agent_kubejob, question_pause
from server.services.agent_service import AgentService
from server.services.build_backend import GatedTaskRefusedError
from server.services.question_guards import require_unpaused
from server.services.task_branch import record_branch
from server.services.task_control import read_control, write_control

SPEC = "001-x"
BRANCH = f"aifactory/{SPEC}"
RUN = "a" * 32
EXPIRED = "Invalid username or token. Password authentication is not supported"


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],  # noqa: S607
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def commit(repo: Path, name: str, text: str = "x\n") -> str:
    (repo / name).write_text(text)
    git(repo, "add", name)
    git(repo, "commit", "-qm", name)
    return git(repo, "rev-parse", "HEAD")


class Store:
    """The object store in memory; ``down`` makes every read fail."""

    def __init__(self) -> None:
        self.real = artifact_store._fake_store()
        self.down = False

    def put_bytes(self, *a: Any, **k: Any) -> Any:
        return self.real.put_bytes(*a, **k)

    def get_bytes(self, *a: Any, **k: Any) -> Any:
        if self.down:
            raise TimeoutError("object store timed out")
        try:
            return self.real.get_bytes(*a, **k)
        except KeyError as exc:  # as S3 says it
            missing = OSError("no such key")
            missing.response = {"Error": {"Code": "NoSuchKey"}}  # type: ignore[attr-defined]
            raise missing from exc


class World:
    def __init__(self, tmp: Path, store: Store) -> None:
        self.store = store
        self.origin = tmp / "origin.git"
        git(tmp, "init", "-q", "--bare", "-b", "main", str(self.origin))
        self.project = tmp / "project"
        git(tmp, "clone", "-q", str(self.origin), str(self.project))
        git(self.project, "checkout", "-q", "-B", "main")
        self.start = commit(self.project, "base.txt")
        git(self.project, "push", "-q", "origin", "main")
        git(self.project, "fetch", "-q")
        self.spec_dir = self.project / ".aifactory" / "specs" / SPEC
        self.spec_dir.mkdir(parents=True)
        (self.spec_dir / "task_metadata.json").write_text('{"base_branch": "main"}')
        (self.spec_dir / "implementation_plan.json").write_text(
            json.dumps({"phases": [{"name": "b", "subtasks": []}]})
        )
        # the Job's own folder
        self.job = tmp / "job"
        git(tmp, "clone", "-q", str(self.origin), str(self.job))
        self.wt = self.job / ".aifactory" / "worktrees" / "tasks" / SPEC
        git(self.job, "worktree", "add", "-q", "-b", BRANCH, str(self.wt))

    def dispatch(self, run: str = RUN) -> None:
        record_branch(self.project, SPEC, BRANCH)
        (self.spec_dir / ".qa_evidence_run").write_text(run)
        bd.begin(self.spec_dir, run, self.start)
        bd._update(self.spec_dir, run, origin_tip=self.remote())
        os.environ["AIFACTORY_QA_RUN_ID"] = run

    def refuse(self, message: str | None) -> None:
        hook = self.origin / "hooks" / "pre-receive"
        hook.unlink(missing_ok=True)
        if message:
            hook.write_text(f"#!/bin/sh\necho '{message}' >&2\nexit 1\n")
            hook.chmod(0o755)

    def job_ends(self, refusal: str | None = EXPIRED) -> None:
        """The Job pushes; GitHub answers with ``refusal``; then it is reachable."""
        self.refuse(refusal)
        workspace_fetch.maybe_push_workspace_branch(self.job, SPEC)
        self.refuse(None)
        bd.mark_settling(self.spec_dir)

    def report(self, **changes: Any) -> None:
        key = workspace_fetch.push_report_key(SPEC, RUN)
        report: dict[str, Any] = json.loads(self.store.real.get_bytes(key))
        self.store.put_bytes(key, json.dumps({**report, **changes}).encode())

    def remote(self, branch: str = BRANCH) -> str:
        out = git(self.project, "ls-remote", str(self.origin), f"refs/heads/{branch}")
        return out.split("\t")[0]

    def settle(self) -> bd.Settled:
        return bd.settle(self.project, self.spec_dir, SPEC)

    def due(self) -> None:
        """Let the waiting time pass."""
        bd._update(self.spec_dir, RUN, next=0)

    def record(self) -> dict[str, Any]:
        rec: dict[str, Any] | None = bd.read(self.spec_dir)
        assert rec is not None
        return rec


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    store = Store()
    monkeypatch.setattr(artifact_store, "ArtifactStore", lambda *_a, **_k: store)
    monkeypatch.setenv("WORKSPACE_URI", "s3://bucket/key")
    monkeypatch.setenv("AIFACTORY_QA_RUN_ID", RUN)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    w = World(tmp_path, store)
    w.dispatch()
    return w


# ── O1, O2: delivery and later tries ────────────────────────────────────────


def test_expired_token_is_delivered_by_the_server(world: World) -> None:
    head = commit(world.wt, "work.txt")
    world.job_ends()
    assert world.remote() == ""
    assert world.settle().state == "delivered"
    assert world.remote() == head
    assert world.record()["sha"] == head
    sha_key = workspace_fetch._build_sha_key(SPEC)
    assert world.store.get_bytes(sha_key).decode() == head
    assert not (world.spec_dir / "build_push_failed.json").exists()


def test_normal_push_needs_no_delivery(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    head = commit(world.wt, "work.txt")
    world.job_ends(refusal=None)
    monkeypatch.setattr(bd, "deliver", lambda *_a, **_k: pytest.fail("no delivery"))
    assert world.settle() == bd.Settled("delivered")
    assert world.remote() == head


def test_store_timeout_is_pending_then_delivered_after_a_restart(world: World) -> None:
    head = commit(world.wt, "work.txt")
    world.job_ends()
    world.store.down = True
    assert world.settle().state == "pending"
    assert bd.settling(world.spec_dir)
    assert not bd.due(world.spec_dir)  # waits before the next try
    world.store.down = False
    world.due()
    assert bd.due(world.spec_dir)
    assert world.settle().state == "delivered"
    assert world.remote() == head


def test_unreadable_report_fails_at_last_and_says_it_may_be_on_github(
    world: World,
) -> None:
    commit(world.wt, "work.txt")
    world.job_ends()
    world.store.down = True
    states = []
    for _ in range(len(bd.WAITS) + 1):
        states.append(world.settle())
        world.due()
    assert [s.state for s in states] == ["pending"] * len(bd.WAITS) + ["failed"]
    assert "may already be on GitHub" in states[-1].reason
    assert not bd.settling(world.spec_dir)


def test_bundle_without_its_report_is_never_a_success(world: World) -> None:
    head = commit(world.wt, "work.txt")
    world.job_ends()
    del world.store.real._s3.objects[
        (world.store.real.config.bucket, workspace_fetch.push_report_key(SPEC, RUN))
    ]
    for _ in range(len(bd.WAITS)):
        assert world.settle().state == "pending"
        world.due()
    last = world.settle()
    assert last.state == "failed"
    assert "A copy of the work is kept" in last.reason
    assert bd.deliver_kept(world.project, world.spec_dir, SPEC) is None
    assert world.remote() == head


def test_damaged_record_is_not_a_success(world: World) -> None:
    head = commit(world.wt, "work.txt")
    world.job_ends()
    (world.spec_dir / bd.RECORD).write_text("{")
    assert bd.settling(world.spec_dir)
    assert world.settle().state == "failed"  # no start commit: nothing to compare
    assert world.remote() == ""
    assert head


def test_repeated_delivery_is_harmless(world: World) -> None:
    head = commit(world.wt, "work.txt")
    world.job_ends()
    git(world.wt, "push", "-q", str(world.origin), f"HEAD:{BRANCH}")
    assert world.settle().state == "delivered"
    assert world.remote() == head


def test_two_servers_push_the_same_commit_at_once(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without a lock between them the slower one is refused, yet all is well."""
    head = commit(world.wt, "work.txt")
    world.job_ends()
    real = bd._git

    def raced(repo: Path, *args: str, **k: Any) -> subprocess.CompletedProcess[str]:
        if args[0] == "push":  # the other server was faster, after our ls-remote
            git(world.wt, "push", "-q", str(world.origin), f"HEAD:{BRANCH}")
            text = f"! [remote rejected] {BRANCH} (cannot lock ref: already exists)"
            return subprocess.CompletedProcess([], 1, "", text)
        res: subprocess.CompletedProcess[str] = real(repo, *args, **k)
        return res

    monkeypatch.setattr(bd, "_git", raced)
    assert world.settle().state == "delivered"
    assert world.remote() == head


# ── origin decides ──────────────────────────────────────────────────────────


def _forget_report(world: World) -> None:
    key = workspace_fetch.push_report_key(SPEC, RUN)
    del world.store.real._s3.objects[(world.store.real.config.bucket, key)]


@pytest.mark.parametrize("claimed", ["", "not a commit", "f" * 40])
def test_reported_push_counts_only_when_origin_has_it(
    world: World, claimed: str
) -> None:
    commit(world.wt, "work.txt")
    world.job_ends(refusal=None)
    world.report(pushed=claimed)
    for _ in bd.WAITS:
        assert world.settle().state == "pending"
    last = world.settle()
    assert last.state == "failed"
    assert "does not have that commit" in last.reason


def test_reported_push_below_newer_commits_counts(world: World) -> None:
    head = commit(world.wt, "work.txt")
    world.job_ends(refusal=None)
    commit(world.wt, "later.txt")
    git(world.wt, "push", "-q", str(world.origin), f"HEAD:{BRANCH}")
    assert world.settle().state == "delivered"
    assert world.record()["sha"] == head


def test_older_image_without_a_report_is_delivered_by_origin(world: World) -> None:
    head = commit(world.wt, "work.txt")
    world.job_ends(refusal=None)
    _forget_report(world)
    assert world.settle().state == "delivered"
    assert world.record()["sha"] == head


def test_branch_of_an_earlier_run_is_not_this_runs_work(world: World) -> None:
    commit(world.wt, "earlier.txt")
    git(world.wt, "push", "-q", str(world.origin), f"HEAD:{BRANCH}")
    world.dispatch()  # the same start commit, and a fresh commit date on origin
    world.job_ends()
    world.store.real._s3.objects.clear()
    assert world.settle().state == "pending"


def test_no_report_and_no_known_tip_is_no_proof(world: World) -> None:
    bd._update(world.spec_dir, RUN, origin_tip=None)  # GitHub was down at the start
    commit(world.wt, "work.txt")
    world.job_ends(refusal=None)
    _forget_report(world)
    for _ in bd.WAITS:
        assert world.settle().state == "pending"
    last = world.settle()
    assert last.state == "failed"
    assert "before this build is not known" in last.reason


def test_tip_of_origin_at_dispatch(world: World) -> None:
    def tip() -> str | None:
        found: str | None = bd.origin_tip(world.project, world.spec_dir, SPEC)
        return found

    assert tip() == ""
    head = commit(world.wt, "work.txt")
    git(world.wt, "push", "-q", str(world.origin), f"HEAD:{BRANCH}")
    assert tip() == head
    world.origin.rename(world.origin.with_name("away"))
    assert tip() is None


def test_token_that_cannot_be_made_now_is_tried_again(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    commit(world.wt, "work.txt")
    world.job_ends()
    with monkeypatch.context() as down:
        down.setattr(bd, "runner_github_env", Mock(side_effect=RuntimeError("503")))
        assert world.settle().state == "pending"
    assert world.settle().state == "delivered"


def test_by_hand_an_unreadable_store_is_not_an_empty_one(world: World) -> None:
    commit(world.wt, "work.txt")
    world.job_ends("permission denied")
    world.settle()
    world.store.down = True
    text = bd.deliver_kept(world.project, world.spec_dir, SPEC)
    assert text is not None
    assert "could not be read from the object store" in text


def test_bundle_header_is_bounded() -> None:
    sha = "1" * 40
    tip = f"{sha} refs/heads/{BRANCH}\n"
    two = io.BytesIO(f"# v2 git bundle\n{tip}{tip}not a header line".encode())
    with pytest.raises(bd.DeliveryRefusedError, match="more than one branch"):
        bd._bundle_tip(two, BRANCH)
    many = io.BytesIO(b"# v2 git bundle\n" + f"-{sha} x\n".encode() * 20000)
    with pytest.raises(bd.DeliveryRefusedError, match="damaged"):
        bd._bundle_tip(many, BRANCH)
    assert many.tell() < 100_000


# ── O5: what is refused ─────────────────────────────────────────────────────


def _bundle(world: World, repo: Path, *revs: str) -> None:
    path = repo / "b.bundle"
    git(repo, "bundle", "create", "-q", str(path), *revs)
    world.store.put_bytes(workspace_fetch.bundle_key(SPEC, RUN), path.read_bytes())


def _refused(world: World, text: str) -> None:
    settled = world.settle()
    assert settled.state == "failed"
    assert text in settled.reason
    assert world.remote() == ""


def test_other_branch_in_the_bundle_is_refused(world: World) -> None:
    commit(world.wt, "work.txt")
    world.job_ends()
    git(world.wt, "branch", "-m", "aifactory/002-other")
    _bundle(world, world.wt, "aifactory/002-other", "--not", "--remotes=origin")
    _refused(world, "another branch")


@pytest.mark.parametrize("branch", ["main", "-x", "a..b"])
def test_base_or_unsafe_branch_is_refused(world: World, branch: str) -> None:
    commit(world.wt, "work.txt")
    world.job_ends()
    record_branch(world.project, SPEC, branch)
    before = world.remote("main")
    _refused(world, "not a task branch")
    assert world.remote("main") == before


def test_unrelated_history_is_refused(world: World, tmp_path: Path) -> None:
    commit(world.wt, "work.txt")
    world.job_ends()
    other = tmp_path / "other"
    git(tmp_path, "init", "-q", "-b", BRANCH, str(other))
    head = commit(other, "evil.txt")
    _bundle(world, other, BRANCH)
    world.report(sha=head)
    _refused(world, "does not continue")


def test_diverged_branch_on_origin_is_not_overwritten(
    world: World, tmp_path: Path
) -> None:
    commit(world.wt, "work.txt")
    world.job_ends()
    other = tmp_path / "other"
    git(tmp_path, "clone", "-q", str(world.origin), str(other))
    theirs = commit(other, "theirs.txt")
    git(other, "push", "-q", "origin", f"HEAD:{BRANCH}")
    settled = world.settle()
    assert settled.state == "failed"
    assert "commits that this work does not contain" in settled.reason
    assert world.remote() == theirs


def test_damaged_object_is_refused(world: World) -> None:
    commit(world.wt, "work.txt")
    blob = git(world.wt, "rev-parse", "HEAD:work.txt")
    inner = subprocess.run(
        ["git", "mktree"],  # noqa: S607
        cwd=world.wt,
        input=f"100644 blob {blob}\tconfig\n",
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    tree = subprocess.run(
        ["git", "mktree"],  # noqa: S607
        cwd=world.wt,
        input=f"040000 tree {inner}\t.git\n",
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    bad = git(world.wt, "commit-tree", tree, "-p", "HEAD", "-m", "bad")
    git(world.wt, "update-ref", f"refs/heads/{BRANCH}", bad)
    world.job_ends()
    _refused(world, "damaged")


def test_missing_base_is_refused(world: World, tmp_path: Path) -> None:
    world.job_ends()
    other = tmp_path / "other"
    git(tmp_path, "init", "-q", "-b", BRANCH, str(other))
    commit(other, "a.txt")
    head = commit(other, "b.txt")
    _bundle(world, other, BRANCH, "^HEAD~1")
    world.report(kept=True, kind="expired", sha=head)
    _refused(world, "damaged")


def test_too_large_is_refused_by_the_server(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    commit(world.wt, "work.txt")
    world.job_ends()
    monkeypatch.setattr(workspace_fetch, "BUNDLE_MAX_BYTES", 10)
    _refused(world, "too large")


def test_deliveries_run_one_at_a_time(world: World) -> None:
    commit(world.wt, "work.txt")
    world.job_ends()
    with bd._ONE_AT_A_TIME:
        t = threading.Thread(target=world.settle)
        t.start()
        time.sleep(0.5)
        assert world.remote() == ""
    t.join(30)
    assert world.remote() != ""


# ── O6: other refusals, and by hand ─────────────────────────────────────────


def test_refused_push_keeps_its_message_and_is_not_retried(world: World) -> None:
    commit(world.wt, "work.txt")
    world.job_ends("GH006: Protected branch update failed")
    settled = world.settle()
    assert settled.state == "failed"
    assert "GH006: Protected branch" in settled.reason
    assert "A copy of the work is kept" in settled.reason
    assert world.remote() == ""


def test_secret_shapes_do_not_reach_the_task(world: World) -> None:
    commit(world.wt, "work.txt")
    world.job_ends("denied https://user:hunter2secret@github.com ghp_" + "A" * 36)
    reason = world.settle().reason
    assert "denied" in reason
    assert "hunter2secret" not in reason
    assert "ghp_A" not in reason


def test_by_hand_the_check_comes_before_the_push(world: World) -> None:
    head = commit(world.wt, "work.txt")
    world.job_ends("permission denied")
    world.settle()
    seen: list[str] = []

    def no(sha: str) -> str:
        seen.append(sha)
        return "QA gate failed"

    deliver = bd.deliver_kept
    assert deliver(world.project, world.spec_dir, SPEC, no) == "QA gate failed"
    assert seen == [head]
    assert world.remote() == ""
    assert deliver(world.project, world.spec_dir, SPEC, lambda _s: None) is None
    assert world.remote() == head
    assert bd.unfinished(world.spec_dir)  # the loop now sends "completed"


def _qa_evidence(spec_dir: Path, head: str) -> None:
    report = b"# QA Report\nApproved\n"
    (spec_dir / "qa_evidence_report.md").write_bytes(report)
    (spec_dir / "qa_evidence.json").write_text(
        json.dumps(
            {
                "status": "approved",
                "reviewer": {"model": "opus"},
                "reviewed_head": head,
                "report_sha256": hashlib.sha256(report).hexdigest(),
            }
        )
    )
    (spec_dir / "model_identities.json").write_text(
        json.dumps([{"phase": "coding", "model": "sonnet"}])
    )


def _create_pr() -> dict[str, Any]:
    async def route() -> Any:
        return await pr.create_pr_from_task(f"p:{SPEC}", _access={})

    result = asyncio.run(route())
    body: dict[str, Any] = (
        result if isinstance(result, dict) else json.loads(bytes(result.body))
    )
    return body


def test_create_pr_leaves_origin_alone_when_the_qa_gate_refuses(world: World) -> None:
    head = commit(world.wt, "work.txt")
    world.job_ends("permission denied")
    world.settle()
    save_projects({"p": {"path": str(world.project), "name": "p"}})
    _qa_evidence(world.spec_dir, "0" * 40)  # QA saw another commit
    body = _create_pr()
    assert body["success"] is False
    assert "qa_stale" in body["error"]
    assert world.remote() == ""

    _qa_evidence(world.spec_dir, head)

    def gh(args: list[str], **_k: Any) -> dict[str, Any]:
        found = [{"number": 7, "state": "OPEN", "url": "u", "headRefOid": head}]
        listing = args[:2] == ["pr", "list"]
        return {"success": True, "output": json.dumps(found) if listing else ""}

    with (
        patch("server.services.approval.run_gh_command", gh),
        patch("server.routes.github.run_gh_command", gh),
        patch("server.routes.github._use_provider_api", return_value=False),
    ):
        body = _create_pr()
    assert body["success"] is True, body
    assert world.remote() == head


def test_create_pr_leaves_origin_alone_when_paused_meanwhile(world: World) -> None:
    commit(world.wt, "work.txt")
    world.job_ends("permission denied")
    world.settle()

    def paused_now(_sha: str) -> None:
        write_control(
            world.spec_dir, status="human_review", review_reason="needs_input"
        )
        require_unpaused(world.spec_dir)

    with pytest.raises(HTTPException):
        bd.deliver_kept(world.project, world.spec_dir, SPEC, paused_now)
    assert world.remote() == ""


# ── O4: a question ──────────────────────────────────────────────────────────


def test_checkpoint_is_delivered_before_the_resume(world: World) -> None:
    head = commit(world.wt, "wip.txt")
    world.job_ends("permission denied")
    bd.settle_pause(world.project, world.spec_dir, SPEC, "needs_input")
    assert not bd.settling(world.spec_dir)  # the answer may start the task
    bd.require_checkpoint(world.project, world.spec_dir, SPEC)
    assert world.remote() == head


def test_resume_is_refused_while_the_checkpoint_is_missing(world: World) -> None:
    commit(world.wt, "wip.txt")
    world.job_ends()
    world.refuse("permission denied")
    bd.settle_pause(world.project, world.spec_dir, SPEC, "needs_input")
    with pytest.raises(bd.DeliveryRefusedError, match="permission denied"):
        bd.require_checkpoint(world.project, world.spec_dir, SPEC)


def test_unreported_checkpoint_is_looked_for_again_at_the_resume(world: World) -> None:
    head = commit(world.wt, "wip.txt")
    world.job_ends(refusal=None)
    _forget_report(world)
    away = world.origin.with_name("away")
    world.origin.rename(away)  # GitHub is down at the pause
    bd.settle_pause(world.project, world.spec_dir, SPEC, "needs_input")
    with pytest.raises(bd.DeliveryRefusedError):
        bd.require_checkpoint(world.project, world.spec_dir, SPEC)
    away.rename(world.origin)
    assert bd.require_checkpoint(world.project, world.spec_dir, SPEC) == head


def test_other_pause_asks_for_no_checkpoint(world: World) -> None:
    bd.mark_settling(world.spec_dir)  # the Job stopped before any push
    bd.settle_pause(world.project, world.spec_dir, SPEC, "plan_review")
    assert not bd.settling(world.spec_dir)
    bd.require_checkpoint(world.project, world.spec_dir, SPEC)


# ── O3: the state, the event and a new start ────────────────────────────────


@pytest.fixture
def events(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str | None]]:
    sent: list[tuple[str, str | None]] = []

    def emit(*_a: Any, **k: Any) -> dict[str, Any]:
        sent.append((k["status"], k.get("halt_reason")))
        return {"_delivered": True}

    monkeypatch.setattr("server.services.completion.emit_terminal_completion", emit)
    monkeypatch.setattr(orch, "_build_wrote_nothing", lambda *_a: False)
    monkeypatch.setattr(orch, "_publish_build", AsyncMock(return_value={}))
    return sent


async def _complete(world: World) -> str:
    status: str = await orch.run_terminal_completion(
        spec_dir=world.spec_dir,
        project_path=world.project,
        spec_id=SPEC,
        task_id=f"p:{SPEC}",
        backend_path=None,
        is_terminal=True,
        is_completed=True,
        terminal_status="completed",
        logger=logging.getLogger("test"),
    )
    return status


@pytest.mark.asyncio
async def test_final_failure_reaches_the_task_and_the_event(
    world: World, events: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    commit(world.wt, "work.txt")
    world.job_ends("GH006: Protected branch update failed")
    status = await _complete(world)
    assert status == "failed"
    svc = AgentService.__new__(AgentService)
    monkeypatch.setattr(AgentService, "_safe_emit_task_status", AsyncMock())
    monkeypatch.setattr(AgentService, "_safe_emit_task_update", AsyncMock())
    await svc._update_plan_status(world.project, SPEC, status, f"p:{SPEC}")
    control = read_control(world.spec_dir)
    assert (control["status"], control["reviewReason"]) == (
        "human_review",
        "branch_push_failed",
    )
    assert "GH006" in control["reviewDetail"]
    assert len(events) == 1  # fired once, by two callers
    assert events[0][0] == "failed"
    assert events[0][1].startswith("branch_push_failed: ")
    assert "GH006" in events[0][1]

    # a later delivery by hand still announces "completed"
    assert bd.deliver_kept(world.project, world.spec_dir, SPEC) is None
    assert await _complete(world) == "completed"
    assert [e[0] for e in events] == ["failed", "completed"]


@pytest.mark.asyncio
async def test_pending_delivery_sends_nothing(world: World, events: list[Any]) -> None:
    commit(world.wt, "work.txt")
    world.job_ends()
    world.store.down = True
    assert await _complete(world) == "in_progress"
    assert events == []
    assert read_control(world.spec_dir)["status"] == "in_progress"
    world.store.down = False
    world.due()
    assert await _complete(world) == "completed"
    assert [e[0] for e in events] == ["completed"]


@pytest.mark.asyncio
@pytest.mark.usefixtures("events")
async def test_killed_job_does_not_wait_for_a_report(
    world: World,
) -> None:
    assert world.record()["state"] == "building"
    assert (
        await orch.run_terminal_completion(
            spec_dir=world.spec_dir,
            project_path=world.project,
            spec_id=SPEC,
            task_id=f"p:{SPEC}",
            backend_path=None,
            is_terminal=True,
            is_completed=False,
            terminal_status="failed",
            logger=logging.getLogger("test"),
        )
        == "failed"
    )
    assert not bd.settling(world.spec_dir)


@pytest.mark.asyncio
async def test_new_start_is_refused_until_settled_also_after_a_restart(
    world: World,
) -> None:
    commit(world.wt, "work.txt")
    world.job_ends()
    for _ in range(2):  # a new service object is a restarted server
        svc = AgentService.__new__(AgentService)
        svc.running_tasks = {}
        svc._task_queue = []
        with pytest.raises(GatedTaskRefusedError, match="still being delivered"):
            await svc.start_task_execution(f"p:{SPEC}", world.project, SPEC)
        with pytest.raises(GatedTaskRefusedError, match="still being delivered"):
            await svc._start_build_unit(
                task_id=f"p:{SPEC}",
                project_path=world.project,
                spec_id=SPEC,
                correlation_key=None,
            )


Pods = Callable[..., AgentService]


@pytest.fixture
def pod(world: World, monkeypatch: pytest.MonkeyPatch) -> Pods:
    """Makes servers that finish a build for real, apart from their surroundings."""
    monkeypatch.setattr(agent_kubejob, "resolve_project_path", lambda _p: world.project)
    monkeypatch.setattr(
        "server.project_registry.load_projects",
        lambda: {"p": {"path": str(world.project)}},
    )
    monkeypatch.setattr(agent_kubejob, "_report_orphaned_worktrees", AsyncMock())

    def make(pause: str | None = None) -> AgentService:
        found = (world.spec_dir, pause) if pause else None
        monkeypatch.setattr(
            agent_kubejob, "_kubejob_review_reason", AsyncMock(return_value=found)
        )
        svc = AgentService()

        async def record(_job_id: str, status: str) -> None:
            shown = "human_review" if status == "completed" else status
            write_control(world.spec_dir, status=shown)

        async def complete(_job_id: str) -> str:
            return await _complete(world)

        monkeypatch.setattr(svc, "_release_task_credential", lambda *_a: None)
        monkeypatch.setattr(svc, "_emit_kubejob_terminal_completion", complete)
        monkeypatch.setattr(svc, "_record_kubejob_terminal", record)
        for name in ("_safe_emit_task_status", "_report_kubejob_usage", "_drain_queue"):
            monkeypatch.setattr(svc, name, AsyncMock())
        monkeypatch.setattr(svc, "_active_job_ids", AsyncMock(return_value=set()))
        return svc

    write_control(world.spec_dir, status="in_progress")
    return make


JOB = f"p:{SPEC}"


@pytest.mark.asyncio
async def test_loop_finishes_what_a_restart_interrupted(
    world: World, events: list[Any], pod: Pods
) -> None:
    head = commit(world.wt, "work.txt")
    world.job_ends()
    svc = pod()
    with bd.claim(world.spec_dir) as mine:  # another server finishes it now
        assert mine
        await svc.settle_builds()
        assert events == []
    await svc.settle_builds()
    await svc.settle_builds()
    assert [e[0] for e in events] == ["completed"]
    assert world.remote() == head


@pytest.mark.asyncio
async def test_two_servers_send_one_end_event(
    world: World, events: list[Any], pod: Pods
) -> None:
    """flock belongs to the open file, so two services here act as two pods."""
    head = commit(world.wt, "work.txt")
    world.job_ends()
    pods = [pod(), pod()]
    await asyncio.gather(*(s._on_kubejob_build_done(JOB) for s in pods))
    await pods[1]._on_kubejob_build_done(JOB)  # and once more, later
    assert [e[0] for e in events] == ["completed"]
    assert world.remote() == head


@pytest.mark.asyncio
async def test_each_run_sends_its_own_end_event(
    world: World, events: list[Any], pod: Pods
) -> None:
    for number, run in enumerate((RUN, "b" * 32)):
        world.dispatch(run)
        commit(world.wt, f"work{number}.txt")
        world.job_ends(refusal=None)
        await pod()._on_kubejob_build_done(JOB)
        await _complete(world)  # the second caller within one run
    assert [e[0] for e in events] == ["completed", "completed"]


@pytest.mark.asyncio
async def test_marker_from_before_does_not_hide_this_runs_event(
    world: World, events: list[Any], pod: Pods
) -> None:
    old = "completed 2026-12-01T00:00:00+00:00"
    (world.spec_dir / ".terminal_completion_emitted").write_text(old)
    commit(world.wt, "work.txt")
    world.job_ends()
    await pod()._on_kubejob_build_done(JOB)
    assert [e[0] for e in events] == ["completed"]


@pytest.mark.asyncio
async def test_end_of_an_older_job_does_not_finish_this_run(
    world: World, events: list[Any], pod: Pods
) -> None:
    commit(world.wt, "work.txt")
    world.job_ends()
    await pod()._on_kubejob_build_done(JOB, "c" * 32)
    assert events == []
    assert bd.unfinished(world.spec_dir)
    await pod()._on_kubejob_build_done(JOB, RUN)
    assert [e[0] for e in events] == ["completed"]


@pytest.mark.asyncio
async def test_without_a_working_lock_the_end_waits(
    world: World, events: list[Any], pod: Pods, monkeypatch: pytest.MonkeyPatch
) -> None:
    commit(world.wt, "work.txt")
    world.job_ends()

    def unsupported(*_a: Any) -> None:
        raise OSError(errno.ENOLCK, "No locks available")

    with monkeypatch.context() as broken:
        broken.setattr("fcntl.flock", unsupported)
        await pod()._on_kubejob_build_done(JOB)
        assert events == []
        assert bd.unfinished(world.spec_dir)
        assert world.remote() == ""
    await pod()._on_kubejob_build_done(JOB)
    assert [e[0] for e in events] == ["completed"]


def test_lock_file_is_private_and_never_follows_a_link(
    world: World, tmp_path: Path
) -> None:
    lock = world.spec_dir / ".build_delivery.lock"
    with bd.claim(world.spec_dir) as mine:
        assert mine
    assert lock.stat().st_mode & 0o777 == 0o600
    lock.unlink()
    other = tmp_path / "other"
    other.write_text("keep me")
    lock.symlink_to(other)
    with bd.claim(world.spec_dir) as mine:
        assert not mine
    assert other.read_text() == "keep me"


@pytest.mark.asyncio
@pytest.mark.usefixtures("events")
async def test_start_waits_until_the_last_run_is_finished(
    world: World, pod: Pods
) -> None:
    commit(world.wt, "work.txt")
    world.job_ends()
    svc = pod()
    assert world.settle().state == "delivered"  # the completion has not run
    with pytest.raises(GatedTaskRefusedError, match="still being delivered"):
        await svc.start_task_execution(JOB, world.project, SPEC)
    await svc._on_kubejob_build_done(JOB)
    assert not bd.unfinished(world.spec_dir)


@pytest.mark.asyncio
async def test_start_and_delivery_by_hand_take_the_same_lock(
    world: World, pod: Pods, monkeypatch: pytest.MonkeyPatch
) -> None:
    commit(world.wt, "work.txt")
    world.job_ends("permission denied")
    world.settle()
    bd.finish(world.spec_dir, RUN)
    svc = pod()
    monkeypatch.setattr(svc, "_kubejob_backend_enabled", lambda: True)
    monkeypatch.setattr(agent_kubejob, "backend_config_error", lambda *_a: None)
    dispatched = AsyncMock()
    monkeypatch.setattr(svc, "_dispatch_build_job", dispatched)
    start = {"task_id": JOB, "project_path": world.project, "spec_id": SPEC}
    with bd.claim(world.spec_dir):
        text = bd.deliver_kept(world.project, world.spec_dir, SPEC)
        assert text == bd.STILL_DELIVERING
        with pytest.raises(GatedTaskRefusedError, match="still being delivered"):
            await svc._start_build_unit(**start)
    dispatched.assert_not_awaited()
    assert world.remote() == ""
    await svc._start_build_unit(**start)
    dispatched.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.usefixtures("events")
async def test_run_is_not_finished_when_its_status_was_not_written(
    world: World, pod: Pods, monkeypatch: pytest.MonkeyPatch
) -> None:
    commit(world.wt, "work.txt")
    world.job_ends()
    svc = pod()
    monkeypatch.setattr(
        svc, "_record_kubejob_terminal", AsyncMock(side_effect=OSError("disk full"))
    )
    await svc._on_kubejob_build_done(JOB)
    assert bd.unfinished(world.spec_dir)
    world.due()
    await pod().settle_builds()
    assert not bd.unfinished(world.spec_dir)
    assert read_control(world.spec_dir)["status"] == "human_review"


@pytest.mark.asyncio
async def test_unexpected_error_is_never_a_completed_build(
    world: World, events: list[Any], pod: Pods, monkeypatch: pytest.MonkeyPatch
) -> None:
    commit(world.wt, "work.txt")
    world.job_ends()

    def broken(*_a: Any, **_k: Any) -> str:
        raise RuntimeError("bug")

    monkeypatch.setattr(bd, "deliver", broken)
    svc = pod()
    await svc._on_kubejob_build_done(JOB)
    assert read_control(world.spec_dir)["status"] == "in_progress"
    assert events == []
    for _ in bd.WAITS:
        world.due()
        await svc.settle_builds()
    assert [e[0] for e in events] == ["failed"]


@pytest.mark.asyncio
async def test_error_in_the_completion_itself_is_tried_again(
    world: World, pod: Pods, monkeypatch: pytest.MonkeyPatch
) -> None:
    commit(world.wt, "work.txt")
    world.job_ends()
    svc = pod()
    monkeypatch.setattr(
        svc,
        "_emit_kubejob_terminal_completion",
        AsyncMock(side_effect=RuntimeError("bug")),
    )
    for _ in bd.WAITS:
        await svc._on_kubejob_build_done(JOB)
        assert read_control(world.spec_dir)["status"] == "in_progress"
    await svc._on_kubejob_build_done(JOB)
    assert read_control(world.spec_dir)["status"] == "failed"


# ── a pause, in the right order ─────────────────────────────────────────────


@pytest.mark.asyncio
async def test_checkpoint_is_on_origin_when_the_question_is_announced(
    world: World, pod: Pods, monkeypatch: pytest.MonkeyPatch
) -> None:
    head = commit(world.wt, "wip.txt")
    world.job_ends()
    seen: list[Any] = []

    def announced(_job_id: str) -> None:
        rec = world.record()
        seen.append((world.remote(), rec["checkpoint"], bool(rec.get("finished"))))

    monkeypatch.setattr(question_pause, "on_question_open", announced)
    await pod("needs_input")._on_kubejob_build_done(JOB)
    assert seen == [(head, True, False)]
    assert not bd.unfinished(world.spec_dir)


@pytest.mark.asyncio
async def test_pause_that_was_not_written_is_written_later(
    world: World, pod: Pods, monkeypatch: pytest.MonkeyPatch
) -> None:
    commit(world.wt, "wip.txt")
    world.job_ends()
    monkeypatch.setattr(question_pause, "on_question_open", lambda _j: None)
    svc = pod("needs_input")
    with monkeypatch.context() as broken:
        full = Mock(side_effect=OSError("disk full"))
        broken.setattr(agent_kubejob.task_control, "write_control", full)
        await svc._on_kubejob_build_done(JOB)
    assert bd.unfinished(world.spec_dir)
    assert world.record()["checkpoint"] is True  # a resume cannot miss it
    world.due()
    await svc.settle_builds()
    assert read_control(world.spec_dir)["reviewReason"] == "needs_input"
    assert not bd.unfinished(world.spec_dir)
