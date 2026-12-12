"""GET /api/projects carries the caller's effective role (Factory#3905)."""

from __future__ import annotations

import logging
from typing import Any

import pytest
from server import project_registry
from server.database import engine as db_engine
from server.database.models import Team, TeamMembership
from server.routes import project_authz
from sqlalchemy import event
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


_GRANT_TABLES = ("FROM teams", "FROM team_memberships", "FROM org_members")


def _grant_reads(world: Any, count: int) -> int:  # noqa: F811
    """Grant-table statements the list route runs for ``count`` visible projects."""
    project_registry.save_projects(
        {
            f"p-{i:02d}": {"path": f"/srv/p{i}", "name": f"p{i}", "org_id": "org-a"}
            for i in range(count)
        }
    )
    headers = world.jwt("alice")
    # The world's own engine, not the global Engine class.
    engine = db_engine.async_session_factory.kw["bind"].sync_engine
    seen: list[str] = []

    def on_execute(
        _conn: Any,
        _cursor: Any,
        statement: str,
        _parameters: Any,
        _context: Any,
        _executemany: bool,
    ) -> None:
        if any(table in statement for table in _GRANT_TABLES):
            seen.append(statement)

    event.listen(engine, "before_cursor_execute", on_execute)
    try:
        response = world.client.get("/api/projects", headers=headers)
    finally:
        event.remove(engine, "before_cursor_execute", on_execute)
    assert response.status_code == 200, response.text
    assert len(response.json()) == count
    return len(seen)


def test_grant_reads_do_not_grow_with_the_project_count(world: Any) -> None:  # noqa: F811
    few, many = _grant_reads(world, 2), _grant_reads(world, 8)
    assert few == many, f"{few} grant reads for 2 projects, {many} for 8"
    assert 0 < many <= 3  # 0 would mean the listener missed the engine


_HAND_BUILT: dict[str, dict[str, object]] = {
    "no-team": {"org_id": "org-a"},  # default-team path
    "no-org": {"team_id": "team-x"},
    "empty-team": {"org_id": "org-a", "team_id": ""},
    "unknown-team": {"org_id": "org-a", "team_id": "no-such-team"},
    "foreign-team": {"org_id": "org-a", "team_id": "team-org-b"},  # must not widen
}
_PRINCIPALS: list[dict[str, object]] = [
    {"id": "alice"},
    {"id": "mel"},
    {"id": "vera"},
    {"id": "bob"},
    {"id": "removed"},  # a team-x membership, no org membership
    {"id": "inactive"},
    {"id": "alice", "org_id": "org-a", "scopes": ["api"]},  # a key bound to its org
    {"id": "alice", "org_id": "org-b"},  # bound to another org
    {"scoped_service": True, "org_id": "org-a", "scopes": ["project:read"]},
    {"scoped_service": True, "org_id": "org-b", "scopes": ["project:read"]},
    {"scoped_service": True, "org_id": "org-a", "scopes": []},
    {},
]


def test_batched_grants_match_the_single_project_grant(world: Any) -> None:  # noqa: F811
    _projects()

    async def compare(s: Any) -> None:
        # A default-team membership below the org role (alice is org admin).
        s.add(TeamMembership(team_id="team-org-a", user_id="alice", role="viewer"))
        await s.flush()
        projects: dict[str, dict[str, object]] = {
            **project_registry.load_projects(),
            **_HAND_BUILT,
        }
        granted = 0
        for principal in _PRINCIPALS:
            expected = {
                pid: await project_authz._team_grant(principal, project, s)
                for pid, project in projects.items()
            }
            got = await project_authz._team_grants(principal, projects, s)
            assert got == expected, principal
            granted += sum(role is not None for role, _ in expected.values())
        assert granted, "the comparison must cover real grants"

    world.db(compare)


def test_two_default_teams_only_hide_projects_without_a_team(
    world: Any,  # noqa: F811
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING, logger="server.routes.project_authz")

    async def grants(s: Any) -> dict[str, tuple[str | None, str | None]]:
        s.add(
            Team(id="team-dup", org_id="org-a", name="Dup", slug="dup", is_default=True)
        )
        await s.flush()
        result: dict[
            str, tuple[str | None, str | None]
        ] = await project_authz._team_grants(
            {"id": "alice"},
            {
                "none": {"org_id": "org-a"},
                "explicit": {"org_id": "org-a", "team_id": "team-x"},
                "default": {"org_id": "org-a", "team_id": "team-org-a"},
            },
            s,
        )
        return result

    assert world.db(grants) == {
        "none": (None, None),
        "explicit": ("member", "team-x"),
        "default": ("admin", "team-org-a"),
    }
    assert any(
        r.levelno == logging.WARNING and "org-a" in r.getMessage()
        for r in caplog.records
    )
