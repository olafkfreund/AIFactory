"""One build commit is handed to TFactory once; a new commit is sent again (#2537).

Real git against a local bare repository; the TFactory POST is a fake.
"""

import asyncio
import json
import logging
import subprocess
import sys
from pathlib import Path

import pytest
from pfactory import tfactory_client as tc

sys.path.insert(0, str(Path(__file__).parents[1] / "apps" / "web-server"))

SPEC = "001-x"
BRANCH = f"aifactory/{SPEC}"


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],  # noqa: S607
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def commit(repo: Path, name: str) -> None:
    (repo / name).write_text(name)
    git(repo, "add", name)
    git(repo, "commit", "-qm", name)


@pytest.fixture
def env(tmp_path, monkeypatch):
    origin, repo = tmp_path / "origin.git", tmp_path / "repo"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    git(tmp_path, "clone", "-q", str(origin), str(repo))
    git(repo, "checkout", "-qb", "main")
    commit(repo, "base")
    git(repo, "push", "-q", "origin", "main")
    git(repo, "checkout", "-qb", BRANCH)
    commit(repo, "work")
    spec_dir = repo / ".aifactory" / "specs" / SPEC
    spec_dir.mkdir(parents=True)
    (spec_dir / "spec.md").write_text("# s\n")
    (spec_dir / "task_metadata.json").write_text(
        json.dumps({"auto_handover_tfactory": True})
    )
    posts: list[dict] = []
    answers: list[dict] = []

    async def poster(url, payload, headers):
        posts.append(payload)
        return answers.pop(0) if answers else {"ok": True, "status": 201}

    monkeypatch.setenv("TFACTORY_BASE_URL", "http://tfactory.invalid")
    monkeypatch.setattr(tc, "_httpx_poster", poster)
    monkeypatch.setattr(tc, "_handoff_preflight_block", lambda payload: None)
    return repo, spec_dir, origin, posts, answers


def auto(spec_dir: Path) -> dict:
    return asyncio.run(tc.maybe_auto_handoff_tfactory(spec_dir, SPEC, contract=None))


def record(spec_dir: Path) -> dict:
    return json.loads((spec_dir / "tfactory_handoff.json").read_text())


def test_one_commit_is_sent_once(env):
    """Completion, then the re-test after the merge (also after a restart)."""
    _, spec_dir, _, posts, answers = env
    assert auto(spec_dir)["sent"]
    answers.append({"ok": False, "status": 409})
    assert auto(spec_dir) == {"sent": False, "reason": "already_sent"}
    assert len(posts) == 1
    assert record(spec_dir)["sent"] is True


def test_a_repeat_does_not_recreate_a_deleted_branch(env):
    repo, spec_dir, origin, _, _ = env
    auto(spec_dir)
    git(repo, "push", "-q", "origin", f":{BRANCH}")  # deleted on merge
    auto(spec_dir)
    assert git(origin, "for-each-ref", f"refs/heads/{BRANCH}") == ""


def test_a_new_commit_is_sent_again(env):
    repo, spec_dir, _, posts, _ = env
    auto(spec_dir)
    commit(repo, "more")
    assert auto(spec_dir)["sent"]
    assert [p["source_sha"] for p in posts][-1] == git(repo, "rev-parse", "HEAD")


def test_a_failed_send_is_retried(env):
    _, spec_dir, _, posts, answers = env
    answers.append({"ok": False, "status": 503})
    assert not auto(spec_dir)["sent"]
    assert auto(spec_dir)["sent"]
    assert len(posts) == 2


def test_a_refused_send_by_hand_keeps_the_sent_commit(env):
    """ "Send to TFactory" again is answered 409; the automatic path still skips."""
    _, spec_dir, _, posts, _ = env
    auto(spec_dir)
    tc.write_handoff_record(spec_dir, {"sent": False, "reason": "http_error"})
    assert auto(spec_dir)["reason"] == "already_sent"
    assert len(posts) == 1


def test_a_newer_build_job_commit_is_not_skipped(env, monkeypatch):
    """Packed build: the Job pushed a new commit, the local branch still lags."""
    repo, spec_dir, origin, posts, _ = env
    old = git(repo, "rev-parse", "HEAD")
    monkeypatch.setattr(tc, "_recorded_build_sha", lambda _: old)
    monkeypatch.setattr(tc, "_project_git_url", lambda _: str(origin))
    auto(spec_dir)
    commit(repo, "more")
    new = git(repo, "rev-parse", "HEAD")
    git(repo, "push", "-q", "origin", BRANCH)
    git(repo, "reset", "-q", "--hard", old)
    monkeypatch.setattr(tc, "_recorded_build_sha", lambda _: new)
    assert auto(spec_dir)["sent"]
    assert [p["source_sha"] for p in posts] == [old, new]


def test_a_repeat_with_only_the_build_job_commit_is_skipped(env, monkeypatch):
    """Packed build with no local build branch: the record alone decides."""
    repo, spec_dir, origin, posts, _ = env
    sha = git(repo, "rev-parse", "HEAD")
    git(repo, "push", "-q", "origin", BRANCH)
    git(repo, "checkout", "-q", "main")
    git(repo, "branch", "-qD", BRANCH)
    monkeypatch.setattr(tc, "_recorded_build_sha", lambda _: sha)
    monkeypatch.setattr(tc, "_project_git_url", lambda _: str(origin))
    monkeypatch.setattr(tc, "build_commit_count", lambda *_: None)
    assert auto(spec_dir)["sent"]
    assert auto(spec_dir)["reason"] == "already_sent"
    assert [p["source_sha"] for p in posts] == [sha]


def test_a_lagging_local_branch_is_not_sent_again(env, monkeypatch):
    """Packed build: the Job's commit was sent, the local branch is behind it."""
    repo, spec_dir, origin, posts, _ = env
    old = git(repo, "rev-parse", "HEAD")
    commit(repo, "more")
    new = git(repo, "rev-parse", "HEAD")
    git(repo, "push", "-q", "origin", BRANCH)
    git(repo, "reset", "-q", "--hard", old)
    monkeypatch.setattr(tc, "_recorded_build_sha", lambda _: new)
    monkeypatch.setattr(tc, "_project_git_url", lambda _: str(origin))
    assert auto(spec_dir)["sent"]
    assert auto(spec_dir)["reason"] == "already_sent"
    git(repo, "push", "-q", "origin", f":{BRANCH}")  # deleted on merge
    assert auto(spec_dir)["reason"] == "already_sent"
    assert git(origin, "for-each-ref", f"refs/heads/{BRANCH}") == ""
    assert [p["source_sha"] for p in posts] == [new]


def test_a_local_commit_on_the_job_commit_is_sent_once(env, monkeypatch):
    """A newer local commit on top of the Job's record is sent once, not twice."""
    repo, spec_dir, origin, posts, _ = env
    job = git(repo, "rev-parse", "HEAD")
    git(repo, "push", "-q", "origin", BRANCH)
    commit(repo, "more")
    monkeypatch.setattr(tc, "_recorded_build_sha", lambda _: job)
    monkeypatch.setattr(tc, "_project_git_url", lambda _: str(origin))
    assert auto(spec_dir)["sent"]
    assert auto(spec_dir)["reason"] == "already_sent"
    assert [p["source_sha"] for p in posts] == [git(repo, "rev-parse", "HEAD")]


def test_a_diverged_local_branch_is_not_skipped(env, monkeypatch):
    """Local commits beside the Job's commit, its branch deleted: never tested."""
    repo, spec_dir, origin, posts, _ = env
    base = git(repo, "rev-parse", "HEAD")
    commit(repo, "job")
    job = git(repo, "rev-parse", "HEAD")
    git(repo, "push", "-q", "origin", BRANCH)
    git(repo, "reset", "-q", "--hard", base)
    monkeypatch.setattr(tc, "_recorded_build_sha", lambda _: job)
    monkeypatch.setattr(tc, "_project_git_url", lambda _: str(origin))
    assert auto(spec_dir)["sent"]
    commit(repo, "local")
    git(repo, "push", "-q", "origin", f":{BRANCH}")
    assert auto(spec_dir)["sent"]
    assert [p["source_sha"] for p in posts] == [job, git(repo, "rev-parse", "HEAD")]


def test_a_commit_that_never_reached_origin_is_sent_again(env, monkeypatch):
    _, spec_dir, _, posts, _ = env
    monkeypatch.setattr(tc, "_push_with_lease", lambda *_: False)
    assert auto(spec_dir)["sent"]
    assert auto(spec_dir)["sent"]
    assert len(posts) == 2
    assert "_unpushed" not in posts[0]


def test_a_sent_build_is_not_reported_empty(env, monkeypatch):
    """Branch deleted on merge and no recorded commits (#1414): still already sent."""
    _, spec_dir, _, _, _ = env
    auto(spec_dir)
    monkeypatch.setattr(tc, "build_commit_count", lambda *_: 0)
    assert auto(spec_dir)["reason"] == "already_sent"


@pytest.mark.parametrize(("reason", "warns"), [("already_sent", 0), ("http_error", 1)])
def test_completion_does_not_warn_on_a_repeat(env, monkeypatch, caplog, reason, warns):
    from server.services import completion, merger
    from server.services import completion_orchestration as orch

    repo, spec_dir, _, _, _ = env

    async def handoff(*_a, **_k):
        return {"sent": False, "reason": reason}

    monkeypatch.setattr(tc, "maybe_auto_handoff_tfactory", handoff)
    monkeypatch.setattr(completion, "emit_terminal_completion", lambda *_a, **_k: None)
    monkeypatch.setattr(merger, "process_one", lambda *_a, **_k: {})
    asyncio.run(
        orch.run_terminal_completion(
            spec_dir=spec_dir,
            project_path=repo,
            spec_id=SPEC,
            task_id=f"p:{SPEC}",
            backend_path=Path(tc.__file__).parents[1],
            is_terminal=True,
            is_completed=True,
            terminal_status="completed",
            logger=logging.getLogger("t2537"),
        )
    )
    assert caplog.text.count("auto-handoff") == warns
