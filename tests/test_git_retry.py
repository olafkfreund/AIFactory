"""A lost connection to the git server is tried again, a refusal is not (#2653)."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

_APPS = Path(__file__).parent.parent / "apps"
sys.path[:0] = [str(_APPS / "backend"), str(_APPS / "web-server")]

from core import git_retry  # noqa: E402
from core.git_retry import retry_network  # noqa: E402
from core.worktree import WorktreeError, WorktreeManager  # noqa: E402
from pfactory import tfactory_client  # noqa: E402
from server.services import pr_endgame  # noqa: E402


@pytest.fixture(autouse=True)
def waits(monkeypatch):
    seen: list[int] = []
    # The module's own name for `time`: subprocess sleeps too while it waits.
    fake = SimpleNamespace(sleep=seen.append, monotonic=time.monotonic)
    monkeypatch.setattr(git_retry, "time", fake)
    return seen


def _answers(*results):
    left = [SimpleNamespace(returncode=c, stderr=e) for c, e in results]
    return lambda: left.pop(0)


_HOST = "https://github.com/o/r/': "


@pytest.mark.parametrize(
    "said",
    [
        f"fatal: unable to access '{_HOST}Could not resolve host: github.com",
        f"fatal: unable to access '{_HOST}Failed to connect to github.com port 443 "
        "after 130 ms: Couldn't connect to server",
        f"fatal: unable to access '{_HOST}Recv failure: Connection reset by peer",
        f"fatal: unable to access '{_HOST}The requested URL returned error: 503",
        "client_loop: send disconnect: Broken pipe",
        "ssh: connect to host github.com port 22: Connection timed out",
        "error: RPC failed; curl 56 GnuTLS recv error (-110)\nfatal: early EOF",
    ],
)
def test_a_network_failure_is_tried_again(waits, said):
    assert retry_network(_answers((128, said), (128, said), (0, ""))).returncode == 0
    assert waits == [2, 5]


@pytest.mark.parametrize(
    "said",
    [
        f"fatal: unable to access '{_HOST}The requested URL returned error: 403",
        "remote: Repository not found.\nfatal: repository 'x' not found",
        "fatal: couldn't find remote ref aifactory/1",
        "fatal: could not read Username for 'https://github.com': No such device",
        " ! [rejected] HEAD -> b (fetch first)\nerror: failed to push some refs",
        None,
    ],
)
def test_a_refusal_is_reported_at_once(waits, said):
    result = retry_network(_answers((128, said)))  # a second call would fail
    assert (result.returncode, result.stderr, waits) == (128, said, [])


def test_it_gives_up_after_three_tries(waits):
    down = (128, "fatal: Connection refused")
    left = [down] * 4
    result = retry_network(
        lambda: SimpleNamespace(returncode=128, stderr=left.pop()[1])
    )
    assert result.returncode == 128
    assert len(left) == 1


def test_no_new_try_after_a_slow_one(monkeypatch, waits):
    clock = iter([0, 110])  # ssh gives up after about two minutes
    monkeypatch.setattr(git_retry.time, "monotonic", lambda: next(clock))
    result = retry_network(_answers((255, "ssh: connect: Connection timed out")))
    assert (result.returncode, waits) == (255, [])


def _git(*args, cwd=None, **env):
    return subprocess.run(
        ["git", *map(str, args)],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "LC_ALL": "C", "GIT_CONFIG_GLOBAL": os.devnull, **env},
    )


@pytest.fixture
def flaky_server(tmp_path):
    """A real git server over HTTP that answers 503 while ``refuse[0]`` is above 0."""
    bare = tmp_path / "srv" / "r.git"
    work = tmp_path / "work"
    assert _git("init", "-q", "--bare", "-b", "main", bare).returncode == 0
    _git("-C", bare, "config", "http.receivepack", "true")
    _git("init", "-q", "-b", "main", work)
    (work / "app.py").write_text("app = 1\n")
    _git("add", "app.py", cwd=work)
    who = ("-c", "user.name=t", "-c", "user.email=t@example.test")
    assert _git(*who, "commit", "-qm", "app", cwd=work).returncode == 0
    assert _git("push", "-q", bare, "main", cwd=work).returncode == 0
    refuse = [0, ""]  # how many requests, and what their address must contain
    lose = [0]  # how many pushes land and then get a 503 instead of the answer

    class Handler(BaseHTTPRequestHandler):
        def _serve(self):
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            if refuse[0] > 0 and refuse[1] in self.path:
                refuse[0] -= 1
                self.send_error(503)
                return
            path, _, query = self.path.partition("?")
            out = subprocess.run(
                ["git", "http-backend"],
                input=body,
                capture_output=True,
                check=False,
                env={
                    **os.environ,
                    "GIT_CONFIG_GLOBAL": os.devnull,
                    "GIT_PROJECT_ROOT": str(bare.parent),
                    "GIT_HTTP_EXPORT_ALL": "1",
                    "PATH_INFO": path,
                    "QUERY_STRING": query,
                    "REQUEST_METHOD": self.command,
                    "CONTENT_TYPE": self.headers.get("Content-Type", ""),
                    "CONTENT_LENGTH": str(len(body)),
                    "REMOTE_ADDR": "127.0.0.1",
                    "HTTP_CONTENT_ENCODING": self.headers.get("Content-Encoding", ""),
                },
            ).stdout
            if lose[0] > 0 and self.command == "POST" and "receive-pack" in path:
                lose[0] -= 1
                self.send_error(503)
                return
            head, _, data = out.partition(b"\r\n\r\n")
            self.send_response(200)
            for line in head.decode().splitlines():
                name, _, value = line.partition(": ")
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = _serve  # noqa: N815 - the names http.server calls

        def log_message(self, *_args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}/r.git"
    clone = tmp_path / "clone"
    assert _git("clone", "-q", url, clone).returncode == 0
    yield SimpleNamespace(clone=clone, bare=bare, url=url, refuse=refuse, lose=lose)
    server.shutdown()
    server.server_close()


def _commit(repo, name):
    (repo / name).write_text("x = 1\n")
    _git("add", name, cwd=repo)
    who = ("-c", "user.name=t", "-c", "user.email=t@example.test")
    assert _git(*who, "commit", "-qm", name, cwd=repo).returncode == 0
    return _git("rev-parse", "HEAD", cwd=repo).stdout.strip()


def test_the_base_is_fetched_from_a_server_that_was_down(flaky_server, waits):
    manager = WorktreeManager(flaky_server.clone, base_branch="main")
    flaky_server.refuse[0] = 2
    assert manager._resolve_start_point() and flaky_server.refuse[0] == 0
    assert waits == [2, 5]


def test_a_server_that_stays_down_fails_with_its_message(flaky_server):
    manager = WorktreeManager(flaky_server.clone, base_branch="main")
    flaky_server.refuse[0] = 99
    with pytest.raises(WorktreeError, match="503"):
        manager._resolve_start_point()
    assert flaky_server.refuse[0] == 96  # three tries


def _hand_over(server, sha):
    return tfactory_client._push_with_lease(
        server.clone, (server.url, None), "aifactory/1", sha, None
    )


@pytest.mark.parametrize("service", ["git-upload-pack", "git-receive-pack"])
def test_the_build_is_handed_over_to_a_server_that_was_down(flaky_server, service):
    """``upload-pack`` is the ls-remote before the push, ``receive-pack`` the push."""
    sha = _commit(flaky_server.clone, "a.py")
    flaky_server.refuse[:] = [2, f"service={service}"]
    assert _hand_over(flaky_server, sha) is True
    assert flaky_server.refuse[0] == 0


def test_a_task_paused_between_two_tries_is_not_pushed(flaky_server):
    sha = _commit(flaky_server.clone, "a.py")
    flaky_server.refuse[:] = [1, "service=git-receive-pack"]
    landed = tfactory_client._push_with_lease(
        flaky_server.clone,
        (flaky_server.url, None),
        "aifactory/1",
        sha,
        None,
        lambda: flaky_server.refuse[0] == 0,  # paused once the first try failed
    )
    assert landed is False
    assert _git("-C", flaky_server.bare, "branch", "--list", "aifactory/1").stdout == ""


def test_a_push_that_landed_and_lost_its_answer_counts(flaky_server, waits):
    sha = _commit(flaky_server.clone, "a.py")
    flaky_server.lose[0] = 1
    assert _hand_over(flaky_server, sha) is True
    assert flaky_server.lose[0] == 0 and waits == [2]


def test_a_second_try_refused_by_its_own_lease_counts(monkeypatch, waits):
    """The read-back after the push decides, not the last try's exit code."""
    tips = iter(["", "abc"])  # before the push, after it
    monkeypatch.setattr(tfactory_client, "_remote_tip", lambda *_a, **_k: next(tips))
    answers = _answers(
        (128, "The requested URL returned error: 503"),
        (1, " ! [rejected] abc -> aifactory/1 (stale info)"),
    )
    monkeypatch.setattr(tfactory_client.subprocess, "run", lambda *_a, **_k: answers())
    assert (
        tfactory_client._push_with_lease(
            Path("."), ("u", {}), "aifactory/1", "abc", None
        )
        is True
    )
    assert waits == [2]


@pytest.mark.parametrize("failing", ["fetch", "push", "ls-remote"])
def test_the_push_before_the_pr_is_tried_again(tmp_path, waits, failing):
    calls: list[str] = []

    def runner(argv, _cwd=None):
        verb = argv[1] if argv[0] == "git" else ""
        calls.append(verb)
        if verb == failing and calls.count(verb) < 3:
            return pr_endgame.CmdResult(128, "", "Could not resolve host: github.com")
        out = "abc\trefs/heads/aifactory/1" if verb == "ls-remote" else ""
        return pr_endgame.CmdResult(0, out, "")

    assert pr_endgame.push_branch(
        worktree=tmp_path,
        branch="aifactory/1",
        base="main",
        expected_head="abc",
        runner=runner,
    )
    assert calls.count(failing) == 3 and waits == [2, 5]
