"""The workspace snapshot upload must not hold up the event loop (#2534).

Stand-in filesystem only: it sleeps in ``put_file`` like a slow object store.
"""

from __future__ import annotations

import asyncio
import io
import sys
import threading
import time
from pathlib import Path

import pytest

_WEB_SERVER = Path(__file__).parent.parent / "apps" / "web-server"
if str(_WEB_SERVER) not in sys.path:
    sys.path.insert(0, str(_WEB_SERVER))


from server import project_registry
from server.services import agent_emit
from server.services.workspace_store import MANIFEST_FILENAME, WorkspaceStore

PUT_SECONDS = 0.2


class SlowFS:
    """Records every write; each ``put_file`` blocks its thread."""

    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.puts: list[tuple[str, str]] = []  # (local path, key)
        self.started = threading.Event()
        self.manifest_written = threading.Event()
        self.release: threading.Event | None = None  # set: put_file hangs on it

    def rm(self, *args: object, **kwargs: object) -> None:
        pass

    def makedirs(self, *args: object, **kwargs: object) -> None:
        pass

    def put_file(self, local: str, key: str) -> None:
        self.started.set()
        if self.release:
            self.release.wait(10)
        else:
            time.sleep(PUT_SECONDS)
        if self.fail:
            raise OSError("store unavailable")
        self.puts.append((local, key))

    def open(self, key: str, mode: str) -> io.StringIO:
        assert key.endswith(MANIFEST_FILENAME)
        self.puts.append(("manifest", key))
        self.manifest_written.set()
        return io.StringIO()


def _store(monkeypatch: pytest.MonkeyPatch, fs: SlowFS) -> WorkspaceStore:
    store = WorkspaceStore(base_uri="s3://stand-in")
    monkeypatch.setattr(store, "_open_fs", lambda: (fs, "stand-in"))
    return store


def _project(root: Path, *names: str) -> Path:
    root.mkdir()
    for name in names:
        (root / name).write_text("x")
    return root


async def test_upload_does_not_hold_the_event_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _store(monkeypatch, SlowFS())
    project = _project(tmp_path / "p", "a", "b", "c")
    gaps: list[float] = []

    async def heartbeat() -> None:
        last = time.monotonic()
        while True:
            await asyncio.sleep(0.01)
            now = time.monotonic()
            gaps.append(now - last)
            last = now

    beat = asyncio.create_task(heartbeat())
    await asyncio.sleep(0.02)
    await store.upload_project(org_id="o", project_id="p", local_path=project)
    await asyncio.sleep(0.02)
    beat.cancel()

    assert max(gaps) < PUT_SECONDS, f"event loop held for {max(gaps):.2f}s"


async def test_two_uploads_of_one_project_do_not_mix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fs = SlowFS()
    store = _store(monkeypatch, fs)
    one = _project(tmp_path / "one", "a", "b")
    two = _project(tmp_path / "two", "a", "b")

    await asyncio.gather(
        store.upload_project(org_id="o", project_id="p", local_path=one),
        store.upload_project(org_id="o", project_id="p", local_path=two),
    )

    order = [
        local if local == "manifest" else Path(local).parent.name
        for local, _ in fs.puts
    ]
    assert order == ["one", "one", "manifest", "two", "two", "manifest"]


async def test_cancelled_upload_still_writes_its_manifest_last(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Server stop cancels the waiting task; the running upload is not cut.

    A later upload of the same project must still wait for it.
    """
    fs = SlowFS()
    store = _store(monkeypatch, fs)
    project = _project(tmp_path / "p", "a", "b")
    later = _project(tmp_path / "later", "a", "b")

    task = asyncio.create_task(
        store.upload_project(org_id="o", project_id="p", local_path=project)
    )
    while not fs.started.is_set():
        await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await store.upload_project(org_id="o", project_id="p", local_path=later)

    assert await asyncio.to_thread(fs.manifest_written.wait, 5)
    order = [
        local if local == "manifest" else Path(local).parent.name
        for local, _ in fs.puts
    ]
    assert order == ["p", "p", "manifest", "later", "later", "manifest"]


async def test_failed_upload_is_logged_and_does_not_raise(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    fs = SlowFS(fail=True)
    store = _store(monkeypatch, fs)
    project = _project(tmp_path / "p", "a")

    await store.upload_project(org_id="o", project_id="p", local_path=project)

    assert "upload_project: failed for org=o project=p" in caplog.text
    assert not fs.manifest_written.is_set()


async def test_upload_does_not_follow_links_out_of_the_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fs = SlowFS()
    store = _store(monkeypatch, fs)
    outside = _project(tmp_path / "outside", "host-file")
    project = _project(tmp_path / "p", "a")
    (project / "dir-link").symlink_to(outside, target_is_directory=True)
    (project / "file-link").symlink_to(outside / "host-file")

    await store.upload_project(org_id="o", project_id="p", local_path=project)

    assert [key for local, key in fs.puts if local != "manifest"] == ["stand-in/o/p/a"]


@pytest.mark.parametrize("fail", [False, True])
async def test_status_change_does_not_wait_for_the_upload(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    fail: bool,
) -> None:
    """A hung or failing store never holds up or loses a status change."""
    fs = SlowFS(fail=fail)
    fs.release = threading.Event()
    store = _store(monkeypatch, fs)
    project = _project(tmp_path / "p", "a")
    emitted: list[str] = []

    async def emit(task_id: str, status: str, reason: str | None = None) -> None:
        emitted.append(status)

    monkeypatch.setattr(agent_emit, "emit_task_status", emit)
    monkeypatch.setattr(WorkspaceStore, "from_settings", lambda: store)
    monkeypatch.setattr(
        project_registry, "load_projects", lambda: {"p": {"path": str(project)}}
    )

    began = time.monotonic()
    await agent_emit.EmitMixin()._safe_emit_task_status("p:001", "failed")
    took = time.monotonic() - began
    still_uploading = not fs.manifest_written.is_set()
    fs.release.set()
    # The one upload thread is free again once this later upload returns.
    await store.upload_project(org_id="o", project_id="q", local_path=tmp_path)

    assert emitted == ["failed"]
    assert took < 5 and still_uploading, f"status change waited {took:.2f}s"
    assert ("upload_project: failed for org=default project=p" in caplog.text) is fail


async def test_error_escaping_a_queued_upload_is_logged(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    store = WorkspaceStore(base_uri="s3://stand-in")

    def boom(**kwargs: object) -> None:
        raise RuntimeError("bug")

    monkeypatch.setattr(store, "_upload_project", boom)

    with pytest.raises(RuntimeError):
        await asyncio.wrap_future(store.start_upload())

    assert "workspace_store: upload raised" in caplog.text
