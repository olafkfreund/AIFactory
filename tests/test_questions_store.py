"""Question storage and budget checks; no services required."""

import json
import os
import re
import signal
from concurrent.futures import ThreadPoolExecutor

import pytest
from agents.questions import (
    REQUEST_FILE,
    REQUEST_MAX_BYTES,
    QuestionBudgetExhausted,
    clear_question_request,
    collect_question_request,
    create_question,
    list_questions,
    read_question,
    stamp_question,
    start_question_run,
    update_question,
    valid_qid,
    validate_question,
    write_question,
)


def _ask(spec_dir, run_id="run-a", **kwargs):
    return write_question(
        spec_dir,
        question=kwargs.pop("question", "Which format?"),
        run_id=run_id,
        asked_by_model="claude",
        **kwargs,
    )


def test_question_roundtrip_and_compare_and_set(tmp_path):
    record = _ask(tmp_path, choices=["JSON", "CSV"], needs_approval=True)
    assert re.fullmatch(r"q-[0-9a-f]{12}", record["id"])
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", record["asked_at"])
    assert read_question(tmp_path, record["id"]) == record
    assert list_questions(tmp_path) == [record]
    assert (
        update_question(
            tmp_path,
            record["id"],
            expected_status="open",
            changes={"status": "answered"},
        )["status"]
        == "answered"
    )
    assert (
        update_question(
            tmp_path,
            record["id"],
            expected_status="open",
            changes={"status": "rejected"},
        )
        is None
    )


@pytest.mark.parametrize(
    "qid,expected",
    [
        ("q-3f9a1c7e20b4", True),
        ("../x", False),
        ("", False),
        ("a" * 32, False),
        ("q-3F9A1C7E20B4", False),
    ],
)
def test_valid_question_ids(tmp_path, qid, expected):
    assert valid_qid(qid) is expected
    if not expected:
        with pytest.raises(ValueError, match="^invalid question id$"):
            read_question(tmp_path, qid)
        with pytest.raises(ValueError, match="^invalid question id$"):
            update_question(tmp_path, qid, expected_status="open", changes={})


def test_question_id_collision_retries(tmp_path, monkeypatch):
    from agents import questions

    ids = iter(["a" * 32, "a" * 32, "b" * 32])
    monkeypatch.setattr(
        questions.uuid, "uuid4", lambda: type("UUID", (), {"hex": next(ids)})()
    )
    assert _ask(tmp_path)["id"] == "q-aaaaaaaaaaaa"
    assert _ask(tmp_path)["id"] == "q-bbbbbbbbbbbb"
    assert len(list_questions(tmp_path)) == 2


@pytest.mark.parametrize(
    "kwargs,message",
    [
        ({"question": "x" * 2001}, "question.*2000"),
        ({"context": "x" * 4001}, "context.*4000"),
        ({"default": "x" * 501}, "default.*500"),
        ({"choices": ["a", "x" * 201]}, "choice.*200"),
        ({"timeout_minutes": 0}, "timeout_minutes"),
        ({"timeout_minutes": 1441}, "timeout_minutes"),
        ({"timeout_minutes": True}, "timeout_minutes"),
    ],
)
def test_question_limits(tmp_path, kwargs, message):
    with pytest.raises(ValueError, match=message):
        _ask(tmp_path, **kwargs)
    assert list_questions(tmp_path) == []


def test_question_boundaries_and_stripping(tmp_path):
    record = _ask(tmp_path, choices=[" a ", " b "], default=" a ", timeout_minutes=1440)
    assert record["choices"] == ["a", "b"]
    assert record["default"] == "a"
    assert record["timeout_minutes"] == 1440


def test_prior_task_count_limits_task_within_run(tmp_path):
    _ask(tmp_path, prior_task_count=9)
    with pytest.raises(QuestionBudgetExhausted, match="question budget exhausted"):
        _ask(tmp_path, prior_task_count=9)
    budget = json.loads((tmp_path / "questions" / ".budget.json").read_text())
    assert budget["total"] == 1


def test_run_and_task_budgets(tmp_path):
    for _ in range(3):
        _ask(tmp_path)
    with pytest.raises(QuestionBudgetExhausted, match="question budget exhausted"):
        _ask(tmp_path)
    for run in ("b", "c"):
        for _ in range(3):
            _ask(tmp_path, run_id=run)
    _ask(tmp_path, run_id="d")
    with pytest.raises(QuestionBudgetExhausted, match="question budget exhausted"):
        _ask(tmp_path, run_id="d")


@pytest.mark.parametrize("choices", [["one"], ["a"] * 2, ["a", ""], list("abcdefg")])
def test_invalid_choices(tmp_path, choices):
    with pytest.raises(ValueError, match="choices"):
        _ask(tmp_path, choices=choices)
    assert list_questions(tmp_path) == []


def test_parallel_workers_share_budget_but_write_to_own_specs(tmp_path):
    parent = tmp_path / "parent"

    def ask(index):
        try:
            return _ask(tmp_path / f"worker-{index}", budget_spec_dir=parent)
        except QuestionBudgetExhausted:
            return None

    with ThreadPoolExecutor(max_workers=4) as pool:
        records = list(pool.map(ask, range(4)))
    assert sum(isinstance(record, dict) for record in records) == 3
    assert sum(len(list_questions(tmp_path / f"worker-{i}")) for i in range(4)) == 3


def _request(spec_dir, **fields):
    path = spec_dir / REQUEST_FILE
    path.write_text(json.dumps({"question": "Which format?", **fields}))
    return path


def test_request_file_is_recorded_and_removed(tmp_path, monkeypatch):
    monkeypatch.delenv("AIFACTORY_TASK_QUESTION_COUNT", raising=False)
    run_id = start_question_run(tmp_path)
    assert collect_question_request(tmp_path, tmp_path, model="gpt-5.3-codex") is None
    assert list_questions(tmp_path) == []
    path = _request(tmp_path, choices=["JSON", "CSV"], needs_approval=True)
    assert collect_question_request(tmp_path, tmp_path, model="gpt-5.3-codex") is None
    assert not path.exists()
    (record,) = list_questions(tmp_path)
    assert record["question"] == "Which format?"
    assert record["choices"] == ["JSON", "CSV"]
    assert record["needs_approval"] is True
    assert record["status"] == "open"
    assert record["run_id"] == run_id
    assert record["asked_by_model"] == "gpt-5.3-codex"


@pytest.mark.parametrize(
    "content",
    [
        b"{}",
        b'{"question": "Ok?", "status": "answered"}',
        b'{"question": "Ok?", "answer": "yes"}',
        b'{"question": "Ok?", "asked_by_model": "claude"}',
        b'{"question": "Ok?", "needs_approval": "no"}',
        b'["question"]',
        b"{",
        b"\xff",
        b"[" * 30_000,
        b'{"question": "Ok?"}' + b" " * REQUEST_MAX_BYTES,
    ],
    ids=lambda content: repr(content[:45]),
)
def test_bad_request_content_is_refused(tmp_path, content):
    start_question_run(tmp_path)
    path = tmp_path / REQUEST_FILE
    path.write_bytes(content)
    assert collect_question_request(tmp_path, tmp_path, model="gpt", prior_task_count=0)
    assert not path.exists()
    assert list_questions(tmp_path) == []


@pytest.mark.parametrize("kind", ["symlink", "fifo", "directory"])
def test_request_must_be_a_regular_file(tmp_path, kind):
    start_question_run(tmp_path)
    path = tmp_path / REQUEST_FILE
    target = tmp_path / "target.json"
    target.write_text('{"question": "Ok?"}')
    if kind == "symlink":
        path.symlink_to(target)
    elif kind == "fifo":
        os.mkfifo(path)
    else:
        path.mkdir()
    assert collect_question_request(tmp_path, tmp_path, model="gpt", prior_task_count=0)
    assert list_questions(tmp_path) == []
    assert target.exists()
    assert path.is_dir() is (kind == "directory")
    assert clear_question_request(tmp_path, tmp_path) is (kind != "directory")


def test_clear_request_removes_a_leftover(tmp_path):
    path = _request(tmp_path)
    assert clear_question_request(tmp_path, tmp_path) is True
    assert not path.exists()


def test_request_without_a_run_is_refused(tmp_path):
    _request(tmp_path)
    assert collect_question_request(tmp_path, tmp_path, model="gpt", prior_task_count=0)
    assert list_questions(tmp_path) == []


@pytest.mark.parametrize(("prior", "allowed"), [(0, 3), (9, 1)])
def test_requests_are_charged_to_run_and_task_budgets(tmp_path, prior, allowed):
    start_question_run(tmp_path)
    for index in range(allowed + 1):
        path = _request(tmp_path)
        reason = collect_question_request(
            tmp_path, tmp_path, model="gpt", prior_task_count=prior
        )
        assert not path.exists()
        assert (reason is None) is (index < allowed)
    assert "budget exhausted" in reason
    assert len(list_questions(tmp_path)) == allowed


def test_worker_request_is_charged_to_the_parent(tmp_path):
    parent = tmp_path / "parent"
    child = tmp_path / "worker"
    child.mkdir()
    run_id = start_question_run(parent)
    _request(child)
    assert (
        collect_question_request(
            child, child, model="gpt", budget_spec_dir=parent, prior_task_count=0
        )
        is None
    )
    assert list_questions(child)[0]["run_id"] == run_id
    assert list_questions(parent) == []
    assert json.loads((parent / "questions" / ".budget.json").read_text()) == {
        "total": 1,
        "runs": {run_id: 1},
    }
    assert not (child / "questions" / ".budget.json").exists()


@pytest.mark.parametrize("link", [".aifactory", ".aifactory/001-x"])
def test_request_behind_a_linked_directory_is_left_alone(tmp_path, link):
    worktree = tmp_path / "worktree"
    outside = tmp_path / "outside"
    (outside / "001-x").mkdir(parents=True)
    for directory in (outside, outside / "001-x"):
        start_question_run(directory)
        _request(directory)
    (worktree / link).parent.mkdir(parents=True)
    (worktree / link).symlink_to(outside)
    spec_dir = worktree / ".aifactory" / "001-x"
    assert clear_question_request(spec_dir, worktree) is False
    assert collect_question_request(spec_dir, worktree, model="gpt", prior_task_count=0)
    assert (spec_dir / REQUEST_FILE).exists()
    assert list_questions(spec_dir) == []


@pytest.mark.parametrize("budget", ["[]", "{}", '{"total": "x", "runs": {}}'])
def test_request_with_a_damaged_budget_file_is_refused(tmp_path, budget):
    start_question_run(tmp_path)
    path = _request(tmp_path)
    (tmp_path / "questions").mkdir()
    (tmp_path / "questions" / ".budget.json").write_text(budget)
    assert collect_question_request(tmp_path, tmp_path, model="gpt", prior_task_count=0)
    assert not path.exists()
    assert list_questions(tmp_path) == []


def test_request_dir_with_a_parent_part_is_left_alone(tmp_path):
    worktree = tmp_path / "worktree"
    outside = tmp_path / "outside"
    worktree.mkdir()
    start_question_run(outside)
    path = _request(outside)
    spec_dir = worktree / ".." / "outside"
    assert clear_question_request(spec_dir, worktree) is False
    assert collect_question_request(spec_dir, worktree, model="gpt", prior_task_count=0)
    assert path.exists()
    assert list_questions(outside) == []


@pytest.fixture
def no_hang():
    """Fail a blocked read; pytest.fail is no Exception, so the code cannot catch it."""

    def expire(*_args):
        pytest.fail("the runner blocked on a question file")

    previous = signal.signal(signal.SIGALRM, expire)
    signal.alarm(5)
    yield
    signal.alarm(0)
    signal.signal(signal.SIGALRM, previous)


@pytest.mark.parametrize("kind", ["symlink", "fifo"])
@pytest.mark.parametrize(
    "name", ["questions", ".question_run_id", "questions/.budget.json"]
)
def test_request_needs_plain_question_files(tmp_path, no_hang, name, kind):
    spec_dir = tmp_path / "001-x"
    outside = tmp_path / "outside"
    start_question_run(spec_dir)
    request = _request(spec_dir)
    path = spec_dir / name
    path.parent.mkdir(exist_ok=True)
    if name == "questions":
        outside.mkdir()
    elif name == ".question_run_id":
        path.rename(outside)
    else:
        outside.write_text('{"total": 0, "runs": {}}')
    if kind == "symlink":
        path.symlink_to(outside)
    else:
        os.mkfifo(path)
    reason = collect_question_request(
        spec_dir, tmp_path, model="gpt", prior_task_count=0
    )
    assert reason == f"{path.name} must not be a link or a special file"
    assert not request.exists()
    assert not outside.is_dir() or list(outside.iterdir()) == []


def test_only_a_valid_step_id_is_stamped_and_copied(tmp_path):
    record = _ask(tmp_path / "work", run_id="a" * 32)
    for bad in (None, "", 7, "a\nb", "x" * 201):
        stamp_question(tmp_path / "work", record["id"], bad)
        with pytest.raises(ValueError, match="subtask id"):
            validate_question({**record, "subtask_id": bad})
    assert "subtask_id" not in read_question(tmp_path / "work", record["id"])
    stamp_question(tmp_path / "work", record["id"], "1.2")
    stamped = read_question(tmp_path / "work", record["id"])
    assert stamped["subtask_id"] == "1.2"
    assert create_question(tmp_path / "source", stamped)
    assert read_question(tmp_path / "source", record["id"]) == stamped


def test_request_file_cannot_name_its_step(tmp_path):
    spec_dir = tmp_path / "001-x"
    start_question_run(spec_dir)
    (spec_dir / "ask_human.json").write_text(
        '{"question": "Ok?", "subtask_id": "another"}'
    )
    assert "only these keys" in collect_question_request(spec_dir, tmp_path, model="m")
    assert list_questions(spec_dir) == []
