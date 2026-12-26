"""The completion event is sent after the push, and names it (#2518).

Real git against a local bare repository; nothing touches the network.
"""

import asyncio
import json
import logging
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import jsonschema
import pytest
from pfactory import tfactory_client as tc

WEB = Path(__file__).parent.parent / "apps" / "web-server"
sys.path.insert(0, str(WEB))

from server.services import completion, pr_endgame, qa_gate  # noqa: E402
from server.services import completion_orchestration as orch  # noqa: E402

SPEC = "001-x"
BRANCH = f"aifactory/{SPEC}"
Env = tuple[Path, Path, Path, str]  # repo, spec dir, origin, head


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Env:
    monkeypatch.delenv("TFACTORY_BASE_URL", raising=False)
    origin, repo = tmp_path / "origin.git", tmp_path / "repo"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    git(tmp_path, "clone", "-q", str(origin), str(repo))
    git(repo, "checkout", "-qb", "main")
    git(repo, "commit", "-qm", "base", "--allow-empty")
    git(repo, "push", "-q", "origin", "main")
    git(repo, "checkout", "-qb", BRANCH)
    (repo / "work").write_text("work")
    git(repo, "add", "work")
    git(repo, "commit", "-qm", "work")
    spec_dir = repo / ".aifactory" / "specs" / SPEC
    spec_dir.mkdir(parents=True)
    return repo, spec_dir, origin, git(repo, "rev-parse", "HEAD")


def meta(spec_dir: Path, **values: object) -> None:
    (spec_dir / "task_metadata.json").write_text(json.dumps(values))


def tip(origin: Path) -> str:
    return git(origin, "for-each-ref", "--format=%(objectname)", f"refs/heads/{BRANCH}")


def complete(
    repo: Path,
    spec_dir: Path,
    *,
    is_completed: bool = True,
    status: str = "completed",
    events: int = 1,
) -> tuple[Any, Any]:
    """Run a terminal build; return (event, origin tip when it was sent)."""
    sent = []

    def deliver(event: dict[str, Any], **_: object) -> bool:
        if event.get("phase") == "act" and "worker" not in event:
            sent.append((event, tip(repo.parent / "origin.git")))
        return True

    with (
        patch.object(completion, "notify_completion", deliver),
        patch.object(orch, "lookup", new=AsyncMock(return_value=None)),
    ):
        asyncio.run(
            orch.run_terminal_completion(
                spec_dir=spec_dir,
                project_path=repo,
                spec_id=SPEC,
                task_id=f"p:{SPEC}",
                backend_path=None,
                is_terminal=True,
                is_completed=is_completed,
                terminal_status=status,
                logger=logging.getLogger("t"),
            )
        )
    assert len(sent) == events
    return sent[0] if sent else (None, None)


def named(event: dict[str, Any]) -> dict[str, Any]:
    keys = ("branch", "source_sha", "pr_number")
    return {k: event["correlation"][k] for k in keys if k in event["correlation"]}


def test_hand_over_pushes_before_the_event_and_names_it(env: Env) -> None:
    repo, spec_dir, _, sha = env
    meta(spec_dir, auto_handover_tfactory=True)

    event, at_send = complete(repo, spec_dir)

    assert at_send == sha
    assert named(event) == {"branch": BRANCH, "source_sha": sha}
    assert event["source_sha"] == sha  # what CFactory reads
    schema = WEB / "server" / "services" / "completion_event.schema.json"
    jsonschema.validate(event, json.loads(schema.read_text()))


def test_a_task_that_does_not_push_is_unchanged(env: Env) -> None:
    repo, spec_dir, origin, _ = env

    event, _ = complete(repo, spec_dir)

    assert tip(origin) == "" and named(event) == {}


def test_a_failed_push_still_sends_the_event(
    env: Env, caplog: pytest.LogCaptureFixture
) -> None:
    repo, spec_dir, origin, _ = env
    meta(spec_dir, auto_handover_tfactory=True)
    hook = origin / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)

    event, _ = complete(repo, spec_dir)

    assert named(event) == {}
    assert "TFactory auto-handoff" in caplog.text  # reported as before


def test_a_paused_task_is_not_pushed(env: Env) -> None:
    repo, spec_dir, origin, _ = env
    meta(spec_dir, auto_handover_tfactory=True)

    with (
        patch("server.services.question_guards.held_reason", return_value="held"),
        patch.object(tc, "maybe_auto_handoff_tfactory", AsyncMock(return_value={})),
    ):
        _, at_send = complete(repo, spec_dir)

    assert at_send == ""


@contextmanager
def auto_pr(
    repo: Path, /, *, gate: str | None = None, **extra: object
) -> Iterator[None]:
    """Auto PR on, with the endgame stubbed out."""
    ctx = {"worktree": str(repo), "branch": BRANCH, "base": "main", "repo": "o/r"}
    with (
        patch.object(pr_endgame, "is_auto_pr_enabled", return_value=True),
        patch.object(pr_endgame, "gather_pr_context", return_value={**ctx, **extra}),
        patch.object(pr_endgame, "run_pr_endgame", AsyncMock(return_value={})),
        patch.object(qa_gate, "check", return_value=gate),
    ):
        yield


@pytest.mark.parametrize("gate", [None, "qa_not_approved"])
def test_new_pull_request_pushes_only_past_the_qa_gate(
    env: Env, gate: str | None
) -> None:
    repo, spec_dir, _, sha = env

    with auto_pr(repo, gate=gate):
        event, at_send = complete(repo, spec_dir)

    assert at_send == ("" if gate else sha)
    assert named(event) == ({} if gate else {"branch": BRANCH, "source_sha": sha})


@pytest.mark.parametrize(
    "extra",
    [
        {"provider": "bitbucket"},
        {"provider": "gitlab"},
        {"adopted_pr": 7},
        {"repo": ""},
        {"base": BRANCH},
    ],
)
def test_auto_pr_pushes_nothing_the_endgame_would_not(
    env: Env, extra: dict[str, Any]
) -> None:
    repo, spec_dir, origin, _ = env

    with auto_pr(repo, **extra):
        event, _ = complete(repo, spec_dir)

    assert tip(origin) == "" and named(event) == {}


def test_only_the_head_the_gate_checked_is_pushed(env: Env) -> None:
    repo, spec_dir, origin, sha = env

    def resolve(*_: object) -> str:
        git(repo, "commit", "-qm", "after the gate", "--allow-empty")
        return sha

    with auto_pr(repo), patch("server.services.merger.resolve_task_head", resolve):
        event, _ = complete(repo, spec_dir)

    assert tip(origin) == sha
    assert named(event) == {"branch": BRANCH, "source_sha": sha}


def test_auto_pr_pushes_under_the_org_token(env: Env) -> None:
    repo, spec_dir, _, _ = env
    inside, seen = [False], []
    real = pr_endgame.push_with_lfs

    @contextmanager
    def scope(_org: str) -> Iterator[None]:
        inside[0] = True
        try:
            yield
        finally:
            inside[0] = False

    def push(*args: Any, **kwargs: Any) -> Any:
        seen.append(inside[0])
        return real(*args, **kwargs)

    with (
        auto_pr(repo),
        patch("server.services.github_app.org_github_token", scope),
        patch("server.services.github_app.warm_org_token", AsyncMock()),
        patch.object(pr_endgame, "push_with_lfs", push),
    ):
        complete(repo, spec_dir)

    assert seen == [True]


def test_a_build_that_is_not_completed_is_not_pushed(env: Env) -> None:
    repo, spec_dir, origin, _ = env
    meta(spec_dir, auto_handover_tfactory=True)

    event, _ = complete(repo, spec_dir, is_completed=False, status="failed")

    assert tip(origin) == "" and named(event) == {}


@pytest.mark.parametrize(
    ("marker", "wants_handoff"),
    [(".terminal_side_effects_done", True), (".pr_endgame_done", False)],
)
def test_a_repeat_after_the_step_ran_does_not_push(
    env: Env, marker: str, wants_handoff: bool
) -> None:
    repo, spec_dir, origin, _ = env
    meta(spec_dir, auto_handover_tfactory=wants_handoff)
    (spec_dir / marker).write_text("x")  # ran; the event was not delivered

    with auto_pr(repo) if not wants_handoff else nullcontext():
        complete(repo, spec_dir)

    assert tip(origin) == ""  # a branch deleted meanwhile stays deleted


def test_an_event_already_sent_pushes_nothing(env: Env) -> None:
    repo, spec_dir, origin, _ = env
    meta(spec_dir, auto_handover_tfactory=True)
    (spec_dir / ".terminal_completion_emitted").write_text("x")

    with patch.object(tc, "maybe_auto_handoff_tfactory", AsyncMock(return_value={})):
        complete(repo, spec_dir, events=0)

    assert tip(origin) == ""


def test_an_empty_build_is_not_pushed(env: Env) -> None:
    repo, spec_dir, origin, _ = env
    meta(spec_dir, auto_handover_tfactory=True)

    with patch.object(tc, "build_commit_count", return_value=0):
        complete(repo, spec_dir)

    assert tip(origin) == ""


def test_an_adopted_task_with_drifted_copies_is_not_pushed(env: Env) -> None:
    repo, spec_dir, origin, _ = env
    adopted = {"source_branch": BRANCH, "pr_number": 7}
    meta(spec_dir, auto_handover_tfactory=True, pr_number=8, source_branch=BRANCH)

    with (
        patch("server.services.trusted_contract.adopted_handoff", return_value=adopted),
        patch(
            "server.services.trusted_contract.handoff_contract",
            return_value={"provenance": adopted},
        ),
    ):
        event, _ = complete(repo, spec_dir)

    assert tip(origin) == "" and named(event) == {"pr_number": 7}


def test_a_build_job_push_and_a_known_pull_request_are_named(env: Env) -> None:
    repo, spec_dir, origin, sha = env
    adopted = {"source_branch": BRANCH, "pr_number": 7}

    git(repo, "push", "-q", "origin", BRANCH)  # what the Job did
    local = {"source_branch": BRANCH, "pr_number": 7}
    meta(spec_dir, **local)
    (spec_dir / "requirements.json").write_text(json.dumps({"provenance": local}))

    with (
        patch.object(tc, "_recorded_build_sha", return_value=sha),
        patch("server.services.trusted_contract.adopted_handoff", return_value=adopted),
        patch(
            "server.services.trusted_contract.handoff_contract",
            return_value={"provenance": adopted},
        ),
    ):
        event, _ = complete(repo, spec_dir)

    assert tip(origin) == sha
    assert named(event) == {"branch": BRANCH, "source_sha": sha, "pr_number": 7}


def test_a_hold_set_after_the_first_check_stops_the_push(env: Env) -> None:
    repo, spec_dir, origin, _ = env
    held = []

    def resolve(*_: object) -> str:
        held.append("injection_scan")  # lands while the push is being prepared
        return git(repo, "rev-parse", "HEAD")

    with (
        auto_pr(repo),
        patch("server.services.merger.resolve_task_head", resolve),
        patch(
            "server.services.question_guards.held_reason",
            lambda *_: held[0] if held else None,
        ),
    ):
        event, _ = complete(repo, spec_dir)

    assert tip(origin) == "" and named(event) == {}


def test_auto_pr_does_not_rewrite_the_remote_branch(env: Env) -> None:
    repo, spec_dir, origin, old = env
    git(repo, "push", "-q", "origin", BRANCH)
    git(repo, "commit", "-q", "--amend", "-m", "reworked")

    with auto_pr(repo):
        event, _ = complete(repo, spec_dir)

    assert tip(origin) == old and named(event) == {}


def test_a_stale_job_record_is_not_named(env: Env) -> None:
    repo, spec_dir, _, sha = env

    with patch.object(tc, "_recorded_build_sha", return_value=sha):
        event, _ = complete(repo, spec_dir)  # origin has no such branch

    assert named(event) == {} and "source_sha" not in event


def test_a_known_pull_request_is_named_when_the_push_fails(env: Env) -> None:
    repo, spec_dir, _, _ = env
    adopted = {"source_branch": BRANCH, "pr_number": 7}

    with (
        patch("server.services.trusted_contract.adopted_handoff", return_value=adopted),
        patch.object(tc, "publish_build", side_effect=tc.PushFailed(BRANCH)),
    ):
        event, _ = complete(repo, spec_dir)

    assert named(event) == {"pr_number": 7}


def test_a_hold_that_lands_during_the_upload_stops_the_hand_over_push(env: Env) -> None:
    repo, spec_dir, origin, _ = env
    meta(spec_dir, auto_handover_tfactory=True)
    held: list[str] = []

    def upload(*_: object) -> None:
        held.append("injection_scan")

    with (
        patch.object(tc, "lfs_upload", upload),
        patch(
            "server.services.question_guards.held_reason",
            lambda *_: held[0] if held else None,
        ),
        patch.object(tc, "maybe_auto_handoff_tfactory", AsyncMock(return_value={})),
    ):
        event, _ = complete(repo, spec_dir)

    assert tip(origin) == "" and named(event) == {}


def test_auto_pr_never_forces_over_a_branch_it_could_not_fetch(env: Env) -> None:
    repo, spec_dir, origin, old = env
    git(repo, "push", "-q", str(origin), BRANCH)  # by URL: no tracking ref
    git(repo, "commit", "-q", "--amend", "-m", "reworked")
    new = git(repo, "rev-parse", "HEAD")  # what a failed fetch resolves to

    with auto_pr(repo), patch("server.services.merger.resolve_task_head") as head:
        head.return_value = new
        event, _ = complete(repo, spec_dir)

    assert tip(origin) == old and named(event) == {}


def test_a_held_adopted_contract_is_not_pushed(env: Env) -> None:
    repo, spec_dir, origin, _ = env
    meta(spec_dir, auto_handover_tfactory=True)  # no pull request fields left
    on_disk = {"provenance": {"source_branch": BRANCH}}

    with (
        patch("server.services.trusted_contract.handoff_contract", return_value={}),
        patch("core.contract_trust.has_trusted_trace", return_value=True),
        patch.object(tc, "load_task_contract", return_value=on_disk),
    ):
        event, _ = complete(repo, spec_dir)

    assert tip(origin) == "" and named(event) == {}


def test_a_job_push_is_named_when_the_qa_gate_holds(env: Env) -> None:
    repo, spec_dir, _, sha = env
    git(repo, "push", "-q", "origin", BRANCH)  # what the Job did

    with (
        auto_pr(repo, gate="qa_missing"),
        patch.object(tc, "_recorded_build_sha", return_value=sha),
    ):
        event, _ = complete(repo, spec_dir)

    assert named(event) == {"branch": BRANCH, "source_sha": sha}


def test_two_concurrent_calls_send_one_event(env: Env) -> None:
    repo, spec_dir, _, sha = env
    meta(spec_dir, auto_handover_tfactory=True)
    sent: list[dict[str, Any]] = []

    def deliver(event: dict[str, Any], **_: object) -> bool:
        if event.get("phase") == "act" and "worker" not in event:
            sent.append(event)
        return True

    async def twice() -> None:
        call = {
            "spec_dir": spec_dir,
            "project_path": repo,
            "spec_id": SPEC,
            "task_id": f"p:{SPEC}",
            "backend_path": None,
            "is_terminal": True,
            "is_completed": True,
            "terminal_status": "completed",
            "logger": logging.getLogger("t"),
        }
        await asyncio.gather(
            orch.run_terminal_completion(**call),
            orch.run_terminal_completion(**call),
        )

    with (
        patch.object(completion, "notify_completion", deliver),
        patch.object(orch, "lookup", new=AsyncMock(return_value=None)),
    ):
        asyncio.run(twice())

    assert [named(e) for e in sent] == [{"branch": BRANCH, "source_sha": sha}]


def test_an_approval_after_a_qa_rejection_names_the_build(env: Env) -> None:
    repo, spec_dir, _, sha = env
    meta(spec_dir, auto_handover_tfactory=True)
    (spec_dir / ".terminal_completion_emitted").write_text("failed:qa x")

    event, at_send = complete(repo, spec_dir)

    assert at_send == sha
    assert named(event) == {"branch": BRANCH, "source_sha": sha}


def test_a_job_push_is_named_when_the_auto_pr_push_raises(env: Env) -> None:
    repo, spec_dir, _, sha = env
    git(repo, "push", "-q", "origin", BRANCH)  # what the Job did

    with (
        auto_pr(repo),
        patch.object(tc, "_recorded_build_sha", return_value=sha),
        patch.object(
            pr_endgame,
            "push_branch",
            side_effect=subprocess.TimeoutExpired("git", 1),
        ),
    ):
        event, _ = complete(repo, spec_dir)

    assert named(event) == {"branch": BRANCH, "source_sha": sha}


def test_a_job_push_is_read_under_the_project_token(env: Env) -> None:
    repo, spec_dir, _, _ = env
    inside, seen = [False], []

    @contextmanager
    def scope(path: object) -> Iterator[None]:
        assert path == repo
        inside[0] = True
        try:
            yield
        finally:
            inside[0] = False

    def publish(*_: object, **__: object) -> dict[str, str]:
        seen.append(inside[0])
        return {}

    with (
        patch("server.services.github_app.project_github_token", scope),
        patch.object(tc, "publish_build", publish, create=True),
    ):
        complete(repo, spec_dir)

    assert seen == [True]
