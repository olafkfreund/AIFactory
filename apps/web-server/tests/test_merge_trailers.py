"""Agent trailers reach the default branch via the PR squash body (Factory#1960)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

_WEB_SERVER = Path(__file__).resolve().parents[1]
for _p in (str(_WEB_SERVER), str(_WEB_SERVER.parent / "backend")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from server.services import approval  # noqa: E402

BLOCK = "Agent-Identity: coder-1\nAutonomy-Tier: medium\nOriginator: alice"


@pytest.fixture
def argv(monkeypatch, tmp_path):
    (tmp_path / "requirements.json").write_text(
        json.dumps(
            {
                "agent_identity": "coder-1",
                "originator": "alice",
                "intake": {"autonomy_tier": "medium"},
            }
        )
    )
    seen: list[list[str]] = []
    monkeypatch.setattr(approval, "_open_pr", lambda *_: (7, "OPEN", None))

    def fake_gh(argv: list[str], **_: object) -> dict[str, bool]:
        seen.append(argv)
        return {"success": True}

    monkeypatch.setattr(approval, "run_gh_command", fake_gh)
    return seen


def test_squash_body_carries_trailers_when_on(argv, tmp_path, monkeypatch):
    monkeypatch.setenv("AIFACTORY_AGENT_COMMIT_TRAILERS", "1")
    assert approval.merge_pull_request(tmp_path, "b", spec_dir=tmp_path)[0]
    assert argv[0][-2:] == ["--body", BLOCK]


def test_argv_unchanged_when_off(argv, tmp_path, monkeypatch):
    monkeypatch.delenv("AIFACTORY_AGENT_COMMIT_TRAILERS", raising=False)
    assert approval.merge_pull_request(tmp_path, "b", spec_dir=tmp_path)[0]
    assert argv == [["pr", "merge", "7", "--squash"]]


_B = "b" * 40
_SHAS = {"verified_sha": "a" * 40, "head_sha": _B}


@pytest.fixture
def with_head(argv, monkeypatch):
    monkeypatch.setattr(approval, "_open_pr", lambda *_: (7, "OPEN", _B))
    return argv


def test_2171_a_covered_head_merges_bound_to_that_head(
    with_head, tmp_path, monkeypatch
):
    monkeypatch.setenv("AIFACTORY_AGENT_COMMIT_TRAILERS", "1")
    monkeypatch.setattr(approval, "_stale_head", lambda *_: None)
    assert approval.merge_pull_request(tmp_path, "b", spec_dir=tmp_path)[0]
    assert with_head == [
        ["pr", "merge", "7", "--squash", "--match-head-commit", _B, "--body", BLOCK]
    ]


def test_2171_a_stale_head_is_refused_and_reported(with_head, tmp_path, monkeypatch):
    monkeypatch.setattr(
        approval, "_stale_head", lambda *_: {**_SHAS, "compared": "different"}
    )
    stale: dict[str, str] = {}
    ok, detail = approval.merge_pull_request(
        tmp_path, "b", spec_dir=tmp_path, stale=stale
    )
    assert (ok, "#7" in detail, with_head, stale) == (False, True, [], _SHAS)


def test_2171_an_unknown_comparison_is_refused_without_a_stale_report(
    with_head, tmp_path, monkeypatch
):
    monkeypatch.setattr(
        approval, "_stale_head", lambda *_: {**_SHAS, "compared": "unknown"}
    )
    stale: dict[str, str] = {}
    ok, detail = approval.merge_pull_request(
        tmp_path, "b", spec_dir=tmp_path, stale=stale
    )
    assert (ok, "could not confirm" in detail, with_head, stale) == (
        False,
        True,
        [],
        {},
    )


def test_2171_stale_head_passes_the_repo_and_never_raises(tmp_path, monkeypatch):
    from server.services import pr_endgame, tf_writeback  # noqa: PLC0415

    seen: list[tuple[object, ...]] = []

    def fake(*a: object, **k: object) -> dict[str, str]:
        seen.append((*a, k["cwd"]))
        return {"compared": "different"}

    monkeypatch.setattr(pr_endgame, "stale_verification", fake)
    monkeypatch.setattr(tf_writeback, "_github_repo", lambda _p: ("o", "r"))
    spec = tmp_path / "001-x"
    assert approval._stale_head(tmp_path, spec, _B) == {"compared": "different"}
    assert seen == [(spec, "001-x", _B, "o", "r", str(tmp_path))]
    monkeypatch.setattr(tf_writeback, "_github_repo", lambda _p: None)
    approval._stale_head(tmp_path, spec, _B)
    assert seen[-1][3:5] == ("", "")

    def timeout(_p: object) -> None:
        raise TimeoutError

    monkeypatch.setattr(tf_writeback, "_github_repo", timeout)
    approval._stale_head(tmp_path, spec, _B)
    assert seen[-1][3:5] == ("", "")

    def boom(*_a: object, **_k: object) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(pr_endgame, "stale_verification", boom)
    assert approval._stale_head(tmp_path, spec, _B) is None


@pytest.mark.parametrize(
    "meta",
    [{}, {"delegateToCopilot": True}],
    ids=["no-tfactory", "delegated-never-verified"],
)
def test_2171_a_never_verified_task_merges_as_before(
    with_head, meta, tmp_path, monkeypatch
):
    """Real staleness check: no TFactory result, so nothing to be stale against."""
    monkeypatch.delenv("AIFACTORY_AGENT_COMMIT_TRAILERS", raising=False)
    (tmp_path / "task_metadata.json").write_text(json.dumps(meta))
    assert approval.merge_pull_request(tmp_path, "b", spec_dir=tmp_path)[0]
    assert with_head == [["pr", "merge", "7", "--squash", "--match-head-commit", _B]]


def test_2171_a_verified_task_without_a_pr_head_is_not_merged(
    argv, tmp_path, monkeypatch
):
    monkeypatch.setattr(
        "pfactory.tfactory_client.tfactory_verified_sha", lambda *_a, **_k: "a" * 40
    )
    ok, detail = approval.merge_pull_request(tmp_path, "b", spec_dir=tmp_path)
    assert (ok, "could not confirm" in detail, argv) == (False, True, [])
