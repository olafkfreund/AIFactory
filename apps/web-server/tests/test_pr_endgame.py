"""Tests for the PR endgame orchestrator (#71 Phase 4).

The endgame opens a PR, requests a Copilot review, and — only on APPROVED and
only when AIFACTORY_AUTO_MERGE is on — merges and re-tests. CHANGES_REQUESTED, a
timeout, or both flags off must NEVER merge. Every git/gh call is faked via an
injectable runner, so these tests touch no network/git.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

_WS = Path(__file__).resolve().parents[1]
if str(_WS) not in sys.path:
    sys.path.insert(0, str(_WS))

import server.services.project_settings_store as pss  # noqa: E402
from server.services import pr_endgame as pe  # noqa: E402
from server.services.pr_endgame import CmdResult  # noqa: E402


@pytest.fixture(autouse=True)
def _isolated_host(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests model a legacy task on an isolated host (#1667, D4-i)."""
    monkeypatch.setenv("AIFACTORY_BUILD_BACKEND", "kubejob")
    # kubejob counts as isolated only with the durable store (#1667).
    monkeypatch.setattr("server.services.job_state_store.store_enabled", lambda: True)


@pytest.fixture(autouse=True)
def _verified_green(
    monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    """These tests drive the review/merge flow, not the #1695 gate (its own
    tests are in test_trusted_contract_merge.py). Since #1697 every auto-merge
    task gets that gate, so stand in a green one."""
    if request.node.path != Path(__file__):
        return
    monkeypatch.setattr(pe, "_build_merge_gate", lambda *_a, **_k: lambda _h: True)
    monkeypatch.setattr("server.services.qa_gate.check", lambda *_a: None)
    real_head = pe._pr_head
    # A FakeRunner without a head route still yields a head to gate on.
    monkeypatch.setattr(pe, "_pr_head", lambda *a: real_head(*a) or "deadbeef")


class FakeRunner:
    """Routes argv → CmdResult by matching substrings; records calls."""

    def __init__(self, routes: dict[str, CmdResult]):
        self.routes = routes
        self.calls: list[list[str]] = []

    def __call__(self, argv, cwd=None):
        self.calls.append(argv)
        joined = " ".join(argv)
        for needle, result in self.routes.items():
            if needle in joined:
                return result
        return CmdResult(0, "", "")

    def saw(self, needle: str) -> bool:
        return any(needle in " ".join(c) for c in self.calls)


# ── flag gates ─────────────────────────────────────────────────────────────


def test_flags_default_off(monkeypatch):
    monkeypatch.delenv("AIFACTORY_AUTO_PR", raising=False)
    monkeypatch.delenv("AIFACTORY_AUTO_MERGE", raising=False)
    assert pe.is_auto_pr_enabled() is False
    assert pe.is_auto_merge_enabled() is False


def test_flags_on(monkeypatch):
    monkeypatch.setenv("AIFACTORY_AUTO_PR", "true")
    monkeypatch.setenv("AIFACTORY_AUTO_MERGE", "1")
    assert pe.is_auto_pr_enabled() is True
    assert pe.is_auto_merge_enabled() is True


# ── primitives ───────────────────────────────────────────────────────────────


def test_parse_pr_number():
    assert pe._parse_pr_number("https://github.com/o/r/pull/42") == 42
    assert pe._parse_pr_number("no url here") is None


def test_create_pr_parses_number():
    r = FakeRunner(
        {
            "git push": CmdResult(0, "", ""),
            "pr create": CmdResult(0, "https://github.com/o/r/pull/7", ""),
        }
    )
    pr = pe.create_pr(
        worktree=Path("/tmp"), branch="b", base="main", title="t", body="b", runner=r
    )
    assert pr == 7
    assert r.saw("pr create")
    # #1688: auth is per call (github_env); no global helper.
    assert not r.saw("auth setup-git")


def test_create_pr_refuses_head_mismatch_after_push(tmp_path: Path) -> None:
    r = FakeRunner(
        {
            "git grep": CmdResult(1, "", ""),
            "git push": CmdResult(0, "", ""),
            "git ls-remote": CmdResult(0, "other-sha\trefs/heads/b", ""),
            "pr create": CmdResult(0, "https://github.com/o/r/pull/7", ""),
        }
    )
    pr = pe.create_pr(
        worktree=tmp_path,
        branch="b",
        base="main",
        title="t",
        body="b",
        expected_head="reviewed-sha",
        runner=r,
    )
    assert pr is None
    assert r.saw("reviewed-sha:refs/heads/b")
    assert not r.saw("pr create")


def test_default_runner_hands_gh_a_config_dir_not_the_token(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    token = "ghp_1688FakeTokenSentinelDoNotLeak"  # noqa: S105  # gitleaks:allow
    monkeypatch.setenv("GITHUB_TOKEN", token)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    seen: list[tuple[dict[str, str], str]] = []

    def read_hosts(env: dict[str, str]) -> str:
        return Path(env["GH_CONFIG_DIR"], "hosts.yml").read_text()

    def fake_run(argv: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        env = dict(kw["env"])
        seen.append((env, read_hosts(env)))  # at call time: the dir is gone after
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(pe.subprocess, "run", fake_run)
    pe._default_runner(["gh", "pr", "list"], None)
    assert seen
    env, hosts = seen[0]
    assert token in hosts
    assert all(token not in v for v in env.values())
    assert "GITHUB_TOKEN" not in env
    assert list(tmp_path.glob("aif-gh-*")) == []


def test_create_pr_upload_failure_still_opens_pr(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # #1721: a failed LFS upload logs a warning and still pushes the ref and
    # goes on to `gh pr create`.
    real_which = shutil.which
    monkeypatch.setattr(
        "core.child_env.shutil.which",
        lambda c, *a, **k: "/x/git-lfs" if c == "git-lfs" else real_which(c, *a, **k),
    )
    r = FakeRunner(
        {
            "git grep": CmdResult(0, "", ""),
            "get-url": CmdResult(0, "https://github.com/o/r", ""),
            "--get-regexp": CmdResult(1, "", ""),
            "lfs push": CmdResult(2, "", "boom"),
            "pr create": CmdResult(0, "https://github.com/o/r/pull/11", ""),
        }
    )
    with caplog.at_level("WARNING", logger="core.child_env"):
        pr = pe.create_pr(
            worktree=Path("/wt"),
            branch="b",
            base="main",
            title="t",
            body="b",
            runner=r,
        )
    assert pr == 11
    assert "boom" in caplog.text
    assert r.saw("lfs push")
    assert any(c[:2] == ["git", "push"] for c in r.calls)


def test_create_pr_fetches_branch_from_origin_before_push():
    # #959: on the kubejob/packed path the build branch was pushed to origin from
    # the Job; the control-plane worktree has no local ref, so create_pr must fetch
    # it from origin before the push/gh-pr-create or the refspec doesn't resolve.
    r = FakeRunner(
        {
            "git grep": CmdResult(1, "", ""),  # no filter=lfs: no LFS step (#1721)
            "fetch -- origin": CmdResult(0, "", ""),
            "git push": CmdResult(0, "", ""),
            "pr create": CmdResult(0, "https://github.com/o/r/pull/9", ""),
        }
    )
    pr = pe.create_pr(
        worktree=Path("/tmp"),
        branch="aifactory/045-x",
        base="main",
        title="t",
        body="b",
        runner=r,
    )
    assert pr == 9
    # The fetch names the branch ref explicitly before the push.
    assert r.saw(
        "fetch -- origin refs/heads/aifactory/045-x:refs/heads/aifactory/045-x"
    )
    fetch_i = next(
        i
        for i, c in enumerate(r.calls)
        if "fetch" in " ".join(c) and "origin" in " ".join(c)
    )
    push_i = next(i for i, c in enumerate(r.calls) if "git push" in " ".join(c))
    assert fetch_i < push_i


def test_create_pr_survives_fetch_failure():
    # Fail-safe: a fetch miss (co-mount path / branch not on origin) must not abort
    # the endgame — create_pr still attempts the push + gh pr create.
    r = FakeRunner(
        {
            "fetch -- origin": CmdResult(1, "", "couldn't find remote ref"),
            "git push": CmdResult(0, "", ""),
            "pr create": CmdResult(0, "https://github.com/o/r/pull/10", ""),
        }
    )
    pr = pe.create_pr(
        worktree=Path("/tmp"), branch="b", base="main", title="t", body="b", runner=r
    )
    assert pr == 10
    assert r.saw("pr create")


COPILOT = "copilot-pull-request-reviewer[bot]"


def _reviews(*pairs: tuple[str, str]) -> CmdResult:
    """pairs of (state, login) → the JSON gh returns for .../reviews."""
    return CmdResult(
        0, json.dumps([{"state": s, "login": login} for s, login in pairs]), ""
    )


def test_read_review_verdict_copilot_aware():
    r = FakeRunner({"reviews": _reviews(("APPROVED", COPILOT))})
    rs = pe.read_review_verdict("o", "r", 1, runner=r)
    assert rs.verdict == "approved" and rs.copilot_approved and rs.copilot_reviewed

    r = FakeRunner({"reviews": _reviews(("APPROVED", "alice"))})  # human, not copilot
    rs = pe.read_review_verdict("o", "r", 1, runner=r)
    assert (
        rs.verdict == "approved" and not rs.copilot_approved and not rs.copilot_reviewed
    )

    r = FakeRunner(
        {"reviews": _reviews(("CHANGES_REQUESTED", COPILOT), ("APPROVED", "alice"))}
    )
    rs = pe.read_review_verdict("o", "r", 1, runner=r)
    assert rs.verdict == "changes_requested" and rs.copilot_changes_requested


# ── human_approval_head (#1663) ──────────────────────────────────────────────


def _rv(
    state: str, login: str = "alice", type_: str = "User", commit_id: str = "abc"
) -> dict[str, str]:
    return {"state": state, "login": login, "type": type_, "commit_id": commit_id}


def _approval_runner(
    *rows: dict[str, str],
    pr_rc: int = 0,
    rv_rc: int = 0,
    raw: str | None = None,
    merge: CmdResult | None = None,
) -> FakeRunner:
    """PR route + newline-delimited reviews route (what --paginate --jq emits).

    "--paginate" and ".head.sha" come before "reviews": first match wins.
    """
    body = raw if raw is not None else "\n".join(json.dumps(x) for x in rows)
    pr = json.dumps({"head": "abc", "author": "olafkfreund"})
    routes = {
        ".head.sha": CmdResult(pr_rc, pr, ""),
        "--paginate": CmdResult(rv_rc, body, ""),
        "reviews": _reviews(("APPROVED", COPILOT)),
    }
    if merge:
        routes["pr merge"] = merge
    return FakeRunner(routes)


def test_human_approval_head_returns_the_approved_sha() -> None:
    r = _approval_runner(_rv("APPROVED"))
    assert pe.human_approval_head("o", "r", 5, runner=r) == "abc"


@pytest.mark.parametrize(
    "rows",
    [
        [_rv("APPROVED", login="olafkfreund")],  # the PR author
        [_rv("APPROVED", login="dependabot[bot]", type_="Bot")],
        [_rv("APPROVED", commit_id="old")],  # stale
        [_rv("APPROVED"), _rv("CHANGES_REQUESTED")],
        [_rv("APPROVED"), _rv("DISMISSED")],
        # another reviewer's standing change request blocks the approval
        [_rv("APPROVED"), _rv("CHANGES_REQUESTED", login="bob")],
        # a deleted / unidentified account is not a human approver
        [{"state": "APPROVED", "login": None, "type": None, "commit_id": "abc"}],
    ],
)
def test_human_approval_head_rejects(rows: list[dict[str, str]]) -> None:
    assert pe.human_approval_head("o", "r", 5, runner=_approval_runner(*rows)) is None


def test_human_approval_head_ignores_a_later_comment() -> None:
    r = _approval_runner(_rv("APPROVED"), _rv("COMMENTED"))
    assert pe.human_approval_head("o", "r", 5, runner=r) == "abc"


@pytest.mark.parametrize("kw", [{"pr_rc": 1}, {"rv_rc": 1}, {"raw": "not json"}])
def test_human_approval_head_fails_closed(kw: dict[str, Any]) -> None:
    r = _approval_runner(_rv("APPROVED"), **kw)
    assert pe.human_approval_head("o", "r", 5, runner=r) is None


def _gated_watch(r: FakeRunner) -> dict[str, Any]:
    return asyncio.run(
        pe.watch_and_finish(
            owner="o",
            repo="r",
            pr=5,
            auto_merge=True,
            human_approval_required=True,
            runner=r,
            poll_interval=0,
            max_minutes=1,
        )
    )


def test_watcher_without_human_approval_never_merges() -> None:
    r = _approval_runner()
    res = _gated_watch(r)
    assert res["merged"] is False
    assert not r.saw("pr merge")


def test_watcher_merges_bound_to_the_approved_commit() -> None:
    r = _approval_runner(_rv("APPROVED"), merge=CmdResult(0, "merged", ""))
    _gated_watch(r)
    assert r.saw("--match-head-commit abc")


def test_bound_merge_never_updates_the_branch() -> None:
    r = _approval_runner(
        _rv("APPROVED"), merge=CmdResult(1, "", "not mergeable: behind")
    )
    _gated_watch(r)
    assert not r.saw("update-branch")


def test_1766_watcher_stops_at_the_wall_clock_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Each poll "takes" 10 minutes (a hung gh/TFactory); 20 min = 40 polls
    # by count, but the deadline must end it after about two.
    clock = iter(range(0, 10**6, 600))
    # Patch only pr_endgame's view of time: asyncio itself reads time.monotonic.
    monkeypatch.setattr(pe, "time", SimpleNamespace(monotonic=lambda: next(clock)))
    r = FakeRunner({"reviews": _reviews()})
    res = asyncio.run(
        pe.watch_and_finish(
            owner="o",
            repo="r",
            pr=5,
            auto_merge=False,
            runner=r,
            poll_interval=0,
            max_minutes=20,
        )
    )
    assert "review_timeout" in res["reason"]
    assert 0 < sum("reviews" in " ".join(c) for c in r.calls) < 5


# ── watch_and_finish (Copilot-gated) ─────────────────────────────────────────


def test_changes_requested_never_merges():
    r = FakeRunner({"reviews": _reviews(("CHANGES_REQUESTED", COPILOT))})
    res = asyncio.run(
        pe.watch_and_finish(
            owner="o",
            repo="r",
            pr=3,
            auto_merge=True,
            runner=r,
            poll_interval=0,
            max_minutes=1,
        )
    )
    assert res["merged"] is False and res["reason"] == "changes_requested"
    assert res["copilot_changes_requested"] is True
    assert not r.saw("pr merge")


def test_copilot_approved_with_flag_merges_and_retests():
    r = FakeRunner(
        {
            "reviews": _reviews(("APPROVED", COPILOT)),
            "pr merge": CmdResult(0, "merged", ""),
        }
    )
    retested = {"called": False}
    res = asyncio.run(
        pe.watch_and_finish(
            owner="o",
            repo="r",
            pr=5,
            auto_merge=True,
            runner=r,
            poll_interval=0,
            max_minutes=1,
            on_approved_merged=lambda: retested.update(called=True),
        )
    )
    assert res["merged"] is True and res["verdict"] == "approved"
    assert r.saw("pr merge") and retested["called"] is True


def test_copilot_approved_without_flag_does_not_merge():
    r = FakeRunner({"reviews": _reviews(("APPROVED", COPILOT))})
    res = asyncio.run(
        pe.watch_and_finish(
            owner="o",
            repo="r",
            pr=5,
            auto_merge=False,
            runner=r,
            poll_interval=0,
            max_minutes=1,
        )
    )
    assert res["merged"] is False and res["reason"] == "auto_merge_disabled"
    assert not r.saw("pr merge")


def test_human_approval_alone_does_not_merge_when_require_copilot():
    # The whole point: don't merge around Copilot. A human APPROVED but Copilot
    # hasn't reviewed → keep waiting → timeout → human-stop, never merge.
    r = FakeRunner({"reviews": _reviews(("APPROVED", "alice"))})
    res = asyncio.run(
        pe.watch_and_finish(
            owner="o",
            repo="r",
            pr=5,
            auto_merge=True,
            runner=r,
            poll_interval=0,
            max_minutes=1,
        )
    )
    assert res["merged"] is False and "review_timeout" in res["reason"]
    assert not r.saw("pr merge")


def test_no_copilot_review_times_out_without_merge():
    r = FakeRunner({"reviews": _reviews(("COMMENTED", COPILOT))})
    res = asyncio.run(
        pe.watch_and_finish(
            owner="o",
            repo="r",
            pr=9,
            auto_merge=True,
            runner=r,
            poll_interval=0,
            max_minutes=1,
        )
    )
    assert res["merged"] is False and "review_timeout" in res["reason"]


def test_require_copilot_false_allows_human_approval():
    r = FakeRunner(
        {
            "reviews": _reviews(("APPROVED", "alice")),
            "pr merge": CmdResult(0, "merged", ""),
        }
    )
    res = asyncio.run(
        pe.watch_and_finish(
            owner="o",
            repo="r",
            pr=5,
            auto_merge=True,
            require_copilot=False,
            runner=r,
            poll_interval=0,
            max_minutes=1,
        )
    )
    assert res["merged"] is True


# ── per-project settings flags ───────────────────────────────────────────────


def test_flags_read_project_env_over_global(tmp_path, monkeypatch):
    monkeypatch.setenv("AIFACTORY_AUTO_PR", "false")  # global default off
    pss._SNAPSHOT[pss.project_key(tmp_path)] = {
        "AIFACTORY_AUTO_PR": "true",
        "AIFACTORY_AUTO_MERGE": "false",
    }
    # project setting (true) overrides the global env (false)
    assert pe.is_auto_pr_enabled(tmp_path) is True
    assert pe.is_auto_merge_enabled(tmp_path) is False
    # no project_path → falls back to global env
    assert pe.is_auto_pr_enabled(None) is False


def test_agent_written_env_file_is_ignored(tmp_path, monkeypatch):
    monkeypatch.delenv("AIFACTORY_AUTO_MERGE", raising=False)
    pss._SNAPSHOT[pss.project_key(tmp_path)] = {}
    env_dir = tmp_path / ".aifactory"
    env_dir.mkdir()
    (env_dir / ".env").write_text("AIFACTORY_AUTO_MERGE=true\n")
    assert pe.is_auto_merge_enabled(tmp_path) is False


def test_auto_merge_held_when_settings_never_loaded(tmp_path, monkeypatch):
    """#1795: no loaded settings (DB down since start) holds auto-merge."""
    monkeypatch.setenv("AIFACTORY_AUTO_MERGE", "true")  # global default on
    pss._SNAPSHOT.pop(pss.project_key(tmp_path), None)
    assert pe.is_auto_merge_enabled(tmp_path) is False
    pss._SNAPSHOT[pss.project_key(tmp_path)] = {}
    assert pe.is_auto_merge_enabled(tmp_path) is True


def test_auto_merge_off_logs_its_source_not_value(tmp_path, monkeypatch, caplog):
    """#2248: an "off" decision says where it came from."""
    monkeypatch.delenv("AIFACTORY_AUTO_MERGE", raising=False)
    pss._SNAPSHOT[pss.project_key(tmp_path)] = {}
    with caplog.at_level("INFO", logger=pe.logger.name):
        assert pe.is_auto_merge_enabled(tmp_path) is False
    assert "auto_merge off: source=env" in caplog.text
    caplog.clear()
    pss._SNAPSHOT[pss.project_key(tmp_path)] = {"AIFACTORY_AUTO_MERGE": "false"}
    with caplog.at_level("INFO", logger=pe.logger.name):
        assert pe.is_auto_merge_enabled(tmp_path) is False
    assert "auto_merge off: source=project" in caplog.text
    pss._SNAPSHOT.pop(pss.project_key(tmp_path), None)
    with caplog.at_level("INFO", logger=pe.logger.name):
        assert pe.is_auto_merge_enabled(tmp_path) is False
    assert "project settings not loaded" in caplog.text


# ── full chain (inline) ──────────────────────────────────────────────────────


def test_run_pr_endgame_full_chain():
    r = FakeRunner(
        {
            "git push": CmdResult(0, "", ""),
            "pr create": CmdResult(0, "https://github.com/o/r/pull/11", ""),
            "requested_reviewers": CmdResult(
                0, '{"requested_reviewers": [{"login": "Copilot"}]}', ""
            ),
            "reviews": _reviews(
                ("APPROVED", COPILOT)
            ),  # Copilot approved → gate satisfied
            "pr merge": CmdResult(0, "merged", ""),
        }
    )
    res = asyncio.run(
        pe.run_pr_endgame(
            spec_dir=Path("/tmp"),
            spec_id="010-x",
            worktree=Path("/tmp"),
            branch="auto-claude/010-x",
            base="main",
            repo="o/r",
            auto_merge=True,
            reviewer="copilot",
            runner=r,
            background=False,
            trusted=None,
        )
    )
    assert res["ok"] and res["pr"] == 11 and res["merged"] is True
    assert r.saw("requested_reviewers")  # Copilot review was requested


def test_run_pr_endgame_aifactory_reviewer_uses_engine_verdict():
    # Default reviewer (aifactory): no Copilot request; merge gated on review_fn.
    r = FakeRunner(
        {
            "git push": CmdResult(0, "", ""),
            "pr create": CmdResult(0, "https://github.com/o/r/pull/12", ""),
            "pr merge": CmdResult(0, "merged", ""),
        }
    )
    opened = {}
    res = asyncio.run(
        pe.run_pr_endgame(
            spec_dir=Path("/tmp"),
            spec_id="012-x",
            worktree=Path("/tmp"),
            branch="aifactory/012-x",
            base="main",
            repo="o/r",
            auto_merge=True,
            review_fn=lambda: pe.ReviewState("approved"),
            on_pr_opened=lambda prn: opened.update(pr=prn),
            runner=r,
            background=False,
            trusted=None,
        )
    )
    assert res["ok"] and res["merged"] is True
    assert opened.get("pr") == 12  # reviewer trigger fired with the PR number
    assert not r.saw("requested_reviewers")  # Copilot NOT requested


def test_adopted_pr_ready_after_exact_head_verdict(tmp_path, monkeypatch):
    spec = tmp_path / "spec"
    spec.mkdir()
    (spec / "task_metadata.json").write_text(json.dumps({"pr_number": 27}))
    monkeypatch.setattr(
        "server.services.trusted_contract.adopted_handoff",
        lambda *_a: {"source_branch": "factory/27-x", "pr_number": 27, "repo": "o/r"},
    )
    calls = []
    runner = FakeRunner({".head.sha": CmdResult(0, "a" * 40, "")})

    async def attach(*_args):
        calls.append("attach")
        return {"sent": True}

    async def label(*_args):
        return None

    monkeypatch.setattr("pfactory.tfactory_client.send_pr_attach", attach)
    monkeypatch.setattr(pe, "_adopted_issue_label", label)
    monkeypatch.setattr(
        pe, "_build_merge_gate", lambda *_a, **_k: lambda head: head == "a" * 40
    )
    monkeypatch.setattr(pe, "create_pr", lambda **_k: pytest.fail("must reuse PR"))
    monkeypatch.setattr(pe, "merge_pr", lambda *_a, **_k: pytest.fail("must not merge"))

    result = asyncio.run(
        pe.run_pr_endgame(
            spec_dir=spec,
            spec_id="001-x",
            worktree=spec,
            branch="factory/27-x",
            base="dev",
            repo="o/r",
            auto_merge=True,
            background=False,
            trusted=None,
            runner=runner,
        )
    )
    assert result["ready"] is True and result["merged"] is False
    assert calls == ["attach"]
    assert runner.saw("pr ready 27")
    assert not runner.saw("pr create") and not runner.saw("pr merge")


_A, _B = "a" * 40, "b" * 40
_FLIPPED_TWICE = [("gate", _A), "ready", "undo", ("gate", _B), "ready"]


@pytest.mark.parametrize(
    ("heads", "undo", "polls", "ready", "events"),
    [
        # The head moved during the flip: back to draft, the new head is verified.
        ([_A, _A, _B, _B, _B, _B], CmdResult(0, "", ""), 20, True, _FLIPPED_TWICE),
        # Unreadable after the flip is treated as moved.
        ([_A, _A, None, _B, _B, _B], CmdResult(0, "", ""), 20, True, _FLIPPED_TWICE),
        # The undo fails or raises: needs-human, never done.
        ([_A, _A, _B], CmdResult(1, "", "no"), 20, False, _FLIPPED_TWICE[:3]),
        (
            [_A, _A, _B],
            subprocess.TimeoutExpired("gh", 1),
            20,
            False,
            _FLIPPED_TWICE[:3],
        ),
        # Last poll: the PR stays in draft for a human (accepted bounded outcome).
        ([_A, _A, _B], CmdResult(0, "", ""), 0, False, _FLIPPED_TWICE[:3]),
    ],
)
def test_adopted_pr_head_change_during_ready_flip(  # noqa: PLR0913
    tmp_path, monkeypatch, heads, undo, polls, ready, events
):
    """#2178: a head that moves while the PR is flipped ready is re-verified."""
    seen: list[Any] = []
    labels: list[str] = []

    def runner(argv: list[str], _cwd: str | None) -> CmdResult:
        assert argv[:3] == ["gh", "pr", "ready"], argv
        if "--undo" not in argv:
            seen.append("ready")
            return CmdResult(0, "", "")
        seen.append("undo")
        if isinstance(undo, Exception):
            raise undo
        return undo

    def gate(head: str) -> bool:
        seen.append(("gate", head))
        return True

    async def label(*args):
        labels.append(args[-1])

    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr(pe.asyncio, "sleep", no_sleep)
    monkeypatch.setattr(pe, "_MAX_POLL_MINUTES", polls)
    monkeypatch.setattr(pe, "_pr_head", lambda *_a: heads.pop(0))

    result = asyncio.run(
        pe._finish_adopted_pr(
            27,
            gate,
            head=lambda: asyncio.to_thread(pe._pr_head),
            ready=lambda head: pe._github_ready(tmp_path, ("o", "r"), 27, head, runner),
            label=label,
        )
    )
    assert seen == events
    if ready:
        assert result == {"pr": 27, "ready": True, "merged": False}
        assert labels.count("factory:done") == 1
    else:
        assert result["ready"] is False
        assert labels[-1] == "factory:needs-human"
        assert "factory:done" not in labels


def test_adopted_identity_requires_both_local_copies_to_match(tmp_path, monkeypatch):
    from server.services import trusted_contract  # noqa: PLC0415

    spec = tmp_path / "spec"
    spec.mkdir()
    identity = {
        "source_branch": "factory/27-x",
        "approved_head_sha": "a" * 40,
        "pr_number": 27,
        "repo": "o/r",
    }
    (spec / "task_metadata.json").write_text(
        json.dumps({**identity, "github_repo": identity["repo"]})
    )
    (spec / "requirements.json").write_text(json.dumps({"provenance": identity}))
    monkeypatch.setattr(
        trusted_contract,
        "resolve_contract",
        lambda *_a: ("verified", {"provenance": identity}),
    )
    assert trusted_contract.adopted_handoff(spec, None) == identity
    (spec / "requirements.json").write_text(json.dumps({"provenance": {}}))
    with pytest.raises(ValueError, match="differs"):
        trusted_contract.adopted_handoff(spec, None)


def test_run_pr_endgame_no_repo():
    res = asyncio.run(
        pe.run_pr_endgame(
            spec_dir=Path("/tmp"),
            spec_id="x",
            worktree=Path("/tmp"),
            branch="b",
            base="main",
            repo="",
            background=False,
            trusted=None,
        )
    )
    assert res["ok"] is False and res["reason"] == "no_repo"


# ── gather_pr_context ────────────────────────────────────────────────────────


def test_gather_pr_context_no_worktree(tmp_path):
    assert pe.gather_pr_context(tmp_path, tmp_path, "spec-1", trusted=None) is None


def test_gather_pr_context_resolves_repo(tmp_path):
    spec_id = "spec-1"
    wt = tmp_path / ".aifactory" / "worktrees" / "tasks" / spec_id
    wt.mkdir(parents=True)
    spec_dir = tmp_path / ".aifactory" / "specs" / spec_id
    spec_dir.mkdir(parents=True)
    (spec_dir / "requirements.json").write_text(
        json.dumps({"github_repo": "olafkfreund/demo"})
    )
    r = FakeRunner({"rev-parse": CmdResult(0, "auto-claude/spec-1", "")})
    ctx = pe.gather_pr_context(tmp_path, spec_dir, spec_id, runner=r, trusted=None)
    assert ctx is not None
    assert ctx["branch"] == "auto-claude/spec-1"
    assert ctx["repo"] == "olafkfreund/demo"


def test_gather_pr_context_worktree_on_dev_base_resolves_build_branch(tmp_path):
    """A worktree sitting on a `dev` base must resolve to the build branch (#980).

    The guard used to be the literal {"HEAD", "main", "master"}, so on a repo
    whose base is `dev` it never fired: `dev` was taken for the build branch,
    and create_pr's `git fetch origin dev:dev` was then refused by git --
    "refusing to fetch into branch 'refs/heads/dev' checked out at ..." --
    because that branch is checked out in the very worktree being fetched into.
    The branch was pushed but no PR ever opened. Observed live on TFactory #728.
    """
    spec_id = "002-mcp-health"
    wt = tmp_path / ".aifactory" / "worktrees" / "tasks" / spec_id
    wt.mkdir(parents=True)
    spec_dir = tmp_path / ".aifactory" / "specs" / spec_id
    spec_dir.mkdir(parents=True)
    (spec_dir / "requirements.json").write_text(
        json.dumps({"github_repo": "olafkfreund/TFactory"})
    )
    (spec_dir / "task_metadata.json").write_text(json.dumps({"base_branch": "dev"}))
    # The control-plane worktree stayed on the base branch, as it does on the
    # kubejob path.
    r = FakeRunner({"rev-parse": CmdResult(0, "dev", "")})
    ctx = pe.gather_pr_context(tmp_path, spec_dir, spec_id, runner=r, trusted=None)
    assert ctx is not None
    assert ctx["base"] == "dev"
    assert ctx["branch"] == f"aifactory/{spec_id}", (
        "a worktree on the base branch must resolve to the build branch, "
        "never to the base itself"
    )
    assert ctx["branch"] != ctx["base"], "head and base must never be equal"


def test_gather_pr_context_custom_base_still_resolves(tmp_path):
    """Not special-casing `dev`: any configured base behaves the same."""
    spec_id = "spec-9"
    (tmp_path / ".aifactory" / "worktrees" / "tasks" / spec_id).mkdir(parents=True)
    spec_dir = tmp_path / ".aifactory" / "specs" / spec_id
    spec_dir.mkdir(parents=True)
    (spec_dir / "requirements.json").write_text(
        json.dumps({"github_repo": "olafkfreund/demo"})
    )
    (spec_dir / "task_metadata.json").write_text(
        json.dumps({"base_branch": "integration"})
    )
    r = FakeRunner({"rev-parse": CmdResult(0, "integration", "")})
    ctx = pe.gather_pr_context(tmp_path, spec_dir, spec_id, runner=r, trusted=None)
    assert ctx is not None and ctx["branch"] == f"aifactory/{spec_id}"


def test_gather_pr_context_real_build_branch_is_not_overridden(tmp_path):
    """The guard must not hijack a legitimate head that merely differs from base."""
    spec_id = "spec-8"
    (tmp_path / ".aifactory" / "worktrees" / "tasks" / spec_id).mkdir(parents=True)
    spec_dir = tmp_path / ".aifactory" / "specs" / spec_id
    spec_dir.mkdir(parents=True)
    (spec_dir / "requirements.json").write_text(
        json.dumps({"github_repo": "olafkfreund/demo"})
    )
    (spec_dir / "task_metadata.json").write_text(json.dumps({"base_branch": "dev"}))
    r = FakeRunner({"rev-parse": CmdResult(0, "feature/hand-made", "")})
    ctx = pe.gather_pr_context(tmp_path, spec_dir, spec_id, runner=r, trusted=None)
    assert ctx is not None and ctx["branch"] == "feature/hand-made"


def test_gather_pr_context_base_from_task_metadata(tmp_path):
    """task_metadata.base_branch sets the PR base EVEN when requirements.json
    names the repo — it used to be read only on the repo-fallback path, so a
    dev-integrating repo silently got its PR opened against main."""
    spec_id = "spec-1"
    wt = tmp_path / ".aifactory" / "worktrees" / "tasks" / spec_id
    wt.mkdir(parents=True)
    spec_dir = tmp_path / ".aifactory" / "specs" / spec_id
    spec_dir.mkdir(parents=True)
    (spec_dir / "requirements.json").write_text(
        json.dumps({"github_repo": "olafkfreund/AIFactory"})
    )
    (spec_dir / "task_metadata.json").write_text(json.dumps({"base_branch": "dev"}))
    r = FakeRunner({"rev-parse": CmdResult(0, "aifactory/spec-1", "")})
    ctx = pe.gather_pr_context(tmp_path, spec_dir, spec_id, runner=r, trusted=None)
    assert ctx is not None
    assert ctx["repo"] == "olafkfreund/AIFactory"
    assert ctx["base"] == "dev"


def test_gather_pr_context_base_defaults_to_main(tmp_path):
    spec_id = "spec-1"
    (tmp_path / ".aifactory" / "worktrees" / "tasks" / spec_id).mkdir(parents=True)
    spec_dir = tmp_path / ".aifactory" / "specs" / spec_id
    spec_dir.mkdir(parents=True)
    (spec_dir / "requirements.json").write_text(json.dumps({"github_repo": "o/r"}))
    r = FakeRunner({"rev-parse": CmdResult(0, "b", "")})
    ctx = pe.gather_pr_context(tmp_path, spec_dir, spec_id, runner=r, trusted=None)
    assert ctx["base"] == "main"


# ── PR title/body: origin-issue closing keyword ─────────────────────────────


def test_pr_body_carries_fixes_for_origin_issue(tmp_path):
    """An intake build's PR body ends in Fixes #N so the origin issue links to
    (and on a default-branch merge closes with) the PR."""
    (tmp_path / "requirements.json").write_text(
        json.dumps(
            {
                "title": "Fleet fix",
                "description": "do it",
                "provenance": {"issue_number": 321},
                "githubIssue": {"number": 321},
            }
        )
    )
    title, body = pe._pr_title_body(tmp_path, "spec-1")
    assert title == "Fleet fix"
    assert "Fixes #321" in body


def test_pr_body_no_issue_no_fixes(tmp_path):
    (tmp_path / "requirements.json").write_text(
        json.dumps({"title": "t", "description": "d"})
    )
    _, body = pe._pr_title_body(tmp_path, "spec-1")
    assert "Fixes #" not in body


def test_pr_body_lists_artifacts_before_fixes(tmp_path):
    artifacts = [
        {"stage": stage, "path": f"{stage}/2026-11-27-2263-links.md"}
        for stage in ("intent", "spec", "plan")
    ]
    (tmp_path / "requirements.json").write_text(
        json.dumps(
            {
                "description": "do it",
                "provenance": {"issue_number": 2263, "source_artifacts": artifacts},
            }
        )
    )
    _, body = pe._pr_title_body(tmp_path, "spec-1")
    assert body == (
        "do it\n\n---\n🤖 AIFactory auto-PR on a clean, QA-passed build."
        "\n\n**Artifacts**\n"
        "- intent: `intent/2026-11-27-2263-links.md`\n"
        "- spec: `spec/2026-11-27-2263-links.md`\n"
        "- plan: `plan/2026-11-27-2263-links.md`"
        "\n\nFixes #2263"
    )


def test_pr_body_artifacts_follow_attribution(tmp_path, monkeypatch):
    monkeypatch.setenv("AIFACTORY_AGENT_COMMIT_TRAILERS", "1")
    (tmp_path / "requirements.json").write_text(
        json.dumps(
            {
                "description": "do it",
                "agent_identity": "agent:aifactory/k1",
                "originator": "github:octocat",
                "provenance": {
                    "issue_number": 2263,
                    "source_artifacts": [
                        {"stage": "intent", "path": "intent/links.md"}
                    ],
                },
            }
        )
    )
    _, body = pe._pr_title_body(tmp_path, "spec-1")
    assert body.index("do it") < body.index("Authored by agent")
    assert body.index("Authored by agent") < body.index("Originator")
    assert body.index("Originator") < body.index("**Artifacts**")
    assert body.index("**Artifacts**") < body.index("Fixes #2263")


def test_pr_body_artifacts_use_stage_order(tmp_path):
    (tmp_path / "requirements.json").write_text(
        json.dumps(
            {
                "provenance": {
                    "source_artifacts": [
                        {"stage": stage, "path": f"{stage}/links.md"}
                        for stage in ("plan", "intent", "spec")
                    ]
                }
            }
        )
    )
    _, body = pe._pr_title_body(tmp_path, "spec-1")
    assert body.endswith(
        "**Artifacts**\n- intent: `intent/links.md`\n"
        "- spec: `spec/links.md`\n- plan: `plan/links.md`"
    )


def test_pr_body_artifacts_skip_invalid_and_duplicate_items(tmp_path):
    (tmp_path / "requirements.json").write_text(
        json.dumps(
            {
                "provenance": {
                    "source_artifacts": [
                        None,
                        "intent/stray.md",
                        {"stage": "intent"},
                        {"stage": "intent", "path": 3},
                        {"stage": "intent", "path": "intent/bad.txt"},
                        {"stage": "intent", "path": "intent/first.md"},
                        {"stage": "intent", "path": "intent/second.md"},
                        {"stage": "spec", "path": "spec/invalid.txt"},
                        {"stage": "plan", "path": "plan/only.md"},
                    ]
                }
            }
        )
    )
    _, body = pe._pr_title_body(tmp_path, "spec-1")
    assert body == (
        "Automated PR from AIFactory (clean build)."
        "\n\n**Artifacts**\n- intent: `intent/first.md`\n- plan: `plan/only.md`"
    )


@pytest.mark.parametrize(
    "path",
    [
        "intent/one\ntwo.md",
        "intent/one.md\n",
        "intent/../one.md",
        "intent/one`two.md",
        "spec/one.md",
        "intent/one.txt",
    ],
)
def test_pr_body_rejects_invalid_artifact_paths(tmp_path, path):
    (tmp_path / "requirements.json").write_text(
        json.dumps(
            {"provenance": {"source_artifacts": [{"stage": "intent", "path": path}]}}
        )
    )
    _, body = pe._pr_title_body(tmp_path, "spec-1")
    assert body == "Automated PR from AIFactory (clean build)."


@pytest.mark.parametrize(
    "provenance",
    [
        {},
        {"source_artifacts": "intent/one.md"},
        {"source_artifacts": [{"stage": "intent", "path": "intent/one.txt"}]},
        "not a dict",
    ],
)
def test_pr_body_artifacts_noop(tmp_path, provenance):
    (tmp_path / "requirements.json").write_text(
        json.dumps({"description": "do it", "provenance": provenance})
    )
    _, body = pe._pr_title_body(tmp_path, "spec-1")
    assert body == "do it\n\n---\n🤖 AIFactory auto-PR on a clean, QA-passed build."


def test_pr_body_artifacts_follow_default_body_without_description(tmp_path):
    (tmp_path / "requirements.json").write_text(
        json.dumps(
            {
                "provenance": {
                    "source_artifacts": [{"stage": "spec", "path": "spec/links.md"}]
                }
            }
        )
    )
    _, body = pe._pr_title_body(tmp_path, "spec-1")
    assert body == (
        "Automated PR from AIFactory (clean build)."
        "\n\n**Artifacts**\n- spec: `spec/links.md`"
    )


# ── #71 Phase A: configurable reviewer + AIFactory-verdict gate ──────────────


def test_resolve_pr_reviewer(tmp_path, monkeypatch):
    monkeypatch.delenv("AIFACTORY_PR_REVIEWER", raising=False)
    assert pe.resolve_pr_reviewer(None) == "aifactory"  # default
    monkeypatch.setenv("AIFACTORY_PR_REVIEWER", "copilot")
    assert pe.resolve_pr_reviewer(None) == "copilot"
    monkeypatch.setenv("AIFACTORY_PR_REVIEWER", "bogus")
    assert pe.resolve_pr_reviewer(None) == "aifactory"  # invalid → default
    # project setting wins
    pss._SNAPSHOT[pss.project_key(tmp_path)] = {"AIFACTORY_PR_REVIEWER": "any"}
    assert pe.resolve_pr_reviewer(tmp_path) == "any"


def test_verdict_from_review_result():
    assert pe.verdict_from_review_result(None).verdict == "pending"
    assert pe.verdict_from_review_result({}).verdict == "pending"
    # AIFactory engine's MergeVerdict vocabulary
    assert (
        pe.verdict_from_review_result({"verdict": "ready_to_merge"}).verdict
        == "approved"
    )
    assert (
        pe.verdict_from_review_result({"verdict": "needs_revision"}).verdict
        == "changes_requested"
    )
    assert (
        pe.verdict_from_review_result({"verdict": "blocked"}).verdict
        == "changes_requested"
    )
    assert (
        pe.verdict_from_review_result({"verdict": "merge_with_changes"}).verdict
        == "changes_requested"
    )
    # generic synonyms
    assert pe.verdict_from_review_result({"verdict": "approve"}).verdict == "approved"
    assert (
        pe.verdict_from_review_result({"verdict": "request_changes"}).verdict
        == "changes_requested"
    )
    # blockers field forces changes_requested + carries them as findings
    rs = pe.verdict_from_review_result(
        {"verdict": "ready_to_merge", "blockers": [{"title": "b"}]}
    )
    assert rs.verdict == "changes_requested" and rs.findings == [{"title": "b"}]
    # derive from findings when no verdict
    assert pe.verdict_from_review_result({"findings": []}).verdict == "approved"
    assert (
        pe.verdict_from_review_result({"findings": [{"severity": "high"}]}).verdict
        == "changes_requested"
    )
    # tolerate {data:{...}} wrapper
    assert (
        pe.verdict_from_review_result({"data": {"verdict": "ready_to_merge"}}).verdict
        == "approved"
    )


def test_aifactory_reviewer_gate_merges_on_engine_approval():
    # review_fn supplies the AIFactory engine verdict; no GitHub review state read.
    r = FakeRunner({"pr merge": CmdResult(0, "merged", "")})
    res = asyncio.run(
        pe.watch_and_finish(
            owner="o",
            repo="r",
            pr=5,
            auto_merge=True,
            review_fn=lambda: pe.ReviewState("approved"),
            runner=r,
            poll_interval=0,
            max_minutes=1,
        )
    )
    assert res["merged"] is True
    assert not r.saw("reviews")  # GitHub review state was NOT consulted


def test_aifactory_reviewer_changes_requested_human_stop():
    r = FakeRunner({})
    res = asyncio.run(
        pe.watch_and_finish(
            owner="o",
            repo="r",
            pr=5,
            auto_merge=True,
            review_fn=lambda: pe.ReviewState("changes_requested"),
            runner=r,
            poll_interval=0,
            max_minutes=1,
        )
    )
    assert res["merged"] is False and res["reason"] == "changes_requested"
    assert not r.saw("pr merge")


# ── #71 Phase B: bounded auto-feedback loop ──────────────────────────────────


def test_fix_loop_fixes_then_merges():
    # review: changes_requested → (fix) → approved → merge.
    states = [
        pe.ReviewState(
            "changes_requested", findings=[{"severity": "high", "title": "x"}]
        ),
        pe.ReviewState("approved"),
    ]
    fixes = []

    def review_fn():
        return states.pop(0) if states else pe.ReviewState("approved")

    def fix_fn(findings):
        fixes.append(findings)
        return True

    r = FakeRunner({"pr merge": CmdResult(0, "merged", "")})
    res = asyncio.run(
        pe.watch_and_finish(
            owner="o",
            repo="r",
            pr=5,
            auto_merge=True,
            review_fn=review_fn,
            fix_fn=fix_fn,
            runner=r,
            poll_interval=0,
            max_minutes=5,
        )
    )
    assert res["merged"] is True
    assert len(fixes) == 1 and fixes[0][0]["title"] == "x"  # findings passed to fixer


def test_fix_loop_bounded_then_human_stop():
    # always changes_requested → exhausts cycles → needs_human_after_fixes.
    def review_fn():
        return pe.ReviewState("changes_requested", findings=[{"severity": "high"}])

    cycles = {"n": 0}

    def fix_fn(findings):
        cycles["n"] += 1
        return True

    r = FakeRunner({})
    res = asyncio.run(
        pe.watch_and_finish(
            owner="o",
            repo="r",
            pr=5,
            auto_merge=True,
            review_fn=review_fn,
            fix_fn=fix_fn,
            max_fix_cycles=2,
            runner=r,
            poll_interval=0,
            max_minutes=5,
        )
    )
    assert res["merged"] is False and res["reason"] == "needs_human_after_fixes"
    assert cycles["n"] == 2 and res["fix_cycles"] == 2
    assert not r.saw("pr merge")


def test_fix_loop_fix_failure_stops():
    def review_fn():
        return pe.ReviewState("changes_requested", findings=[{"severity": "high"}])

    res = asyncio.run(
        pe.watch_and_finish(
            owner="o",
            repo="r",
            pr=5,
            auto_merge=True,
            review_fn=review_fn,
            fix_fn=lambda f: False,
            runner=FakeRunner({}),
            poll_interval=0,
            max_minutes=5,
        )
    )
    assert res["merged"] is False and res["reason"] == "fix_failed"


def test_no_fix_fn_changes_requested_human_stops():
    # Without a fix_fn, changes_requested is an immediate human-stop (Phase A behavior).
    res = asyncio.run(
        pe.watch_and_finish(
            owner="o",
            repo="r",
            pr=5,
            auto_merge=True,
            review_fn=lambda: pe.ReviewState("changes_requested"),
            runner=FakeRunner({}),
            poll_interval=0,
            max_minutes=1,
        )
    )
    assert res["reason"] == "changes_requested" and res["fix_cycles"] == 0


# ── merge conflict handling (update-branch retry) ────────────────────────────


def test_merge_clean_succeeds_first_try():
    r = FakeRunner({"pr merge": CmdResult(0, "merged", "")})
    assert pe.merge_pr("o", "r", 5, runner=r) is True
    assert not r.saw("update-branch")


class _SeqRunner:
    """gh pr merge fails (behind) the 1st time, succeeds after update-branch."""

    def __init__(self, update_ok: bool):
        self.update_ok = update_ok
        self.calls: list[str] = []
        self._merges = 0

    def __call__(self, argv, cwd=None):
        j = " ".join(argv)
        self.calls.append(j)
        if "pr view" in j:
            state = "BEHIND" if self.update_ok else "DIRTY"
            return CmdResult(0, f'{{"mergeStateStatus": "{state}"}}', "")
        if "update-branch" in j:
            return CmdResult(
                0 if self.update_ok else 1, "", "" if self.update_ok else "conflicts"
            )
        if "pr merge" in j:
            self._merges += 1
            if self._merges == 1:
                return CmdResult(
                    1, "", "not mergeable: the merge commit cannot be cleanly created"
                )
            return CmdResult(0, "merged", "")  # after update-branch
        return CmdResult(0, "", "")

    def saw(self, n):
        return any(n in c for c in self.calls)


def test_merge_pr_body_on_every_gh_merge_call():
    r = FakeRunner(
        {
            "pr merge": CmdResult(1, "", "head is behind"),
            "pr view": CmdResult(0, '{"mergeStateStatus": "BEHIND"}', ""),
        }
    )
    pe.merge_pr("o", "r", 5, body="Agent-Identity: x", runner=r)
    merges = [c for c in r.calls if c[1:3] == ["pr", "merge"]]
    assert len(merges) == 2
    assert all(c[-2:] == ["--body", "Agent-Identity: x"] for c in merges)


def test_merge_pr_argv_unchanged_without_body():
    r = FakeRunner({})
    pe.merge_pr("o", "r", 5, match_head="abc", runner=r)
    assert r.calls == [
        [
            "gh",
            "pr",
            "merge",
            "5",
            "--squash",
            "--repo",
            "o/r",
            "--match-head-commit",
            "abc",
        ]
    ]


def test_watch_and_finish_forwards_merge_body(monkeypatch):
    seen: dict[str, object] = {}
    monkeypatch.setattr(pe, "merge_pr", lambda *_a, **k: seen.update(k) or True)
    r = FakeRunner({"reviews": _reviews(("APPROVED", COPILOT))})
    asyncio.run(
        pe.watch_and_finish(
            owner="o",
            repo="r",
            pr=5,
            auto_merge=True,
            runner=r,
            poll_interval=0,
            max_minutes=1,
            merge_body="Agent-Identity: x",
        )
    )
    assert seen["body"] == "Agent-Identity: x"


def test_merge_behind_updates_branch_then_merges():
    r = _SeqRunner(update_ok=True)
    assert pe.merge_pr("o", "r", 20, runner=r) is True
    assert r.saw("update-branch")


def test_true_conflict_human_stops_no_force():
    r = _SeqRunner(update_ok=False)  # update-branch fails → true conflict
    assert pe.merge_pr("o", "r", 20, runner=r) is False
    assert r.saw("update-branch")  # tried, but did not force-merge


def test_gather_pr_context_base_branch_head_uses_build_branch(tmp_path):
    """#948: on the kubejob path the control-plane worktree HEAD is the base
    branch (main) because the build ran in the Job. Trusting it makes create_pr
    open a main->main PR (rejected). A base-branch HEAD must resolve to the
    canonical build branch aifactory/<spec_id> the Job pushed."""
    spec_id = "040-feature-x"
    wt = tmp_path / ".aifactory" / "worktrees" / "tasks" / spec_id
    wt.mkdir(parents=True)
    spec_dir = tmp_path / ".aifactory" / "specs" / spec_id
    spec_dir.mkdir(parents=True)
    (spec_dir / "requirements.json").write_text(
        json.dumps({"github_repo": "olafkfreund/demo"})
    )
    r = FakeRunner({"rev-parse": CmdResult(0, "main", "")})
    ctx = pe.gather_pr_context(tmp_path, spec_dir, spec_id, runner=r, trusted=None)
    assert ctx is not None
    assert ctx["branch"] == "aifactory/040-feature-x"  # NOT "main"


def test_human_approval_head_null_pr_author_fails_closed() -> None:
    r = _approval_runner(_rv("APPROVED"))
    r.routes[".head.sha"] = CmdResult(
        0, json.dumps({"head": "abc", "author": None}), ""
    )
    assert pe.human_approval_head("o", "r", 5, runner=r) is None


def test_human_approval_head_runner_error_fails_closed() -> None:
    def boom(_argv: list[str], _cwd: object) -> CmdResult:
        raise subprocess.TimeoutExpired("gh", 30)

    assert pe.human_approval_head("o", "r", 5, runner=boom) is None


# ── #1695: merge-time gate and host-CI read ──────────────────────────────────


def _gate_watch(r: FakeRunner, gate: Any, **kw: Any) -> dict[str, Any]:
    return asyncio.run(
        pe.watch_and_finish(
            owner="o",
            repo="r",
            pr=11,
            auto_merge=True,
            review_fn=kw.pop("review_fn", lambda: pe.ReviewState("approved")),
            merge_gate=gate,
            runner=r,
            poll_interval=0,
            max_minutes=1,
            **kw,
        )
    )


def test_1695_red_gate_never_merges() -> None:
    r = FakeRunner({".head.sha": CmdResult(0, "abc", "")})
    res = _gate_watch(r, lambda _h: False)
    assert not r.saw("pr merge")
    assert res["reason"] == "merge_gate_timeout"


def test_1695_green_gate_merges_bound_to_the_head() -> None:
    r = FakeRunner(
        {".head.sha": CmdResult(0, "abc", ""), "pr merge": CmdResult(0, "merged", "")}
    )
    res = _gate_watch(r, lambda h: h == "abc")
    assert res["merged"] is True
    assert r.saw("--match-head-commit abc")
    assert not r.saw("update-branch")


def test_1695_endgame_pushed_head_holds_for_a_human() -> None:
    states = [
        pe.ReviewState("changes_requested", findings=[{}]),
        pe.ReviewState("approved"),
    ]
    r = FakeRunner({".head.sha": CmdResult(0, "abc", "")})
    res = _gate_watch(
        r,
        lambda _h: True,
        review_fn=lambda: states.pop(0) if states else pe.ReviewState("approved"),
        fix_fn=lambda _f: True,
    )
    assert res["reason"] == "merge_gate_unverified_head"
    assert not r.saw("pr merge")


def _ci_runner(runs: list[str], status: str, rc: int = 0) -> FakeRunner:
    return FakeRunner(
        {
            "check-runs": CmdResult(rc, "\n".join(runs), ""),
            "/status": CmdResult(rc, status, ""),
        }
    )


_OK = '{"status":"completed","conclusion":"success"}'


@pytest.mark.parametrize(
    ("runs", "status", "rc", "want"),
    [
        ([_OK], '{"state":"success","total_count":1}', 0, True),
        (
            [_OK, '{"status":"completed","conclusion":"failure"}'],
            '{"state":"success","total_count":1}',
            0,
            False,
        ),
        (
            [_OK, '{"status":"in_progress","conclusion":null}'],
            '{"state":"success","total_count":1}',
            0,
            None,
        ),
        ([], '{"state":"pending","total_count":0}', 0, None),
        ([_OK], '{"state":"pending","total_count":2}', 0, None),
        ([_OK], '{"state":"success","total_count":1}', 1, None),
    ],
)
def test_1695_host_ci_green(
    runs: list[str], status: str, rc: int, want: bool | None
) -> None:
    assert (
        pe.host_ci_green("o", "r", "abc", runner=_ci_runner(runs, status, rc)) is want
    )


def test_1695_host_ci_green_timeout_is_none() -> None:
    def boom(_argv: list[str], _cwd: str | None = None) -> CmdResult:
        raise subprocess.TimeoutExpired(["gh"], 120)

    assert pe.host_ci_green("o", "r", "abc", runner=boom) is None


def _suite_runner(suites: list[str]) -> FakeRunner:
    return FakeRunner(
        {
            "check-runs": CmdResult(0, _OK, ""),
            "/status": CmdResult(0, '{"state":"success","total_count":1}', ""),
            "check-suites": CmdResult(0, "\n".join(suites), ""),
        }
    )


@pytest.mark.parametrize(
    ("suites", "want"),
    [
        (['{"status":"completed","n":1}'], True),
        (['{"status":"completed","n":1}', '{"status":"queued","n":2}'], None),
        (['{"status":"in_progress","n":1}'], None),
        (['{"status":"queued","n":0}'], True),  # an empty suite has nothing to wait for
    ],
)
def test_1695_host_ci_green_waits_for_unfinished_suites(
    suites: list[str], want: bool | None
) -> None:
    assert pe.host_ci_green("o", "r", "abc", runner=_suite_runner(suites)) is want


def _req_runner(
    *,
    protection: str = '{"required_status_checks":{"contexts":[]}}',
    prot_rc: int = 0,
    rules: str = "",
    runs: tuple[str, ...] = (),
    statuses: tuple[str, ...] = (),
) -> FakeRunner:
    return FakeRunner(
        {
            "rules/branches": CmdResult(0, rules, ""),
            "branches/": CmdResult(prot_rc, protection, ""),
            "check-runs": CmdResult(0, "\n".join(runs), ""),
            "/status": CmdResult(0, "\n".join(statuses), ""),
        }
    )


_RUN_OK = '{"name":"ci/run","status":"completed","conclusion":"success"}'
_RUN_RED = '{"name":"ci/run","status":"completed","conclusion":"failure"}'
_RUN_PEND = '{"name":"ci/run","status":"in_progress","conclusion":null}'
_ST_OK = '{"context":"ci/st","state":"success"}'


@pytest.mark.parametrize(
    ("kw", "want"),
    [
        ({}, True),
        (
            {
                "protection": '{"required_status_checks":{"contexts":["ci/run"]}}',
                "rules": "ci/st",
                "runs": (_RUN_OK,),
                "statuses": (_ST_OK,),
            },
            True,
        ),
        (
            {
                "protection": '{"required_status_checks":{"contexts":["ci/run"]}}',
                "runs": (_RUN_RED,),
            },
            False,
        ),
        (
            {
                "protection": '{"required_status_checks":{"contexts":["ci/run","ci/missing"]}}',
                "runs": (_RUN_OK,),
            },
            None,
        ),
        (
            {
                "protection": '{"required_status_checks":{"contexts":["ci/run"]}}',
                "runs": (_RUN_PEND,),
            },
            None,
        ),
        ({"prot_rc": 1}, None),
        ({"protection": "null"}, None),
        (
            {
                "protection": '{"required_status_checks":null}',
                "rules": "ci/rule",
                "runs": (_RUN_OK,),
            },
            None,
        ),
    ],
)
def test_1766_required_checks_green(kw: dict[str, Any], want: bool | None) -> None:
    assert (
        pe.required_checks_green("o", "r", "main", "abc", runner=_req_runner(**kw))
        is want
    )


@pytest.mark.parametrize("boom", [False, True])
def test_merge_is_recorded_for_revert_and_retest_still_runs(
    monkeypatch, tmp_path, boom
):
    # #2054: the pipeline remembers what it merged; a failure must not skip re-test.
    seen = {}

    def _record(*args):
        seen["args"] = args
        if boom:
            raise RuntimeError("disk")

    monkeypatch.setattr("server.services.revert_pr.record_pipeline_merge", _record)
    r = FakeRunner(
        {
            "git push": CmdResult(0, "", ""),
            "pr create": CmdResult(0, "https://github.com/o/r/pull/11", ""),
            "requested_reviewers": CmdResult(
                0, '{"requested_reviewers": [{"login": "Copilot"}]}', ""
            ),
            "reviews": _reviews(("APPROVED", COPILOT)),
            "pr merge": CmdResult(0, "merged", ""),
        }
    )
    retested: dict[str, bool] = {}
    res = asyncio.run(
        pe.run_pr_endgame(
            spec_dir=tmp_path,
            spec_id="010-x",
            worktree=tmp_path,
            branch="auto-claude/010-x",
            base="main",
            repo="o/r",
            auto_merge=True,
            reviewer="copilot",
            re_test=lambda: retested.update(called=True),
            project_id="p1",
            runner=r,
            background=False,
            trusted=None,
        )
    )
    assert res["merged"] is True and retested == {"called": True}
    assert seen["args"][:6] == ("p1", "010-x", "o", "r", 11, "auto-claude/010-x")


def test_pr_body_names_agent_and_originator(tmp_path, monkeypatch):
    """Factory#1960: the agent that authored the PR and the human behind it."""
    monkeypatch.setenv("AIFACTORY_AGENT_COMMIT_TRAILERS", "1")
    (tmp_path / "requirements.json").write_text(
        json.dumps(
            {
                "title": "t",
                "description": "d",
                "agent_identity": "agent:aifactory/k1",
                "originator": "github:octocat",
            }
        )
    )
    _, body = pe._pr_title_body(tmp_path, "spec-1")
    assert "Authored by agent: agent:aifactory/k1\nOriginator: github:octocat" in body


def test_pr_body_attribution_off_by_default(tmp_path, monkeypatch):
    """#2062: without AIFACTORY_AGENT_COMMIT_TRAILERS the PR body carries no attribution."""
    monkeypatch.delenv("AIFACTORY_AGENT_COMMIT_TRAILERS", raising=False)
    (tmp_path / "requirements.json").write_text(
        json.dumps({"title": "t", "description": "d", "originator": "github:octocat"})
    )
    _, body = pe._pr_title_body(tmp_path, "spec-1")
    assert "Originator" not in body and "Authored by agent" not in body


def test_pr_body_attribution_skips_absent_and_multiline(tmp_path, monkeypatch):
    monkeypatch.setenv("AIFACTORY_AGENT_COMMIT_TRAILERS", "1")
    (tmp_path / "requirements.json").write_text(
        json.dumps({"title": "t", "description": "d", "originator": "a\nFixes #1"})
    )
    _, body = pe._pr_title_body(tmp_path, "spec-1")
    assert "Originator" not in body
    assert "Authored by agent" not in body
