"""GET /api/projects carries the caller's effective role (Factory#3905)."""

from __future__ import annotations

from typing import Any

import pytest
from server.database.models import TeamMembership
from test_user_grants_read import (  # the shared world
    USER_KEY,
    _bearer,
    _projects,
    world,  # noqa: F401 - the shared fixture
)


def _roles(world: Any, headers: dict[str, str]) -> dict[str, str | None]:  # noqa: F811
    response = world.client.get("/api/projects", headers=headers)
    assert response.status_code == 200, response.text
    return {p["id"]: p["role"] for p in response.json()}


@pytest.mark.parametrize(
    ("who", "roles"),
    [
        ("vera", {"p-a": "viewer", "p-z": "viewer"}),
        # p-team is another team's project: still absent for mel
        ("mel", {"p-a": "member", "p-z": "member"}),
        ("alice", {"p-a": "admin", "p-team": "member", "p-z": "admin"}),
        ("bob", {"p-other": "owner"}),
    ],
)
def test_the_list_carries_the_team_grant(
    world: Any,  # noqa: F811
    who: str,
    roles: dict[str, str],
) -> None:
    _projects()
    assert _roles(world, world.jwt(who)) == roles


def test_a_key_scope_ceiling_clamps_the_role(world: Any) -> None:  # noqa: F811
    _projects()
    assert _roles(world, _bearer(USER_KEY)) == {
        "p-a": "member",
        "p-team": "member",
        "p-z": "member",
    }


def test_a_team_membership_adds_the_project_with_its_role(world: Any) -> None:  # noqa: F811
    _projects()

    async def join(s: Any) -> None:
        s.add(TeamMembership(team_id="team-x", user_id="vera", role="viewer"))

    world.db(join)
    assert _roles(world, world.jwt("vera")) == {
        "p-a": "viewer",
        "p-team": "viewer",
        "p-z": "viewer",
    }


def test_by_slug_still_resolves_a_visible_project(world: Any) -> None:  # noqa: F811
    _projects()
    headers = world.jwt("alice")
    listed = world.client.get("/api/projects", headers=headers).json()
    slug = next(p["slug"] for p in listed if p["id"] == "p-a")
    response = world.client.get(f"/api/projects/by-slug/{slug}", headers=headers)
    assert response.status_code == 200, response.text
