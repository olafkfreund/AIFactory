"""Pytest fixtures for P0 docker acceptance tests.

Tests are marked `@pytest.mark.docker` and `@pytest.mark.slow`. Default
CI (`-m "not slow"`) excludes them. The new `docker-acceptance` CI job
opts in with `-m docker`.

The `built_image` session fixture builds the Chainguard Dockerfile once
per test session and yields the image tag. Tests skip cleanly while
P0.1 is pending (Dockerfile.chainguard doesn't exist yet).
"""

from __future__ import annotations

import os
import sys
from collections.abc import Generator

import pytest

from tests.docker.helpers import (
    DOCKERFILE_PATH,
    build_or_reuse,
    docker_available,
    docker_kill,
)

IMAGE_TAG = "aifactory:p0-test"


@pytest.fixture(scope="session", autouse=True)
def _real_docker_config() -> Generator[None]:
    """The registry login and Docker context live in the real home (#2388)."""
    real_home = sys.modules["temp_home"].REAL_HOME
    with pytest.MonkeyPatch.context() as patch:
        if "DOCKER_CONFIG" not in os.environ:
            patch.setenv("DOCKER_CONFIG", f"{real_home}/.docker")
        yield


@pytest.fixture(scope="session")
def built_image() -> str:
    """Build the P0 image once per session; return its tag.

    Skips when Docker isn't available. Dockerfile is expected to exist
    post-P0.1; if it doesn't, that's a real failure of the codebase, not
    a skip condition.
    """
    if not docker_available():
        pytest.skip("Docker not available on this host")
    if not DOCKERFILE_PATH.exists():
        pytest.fail(f"{DOCKERFILE_PATH} not found")

    # Pin the runtime stage: the Dockerfile's last stage is now ``build-runtime``
    # (the -nix variant), but P0 acceptance asserts on the deployed image.
    try:
        result = build_or_reuse(DOCKERFILE_PATH, IMAGE_TAG, target="runtime")
    except RuntimeError as exc:
        pytest.fail(str(exc))
    if result is not None and result.returncode != 0:
        pytest.fail(
            f"docker build failed (exit {result.returncode}):\n"
            f"--- stdout ---\n{result.stdout}\n--- stderr ---\n{result.stderr}"
        )
    return IMAGE_TAG


@pytest.fixture
def container_name(request: pytest.FixtureRequest):
    """Per-test container name; cleaned up after the test."""
    name = f"aifactory-p0-test-{request.node.name}"
    yield name
    docker_kill(name)


@pytest.fixture
def free_port() -> int:
    """Pick an unused TCP port on the host.

    Avoids collisions with a developer's locally-running AIFactory backend
    (port 3101). Tests that publish the container's 3101 to a host port
    MUST use this fixture and poll that host port — never hardcode 3101.
    """
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("", 0))
        return s.getsockname()[1]
