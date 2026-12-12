"""A fix report that TFactory refuses is logged and recorded (#2341).

``send_fix_completed`` used to return ``http_error`` and drop the body. A
refusal (a 4xx that will be refused again) now leaves ``handback_refused.json``
for the task view; the body is cleaned of secrets before it is logged or stored.
"""

# ruff: noqa: S603, S607

from __future__ import annotations

import json
import logging
import subprocess
from pathlib import Path
from typing import Any

import pytest
from factory_common.secrets import PLACEHOLDER
from pfactory import tfactory_client
from pfactory.tfactory_client import send_fix_completed
from qa.correction import apply_correction

OPAQUE = "hb-opaque-0123456789abcdef"  # no recognised secret shape
_GHP = "ghp_" + "a1B2" * 9  # GitHub-token shape: ghp_ plus 36 alphanumerics
HEAD_A = "a" * 40
HEAD_B = "b" * 40
REFUSED = "handback_refused.json"
LOGGER = "pfactory.tfactory_client"


@pytest.fixture
def spec(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A spec directory ``send_fix_completed`` accepts with an explicit head."""
    monkeypatch.setenv("TFACTORY_BASE_URL", "https://tfactory.internal")
    monkeypatch.setenv("TFACTORY_HANDBACK_SECRET", OPAQUE)
    monkeypatch.delenv("APP_INBOUND_HANDBACK_SECRET", raising=False)
    spec_dir = tmp_path / "proj" / ".aifactory" / "specs" / "001-x"
    spec_dir.mkdir(parents=True)
    (spec_dir / "handback_received.json").write_text(
        json.dumps({"tfactory_task_id": "tf-1", "pre_fix_sha": "0" * 40})
    )
    (spec_dir / "task_metadata.json").write_text(json.dumps({"project_id": "p1"}))
    return spec_dir


def _poster(status: int, body: str = "") -> Any:
    async def post(_url: str, _payload: dict, _headers: dict) -> dict:
        return {"ok": 200 <= status < 300, "status": status, "body": body}

    return post


def _detail(reason: str, status: int = 409) -> Any:
    body = json.dumps({"detail": {"action": "checkout_failed", "reason": reason}})
    return _poster(status, body)


async def _send(spec_dir: Path, poster: Any, head: str = HEAD_A) -> dict[str, Any]:
    return await send_fix_completed(
        spec_dir, spec_dir.name, poster=poster, head_sha=head
    )


def _marker(spec_dir: Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((spec_dir / REFUSED).read_text())
    return data


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == LOGGER]


# ── O1: logged once, cleaned ─────────────────────────────────────────────────


async def test_refusal_is_logged_once_with_status_and_cleaned_body(
    spec: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING, logger=LOGGER)

    await _send(spec, _detail(f"no base clone for project 'demo'\n{_GHP}"))

    (message,) = _warnings(caplog)
    assert "409" in message and "no base clone" in message
    assert PLACEHOLDER in message
    assert _GHP not in message and "\n" not in message


async def test_control_characters_in_a_plain_body_are_escaped(
    spec: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING, logger=LOGGER)

    await _send(spec, _poster(409, "bad\nthing\x1b[31m"))

    (message,) = _warnings(caplog)
    assert "bad\\nthing\\x1b" in message
    assert "\n" not in message and "\x1b" not in message
    reason = _marker(spec)["reason"]
    assert "bad\\nthing\\x1b" in reason
    assert "\n" not in reason and "\x1b" not in reason


@pytest.mark.parametrize("source", ["handback_secret", "inbound_secret", "config"])
async def test_an_echoed_handback_token_is_never_logged_or_stored(
    spec: Path,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    source: str,
) -> None:
    caplog.set_level(logging.WARNING, logger=LOGGER)
    if source != "handback_secret":
        monkeypatch.delenv("TFACTORY_HANDBACK_SECRET")
    if source == "inbound_secret":
        monkeypatch.setenv("APP_INBOUND_HANDBACK_SECRET", OPAQUE)
    if source == "config":
        monkeypatch.setattr(
            tfactory_client,
            "tfactory_config",
            lambda: {"base_url": "https://tfactory.internal", "token": OPAQUE},
        )

    result = await _send(spec, _poster(401, f"bad token {OPAQUE}; got {OPAQUE}"))

    assert result["refused"] is True
    (message,) = _warnings(caplog)
    assert OPAQUE not in message
    assert OPAQUE not in (spec / REFUSED).read_text()
    assert PLACEHOLDER in _marker(spec)["reason"]


async def test_a_json_escaped_token_is_replaced_too(
    spec: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    caplog.set_level(logging.WARNING, logger=LOGGER)
    token = 'hb"opaque\\0123'
    monkeypatch.setenv("TFACTORY_HANDBACK_SECRET", token)
    escaped = json.dumps(token)[1:-1]
    assert escaped != token

    # Not a parseable object, so the raw JSON text is what gets cleaned.
    await _send(spec, _poster(401, f'["bad token {escaped}"]'))

    (message,) = _warnings(caplog)
    assert escaped not in message and escaped not in (spec / REFUSED).read_text()


async def test_a_secret_across_the_cut_is_redacted_before_the_cut(
    spec: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING, logger=LOGGER)

    await _send(spec, _poster(409, "x" * 1990 + " " + _GHP + " " + "y" * 500))

    (message,) = _warnings(caplog)
    assert _GHP[:8] not in message
    assert len(message) < 2400


# ── O2: recorded ─────────────────────────────────────────────────────────────


async def test_refusal_is_recorded_for_the_task(spec: Path) -> None:
    result = await _send(spec, _detail(f"no base clone for project 'demo'\n{_GHP}"))

    assert result == {
        "sent": False,
        "reason": "http_error",
        "status": 409,
        "refused": True,
    }
    marker = _marker(spec)
    assert marker["head_sha"] == HEAD_A
    assert marker["status"] == 409
    assert marker["reason"].startswith("no base clone")
    assert _GHP not in marker["reason"]
    assert marker["at"].endswith("+00:00")


async def test_string_detail_and_long_plain_body(spec: Path) -> None:
    await _send(spec, _poster(422, json.dumps({"detail": "bad payload"})))
    assert _marker(spec)["reason"] == "bad payload"

    await _send(spec, _poster(409, "z" * 3000), head=HEAD_B)
    assert _marker(spec)["reason"] == "z" * 500


@pytest.mark.parametrize("status", [401, 403, 404, 422])
async def test_permanent_4xx_is_a_refusal(spec: Path, status: int) -> None:
    result = await _send(spec, _poster(status, "no"))

    assert result["refused"] is True
    assert _marker(spec)["status"] == status


# ── O3: retryable failures are not recorded ──────────────────────────────────


@pytest.mark.parametrize("status", [500, 503, 408, 425, 429, None])
async def test_retryable_failure_is_not_recorded(
    spec: Path, status: int | None
) -> None:
    async def raising(_url: str, _payload: dict, _headers: dict) -> dict:
        raise ConnectionError("down")

    result = await _send(spec, raising if status is None else _poster(status, "x"))

    assert result["sent"] is False
    assert result["reason"] == ("error" if status is None else "http_error")
    assert "refused" not in result
    assert not (spec / REFUSED).exists()


# ── O4: cleared ──────────────────────────────────────────────────────────────


async def test_accepted_report_for_the_same_commit_clears_the_record(
    spec: Path,
) -> None:
    await _send(spec, _detail("no base clone"))
    assert (spec / REFUSED).exists()

    result = await _send(spec, _poster(200))

    assert result["sent"] is True
    assert not (spec / REFUSED).exists()


async def test_accepted_report_for_an_unrelated_commit_keeps_the_record(
    spec: Path,
) -> None:
    await _send(spec, _detail("no base clone"))

    result = await _send(spec, _poster(200), head=HEAD_B)  # no repository

    assert result["sent"] is True
    assert _marker(spec)["head_sha"] == HEAD_A


def _two_commit_repo(proj: Path) -> tuple[str, str]:
    subprocess.run(["git", "init", "-q", str(proj)], check=True)
    shas = []
    for message in ("old", "head"):
        subprocess.run(
            ["git", "-C", str(proj), "-c", "user.name=t"]
            + ["-c", "user.email=t@example.com", "commit", "-q"]
            + ["--allow-empty", "-m", message],
            check=True,
        )
        shas.append(
            subprocess.run(
                ["git", "-C", str(proj), "rev-parse", "HEAD"],
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()
        )
    return shas[0], shas[1]


async def test_accepted_report_for_a_newer_commit_clears_the_record(
    spec: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    old, head = _two_commit_repo(repo)
    monkeypatch.setattr(
        tfactory_client, "_locate_build_commit", lambda *_a, **_k: (repo, head)
    )
    await _send(spec, _detail("no base clone"), head=old)

    result = await _send(spec, _poster(200), head=head)

    assert result["sent"] is True
    assert not (spec / REFUSED).exists()


async def test_git_timeout_keeps_the_record(
    spec: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    old, head = _two_commit_repo(repo)
    monkeypatch.setattr(
        tfactory_client, "_locate_build_commit", lambda *_a, **_k: (repo, head)
    )
    await _send(spec, _detail("no base clone"), head=old)
    real_run = subprocess.run

    def run(argv: list[str], *args: Any, **kwargs: Any) -> Any:
        if "merge-base" in argv:
            raise subprocess.TimeoutExpired(argv, 10)
        return real_run(argv, *args, **kwargs)

    monkeypatch.setattr(tfactory_client.subprocess, "run", run)

    result = await _send(spec, _poster(200), head=head)

    assert result["sent"] is True
    assert _marker(spec)["head_sha"] == old


async def test_record_changed_since_the_check_is_kept(
    spec: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (spec / REFUSED).write_text(json.dumps({"head_sha": "c" * 40, "status": 409}))
    monkeypatch.setattr(
        tfactory_client, "_refusal_cleared_by", lambda *_a, **_k: HEAD_A
    )

    result = await _send(spec, _poster(200))

    assert result["sent"] is True
    assert _marker(spec)["head_sha"] == "c" * 40


async def test_new_handback_starts_clean(tmp_path: Path) -> None:
    spec_dir = tmp_path / "proj/.aifactory/specs/001"
    spec_dir.mkdir(parents=True)
    (spec_dir / REFUSED).write_text(json.dumps({"head_sha": HEAD_A, "status": 409}))

    async def fixer(_path: Path) -> dict:
        return {"status": "qa_fixing"}

    result = await apply_correction(
        spec_dir,
        "# QA Fix Request\n\nLogin returns 500. Fix the handler.",
        confirm=True,
        fixer_fn=fixer,
        manifest_hash="manifest",
        tfactory_task_id="tf-1",
    )

    assert result.get("success") is True
    assert not (spec_dir / REFUSED).exists()
