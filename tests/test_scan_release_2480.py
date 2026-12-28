"""#2480: what an approval records about the content-scan warning, and the CLI."""

import json
import sys
from pathlib import Path

import pytest
from cli.qa_commands import handle_review_status_command
from review import ReviewState, reviewer
from review import main as review_cli
from review.reviewer import ReviewChoice
from security.content_scan import ScanResult

FLAGGED = ScanResult(
    verdict="flagged",
    mode="on",
    matched=[{"pattern": "ignore_previous", "file": "spec.md"}],
    content="abc",
)


def _spec(tmp_path: Path, result: ScanResult | None = FLAGGED) -> Path:
    (tmp_path / "spec.md").write_text("# x\n")
    if result is not None:
        (tmp_path / "injection_scan.json").write_text(result.to_json())
    return tmp_path


def _releases(spec_dir: Path) -> bool:
    return ReviewState.load(spec_dir).releases_scan(FLAGGED.digest)


def _old_record(spec_dir: Path) -> None:
    """A review_state.json as written before this change: no named warning."""
    state = ReviewState()
    state.approve(spec_dir, approved_by="auto", auto_save=False)
    data = state.to_dict()
    del data["scan_seen"]
    (spec_dir / "review_state.json").write_text(json.dumps(data))


@pytest.mark.parametrize("approver", ["auto", "web_user", "user"])
def test_an_approval_that_names_nothing_releases_nothing(
    tmp_path: Path, approver: str
) -> None:
    spec_dir = _spec(tmp_path)
    ReviewState.load(spec_dir).approve(spec_dir, approved_by=approver)

    assert not _releases(spec_dir)


def test_a_record_from_before_is_read_as_today(tmp_path: Path) -> None:
    spec_dir = _spec(tmp_path)
    _old_record(spec_dir)

    assert _releases(spec_dir)


def test_renewing_a_stored_approval_keeps_its_release(tmp_path: Path) -> None:
    spec_dir = _spec(tmp_path)
    _old_record(spec_dir)

    ReviewState.load(spec_dir).approve(spec_dir, approved_by="auto")

    assert _releases(spec_dir)


def test_a_stale_stored_approval_keeps_no_release(tmp_path: Path) -> None:
    spec_dir = _spec(tmp_path)
    _old_record(spec_dir)
    (spec_dir / "spec.md").write_text("# changed\n")

    ReviewState.load(spec_dir).approve(spec_dir, approved_by="auto")

    assert not _releases(spec_dir)


def _run_cli(monkeypatch: pytest.MonkeyPatch, spec_dir: Path) -> None:
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setattr(
        reviewer, "select_menu", lambda **_k: ReviewChoice.APPROVE.value
    )
    reviewer.run_review_checkpoint(spec_dir)


@pytest.mark.parametrize("approved_before", [False, True])
def test_the_cli_shows_the_warning_and_releases_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    approved_before: bool,
) -> None:
    spec_dir = _spec(tmp_path)
    if approved_before:
        ReviewState.load(spec_dir).approve(spec_dir, approved_by="auto")

    _run_cli(monkeypatch, spec_dir)

    out = capsys.readouterr().out
    assert "ignore_previous" in out
    assert "content scan" in out.lower()
    assert _releases(spec_dir)


def test_the_cli_auto_approve_releases_nothing(tmp_path: Path) -> None:
    spec_dir = _spec(tmp_path)

    reviewer.run_review_checkpoint(spec_dir, auto_approve=True)

    assert not _releases(spec_dir)


@pytest.mark.parametrize(("named", "code"), [(False, 1), (True, 0)])
def test_the_cli_status_says_held(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    named: bool,
    code: int,
) -> None:
    spec_dir = _spec(tmp_path)
    ReviewState.load(spec_dir).approve(
        spec_dir, scan_seen=FLAGGED.digest if named else None
    )
    monkeypatch.setattr(
        sys, "argv", ["review", "--spec-dir", str(spec_dir), "--status"]
    )

    with pytest.raises(SystemExit) as stopped:
        review_cli.main()

    assert stopped.value.code == code
    assert ("content scan" in capsys.readouterr().out.lower()) is not named


@pytest.mark.parametrize("ended_by", ["reject", "invalidate"])
def test_an_ended_approval_leaves_no_release(tmp_path: Path, ended_by: str) -> None:
    spec_dir = _spec(tmp_path)
    state = ReviewState.load(spec_dir)
    state.approve(spec_dir, approved_by="user", scan_seen=FLAGGED.digest)
    assert _releases(spec_dir)

    getattr(state, ended_by)(spec_dir)
    ReviewState.load(spec_dir).approve(spec_dir, approved_by="auto")

    assert not _releases(spec_dir)


def test_the_cli_releases_only_the_warning_it_showed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    spec_dir = _spec(tmp_path)
    later = ScanResult(verdict="flagged", mode="on", matched=[], content="new")

    def approve_after_a_new_scan(**_k: object) -> str:
        (spec_dir / "injection_scan.json").write_text(later.to_json())
        return ReviewChoice.APPROVE.value

    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setattr(reviewer, "select_menu", approve_after_a_new_scan)
    reviewer.run_review_checkpoint(spec_dir)

    assert not ReviewState.load(spec_dir).releases_scan(later.digest)
    assert "Ready to start build" not in capsys.readouterr().out


@pytest.mark.parametrize("named", [False, True])
def test_the_review_status_of_run_says_held(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], named: bool
) -> None:
    spec_dir = _spec(tmp_path)
    ReviewState.load(spec_dir).approve(
        spec_dir, scan_seen=FLAGGED.digest if named else None
    )

    handle_review_status_command(spec_dir)

    assert ("Ready to build" in capsys.readouterr().out) is named
