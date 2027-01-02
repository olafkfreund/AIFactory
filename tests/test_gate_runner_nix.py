"""RFC-0005 Tier A: nixjob gate backend wraps gates in `nix develop path:/work`."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "apps" / "backend"))

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest  # noqa: E402
from agents.gate_runner import (  # noqa: E402
    _nix_kube_runner,
    _nix_wrap,
    _select_runner,
    _with_project_packages,
)
from core.nix_env import (  # noqa: E402
    environment_of,
    is_nix_environment,
    materialize_flake_into,
    nix_in_image,
)

_NIX_ENV = {
    "language": "python",
    "system_packages": ["chromium"],
    "verify_commands": ["pytest -q"],
    "provisioning": {"method": "nix", "ref": "flake.nix", "generated": True},
}


def test_nix_wrap_uses_path_ref():
    argv = _nix_wrap(["pytest", "-q"])
    assert argv[:3] == ["nix", "develop", "path:/work#default"], argv
    assert argv[-3:] == ["bash", "-c", "pytest -q"], argv  # no user switch on a host
    assert _nix_wrap(["pytest", "-q"], in_job=True)[-2:] == ["pytest -q", "/work"]
    # #2692: only a delivered lock must fit; a generated flake may have none
    assert "--no-update-lock-file" not in argv
    assert "--no-update-lock-file" in _nix_wrap(["pytest"], frozen=True)


def _run_as_user_script(
    tmp_path,
    *,
    uid: str,
    has_setpriv: bool,
    command: str,
    owner: str = "0",
    broken: str = "",
    tmpdir: str = "/tmp/nix-shell.abc",
):
    """Run the wrapper's script with `id`, `stat`, `find`, `chown` and co. stubbed."""
    stubs = tmp_path / "bin"
    stubs.mkdir()
    store = tmp_path / "util-linux"
    (store / "bin").mkdir(parents=True)
    bodies = {
        stubs / "id": f"echo {uid}",
        stubs / "nix": f"echo {store}" if has_setpriv else "exit 1",
        stubs / "stat": f"echo {owner}",
        stubs / "find": f'echo "$*" >> {tmp_path}/find.log',
        stubs / "chown": f'echo "$*" >> {tmp_path}/chown.log',
    }
    if has_setpriv:
        bodies[store / "bin" / "setpriv"] = (
            f'echo "$1 $2 $3" > {tmp_path}/setpriv.log; shift 3; exec "$@"'
        )
    if broken:
        bodies[stubs / broken] = "exit 1"
    for path, body in bodies.items():
        path.write_text(f"#!/bin/sh\n{body}\n")
        path.chmod(0o755)
    argv = _nix_wrap(["bash", "-c", command], mount=str(tmp_path / "wt"), in_job=True)
    # The script must never see this machine's /etc/passwd.
    # Nor may it write to the real /tmp.
    argv = [
        a.replace("/etc/passwd", str(tmp_path / "passwd")).replace(
            "/tmp/gate-home", str(tmp_path / "gate-home")
        )
        for a in argv
    ]
    (tmp_path / "passwd").write_text("root:x:0:0::/root:/bin/sh\n")
    proc = subprocess.run(
        argv[argv.index("--command") + 1 :],
        env={
            "PATH": f"{stubs}:{os.environ['PATH']}",
            "HOME": "/root",
            "TMPDIR": tmpdir,
        },
        capture_output=True,
        text=True,
    )
    return proc.returncode, proc.stdout + proc.stderr


@pytest.mark.parametrize(("owner", "runs_as"), [("0", "65532"), ("1000", "1000")])
def test_nix_wrap_runs_the_command_as_the_worktree_owner(tmp_path, owner, runs_as):
    """#2647: root reads every file, so a right mode-000 test failed in the gate."""
    code, out = _run_as_user_script(
        tmp_path,
        uid="0",
        has_setpriv=True,
        command='echo "$HOME $TMPDIR"; exit 7',
        owner=owner,
    )
    assert code == 7, out  # the command's own exit code
    home, tmpdir = out.split()
    assert home.startswith(str(tmp_path / "gate-home.")), out
    assert tmpdir == "/tmp/nix-shell.abc", out  # a shellHook's paths stay right
    assert (tmp_path / "setpriv.log").read_text().split() == [
        f"--reuid={runs_as}",
        f"--regid={runs_as}",
        "--clear-groups",
    ]
    ids = f"{runs_as}:{runs_as}"
    owned = (tmp_path / "chown.log").read_text().split()
    assert owned == ["-R", ids, home, tmpdir]  # never the whole worktree
    handed = (tmp_path / "find.log").read_text().strip()
    assert handed == f"-H {tmp_path / 'wt'} -user 0 -exec chown -h {ids} {{}} +"
    entry = (tmp_path / "passwd").read_text().splitlines()[-1]
    assert entry == f"gate:x:{runs_as}:{runs_as}::{home}:/bin/sh"


@pytest.mark.parametrize("tmpdir", ["/tmp", "/srv/shared", ""])
def test_nix_wrap_hands_over_only_nix_develops_own_tmpdir(tmp_path, tmpdir):
    code, out = _run_as_user_script(
        tmp_path, uid="0", has_setpriv=True, command="true", tmpdir=tmpdir
    )
    assert code == 0, out
    home = str(next(tmp_path.glob("gate-home.*")))
    assert (tmp_path / "chown.log").read_text().split() == ["-R", "65532:65532", home]


def test_nix_wrap_without_setpriv_runs_as_before_and_says_so(tmp_path):
    code, out = _run_as_user_script(
        tmp_path, uid="0", has_setpriv=False, command='echo "$HOME"; exit 3'
    )
    assert code == 3, out
    assert out.count("setpriv is not available") == 1 and "/root" in out, out


@pytest.mark.parametrize(
    ("broken", "why"),
    [("mktemp", "no temporary HOME"), ("find", "could not be handed to 65532")],
)
def test_nix_wrap_names_what_failed(tmp_path, broken, why):
    code, out = _run_as_user_script(
        tmp_path,
        uid="0",
        has_setpriv=True,
        command="exit 4",
        broken=broken,
    )
    assert code == 4, out
    assert why in out and "setpriv" not in out, out
    assert not (tmp_path / "setpriv.log").exists()


def test_nix_wrap_leaves_a_non_root_caller_alone(tmp_path):
    """A gate image that is not root cannot setpriv."""
    code, out = _run_as_user_script(
        tmp_path, uid="65532", has_setpriv=True, command='echo "$HOME"'
    )
    assert (code, out.strip()) == (0, "/root"), out
    assert not (tmp_path / "setpriv.log").exists()
    assert not (tmp_path / "chown.log").exists()


def test_nixjob_backend_selected(monkeypatch):
    monkeypatch.setenv("AIFACTORY_SANDBOX_GATES", "1")
    monkeypatch.setenv("AIFACTORY_SANDBOX_IMAGE", "ghcr.io/x/nix:latest")
    monkeypatch.setenv("AIFACTORY_SANDBOX_BACKEND", "nixjob")
    runner = _select_runner()
    # nixjob returns the inner closure (not the default/host runner)
    assert callable(runner) and runner.__qualname__.startswith("_nix_kube_runner")


def test_materialize_flake_into(tmp_path):
    assert is_nix_environment(_NIX_ENV)
    assert materialize_flake_into(tmp_path, _NIX_ENV) is True
    flake = (tmp_path / "flake.nix").read_text()
    assert "playwright-test" in flake and "FONTCONFIG_FILE" in flake, flake


def test_materialize_noop_for_non_nix(tmp_path):
    assert (
        materialize_flake_into(tmp_path, {"provisioning": {"method": "image"}}) is False
    )
    assert not (tmp_path / "flake.nix").exists()


def test_environment_of():
    assert environment_of({"environment": _NIX_ENV}) == _NIX_ENV
    assert environment_of({}) is None
    assert environment_of(None) is None


def test_repo_owned_flake_respected(tmp_path):
    (tmp_path / "flake.nix").write_text("# hand-written\n")
    env = dict(_NIX_ENV, provisioning={"method": "nix", "generated": False})
    assert materialize_flake_into(tmp_path, env) is True
    assert (tmp_path / "flake.nix").read_text() == "# hand-written\n"  # not overwritten


# A worktree that really is on the data PVC. `/work` is NOT: on the packed path
# it is a pod-local emptyDir, and a gate there runs locally instead of being
# dispatched to a Job that would see no repo (AIFactory#1491).
_MOUNTABLE = Path("/home/nonroot/.aifactory/workspaces/p/worktrees/tasks/007")


def _capture_sandbox(monkeypatch) -> dict:
    """Swap KubeJobSandbox for a recorder; returns the kwargs it was built with."""
    seen: dict = {}

    class _FakeSandbox:
        def __init__(self, image, **kwargs):
            seen["image"] = image
            seen.update(kwargs)

        def run(self, *_a, **_k):
            return SimpleNamespace(ok=True, exit_code=0, output="ok")

    import core.kube_sandbox as ks

    monkeypatch.setattr(ks, "KubeJobSandbox", _FakeSandbox)
    return seen


def test_gate_drops_warm_store_pvc_when_nix_in_image(monkeypatch):
    """#253: with /nix baked into the image the gate Job must NOT mount the warm
    store. It already mounts the RWO repo PVC; the RWO nix-store PVC strands its
    PV on whichever node first consumed it, and when the two land on different
    nodes (the live cluster: data on the server, nix-store on the agent) no node
    satisfies both and the pod is unschedulable forever.
    """
    seen = _capture_sandbox(monkeypatch)
    monkeypatch.setenv("AIFACTORY_NIX_STORE_PVC", "aifactory-nix-store")
    monkeypatch.setenv("AIFACTORY_PACKED_NIX_IN_IMAGE", "true")
    _nix_kube_runner("ghcr.io/x/nix:latest")(["pytest", "-q"], _MOUNTABLE)
    assert seen["nix_store_pvc"] is None, seen
    assert seen["repo_pvc"] == "aifactory-data", seen  # repo co-mount unchanged


def test_gate_keeps_warm_store_pvc_when_flag_off(monkeypatch):
    """Default OFF stays warm — this fix must not silently drop the cache."""
    seen = _capture_sandbox(monkeypatch)
    monkeypatch.setenv("AIFACTORY_NIX_STORE_PVC", "aifactory-nix-store")
    monkeypatch.delenv("AIFACTORY_PACKED_NIX_IN_IMAGE", raising=False)
    _nix_kube_runner("ghcr.io/x/nix:latest")(["pytest", "-q"], _MOUNTABLE)
    assert seen["nix_store_pvc"] == "aifactory-nix-store", seen


def test_nix_in_image_flag_parsing(monkeypatch):
    monkeypatch.delenv("AIFACTORY_PACKED_NIX_IN_IMAGE", raising=False)
    assert nix_in_image() is False
    for on in ("1", "true", "TRUE", " yes ", "on"):
        monkeypatch.setenv("AIFACTORY_PACKED_NIX_IN_IMAGE", on)
        assert nix_in_image() is True, on
    for off in ("", "0", "false", "no"):
        monkeypatch.setenv("AIFACTORY_PACKED_NIX_IN_IMAGE", off)
        assert nix_in_image() is False, off


def test_repo_is_mountable_only_under_the_data_root():
    """AIFactory#1491: the packed path's /work is a pod-local emptyDir."""
    from core.kube_sandbox import repo_is_mountable

    root = "/home/nonroot/.aifactory"
    assert repo_is_mountable(f"{root}/workspaces/p/worktrees/tasks/007", root)
    # What the build Job actually reports as its cwd — no other pod can see it.
    assert not repo_is_mountable("/work/.aifactory/worktrees/tasks/007", root)
    assert not repo_is_mountable(None, root)


def test_unmountable_repo_runs_the_nix_shell_locally(monkeypatch, tmp_path):
    """A gate must never be dispatched to a Job that cannot see the code.

    Doing so runs the build tool against an empty directory and reports the
    resulting non-zero as if it had tested the repo (AIFactory#1491).
    """
    import agents.gate_runner as gr

    (tmp_path / "flake.nix").write_text("{}")
    monkeypatch.setenv("AIFACTORY_DATA_ROOT", "/home/nonroot/.aifactory")

    dispatched: list[object] = []
    import core.kube_sandbox as ks

    monkeypatch.setattr(
        ks, "KubeJobSandbox", lambda *a, **k: dispatched.append(a) or None
    )
    seen: dict[str, object] = {}

    def fake_default(command, cwd, **_):
        seen["command"], seen["cwd"] = command, cwd
        return 0, "BUILD SUCCESSFUL"

    monkeypatch.setattr(gr, "_default_runner", fake_default)

    exit_code, output = gr._nix_kube_runner("img")(["gradle", "test"], tmp_path)

    assert not dispatched, "dispatched a Job that could not mount the repo"
    assert (exit_code, output) == (0, "BUILD SUCCESSFUL")
    # It still runs inside the per-task dev shell, rooted at the real flake.
    assert seen["command"][:3] == ["nix", "develop", f"path:{tmp_path}#default"]
    assert seen["cwd"] == tmp_path


def test_mountable_repo_still_dispatches_a_job(monkeypatch, tmp_path):
    """The co-mount path is unchanged — the fallback is not a silent takeover."""
    import agents.gate_runner as gr

    root = tmp_path / "data"
    work = root / "workspaces" / "p" / "worktrees" / "tasks" / "007"
    work.mkdir(parents=True)
    (work / "flake.nix").write_text("{}")
    monkeypatch.setenv("AIFACTORY_DATA_ROOT", str(root))

    class FakeSandbox:
        def __init__(self, *a, **k):
            pass

        def run(self, *a, **k):
            return SimpleNamespace(ok=True, exit_code=0, output="ran in a Job")

    import core.kube_sandbox as ks

    monkeypatch.setattr(ks, "KubeJobSandbox", FakeSandbox)
    monkeypatch.setattr(
        gr,
        "_default_runner",
        lambda *a, **_: (_ for _ in ()).throw(AssertionError("ran locally")),
    )

    assert gr._nix_kube_runner("img")(["gradle", "test"], work) == (0, "ran in a Job")


def test_packed_workspace_manifest_unpacks_into_an_emptydir():
    """#1524: the gate image has neither the AIFactory code nor store creds, so
    the unpack runs in an initContainer on the build image."""
    from core.kube_sandbox import build_job_manifest

    spec = build_job_manifest(
        "n",
        "gate-image",
        ["true"],
        workspace_uri="s3://b/w.tar.gz",
        unpack_image="aifactory:sha-x-nix",
        store_env={"S3_ENDPOINT": "http://minio:9000"},
    )["spec"]["template"]["spec"]

    (init,) = spec["initContainers"]
    assert init["image"] == "aifactory:sha-x-nix", "unpack must not use the gate image"
    assert init["env"] == [{"name": "S3_ENDPOINT", "value": "http://minio:9000"}]
    assert "s3://b/w.tar.gz" in init["command"]
    # The path to the code inside the image comes from the image itself; a
    # hardcoded guess was wrong (it is not /app).
    assert "APP_BACKEND_PATH" in " ".join(init["command"])
    # Shared scratch, not a PVC — a PVC subPath is exactly what cannot reach it.
    assert spec["volumes"] == [{"name": "repo", "emptyDir": {}}]
    assert spec["containers"][0]["workingDir"] == "/work"


def test_unmountable_repo_with_a_store_dispatches_a_gate_job(monkeypatch, tmp_path):
    """The code is sent TO the gate image, which has the toolchain closure.

    Running in-process instead makes nix build gcc from source: the build
    image's store carries no Kotlin/Gradle closure and the Job has no egress
    (#1524), so that path cannot reach a green gate.
    """
    import agents.gate_runner as gr
    import core.kube_sandbox as ks

    (tmp_path / "flake.nix").write_text("{}")
    monkeypatch.setenv("AIFACTORY_DATA_ROOT", "/home/nonroot/.aifactory")
    monkeypatch.setenv("S3_ENDPOINT", "http://minio:9000")
    monkeypatch.setenv("AIFACTORY_BUILD_IMAGE", "aifactory:sha-x-nix")
    monkeypatch.setattr(gr, "_packed_workspace_for", lambda _root: "s3://b/w.tar.gz")
    monkeypatch.setattr(
        gr,
        "_default_runner",
        lambda *a, **_: (_ for _ in ()).throw(AssertionError("ran in-process")),
    )

    seen: dict = {}

    class FakeSandbox:
        def __init__(self, image, **kw):
            seen["image"] = image
            seen.update(kw)

        def run(self, *_a, **_k):
            return SimpleNamespace(ok=True, exit_code=0, output="BUILD SUCCESSFUL")

    monkeypatch.setattr(ks, "KubeJobSandbox", FakeSandbox)

    assert gr._nix_kube_runner("gate-image")(["gradle", "test"], tmp_path) == (
        0,
        "BUILD SUCCESSFUL",
    )
    assert seen["workspace_uri"] == "s3://b/w.tar.gz"
    assert seen["unpack_image"] == "aifactory:sha-x-nix"
    assert seen["store_env"]["S3_ENDPOINT"] == "http://minio:9000"
    # No repo_pvc: a PVC co-mount is what this path exists to avoid.
    assert "repo_pvc" not in seen


def test_packing_is_skipped_without_an_object_store(monkeypatch, tmp_path):
    """No store configured → no URI to hand a Job; keep the in-process attempt."""
    import agents.gate_runner as gr

    monkeypatch.delenv("S3_ENDPOINT", raising=False)
    assert gr._packed_workspace_for(tmp_path) is None


def test_packed_workspace_refuses_to_unpack_with_the_gate_image():
    """A fallback that cannot work is worse than a refusal.

    The gate image is defined as the one WITHOUT AIFactory code or store
    credentials, so defaulting the unpack to it would turn a misconfiguration
    into a gate failure blamed on the code under test.
    """
    import pytest
    from core.kube_sandbox import build_job_manifest

    with pytest.raises(ValueError, match="unpack_image"):
        build_job_manifest("n", "gate-image", ["true"], workspace_uri="s3://b/w.tar.gz")


def test_no_build_image_falls_back_instead_of_dispatching(monkeypatch, tmp_path):
    """Without AIFACTORY_BUILD_IMAGE there is no image that can unpack, so the
    packed path is not attempted at all."""
    import agents.gate_runner as gr
    import core.kube_sandbox as ks

    (tmp_path / "flake.nix").write_text("{}")
    monkeypatch.setenv("AIFACTORY_DATA_ROOT", "/home/nonroot/.aifactory")
    monkeypatch.setenv("S3_ENDPOINT", "http://minio:9000")
    monkeypatch.delenv("AIFACTORY_BUILD_IMAGE", raising=False)
    monkeypatch.setattr(
        gr,
        "_packed_workspace_for",
        lambda _r: (_ for _ in ()).throw(AssertionError("packed without an image")),
    )
    monkeypatch.setattr(
        ks,
        "KubeJobSandbox",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("dispatched")),
    )
    monkeypatch.setattr(gr, "_default_runner", lambda *a, **_: (0, "ran in-process"))

    assert gr._nix_kube_runner("gate-image")(["gradle", "test"], tmp_path) == (
        0,
        "ran in-process",
    )


def test_gate_timeout_is_configurable():
    """The budget must be raisable without a release. Parsed from a mapping, so
    no module reload is needed — reloading swaps module identity and breaks
    sibling tests' monkeypatching."""
    from agents.gate_runner import _timeout_from_env

    assert _timeout_from_env({}) == 600
    assert _timeout_from_env({"AIFACTORY_GATE_TIMEOUT_SECONDS": "1800"}) == 1800
    # Junk must not crash a build; fall back to the default.
    assert _timeout_from_env({"AIFACTORY_GATE_TIMEOUT_SECONDS": "soon"}) == 600
    assert _timeout_from_env({"AIFACTORY_GATE_TIMEOUT_SECONDS": ""}) == 600
    # #1545: 0 would time out every gate instantly, and a negative value is
    # invalid as Kubernetes `activeDeadlineSeconds` -- both fall back the same
    # as unparseable input, not through as a broken budget.
    assert _timeout_from_env({"AIFACTORY_GATE_TIMEOUT_SECONDS": "0"}) == 600
    assert _timeout_from_env({"AIFACTORY_GATE_TIMEOUT_SECONDS": "-30"}) == 600


def test_packed_path_drops_the_warm_store_when_nix_in_image(monkeypatch, tmp_path):
    """The gate image (factory-runner-nix) bakes swift, kotlin, gradle and
    openjdk-21; the packed path honours nix_in_image() like the co-mount path.
    """
    import agents.gate_runner as gr
    import core.kube_sandbox as ks

    (tmp_path / "flake.nix").write_text("{}")
    monkeypatch.setenv("AIFACTORY_DATA_ROOT", "/home/nonroot/.aifactory")
    monkeypatch.setenv("S3_ENDPOINT", "http://minio:9000")
    monkeypatch.setenv("AIFACTORY_BUILD_IMAGE", "aifactory:sha-x-nix")
    monkeypatch.setenv("AIFACTORY_NIX_STORE_PVC", "aifactory-nix-store")
    # Nix IS in the image, so the packed path drops the warm store too.
    monkeypatch.setenv("AIFACTORY_PACKED_NIX_IN_IMAGE", "true")
    monkeypatch.setattr(gr, "_packed_workspace_for", lambda _r: "s3://b/w.tar.gz")

    seen: dict = {}

    class FakeSandbox:
        def __init__(self, image, **kw):
            seen.update(kw)

        def run(self, *_a, **_k):
            return SimpleNamespace(ok=True, exit_code=0, output="ok")

    monkeypatch.setattr(ks, "KubeJobSandbox", FakeSandbox)
    gr._nix_kube_runner("gate-image")(["gradle", "test"], tmp_path)

    assert seen["nix_store_pvc"] is None, seen
    assert "repo_pvc" not in seen  # proves the packed branch ran, not co-mount


def test_packed_path_keeps_the_warm_store_when_flag_off(monkeypatch, tmp_path):
    """Default OFF stays warm on the packed path too."""
    import agents.gate_runner as gr
    import core.kube_sandbox as ks

    (tmp_path / "flake.nix").write_text("{}")
    monkeypatch.setenv("AIFACTORY_DATA_ROOT", "/home/nonroot/.aifactory")
    monkeypatch.setenv("S3_ENDPOINT", "http://minio:9000")
    monkeypatch.setenv("AIFACTORY_BUILD_IMAGE", "aifactory:sha-x-nix")
    monkeypatch.setenv("AIFACTORY_NIX_STORE_PVC", "aifactory-nix-store")
    monkeypatch.delenv("AIFACTORY_PACKED_NIX_IN_IMAGE", raising=False)
    monkeypatch.setattr(gr, "_packed_workspace_for", lambda _r: "s3://b/w.tar.gz")

    seen: dict = {}

    class FakeSandbox:
        def __init__(self, image, **kw):
            seen.update(kw)

        def run(self, *_a, **_k):
            return SimpleNamespace(ok=True, exit_code=0, output="ok")

    monkeypatch.setattr(ks, "KubeJobSandbox", FakeSandbox)
    gr._nix_kube_runner("gate-image")(["gradle", "test"], tmp_path)

    assert seen["nix_store_pvc"] == "aifactory-nix-store", seen
    assert "repo_pvc" not in seen


def test_co_mount_path_still_drops_the_warm_store(monkeypatch, tmp_path):
    """#253's hazard is real where it applies: with the repo PVC mounted, a
    second RWO PVC can strand the pod unschedulable."""
    import agents.gate_runner as gr
    import core.kube_sandbox as ks

    root = tmp_path / "data"
    work = root / "workspaces" / "p" / "worktrees" / "tasks" / "007"
    work.mkdir(parents=True)
    (work / "flake.nix").write_text("{}")
    monkeypatch.setenv("AIFACTORY_DATA_ROOT", str(root))
    monkeypatch.setenv("AIFACTORY_NIX_STORE_PVC", "aifactory-nix-store")
    monkeypatch.setenv("AIFACTORY_PACKED_NIX_IN_IMAGE", "true")

    seen: dict = {}

    class FakeSandbox:
        def __init__(self, image, **kw):
            seen.update(kw)

        def run(self, *_a, **_k):
            return SimpleNamespace(ok=True, exit_code=0, output="ok")

    monkeypatch.setattr(ks, "KubeJobSandbox", FakeSandbox)
    gr._nix_kube_runner("gate-image")(["gradle", "test"], work)

    assert seen["nix_store_pvc"] is None, "co-mount path must not add a 2nd RWO PVC"


def test_store_env_forwards_scoped_session_creds(monkeypatch):
    """#2023: the nested gate Job's unpack needs the STS session, not S3_ACCESS_KEY."""
    import agents.gate_runner as gr

    for name in ("S3_ENDPOINT", "S3_ACCESS_KEY", "S3_SECRET_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("S3_ENDPOINT", "http://minio:9000")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "a")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "s")
    monkeypatch.setenv("AWS_SESSION_TOKEN", "t")
    assert gr._store_env() == {
        "S3_ENDPOINT": "http://minio:9000",
        "AWS_ACCESS_KEY_ID": "a",
        "AWS_SECRET_ACCESS_KEY": "s",
        "AWS_SESSION_TOKEN": "t",
    }


@pytest.mark.parametrize("runner", ["_kube_runner", "_nix_kube_runner"])
@pytest.mark.parametrize(("code", "expected"), [(77, 77), (1, 1), (0, 1), (127, 1)])
def test_a_jobs_own_exit_code_arrives(monkeypatch, tmp_path, runner, code, expected):
    """77 means "not checked" and was counted as a failure (#2636).

    A job that did not succeed never passes, even without a code of its own, and a
    missing tool (127) stays a failure: the lint gates would skip on it (#1742).
    """
    import agents.gate_runner as gr
    import core.kube_sandbox as ks

    (tmp_path / "flake.nix").write_text("{}")
    monkeypatch.setenv("AIFACTORY_BUILD_IMAGE", "aifactory:sha-x-nix")
    monkeypatch.setattr(gr, "_packed_workspace_for", lambda _r: "s3://b/w.tar.gz")

    class FakeSandbox:
        def __init__(self, *_a, **_k):
            pass

        def run(self, *_a, **_k):
            return SimpleNamespace(ok=False, exit_code=code, output="")

    monkeypatch.setattr(ks, "KubeJobSandbox", FakeSandbox)
    assert getattr(gr, runner)("img")(["go", "test"], tmp_path)[0] == expected


# -- #2649: the gate runs the Python the plan asked for, or says why not ------


def _venv(path: Path) -> Path:
    subprocess.run([sys.executable, "-m", "venv", str(path)], check=True)
    return path


def _run_gate(root: Path, command: list[str], shell_venv: Path):
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    env["VIRTUAL_ENV"] = str(shell_venv)
    env["PATH"] = f"{shell_venv}/bin:{env['PATH']}"
    return subprocess.run(
        _with_project_packages(command, root),
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
    )


def test_the_gate_venv_sees_the_packages_of_the_shell_venv(tmp_path: Path):
    shell = _venv(tmp_path / "shell")
    site = next(shell.glob("lib/python*/site-packages"))
    (site / "from_the_shell.py").write_text("")
    app = tmp_path / "app"
    app.mkdir()
    (app / "requirements.txt").write_text("")

    proc = _run_gate(app, ["python3", "-c", "import from_the_shell"], shell)

    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_a_python_outside_requires_python_fails_the_gate(tmp_path: Path):
    app = tmp_path / "app"
    app.mkdir()
    (app / "pyproject.toml").write_text(
        '[project]\nname = "x"\nversion = "1"\nrequires-python = "<3.0"\n'
    )

    proc = _run_gate(app, ["python3", "-c", "print('ran')"], _venv(tmp_path / "v"))

    assert proc.returncode != 0 and "ran" not in proc.stdout
    assert "requires-python '<3.0'" in proc.stderr


def _nix_gates(monkeypatch) -> None:
    monkeypatch.setenv("AIFACTORY_SANDBOX_GATES", "1")
    monkeypatch.setenv("AIFACTORY_SANDBOX_IMAGE", "img:latest")
    monkeypatch.setenv("AIFACTORY_SANDBOX_BACKEND", "nixjob")


def _done_build(tmp_path: Path, toolchain: str) -> Path:
    env = {**_NIX_ENV, "toolchain": {"python": toolchain}}
    plan = {
        "environment": env,
        "phases": [
            {
                "phase": 1,
                "name": "p",
                "subtasks": [{"id": "1", "description": "d", "status": "completed"}],
            }
        ],
    }
    (tmp_path / "implementation_plan.json").write_text(json.dumps(plan))
    (tmp_path / "pyproject.toml").write_text("[tool.pytest.ini_options]\n")
    return tmp_path


@pytest.mark.parametrize(("toolchain", "refused"), [("3.9", True), ("3.12", False)])
def test_an_unavailable_python_ends_the_run_before_coding(
    tmp_path: Path, monkeypatch, toolchain: str, refused: bool
):
    from agents.coder import _environment_refused

    _nix_gates(monkeypatch)
    status = MagicMock()
    spec = _done_build(tmp_path, toolchain)

    assert _environment_refused(spec, spec, status) is refused
    assert status.update.called is refused


@pytest.mark.asyncio
async def test_an_unavailable_python_is_a_failed_check_not_a_skip(
    tmp_path: Path, monkeypatch
):
    import agents.gate_runner as gate_runner
    from agents.coder import _run_trailing_gates_if_build_complete

    async def must_not_run(*_a, **_kw):
        raise AssertionError("gates ran on another Python")

    _nix_gates(monkeypatch)
    monkeypatch.setattr(gate_runner, "run_gates", must_not_run)
    spec = _done_build(tmp_path, "3.9")

    await _run_trailing_gates_if_build_complete(spec, spec)

    assert "environment: failed" in (spec / ".trailing_gates_done").read_text()
    assert "3.11, 3.12" in (spec / "GATE_FAILURES.md").read_text()


@pytest.mark.asyncio
async def test_a_stand_in_patch_is_named_in_the_gate_evidence(
    tmp_path: Path, monkeypatch, capsys
):
    import agents.gate_runner as gate_runner
    from agents.coder import _run_trailing_gates_if_build_complete

    async def ran(*_a, **_kw):
        return []

    _nix_gates(monkeypatch)
    monkeypatch.setattr(gate_runner, "run_gates", ran)
    spec = _done_build(tmp_path, "3.12.4")

    await _run_trailing_gates_if_build_complete(spec, spec)

    line = "Python 3.12.4 was asked for; the pinned nixpkgs has 3.12.13"
    assert line in (spec / ".trailing_gates_done").read_text()
    assert line in capsys.readouterr().out.replace("\n", " ")


@pytest.mark.asyncio
@pytest.mark.parametrize("passed", [True, False])
async def test_the_note_does_not_change_what_the_evidence_says(
    tmp_path: Path, monkeypatch, passed: bool
):
    import agents.gate_runner as gate_runner
    from agents.coder import _run_trailing_gates_if_build_complete

    async def ran(*_a, **_kw):
        return [gate_runner.GateResult("pytest", passed=passed, exit_code=0)]

    _nix_gates(monkeypatch)
    monkeypatch.setattr(gate_runner, "run_gates", ran)
    spec = _done_build(tmp_path, "3.12.4")

    await _run_trailing_gates_if_build_complete(spec, spec)

    evidence = gate_runner.trailing_gate_evidence(spec, spec)
    assert gate_runner.evidence_shows_an_executed_gate(evidence)
    assert gate_runner.gate_outcomes_include_a_failure(evidence) is not passed
    assert "3.12.4 was asked for" in (spec / ".trailing_gates_done").read_text()


@pytest.mark.asyncio
async def test_a_changed_version_makes_the_cached_result_stale(
    tmp_path: Path, monkeypatch
):
    import agents.gate_runner as gate_runner
    from agents.coder import _run_trailing_gates_if_build_complete

    runs = []

    async def ran(*_a, **_kw):
        runs.append(1)
        return [gate_runner.GateResult("pytest", passed=True, exit_code=0)]

    _nix_gates(monkeypatch)
    monkeypatch.setattr(gate_runner, "run_gates", ran)
    spec = _done_build(tmp_path, "3.12")
    await _run_trailing_gates_if_build_complete(spec, spec)
    await _run_trailing_gates_if_build_complete(spec, spec)
    assert len(runs) == 1

    _done_build(tmp_path, "3.13")

    assert gate_runner.trailing_gate_evidence(spec, spec) is None
    await _run_trailing_gates_if_build_complete(spec, spec)
    assert len(runs) == 2


@pytest.mark.parametrize(
    "missing", ["AIFACTORY_SANDBOX_GATES", "AIFACTORY_SANDBOX_IMAGE"]
)
def test_a_host_build_is_never_refused_for_nix(
    tmp_path: Path, monkeypatch, missing: str
):
    from agents.coder import _environment_refused, _gate_environment

    _nix_gates(monkeypatch)
    monkeypatch.delenv(missing)
    spec = _done_build(tmp_path, "3.9")

    assert not _environment_refused(spec, spec, MagicMock())
    assert _gate_environment(spec, spec) == (None, None)


def test_a_refused_resume_exits_as_failed(tmp_path: Path):
    from cli.build_commands import _exit_if_unfinished

    with pytest.raises(SystemExit) as exc:
        _exit_if_unfinished(_done_build(tmp_path, "3.9"), "environment_refused")

    assert exc.value.code == 1


def test_a_finished_build_with_a_refused_version_fails_without_review(
    tmp_path: Path, monkeypatch
):
    """#2649: no review, every step done. No QA, no finalization, exit 1."""
    from cli import build_commands

    _nix_gates(monkeypatch)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("AIFACTORY_AUTH_PREFLIGHT", "off")
    monkeypatch.setenv("AIFACTORY_MODEL_REGISTRY_ENFORCE", "off")
    monkeypatch.delenv("AIFACTORY_SOLO_MODE", raising=False)
    spec = tmp_path / ".aifactory" / "specs" / "001"
    spec.mkdir(parents=True)
    _done_build(spec, "3.9")
    (spec / "spec.md").write_text("# F\n")
    qa = AsyncMock()

    with (
        patch("qa_loop.run_qa_validation_loop", new=qa),
        patch("cli.utils.validate_environment", return_value=True),
        patch("cli.utils.print_banner"),
        patch.object(
            build_commands,
            "choose_workspace",
            return_value=build_commands.WorkspaceMode.DIRECT,
        ),
        patch.object(
            build_commands, "setup_workspace", return_value=(tmp_path, None, None)
        ),
        patch.object(build_commands, "build_is_silent_noop", return_value=False),
        patch.object(build_commands, "_record_git_baseline_early"),
        patch.object(build_commands, "_check_qa_git_metadata"),
        pytest.raises(SystemExit) as exc,
    ):
        build_commands.handle_build_command(
            project_dir=tmp_path,
            spec_dir=spec,
            model="sonnet",
            max_iterations=1,
            verbose=False,
            force_isolated=False,
            force_direct=True,
            auto_continue=True,
            skip_qa=False,
            force_bypass_approval=True,
        )

    assert exc.value.code == 1
    qa.assert_not_awaited()


def _counting_gates(monkeypatch, during=None) -> list[int]:
    import agents.gate_runner as gate_runner

    runs: list[int] = []

    async def ran(*_a, **_kw):
        runs.append(1)
        if during:
            during()
        return [gate_runner.GateResult("pytest", passed=True, exit_code=0)]

    monkeypatch.setattr(gate_runner, "run_gates", ran)
    return runs


@pytest.mark.asyncio
async def test_a_host_result_is_not_reused_for_a_nix_run(tmp_path: Path, monkeypatch):
    import agents.gate_runner as gate_runner
    from agents.coder import _run_trailing_gates_if_build_complete

    runs = _counting_gates(monkeypatch)
    spec = _done_build(tmp_path, "3.12")
    monkeypatch.delenv("AIFACTORY_SANDBOX_GATES", raising=False)
    await _run_trailing_gates_if_build_complete(spec, spec)
    _nix_gates(monkeypatch)
    await _run_trailing_gates_if_build_complete(spec, spec)
    await _run_trailing_gates_if_build_complete(spec, spec)

    assert len(runs) == 2
    # Readers in another process (web server) have no sandbox settings.
    monkeypatch.delenv("AIFACTORY_SANDBOX_GATES")
    assert gate_runner.trailing_gate_evidence(spec, spec)


@pytest.mark.asyncio
async def test_a_plan_edited_during_the_gates_is_not_stamped_on_the_result(
    tmp_path: Path, monkeypatch
):
    import agents.gate_runner as gate_runner
    from agents.coder import _run_trailing_gates_if_build_complete

    _nix_gates(monkeypatch)
    spec = _done_build(tmp_path, "3.12")
    _counting_gates(monkeypatch, during=lambda: _done_build(tmp_path, "3.13"))

    await _run_trailing_gates_if_build_complete(spec, spec)

    assert gate_runner.trailing_gate_evidence(spec, spec) is None


def _git(project: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(project), *args], check=True, capture_output=True)


def _plan_env(python: str) -> dict:
    return {
        "language": "python",
        "toolchain": {"python": python},
        "provisioning": {"method": "nix", "generated": False},
    }


def test_our_own_earlier_flake_is_written_again(tmp_path: Path, monkeypatch):
    from agents.gate_runner import python_stand_in
    from core.nix_env import materialize_flake_into
    from core.nix_provisioner import ProvisionError

    _nix_gates(monkeypatch)
    _git(tmp_path, "init", "-q")
    flake = tmp_path / "flake.nix"
    materialize_flake_into(tmp_path, _plan_env("3.12"))
    first = flake.read_text()

    materialize_flake_into(tmp_path, _plan_env("3.11"))

    assert flake.read_text() != first
    with pytest.raises(ProvisionError):
        python_stand_in(_plan_env("3.9"), tmp_path)


@pytest.mark.parametrize("ours", [False, True])
def test_a_flake_the_repository_owns_stays(tmp_path: Path, monkeypatch, ours: bool):
    from agents.gate_runner import python_stand_in
    from core.nix_env import materialize_flake_into

    _nix_gates(monkeypatch)
    _git(tmp_path, "init", "-q")
    flake = tmp_path / "flake.nix"
    if ours:  # generated once, then committed to the repository
        materialize_flake_into(tmp_path, _plan_env("3.12"))
        _git(tmp_path, "add", "flake.nix")
    else:
        flake.write_text("{ outputs = _: { }; }\n")
    text = flake.read_text()

    materialize_flake_into(tmp_path, _plan_env("3.11"))

    assert flake.read_text() == text
    assert python_stand_in(_plan_env("3.9"), tmp_path) is None


def test_a_committed_environment_keeps_the_owners_flake(tmp_path: Path, monkeypatch):
    """Also when the plan says `generated`, and the check before the build agrees."""
    from agents.gate_runner import python_stand_in
    from core.nix_env import materialize_flake_into
    from core.nix_provisioner import ProvisionError

    _nix_gates(monkeypatch)
    _git(tmp_path, "init", "-q")
    env = _plan_env("3.9")
    env["provisioning"].update(generated=True, committed=True)
    with pytest.raises(ProvisionError):  # no flake yet: ours would be made
        python_stand_in(env, tmp_path)
    (tmp_path / "flake.nix").write_text("{ outputs = _: { }; }\n")
    (tmp_path / "flake.lock").write_text("{}")
    assert python_stand_in(env, tmp_path) is None
    assert materialize_flake_into(tmp_path, env)
    assert (tmp_path / "flake.nix").read_text() == "{ outputs = _: { }; }\n"


@pytest.mark.asyncio
async def test_a_version_planned_in_the_only_session_still_fails_the_run(
    tmp_path: Path, monkeypatch
):
    """A fresh solo build has its plan only after the session that also codes."""
    import agents.coder as coder

    sys.path.insert(0, str(Path(__file__).parent))
    from test_solo_mode import _make_spec, _run_one_turn

    _nix_gates(monkeypatch)
    spec = _make_spec(tmp_path)

    async def gates_after_the_session(*_a, **_kw):
        _done_build(spec, "3.9")

    real, results = coder.run_autonomous_agent, []

    async def spy(**kwargs):
        results.append(await real(**kwargs))

    monkeypatch.setattr(
        coder, "_run_trailing_gates_if_build_complete", gates_after_the_session
    )
    monkeypatch.setattr(coder, "run_autonomous_agent", spy)

    await _run_one_turn(spec, tmp_path, next_subtask={"id": "1", "description": "d"})

    assert results == ["environment_refused"]
