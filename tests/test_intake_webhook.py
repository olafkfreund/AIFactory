"""Tests for the intake GitHub webhook (#2174, plan step 5)."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from starlette.requests import Request

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT / "apps" / "web-server"))
sys.path.insert(0, str(_ROOT / "apps" / "backend"))

from server.config import get_settings  # noqa: E402
from server.routes import intake_webhook as iw  # noqa: E402
from server.services import intake_poller as ip  # noqa: E402

SECRET = "s3cret"
URL = "/api/intake/webhook/github"


def sign(body: bytes, secret: str = SECRET) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def push(**over) -> bytes:
    doc = {
        "ref": "refs/heads/main",
        "repository": {"default_branch": "main"},
        "commits": [{"added": [".factory.yml"], "modified": [], "removed": []}],
    } | over
    return json.dumps(doc).encode()


@pytest.fixture
def refreshed(monkeypatch):
    calls: list[tuple] = []
    monkeypatch.setattr(ip, "request_refresh", lambda *a, **k: calls.append((a, k)))
    monkeypatch.setenv("AIFACTORY_INTAKE_WEBHOOK_SECRET", SECRET)
    return calls


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(iw.router, prefix="/api/intake")
    return TestClient(app)


def post(client, body=b"{}", event="installation", sig=None, **headers):
    h = {
        "X-GitHub-Event": event,
        "X-Hub-Signature-256": sign(body) if sig is None else sig,
    }
    return client.post(URL, content=body, headers=h | headers)


def test_signed_installation_refreshes(client, refreshed):
    r = post(client)
    assert (r.status_code, r.json()) == (202, {"refresh": True})
    assert refreshed == [((), {})]  # nothing from the payload is passed on


@pytest.mark.parametrize(
    "sig",
    [
        sign(b"{}", "other"),
        "",
        sign(b"{}")[len("sha256=") :],
        sign(b"{}").upper().replace("SHA256=", "sha256="),
        sign(b"{}")[:-1],
    ],
)
def test_bad_signature_is_401(client, refreshed, sig):
    assert post(client, sig=sig).status_code == 401
    assert refreshed == []


def test_non_ascii_signature_is_401_not_500(client, refreshed):
    r = client.post(
        URL,
        content=b"{}",
        headers=[
            (b"x-github-event", b"installation"),
            (b"x-hub-signature-256", "sha256=é".encode("latin-1")),
        ],
    )
    assert r.status_code == 401 and refreshed == []


def test_missing_signature_header_is_401(client, refreshed):
    r = client.post(URL, content=b"{}", headers={"X-GitHub-Event": "installation"})
    assert r.status_code == 401


@pytest.mark.parametrize("secret", [None, "   "])
def test_unset_secret_is_404(client, monkeypatch, secret):
    monkeypatch.delenv("AIFACTORY_INTAKE_WEBHOOK_SECRET", raising=False)
    if secret:
        monkeypatch.setenv("AIFACTORY_INTAKE_WEBHOOK_SECRET", secret)
    assert post(client).status_code == 404


@pytest.mark.parametrize(
    ("body", "want"),
    [
        (push(), True),
        (push(ref="refs/heads/feature"), False),
        (push(commits=[{"added": ["a"], "modified": [], "removed": []}]), False),
        (b"not json", False),
        (push(repository="x"), False),
        (push(repository=None), False),
        (push(commits="x"), False),
        (push(commits=[1]), False),
        (push(commits=[{"added": 1}]), False),
        (b"[]", False),
    ],
)
def test_push_events(client, refreshed, body, want):
    r = post(client, body, event="push")
    assert (r.status_code, r.json()) == (202, {"refresh": want})
    assert len(refreshed) == int(want)


def test_ping_does_not_refresh(client, refreshed):
    assert post(client, event="ping").json() == {"refresh": False}
    assert refreshed == []


def test_content_length_over_cap_is_413(client, refreshed, monkeypatch):
    monkeypatch.setattr(iw, "_MAX_BODY", 4)
    assert post(client, b"12345").status_code == 413


@pytest.mark.asyncio
async def test_stream_stops_at_the_cap(refreshed, monkeypatch):
    monkeypatch.setattr(iw, "_MAX_BODY", 16)
    n = {"calls": 0}

    async def receive():
        n["calls"] += 1
        return {"type": "http.request", "body": b"x" * 8, "more_body": True}

    scope = {"type": "http", "method": "POST", "path": URL, "headers": []}
    with pytest.raises(HTTPException) as exc:
        await iw.github_webhook(Request(scope, receive))
    assert exc.value.status_code == 413 and n["calls"] <= 3


@pytest.fixture
def real_client(monkeypatch):
    monkeypatch.setattr(get_settings(), "DISABLE_AUTH", False)
    monkeypatch.setattr(logging.root, "level", logging.root.level)
    from server.main import create_app  # noqa: PLC0415

    return TestClient(create_app())  # no `with`: no lifespan, no poller


def test_real_app_lets_the_signed_webhook_through(real_client, refreshed):
    assert post(real_client).status_code == 202
    assert post(real_client, sig="sha256=" + "0" * 64).status_code == 401


def test_real_app_unset_secret_is_404(real_client, monkeypatch):
    monkeypatch.delenv("AIFACTORY_INTAKE_WEBHOOK_SECRET", raising=False)
    assert post(real_client).status_code == 404


def test_real_app_exemption_is_only_the_webhook(real_client, refreshed):
    for path in ("/api/intake/other", "/api/intake/webhook/other"):
        assert real_client.post(path).status_code == 401
