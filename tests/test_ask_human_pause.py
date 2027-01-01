"""The runner publishes a question only after checkpoint and transport succeed."""

import asyncio
import importlib
import json
import shutil
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import progress
import pytest
from agents import coder, inbox, parallel_integration
from agents.parallel_integration import _write_merged_question
from agents.parallel_runner import SubtaskResult, run_parallel_phase
from agents.questions import (
    QuestionCheckpointError,
    QuestionPause,
    answered_by_step,
    create_question,
    list_questions,
    question_run_id,
    stamp_question,
    start_question_run,
    update_question,
    write_question,
)
from core import artifact_store, workspace_fetch
from implementation_plan.subtask import Subtask
from prompts_pkg.prompt_generator import generate_subtask_prompt
from ui import BuildState


def _question(spec_dir: Path) -> str:
    run_id = start_question_run(spec_dir)
    return write_question(
        spec_dir, question="Which format?", run_id=run_id, asked_by_model="claude"
    )["id"]


def _status():
    states = []
    return SimpleNamespace(states=states, update=lambda *, state: states.append(state))


@pytest.fixture(autouse=True)
def clean_run_env(monkeypatch):
    monkeypatch.delenv("AIFACTORY_ATTEMPT_ID", raising=False)
    monkeypatch.delenv("WORKSPACE_URI", raising=False)


@pytest.mark.parametrize("attempt_id", ["a" * 32, "A" * 32, None])
def test_start_question_run_uses_only_valid_attempt_id(
    tmp_path, monkeypatch, attempt_id
):
    if attempt_id is not None:
        monkeypatch.setenv("AIFACTORY_ATTEMPT_ID", attempt_id)
    run_id = start_question_run(tmp_path)
    assert question_run_id(tmp_path) == run_id
    if attempt_id == "a" * 32:
        assert run_id == attempt_id
    else:
        assert len(run_id) == 32
        assert all(char in "0123456789abcdef" for char in run_id)
        assert start_question_run(tmp_path) != run_id


def test_local_pause_copies_only_question_json_after_checkpoint(tmp_path, monkeypatch):
    spec_dir = tmp_path / "work" / "spec"
    source = tmp_path / "source"
    source.mkdir()
    qid = _question(spec_dir)
    (source / "review_state.json").write_text('{"approved": true, "approved_by": "x"}')
    (spec_dir / "review_state.json").write_text(
        '{"approved": false, "approved_by": "forged"}'
    )
    (spec_dir / "implementation_plan.json").write_text(
        json.dumps({"phases": [{"subtasks": [{"id": "1", "status": "in_progress"}]}]})
    )
    calls = []
    monkeypatch.setattr(
        coder, "_checkpoint_question_branch", lambda *_: calls.append("checkpoint")
    )
    monkeypatch.setattr(coder, "sync_plan_to_source", lambda *_: True)
    status = _status()
    coder._pause_for_question(tmp_path, spec_dir, source, status)
    assert status.states[-1] == BuildState.PAUSED
    assert calls == ["checkpoint"]
    assert [q["id"] for q in list_questions(source)] == [qid]
    assert not (source / "questions" / ".lock").exists()
    assert not (source / "questions" / ".budget.json").exists()
    assert not (source / ".question_run_id").exists()
    assert json.loads((source / "review_state.json").read_text()) == {
        "approved": True,
        "approved_by": "x",
        "reason": "needs_input",
        "qid": qid,
    }
    assert (
        json.loads((spec_dir / "implementation_plan.json").read_text())["reviewReason"]
        == "needs_input"
    )
    assert (
        json.loads((spec_dir / "implementation_plan.json").read_text())["phases"][0][
            "subtasks"
        ][0]["status"]
        == "pending"
    )


def test_failed_packed_transfer_never_publishes_pause(tmp_path, monkeypatch):
    spec_dir = tmp_path / "work" / "spec"
    _question(spec_dir)
    monkeypatch.setenv("WORKSPACE_URI", "s3://packed/work")
    monkeypatch.setattr(coder, "_checkpoint_question_branch", lambda *_: None)
    monkeypatch.setattr(workspace_fetch, "push_questions", lambda *_: False)
    status = _status()
    with pytest.raises(RuntimeError, match="question transfer failed"):
        coder._pause_for_question(tmp_path, spec_dir, None, status)
    assert status.states[-1] == BuildState.ERROR
    assert not (spec_dir / "review_state.json").exists()
    assert not (spec_dir / "implementation_plan.json").exists()


def test_old_question_does_not_trigger_pause(tmp_path):
    _question(tmp_path)
    start_question_run(tmp_path)
    assert coder._open_run_questions(tmp_path) == []


def test_open_run_questions_skips_invalid_files(tmp_path: Path) -> None:
    spec_dir = tmp_path / "work" / "spec"
    assert coder._open_run_questions(spec_dir) == []
    qid = _question(spec_dir)
    directory = spec_dir / "questions"
    valid = (directory / f"{qid}.json").read_text(encoding="utf-8")
    (directory / "q-000000000001.json").write_text("{", encoding="utf-8")
    (directory / "q-000000000002.json").write_text("[]", encoding="utf-8")
    (directory / "q-000000000003.json").mkdir()
    (directory / "q-000000000004.json").symlink_to(f"{qid}.json")
    (directory / "q-00000000000A.json").write_text(valid, encoding="utf-8")

    assert coder._open_run_questions(spec_dir) == [json.loads(valid)]


@pytest.mark.parametrize("failure", ["conflict", "sync"])
def test_local_pause_failure_rolls_back_created_questions(
    tmp_path, monkeypatch, failure
):
    spec_dir = tmp_path / "work" / "spec"
    source = tmp_path / "source"
    source.mkdir()
    _question(spec_dir)
    run_id = question_run_id(spec_dir)
    write_question(
        spec_dir, question="Another question?", run_id=run_id, asked_by_model="claude"
    )
    monkeypatch.setattr(coder, "_checkpoint_question_branch", lambda *_: None)
    monkeypatch.setattr(coder, "sync_plan_to_source", lambda *_: False)
    records = list_questions(spec_dir)
    existing = []
    if failure == "conflict":
        # The first record transfers before the second hits a conflicting id.
        existing = [{**records[-1], "question": "Existing question"}]
        assert create_question(source, existing[0])
    status = _status()
    message = "question already exists" if failure == "conflict" else "plan sync failed"
    with pytest.raises(RuntimeError, match=message):
        coder._pause_for_question(tmp_path, spec_dir, source, status)
    assert status.states[-1] == BuildState.ERROR
    assert list_questions(source) == existing
    assert not (source / "review_state.json").exists()


def test_create_question_accepts_identical_records_without_owning_them(tmp_path):
    _question(tmp_path)
    record = list_questions(tmp_path)[0]
    created = []
    assert create_question(tmp_path, record, created=created)
    assert not create_question(tmp_path, {**record, "question": "Different?"})
    assert created == []
    assert list((tmp_path / "questions").glob(f".{record['id']}*")) == []
    assert list_questions(tmp_path) == [record]


def test_parallel_merge_writes_the_question_record(tmp_path):
    _question(tmp_path / "worker")
    record = list_questions(tmp_path / "worker")[0]
    _write_merged_question(tmp_path / "parent", record)
    assert list_questions(tmp_path / "parent") == [record]


def test_packed_pause_pushes_question_before_status(tmp_path, monkeypatch):
    spec_dir = tmp_path / "spec"
    qid = _question(spec_dir)
    monkeypatch.setenv("WORKSPACE_URI", "s3://packed/work")
    calls = []
    monkeypatch.setattr(
        coder, "_checkpoint_question_branch", lambda *_: calls.append("checkpoint")
    )

    def transferred(*_args):
        assert not (spec_dir / "review_state.json").exists()
        calls.append("transfer")
        return True

    monkeypatch.setattr(workspace_fetch, "push_questions", transferred)
    status = _status()
    coder._pause_for_question(tmp_path, spec_dir, None, status)
    assert status.states[-1] == BuildState.PAUSED
    assert calls == ["checkpoint", "transfer"]
    assert json.loads((spec_dir / "review_state.json").read_text())["qid"] == qid


@pytest.mark.parametrize(
    "invalid", ["extra_key", "run_id", "status", "budget", "id", "size"]
)
def test_packed_question_transport_contains_only_records(
    tmp_path, monkeypatch, invalid
):
    spec_dir = tmp_path / "work"
    _question(spec_dir)
    old = list_questions(spec_dir)[0]
    qid = _question(spec_dir)
    run_id = question_run_id(spec_dir)
    answered = write_question(
        spec_dir, question="Already answered?", run_id=run_id, asked_by_model="claude"
    )
    update_question(
        spec_dir, answered["id"], expected_status="open", changes={"status": "answered"}
    )
    record = next(q for q in list_questions(spec_dir) if q["id"] == qid)
    blobs = {}

    class Store:
        def put_bytes(self, key, data, *_args, **_kwargs):
            blobs[key] = data

        def get_bytes(self, key, *, max_bytes):
            assert max_bytes == 64 * 1024
            return blobs[key]

    monkeypatch.setattr(artifact_store, "ArtifactStore", Store)
    assert workspace_fetch.push_questions(spec_dir, "001-x", run_id)
    assert len(blobs) == 1
    assert b".budget.json" not in next(iter(blobs.values()))
    before = set(tmp_path.rglob("*"))
    assert workspace_fetch.fetch_questions("001-x", run_id) == [record]
    invalid_records = {
        "extra_key": [{**record, "answer": "unexpected"}],
        "run_id": [old],
        "status": [{**record, "status": "answered"}],
        "budget": [record] * 4,
        "id": [{**record, "id": "../escape"}],
        "size": [{**record, "question": "x" * (64 * 1024)}],
    }
    key = next(iter(blobs))
    blobs[key] = json.dumps(invalid_records[invalid]).encode()
    with pytest.raises(ValueError, match="invalid question transfer"):
        workspace_fetch.fetch_questions("001-x", run_id)
    assert set(tmp_path.rglob("*")) == before


def _mock_checkpoint_git(
    monkeypatch: pytest.MonkeyPatch,
    *,
    dirty: bool = False,
    prestaged: bool = False,
    push_rc: int = 0,
) -> list[tuple[list[str], bytes | None]]:
    from collections.abc import Iterator  # noqa: PLC0415 - checkpoint mock only

    calls: list[tuple[list[str], bytes | None]] = []

    def fake_run(args: list[str], **kwargs: object) -> SimpleNamespace:
        data = kwargs.get("input")
        assert data is None or isinstance(data, bytes)
        calls.append((args, data))
        returncode = 0
        stdout = ""
        if args[1:3] == ["branch", "--show-current"]:
            stdout = "aifactory/001-x\n"
        elif args[1:3] == ["remote", "get-url"]:
            stdout = "https://example.invalid/repo"
        elif args[1:3] == ["ls-files", "--others"]:
            stdout = ".env\0.aifactory/specs/x\0.aifactory-allowlist\0"
            if dirty:
                stdout += "code.py\0"
        elif args[1:] == [
            "diff",
            "--no-ext-diff",
            "--no-textconv",
            "--cached",
            "--quiet",
        ]:
            returncode = int(dirty)
        elif prestaged and args[1:] == [
            "diff",
            "--no-ext-diff",
            "--no-textconv",
            "--cached",
            "--name-only",
        ]:
            stdout = ".env\n"
        elif args[1] == "push":
            returncode = push_rc
        return SimpleNamespace(returncode=returncode, stdout=stdout, stderr="")

    @contextmanager
    def fake_auth(url: str) -> Iterator[tuple[str, dict[str, str]]]:
        yield url, {}

    monkeypatch.setattr(coder.subprocess, "run", fake_run)
    monkeypatch.setattr(coder, "authed_push_url", fake_auth)
    monkeypatch.setattr(coder, "lfs_upload", lambda *_: None)
    monkeypatch.setattr(coder, "scan_files", lambda *_: [])
    return calls


@pytest.mark.parametrize("dirty", [False, True])
def test_checkpoint_stages_only_code_and_handles_nothing_to_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, dirty: bool
) -> None:
    recorded = _mock_checkpoint_git(monkeypatch, dirty=dirty, prestaged=dirty)
    coder._checkpoint_question_branch(tmp_path, "001-x", "q-123456789abc")
    tracked = [
        "git",
        "add",
        "-u",
        "--",
        ".",
        ":(top,exclude).aifactory",
        ":(top,exclude).aifactory-allowlist",
    ]
    untracked = ["git", "ls-files", "--others", "--exclude-standard", "-z"]
    staging: list[tuple[list[str], bytes | None]] = [(tracked, None), (untracked, None)]
    if dirty:
        staging.append(
            (["git", "update-index", "--add", "-z", "--stdin"], b"code.py\0")
        )
    assert [
        (args, data)
        for args, data in recorded
        if args[1] in {"add", "ls-files", "update-index"}
    ] == staging
    calls = [args for args, _ in recorded]
    if dirty:
        assert calls.index(["git", "reset", "-q"]) < calls.index(tracked)
    else:
        assert ["git", "reset", "-q"] not in calls
    assert (
        ["git", "commit", "-m", "wip: paused for question q-123456789abc"] in calls
    ) == dirty
    assert (
        [
            "git",
            "commit",
            "--allow-empty",
            "-m",
            "wip: paused for question q-123456789abc",
        ]
        in calls
    ) != dirty
    assert any(args[1] == "push" for args in calls)


def test_git_push_failure_leaves_plan_and_review_state_unchanged(tmp_path, monkeypatch):
    spec_dir = tmp_path / "work" / "001-x"
    source = tmp_path / "source"
    source.mkdir()
    _question(spec_dir)
    plan = '{"status": "in_progress"}'
    review = '{"approved": true}'
    for directory in (spec_dir, source):
        (directory / "implementation_plan.json").write_text(plan)
        (directory / "review_state.json").write_text(review)
    calls = _mock_checkpoint_git(monkeypatch, push_rc=1)
    status = _status()
    with pytest.raises(RuntimeError, match="checkpoint push failed"):
        coder._pause_for_question(tmp_path, spec_dir, source, status)
    assert any(args[1] == "push" for args, _ in calls)
    assert status.states[-1] == BuildState.ERROR
    for directory in (spec_dir, source):
        assert (directory / "implementation_plan.json").read_text() == plan
        assert (directory / "review_state.json").read_text() == review
    assert list_questions(source) == []


def test_checkpoint_refuses_detected_secret_before_push(tmp_path, monkeypatch):
    calls = []

    def fake_run(args, **_kwargs):
        calls.append(args)
        output = ""
        if args[1] == "branch":
            output = "aifactory/001-x"
        elif args[1:] == [
            "diff",
            "--no-ext-diff",
            "--no-textconv",
            "--cached",
            "--name-only",
            "-z",
        ]:
            output = "code.py\0"
        return SimpleNamespace(returncode=0, stdout=output, stderr="")

    monkeypatch.setattr(coder.subprocess, "run", fake_run)
    monkeypatch.setattr(coder, "scan_files", lambda *_: [object()])
    with pytest.raises(RuntimeError, match="containing secrets"):
        coder._checkpoint_question_branch(tmp_path, "001-x", "q-123456789abc")
    assert not any(args[1] in {"commit", "push"} for args in calls)


@pytest.mark.parametrize("result", ["needs_input", None])
def test_build_command_returns_before_qa_and_finalize(tmp_path, monkeypatch, result):
    import agent
    import qa_loop
    from cli import build_commands

    spec_dir = tmp_path / "spec"
    spec_dir.mkdir()
    (spec_dir / "spec.md").write_text("test")

    async def pause(**_kwargs):
        if result is None:
            (spec_dir / "implementation_plan.json").write_text(
                json.dumps({"status": "human_review", "reviewReason": "needs_input"})
            )
        return result

    monkeypatch.setenv("AIFACTORY_AUTH_PREFLIGHT", "off")
    monkeypatch.setattr(agent, "run_autonomous_agent", pause)
    monkeypatch.setattr(build_commands, "_record_git_baseline_early", lambda *_: None)
    monkeypatch.setattr(
        build_commands.RunGates,
        "capture",
        lambda *_: SimpleNamespace(requires_review=False),
    )
    monkeypatch.setattr(
        build_commands,
        "ReviewState",
        SimpleNamespace(
            load=lambda *_: SimpleNamespace(
                is_approval_valid=lambda *_: True, approved_by="test"
            )
        ),
    )
    monkeypatch.setattr(build_commands, "get_existing_build_worktree", lambda *_: None)
    monkeypatch.setattr(
        build_commands,
        "choose_workspace",
        lambda *_a, **_kw: build_commands.WorkspaceMode.ISOLATED,
    )
    monkeypatch.setattr(
        build_commands,
        "setup_workspace",
        lambda *_a, **_kw: (tmp_path, object(), spec_dir),
    )
    monkeypatch.setattr(build_commands, "build_is_silent_noop", lambda *_: False)
    monkeypatch.setattr(build_commands, "handle_workspace_choice", MagicMock())
    monkeypatch.setattr("cli.utils.validate_environment", lambda *_: True)
    monkeypatch.setattr("cli.utils.print_banner", lambda: None)
    qa = MagicMock(return_value=False)
    finalize = MagicMock()
    monkeypatch.setattr(qa_loop, "should_run_qa", qa)
    monkeypatch.setattr(build_commands, "finalize_workspace", finalize)
    build_commands.handle_build_command(
        project_dir=tmp_path,
        spec_dir=spec_dir,
        model="claude-sonnet-4-5",
        max_iterations=1,
        verbose=False,
        force_isolated=True,
        force_direct=False,
        auto_continue=True,
        skip_qa=False,
        force_bypass_approval=False,
    )
    if result == "needs_input":
        qa.assert_not_called()
        finalize.assert_not_called()
    else:
        qa.assert_called_once()
        finalize.assert_called_once()


async def test_parallel_checkpoint_error_is_not_a_serial_fallback():
    async def failed_worker(_subtask, *, index):
        raise QuestionCheckpointError("checkpoint failed")

    async def merge(_subtask, _result):
        pytest.fail("failed worker must never merge")

    async def complete(_subtask):
        pytest.fail("failed worker must never complete")

    with pytest.raises(QuestionCheckpointError):
        await run_parallel_phase(
            [Subtask(id="1", description="test", files_to_create=["test.py"])],
            workers=1,
            run_subtask=failed_worker,
            merge_subtask=merge,
            mark_complete=complete,
        )


async def test_parallel_workers_raise_pause_after_all_question_merges():
    merged = []

    async def worker(subtask, *, index):
        return SubtaskResult(
            subtask_id=subtask.id,
            success=True,
            detail={"question": {"id": subtask.id}},
        )

    async def merge(subtask, _result):
        merged.append(subtask.id)
        return True

    async def complete(_subtask):
        pytest.fail("question worker must not complete its subtask")

    tasks = [
        Subtask(id=ident, description=ident, files_to_create=[f"{ident}.py"])
        for ident in ("1", "2")
    ]
    with pytest.raises(QuestionPause):
        await run_parallel_phase(
            tasks,
            workers=2,
            run_subtask=worker,
            merge_subtask=merge,
            mark_complete=complete,
        )
    assert merged == ["1", "2"]


@pytest.fixture
def coder_run(tmp_path, monkeypatch):
    spec_dir = tmp_path / "work" / "001-x"
    spec_dir.mkdir(parents=True)
    (spec_dir / "spec.md").write_text("# Feature\n")
    source = tmp_path / "source"
    source.mkdir()
    client = MagicMock()
    patchers = {
        "create_client": MagicMock(return_value=client),
        "run_session_guarded": AsyncMock(return_value=("complete", "", {})),
        "post_session_processing": AsyncMock(return_value=True),
        "check_git_metadata": MagicMock(),
        "_injection_scan_blocks": MagicMock(return_value=False),
        "_run_trailing_gates_if_build_complete": AsyncMock(),
        "_emit_build_report": MagicMock(),
        "get_graphiti_context": AsyncMock(return_value=""),
        "RecoveryManager": MagicMock(
            return_value=MagicMock(get_attempt_count=MagicMock(return_value=0))
        ),
        "StatusManager": MagicMock(),
        "emit_phase": MagicMock(),
        "get_task_logger": MagicMock(return_value=None),
        "debug_memory_system_status": MagicMock(),
        "record_turn": MagicMock(return_value={}),
        "charge_tokens": MagicMock(),
        "CompactionDetector": MagicMock(),
        "build_operational_context": MagicMock(return_value=""),
        "drain_inbox": MagicMock(return_value=[]),
        "is_first_run": MagicMock(return_value=False),
        "is_build_complete": MagicMock(return_value=False),
        "print_build_complete_banner": MagicMock(),
        "print_progress_summary": MagicMock(),
        "print_session_header": MagicMock(),
        "count_subtasks": MagicMock(return_value=(0, 1)),
        "count_subtasks_detailed": MagicMock(
            return_value={"completed": 0, "total": 1, "in_progress": 0}
        ),
        "get_next_subtask": MagicMock(return_value={"id": "1"}),
        "get_latest_commit": MagicMock(return_value="abc"),
        "get_commit_count": MagicMock(return_value=0),
        "generate_subtask_prompt": MagicMock(return_value="prompt"),
        "load_subtask_context": MagicMock(return_value={}),
    }
    monkeypatch.setenv("AIFACTORY_SOLO_MODE", "false")
    monkeypatch.setattr(
        "run_gates.get_phase_model", lambda *_a, **_kw: "claude-sonnet-4-5"
    )
    monkeypatch.setattr("run_gates.get_phase_thinking_budget", lambda *_a, **_kw: None)
    for name, replacement in patchers.items():
        monkeypatch.setattr(coder, name, replacement)

    async def run(max_iterations=1, **kwargs):
        return await coder.run_autonomous_agent(
            project_dir=spec_dir.parent,
            spec_dir=spec_dir,
            source_spec_dir=source,
            model="claude-sonnet-4-5",
            max_iterations=max_iterations,
            **kwargs,
        )

    return run, spec_dir, source


async def test_serial_coder_charges_asking_turn_and_pauses_before_processing(
    coder_run, monkeypatch
):
    run, spec_dir, source = coder_run
    usage = {"input_tokens": 25}

    async def ask(*_args, **_kwargs):
        write_question(
            spec_dir,
            question="Which format?",
            run_id=question_run_id(spec_dir),
            asked_by_model="claude",
        )
        return "continue", "", {"usage": usage}

    def pause(*_args):
        coder.charge_tokens.assert_called_once_with(spec_dir, usage)
        coder.record_turn.assert_called_once()

    pause = MagicMock(side_effect=pause)
    monkeypatch.setattr(coder, "run_session_guarded", ask)
    monkeypatch.setattr(coder, "_pause_for_question", pause)
    assert await run() == "needs_input"
    pause.assert_called_once_with(
        spec_dir.parent, spec_dir, source, coder.StatusManager.return_value
    )
    coder.post_session_processing.assert_not_called()


@pytest.mark.parametrize("packed", [False, True])
async def test_coder_reuses_question_run_only_when_requested(
    coder_run, monkeypatch, packed
):
    run, spec_dir, source = coder_run
    _question(source)
    (source / "questions" / "q-0123456789ab.json").write_text("corrupt")
    (source / "questions" / "other.json").write_text("ignored")
    (source / "questions" / "q-1123456789ab.json").mkdir()
    if packed:
        monkeypatch.setenv("WORKSPACE_URI", "s3://packed/work")
    existing = start_question_run(spec_dir)
    assert await run(reuse_question_run=True) is None
    assert question_run_id(spec_dir) == existing
    assert await run() is None
    assert question_run_id(spec_dir) != existing
    counts = [
        call.kwargs["prior_task_count"] for call in coder.create_client.call_args_list
    ]
    assert counts == [
        None if packed else 2,
        None if packed else 2,
    ]


@pytest.mark.parametrize("metadata_fails", [False, True])
async def test_parallel_coder_detects_shared_question_without_pause_exception(
    coder_run, monkeypatch, metadata_fails
):
    run, spec_dir, _source = coder_run

    async def failed_worker(**_kwargs):
        write_question(
            spec_dir,
            question="Which format?",
            run_id=question_run_id(spec_dir),
            asked_by_model="claude",
        )
        return False

    monkeypatch.setattr(coder, "_maybe_run_parallel_phase", failed_worker)
    pause = MagicMock()
    monkeypatch.setattr(coder, "_pause_for_question", pause)
    if metadata_fails:
        coder.check_git_metadata.side_effect = RuntimeError("metadata changed")
        with pytest.raises(RuntimeError, match="metadata changed"):
            await run(parallel=True)
        assert (
            coder.StatusManager.return_value.update.call_args.kwargs["state"]
            == BuildState.ERROR
        )
        pause.assert_not_called()
    else:
        assert await run(parallel=True) == "needs_input"
        coder.check_git_metadata.assert_called_once_with(spec_dir.parent)
        pause.assert_called_once()
    coder.run_session_guarded.assert_not_called()


@pytest.fixture
def codex_run(coder_run, monkeypatch):
    """A serial Codex coder with the real prompt builders; it leaves ``request``."""
    run, spec_dir, _source = coder_run
    prompts = []
    request = spec_dir / "ask_human.json"

    async def session(_client, prompt, *_args, **_kwargs):
        prompts.append(prompt)
        assert not request.exists()
        request.write_text(session.content)
        return "continue", "", {}

    session.content = '{"question": "Which format?"}'
    monkeypatch.setattr("run_gates.get_phase_model", lambda *_a, **_kw: "gpt-5.3-codex")
    monkeypatch.setattr(coder, "get_provider", MagicMock())
    monkeypatch.setattr(coder, "_can_ask_human", lambda *_: True)
    monkeypatch.setattr(coder, "generate_subtask_prompt", generate_subtask_prompt)
    monkeypatch.setattr(coder, "_pause_for_question", MagicMock())
    monkeypatch.setattr(coder, "run_session_guarded", session)
    return SimpleNamespace(
        run=run, spec_dir=spec_dir, prompts=prompts, request=request, session=session
    )


@pytest.mark.parametrize("solo", [False, True])
async def test_codex_coder_asks_through_the_request_file(codex_run, monkeypatch, solo):
    if solo:
        monkeypatch.setenv("AIFACTORY_SOLO_MODE", "true")
        coder.is_first_run.return_value = True
    codex_run.request.write_text('{"question": "Left over?"}')
    assert await codex_run.run() == "needs_input"
    (prompt,) = codex_run.prompts
    assert "`./001-x/ask_human.json`" in prompt
    assert "`ask_human` tool" not in prompt
    (record,) = list_questions(codex_run.spec_dir)
    assert record["question"] == "Which format?"
    assert record["asked_by_model"] == "gpt-5.3-codex"
    assert not codex_run.request.exists()
    coder.post_session_processing.assert_not_called()


async def test_refused_request_is_explained_in_the_next_prompt(codex_run):
    codex_run.session.content = '{"question": "Ok?", "status": "answered"}'
    assert await codex_run.run(max_iterations=2) == "max_iterations"
    first, second = codex_run.prompts
    assert "was not recorded" not in first
    assert second.startswith("Your question was not recorded: ")
    assert list_questions(codex_run.spec_dir) == []


async def test_claude_coder_is_not_offered_the_request_file(codex_run, monkeypatch):
    prompts = []

    async def session(_client, prompt, *_args, **_kwargs):
        prompts.append(prompt)
        return "continue", "", {}

    monkeypatch.setattr(
        "run_gates.get_phase_model", lambda *_a, **_kw: "claude-sonnet-4-5"
    )
    monkeypatch.setattr(coder, "run_session_guarded", session)
    codex_run.request.write_text('{"question": "Left over?"}')
    assert await codex_run.run() == "max_iterations"
    assert "`ask_human` tool" in prompts[0]
    assert "ask_human.json" not in prompts[0]
    assert codex_run.request.exists()
    assert list_questions(codex_run.spec_dir) == []


async def test_refusal_stays_out_of_a_following_claude_prompt(codex_run, monkeypatch):
    models = iter(["gpt-5.3-codex", "claude-sonnet-4-5"])
    monkeypatch.setattr("run_gates.get_phase_model", lambda *_a, **_kw: next(models))

    async def session(_client, prompt, *_args, **_kwargs):
        codex_run.prompts.append(prompt)
        codex_run.request.write_text("{}")
        return "continue", "", {}

    monkeypatch.setattr(coder, "run_session_guarded", session)
    assert await codex_run.run(max_iterations=2) == "max_iterations"
    _first, second = codex_run.prompts
    assert "`ask_human` tool" in second
    assert "was not recorded" not in second


async def test_parallel_wave_leaves_the_parent_request_file(codex_run, monkeypatch):
    monkeypatch.setattr(
        coder, "_maybe_run_parallel_phase", AsyncMock(return_value=True)
    )
    codex_run.request.write_text("left over")
    await codex_run.run(parallel=True)
    coder._maybe_run_parallel_phase.assert_awaited_once()
    assert codex_run.prompts == []
    assert codex_run.request.read_text() == "left over"


def _answer(spec_dir: Path, qid: str, **fields: str) -> None:
    """What the web server leaves behind for one answered question."""
    answer_id = f"a-{qid[2:]}"
    record = update_question(
        spec_dir,
        qid,
        expected_status="open",
        changes={
            "status": "answered",
            "delivery": "inboxed",
            "answer_id": answer_id,
            **fields,
        },
    )
    assert record is not None
    reply = fields.get("answer") or f"Decision: {fields['decision']}"
    inbox = spec_dir / "inbox" / "agent.json"
    messages = json.loads(inbox.read_text()) if inbox.exists() else []
    messages.append(
        {
            "from": "person",
            "text": f"Question {qid}: {record['question']}\n\n{reply}",
            "read": False,
            "qid": qid,
            "answer_id": answer_id,
        }
    )
    inbox.parent.mkdir(exist_ok=True)
    inbox.write_text(json.dumps(messages))


@pytest.fixture
def wave_run(coder_run, tmp_path, monkeypatch):
    """Two Claude workers of one wave, with the real coder loop around them."""
    run, spec_dir, _source = coder_run
    prompts: list[tuple[str, str]] = []
    children: dict[str, Path] = {}

    def create_worktree(name):
        children[name] = tmp_path / "children" / name
        children[name].mkdir(parents=True, exist_ok=True)
        return SimpleNamespace(path=children[name])

    manager = MagicMock()
    manager.create_worktree.side_effect = create_worktree
    worktree = importlib.import_module("core.worktree")
    monkeypatch.setattr(worktree, "WorktreeManager", MagicMock(return_value=manager))
    monkeypatch.setattr(worktree, "commit_artifact_gitignore", MagicMock())
    for name in ("create_client", "record_identity", "check_git_metadata"):
        monkeypatch.setattr(parallel_integration, name, MagicMock())
    for name in ("get_graphiti_context", "_capture_memory"):
        monkeypatch.setattr(parallel_integration, name, AsyncMock(return_value=""))

    def complete(ident):
        path = spec_dir / "implementation_plan.json"
        plan = json.loads(path.read_text())
        for subtask in plan["phases"][0]["subtasks"]:
            if subtask["id"] == ident:
                subtask["status"] = "completed"
        path.write_text(json.dumps(plan))
        shutil.copy(path, _source / path.name)

    async def mark_complete(subtask, **_kwargs):
        complete(subtask.id)
        return True

    async def post_session(**kwargs):
        if kwargs["subtask_id"] in wave.fail:
            return False
        complete(kwargs["subtask_id"])
        return True

    monkeypatch.setattr(parallel_integration, "gated_mark_complete", mark_complete)
    monkeypatch.setattr(coder, "post_session_processing", post_session)
    monkeypatch.setattr(coder, "_checkpoint_question_branch", MagicMock())
    monkeypatch.setattr(coder, "generate_subtask_prompt", generate_subtask_prompt)
    (spec_dir / "implementation_plan.json").write_text(
        json.dumps(
            {
                "feature": "f",
                "phases": [
                    {
                        "phase": 1,
                        "name": "Build",
                        "parallel_safe": True,
                        "subtasks": [
                            {
                                "id": ident,
                                "description": ident,
                                "status": "pending",
                                "files_to_create": [f"{ident}.py"],
                            }
                            for ident in ("one", "two")
                        ],
                    }
                ],
            }
        )
    )

    (_source / "spec.md").write_text("# Feature\n")
    wave = SimpleNamespace(
        source=_source,
        spec_dir=spec_dir,
        prompts=prompts,
        asks={},
        waiting=None,
        fail=set(),
    )

    async def session(_client, prompt, child_spec, *_args, **_kwargs):
        ident = "one" if "**Subtask ID:** `one`" in prompt else "two"
        prompts.append((ident, prompt))
        questions = wave.asks.get(ident, [])
        if questions:
            # Both workers are inside their session before either one asks.
            await asyncio.wait_for(wave.waiting.wait(), 5)
        for question in questions:
            write_question(
                child_spec,
                question=question,
                run_id=question_run_id(spec_dir),
                asked_by_model="claude",
                budget_spec_dir=spec_dir,
            )
        return ("error" if ident in wave.fail else "continue"), "", {}

    monkeypatch.setattr(parallel_integration, "run_session_guarded", session)
    monkeypatch.setattr(coder, "run_session_guarded", session)

    async def ask(**asks):
        wave.asks, wave.waiting = asks, asyncio.Barrier(len(asks))
        coder.get_next_subtask.return_value = {"id": "one"}
        assert await run(parallel=True) == "needs_input"
        wave.asks = {}
        prompts.clear()
        return {record["question"]: record for record in list_questions(_source)}

    async def resume(**kwargs):
        # What setup_workspace does on the next run: a fresh copy of the source.
        shutil.rmtree(spec_dir)
        shutil.copytree(_source, spec_dir)
        monkeypatch.setattr(coder, "get_next_subtask", progress.get_next_subtask)
        monkeypatch.setattr(coder, "drain_inbox", inbox.drain_unread)
        prompts.clear()
        await run(**{"parallel": True, "max_iterations": 3} | kwargs)

    wave.ask, wave.resume = ask, resume
    return wave


def _prompts_of(wave, ident: str) -> list[str]:
    return [prompt for step, prompt in wave.prompts if step == ident]


def _answers_seen(wave) -> dict[str, list[str]]:
    """For each prompted step, whose answers any of its prompts held."""
    seen: dict[str, set[str]] = {}
    for step, prompt in wave.prompts:
        seen.setdefault(step, set()).update(
            ident for ident in ("one", "two") if f"A for Q {ident}?" in prompt
        )
    return {step: sorted(idents) for step, idents in seen.items()}


@pytest.mark.parametrize("order", [("Q one?", "Q two?"), ("Q two?", "Q one?")])
async def test_each_step_of_a_resumed_wave_gets_its_own_answer(wave_run, order):
    records = await wave_run.ask(one=["Q one?"], two=["Q two?"])
    for question in order:
        _answer(wave_run.source, records[question]["id"], answer=f"A for {question}")

    await wave_run.resume()

    assert _answers_seen(wave_run) == {"one": ["one"], "two": ["two"]}
    # Read in the source inbox too: the web server takes that as proof the
    # launch was accepted, also when only a wave ran.
    source_inbox = json.loads((wave_run.source / "inbox" / "agent.json").read_text())
    assert [message["read"] for message in source_inbox] == [True, True]


async def test_a_second_question_from_one_worker_is_kept(wave_run):
    records = await wave_run.ask(one=["Q one?", "Q more?"], two=["Q two?"])
    assert {q: r["subtask_id"] for q, r in records.items()} == {
        "Q one?": "one",
        "Q more?": "one",
        "Q two?": "two",
    }


async def test_a_retry_and_a_restart_get_the_same_answer_again(wave_run):
    records = await wave_run.ask(one=["Q one?"], two=["Q two?"])
    for question, record in records.items():
        _answer(wave_run.source, record["id"], answer=f"A for {question}")
    # Worker "two" fails: the serial loop redoes its step in the same run.
    wave_run.fail = {"two"}
    await wave_run.resume()
    assert len(_prompts_of(wave_run, "two")) > 1
    assert all("A for Q two?" in p for p in _prompts_of(wave_run, "two"))
    assert _answers_seen(wave_run) == {"one": ["one"], "two": ["two"]}

    # The job dies. The next one starts from what it left behind: step one is
    # done, and only step two runs, with its answer.
    wave_run.fail = set()
    await wave_run.resume()
    assert _answers_seen(wave_run) == {"two": ["two"]}


async def test_a_permission_decision_reaches_only_its_step(wave_run, monkeypatch):
    records = await wave_run.ask(one=["Q one?"], two=["Q two?"])
    _answer(wave_run.source, records["Q one?"]["id"], decision="approve")
    _answer(wave_run.source, records["Q two?"]["id"], decision="reject")
    for record in records.values():
        path = wave_run.source / "questions" / f"{record['id']}.json"
        path.write_text(
            json.dumps(json.loads(path.read_text()) | {"needs_approval": True})
        )
    await wave_run.resume()
    (one,), (two,) = (_prompts_of(wave_run, ident) for ident in ("one", "two"))
    assert "Decision: approve" in one and "Decision: reject" not in one
    assert "Decision: reject" in two and "Decision: approve" not in two


async def test_an_answer_without_a_step_still_arrives_through_the_inbox(wave_run):
    records = await wave_run.ask(one=["Q one?"], two=["Q two?"])
    for question, record in records.items():
        _answer(wave_run.source, record["id"], answer=f"A for {question}")
        path = wave_run.source / "questions" / f"{record['id']}.json"
        old = json.loads(path.read_text())
        del old["subtask_id"]
        path.write_text(json.dumps(old))
    await wave_run.resume()
    assert _answers_seen(wave_run)["one"] == ["one", "two"]


def test_a_suggestion_of_an_ended_run_is_not_passed_on(tmp_path):
    qid = _question(tmp_path)
    stamp_question(tmp_path, qid, "one")
    (tmp_path / "implementation_plan.json").write_text(
        json.dumps({"phases": [{"subtasks": [{"id": "one"}]}]})
    )
    _answer(tmp_path, qid, answer="CSV", channel="timeout")
    answers = answered_by_step(tmp_path)
    assert "Go on with your own suggestion: CSV" in answers.blocks["one"]
    assert answers.delivered == {qid}
    path = tmp_path / "questions" / f"{qid}.json"
    path.write_text(json.dumps(json.loads(path.read_text()) | {"delivery": "launched"}))
    retired = answered_by_step(tmp_path)
    assert (retired.blocks, retired.delivered) == ({}, {qid})


@pytest.mark.parametrize("key", ["subtasks", "chunks"])
async def test_serial_step_that_asked_after_completing_stays_pending(
    coder_run, monkeypatch, key
):
    run, spec_dir, source = coder_run
    plan = spec_dir / "implementation_plan.json"
    plan.write_text(json.dumps({"phases": [{key: [{"id": "1", "status": "pending"}]}]}))

    async def ask(*_args, **_kwargs):
        write_question(
            spec_dir,
            question="Which format?",
            run_id=question_run_id(spec_dir),
            asked_by_model="claude",
        )
        done = json.loads(plan.read_text())
        done["phases"][0][key][0]["status"] = "completed"
        plan.write_text(json.dumps(done))
        return "continue", "", {}

    monkeypatch.setattr(coder, "run_session_guarded", ask)
    monkeypatch.setattr(coder, "_checkpoint_question_branch", MagicMock())
    assert await run() == "needs_input"
    (record,) = list_questions(source)
    assert record["subtask_id"] == "1"
    saved = json.loads((source / "implementation_plan.json").read_text())
    assert saved["phases"][0][key][0]["status"] == "pending"


async def test_a_serial_session_without_a_step_names_none(coder_run, monkeypatch):
    run, spec_dir, source = coder_run
    coder.get_next_subtask.return_value = {"description": "no id"}

    async def ask(*_args, **_kwargs):
        qid = write_question(
            spec_dir,
            question="Which format?",
            run_id=question_run_id(spec_dir),
            asked_by_model="claude",
        )["id"]
        # The coder can write its spec directory.
        stamp = {"subtask_id": "another"}
        update_question(spec_dir, qid, expected_status="open", changes=stamp)
        return "continue", "", {}

    monkeypatch.setattr(coder, "run_session_guarded", ask)
    monkeypatch.setattr(coder, "_checkpoint_question_branch", MagicMock())
    assert await run() == "needs_input"
    (record,) = list_questions(source)
    assert "subtask_id" not in record


@pytest.mark.parametrize("known_at_start", [True, False])
async def test_an_answer_that_arrives_during_the_run_stays_with_its_step(
    wave_run, monkeypatch, known_at_start
):
    records = await wave_run.ask(one=["Q one?"], two=["Q two?"])
    late = "Q one?" if known_at_start else "Q two?"
    if known_at_start:
        # Recorded before the run starts, its inbox message only later.
        _answer(wave_run.source, records[late]["id"], answer=f"A for {late}")
        (wave_run.source / "inbox" / "agent.json").unlink()

    async def arrive(spec_dir, *_args):
        monkeypatch.setattr(coder, "get_graphiti_context", AsyncMock(return_value=""))
        qid = records[late]["id"]
        if known_at_start:
            message = {"text": f"A for {late}", "read": False, "qid": qid}
            (spec_dir / "inbox" / "agent.json").parent.mkdir(exist_ok=True)
            (spec_dir / "inbox" / "agent.json").write_text(json.dumps([message]))
        else:
            _answer(spec_dir, qid, answer=f"A for {late}")
        return ""

    monkeypatch.setattr(coder, "get_graphiti_context", arrive)
    await wave_run.resume(parallel=False)

    if known_at_start:
        assert _answers_seen(wave_run) == {"one": ["one"], "two": []}
        assert _prompts_of(wave_run, "one")[0].count(f"A for {late}") == 1
    else:
        assert _answers_seen(wave_run) == {"one": [], "two": ["two"]}


async def test_an_answer_that_arrives_between_two_waves_reaches_the_second(
    wave_run, monkeypatch
):
    plan = wave_run.source / "implementation_plan.json"
    data = json.loads((wave_run.spec_dir / "implementation_plan.json").read_text())
    data["phases"][0]["subtasks"][1]["depends_on"] = ["one"]
    plan.write_text(json.dumps(data))
    run_id = start_question_run(wave_run.source)
    qid = write_question(
        wave_run.source, question="Q two?", run_id=run_id, asked_by_model="claude"
    )["id"]
    stamp_question(wave_run.source, qid, "two")

    async def arrive(child_spec, *_args):
        if "__w__one" in str(child_spec):
            _answer(wave_run.spec_dir, qid, answer="A for Q two?")
        return ""

    monkeypatch.setattr(parallel_integration, "get_graphiti_context", arrive)
    await wave_run.resume()

    assert _answers_seen(wave_run) == {"one": [], "two": ["two"]}


@pytest.mark.parametrize("link", ["directory", "record", "lock"])
def test_stamping_writes_through_no_link(tmp_path, link):
    spec_dir, outside = tmp_path / "spec", tmp_path / "outside"
    qid = _question(spec_dir)
    questions = spec_dir / "questions"
    if link == "directory":
        questions.rename(outside)
        questions.symlink_to(outside)
    else:
        outside.mkdir()
        name = f"{qid}.json" if link == "record" else ".lock"
        if link == "record":
            (questions / name).rename(outside / name)
        else:
            (questions / name).unlink()
        (questions / name).symlink_to(outside / name)
    before = {path.name: path.read_bytes() for path in outside.iterdir()}
    with pytest.raises((OSError, ValueError)):
        stamp_question(spec_dir, qid, "one")
    assert {path.name: path.read_bytes() for path in outside.iterdir()} == before


def test_a_merged_question_is_not_written_through_a_linked_directory(tmp_path):
    source, spec_dir, outside = (tmp_path / name for name in ("a", "spec", "outside"))
    _question(source)
    (record,) = list_questions(source)
    spec_dir.mkdir()
    outside.mkdir()
    (spec_dir / "questions").symlink_to(outside)
    with pytest.raises(QuestionCheckpointError):
        _write_merged_question(spec_dir, record)
    assert list(outside.iterdir()) == []


async def test_a_record_lost_after_its_stamp_is_still_carried(tmp_path, monkeypatch):
    spec_dir, child = tmp_path / "spec", tmp_path / "child"
    run_id = start_question_run(spec_dir)
    ids = [
        write_question(child, question=text, run_id=run_id, asked_by_model="claude")[
            "id"
        ]
        for text in ("Q one?", "Q two?")
    ]
    stamp = parallel_integration.stamp_question
    stamped = []

    def stamp_then_lose_the_first(directory, qid, subtask_id):
        record = stamp(directory, qid, subtask_id)
        stamped.append(qid)
        if len(stamped) == len(ids):
            (directory / "questions" / f"{stamped[0]}.json").unlink()
        return record

    monkeypatch.setattr(
        parallel_integration, "stamp_question", stamp_then_lose_the_first
    )
    monkeypatch.setattr(coder, "_checkpoint_question_branch", MagicMock())
    questions = await parallel_integration._checkpoint_worker_question(
        spec_dir, child, tmp_path, subtask_id="one", metadata_ok=True
    )
    assert sorted(q["id"] for q in questions) == sorted(ids)
    assert {q["subtask_id"] for q in questions} == {"one"}
