"""Durable questions from coder sessions."""

import dataclasses
import fcntl
import json
import os
import re
import stat
import tempfile
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .inbox import drain_unread

RUN_FILE = ".question_run_id"
QID_RE = re.compile(r"^q-[0-9a-f]{12}$")
RUN_ID_RE = re.compile(r"[0-9a-f]{32}")
QID_HEX_LENGTH = 12
QUESTION_MAX_LENGTH = 2000
CHOICE_MIN_COUNT = 2
CHOICE_MAX_COUNT = 6
CHOICE_MAX_LENGTH = 200
CONTEXT_MAX_LENGTH = 4000
DEFAULT_MAX_LENGTH = 500
MODEL_MAX_LENGTH = 200
SUBTASK_ID_MAX_LENGTH = 200
TIMEOUT_MAX_MINUTES = 1440
RUN_QUESTION_LIMIT = 3
TASK_QUESTION_LIMIT = 10
REQUEST_FILE = "ask_human.json"
REQUEST_MAX_BYTES = 32 * 1024
REQUEST_KEYS = {
    "question",
    "choices",
    "needs_approval",
    "context",
    "default",
    "timeout_minutes",
}
ASKED_AT_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
QUESTION_FIELDS = {
    "id",
    "question",
    "choices",
    "needs_approval",
    "context",
    "default",
    "timeout_minutes",
    "status",
    "asked_at",
    "asked_by_model",
    "run_id",
}


def valid_qid(qid: str) -> bool:
    return isinstance(qid, str) and QID_RE.fullmatch(qid) is not None


class QuestionBudgetExhausted(ValueError):  # noqa: N818 - tool budget signal
    """The run or task has used its question allowance."""


class QuestionPause(Exception):  # noqa: N818 - runner control-flow signal
    """A parallel worker has a question for the main runner to checkpoint."""


class QuestionCheckpointError(RuntimeError):
    """A question cannot be safely checkpointed or transferred."""


def _is_subtask_id(value: object) -> bool:
    return (
        isinstance(value, str)
        and 0 < len(value) <= SUBTASK_ID_MAX_LENGTH
        and value.isprintable()
    )


def start_question_run(spec_dir: Path) -> str:
    """Give all coder sessions in one build invocation the same run ID."""
    attempt_id = os.environ.get("AIFACTORY_ATTEMPT_ID", "")
    run_id = attempt_id if RUN_ID_RE.fullmatch(attempt_id) else uuid.uuid4().hex
    spec_dir.mkdir(parents=True, exist_ok=True)
    (spec_dir / RUN_FILE).write_text(run_id, encoding="utf-8")
    return run_id


def question_run_id(spec_dir: Path) -> str:
    return (spec_dir / RUN_FILE).read_text(encoding="utf-8").strip()


@contextmanager
def _staged_json(path: Path, value: dict[str, Any]) -> Iterator[Path]:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream)
            stream.flush()
            os.fsync(stream.fileno())
        yield Path(temporary)
    finally:
        Path(temporary).unlink(missing_ok=True)


def _atomic_json(path: Path, value: dict[str, Any]) -> None:
    with _staged_json(path, value) as temporary:
        temporary.replace(path)


def create_question(
    spec_dir: Path, record: dict[str, Any], *, created: list[Path] | None = None
) -> bool:
    """Publish once, optionally recording files owned by this transfer for rollback."""
    validate_question(record)
    dest = spec_dir / "questions" / f"{record['id']}.json"
    with _staged_json(dest, record) as temporary:
        try:
            os.link(temporary, dest)
        except FileExistsError:
            try:
                existing = validate_question(
                    json.loads(dest.read_text(encoding="utf-8"))
                )
                return existing == record
            except ValueError:
                return False
        if created is not None:
            created.append(dest)
    return True


def _refuse_link(path: Path, is_expected: Callable[[int], bool]) -> None:
    """Refuse a link or a special file; a missing path is fine."""
    with suppress(FileNotFoundError):
        if not is_expected(path.lstat().st_mode):
            raise ValueError(f"{path.name} must not be a link or a special file")


def check_question_dir(spec_dir: Path) -> None:
    _refuse_link(spec_dir / "questions", stat.S_ISDIR)


@contextmanager
def _lock(spec_dir: Path) -> Iterator[Path]:
    directory = spec_dir / "questions"
    # A coder can put a link here: never lock or write through one (#2624).
    check_question_dir(spec_dir)
    directory.mkdir(parents=True, exist_ok=True)
    flags = os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW
    with os.fdopen(os.open(directory / ".lock", flags, 0o600), "a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            yield directory
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def _validate_choices(choices: list[str] | None) -> None:
    if choices is None:
        return
    if (
        not isinstance(choices, list)
        or not CHOICE_MIN_COUNT <= len(choices) <= CHOICE_MAX_COUNT
        or any(not isinstance(choice, str) or not choice.strip() for choice in choices)
        or len(set(choices)) != len(choices)
    ):
        raise ValueError(
            f"choices must contain {CHOICE_MIN_COUNT}-{CHOICE_MAX_COUNT} distinct nonempty strings"
        )
    if any(len(choice) > CHOICE_MAX_LENGTH for choice in choices):
        raise ValueError(f"each choice must be at most {CHOICE_MAX_LENGTH} characters")


def _validate_arguments(record: dict[str, Any]) -> None:
    question = record["question"]
    if not isinstance(question, str) or not question.strip():
        raise ValueError("question is required")
    if len(question) > QUESTION_MAX_LENGTH:
        raise ValueError(f"question must be at most {QUESTION_MAX_LENGTH} characters")
    if not isinstance(record["needs_approval"], bool):
        raise ValueError("needs_approval must be a boolean")
    for field, limit in (
        ("context", CONTEXT_MAX_LENGTH),
        ("default", DEFAULT_MAX_LENGTH),
    ):
        value = record[field]
        if field == "default" and value is None:
            continue
        if not isinstance(value, str):
            raise ValueError("context and default must be strings")
        if len(value) > limit:
            raise ValueError(f"{field} must be at most {limit} characters")
    model = record["asked_by_model"]
    if not isinstance(model, str) or len(model) > MODEL_MAX_LENGTH:
        raise ValueError(
            f"asked_by_model must be a string of at most {MODEL_MAX_LENGTH} characters"
        )
    _validate_choices(record["choices"])
    timeout = record["timeout_minutes"]
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, int)
        or not 1 <= timeout <= TIMEOUT_MAX_MINUTES
    ):
        raise ValueError(f"timeout_minutes must be between 1 and {TIMEOUT_MAX_MINUTES}")


def validate_question(record: object, *, run_id: str | None = None) -> dict[str, Any]:
    """Validate an open question at a transfer boundary."""
    if (
        not isinstance(record, dict)
        or record.keys() - {"subtask_id"} != QUESTION_FIELDS
    ):
        raise ValueError("invalid question fields")
    if "subtask_id" in record and not _is_subtask_id(record["subtask_id"]):
        raise ValueError("invalid question subtask id")
    if not valid_qid(record["id"]) or record["status"] != "open":
        raise ValueError("invalid question id or status")
    attempt = record["run_id"]
    if not isinstance(attempt, str) or not RUN_ID_RE.fullmatch(attempt):
        raise ValueError("invalid question run id")
    if run_id is not None and attempt != run_id:
        raise ValueError("question belongs to a different run")
    asked_at = record["asked_at"]
    if (
        not isinstance(asked_at, str)
        or datetime.strptime(asked_at, ASKED_AT_FORMAT)
        .replace(tzinfo=UTC)
        .strftime(ASKED_AT_FORMAT)
        != asked_at
    ):
        raise ValueError("invalid question timestamp")
    _validate_arguments(record)
    return record


def write_question(  # noqa: PLR0913 - explicit tool inputs and budget context
    spec_dir: Path,
    *,
    question: str,
    run_id: str,
    asked_by_model: str,
    choices: list[str] | None = None,
    needs_approval: bool = False,
    context: str = "",
    default: str | None = None,
    timeout_minutes: int = 30,
    budget_spec_dir: Path | None = None,
    prior_task_count: int = 0,
) -> dict[str, Any]:
    """Write one question and charge both budgets under the task lock."""
    if not isinstance(run_id, str) or not run_id:
        raise ValueError("run_id is required")
    if isinstance(choices, list):
        choices = [
            choice.strip() if isinstance(choice, str) else choice for choice in choices
        ]
    record = {
        "question": question.strip() if isinstance(question, str) else question,
        "choices": choices,
        "needs_approval": needs_approval,
        "context": context,
        "default": default.strip() if isinstance(default, str) else default,
        "timeout_minutes": timeout_minutes,
        "status": "open",
        "asked_at": datetime.now(UTC).strftime(ASKED_AT_FORMAT),
        "asked_by_model": asked_by_model,
        "run_id": run_id,
    }
    _validate_arguments(record)
    budget_spec_dir = budget_spec_dir or spec_dir
    with _lock(budget_spec_dir) as budget_dir:
        budget_path = budget_dir / ".budget.json"
        budget: dict[str, Any] = (
            json.loads(budget_path.read_text())
            if budget_path.exists()
            else {"total": 0, "runs": {}}
        )
        if (
            max(budget["total"], prior_task_count + budget["runs"].get(run_id, 0))
            >= TASK_QUESTION_LIMIT
            or budget["runs"].get(run_id, 0) >= RUN_QUESTION_LIMIT
        ):
            raise QuestionBudgetExhausted(
                "question budget exhausted: proceed on your best reading or stop"
            )
        qid = f"q-{uuid.uuid4().hex[:QID_HEX_LENGTH]}"
        while (spec_dir / "questions" / f"{qid}.json").exists():
            qid = f"q-{uuid.uuid4().hex[:QID_HEX_LENGTH]}"
        record["id"] = qid
        budget["total"] += 1
        budget["runs"][run_id] = budget["runs"].get(run_id, 0) + 1
        _atomic_json(budget_path, budget)
        _atomic_json(spec_dir / "questions" / f"{qid}.json", record)
        return record


def task_question_count(prior_task_count: int | None) -> int:
    """Return the questions already asked by the task; a packed job gets it from env."""
    if prior_task_count is not None:
        return prior_task_count
    raw_count = os.environ.get("AIFACTORY_TASK_QUESTION_COUNT", "")
    if raw_count and (
        not raw_count.isascii()
        or not raw_count.isdecimal()
        or len(raw_count.lstrip("0")) > len(str(TASK_QUESTION_LIMIT))
    ):
        raise QuestionBudgetExhausted(
            "question budget exhausted: proceed on your best reading or stop"
        )
    return int(raw_count) if raw_count else 0


@contextmanager
def _request_dir(spec_dir: Path, worktree: Path) -> Iterator[int]:
    """Open ``spec_dir`` below ``worktree``, following no link the agent put there."""
    parts = spec_dir.relative_to(worktree).parts
    if ".." in parts:
        raise ValueError("the spec directory must be inside the worktree")
    fd = os.open(worktree, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in parts:
            parent = fd
            fd = os.open(
                part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent
            )
            os.close(parent)
        yield fd
    finally:
        os.close(fd)


def clear_question_request(spec_dir: Path, worktree: Path) -> bool:
    """Remove a leftover request file; False when it is still there."""
    try:
        with _request_dir(spec_dir, worktree) as directory:
            os.unlink(REQUEST_FILE, dir_fd=directory)
    except FileNotFoundError:
        return True
    except (OSError, ValueError):
        return False
    return True


def _read_request(fd: int) -> dict[str, Any]:
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError(f"{REQUEST_FILE} must be a regular file")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            raw = stream.read(REQUEST_MAX_BYTES + 1)
    finally:
        os.close(fd)
    if len(raw) > REQUEST_MAX_BYTES:
        raise ValueError(f"{REQUEST_FILE} must be at most {REQUEST_MAX_BYTES} bytes")
    request = json.loads(raw.decode("utf-8"))
    if (
        not isinstance(request, dict)
        or "question" not in request
        or not request.keys() <= REQUEST_KEYS
    ):
        raise ValueError(
            f"{REQUEST_FILE} must be a JSON object with question and only these keys: "
            + ", ".join(sorted(REQUEST_KEYS))
        )
    return request


def _take_request(spec_dir: Path, worktree: Path) -> dict[str, Any] | None:
    """Read and remove the request file; None when the coder left none."""
    with _request_dir(spec_dir, worktree) as directory:
        try:
            return _read_request(
                os.open(
                    REQUEST_FILE,
                    os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                    dir_fd=directory,
                )
            )
        except FileNotFoundError:
            return None
        finally:
            with suppress(OSError):
                os.unlink(REQUEST_FILE, dir_fd=directory)


def _check_question_files(spec_dir: Path, budget_spec_dir: Path) -> None:
    """Refuse links and special files where a request makes the runner read or write."""
    for path, is_expected in (
        (spec_dir / "questions", stat.S_ISDIR),
        (budget_spec_dir / "questions", stat.S_ISDIR),
        (budget_spec_dir / RUN_FILE, stat.S_ISREG),
        (budget_spec_dir / "questions" / ".budget.json", stat.S_ISREG),
    ):
        _refuse_link(path, is_expected)


def collect_question_request(
    spec_dir: Path,
    worktree: Path,
    *,
    model: str,
    budget_spec_dir: Path | None = None,
    prior_task_count: int | None = None,
) -> str | None:
    """Record the question a coder left in the request file; return why it was refused.

    The agent wrote the file, so check the open file, not the path, and take nothing
    but the question fields from it.
    """
    try:
        request = _take_request(spec_dir, worktree)
        if request is None:
            return None
        _check_question_files(spec_dir, budget_spec_dir or spec_dir)
        write_question(
            spec_dir,
            **request,
            run_id=question_run_id(budget_spec_dir or spec_dir),
            asked_by_model=model,
            budget_spec_dir=budget_spec_dir,
            prior_task_count=task_question_count(prior_task_count),
        )
    except (OSError, ValueError, RecursionError) as exc:
        return str(exc)
    except (AttributeError, KeyError, TypeError):
        # The agent can also write the budget file; a bad one must not stop the build.
        return "the question budget file is damaged"
    return None


def read_question(spec_dir: Path, qid: str) -> dict[str, Any]:
    if not valid_qid(qid):
        raise ValueError("invalid question id")
    record: dict[str, Any] = json.loads(
        (spec_dir / "questions" / f"{qid}.json").read_text()
    )
    return record


def list_questions(spec_dir: Path) -> list[dict[str, Any]]:
    directory = spec_dir / "questions"
    if not directory.exists():
        return []
    return [
        json.loads(path.read_text())
        for path in sorted(directory.glob("*.json"))
        if not path.name.startswith(".")
    ]


def update_question(
    spec_dir: Path, qid: str, *, expected_status: str, changes: dict[str, Any]
) -> dict[str, Any] | None:
    """Compare and set one question; return None when its status moved."""
    if not valid_qid(qid):
        raise ValueError("invalid question id")
    with _lock(spec_dir):
        record = read_question(spec_dir, qid)
        if record["status"] != expected_status:
            return None
        record.update(changes)
        _atomic_json(spec_dir / "questions" / f"{qid}.json", record)
        return record


def stamp_question(
    spec_dir: Path, qid: str, subtask_id: object
) -> dict[str, Any] | None:
    """Record which step asked an open question, or that nobody knows.

    Only the runner's value stays: whatever the coder wrote there is removed.
    Returns the stamped record, or None when the question is no longer open.
    """
    with _lock(spec_dir) as directory:
        _refuse_link(directory / f"{qid}.json", stat.S_ISREG)
        record = read_question(spec_dir, qid)
        if record["status"] != "open":
            return None
        record.pop("subtask_id", None)
        if _is_subtask_id(subtask_id):
            record["subtask_id"] = subtask_id
        _atomic_json(directory / f"{qid}.json", record)
        return record


def _plan_subtask_ids(spec_dir: Path) -> set[str]:
    try:
        plan = json.loads((spec_dir / "implementation_plan.json").read_text("utf-8"))
        return {
            str(subtask["id"])
            for phase in plan["phases"]
            for subtask in phase.get("subtasks", phase.get("chunks", []))
        }
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return set()


def _answer_entry(record: dict[str, Any]) -> str:
    if record["needs_approval"]:
        reply = f"Decision: {record['decision']}\nNote: {record.get('note') or ''}"
    elif record.get("channel") == "timeout":
        reply = f"Nobody answered in time. Go on with your own suggestion: {record['answer']}"
    else:
        reply = f"Answer: {record['answer']}"
    return f"Question {record['id']}: {record['question']}\n\n{reply}\n\nEnd of answer."


_ANSWERS_HEADER = (
    "\n\n## Answers to your earlier questions\n\n"
    "You asked these while working on this step. Follow the answers and do not "
    "ask again."
)


@dataclasses.dataclass
class StepAnswers:
    """What the runner knows about answers, held where no coder can write."""

    blocks: dict[str, str] = dataclasses.field(
        default_factory=dict
    )  # step -> prompt block
    owners: dict[str, str] = dataclasses.field(
        default_factory=dict
    )  # question id -> step
    delivered: set[str] = dataclasses.field(
        default_factory=set
    )  # question ids in a block

    def add(self, step: str, qid: str, entry: str) -> None:
        self.blocks[step] = f"{self.blocks.get(step, _ANSWERS_HEADER)}\n\n{entry}"
        self.delivered.add(qid)

    def take_late(self, spec_dir: Path, source_spec_dir: Path | None) -> None:
        """Take the answers waiting in the inbox; every other message stays."""
        qids = self.delivered | self.owners.keys()
        self.route(
            drain_unread(spec_dir, source_spec_dir=source_spec_dir, only_qids=qids)
        )

    def route(self, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Move late answers to their step's block; return the other messages."""
        others = []
        for message in messages:
            qid = str(message.get("qid"))
            if qid in self.delivered:
                continue
            if qid in self.owners:
                self.add(self.owners[qid], qid, str(message.get("text", "")))
            else:
                others.append(message)
        return others


def answered_by_step(spec_dir: Path) -> StepAnswers:
    """Read who asked what, and each plan step's answers so far.

    Read it before any agent session: a coder can write its spec directory. Nothing
    is consumed, so a retry or a restart gets the same blocks again.
    """
    known = _plan_subtask_ids(spec_dir)
    answers = StepAnswers()
    directory = spec_dir / "questions"
    if directory.is_symlink():
        return answers
    for path in sorted(directory.glob("q-*.json")):
        try:
            if not valid_qid(path.stem) or not stat.S_ISREG(path.lstat().st_mode):
                continue
            record = json.loads(path.read_text(encoding="utf-8"))
            step = record["subtask_id"]
            if record["id"] != path.stem or step not in known:
                continue
            answers.owners[path.stem] = step
            if record["status"] not in ("answered", "rejected"):
                continue
            # #2631: a suggestion retired with its ended run is not passed on.
            if not (
                record.get("channel") == "timeout"
                and record.get("delivery") == "launched"
                and "_launch_answer_id" not in record
            ):
                answers.add(step, path.stem, _answer_entry(record))
            answers.delivered.add(path.stem)
        except (OSError, ValueError, KeyError, TypeError, RecursionError):
            continue
    return answers
