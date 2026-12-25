"""The hand-over push never overwrites a commit the task does not know (#2421).

Real git against a local bare repository; nothing touches the network.
"""

import asyncio
import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from pfactory import tfactory_client as tc

sys.path.insert(0, str(Path(__file__).parent.parent / "apps" / "web-server"))

SPEC = "001-x"
BRANCH = f"aifactory/{SPEC}"


def git(cwd, *args):
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def commit(repo, name):
    (repo / name).write_text(name)
    git(repo, "add", name)
    git(repo, "commit", "-qm", name)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def env(tmp_path):
    origin, repo, other = tmp_path / "origin.git", tmp_path / "repo", tmp_path / "other"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    git(tmp_path, "clone", "-q", str(origin), str(repo))
    git(repo, "checkout", "-qb", "main")
    commit(repo, "base")
    git(repo, "push", "-q", "origin", "main")
    git(repo, "checkout", "-qb", BRANCH)
    commit(repo, "work")
    spec_dir = repo / ".aifactory" / "specs" / SPEC
    spec_dir.mkdir(parents=True)

    def someone_else_pushes():
        if not other.exists():
            git(tmp_path, "clone", "-q", str(origin), str(other))
        git(other, "fetch", "-q", "origin")
        git(other, "checkout", "-qB", "theirs", f"origin/{BRANCH}")
        sha = commit(other, "theirs")
        git(other, "push", "-q", "origin", f"HEAD:{BRANCH}")
        return sha

    return repo, spec_dir, origin, someone_else_pushes


def tip(origin):
    return git(origin, "for-each-ref", "--format=%(objectname)", f"refs/heads/{BRANCH}")


def push(spec_dir):
    return tc._git_info_and_push(spec_dir, SPEC)


def route(repo):
    from server.routes import execution

    send = AsyncMock(return_value={"sent": True})
    with (
        patch.object(execution, "load_projects", return_value={"p": {"path": repo}}),
        patch.object(execution, "lookup", new=AsyncMock(return_value=None)),
        patch.object(execution, "handoff_contract", return_value=None),
        patch.object(execution, "refuse_while_fixing", new=AsyncMock()),
        patch.object(execution, "audit_task_action", new=AsyncMock()),
        patch.object(tc, "send_handoff", new=send),
    ):
        try:
            return asyncio.run(execution.handoff_to_tfactory(f"p:{SPEC}", _access={}))
        finally:
            route.sent = send.await_count


def test_new_branch_is_pushed_and_can_be_pushed_again(env):
    repo, spec_dir, origin, _ = env
    assert push(spec_dir)[1] == BRANCH
    second = commit(repo, "more")
    assert push(spec_dir)[1] == BRANCH
    assert tip(origin) == second


def test_rebase_of_own_commits_is_pushed(env):
    repo, spec_dir, origin, _ = env
    push(spec_dir)
    git(repo, "commit", "-q", "--amend", "-m", "reworded")
    assert push(spec_dir)[1] == BRANCH
    assert tip(origin) == git(repo, "rev-parse", "HEAD")


def test_deleted_remote_branch_is_created_again(env):
    repo, spec_dir, origin, _ = env
    push(spec_dir)
    git(origin, "update-ref", "-d", f"refs/heads/{BRANCH}")
    assert push(spec_dir)[1] == BRANCH
    assert tip(origin) == git(repo, "rev-parse", "HEAD")


@pytest.mark.parametrize("fetched", [False, True])
def test_route_answers_409_when_the_remote_moved(env, fetched):
    from fastapi import HTTPException

    repo, spec_dir, origin, someone_else_pushes = env
    push(spec_dir)
    theirs = someone_else_pushes()
    if fetched:  # having the object locally does not make it the task's own
        git(repo, "fetch", "-q", "origin")
    with pytest.raises(HTTPException) as refused:
        route(str(repo))
    assert refused.value.status_code == 409
    assert BRANCH in refused.value.detail
    assert str(origin) not in refused.value.detail
    assert tip(origin) == theirs
    assert route.sent == 0
    assert not (spec_dir / "tfactory_handoff.json").exists()


def test_push_between_the_read_and_the_push_is_refused(env):
    _repo, spec_dir, origin, someone_else_pushes = env
    push(spec_dir)
    real, theirs = tc._remote_tip, []

    def read_then_move(*args, **kwargs):
        seen = real(*args, **kwargs)
        if not theirs:
            theirs.append(someone_else_pushes())
        return seen

    with (
        patch.object(tc, "_remote_tip", read_then_move),
        pytest.raises(tc.RemoteBranchMoved),
    ):
        push(spec_dir)
    assert tip(origin) == theirs[0]


def test_auto_handoff_reports_the_refusal_and_keeps_the_marker(env, caplog):
    _repo, spec_dir, origin, someone_else_pushes = env
    push(spec_dir)
    theirs = someone_else_pushes()
    marker = spec_dir / "tfactory_handoff.json"
    marker.write_text(json.dumps({"sent": True, "tfactory_project_id": "old"}))
    before = marker.read_text()
    send = AsyncMock(return_value={"sent": True})
    with (
        patch.object(tc, "wants_auto_handoff", return_value=True),
        patch.object(tc, "build_commit_count", return_value=1),
        patch.object(tc, "send_handoff", new=send),
    ):
        result = asyncio.run(
            tc.maybe_auto_handoff_tfactory(spec_dir, SPEC, contract=None)
        )
    assert result["sent"] is False
    assert result["reason"] == "remote_branch_moved"
    assert "[handoff] Not pushed" in caplog.text
    send.assert_not_awaited()
    assert marker.read_text() == before
    assert tip(origin) == theirs


@pytest.mark.parametrize("deleted", [False, True])
@pytest.mark.parametrize("recorded", ["", "a" * 40])
def test_adopted_branch_that_moved_is_refused_as_moved(env, recorded, deleted):
    repo, spec_dir, origin, someone_else_pushes = env
    push(spec_dir)
    approved = tip(origin)
    theirs = someone_else_pushes()
    if deleted:
        git(origin, "update-ref", "-d", f"refs/heads/{BRANCH}")
        theirs = ""
    adopted = {"source_branch": BRANCH, "approved_head_sha": approved}
    with (
        patch.object(tc, "_recorded_build_sha", return_value=recorded),
        patch.object(tc, "_project_git_url", return_value=str(origin)),
        pytest.raises(tc.RemoteBranchMoved, match="Do not delete it"),
    ):
        tc._git_info_and_push(spec_dir, SPEC, adopted)
    assert tip(origin) == theirs


@pytest.mark.parametrize("recorded", ["", "a" * 40])
@pytest.mark.parametrize("adopted", [False, True])
def test_unreadable_remote_sends_nothing(env, adopted, recorded):
    repo, spec_dir, origin, _ = env
    push(spec_dir)
    before = tip(origin)
    commit(repo, "more")
    who = {"source_branch": BRANCH, "approved_head_sha": before} if adopted else None
    with (
        patch.object(tc, "_remote_tip", return_value=None),
        patch.object(tc, "_recorded_build_sha", return_value=recorded),
        patch.object(tc, "_project_git_url", return_value=str(origin)),
        pytest.raises(tc.PushFailed),
    ):
        tc._git_info_and_push(spec_dir, SPEC, who)
    assert tip(origin) == before


def test_remote_tip_tells_a_failed_read_from_no_branch(env):
    repo, _, origin, _ = env
    assert tc._remote_tip(repo, str(origin), "nope") == ""
    assert tc._remote_tip(repo, str(origin) + ".gone", "nope") is None


def timing_out(verb):
    real = subprocess.run

    def run(argv, *args, **kwargs):
        if argv[:2] == ["git", verb]:
            raise subprocess.TimeoutExpired(argv, 1)
        return real(argv, *args, **kwargs)

    return patch.object(tc.subprocess, "run", run)


@pytest.mark.parametrize("verb", ["ls-remote", "push"])
def test_timeout_sends_nothing(env, verb):
    _repo, spec_dir, _origin, _ = env
    with timing_out(verb), pytest.raises(tc.PushFailed):
        push(spec_dir)


def reject_pushes(origin):
    hook = origin / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)


@pytest.mark.parametrize("existing", [False, True])
def test_route_answers_502_when_the_push_fails(env, existing):
    from fastapi import HTTPException

    repo, spec_dir, origin, _ = env
    if existing:
        push(spec_dir)
    before = tip(origin)
    commit(repo, "more")
    reject_pushes(origin)
    with pytest.raises(HTTPException) as failed:
        route(str(repo))
    assert failed.value.status_code == 502
    assert BRANCH in failed.value.detail
    assert str(origin) not in failed.value.detail
    assert tip(origin) == before
    assert route.sent == 0
    assert not (spec_dir / "tfactory_handoff.json").exists()


def test_auto_handoff_reports_a_failed_push_and_keeps_the_marker(env):
    _repo, spec_dir, origin, _ = env
    reject_pushes(origin)
    marker = spec_dir / "tfactory_handoff.json"
    marker.write_text("{}")
    send = AsyncMock(return_value={"sent": True})
    with (
        patch.object(tc, "wants_auto_handoff", return_value=True),
        patch.object(tc, "build_commit_count", return_value=1),
        patch.object(tc, "send_handoff", new=send),
    ):
        result = asyncio.run(
            tc.maybe_auto_handoff_tfactory(spec_dir, SPEC, contract=None)
        )
    assert (result["sent"], result["reason"]) == (False, "push_failed")
    send.assert_not_awaited()
    assert marker.read_text() == "{}"


@pytest.mark.parametrize("rejected", [False, True])
def test_push_that_cannot_be_read_back(env, rejected):
    """Unused when git reported success, refused when the push failed too."""
    _repo, spec_dir, origin, _ = env
    if rejected:
        reject_pushes(origin)
    real, reads = tc._remote_tip, []

    def second_read_fails(*args, **kwargs):
        reads.append(1)
        return real(*args, **kwargs) if len(reads) == 1 else None

    with patch.object(tc, "_remote_tip", second_read_fails):
        if rejected:
            with pytest.raises(tc.PushFailed):
                push(spec_dir)
        else:
            assert push(spec_dir)[1] is None
    assert bool(tip(origin)) is not rejected


@pytest.mark.parametrize("adopted", [False, True])
def test_branch_deleted_between_the_read_and_the_push_is_refused(env, adopted):
    repo, spec_dir, origin, _ = env
    push(spec_dir)
    who = {"source_branch": BRANCH, "approved_head_sha": tip(origin)}
    commit(repo, "more")
    real, reads = tc._remote_tip, []

    def read_then_delete(*args, **kwargs):
        seen = real(*args, **kwargs)
        if not reads:
            git(origin, "update-ref", "-d", f"refs/heads/{BRANCH}")
        reads.append(1)
        return seen

    with (
        patch.object(tc, "_remote_tip", read_then_delete),
        pytest.raises(tc.RemoteBranchMoved),
    ):
        tc._git_info_and_push(spec_dir, SPEC, who if adopted else None)
    assert tip(origin) == ""


def job_pushes_past_the_local_ref(env):
    """The packed path: the build Job pushed, the control-plane ref is older."""
    repo, spec_dir, origin, someone_else_pushes = env
    push(spec_dir)
    git(repo, "checkout", "-q", "main")  # the control plane stays on the base
    return repo, spec_dir, origin, someone_else_pushes()


@pytest.mark.parametrize(
    "local", ["same", "older", "checked_out", "diverged", "absent"]
)
def test_recorded_build_on_origin_is_handed_over_as_it_is(env, local):
    repo, spec_dir, origin, built = job_pushes_past_the_local_ref(env)
    worktree = repo / ".aifactory" / "worktrees" / "tasks" / SPEC
    if local == "same":
        git(repo, "fetch", "-q", "origin")
        git(repo, "update-ref", f"refs/heads/{BRANCH}", built)
    elif local == "checked_out":
        git(repo, "worktree", "add", "-q", str(worktree), BRANCH)
    elif local == "diverged":
        git(repo, "checkout", "-q", BRANCH)
        commit(repo, "local-only")
        git(repo, "checkout", "-q", "main")
    elif local == "absent":
        git(repo, "branch", "-qD", BRANCH)
    before = git(repo, "for-each-ref", "--format=%(objectname)", "refs/heads")
    with (
        patch.object(tc, "_recorded_build_sha", return_value=built),
        patch.object(tc, "_push_with_lease") as pushed,
    ):
        payload = tc.build_ingest_payload(spec_dir, SPEC, contract=None)
    pushed.assert_not_called()
    assert payload["source_branch"] == BRANCH
    assert payload["source_sha"] == built
    assert tip(origin) == built
    assert git(repo, "for-each-ref", "--format=%(objectname)", "refs/heads") == before


def test_newer_local_work_on_the_recorded_build_is_pushed(env):
    repo, spec_dir, origin, _ = env
    push(spec_dir)
    built = tip(origin)
    newer = commit(repo, "correction")
    with patch.object(tc, "_recorded_build_sha", return_value=built):
        payload = tc.build_ingest_payload(spec_dir, SPEC, contract=None)
    assert payload["source_sha"] == newer
    assert tip(origin) == newer


def test_foreign_commit_on_the_recorded_build_is_refused(env):
    repo, spec_dir, origin, someone_else_pushes = env
    push(spec_dir)
    built = tip(origin)
    theirs = someone_else_pushes()
    with (
        patch.object(tc, "_recorded_build_sha", return_value=built),
        pytest.raises(tc.RemoteBranchMoved),
    ):
        push(spec_dir)
    assert tip(origin) == theirs
