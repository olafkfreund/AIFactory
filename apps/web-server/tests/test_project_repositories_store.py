"""Repositories of a project in the registry store (#2194)."""
# mypy: ignore-errors

# ruff: noqa: S108 - fake /tmp paths in test setup

from __future__ import annotations

import asyncio
import json
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest
from server import project_registry, project_store
from server.repo_ref import parse_repo_ref
from sqlalchemy import event, text

R1 = "https://github.com/Owner/One.git"
R2 = "https://github.com/Owner/Two.git"


def _entry(path: str, **extra) -> dict:
    return {"path": path, "name": Path(path).name, "org_id": "default", **extra}


def _save(pid: str, url: str | None = None, **extra) -> dict:
    entry = _entry(f"/tmp/{pid}", **({"clonedFrom": url} if url else {}), **extra)
    project_registry.save_projects({pid: entry})
    return entry


def _sql(statement: str, **params):
    async def go():
        sessions = await project_store._get_sessions()
        async with sessions() as s, s.begin():
            result = await s.execute(text(statement), params)
            return result.fetchall() if result.returns_rows else None

    return project_store._run(go())


def _repos(pid: str) -> list[dict]:
    return project_registry.load_projects()[pid]["repositories"]


def _scope(pid: str) -> project_store.ProjectScope:
    entry = project_registry.load_projects()[pid]
    return project_store.ProjectScope(
        entry["org_id"], entry["team_id"], entry.get("tenant_id")
    )


def _add(pid: str, url: str, **kwargs) -> dict:
    return asyncio.run(
        project_store.aadd_repository(
            pid, parse_repo_ref(url), scope=_scope(pid), **kwargs
        )
    )


def _claimed(url: str, org_id: str = "default") -> bool:
    return asyncio.run(
        project_store.arepo_claimed(org_id, parse_repo_ref(url).match_key)
    )


def _import(tmp_path, data: dict) -> None:
    out = tmp_path / "snap.json"
    out.write_text(json.dumps(data))
    project_store.import_projects_json(out, overwrite=True)


def _unbackfill() -> None:
    _sql("DELETE FROM project_repositories")
    _sql("UPDATE projects SET repos_backfilled_at = NULL")


def _backfill() -> dict:
    return asyncio.run(project_store.abackfill_repositories())


def test_primary_invariant_and_repo_identity_follows():
    entry = _save("a", R1)
    scope = _scope("a")
    (first,) = entry["repositories"]
    assert first["primary"] and first["role"] == "primary" and first["status"] == "ok"
    second = _add("a", R2, role="docs", default_branch="main")
    assert not second["primary"] and second["role"] == "docs"
    with pytest.raises(project_store.RepoRuleError):
        _add("a", R2)

    asyncio.run(project_store.aset_primary_repository("a", second["id"], scope=scope))
    got = project_registry.load_projects()["a"]
    assert got["repo_identity"] == "github.com/owner/two"
    assert [(r["role"], r["primary"]) for r in got["repositories"]] == [
        ("primary", True),
        ("service", False),
    ]
    with pytest.raises(project_store.RepoRuleError):
        asyncio.run(
            project_store.aupdate_repository("a", second["id"], scope=scope, role="lib")
        )
    with pytest.raises(project_store.RepoRuleError):
        asyncio.run(project_store.aremove_repository("a", second["id"], scope=scope))
    asyncio.run(project_store.aremove_repository("a", first["id"], scope=scope))
    asyncio.run(project_store.aremove_repository("a", second["id"], scope=scope))
    got = project_registry.load_projects()["a"]
    assert got["repositories"] == [] and got["repo_identity"] is None
    # an admin removed the last repo: the next start must not bring it back
    assert _backfill() == {"created": 0, "conflict": 0, "skipped": 0}
    assert _repos("a") == []


def test_claim_is_unique_in_an_org_and_free_across_orgs():
    _save("a", R1)
    other_org = _save("o", R1, org_id="org2")
    assert other_org["repositories"][0]["status"] == "ok"

    flagged = _save("b", R1)
    (row,) = flagged["repositories"]
    assert (row["status"], row["primary"], row["role"]) == (
        "conflict",
        False,
        "service",
    )
    audits = _sql("SELECT action, resource_id, details_json FROM audit_logs")
    assert [(a[0], a[1]) for a in audits] == [("project_repo.conflict", row["id"])]
    assert json.loads(audits[0][2]) == {
        "project_id": "b",
        "match_key": "github.com/owner/one",
        "source": "create",
    }

    with pytest.raises(project_store.RepoClaimConflictError):
        project_registry.save_projects(
            {"c": _entry("/tmp/c", clonedFrom=R1)}, strict_repo_claim=True
        )
    assert "c" not in project_registry.load_projects()
    _save("p", org_id="org2")
    with pytest.raises(project_store.RepoClaimConflictError):
        _add("p", R1.replace("One", "one"))


def test_update_sets_provider_and_wrong_org_changes_nothing():
    entry = _save("a", "https://git.example.com:8443/o/r.git")
    (repo,) = entry["repositories"]
    assert (repo["status"], repo["instance"]) == ("unresolved", "git.example.com:8443")
    assert _save("b", "https://git.example.com/o/r.git")["repositories"][0][
        "status"
    ] == ("unresolved")  # another port is another repository

    scope = _scope("a")
    wrong_org = replace(scope, org_id="org2")
    for call in (
        project_store.aadd_repository("a", parse_repo_ref(R2), scope=wrong_org),
        project_store.aupdate_repository(
            "a", repo["id"], scope=wrong_org, provider="gitlab"
        ),
        project_store.aset_primary_repository("a", repo["id"], scope=wrong_org),
        project_store.aremove_repository("a", repo["id"], scope=wrong_org),
    ):
        with pytest.raises(project_store.ProjectScopeChangedError):
            asyncio.run(call)
    for call in (
        project_store.aremove_repository("b", repo["id"], scope=_scope("b")),
        project_store.aremove_repository("a", "nope", scope=scope),
    ):
        with pytest.raises(LookupError):
            asyncio.run(call)
    assert _repos("a") == [repo]
    listed = project_store.alist_repositories
    assert asyncio.run(listed("a", scope=scope)) == [repo]
    assert asyncio.run(listed("a", scope=wrong_org)) == []

    done = asyncio.run(
        project_store.aupdate_repository(
            "a", repo["id"], scope=scope, provider="gitlab", default_branch="dev"
        )
    )
    assert (done["status"], done["provider"], done["default_branch"]) == (
        "ok",
        "gitlab",
        "dev",
    )


def test_archive_releases_and_reactivation_restores(tmp_path):
    a = _save("a", R1)
    scope = _scope("a")
    project_store.archive_project("a", scope=scope)
    assert not _claimed(R1)
    assert asyncio.run(project_store.alist_repositories("a", scope=scope)) == []
    with pytest.raises(project_store.ProjectScopeChangedError):
        asyncio.run(project_store.aadd_repository("a", parse_repo_ref(R2), scope=scope))
    _import(tmp_path, {"a": a})
    assert _claimed(R1)
    assert _repos("a")[0]["status"] == "ok"


def test_reactivation_with_the_primary_taken_promotes_the_next_repo(tmp_path):
    a = _save("a", R1)
    _add("a", R2)
    project_store.archive_project("a", scope=_scope("a"))
    b = _save("b", R1)
    assert b["repositories"][0]["status"] == "ok"
    _import(tmp_path, {"a": a, "b": b})
    got = project_registry.load_projects()["a"]
    assert [
        (r["namespace"], r["status"], r["primary"]) for r in got["repositories"]
    ] == [
        ("Owner/Two", "ok", True),
        ("Owner/One", "conflict", False),
    ]
    assert got["repo_identity"] == "github.com/owner/two"
    audits = _sql("SELECT details_json FROM audit_logs")
    assert [json.loads(a[0])["source"] for a in audits] == ["reactivate"]


def test_reactivation_with_every_repo_taken_leaves_no_primary(tmp_path):
    a = _save("a", R1)
    project_store.archive_project("a", scope=_scope("a"))
    b = _save("b", R1)
    _import(tmp_path, {"a": a, "b": b})
    got = project_registry.load_projects()["a"]
    assert [(r["status"], r["primary"]) for r in got["repositories"]] == [
        ("conflict", False)
    ]
    assert got["repo_identity"] == "github.com/owner/one"


def test_removing_the_primary_clears_the_project_identity(tmp_path: Path) -> None:
    """Only a conflict row is left: the project no longer names the removed repo (#2332)."""
    a = _save("a", R1)
    _add("a", R2)
    project_store.archive_project("a", scope=_scope("a"))
    b = _save("b", R2)
    _import(tmp_path, {"a": a, "b": b})
    one, two = _repos("a")
    assert (one["primary"], two["status"]) == (True, "conflict")
    asyncio.run(project_store.aremove_repository("a", one["id"], scope=_scope("a")))
    got = project_registry.load_projects()["a"]
    assert [r["status"] for r in got["repositories"]] == ["conflict"]
    assert got["repo_identity"] is None


def test_overwrite_import_lets_the_new_holder_claim(tmp_path):
    _save("a", R1)
    # a new project replaces the holder
    _import(tmp_path, {"b": _entry("/tmp/b", clonedFrom=R1)})
    projects = project_registry.load_projects()
    assert set(projects) == {"b"} and projects["b"]["repositories"][0]["status"] == "ok"
    # and so does a reactivated one
    _import(tmp_path, {"a": _entry("/tmp/a", clonedFrom=R1)})
    projects = project_registry.load_projects()
    assert set(projects) == {"a"} and projects["a"]["repositories"][0]["status"] == "ok"
    assert _sql("SELECT count(*) FROM audit_logs")[0][0] == 0


def test_moving_a_project_to_another_org_moves_its_claims():
    _save("a", R1)
    projects = project_registry.load_projects()
    projects["a"]["org_id"] = "org2"
    projects["a"]["team_id"] = None
    project_registry.save_projects(projects)
    assert not _claimed(R1) and _claimed(R1, "org2")


def test_a_stale_project_copy_is_rejected_after_an_org_move():
    _save("a", R1)
    stale = project_registry.load_projects()
    moved = project_registry.load_projects()
    moved["a"]["org_id"], moved["a"]["team_id"] = "org2", None
    project_registry.save_projects(moved)
    _add("a", R2)

    stale["a"]["name"] = "renamed"
    with pytest.raises(project_store.ProjectScopeChangedError):
        project_registry.save_projects(stale)
    got = project_registry.load_projects()["a"]
    assert (got["name"], got["org_id"]) == ("a", "org2")
    assert got["team_id"] == moved["a"]["team_id"]
    assert _claimed(R1, "org2") and _claimed(R2, "org2")
    assert not _claimed(R1) and not _claimed(R2)
    assert [r["status"] for r in got["repositories"]] == ["ok", "ok"]


def test_repositories_of_another_org_than_the_project_read_are_not_attached():
    """The project and its repo rows are two reads; a move may land between them."""
    _save("a", R1)
    _save("o", org_id="org2")
    _sql("UPDATE project_repositories SET org_id = 'org2'")
    assert _repos("a") == []


def test_registry_reads_projects_and_repositories_in_one_select():
    _save("beta", R1)
    _add("beta", R2)
    _save("alpha")
    engine = project_store._engine.sync_engine
    selects = []

    def count_select(_conn, _cursor, statement, *_rest):
        if statement.lstrip().upper().startswith("SELECT"):
            selects.append(statement)

    event.listen(engine, "before_cursor_execute", count_select)
    try:
        projects = asyncio.run(project_store.aregistry("default"))
    finally:
        event.remove(engine, "before_cursor_execute", count_select)

    assert len(selects) == 1
    assert [p["slug"] for p in projects] == ["alpha", "beta"]
    assert projects[0]["repositories"] == []
    assert [r["namespace"] for r in projects[1]["repositories"]] == [
        "Owner/One",
        "Owner/Two",
    ]


def test_a_stale_project_copy_does_not_put_the_old_identity_back():
    _save("a", R1)
    stale = project_registry.load_projects()
    second = _add("a", R2)
    asyncio.run(
        project_store.aset_primary_repository("a", second["id"], scope=_scope("a"))
    )
    stale["a"]["name"] = "renamed"
    project_registry.save_projects(stale)
    got = project_registry.load_projects()["a"]
    assert (got["name"], got["repo_identity"]) == ("renamed", "github.com/owner/two")


def test_two_concurrent_first_adds_leave_one_primary():
    _save("a")
    assert _repos("a") == []
    scope = _scope("a")

    async def both():
        return await asyncio.gather(
            project_store.aadd_repository("a", parse_repo_ref(R1), scope=scope),
            project_store.aadd_repository("a", parse_repo_ref(R2), scope=scope),
        )

    assert sorted(r["primary"] for r in asyncio.run(both())) == [False, True]
    got = project_registry.load_projects()["a"]
    assert [r["primary"] for r in got["repositories"]] == [True, False]
    assert got["repo_identity"] in ("github.com/owner/one", "github.com/owner/two")


def test_backfill_oldest_wins_and_runs_once(monkeypatch):
    _save("old", R1, clonedBranch="release")
    _save("new", R1)
    _save("gone", R1)
    _save("plain")
    _save("selfhosted", repo_identity="git.example.com/o/r")
    _save("bad", R2)
    project_store.archive_project("gone", scope=_scope("gone"))
    _unbackfill()
    _sql("UPDATE projects SET created_at = '2020-01-01' WHERE id IN ('old', 'gone')")

    real = project_store._repo_source

    async def flaky(entry, path, repo_identity):
        if entry.get("clonedFrom") == R2:
            raise RuntimeError("boom")
        return await real(entry, path, repo_identity)

    monkeypatch.setattr(project_store, "_repo_source", flaky)
    assert _backfill() == {"created": 2, "conflict": 2, "skipped": 1}
    monkeypatch.undo()

    projects = project_store._wrap(project_store._run(project_store._load(True)))
    (old,) = projects["old"]["repositories"]
    assert (old["status"], old["primary"], old["default_branch"]) == (
        "ok",
        True,
        "release",
    )
    assert projects["old"]["repo_identity"] == "github.com/owner/one"
    assert [r["status"] for r in projects["new"]["repositories"]] == ["conflict"]
    # an archived project comes after every active one
    assert [r["status"] for r in projects["gone"]["repositories"]] == ["conflict"]
    assert projects["plain"]["repositories"] == []
    assert [r["status"] for r in projects["selfhosted"]["repositories"]] == [
        "unresolved"
    ]
    assert projects["bad"]["repositories"] == []
    sources = [
        json.loads(a[0])["source"] for a in _sql("SELECT details_json FROM audit_logs")
    ]
    assert sources[-2:] == ["backfill", "backfill"] and sources.count("backfill") == 2

    # the failed project is tried again; nothing else changes
    assert _backfill() == {"created": 1, "conflict": 0, "skipped": 0}
    assert _backfill() == {"created": 0, "conflict": 0, "skipped": 0}


def test_a_new_local_project_takes_its_repo_from_the_git_remote(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)  # noqa: S603, S607
    subprocess.run(  # noqa: S603
        [  # noqa: S607
            "git",
            "-C",
            str(tmp_path),
            "remote",
            "add",
            "origin",
            "https://user:s3cret@git.example.com:8443/Team/App.git",
        ],
        check=True,
    )
    entry = _entry(str(tmp_path))
    project_registry.save_projects({"a": entry})
    (repo,) = entry["repositories"]
    assert (repo["instance"], repo["namespace"]) == ("git.example.com:8443", "Team/App")
    assert "s3cret" not in str(_sql("SELECT * FROM project_repositories"))
    # an existing project is never read from its folder again
    _unbackfill()
    _sql("UPDATE projects SET repo_identity = NULL")
    assert _backfill() == {"created": 0, "conflict": 0, "skipped": 1}


def test_a_claim_the_query_missed_is_caught_by_the_constraint(monkeypatch):
    """Another pod takes the claim between the query and the insert."""
    _save("a")
    _save("b", R1)
    real = project_store._claim_held
    calls = []

    async def blind_once(s, org_id, match_key):
        calls.append(1)
        return False if len(calls) == 1 else await real(s, org_id, match_key)

    monkeypatch.setattr(project_store, "_claim_held", blind_once)
    with pytest.raises(project_store.RepoClaimConflictError):
        _add("a", R1)
    assert len(calls) == 2 and _repos("a") == []
    calls.clear()
    assert _save("c", R1)["repositories"][0]["status"] == "conflict"


def test_sqlite_savepoint_insert_is_gone_after_the_outer_rollback():
    _save("a")

    async def go():
        sessions = await project_store._get_sessions()
        async with sessions() as s, s.begin():
            project = await s.get(project_store.Project, "a")
            await project_store._claim_and_insert(
                s,
                project,
                parse_repo_ref(R1),
                role=None,
                default_branch=None,
                created_by=None,
                strict=True,
                source="create",
            )
            raise RuntimeError("roll back")

    with pytest.raises(RuntimeError):
        project_store._run(go())
    assert _repos("a") == []


def test_repositories_stay_out_of_the_settings_blob_and_exports(tmp_path):
    _save("a", R1)
    _save("b", R2)
    projects = project_registry.load_projects()
    projects["a"]["name"] = "again"
    project_registry.save_projects(projects)
    blob = _sql("SELECT settings_json FROM projects WHERE id = 'a'")[0][0]
    assert "repositories" not in json.loads(blob)

    project_store.archive_project("b", scope=_scope("b"))
    out = tmp_path / "projects.json"
    project_store.export_projects_json(out)
    exported = json.loads(out.read_text())
    assert set(exported) == {"a"} and len(exported["a"]["repositories"]) == 1

    repos = tmp_path / "repos.json"
    assert project_store.export_repositories_json(repos) == 2
    rows = json.loads(repos.read_text())
    assert rows["b"][0]["match_key"] == "github.com/owner/two"
    assert rows["b"][0]["active_claim"] is None
    assert oct(repos.stat().st_mode & 0o777) == "0o600"


def test_an_identity_wider_than_its_column_is_not_stored():
    """Azure keeps `_git` in the legacy identity: it can be longer than the key."""
    url = "https://dev.azure.com/org/" + "p" * 485 + "/_git/repo"
    ref = parse_repo_ref(url)
    assert ref is not None and len(ref.match_key) <= 512
    entry = _save("a", url)
    assert entry["repo_identity"] is None
    assert [r["status"] for r in entry["repositories"]] == ["ok"]


# --- re-key of rows an older parser stored (#2332) ---------------------------

OLD = "Owner/One/tree/main"
NOTHING = {"rekeyed": 0, "conflict": 0}


def _age(pid: str, namespace: str, only: str | None = None) -> None:
    """Rewrite a project's rows (or the row ``only``) as an older parser stored them."""
    _sql(
        "UPDATE project_repositories SET namespace = :n, match_key = :k,"
        " active_claim = CASE WHEN active_claim IS NULL THEN NULL ELSE :k END"
        " WHERE project_id = :p AND (:o IS NULL OR namespace = :o)",
        n=namespace,
        k=f"github.com/{namespace.lower()}",
        p=pid,
        o=only,
    )


def _rekey() -> dict:
    return asyncio.run(project_store.arekey_repositories())


def _rows(pid: str) -> list[tuple]:
    return [(r["namespace"], r["status"], r["primary"]) for r in _repos(pid)]


def _stored() -> list[tuple]:
    return [
        tuple(row)
        for row in _sql(
            "SELECT project_id, provider, instance, namespace, match_key,"
            " active_claim, primary_for, status FROM project_repositories"
            " ORDER BY project_id, match_key"
        )
    ]


def _rekey_sources() -> list[str]:
    return [
        json.loads(a[0])["source"] for a in _sql("SELECT details_json FROM audit_logs")
    ]


def _assert_settled() -> None:
    """A second start changes nothing and audits nothing."""
    before = _stored(), _rekey_sources()
    assert _rekey() == NOTHING
    assert (_stored(), _rekey_sources()) == before


@pytest.mark.parametrize("namespace", [OLD, "Owner/One.git.git"])
def test_rekey_gives_an_old_row_its_identity(namespace: str) -> None:
    _save("a", R1)
    _age("a", namespace)
    _sql("UPDATE projects SET repo_identity = 'github.com/stale' WHERE id = 'a'")
    assert _rekey() == {"rekeyed": 1, "conflict": 0}
    assert _rows("a") == [("Owner/One", "ok", True)]
    assert _claimed(R1)
    assert project_registry.load_projects()["a"]["repo_identity"] == (
        "github.com/owner/one"
    )
    assert _rekey_sources() == []
    _assert_settled()


def test_rekey_leaves_a_repository_with_its_holder() -> None:
    _save("a", R1)
    _save("b", R2)
    _age("b", OLD)
    before = project_registry.load_projects()["b"]["repo_identity"]
    assert _rekey() == {"rekeyed": 1, "conflict": 1}
    assert _rows("a") == [("Owner/One", "ok", True)]
    assert _rows("b") == [("Owner/One", "conflict", False)]
    after = project_registry.load_projects()["b"]["repo_identity"]
    assert after is not None
    assert after == before  # #2194: only conflict rows left, the value is kept
    assert _rekey_sources() == ["rekey"]
    _assert_settled()


def test_rekey_two_rows_of_one_project_cannot_share_an_identity() -> None:
    """The table allows a match key once per project: the second row keeps its own."""
    _save("a", R1)
    _add("a", R2)
    _age("a", OLD, "Owner/Two")
    assert _rekey() == {"rekeyed": 0, "conflict": 1}
    assert _rows("a") == [("Owner/One", "ok", True), (OLD, "conflict", False)]
    assert _claimed(R1)
    kept = ("a", "github", "github.com", OLD, f"github.com/{OLD.lower()}")
    assert (*kept, None, None, "conflict") in _stored()
    assert _rekey_sources() == ["rekey"]
    _assert_settled()


def test_rekey_a_primary_that_collapses_onto_its_sibling_hands_over() -> None:
    _save("a", R1)
    _add("a", R2)
    _age("a", "Owner/Two/tree/main", "Owner/One")
    assert _rekey() == {"rekeyed": 0, "conflict": 1}
    assert _rows("a") == [
        ("Owner/Two", "ok", True),
        ("Owner/Two/tree/main", "conflict", False),
    ]
    assert project_registry.load_projects()["a"]["repo_identity"] == (
        "github.com/owner/two"
    )
    _assert_settled()


def test_rekey_keeps_an_instance_with_a_port() -> None:
    _save("p", "ssh://git@ssh.github.com:443/Owner/Repo.git")
    before = _stored()
    assert [row[2] for row in before] == ["ssh.github.com:443"]
    assert _rekey() == NOTHING
    assert _stored() == before


def test_rekey_resolves_a_host_that_is_now_known() -> None:
    _save("a", R1)
    _sql(
        "UPDATE project_repositories SET provider = 'unresolved',"
        " status = 'unresolved', instance = 'www.github.com',"
        " match_key = 'www.github.com/owner/one',"
        " active_claim = 'www.github.com/owner/one'"
    )
    assert _rekey() == {"rekeyed": 1, "conflict": 0}
    key = "github.com/owner/one"
    assert _stored() == [
        ("a", "github", "github.com", "Owner/One", key, key, "a", "ok")
    ]
    _assert_settled()


def test_rekey_leaves_a_conflict_in_conflict() -> None:
    _save("b", R2)
    _age("b", "Owner/Three/tree/main")
    _sql(
        "UPDATE project_repositories SET status = 'conflict', active_claim = NULL,"
        " primary_for = NULL"
    )
    assert _rekey() == {"rekeyed": 1, "conflict": 0}
    assert _rows("b") == [("Owner/Three", "conflict", False)]
    assert _rekey_sources() == []
    _assert_settled()
