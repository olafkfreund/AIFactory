"""The pin rewriter must move only what it should (#1104).

`rewrite()` is deliberately pure — it takes the resolved digests as an argument
rather than reaching the network — so the rewriting logic can be tested for the
cases that actually matter: partial resolution, no-op runs, and not mangling
lines that were never pinned.

A rewriter that corrupts a Dockerfile on a transient registry error would be
worse than the manual bumping it replaces, which is the whole reason the
resolve step and the rewrite step are separated.

The image build's downloads are checked here too (#2428): a temporary refusal
must be tried again. So is the rmux step (#2429): a failure stops the build.
And the `foundry-local-sdk` removal (#2436): a copy left behind stops it too.
"""

from __future__ import annotations

import hashlib
import os
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from base_image_pins import parse_pins, rewrite  # noqa: E402

_OLD = "sha256:" + "a" * 64
_NEW = "sha256:" + "b" * 64

_DOCKERFILE = f"""\
FROM docker.io/node:24-bookworm-slim@{_OLD} AS frontend
RUN echo build
# A COPY --from pin is NOT a FROM and must be left alone.
COPY --from=ghcr.io/olafkfreund/runner:latest@{_OLD} /x /x
FROM cgr.dev/chainguard/python:latest-dev@{_OLD} AS runtime
FROM scratch AS unpinned
"""


def test_parse_finds_only_pinned_from_lines() -> None:
    pins = parse_pins(_DOCKERFILE)
    assert [p["ref"] for p in pins] == [
        "docker.io/node:24-bookworm-slim",
        "cgr.dev/chainguard/python:latest-dev",
    ]
    # `COPY --from` and an unpinned `FROM scratch` are both out of scope.
    assert all("runner" not in p["ref"] for p in pins)


def test_rewrite_moves_only_the_refs_it_was_given() -> None:
    """A ref missing from `resolved` keeps its old digest, not a broken one."""
    text, changes = rewrite(_DOCKERFILE, {"cgr.dev/chainguard/python:latest-dev": _NEW})
    assert len(changes) == 1
    assert f"chainguard/python:latest-dev@{_NEW}" in text
    # The unresolved one is untouched — a registry hiccup must not corrupt it.
    assert f"node:24-bookworm-slim@{_OLD}" in text
    # And nothing else in the file moved.
    assert f"runner:latest@{_OLD}" in text
    assert "FROM scratch AS unpinned" in text


def test_rewrite_is_a_noop_when_nothing_moved() -> None:
    same = {p["ref"]: _OLD for p in parse_pins(_DOCKERFILE)}
    text, changes = rewrite(_DOCKERFILE, same)
    assert changes == []
    assert text == _DOCKERFILE


def test_rewrite_reports_each_change_readably() -> None:
    resolved = {p["ref"]: _NEW for p in parse_pins(_DOCKERFILE)}
    _, changes = rewrite(_DOCKERFILE, resolved)
    assert len(changes) == 2
    for line in changes:
        assert "->" in line
        assert _OLD[7:19] in line and _NEW[7:19] in line


def test_the_repos_own_dockerfile_is_parseable() -> None:
    """Guards against the regex drifting away from the file it exists to read."""
    dockerfile = Path(__file__).resolve().parents[1] / "Dockerfile"
    pins = parse_pins(dockerfile.read_text(encoding="utf-8"))
    assert len(pins) >= 2, (
        "expected the frontend and runtime stages to be digest-pinned"
    )
    assert all(p["digest"].startswith("sha256:") for p in pins)


def _dockerfile_text() -> str:
    """The Dockerfile as Docker reads it: no comment lines, continuations joined."""
    dockerfile = Path(__file__).resolve().parents[1] / "Dockerfile"
    lines = dockerfile.read_text(encoding="utf-8").splitlines()
    text = "\n".join(x for x in lines if not x.lstrip().startswith("#"))
    return text.replace("\\\n", " ")


def _download_commands() -> list[list[str]]:
    """Every `curl` the Dockerfile runs at build time, as argv.

    The HEALTHCHECK's call to localhost is not a download.
    """
    segments = re.split(r";|&&|\|\||\||\n", _dockerfile_text())
    curl = re.compile(r"""(?<![\w-])curl\s+(?=[-"'$]|http)""")
    return [
        shlex.split(s[m.start() :])
        for s in segments
        if "localhost" not in s and (m := curl.search(s))
    ]


@pytest.mark.parametrize(
    ("statuses", "exit_code"), [([429, 429, 200], 0), ([404, 200], 22)]
)
def test_downloads_retry_a_temporary_refusal_but_not_a_404(
    tmp_path: Path, statuses: list[int], exit_code: int
) -> None:
    """The Dockerfile's own curl flags, against a local server (#2428)."""
    seen: list[int] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            seen.append(statuses[min(len(seen), len(statuses) - 1)])
            self.send_response(seen[-1])
            self.send_header("Retry-After", "1")
            body = b"payload" if seen[-1] == 200 else b"refused"
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args: object) -> None:
            pass

    commands = _download_commands()
    assert len(commands) == 2, "expected the rmux and Antigravity downloads"
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{server.server_port}/file"
        for argv in commands:
            if any(a.startswith("--retry") for a in argv):
                assert "--retry 5 --retry-max-time 300 " in shlex.join(argv)
            seen.clear()
            out = tmp_path / "download"
            out.unlink(missing_ok=True)
            argv = [url if a == "$url" or a.startswith("https://") else a for a in argv]
            assert url in argv, "the test must not download from the internet"
            argv[argv.index("-o") + 1] = str(out)
            result = subprocess.run(
                [*argv, "--noproxy", "*"], capture_output=True, timeout=60
            )
            assert result.returncode == exit_code, result.stderr
            assert seen == (statuses if exit_code == 0 else statuses[:1])
            if exit_code == 0:
                assert out.read_bytes() == b"payload"
            else:
                assert not out.exists()
    finally:
        server.shutdown()
        server.server_close()


def _shim(path: Path, body: str) -> None:
    path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    path.chmod(0o755)


@pytest.mark.parametrize(
    ("case", "with_rmux", "ok", "unpacked"),
    [
        ("good", "true", True, True),
        ("wrong checksum", "true", False, False),
        ("failed download", "true", False, False),
        ("no binary", "true", False, True),
        ("failed unpack", "true", False, True),
        ("good", "false", True, False),
    ],
)
def test_the_rmux_step_stops_at_the_first_failure(
    tmp_path: Path, case: str, with_rmux: str, ok: bool, unpacked: bool
) -> None:
    """The Dockerfile's own rmux `RUN`, with a fake download (#2429)."""
    [run] = [
        x
        for x in _dockerfile_text().splitlines()
        if x.startswith("RUN ") and "rmux.tar.gz" in x
    ]
    bin_dir, shims = tmp_path / "bin", tmp_path / "shims"
    bin_dir.mkdir()
    shims.mkdir()
    # Every path the step writes to moves into tmp_path.
    script = run.removeprefix("RUN ")
    script = script.replace("/usr/local/bin", str(bin_dir))
    script = script.replace("/tmp/rmux", f"{tmp_path}/work-rmux")
    assert "/usr/local/bin" not in script and "/tmp/rmux" not in script

    member = tmp_path / "member"
    _shim(member, "echo rmux")
    archive = tmp_path / "release.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        tar.add(member, arcname="other" if case == "no binary" else "rmux")
    sha = hashlib.sha256(archive.read_bytes()).hexdigest()

    fetch = 'while [ "$1" != -o ]; do shift; done; cp "$ARCHIVE" "$2"'
    _shim(shims / "curl", "exit 22" if case == "failed download" else fetch)
    _shim(shims / "uname", "echo x86_64")
    tar_ran = tmp_path / "tar-ran"
    unpack = f'touch "{tar_ran}"; "{shutil.which("tar")}" "$@"'
    # A tar that fails after writing the binary: only `set -e` sees that.
    _shim(shims / "tar", unpack + ("; exit 2" if case == "failed unpack" else ""))

    result = subprocess.run(
        ["sh", "-c", script],
        cwd=tmp_path,
        capture_output=True,
        timeout=60,
        env={
            "PATH": f"{shims}{os.pathsep}{os.environ['PATH']}",
            "ARCHIVE": str(archive),
            "WITH_RMUX": with_rmux,
            "RMUX_VERSION": "0.0.0",
            "RMUX_SHA256_AMD64": "0" * 64 if case == "wrong checksum" else sha,
        },
    )

    assert (result.returncode == 0) is ok, result.stderr
    assert tar_ran.exists() is unpacked
    assert (bin_dir / "rmux").exists() is (ok and with_rmux == "true")


@pytest.mark.parametrize(
    ("case", "ok"),
    [
        ("nothing to remove", True),
        ("removed", True),
        ("left over", False),
        ("failed check", False),
        ("no npm folder", False),
    ],
)
def test_a_foundry_copy_left_behind_stops_the_build(
    tmp_path: Path, case: str, ok: bool
) -> None:
    """The Dockerfile's own removal `RUN` (#2436)."""
    [run] = [
        x
        for x in _dockerfile_text().splitlines()
        if x.startswith("RUN ") and "foundry-local-sdk" in x
    ]
    # Every path the step touches moves into tmp_path.
    script = run.removeprefix("RUN ").replace("/home/nonroot", str(tmp_path))
    assert "/home/" not in script.replace(str(tmp_path), "")

    shims = tmp_path / "shims"
    shims.mkdir()
    npm = tmp_path / ".npm-global"
    if case != "no npm folder":
        (npm / "bin").mkdir(parents=True)
        _shim(npm / "bin" / "copilot", "exit 0")
    if case in ("removed", "left over", "failed check"):
        (npm / "lib" / "foundry-local-sdk").mkdir(parents=True)
    if case == "left over":
        _shim(shims / "rm", "exit 0")  # reports success, removes nothing
    if case == "failed check":
        # The removal works, the search that checks it does not.
        real = shutil.which("find")
        _shim(
            shims / "find", f'case "$*" in *-exec*) exec "{real}" "$@";; esac; exit 1'
        )

    env = {**os.environ, "PATH": f"{shims}{os.pathsep}{os.environ['PATH']}"}
    done = subprocess.run(["sh", "-c", script], env=env, capture_output=True, text=True)
    assert (done.returncode == 0) is ok, done.stderr
