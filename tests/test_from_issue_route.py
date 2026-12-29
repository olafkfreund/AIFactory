"""Tests for the ``/api/tasks/from-issue`` governed-ingest route (RFC-0011 #635).

Drives ``create_from_issue`` directly with the heavy build path mocked (the
conftest pre-mocks the agent SDK). Asserts: tier classification from labels,
the execution block written into task_metadata.json, migration forcing hard,
the provider-fetch path, and the validation error when no issue is supplied.
"""

from __future__ import annotations

import contextlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from runners.github.providers.protocol import ProviderType

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT / "apps" / "web-server"))
sys.path.insert(0, str(_ROOT / "apps" / "backend"))

from fastapi import HTTPException  # noqa: E402
from server.routes import from_issue  # noqa: E402
from server.routes.from_issue import FromIssueRequest, create_from_issue  # noqa: E402


@pytest.fixture
def project(tmp_path, monkeypatch):
    """Point the route at a temp project and stub the build start."""
    monkeypatch.setattr(from_issue, "_resolve_project_path", lambda pid: tmp_path)

    started: dict = {}

    async def _fake_start(**kwargs):
        started.update(kwargs)
        # What a real start leaves behind; without it a retry starts again (#2496).
        spec_dir = kwargs["project_path"] / ".aifactory" / "specs" / kwargs["spec_id"]
        (spec_dir / "task_logs.json").write_text("{}")

    monkeypatch.setattr(from_issue, "_start_build", _fake_start)
    monkeypatch.setattr(
        from_issue, "_one_delivery", lambda *_: contextlib.nullcontext()
    )
    # #1900: a declared repo must be the project's own. Project "p" stands for
    # every repo these tests declare; the binding itself is tested in
    # test_from_issue_repo_binding.py.
    monkeypatch.setattr(
        from_issue,
        "_project_repos",
        lambda _pid, _path: from_issue._OwnRepo(
            provider=None,
            paths=frozenset({"platform/pipelines", "a/x", "b/y"}),
            hosts=frozenset(),
            # a gitBaseUrl: lets test_provider_fetch_path declare gitlab:
            base=("git.example.com", ""),
        ),
    )
    return tmp_path, started


def _task_metadata(tmp_path: Path, spec_id: str) -> dict:
    meta = tmp_path / ".aifactory" / "specs" / spec_id / "task_metadata.json"
    return json.loads(meta.read_text())


def _requirements(tmp_path: Path, spec_id: str) -> dict:
    req = tmp_path / ".aifactory" / "specs" / spec_id / "requirements.json"
    return json.loads(req.read_text())


async def test_low_tier_from_payload(project):
    tmp_path, started = project
    req = FromIssueRequest(
        project_id="p",
        payload={
            "number": 11,
            "title": "Tiny fix",
            "body": "do the thing",
            "labels": [{"name": "factory:low"}],
        },
    )
    res = await create_from_issue(req)
    assert res["success"] is True
    assert res["tier"] == "low"
    assert res["issue_number"] == 11
    # haiku or ollama:* — never sonnet/opus for low
    assert res["execution"]["model"] in ("haiku",) or res["execution"][
        "model"
    ].startswith("ollama:")
    assert res["execution"]["review_tier"] == "auto"
    assert res["execution"]["skip_planning"] is True

    meta = _task_metadata(tmp_path, res["spec_id"])
    assert meta["reviewTier"] == "auto"
    assert meta["skipPlanning"] is True
    # correlation: issue number stamped on requirements
    assert _requirements(tmp_path, res["spec_id"])["provenance"]["issue_number"] == 11
    # build was started with force=True (skip-planning fast path)
    assert started["execution"]["skip_planning"] is True


async def test_highest_wins_hard(project):
    _, _ = project
    req = FromIssueRequest(
        project_id="p",
        payload={
            "number": 5,
            "title": "Big",
            "labels": ["factory:low", "factory:hard"],
        },
    )
    res = await create_from_issue(req)
    assert res["tier"] == "hard"
    assert res["execution"]["model"] == "opus"
    assert res["execution"]["skip_planning"] is False
    assert res["execution"]["review_tier"] == "blocking"


async def test_migration_forces_hard(project):
    _, _ = project
    req = FromIssueRequest(
        project_id="p",
        change_mode="migration",
        payload={"number": 9, "title": "Rewrite", "labels": ["factory:low"]},
    )
    res = await create_from_issue(req)
    assert res["tier"] == "hard"
    assert res["execution"]["change_mode"] == "migration"


async def test_unlabelled_defaults_to_medium(project):
    _, _ = project
    req = FromIssueRequest(
        project_id="p",
        payload={"number": 3, "title": "No tier", "labels": ["bug"]},
    )
    res = await create_from_issue(req)
    assert res["tier"] == "medium"
    assert res["execution"]["model"] == "sonnet"


async def test_labels_override_payload_labels(project):
    _, _ = project
    req = FromIssueRequest(
        project_id="p",
        labels=["factory:hard"],
        payload={"number": 4, "title": "x", "labels": ["factory:low"]},
    )
    res = await create_from_issue(req)
    assert res["tier"] == "hard"


async def test_provider_fetch_path(project, monkeypatch):
    tmp_path, _ = project

    seen = {}

    async def _fake_fetch(project_id, issue_number, *, repo_ref=None):
        # repo_ref (RFC-0020 3.5, Factory#366): the issue is FETCHED from the
        # host the build will be pushed to, so the two cannot disagree.
        assert issue_number == 42
        seen["repo_ref"] = repo_ref
        return {
            "number": 42,
            "title": "From provider",
            "body": "b",
            "url": "u",
            "state": "open",
            "labels": ["factory:medium"],
            "originator": "gitlab:octocat",
        }

    monkeypatch.setattr(from_issue, "_fetch_issue_via_provider", _fake_fetch)
    req = FromIssueRequest(
        project_id="p", provider="gitlab", repo="platform/pipelines", issue_number=42
    )
    res = await create_from_issue(req)
    assert res["tier"] == "medium"
    assert res["issue_number"] == 42
    assert _requirements(tmp_path, res["spec_id"])["originator"] == "gitlab:octocat"
    # The declared host reaches the fetch, qualified. It used to be dropped.
    assert seen["repo_ref"] == "gitlab:platform/pipelines"


@pytest.mark.parametrize(
    ("provider_type", "expected"),
    [
        (ProviderType.GITLAB, "gitlab:octocat"),
        (ProviderType.GITHUB, "github:octocat"),
        (None, None),  # unknown provider: no guessed namespace
    ],
)
async def test_provider_fetch_labels_author_with_fetching_provider(
    monkeypatch, provider_type, expected
):
    from server.routes import github

    async def fetch_issue(_number):
        return SimpleNamespace(
            number=42,
            title="Issue",
            body="",
            url="",
            state="open",
            labels=[],
            author="octocat",
        )

    monkeypatch.setattr(
        github,
        "_get_project_provider",
        lambda *_args, **_kwargs: SimpleNamespace(
            fetch_issue=fetch_issue, provider_type=provider_type
        ),
    )
    issue = await from_issue._fetch_issue_via_provider("p", 42)
    assert issue["originator"] == expected


@pytest.mark.parametrize(
    "author",
    [
        {"author": {"login": "alice"}},
        {"user": {"login": "bob"}},
        {"author": "carol"},
        {"originator": "github:mallory"},
        {},
    ],
)
async def test_payload_author_is_not_trusted(project, author, monkeypatch):
    """A caller-supplied payload can name anyone: it never sets the originator."""
    tmp_path, _ = project

    # Authorization is covered separately; this test checks attribution only.
    async def authorize(*_args):
        return "org1"

    monkeypatch.setattr(from_issue, "authorize_project_for_user", authorize)
    service_key = {"api_key_id": "k1", "is_service": True}
    raw_request = SimpleNamespace(state=SimpleNamespace(user=service_key))
    res = await create_from_issue(
        FromIssueRequest(project_id="p", payload={"title": "Attribution", **author}),
        raw_request,
        db=SimpleNamespace(),
    )
    requirements = _requirements(tmp_path, res["spec_id"])
    assert requirements["originator"] is None
    assert requirements["agent_identity"] == "agent:aifactory/k1"


async def test_redelivered_issue_is_deduplicated(project):
    """#878: re-delivering the same issue must not mint a duplicate spec/build."""
    tmp_path, started = project
    req = FromIssueRequest(
        project_id="p",
        payload={"number": 42, "title": "Once only", "labels": ["factory:low"]},
    )
    first = await create_from_issue(req)
    started.clear()

    second = await create_from_issue(req)
    assert second["success"] is True
    assert second["deduplicated"] is True
    assert second["spec_id"] == first["spec_id"]
    assert second["task_id"] == first["task_id"]
    # no second build started, no second spec dir minted
    assert started == {}
    specs = [d for d in (tmp_path / ".aifactory" / "specs").iterdir() if d.is_dir()]
    assert len(specs) == 1

    # a different issue still creates a fresh spec
    other = await create_from_issue(
        FromIssueRequest(
            project_id="p",
            payload={"number": 43, "title": "Different", "labels": ["factory:low"]},
        )
    )
    assert other.get("deduplicated") is None
    assert other["spec_id"] != first["spec_id"]


@pytest.mark.parametrize(
    ("opt_in", "url", "expected"),
    [
        ("1", "http://tf.example", True),
        ("0", "http://tf.example", False),
        ("1", "", False),
    ],
)
async def test_answer_says_whether_the_build_is_handed_over(
    project, monkeypatch, opt_in, url, expected
):
    """#2603: also for an issue taken in before, by what that task was given."""
    monkeypatch.setenv("AIFACTORY_INTAKE_AUTO_HANDOFF", opt_in)
    monkeypatch.setenv("TFACTORY_BASE_URL", url)
    req = FromIssueRequest(project_id="p", payload={"number": 7, "title": "t"})

    first = await create_from_issue(req)
    monkeypatch.setenv("AIFACTORY_INTAKE_AUTO_HANDOFF", "0")
    again = await create_from_issue(req)

    assert again["deduplicated"] is True
    assert (first["tfactory_handoff"], again["tfactory_handoff"]) == (expected,) * 2


@pytest.mark.parametrize("commit", [{"source_sha": "a" * 40}, {}])
async def test_a_build_already_handed_over_says_so(project, monkeypatch, commit):
    """#2603: a setting changed since must not invite a second test run."""
    from pfactory.tfactory_client import write_handoff_record

    tmp_path, _ = project
    monkeypatch.setenv("TFACTORY_BASE_URL", "http://tf.example")
    req = FromIssueRequest(project_id="p", payload={"number": 8, "title": "t"})
    spec_id = (await create_from_issue(req))["spec_id"]
    spec_dir = tmp_path / ".aifactory" / "specs" / spec_id
    write_handoff_record(spec_dir, {"sent": True, **commit})
    monkeypatch.setenv("TFACTORY_BASE_URL", "")

    assert (await create_from_issue(req))["tfactory_handoff"] is True


async def test_dedup_is_repo_aware(project):
    """#1775: issue 7 of repo a/x must not swallow issue 7 of repo b/y."""
    _, started = project

    def req(repo):
        return FromIssueRequest(
            project_id="p",
            repo=repo,
            payload={"number": 7, "title": "Same number", "labels": ["factory:low"]},
        )

    first = await create_from_issue(req("a/x"))
    assert first["correlation_key"] == "a/x#7"

    other = await create_from_issue(req("b/y"))
    assert other.get("deduplicated") is None
    assert other["spec_id"] != first["spec_id"]
    assert other["correlation_key"] == "b/y#7"

    # no declared repo: the issue number alone still dedups
    again = await create_from_issue(req(None))
    assert again["deduplicated"] is True
    assert again["spec_id"] == first["spec_id"]
    assert again["correlation_key"] == "a/x#7"


async def test_missing_issue_is_422(project):
    _, _ = project
    req = FromIssueRequest(project_id="p")
    with pytest.raises(HTTPException) as ei:
        await create_from_issue(req)
    assert ei.value.status_code == 422


async def test_unknown_project_is_404(monkeypatch):
    monkeypatch.setattr(from_issue, "_resolve_project_path", lambda pid: None)
    req = FromIssueRequest(project_id="nope", payload={"number": 1, "title": "x"})
    with pytest.raises(HTTPException) as ei:
        await create_from_issue(req)
    assert ei.value.status_code == 404


async def test_write_spec_creates_spec_md(project):
    """#806: find_spec requires spec.md; without it every tier dies at spawn."""
    tmp_path, _started = project
    req = FromIssueRequest(
        project_id="p",
        payload={
            "number": 12,
            "title": "Add Min/Max printer",
            "body": "support Min and Max in pycode",
            "labels": [{"name": "tier:medium"}],
        },
    )
    res = await create_from_issue(req)
    spec_md = tmp_path / ".aifactory" / "specs" / res["spec_id"] / "spec.md"
    assert spec_md.exists()
    content = spec_md.read_text()
    assert "Add Min/Max printer" in content
    assert "support Min and Max in pycode" in content


async def test_base_branch_persisted_to_task_metadata(project):
    """base_branch reaches BOTH the build start (worktree base, #916) and
    task_metadata.json — the PR endgame reads the latter for the PR base, so a
    dev-integrating fleet repo gets its auto-PR opened against dev, not main."""
    tmp_path, started = project
    req = FromIssueRequest(
        project_id="p",
        base_branch="dev",
        payload={
            "number": 13,
            "title": "Fleet fix",
            "body": "do it",
            "labels": [{"name": "factory:low"}],
        },
    )
    res = await create_from_issue(req)
    assert started["base_branch"] == "dev"
    assert _task_metadata(tmp_path, res["spec_id"])["base_branch"] == "dev"


async def test_no_base_branch_leaves_task_metadata_unstamped(project):
    tmp_path, started = project
    req = FromIssueRequest(
        project_id="p",
        payload={
            "number": 14,
            "title": "Default-branch repo",
            "body": "do it",
            "labels": [{"name": "factory:low"}],
        },
    )
    res = await create_from_issue(req)
    assert started["base_branch"] is None
    assert "base_branch" not in _task_metadata(tmp_path, res["spec_id"])


async def test_intake_opts_into_tfactory_handoff_by_default(project, monkeypatch):
    """An intake build opts into TFactory auto-handoff so the finished build is
    independently verified (the handoff itself no-ops unless TFACTORY_BASE_URL is
    set, so this is safe when TFactory is absent)."""
    tmp_path, _ = project
    monkeypatch.delenv("AIFACTORY_INTAKE_AUTO_HANDOFF", raising=False)
    req = FromIssueRequest(
        project_id="p",
        payload={
            "number": 30,
            "title": "x",
            "body": "y",
            "labels": [{"name": "factory:low"}],
        },
    )
    res = await create_from_issue(req)
    meta = _task_metadata(tmp_path, res["spec_id"])
    assert meta.get("auto_handover_tfactory") is True


async def test_intake_handoff_can_be_disabled(project, monkeypatch):
    tmp_path, _ = project
    monkeypatch.setenv("AIFACTORY_INTAKE_AUTO_HANDOFF", "off")
    req = FromIssueRequest(
        project_id="p",
        payload={
            "number": 31,
            "title": "x",
            "body": "y",
            "labels": [{"name": "factory:low"}],
        },
    )
    res = await create_from_issue(req)
    meta = _task_metadata(tmp_path, res["spec_id"])
    assert not meta.get("auto_handover_tfactory")


# ── parallel control: label -> task_metadata round-trip ────────────────────


async def _ingest(labels: list[str]) -> tuple:
    """Ingest an issue carrying ``labels``; return (result, spec_id)."""
    res = await create_from_issue(
        FromIssueRequest(
            project_id="p",
            payload={
                "number": 77,
                "title": "Parallel me",
                "body": "several independent files",
                "labels": [{"name": n} for n in labels],
            },
        )
    )
    return res, res["spec_id"]


@pytest.fixture(autouse=True)
def _no_ambient_parallel_env(monkeypatch):
    monkeypatch.delenv("AIFACTORY_INTAKE_PARALLEL", raising=False)
    monkeypatch.delenv("AIFACTORY_INTAKE_WORKERS", raising=False)


async def test_parallel_label_reaches_task_metadata(project):
    tmp_path, _ = project
    res, spec_id = await _ingest(["factory:medium", "factory:parallel"])
    assert res["execution"]["parallel"] is True
    # The payoff: the agent service reads THIS file back when it starts the
    # build, so the harness actually runs concurrently.
    assert _task_metadata(tmp_path, spec_id)["parallel"] is True


async def test_workers_label_reaches_task_metadata(project):
    tmp_path, _ = project
    _, spec_id = await _ingest(["factory:parallel", "factory:workers=4"])
    meta = _task_metadata(tmp_path, spec_id)
    assert meta["parallel"] is True
    assert meta["workers"] == 4


async def test_unlabelled_intake_stays_serial(project):
    tmp_path, _ = project
    res, spec_id = await _ingest(["factory:medium"])
    assert res["execution"]["parallel"] is False
    meta = _task_metadata(tmp_path, spec_id)
    assert meta["parallel"] is False
    assert "workers" not in meta


async def test_serial_label_overrides_deployment_default(project, monkeypatch):
    tmp_path, _ = project
    monkeypatch.setenv("AIFACTORY_INTAKE_PARALLEL", "true")
    _, spec_id = await _ingest(["factory:serial"])
    assert _task_metadata(tmp_path, spec_id)["parallel"] is False


async def test_deployment_default_applies_when_unlabelled(project, monkeypatch):
    tmp_path, _ = project
    monkeypatch.setenv("AIFACTORY_INTAKE_PARALLEL", "1")
    _, spec_id = await _ingest(["factory:medium"])
    assert _task_metadata(tmp_path, spec_id)["parallel"] is True


async def test_payload_without_number_falls_back_to_request_issue_number(project):
    """A caller sending BOTH a pre-fetched payload and the number it fetched it
    by keeps the number (#1418).

    The dropped number is not a cosmetic loss: the spec is then written with no
    ``provenance.issue_number``, the completion event correlates on the
    synthetic ``af-<spec_id>`` key, and the build's whole token spend lands on a
    work item the cockpit's cost rollup never reads.
    """
    tmp_path, _ = project
    req = FromIssueRequest(
        project_id="p",
        issue_number=561,
        payload={
            "title": "Tiny fix",
            "body": "do the thing",
            "labels": [{"name": "factory:low"}],
        },
    )
    res = await create_from_issue(req)
    assert res["issue_number"] == 561
    reqs = _requirements(tmp_path, res["spec_id"])
    assert reqs["githubIssue"]["number"] == 561
    assert reqs["provenance"]["issue_number"] == 561


async def test_payload_number_wins_over_request_issue_number(project):
    """The payload is the fetched issue; the request field only fills a gap."""
    tmp_path, _ = project
    req = FromIssueRequest(
        project_id="p",
        issue_number=999,
        payload={"number": 11, "title": "t", "labels": [{"name": "factory:low"}]},
    )
    res = await create_from_issue(req)
    assert res["issue_number"] == 11
    assert _requirements(tmp_path, res["spec_id"])["provenance"]["issue_number"] == 11


async def test_no_issue_number_anywhere_stays_absent(project):
    """A card with no upstream issue records no number — nothing is fabricated.

    The synthetic correlation key is the honest answer here; an invented number
    would collide with a real issue.
    """
    tmp_path, _ = project
    req = FromIssueRequest(
        project_id="p",
        payload={"title": "board card", "labels": [{"name": "factory:low"}]},
    )
    res = await create_from_issue(req)
    assert res["issue_number"] is None
    reqs = _requirements(tmp_path, res["spec_id"])
    assert reqs["githubIssue"]["number"] is None
    assert "issue_number" not in reqs.get("provenance", {})
