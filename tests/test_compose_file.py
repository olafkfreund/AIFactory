"""docker-compose.yml passes .env through and survives a root-owned data folder (#2506).

No container runs here: the app's shell script from the compose file is run on
the host, with the data path swapped.
"""

import json
import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
DATA = "/home/nonroot/.aifactory"
HOST_DATA = "${AIFACTORY_DATA_DIR:-./data}"
SERVICES = yaml.safe_load((ROOT / "docker-compose.yml").read_text())["services"]


def _script() -> str:
    # compose fills in the host data folder; unset gives ./data
    script = SERVICES["app"]["command"][-1].replace(HOST_DATA, "./data")
    # compose would expand a lone $ itself; $$ is its escape for a literal one
    assert "$" not in script.replace("$$", ""), "unescaped $"
    return script.replace("$$", "$")


def test_env_file_is_passed_and_optional() -> None:
    assert SERVICES["app"]["env_file"] == [{"path": ".env", "required": False}]


def test_values_the_compose_file_depends_on_win_over_env_file() -> None:
    assert set(SERVICES["app"]["environment"]) >= {
        "HOME=/home/nonroot",
        "APP_HOST=0.0.0.0",
        "APP_PORT=3101",
        f"APP_PROJECTS_DATA_DIR={DATA}",
        "APP_BACKEND_PATH=/home/projects/MagesticAI/apps/backend",
        "APP_DEBUG=false",
    }


def test_data_folder_stays_out_of_git_and_the_image() -> None:
    assert "data/" in (ROOT / ".dockerignore").read_text().splitlines()
    assert "/data/" in (ROOT / ".gitignore").read_text().splitlines()


def test_no_exception_makes_docker_read_the_data_folder() -> None:
    """A wildcard before the last part makes Docker walk excluded folders too (#2599).

    It then stops on a folder only the container user may open, like data/gh.
    """
    lines = map(str.strip, (ROOT / ".dockerignore").read_text().splitlines())
    exceptions = [line.removesuffix("/**") for line in lines if line.startswith("!")]
    assert not [line for line in exceptions if set(line) & set("*?[")]


def _run_app_script(folder: Path) -> subprocess.CompletedProcess:
    script = _script().replace(DATA, str(folder))
    script = re.sub(r"exec \S+ -m server\.main", "echo STARTED", script)
    return subprocess.run(
        ["sh", "-c", script], capture_output=True, text=True, timeout=3
    )


def test_app_starts_at_once_on_a_writable_folder(tmp_path: Path) -> None:
    assert _run_app_script(tmp_path).stdout == "STARTED\n"


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write any folder")
def test_app_stops_with_the_command_on_an_unwritable_folder(tmp_path: Path) -> None:
    tmp_path.chmod(0o555)
    try:
        stopped = _run_app_script(tmp_path)
    finally:
        tmp_path.chmod(0o755)
    assert stopped.returncode == 1
    assert "STARTED" not in stopped.stdout
    command = stopped.stdout.splitlines()[-1].strip()
    assert command.startswith("docker run --rm --user 0 ")
    assert '-v "./data:/d"' in command and "-R 65532:65532 /d" in command
    assert command in (ROOT / "ContainerAPP.md").read_text().splitlines()


def test_printed_command_mounts_the_same_folder_as_the_app() -> None:
    assert f"{HOST_DATA}:{DATA}" in SERVICES["app"]["volumes"]
    assert f'-v "{HOST_DATA}:/d"' in SERVICES["app"]["command"][-1]


def test_the_stack_never_changes_an_owner_itself() -> None:
    assert list(SERVICES) == ["app"]
    # the only chown is in the printed text, between the heredoc markers
    before, _, rest = _script().partition("<<'EOF'\n")
    _, _, after = rest.partition("\nEOF\n")
    assert after and "chown" not in before + after


def test_app_command_matches_the_image_command() -> None:
    cmd = re.findall(r"^CMD (\[.*\])$", (ROOT / "Dockerfile").read_text(), re.M)[-1]
    assert f"exec {' '.join(json.loads(cmd))}" in _script()
