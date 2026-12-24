"""Tenant selection on requests from the stdio MCP client."""

from __future__ import annotations

import httpx
import pytest
from agents.tools_pkg import http_client


@pytest.mark.parametrize("tenant", ["tenant-a", "", None])
async def test_stdio_client_sends_configured_tenant(
    monkeypatch: pytest.MonkeyPatch, tenant: str | None
) -> None:
    monkeypatch.setenv("AIFACTORY_MCP_KEY", "acw_test")
    if tenant is None:
        monkeypatch.delenv("AIFACTORY_TENANT", raising=False)
    else:
        monkeypatch.setenv("AIFACTORY_TENANT", tenant)

    seen: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={})

    async with httpx.AsyncClient(
        base_url=http_client.DEFAULT_API_URL, transport=httpx.MockTransport(respond)
    ) as client:
        monkeypatch.setattr(http_client, "_state", http_client._ClientState())
        monkeypatch.setattr(http_client._state, "_client", client)
        monkeypatch.setattr(
            http_client._state, "_base_url", http_client._state.base_url()
        )
        await http_client.request("GET", "/api/tasks")

    assert len(seen) == 1
    assert seen[0].url.path == "/api/mcp-stdio/tasks"
    assert seen[0].headers.get("X-Tenant-Id") == tenant
