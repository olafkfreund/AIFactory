"""A fix the QA fixer committed itself is still published (#2568).

Real git against a local bare repository; nothing touches the network.
"""

import subprocess
from unittest.mock import AsyncMock

import pytest
from pfactory import tfactory_client as tc
from qa.correction import publish_correction

BRANCH = "factory/2568-test"


def git(cwd, *args):
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def commit(repo, name, text="x"):
    (repo / name).parent.mkdir(parents=True, exist_ok=True)
    (repo / name).write_text(text)
    git(repo, "add", "-f", name)
    git(repo, "commit", "-qm", name)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def env(tmp_path, monkeypatch):
    origin, repo = tmp_path / "origin.git", tmp_path / "repo"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    git(tmp_path, "clone", "-q", str(origin), str(repo))
    git(repo, "checkout", "-qb", BRANCH)
    commit(repo, "app.py")
    git(repo, "push", "-q", "origin", BRANCH)
    spec = tmp_path / "spec"
    spec.mkdir()
    send = AsyncMock(return_value={"sent": True})
    monkeypatch.setattr(tc, "send_fix_completed", send)
    return repo, spec, origin, send


def tip(origin):
    return git(origin, "rev-parse", f"refs/heads/{BRANCH}")


async def publish(spec, repo, paths=None):
    return await publish_correction(spec, repo, BRANCH, paths)


@pytest.mark.parametrize("paths", [None, ["app.py"]])
async def test_committed_fix_is_pushed_and_reported_once(env, paths):
    repo, spec, origin, send = env
    head = commit(repo, "app.py", "fixed")

    assert await publish(spec, repo, paths)
    assert tip(origin) == head
    send.assert_awaited_once()
    assert send.await_args.kwargs["head_sha"] == head

    assert not await publish(spec, repo, paths)
    send.assert_awaited_once()


async def test_branch_that_is_not_ahead_is_not_pushed(env):
    repo, spec, origin, send = env
    before = tip(origin)

    assert not await publish(spec, repo)
    assert tip(origin) == before
    send.assert_not_awaited()


@pytest.mark.parametrize("fetched", [False, True])
@pytest.mark.parametrize("local", [False, True])
async def test_remote_that_moved_on_is_left_alone(env, tmp_path, local, fetched):
    repo, spec, origin, send = env
    other = tmp_path / "other"
    git(tmp_path, "clone", "-q", "-b", BRANCH, str(origin), str(other))
    theirs = commit(other, "theirs")
    git(other, "push", "-q", "origin", BRANCH)
    if fetched:
        git(repo, "fetch", "-q", "origin")
    mine = commit(repo, "app.py", "fixed") if local else git(repo, "rev-parse", "HEAD")

    assert not await publish(spec, repo)
    assert tip(origin) == theirs
    assert git(repo, "rev-parse", "HEAD") == mine
    send.assert_not_awaited()


async def test_unreadable_remote_keeps_the_commit_and_a_retry_publishes(env, tmp_path):
    repo, spec, origin, send = env
    head = commit(repo, "app.py", "fixed")
    git(repo, "remote", "set-url", "origin", str(tmp_path / "gone.git"))

    assert not await publish(spec, repo)
    assert git(repo, "rev-parse", "HEAD") == head
    send.assert_not_awaited()

    git(repo, "remote", "set-url", "origin", str(origin))
    assert await publish(spec, repo)
    assert tip(origin) == head


async def test_retry_after_a_rejected_push(env):
    repo, spec, origin, send = env
    head = commit(repo, "app.py", "fixed")
    hook = origin / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)

    assert not await publish(spec, repo)
    send.assert_not_awaited()
    hook.unlink()
    assert await publish(spec, repo)
    assert tip(origin) == head
    send.assert_awaited_once()


@pytest.mark.parametrize(
    ("name", "paths"),
    [
        (".env", None),
        ("sub/.env.local", None),
        (".aifactory/note", None),
        (".aifactory-status", None),
        ("other.py", ["app.py"]),
    ],
)
@pytest.mark.parametrize("leftover", [False, True])
async def test_commit_with_a_path_the_round_must_not_publish(
    env, name, paths, leftover
):
    repo, spec, origin, send = env
    before = tip(origin)
    commit(repo, name)
    # Taking it out again does not take it out of the history that a push sends.
    git(repo, "rm", "-q", name)
    git(repo, "commit", "-qm", "remove")
    head = git(repo, "rev-parse", "HEAD")
    if leftover:
        (repo / "app.py").write_text("more")

    assert not await publish(spec, repo, paths)
    assert tip(origin) == before
    assert git(repo, "rev-parse", "HEAD") == head
    assert not git(repo, "diff", "--cached", "--name-only")
    send.assert_not_awaited()


@pytest.mark.parametrize("empty_commit", [False, True])
async def test_no_path_publishes_nothing(env, empty_commit):
    repo, spec, origin, send = env
    before = tip(origin)
    if empty_commit:
        git(repo, "commit", "-qm", "empty", "--allow-empty")
    (repo / ".env").write_text("SECRET=1")
    head = git(repo, "rev-parse", "HEAD")

    assert not await publish(spec, repo, [])
    assert tip(origin) == before
    assert git(repo, "rev-parse", "HEAD") == head
    send.assert_not_awaited()


@pytest.mark.parametrize("fixed", [False, True])
async def test_staged_file_outside_paths_is_not_committed(env, fixed):
    repo, spec, origin, _send = env
    before = tip(origin)
    for name in (".env", "other.py"):
        (repo / name).write_text("x")
        git(repo, "add", "-f", name)
    if fixed:
        (repo / "app.py").write_text("fixed")

    assert await publish(spec, repo, ["app.py"]) is fixed
    assert (tip(origin) != before) is fixed
    assert git(origin, "ls-tree", "--name-only", tip(origin)) == "app.py"
    assert git(repo, "diff", "--cached", "--name-only").split() == [".env", "other.py"]


async def test_a_path_is_a_name_not_a_pattern(env):
    repo, spec, origin, _send = env
    commit(repo, "ai.ts")
    git(repo, "push", "-q", "origin", BRANCH)
    (repo / "ai.ts").write_text("not part of the fix")
    (repo / "a[id].ts").write_text("fixed")

    assert await publish(spec, repo, ["a[id].ts"])
    assert git(origin, "show", f"{BRANCH}:ai.ts") == "x"


async def test_a_tracked_env_file_may_change(env):
    repo, spec, origin, _send = env
    commit(repo, ".env.example")
    git(repo, "push", "-q", "origin", BRANCH)
    head = commit(repo, ".env.example", "changed")

    assert await publish(spec, repo)
    assert tip(origin) == head
