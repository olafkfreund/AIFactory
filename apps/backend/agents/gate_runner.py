"""
Trailing-gate runner (#376 solution D)
======================================

The two slowest steps of a build were the final ``mypy --strict`` and ``pytest``
gates: each ran as its own full agent turn that re-hydrates context, iterates,
and self-verifies. For a batched parallel wave that's wasteful — the gates only
need to run *once* over the merged result, and an agent should only be spun up
if a gate actually fails.

This module runs detected project gates **directly as subprocesses** (no agent
turn) and reports structured pass/fail. The caller decides what to do with a
failure (typically: hand the failing output to the existing QA/fix loop). It is
deliberately best-effort and side-effect-free beyond running the commands:
detection is conservative, missing tools are reported as *skipped* (not failed),
and nothing here ever mutates the plan or the repo.

Command execution is injected (``runner``) so the detection and
result-aggregation logic is unit-testable without spawning real processes.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import shlex
import subprocess
import tomllib
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from core.child_env import child_env
from core.contract_trust import ENV, HOLD_KEY, trusted_contract
from core.nix_env import _PY_PROJECT_MARKERS, nix_in_image
from core.nix_provisioner import DEFAULT_NIXPKGS, Manifest, python_version_note

from .committed_env import is_committed

if TYPE_CHECKING:
    from core.factory_sandbox import RunResult

logger = logging.getLogger(__name__)


# How long any single gate may run before we treat it as failed (seconds).
# The budget is 600s and can be raised without a release. The gate image
# (factory-runner-nix) bakes swift, kotlin, gradle and openjdk-21; why Swift
# hits the deadline is unknown (SPM fetching over git is a hypothesis), see
# #1737.
def _timeout_from_env(env: Mapping[str, str]) -> int:
    """Gate budget in seconds; 600 unless overridden. Pure, so it is testable
    without reloading the module (a reload swaps module identity and breaks
    every other test's monkeypatching)."""
    raw = (env.get("AIFACTORY_GATE_TIMEOUT_SECONDS") or "").strip()
    try:
        value = int(raw) if raw else 600
    except ValueError:
        return 600
    # 0 would time out every gate instantly and a negative value is invalid as
    # Kubernetes `activeDeadlineSeconds` — both are configuration mistakes, not
    # a deliberately short budget, so fall back the same as unparseable input.
    return value if value > 0 else 600


GATE_TIMEOUT_SECONDS = _timeout_from_env(os.environ)

# Max characters of captured output to retain per gate (keeps logs/markers sane).
_OUTPUT_TAIL_CHARS = 4000


@dataclass
class Gate:
    """A single verification command to run over the merged build."""

    name: str  # e.g. "mypy", "pytest"
    command: list[str]  # argv, e.g. ["mypy", "--strict", "."]
    # Exit code by which this gate reports "I could not determine anything".
    # Reported as *skipped*, never as *passed*, so a check that never really ran
    # reads differently from one that ran clean — otherwise a dead lane is
    # quieter than a failing one (#1123). None = no such code.
    skip_code: int | None = None
    # Where to run it. None = the project root. A monorepo keeps its build file
    # in the module (lanes/kotlin-core), and `gradle test` at the root finds no
    # build to run.
    cwd: Path | None = None


@dataclass
class GateResult:
    """Outcome of running one gate."""

    name: str
    passed: bool
    skipped: bool = False
    exit_code: int | None = None
    output_tail: str = ""

    @property
    def status(self) -> str:
        if self.skipped:
            return "skipped"
        return "passed" if self.passed else "failed"


def detect_gates(project_dir: Path) -> list[Gate]:
    """Detect likely lint/type/test gates from project marker files.

    Conservative on purpose — only well-known, low-risk commands. Returns an
    empty list when nothing recognizable is present (the caller then skips the
    gate step entirely).
    """
    gates: list[Gate] = []
    p = project_dir

    # --- Python ---
    has_pyproject = (p / "pyproject.toml").exists()
    has_mypy_cfg = (
        (p / "mypy.ini").exists()
        or (p / ".mypy.ini").exists()
        or (has_pyproject and _file_contains(p / "pyproject.toml", "[tool.mypy]"))
    )
    if has_mypy_cfg:
        gates.append(Gate("mypy", ["mypy", "."]))

    # A tests/ folder is Rust, Go and TypeScript layout too: alone it says nothing.
    has_pytest = (
        (p / "pytest.ini").exists()
        or (has_pyproject and _file_contains(p / "pyproject.toml", "[tool.pytest"))
        or (
            (p / "tests").is_dir()
            and (
                any(
                    (p / m).exists()
                    for m in (*_PY_PROJECT_MARKERS, *_REQUIREMENT_FILES)
                )
                or _has_python_test_below(p)
            )
        )
    )
    if has_pytest:
        gates.append(Gate("pytest", ["pytest", "-q"]))

    # --- Node / TypeScript ---
    pkg = p / "package.json"
    if pkg.exists():
        if (p / "tsconfig.json").exists():
            gates.append(Gate("tsc", ["npx", "--no-install", "tsc", "--noEmit"]))
        scripts = _package_scripts(pkg)
        if "lint" in scripts:
            gates.append(Gate("lint", ["npm", "run", "lint", "--if-present"]))
        test_script = str(scripts.get("test") or "")
        if _PY_TEST_RUNNER.search(test_script) and not _has_python_test_harness(p):
            # #1443: a JS project whose `test` script runs a Python runner. `npm
            # test` would only run pytest over JavaScript; fail with the reason
            # instead, so the QA fixer gets a defect it can act on.
            msg = (
                f'package.json "test" runs {test_script!r} but this is not a Python '
                "project; use the project's JS test runner"
            )
            gates.append(
                Gate(
                    "test-script-language",
                    ["sh", "-c", 'printf "%s\\n" "$0" >&2; exit 1', msg],
                )
            )
        elif "test" in scripts:
            gates.append(Gate("test", ["npm", "test", "--if-present"]))

    # --- Rust / Go ---
    if (p / "Cargo.toml").exists():
        gates.append(Gate("cargo-test", ["cargo", "test", "--quiet"]))
    if (p / "go.mod").exists():
        gates.append(Gate("go-test", ["go", "test", "./..."]))

    gates.extend(_descriptor_gates(p, already={g.name for g in gates}))
    for module_dir, build_system in _java_module_dirs(p):
        if build_system == "gradle" and any(
            gate.command
            and gate.command[0] == "gradle"
            and (gate.cwd or p).resolve() == module_dir.resolve()
            for gate in gates
        ):
            continue
        name = f"{build_system}-test"
        if module_dir != p:
            name += f":{module_dir.relative_to(p).as_posix()}"
        command = (
            ["mvn", "-B", "-q", "test"]
            if build_system == "maven"
            else ["gradle", "test", "--no-daemon", "--console=plain"]
        )
        gates.append(Gate(name, command, cwd=module_dir))

    return gates


# Curated lint commands (#1742). CI text never runs; others stay `skipped`.
_LINT_COMMANDS: dict[str, list[str]] = {
    "flake8": ["flake8"],
    "ktlint": ["ktlint"],
    "ruff": ["ruff", "check", "."],
}


def repo_lint_enabled(env: Mapping[str, str] = os.environ) -> bool:
    """AIFACTORY_REPO_LINT_GATE opt-in: lint can fail builds that pass today."""
    return env.get("AIFACTORY_REPO_LINT_GATE", "").lower() in ("1", "true", "yes")


def lint_gates(linters: list[str]) -> list[Gate]:
    """One gate per detected CI linter with a curated command; [] when off."""
    if not repo_lint_enabled():
        return []
    return [
        Gate(t, list(_LINT_COMMANDS[t]), skip_code=127)
        for t in linters
        if t in _LINT_COMMANDS
    ]


# Build files that mark the root of a module the descriptor's command can run in.
# Keyed by descriptor name, deliberately NOT one shared list: this fleet's repos
# are polyglot, and a generic marker at the root — a package.json beside
# lanes/kotlin-core — would capture the Kotlin gate and run `gradle test` in a
# directory with no Gradle build.
_MODULE_MARKERS_BY_LANGUAGE: dict[str, tuple[str, ...]] = {
    "kotlin": (
        "settings.gradle.kts",
        "settings.gradle",
        "build.gradle.kts",
        "build.gradle",
    ),
    "java": ("pom.xml", "settings.gradle.kts", "build.gradle.kts", "build.gradle"),
    "scala": ("build.sbt", "build.gradle.kts", "build.gradle"),
    "swift": ("Package.swift",),
    "rust": ("Cargo.toml",),
    "go": ("go.mod",),
    "python": ("pyproject.toml", "setup.py", "setup.cfg"),
    "javascript": ("package.json",),
    "typescript": ("package.json",),
}
_MODULE_MAX_DEPTH = 4
_MODULE_SKIP_DIRS = frozenset(
    {"node_modules", "vendor", "build", "dist", "target", "out", ".git", ".gradle"}
)


def _java_module_dirs(project_dir: Path) -> list[tuple[Path, str]]:
    """Find top-most Maven and Gradle modules independently."""
    modules = []
    for build_system, markers in (
        ("maven", {"pom.xml"}),
        ("gradle", {"build.gradle", "build.gradle.kts", "gradlew"}),
    ):
        for directory, dirs, files in os.walk(project_dir):
            module_dir = Path(directory)
            depth = len(module_dir.relative_to(project_dir).parts)
            dirs[:] = (
                []
                if depth >= _MODULE_MAX_DEPTH
                else sorted(
                    name
                    for name in dirs
                    # dot dirs: .git, .gradle and managed task worktrees
                    # (.aifactory/, .worktrees/) hold other checkouts
                    if name not in _MODULE_SKIP_DIRS and not name.startswith(".")
                )
            )
            if markers.intersection(files):
                modules.append((module_dir, build_system))
                dirs.clear()
    return modules


def _module_dir_for(project_dir: Path, language: str) -> Path | None:
    """The nearest directory holding a build file — the root, or a nested module.

    The hardcoded families above all test ``project_dir / marker``, so a repo
    whose build lives under lanes/ or services/ produced no gates at all.
    """
    markers = _MODULE_MARKERS_BY_LANGUAGE.get(language.lower())
    if not markers:
        return None
    for marker in markers:
        if (project_dir / marker).exists():
            return project_dir
    for depth in range(1, _MODULE_MAX_DEPTH + 1):
        prefix = "/".join(["*"] * depth)
        for marker in markers:
            for hit in sorted(project_dir.glob(f"{prefix}/{marker}")):
                relative = hit.relative_to(project_dir)
                if not _MODULE_SKIP_DIRS.intersection(relative.parts):
                    return hit.parent
    return None


def _descriptor_gates(project_dir: Path, *, already: set[str]) -> list[Gate]:
    """Gates from the detected languages' own descriptors.

    detect_gates knew Python, Node, Rust and Go, and nothing else — so a Kotlin
    project produced no gates, the gate step ran nothing, and the build reported
    success having executed no test at all (AIFactory#1491, #1496). Rather than
    hardcode another family, ask the language descriptor: it already declares
    the unit lane and its command, and says why when a lane cannot run.
    """
    try:
        from core.language_descriptors import resolve_language  # noqa: PLC0415
    except ImportError:
        try:
            from language_descriptors import resolve_language  # noqa: PLC0415
        except ImportError:
            return []
    try:
        from project.stack_detector import StackDetector  # noqa: PLC0415
    except ImportError:
        return []

    try:
        languages = StackDetector(project_dir).detect_all().languages or []
    except Exception as exc:  # noqa: BLE001 - detection must never break the build
        logger.info("[gate] stack detection failed (%s)", type(exc).__name__)
        return []

    out: list[Gate] = []
    for language in languages:
        descriptor = resolve_language(str(language))
        if descriptor is None:
            continue
        unit = descriptor.lane("unit")
        if unit is None or not unit.available or not unit.command:
            # A lane the descriptor marks unavailable states its reason; that is
            # an honest absence, not a gate.
            if unit is not None and not unit.available:
                logger.info(
                    "[gate] %s unit lane unavailable: %s", descriptor.name, unit.reason
                )
            continue
        name = f"{descriptor.name}-unit"
        if name in already:
            continue
        module_dir = _module_dir_for(project_dir, descriptor.name)
        if module_dir is None:
            # The language is present but its build file is not. Running its
            # command from the repo root would fail for a reason that has
            # nothing to do with the code under test.
            logger.info(
                "[gate] %s detected but no build file found; no gate", descriptor.name
            )
            continue
        out.append(Gate(name, shlex.split(unit.command), cwd=module_dir))
        already.add(name)
    return out


# A package.json `test` script that invokes a Python test runner (#1443).
_PY_TEST_RUNNER = re.compile(
    r"(^|[\s;&|])(pytest|py\.test|python3?\s+-m\s+(pytest|unittest))\b"
)
_HARNESS_SKIP_DIRS = frozenset({"node_modules", ".git"})


def _has_python_test_harness(p: Path, max_depth: int = 3) -> bool:
    """True when the project really carries Python tests (#1443)."""
    if (p / "pytest.ini").exists():
        return True
    if _file_contains(p / "setup.cfg", "[tool:pytest]"):
        return True
    if _file_contains(p / "pyproject.toml", "[tool.pytest"):
        return True

    def walk(d: Path, depth: int) -> bool:
        try:
            entries = list(d.iterdir())
        except OSError:
            return False
        for e in entries:
            if (
                e.is_file()
                and e.suffix == ".py"
                and (e.name.startswith("test_") or e.stem.endswith("_test"))
            ):
                return True
        if depth >= max_depth:
            return False
        return any(
            walk(e, depth + 1)
            for e in entries
            if e.is_dir() and e.name not in _HARNESS_SKIP_DIRS
        )

    return walk(p, 0)


def _has_python_test_below(root: Path) -> bool:
    """A Python test at any depth, outside dependency and build folders."""
    for _, dirs, files in os.walk(root):
        dirs[:] = [
            d
            for d in dirs
            if d not in _MODULE_SKIP_DIRS and d != "venv" and not d.startswith(".")
        ]
        if any(
            f.endswith(".py") and (f.startswith("test_") or f.endswith("_test.py"))
            for f in files
        ):
            return True
    return False


def _file_contains(path: Path, needle: str) -> bool:
    try:
        return needle in path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return False


def _package_scripts(pkg_path: Path) -> dict:
    try:
        import json

        return json.loads(pkg_path.read_text(encoding="utf-8")).get("scripts", {}) or {}
    except (OSError, ValueError):
        return {}


def _default_runner(
    command: list[str], cwd: Path, *, tail: int = _OUTPUT_TAIL_CHARS
) -> tuple[int | None, str]:
    """Run a command, returning (exit_code, combined_output_tail).

    exit_code is None when the tool is missing (FileNotFoundError) — the caller
    treats that as *skipped*, not failed.
    """
    try:
        proc = subprocess.run(
            command,
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=GATE_TIMEOUT_SECONDS,
        )
        combined = (proc.stdout or "") + (proc.stderr or "")
        return proc.returncode, combined[-tail:]
    except FileNotFoundError:
        return None, f"command not found: {command[0]}"
    except subprocess.TimeoutExpired:
        return 124, f"gate timed out after {GATE_TIMEOUT_SECONDS}s"


def _sandbox_runner(image: str) -> Callable[[list[str], Path], tuple[int | None, str]]:
    """Run a gate inside a per-task factory-sandbox container (RFC-0005 #61).

    Same ``(command, cwd) -> (exit_code, output_tail)`` contract as the host
    runner. The worktree is mounted rw at /work; exit 127 maps to None so a
    missing tool is still reported as *skipped*, matching the host runner.
    """
    from core.factory_sandbox import FactorySandbox

    network = os.environ.get("AIFACTORY_SANDBOX_NETWORK", "none")

    def run(command: list[str], cwd: Path) -> tuple[int | None, str]:
        try:
            res = FactorySandbox(image, network=network, repo_rw=True).run(
                [shlex.join(command)], workdir=str(cwd), timeout=GATE_TIMEOUT_SECONDS
            )
        except Exception as exc:  # noqa: BLE001 - sandbox issues are gate failures, never crashes
            return 1, f"factory-sandbox error: {exc}"
        code = None if res.exit_code == 127 else res.exit_code
        return code, res.output[-_OUTPUT_TAIL_CHARS:]

    return run


def _job_code(res: RunResult) -> int:
    """The gate's own exit code, but a missing tool (127) or a job without a code is 1."""
    if res.ok:
        return 0
    return 1 if res.exit_code in (0, 127) else res.exit_code


def _kube_runner(image: str) -> Callable[[list[str], Path], tuple[int | None, str]]:
    """Run a gate as an ephemeral k8s Job (#68 in-cluster backend). Same contract.

    The task worktree (``cwd``) is co-mounted into the Job via the data PVC's
    subPath (``AIFACTORY_SANDBOX_REPO_PVC``, default ``aifactory-data``; mount
    prefix ``AIFACTORY_DATA_ROOT``, default ``/home/nonroot/.aifactory``), so
    code-reading gates run against real files. Set the PVC to "" to disable the
    mount and run toolchain-only Jobs. Unlike the docker runner a missing tool
    (127) surfaces as a *failure* rather than *skipped* — acceptable, since a per-task
    image is expected to carry its own toolchain.
    """
    from core.kube_sandbox import KubeJobSandbox

    repo_pvc = os.environ.get("AIFACTORY_SANDBOX_REPO_PVC", "aifactory-data") or None
    data_root = os.environ.get("AIFACTORY_DATA_ROOT", "/home/nonroot/.aifactory")

    def run(command: list[str], cwd: Path) -> tuple[int | None, str]:
        try:
            res = KubeJobSandbox(image, repo_pvc=repo_pvc, data_root=data_root).run(
                [shlex.join(command)], workdir=str(cwd), timeout=GATE_TIMEOUT_SECONDS
            )
        except Exception as exc:  # noqa: BLE001 - sandbox issues are gate failures, never crashes
            return 1, f"kube-sandbox error: {exc}"
        return _job_code(res), res.output[-_OUTPUT_TAIL_CHARS:]

    return run


# #2647: the gate container is root because Nix writes /nix, and root reads every
# file, so a right "mode 000 gives an error" test failed. Nix stays root; the
# command ($1) runs as the owner of the worktree ($2), so a checkout never changes
# hands, or as 65532 when that is root. Only what root left there is handed over.
# HOME moves too. nix develop's TMPDIR is root's alone, and a shellHook may have
# put paths under it (GOCACHE), so that folder is handed over rather than left.
_AS_GATE_USER = f"""\
if [ "$(id -u)" = 0 ]; then
  p=$(nix build --no-link --print-out-paths 2>/dev/null \\
    {DEFAULT_NIXPKGS}#util-linux.bin | head -n1)
  u=$(stat -L -c %u "$2") g=$(stat -L -c %g "$2")
  [ "$u" != 0 ] || u=65532 g=65532
  t=
  case "${{TMPDIR:-}}" in /tmp/nix-shell.*) t=$TMPDIR ;; esac
  if [ -z "$p" ] || [ ! -x "$p/bin/setpriv" ]; then
    why="setpriv is not available"
  elif ! h=$(mktemp -d /tmp/gate-home.XXXXXX); then
    why="no temporary HOME could be made"
  elif ! chown -R "$u:$g" "$h" ${{t:+"$t"}} ||
    ! find -H "$2" -user 0 -exec chown -h "$u:$g" {{}} +; then
    why="root's files could not be handed to $u:$g"
  else
    # Tools that look the user up need an entry; the image's file is a link
    # into the store, so it becomes a copy first.
    if ! grep -q "^[^:]*:[^:]*:$u:" /etc/passwd; then
      [ ! -L /etc/passwd ] ||
        cp --remove-destination "$(readlink -f /etc/passwd)" /etc/passwd
      echo "gate:x:$u:$g::$h:/bin/sh" >> /etc/passwd
    fi
    export HOME="$h" USER=gate LOGNAME=gate
    exec "$p/bin/setpriv" --reuid="$u" --regid="$g" --clear-groups bash -c "$1"
  fi
  echo "[gate] $why: the command runs as root" >&2
fi
exec bash -c "$1"
"""


def _nix_wrap(
    command: list[str],
    *,
    mount: str = "/work",
    in_job: bool = False,
    frozen: bool = False,
) -> list[str]:
    """Wrap a gate command to run inside the per-task Nix dev shell (RFC-0005
    Tier A). ``in_job``: the command runs in our own gate container, where a root
    shell hands it to a normal user (#2647); never on a host. ``path:`` (not a
    bare dir) is REQUIRED for a co-mounted git worktree — a bare ref makes nix use
    the git fetcher, which rejects the repo on a uid mismatch and ignores the
    untracked generated flake.nix (proven live in TFactory 2026-06-17).
    ``frozen``: refuse an outdated flake.lock, Nix would update it in memory (#2692).
    """
    inner = shlex.join(command)
    script = [_AS_GATE_USER, "as-gate-user", inner, mount] if in_job else [inner]
    return [
        "nix",
        "develop",
        f"path:{mount}#default",
        *(["--no-update-lock-file"] if frozen else []),
        "--command",
        "bash",
        "-c",
        *script,
    ]


_STORE_ENV_VARS = (
    "S3_ENDPOINT",
    "S3_BUCKET",
    "S3_ACCESS_KEY",
    "S3_SECRET_KEY",
    "S3_REGION",
    # #2023: scoped STS session creds replace S3_ACCESS_KEY/S3_SECRET_KEY in the Job.
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
    "AWS_SESSION_TOKEN",
)


def _store_env() -> dict[str, str]:
    """The object-store vars the unpack initContainer needs, as present."""
    return {k: v for k in _STORE_ENV_VARS if (v := os.environ.get(k))}


def _packed_workspace_for(mount_root: Path) -> str | None:
    """Pack the worktree so a gate Job can unpack it; None when it cannot.

    AIFactory#1524: on the packed path the code lives in the build Job's own
    emptyDir, which no other pod can mount, and the gate cannot simply run
    in-process either — the build image's Nix store has no toolchain closure and
    no egress to fetch one, so `nix develop` tries to build gcc from source.
    Sending the code to the gate image (which does have the closure, and runs as
    root so nix can write its store) is what actually reaches a green gate.
    """
    if not os.environ.get("S3_ENDPOINT"):
        return None
    try:
        from core.artifact_store import (  # noqa: PLC0415
            ArtifactRef,
            ArtifactStore,
            pack_workspace,
        )

        ref = ArtifactRef(
            service="aifactory", job_id=f"gate-{mount_root.name}", role="workspace"
        )
        # Annotated: pack_workspace is untyped, so an unannotated binding
        # would leak Any out of a `str | None` function (mypy --strict).
        uri: str = pack_workspace(ArtifactStore(), ref, mount_root)
    except Exception as exc:  # noqa: BLE001 - packing must never crash a gate
        logger.warning("[gate] could not pack the worktree for a gate Job: %s", exc)
        return None
    logger.info("[gate] packed the worktree for the gate Job -> %s", uri)
    return uri


_PYTHON_GATES = frozenset({"pytest", "mypy", "python3"})  # python3: route-wiring
_NODE_GATES = frozenset({"npm", "npx"})
_TEST_GROUPS = ("test", "tests", "testing", "dev")
_REQUIREMENT_FILES = (
    "requirements.txt",
    "requirements-dev.txt",
    "requirements-test.txt",
)


def python_stand_in(env: dict[str, Any] | None, project_dir: Path) -> str | None:
    """The line naming a Python patch that stands in for the asked one, or None.

    Raises ProvisionError when no flake can be generated from ``env`` (#2649).
    A repo-owned flake and any backend but the Nix one are not judged.
    """
    from core.nix_env import (  # noqa: PLC0415
        _with_language_from_project,
        is_nix_environment,
        keeps_repo_flake,
    )

    if sandbox_backend() != "nixjob":
        return None
    if env is None or not is_nix_environment(env):
        return None
    if keeps_repo_flake(project_dir, Manifest.from_contract(env)):
        return None
    note: str | None = python_version_note(
        _with_language_from_project(env, project_dir)
    )
    return note


# pip does not get to say no: the `||` fallback below installs the dependencies
# alone and would test on a Python the project excludes (#2649).
_REQUIRES_PYTHON = (
    "import sys\n"
    "from pip._vendor.packaging.specifiers import SpecifierSet\n"
    'have = "%d.%d.%d" % sys.version_info[:3]\n'
    "if have not in SpecifierSet(sys.argv[1]):\n"
    '    sys.exit(f"requires-python {sys.argv[1]!r} excludes Python {have}, "\n'
    '             "which these checks would run on")\n'
)


def _python_install(root: Path) -> str | None:
    """The shell command that installs a Python project's packages, or None."""
    pip = "python -m pip install -q --disable-pip-version-check"
    files = [f for f in _REQUIREMENT_FILES if (root / f).is_file()]
    steps = [f"{pip} " + " ".join(f"-r {f}" for f in files)] if files else []
    try:
        doc = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    except (OSError, ValueError):  # none, or broken: the gate itself reports it
        doc = {}
    project = doc.get("project")
    if not isinstance(project, dict) and (
        "build-system" in doc or (root / "setup.py").is_file()
    ):
        steps.append(f"{pip} -e .")  # setup.py, setup.cfg or Poetry name the packages
    if isinstance(project, dict):
        spec = project.get("requires-python")
        if isinstance(spec, str):
            steps.insert(0, shlex.join(["python", "-c", _REQUIRES_PYTHON, spec]))
        extras = project.get("optional-dependencies") or {}
        groups = doc.get("dependency-groups") or {}
        names = [e for e in _TEST_GROUPS if e in extras]
        target = "." + (f"[{','.join(names)}]" if names else "")
        in_groups = "".join(f" --group {g}" for g in _TEST_GROUPS if g in groups)
        lists = [project.get("dependencies") or [], *(extras[e] for e in names)]
        wanted = [d for part in lists for d in part if isinstance(d, str)]
        step = f"{pip} -e {shlex.quote(target)}{in_groups}"
        if wanted or in_groups:
            # An app that is only started from its folder may not be installable.
            step += f" || {pip} {shlex.join(wanted)}{in_groups}"
        steps.append(f"{{ {step}; }}")
    return " && ".join(steps) or None


# The app's own version when its lock has one, else the shell's.
_PYTHON_LINTERS = frozenset({"ruff", "flake8"})
_CARGO_LOCKED = frozenset({"build", "check", "clippy", "test"})


# language of the lock -> the gates that install from it
_LOCKED_GATES = {
    "python": _PYTHON_GATES | _PYTHON_LINTERS,
    "node": _NODE_GATES,
    "go": frozenset({"go"}),
    "rust": frozenset({"cargo"}),
}


def _locked_groups(root: Path) -> str:
    """The test groups of a Python project, which uv leaves out unless named."""
    try:
        doc = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    groups = doc.get("dependency-groups") or {}
    return "".join(f" --group {g}" for g in _TEST_GROUPS if g in groups)


def locked_steps(command: list[str], root: Path) -> tuple[str, list[str]] | None:
    """What installs from the committed lock, and *command* as it then runs.

    None for a command that needs no packages of the app.
    """
    tool = command[0]
    if tool in _PYTHON_GATES or tool in _PYTHON_LINTERS:
        module = tool in ("pytest", "mypy")
        return (
            f"uv sync --locked --all-extras{_locked_groups(root)}"
            " && . .venv/bin/activate",
            ["python", "-m", *command] if module else command,
        )
    if tool in _NODE_GATES and (root / "package.json").is_file():
        return "npm ci --no-audit --no-fund --loglevel=error", command
    if tool == "go":
        return (
            "go mod tidy -diff && go mod verify",
            ["env", "GOFLAGS=-mod=readonly", *command],
        )
    if tool == "cargo" and len(command) > 1 and command[1] in _CARGO_LOCKED:
        return "cargo fetch --locked", [*command[:2], "--locked", *command[2:]]
    return None


def _with_locked_packages(
    command: list[str], root: Path, tree: Path | None = None
) -> list[str]:
    """``command`` with exactly the packages of the committed lock file (Factory#4091).

    *tree* is the whole checkout: a module may need files beside its own folder.
    """
    steps = locked_steps(command, root)
    if steps is None:
        return command
    setup, run = steps
    if command[0] == "cargo":  # it fetches what the lock names by itself
        return run
    up = shlex.quote(os.path.relpath(tree or root, root))
    inside = shlex.quote(os.path.relpath(root, tree or root))
    script = (
        "d=$(mktemp -d) && trap 'cd / && rm -rf \"$d\"' EXIT && "
        f'cd {up} && cp -R . "$d/app" && cd "$d/app/"{inside} && '
        f"{setup} && {shlex.join(run)}"
    )
    return ["bash", "-c", script]


def _with_project_packages(command: list[str], root: Path) -> list[str]:
    """``command`` with the project's own packages, which the Nix shell lacks (#2618).

    In a temporary copy, so neither the install nor the gate changes the build.
    """
    if command[0] in _PYTHON_GATES:
        install = _python_install(root)
        run = command if command[0] == "python3" else ["python", "-m", *command]
        # A venv made from the shell's venv sees the base Python's packages, not
        # its own: name them in a .pth file (#2649).
        purelib = "-c \"import sysconfig; print(sysconfig.get_path('purelib'))\""
        venv = (
            f'outer=${{VIRTUAL_ENV:+$("$VIRTUAL_ENV/bin/python" {purelib})}} && '
            'python -m venv --system-site-packages "$d/venv" && . "$d/venv/bin/activate" && '
            f'{{ [ -z "$outer" ] || echo "$outer" > "$(python {purelib})/_shell.pth"; }} && '
        )
    elif command[0] in _NODE_GATES and (root / "package.json").is_file():
        locked = (root / "package-lock.json").is_file()
        install = (
            f"npm {'ci' if locked else 'install'} --no-audit --no-fund --loglevel=error"
        )
        run, venv = command, ""
    else:
        return command
    if install is None:
        return command
    script = (
        "d=$(mktemp -d) && trap 'cd / && rm -rf \"$d\"' EXIT && "
        'cp -R . "$d/app" && cd "$d/app" && '
        f"{venv}{install} && {shlex.join(run)}"
    )
    return ["bash", "-c", script]


def _nix_kube_runner(
    image: str,
    *,
    locked: tuple[Path, str] | None = None,
    tail: int = _OUTPUT_TAIL_CHARS,
    job_only: bool = False,
) -> Callable[[list[str], Path], tuple[int | None, str]]:
    """k8s-Job gate runner that runs each gate inside the per-task Nix dev shell.

    Identical to ``_kube_runner`` except the gate command is wrapped in
    ``nix develop`` so the toolchain comes from the worktree's flake.nix (built by
    the planner/coder from the contract `environment`), not baked into the image.
    The build env thus matches TFactory's verify env — no drift. Requires
    flake.nix in the co-mounted worktree (materialize_flake_into writes it).

    ``locked``: folder and language whose gates install from the committed lock.
    ``tail``: how much of the output to keep, 0 for all of it. ``job_only``: fail
    where no Job can have the code, never run in this process.
    """
    from core.kube_sandbox import KubeJobSandbox, repo_is_mountable

    frozen = bool(locked) or job_only  # the app's own lock is delivered
    repo_pvc = os.environ.get("AIFACTORY_SANDBOX_REPO_PVC", "aifactory-data") or None
    data_root = os.environ.get("AIFACTORY_DATA_ROOT", "/home/nonroot/.aifactory")
    # RFC-0016 #197: opt-in warm /nix/store PVC so the toolchain closure persists
    # across Nix Jobs instead of cold-fetching each run. Absent/empty → cold
    # behavior (no mount), so nothing breaks if the PVC is not provisioned.
    # #253: but drop it when nix is baked into the image. This Job already mounts
    # the RWO repo PVC; adding the RWO nix-store PVC makes the pod unschedulable
    # whenever the two PVs stranded on different nodes (the live factory cluster:
    # aifactory-data on the server, aifactory-nix-store on the agent). See
    # nix_in_image for why the image is a sufficient /nix source.
    # Both gate paths drop the PVC when nix_in_image() is true. The build Job
    # forwards both variables (_PASSTHROUGH_BUILD_ENV, #1736), so this guard
    # sees the same values here as on the control plane; the build Job itself
    # mounts no store.
    nix_store_pvc = (
        None
        if nix_in_image()
        else (os.environ.get("AIFACTORY_NIX_STORE_PVC", "") or None)
    )
    if nix_store_pvc:
        logger.info("[gate] warm Nix store PVC %s mounted at /nix", nix_store_pvc)
    else:
        logger.info("[gate] no warm Nix store PVC — /nix resolves from image %s", image)

    def run(command: list[str], cwd: Path) -> tuple[int | None, str]:
        # Mount the directory that actually holds the flake, and step down into
        # the gate's own module from inside the shell. Mounting the module would
        # hide the flake from `nix develop path:/work#default`.
        mount_root = _flake_root_for(cwd)
        # Another module or language has no lock and keeps its own install.
        if locked and cwd == locked[0] and command[0] in _LOCKED_GATES[locked[1]]:
            argv = _with_locked_packages(command, cwd, mount_root)
        else:
            argv = _with_project_packages(command, cwd)
        argv = _mounted_at(argv, cwd, mount_root)
        if not repo_is_mountable(str(mount_root), data_root):
            # AIFactory#1491: on the packed path /work is a pod-local emptyDir, so
            # a nested Job mounting the data PVC would see no repo and run the
            # gate against an empty directory — a red that measured nothing.
            # Send the code to the gate Job instead (#1524).
            # The unpack initContainer must run the BUILD image (code + store
            # credentials). Without it there is no packed path to take, so say
            # that rather than dispatching a Job that cannot unpack.
            unpack_image = os.environ.get("AIFACTORY_BUILD_IMAGE") or ""
            packed = _packed_workspace_for(mount_root) if unpack_image else None
            if not unpack_image:
                logger.warning(
                    "[gate] AIFACTORY_BUILD_IMAGE is unset — cannot run the "
                    "unpack initContainer, so the gate cannot be sent the code"
                )
            if packed:
                try:
                    res = KubeJobSandbox(
                        image,
                        nix_store_pvc=nix_store_pvc,
                        workspace_uri=packed,
                        unpack_image=unpack_image,
                        store_env=_store_env(),
                    ).run(
                        [shlex.join(_nix_wrap(argv, in_job=True, frozen=frozen))],
                        timeout=GATE_TIMEOUT_SECONDS,
                    )
                except Exception as exc:  # noqa: BLE001 - sandbox issues are gate failures
                    return 1, f"nix-kube-sandbox error: {exc}"
                return _job_code(res), res.output[-tail:]
            if job_only:
                return (
                    1,
                    "no check Job can have the code: it is on no shared volume "
                    "and could not be packed",
                )
            # No object store configured: run the dev shell in-process. The
            # build image may lack the toolchain closure (#1524), in which case
            # this fails with a readable reason rather than a bare exit 1.
            logger.info(
                "[gate] %s is not on the data PVC and no object store is "
                "configured — running the Nix shell in-process",
                mount_root,
            )
            return _default_runner(
                _nix_wrap(argv, mount=str(mount_root), frozen=frozen),
                mount_root,
                tail=tail,
            )
        try:
            res = KubeJobSandbox(
                image,
                repo_pvc=repo_pvc,
                data_root=data_root,
                nix_store_pvc=nix_store_pvc,
            ).run(
                [shlex.join(_nix_wrap(argv, in_job=True, frozen=frozen))],
                workdir=str(mount_root),
                timeout=GATE_TIMEOUT_SECONDS,
            )
        except Exception as exc:  # noqa: BLE001 - sandbox issues are gate failures
            return 1, f"nix-kube-sandbox error: {exc}"
        return _job_code(res), res.output[-tail:]

    return run


def sandbox_backend() -> str | None:
    """The sandbox the gates run in, or None when they are host subprocesses."""
    if os.environ.get("AIFACTORY_SANDBOX_GATES", "").lower() not in (
        "1",
        "true",
        "yes",
    ):
        return None
    if not os.environ.get("AIFACTORY_SANDBOX_IMAGE", ""):
        logger.warning(
            "[gate] AIFACTORY_SANDBOX_GATES set but AIFACTORY_SANDBOX_IMAGE empty; using host runner"
        )
        return None
    return os.environ.get("AIFACTORY_SANDBOX_BACKEND", "docker").lower()


def _select_runner(
    *, locked: tuple[Path, str] | None = None
) -> Callable[[list[str], Path], tuple[int | None, str]]:
    """Default runner: host subprocess, unless AIFACTORY_SANDBOX_GATES routes gates
    into a per-task sandbox (#61 runtime adoption). OFF by default → no change.
    AIFACTORY_SANDBOX_BACKEND selects docker (host runtime) or kubejob (in-cluster).
    """
    backend = sandbox_backend()
    if backend:
        image = os.environ["AIFACTORY_SANDBOX_IMAGE"]
        if backend == "nixjob":
            logger.info(
                "[gate] routing gates through Nix k8s Job (RFC-0005 Tier A) image %s",
                image,
            )
            return _nix_kube_runner(image, locked=locked)
        if backend == "kubejob":
            logger.info("[gate] routing gates through k8s Job sandbox image %s", image)
            return _kube_runner(image)
        logger.info(
            "[gate] routing gates through docker factory-sandbox image %s", image
        )
        return _sandbox_runner(image)
    return _default_runner


def _flake_root_for(cwd: Path) -> Path:
    """The nearest ancestor of *cwd* holding a flake, or *cwd* itself.

    Only the Nix runner needs this: it mounts the cwd it is given at /work, and
    ``nix develop path:/work#default`` reads the flake from there. A gate runs in
    the module that holds its build file (lanes/kotlin-core), while
    materialize_flake_into writes the flake at the worktree root — so mounting
    the module made nix look for a flake inside it and report

        error: path '/nix/store/…-source/flake.nix' does not exist

    with a store hash that never moved however the root was edited, because the
    root was not what it was reading (AIFactory#1491).
    """
    for candidate in (cwd, *cwd.parents):
        if (candidate / "flake.nix").exists():
            return candidate
    return cwd


def _mounted_at(command: list[str], cwd: Path, mount_root: Path) -> list[str]:
    """``command``, entered from *mount_root* instead of *cwd*."""
    if mount_root == cwd:
        return command
    try:
        relative = cwd.relative_to(mount_root)
    except ValueError:
        return command
    return ["bash", "-c", f"cd {shlex.quote(str(relative))} && {shlex.join(command)}"]


async def run_gates(
    project_dir: Path,
    gates: list[Gate] | None = None,
    *,
    runner: Callable[[list[str], Path], tuple[int | None, str]] | None = None,
) -> list[GateResult]:
    """Run gates once over the merged build and return structured results.

    Args:
        project_dir: The task worktree to run gates in.
        gates: Gates to run; auto-detected from ``project_dir`` when omitted.
        runner: Injectable ``(command, cwd) -> (exit_code, output_tail)`` for
            tests. ``exit_code is None`` means the tool was missing → skipped.

    Returns:
        One GateResult per gate (empty list if no gates detected). Never raises
        on a gate failure — failure is data, returned to the caller.
    """
    if gates is None:
        gates = detect_gates(project_dir)
    if not gates:
        return []

    run = runner or _select_runner()
    results: list[GateResult] = []
    for gate in gates:
        exit_code, output = await asyncio.to_thread(
            run, gate.command, gate.cwd or project_dir
        )
        if exit_code is None or exit_code == gate.skip_code:
            results.append(
                GateResult(gate.name, passed=True, skipped=True, output_tail=output)
            )
            logger.info(
                "[gate] %s skipped (%s)",
                gate.name,
                "tool not available" if exit_code is None else "nothing determined",
            )
            continue
        passed = exit_code == 0
        results.append(
            GateResult(
                gate.name,
                passed=passed,
                exit_code=exit_code,
                output_tail=output,
            )
        )
        logger.info(
            "[gate] %s %s (exit %s)",
            gate.name,
            "passed" if passed else "FAILED",
            exit_code,
        )
    return results


def summarize_gates(results: list[GateResult]) -> str:
    """One-line human summary, e.g. 'mypy: passed, pytest: FAILED, tsc: skipped'."""
    return ", ".join(f"{r.name}: {r.status}" for r in results) or "no gates detected"


def failing_gates(results: list[GateResult]) -> list[GateResult]:
    """Gates that actually failed (skipped tools are not failures)."""
    return [r for r in results if not r.passed and not r.skipped]


# -----------------------------------------------------------------------------
# Recorded-evidence helpers (AIFactory#1496)
# -----------------------------------------------------------------------------
#
# `_run_trailing_gates_if_build_complete` (agents/coder.py) writes the outcome
# of the one gate run a build gets to `<spec_dir>/.trailing_gates_done` --
# either a `summarize_gates` string or the sentence "no gates detected ...".
# That file is the only OBJECTIVE record of whether a verification command
# executed: everything else (an agent's own prose, a self-reported
# `tests_passed` dict) is the agent's word about its own work, which is
# exactly what #1496 showed cannot be trusted -- a coder that plainly said "no
# JVM/Kotlin/Gradle toolchain is available ... I cannot execute the suite" was
# still followed by an `update_qa_status(status="approved")` call.
#
# These helpers are the single place that reads that record, so the tool that
# WRITES a QA sign-off (agents/tools_pkg/tools/qa.py) and the CLI banner that
# reports a coder's own pre-approval (cli/build_commands.py) agree on what
# counts as evidence.
#
# #1545: the marker alone is not proof it describes THIS tree. Worktree setup
# copies the whole spec dir (marker included), and the web sync republishes
# files into a resumed build's spec dir -- either can carry a marker written
# for a different commit into a build it never ran a gate against. The marker
# is now bound to the git HEAD sha of the directory the gates actually ran in
# (`gate_dir_for`) at write time, and a read only counts it as evidence when
# that sha still matches the CURRENT tree. This also fixes the "QA-fixer
# iterations compound it" half of #1545: the marker previously gated
# `_run_trailing_gates_if_build_complete` on existence alone, so a build that
# kept fixing and re-committing after the one gate run never got the gates
# re-run. Binding on HEAD sha makes a new commit invalidate the marker and
# retrigger the gate run.


def gate_dir_for(spec_dir: Path, project_dir: Path) -> Path:
    """Where trailing gates actually run for a build (#597).

    The task worktree a parallel wave (or the serial post-loop call) merges
    into, falling back to `project_dir` when there is none. The single
    definition shared by the writer
    (agents/coder.py::_run_trailing_gates_if_build_complete) and every reader
    of the marker it writes, so both agree on which tree's HEAD the evidence
    is bound to.
    """
    worktree = project_dir / ".aifactory" / "worktrees" / "tasks" / spec_dir.name
    return worktree if worktree.exists() else project_dir


def _current_head_sha(gate_dir: Path) -> str | None:
    """Git HEAD sha of `gate_dir`, or None when it cannot be determined.

    Best-effort: a missing git binary, a non-git directory, or any other
    subprocess failure must not raise -- it makes the tree binding below a
    no-op ("cannot verify") rather than crashing evidence collection.
    """
    try:
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"],  # noqa: S607
            cwd=gate_dir,
            env=child_env(),
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    sha = result.stdout.strip()
    return sha or None


def _task_branch_shas(project_dir: Path, spec_name: str) -> set[str]:
    """Tip shas of the task branch ``aifactory/<spec>`` in `project_dir` (#1550).

    Lets a reader with no working copy of the task (the web-server merger, a
    packed-path build whose Job tree is gone) still name the tree the evidence
    is about. Both the local branch and ``origin/aifactory/<spec>`` count: the
    co-mount path commits locally and never pushes, while the packed path
    pushes to origin and leaves the control plane's local ref stale or absent
    (the merger fetches it before it reads evidence). Same best-effort contract
    as `_current_head_sha`: an unresolvable ref contributes nothing.
    """
    shas: set[str] = set()
    for ref in (
        f"refs/heads/aifactory/{spec_name}",
        f"refs/remotes/origin/aifactory/{spec_name}",
    ):
        try:
            # Fixed argv, no shell; only the ref name varies, and it is a ref lookup.
            result = subprocess.run(  # noqa: S603
                ["git", "rev-parse", "--verify", "--quiet", ref],  # noqa: S607
                cwd=project_dir,
                env=child_env(),
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        sha = result.stdout.strip() if result.returncode == 0 else ""
        if sha:
            shas.add(sha)
    return shas


def plan_environment(spec_dir: Path) -> dict[str, Any] | None:
    """The `environment` block that the gates use.

    The contract's when it is to be committed: AIFactory's own planner leaves it out of
    the plan (#2691). Else the plan's. Not the contract's: it is always ``generated``,
    which would replace a repository's own flake. Never that of a held contract: the
    build notes the hold in the plan, for processes without the server's verdict.
    """
    try:
        plan = json.loads((spec_dir / "implementation_plan.json").read_text("utf-8"))
    except (OSError, ValueError):
        plan = None
    plan = plan if isinstance(plan, dict) else {}
    state, contract, _ = trusted_contract(spec_dir)
    held = plan.get(HOLD_KEY) or (ENV in os.environ and state == "hold")
    if isinstance(contract, dict) and not held:
        asked = contract.get("environment")
        if isinstance(asked, dict) and is_committed(asked):
            return asked
    env = plan.get("environment")
    return env if isinstance(env, dict) else None


def _environment_digest(spec_dir: Path) -> str:
    env = plan_environment(spec_dir)
    if env is None:
        return "-"
    text = json.dumps(env, sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def _effective_runner() -> str:
    return sandbox_backend() or "host"


def marker_stamp(spec_dir: Path) -> str:
    """What a gate run is judged by; take it when the run is dispatched."""
    return f"{_environment_digest(spec_dir)} {_effective_runner()}"


def _task_branch_moved_on(project_dir: Path, spec_name: str, recorded: str) -> bool:
    """`project_dir` has the task branch, with commits after `recorded` (#2691).

    QA gets the task's own checkout. Origin may still have the older commit there.
    """

    def git(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(  # noqa: S603 - fixed arguments, a branch and a sha
            ["git", *args],  # noqa: S607
            cwd=project_dir,
            env=child_env(),
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )

    try:
        branch = git("symbolic-ref", "--quiet", "--short", "HEAD").stdout.strip()
        return (
            branch == f"aifactory/{spec_name}"
            and _current_head_sha(project_dir) != recorded
            and git("merge-base", "--is-ancestor", recorded, "HEAD").returncode == 0
        )
    except (OSError, subprocess.SubprocessError):
        return False


def write_trailing_gate_marker(
    spec_dir: Path,
    gate_dir: Path,
    evidence: str,
    note: str | None = None,
    stamp: str | None = None,
) -> None:
    """Persist gate evidence bound to `gate_dir`'s current tree (#1545).

    The marker's first line is the tree identifier the evidence was recorded
    against: `gate_dir`'s git HEAD sha, or "-" when it could not be
    determined. `trailing_gate_evidence` only returns evidence whose
    identifier still matches the CURRENT tree, so a marker copied in from a
    different build (worktree setup, web sync, a resumed build) reads as no
    evidence at all rather than a stale pass.

    The same line holds a digest of the plan's environment, so a changed
    version is not answered by an old run. ``note`` goes on its own line: the
    readers parse outcomes out of the evidence line (#2649).
    """
    sha = _current_head_sha(gate_dir) or "-"
    marker = spec_dir / ".trailing_gates_done"
    head = f"{sha} {stamp or marker_stamp(spec_dir)}"
    extra = f"{note}\n" if note else ""
    marker.write_text(f"{head}\n{evidence}\n{extra}", encoding="utf-8")


def trailing_gate_marker_is_current(
    spec_dir: Path,
    gate_dir: Path,
    *,
    project_dir: Path | None = None,
    same_runner: bool = False,
) -> bool:
    """True when the recorded marker is bound to `gate_dir`'s CURRENT HEAD.

    #1550: when the caller has no working copy of the task (`gate_dir_for`
    fell back to `project_dir`), `project_dir`'s HEAD is some other branch
    (main, on the control plane) and never matches. The task branch tip is the
    tree the evidence is about there, so a marker recorded for that tip also
    counts. Where a task worktree exists the HEAD check alone decides, as
    before -- that worktree IS the branch, and its HEAD is the stricter read.

    Also true when the binding cannot be checked at all -- no marker sha was
    recorded ("-"), or `gate_dir`'s HEAD cannot be read now. Git is not always
    available (tests, a non-git checkout); treating "cannot verify" as "stale"
    would fail this guard closed somewhere it was never meant to reach. That is
    a known, documented gap: a build that never sits inside a git checkout
    gets no protection from this binding.
    """
    marker = spec_dir / ".trailing_gates_done"
    try:
        text = marker.read_text(encoding="utf-8")
    except (OSError, ValueError):
        return False
    head = text.split("\n", 1)[0].split()
    recorded_sha = head[0] if head else ""
    recorded_env = head[1] if len(head) > 1 else "-"
    # Only the cache asks for the runner: a reader may have no sandbox settings.
    if recorded_env != _environment_digest(spec_dir) or (
        same_runner and head[2:3] != [_effective_runner()]
    ):
        return False
    if not recorded_sha or recorded_sha == "-":
        return True
    if (
        project_dir is not None
        and gate_dir == project_dir
        and recorded_sha in _task_branch_shas(project_dir, spec_dir.name)
        and not _task_branch_moved_on(project_dir, spec_dir.name, recorded_sha)
    ):
        return True
    current_sha = _current_head_sha(gate_dir)
    if current_sha is None:
        return True
    return recorded_sha == current_sha


def trailing_gate_evidence(spec_dir: Path, project_dir: Path) -> str | None:
    """What the trailing gate step recorded for the CURRENT tree, or None.

    Absence of the file means the step did not run at all (e.g. the build
    never reached "all subtasks complete", or bypassed the coder loop
    entirely). Evidence recorded for a tree other than the current one (see
    module note above, #1545) is likewise treated as absent -- it is not
    proof about THIS build.
    """
    gate_dir = gate_dir_for(spec_dir, project_dir)
    marker = spec_dir / ".trailing_gates_done"
    try:
        text = marker.read_text(encoding="utf-8").strip()
    except (OSError, ValueError):
        # ValueError covers UnicodeDecodeError on a corrupt marker. Unreadable
        # evidence is no evidence -- the safe answer -- but reading it must
        # never raise into the caller.
        return None
    if not text:
        return None
    if not trailing_gate_marker_is_current(spec_dir, gate_dir, project_dir=project_dir):
        return None
    _, _, evidence = text.partition("\n")
    evidence = evidence.strip().split("\n", 1)[0]  # not the note under it
    return evidence or None


# The only outcomes `GateResult.status` (and therefore `summarize_gates`) ever
# emits. Anything else in a marker is not a real gate result — either a hand
# edit or a corrupted/truncated write — and must not be read as one.
_KNOWN_GATE_OUTCOMES = frozenset({"passed", "failed", "skipped"})


def gate_outcomes(evidence: str) -> list[str]:
    """The per-gate outcomes in a recorded summary, or [] if it does not parse."""
    return [
        part.split(":", 1)[1].strip() for part in evidence.split(",") if ":" in part
    ]


def evidence_shows_an_executed_gate(evidence: str | None) -> bool:
    """True when the recorded evidence contains a gate that actually ran.

    A gate whose tool is missing is reported `skipped`, and `summarize_gates`
    renders a suite of nothing but skips as a pass. Seen live: the build Job
    lacked the sandbox env, so every gate fell to a plain host subprocess with
    no toolchain and the run recorded

        kotlin-unit: skipped, swift-unit: skipped

    which is not verification — it is the same empty result as "no gates
    detected", wearing the word `passed` (#1491). #597's rule is that a skipped
    gate must be visible and never silently green; this applies it to the
    record a QA sign-off is checked against.

    An outcome outside {passed, failed, skipped} — e.g. a malformed marker
    read back as ``pytest: unknown`` — fails CLOSED: it is not `skipped`, so
    the naive "any non-skipped outcome" reading would count it as an executed,
    PASSING gate. A record this tool cannot parse is not evidence (#1545).
    """
    if not evidence:
        return False
    if evidence.startswith("no gates detected"):
        return False
    outcomes = gate_outcomes(evidence)
    if not outcomes:
        return False
    if any(outcome not in _KNOWN_GATE_OUTCOMES for outcome in outcomes):
        return False
    return any(outcome != "skipped" for outcome in outcomes)


def gate_outcomes_include_a_failure(evidence: str | None) -> bool:
    """True when any gate in the recorded summary failed."""
    if not evidence:
        return False
    return any(outcome == "failed" for outcome in gate_outcomes(evidence))
