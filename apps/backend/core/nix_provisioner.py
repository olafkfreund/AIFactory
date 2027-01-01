#!/usr/bin/env python3
"""nix_provisioner — RFC-0005 Tier A (Nix) materialization, shared across the fleet.

Turns an RFC-0005 `environment` manifest (the contract `$defs.environment` block)
into (a) a generated `flake.nix` when the repo carries none, and (b) the
`nix develop -c` argv that materializes that flake and runs the build/verify
commands hermetically. Pairs with `factory_sandbox.py`: the sandbox provides the
*disposable container*, this provides the *toolchain inside it*.

Why a generator, not a hand-written flake per repo: the planner already resolves
language + toolchain + system_packages into the manifest, so the flake is a pure
function of the manifest — generate it, commit it as a deliverable
(`provisioning.generated = true`), and the build env (AIFactory) and verify env
(TFactory) cannot drift because both `nix develop` the same `flake.lock`.

The flake template is the PROVEN PoC recipe (validated 2026-06-17: real Playwright
screenshots from `nix develop -c`):
  - version-matched `playwright-test` (node) + `playwright-driver.browsers` from
    nixpkgs, browsers wired via PLAYWRIGHT_BROWSERS_PATH (no network download);
  - the Nix `playwright` binary is used directly — NEVER `npx playwright`, which
    re-fetches a mismatched copy.

SDK-free, pure-string + argv building so it is testable without Nix installed.
Run directly for the self-tests: `python3 scripts/nix_provisioner.py`.
"""

from __future__ import annotations

import hashlib
import json
import logging
import operator
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # only for annotations; the runtime import is the shim below
    from language_descriptors import LanguageDescriptor


# The declarative language descriptors (contracts/languages/*.yaml at the hub,
# vendored beside this module in every consumer). They EXTEND the hardcoded
# tables below: a language a descriptor declares gets its nix attrs + shell env
# from the descriptor, so onboarding a language is a YAML drop, not an edit to
# this file (RFC-0005 paved road). The dual import covers both contexts this
# module is vendored into: a package (apps.backend.core / tools.runners) and a
# flat scripts/ directory. A missing sibling module fails CLOSED at use time —
# generate_flake's unknown-language refusal below names it — never silently.
class _MissingDescriptorError(Exception):
    """Stand-in for DescriptorError when language_descriptors is not vendored
    beside this module. Never raised and never caught in practice: the
    ``_resolve_descriptor is None`` guard in _descriptor_for_language returns
    before the except clause referencing it can be reached. It exists so the
    except clause always names a real exception type (a ``None`` there is a
    TypeError waiting behind an unreachable branch, and CodeQL rightly flags
    it - py/useless-except, AIFactory alert 2433).
    """


try:  # package context
    from .language_descriptors import (
        DescriptorError as _DescriptorError,
        resolve_language as _resolve_descriptor,
    )
except ImportError:
    try:  # flat context (hub scripts/, direct execution)
        from language_descriptors import (
            DescriptorError as _DescriptorError,
            resolve_language as _resolve_descriptor,
        )
    except ImportError:  # mis-vendored: module without its sibling
        _resolve_descriptor = None
        _DescriptorError = _MissingDescriptorError

# nixpkgs pin for generated flakes. A FULL commit rev (not a branch) keeps
# generated flakes reproducible AND avoids a GitHub API call to resolve the
# branch — which anonymously rate-limits inside a token-less k8s-Job container
# (proven 2026-06-17: a branch ref 403'd; the pinned rev fetches the tarball
# directly). Bump deliberately (Renovate can automate).
DEFAULT_NIXPKGS = "github:NixOS/nixpkgs/567a49d1913ce81ac6e9582e3553dd90a955875f"

# Pinned lock metadata for DEFAULT_NIXPKGS (#778). Captured from `nix flake lock`
# in the runner image — NEVER hand-edit: a wrong narHash makes nix REJECT the lock
# and re-lock (or error), so it must come from nix and stay in lockstep with
# DEFAULT_NIXPKGS (test_nix_provisioner pins them together). Every generated flake
# has exactly ONE input (nixpkgs at a full rev), so this ONE lock fits them all —
# shipping it beside the flake stops each ephemeral verify Job from re-locking
# nixpkgs on every run (a per-Job `nix flake lock` roundtrip, #778).
_DEFAULT_NIXPKGS_NARHASH = "sha256-lrp67w8AulE9Ks53n27I45ADSzbOCn4H+CNW1Ck8B+8="
_DEFAULT_NIXPKGS_LASTMODIFIED = 1781577229


def generate_lock(nixpkgs: str = DEFAULT_NIXPKGS) -> str | None:
    """The ``flake.lock`` for a generated flake, or None when the rev is unknown.

    Only emitted for ``DEFAULT_NIXPKGS`` — the single rev whose narHash we captured
    from nix. Any other ``nixpkgs`` returns None so nix resolves + locks it itself
    (correct, just not pre-locked). The lock's ``original`` must match the flake's
    ``inputs.nixpkgs.url`` (a rev-pinned github ref) exactly, or nix re-locks.
    """
    if nixpkgs != DEFAULT_NIXPKGS or not nixpkgs.startswith("github:NixOS/nixpkgs/"):
        return None
    rev = nixpkgs.rsplit("/", 1)[-1]
    github_ref = {"owner": "NixOS", "repo": "nixpkgs", "rev": rev, "type": "github"}
    lock = {
        "nodes": {
            "nixpkgs": {
                "locked": {
                    "lastModified": _DEFAULT_NIXPKGS_LASTMODIFIED,
                    "narHash": _DEFAULT_NIXPKGS_NARHASH,
                    **github_ref,
                },
                "original": dict(github_ref),
            },
            "root": {"inputs": {"nixpkgs": "nixpkgs"}},
        },
        "root": "root",
        "version": 7,
    }
    return json.dumps(lock, indent=2) + "\n"


# The minors whose nixpkgs package set builds, so their libs come from Nix. 3.11
# is not one (#1020); its interpreter is used with a venv instead (#4106).
_PY_ATTR = {
    "3.12": "python312",
    "3.13": "python313",
    "3.14": "python314",
}

# common pip/distribution names -> the nixpkgs pythonPackages attr when they
# differ. Anything not here is passed through unchanged (most match).
_PY_PKG_ALIASES = {
    "pyyaml": "pyyaml",
    "beautifulsoup4": "beautifulsoup4",
    "scikit-learn": "scikit-learn",
}

# Curated PyPI-name -> nixpkgs python3Packages attr for deps we seed into a
# generated flake from the SUT's pyproject.toml (#615). Only vetted, stable
# attrs — an unmapped dependency is skipped (logged), never guessed, so a bad
# attr can't break the flake build. Extend as real repos need it.
_PYPROJECT_DEP_MAP = {
    "fastapi": "fastapi",
    "uvicorn": "uvicorn",
    "starlette": "starlette",
    "httpx": "httpx",
    "pydantic": "pydantic",
    "pydantic-settings": "pydantic-settings",
    "requests": "requests",
    "flask": "flask",
    "aiohttp": "aiohttp",
    "sqlalchemy": "sqlalchemy",
    "jinja2": "jinja2",
    "click": "click",
    "typer": "typer",
    "numpy": "numpy",
    "pandas": "pandas",
    "pyyaml": "pyyaml",
    "python-dateutil": "python-dateutil",
    "pytest": "pytest",
    "pytest-cov": "pytest-cov",
    "pytest-asyncio": "pytest-asyncio",
    "pytest-mock": "pytest-mock",
    "anyio": "anyio",
}


def _dep_base_name(spec: str) -> str:
    """Strip version/extras/markers from a PEP 508 dep string -> lowercase name.

    ``uvicorn[standard]>=0.32`` -> ``uvicorn``; ``httpx>=0.27`` -> ``httpx``.
    """
    return re.split(r"[<>=!~;\[\s]", spec.strip(), maxsplit=1)[0].strip().lower()


def _deps_from_pyproject(project_dir) -> list[str]:
    """Mapped nixpkgs attrs for the SUT's declared deps + test extras (#615).

    Reads ``<project_dir>/pyproject.toml`` ``[project].dependencies`` and any
    ``[project.optional-dependencies]`` ``test``/``dev`` group, maps known names
    via ``_PYPROJECT_DEP_MAP`` and drops the rest. Best-effort: a missing or
    unparseable pyproject yields ``[]`` (the flake still ships the base toolchain).
    """
    pp = Path(project_dir) / "pyproject.toml"
    if not pp.is_file():
        return []
    try:
        data = tomllib.loads(pp.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return []
    proj = data.get("project", {}) if isinstance(data, dict) else {}
    specs = list(proj.get("dependencies", []) or [])
    extras = proj.get("optional-dependencies", {}) or {}
    for group in ("test", "tests", "dev"):
        specs += list(extras.get(group, []) or [])
    out: list[str] = []
    for spec in specs:
        attr = _PYPROJECT_DEP_MAP.get(_dep_base_name(str(spec)))
        if attr and attr not in out:
            out.append(attr)
    return out


class ProvisionError(RuntimeError):
    pass


@dataclass
class Manifest:
    """Typed view over the contract `environment` block (all fields optional)."""

    language: str | None = None
    toolchain: dict[str, str] = field(default_factory=dict)
    system_packages: list[str] = field(default_factory=list)
    build_commands: list[str] = field(default_factory=list)
    verify_commands: list[str] = field(default_factory=list)
    network: str | None = None
    proof_verify: list[str] = field(default_factory=list)
    provisioning_method: str = "nix"
    provisioning_ref: str | None = None
    provisioning_generated: bool = False
    provisioning_committed: bool = False

    @classmethod
    def from_contract(cls, env: dict) -> Manifest:
        prov = env.get("provisioning") or {}
        return cls(
            language=env.get("language"),
            toolchain=dict(env.get("toolchain") or {}),
            system_packages=list(env.get("system_packages") or []),
            build_commands=list(env.get("build_commands") or []),
            verify_commands=list(env.get("verify_commands") or []),
            network=env.get("network"),
            proof_verify=list((env.get("proof") or {}).get("verify") or []),
            provisioning_method=prov.get("method", "nix"),
            provisioning_ref=prov.get("ref"),
            provisioning_generated=bool(prov.get("generated", False)),
            provisioning_committed=prov.get("committed") is True,
        )


# RFC-0005 §3.2 provisioning tiers. Resolved from the manifest's
# provisioning.method; the value is the engine that materializes the env.
_TIER_BY_METHOD = {
    "nix": "nix",  # Tier A — hermetic Nix flake (preferred)
    "image": "catalog",  # Tier B — prebuilt catalog image by (language, version)
    "catalog": "catalog",
    "build": "build",  # Tier C — on-demand build, content-addressed + cached
    "on-demand": "build",
    "setup": "setup",  # Tier D — in-container setup script (last resort)
}


def resolve_tier(env: dict) -> str:
    """Resolve the provisioning tier (RFC-0005 §3.2) for a contract environment.

    Returns one of ``nix`` | ``catalog`` | ``build`` | ``setup``. Defaults to
    ``nix`` — the hermetic, content-addressed, any-toolchain tier — so an
    unrecognised method degrades to the reproducible path rather than failing.
    """
    method = (Manifest.from_contract(env).provisioning_method or "nix").lower()
    return _TIER_BY_METHOD.get(method, "nix")


def manifest_digest(env: dict, *, length: int = 16) -> str:
    """Content-addressed digest of a manifest's *environment-defining* fields.

    This is the cache key / image tag that makes Tier B/C "second run is instant"
    explicit: two manifests that describe the same toolchain (same language,
    toolchain versions, system_packages, network class, browser need) hash to the
    same value — regardless of build/verify *commands*, which don't change the
    environment. (Tier A's Nix store content-addresses the build itself; this is
    the manifest-level key the image tiers need.) Deterministic + pure.
    """
    m = Manifest.from_contract(env)
    key = {
        "language": (m.language or "").lower(),
        "toolchain": {k: str(v) for k, v in sorted(m.toolchain.items())},
        "system_packages": sorted(p.lower() for p in m.system_packages),
        "network": m.network or "",
        "browser": _needs_browser(m),
        "nixpkgs": DEFAULT_NIXPKGS if resolve_tier(env) == "nix" else "",
    }
    if m.provisioning_committed:
        key["committed"] = True  # another shell; every other digest stays as it was
    blob = json.dumps(key, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(blob).hexdigest()[:length]


def _needs_browser(m: Manifest) -> bool:
    """A browser lane is implied by a browser system package or a playwright/
    chromium reference in the verify commands or proof checks."""
    hay = " ".join(m.system_packages + m.verify_commands + m.proof_verify).lower()
    return any(t in hay for t in ("playwright", "chromium", "browser"))


def _needs_jest(m: Manifest) -> bool:
    """A jest lane is implied by a jest reference in the packages or commands.

    TFactory#1165: the jest lane was the only unit-capable lane with no
    in-cluster path -- its runner was DockerRunner-only, and TFactory pods have
    no container runtime, so EVERY JavaScript/TypeScript unit test errored
    before it started. It read as flakiness; it was total.

    Mirrors :func:`_needs_browser` deliberately: same detection shape, same
    "one token buys the toolchain" contract, so the two node lanes stay
    symmetrical rather than growing separate conventions.
    """
    hay = " ".join(m.system_packages + m.verify_commands + m.proof_verify).lower()
    return "jest" in hay


# One requires-python clause, or Poetry's `^X.Y` and `~X.Y` (#4109). `.*` goes with `==` and `!=`.
_PY_CLAUSE_RE = re.compile(
    r"\s*(>=|<=|>|<|==|!=|~=|~|\^)\s*([0-9]{1,4}(?:\.[0-9]{1,4}){0,2})(\.\*)?\s*"
)
_PY_COMPARE = {
    ">=": operator.ge,
    "<=": operator.le,
    ">": operator.gt,
    "<": operator.lt,
    "!=": operator.ne,
}
# `==X.Y` and `==X.Y.Z` alone say the same as the plain version.
_PY_EXACT_RE = re.compile(r"\s*==\s*([0-9]+(?:\.[0-9]+){1,2})\s*")


def _plain_python(wanted: Any) -> Any:
    match = _PY_EXACT_RE.fullmatch(wanted) if isinstance(wanted, str) else None
    return match.group(1) if match else wanted


def _meets(version: tuple[int, ...], clause: str) -> bool:
    """Whether a full version meets one clause; False for a text that is none."""
    match = _PY_CLAUSE_RE.fullmatch(clause)
    if not match:
        return False
    op, number, star = match.groups()
    want = tuple(int(part) for part in number.split("."))
    prefix = version[: len(want)] == want
    if star:
        return prefix if op == "==" else op == "!=" and not prefix
    if op == "==":
        return len(want) > 1 and prefix
    padded = want + (0,) * (3 - len(want))
    if op in ("~=", "^", "~"):  # this or later, within the part that is fixed
        fixed = {"~=": len(want) - 1, "^": 1, "~": 2}[op]
        return len(want) > 1 and version >= padded and version[:fixed] == want[:fixed]
    return bool(_PY_COMPARE[op](version, padded))


def _python_in_range(wanted: object) -> str | None:
    """The first attr of the table, in its order, that meets a version range."""
    if not isinstance(wanted, str):
        return None
    clauses = wanted.strip().removesuffix(",").split(",")
    for attr, pinned in _COMMITTED_TOOLS["python"].items():
        version = tuple(int(part) for part in pinned.split("."))
        if all(_meets(version, clause) for clause in clauses):
            return attr
    return None


def _python_attr(m: Manifest) -> str:
    """The pin's attr for the wanted minor; refuses what the pin does not have.

    A patch pin gets the pinned patch of its minor (see ``python_version_note``).
    The versions are those of ``_COMMITTED_TOOLS``, which a test checks against
    the pin. Only a missing key means 3.13.
    """
    if "python" not in m.toolchain:
        return "python313"
    ver = _plain_python(m.toolchain["python"])
    # A number is no version: it falls through to the refusal.
    valid = isinstance(ver, str) and _VERSION_RE.fullmatch(ver)
    minor = ver.split(".")[:2] if valid else None
    versions = _COMMITTED_TOOLS["python"]
    for attr, pinned in versions.items():
        if pinned.split(".")[:2] == minor:
            return attr
    ranged = _python_in_range(ver)
    if ranged:
        return ranged
    works = sorted(pinned.rsplit(".", 1)[0] for pinned in versions.values())
    raise ProvisionError(
        f"toolchain.python {ver!r} is not available. Versions that work: {', '.join(works)}"
    )


def _python_note(m: Manifest, nixpkgs: str) -> str | None:
    if "python" not in m.toolchain or (m.language or "python").lower() != "python":
        return None
    used = _COMMITTED_TOOLS["python"][_python_attr(m)]
    ver = _plain_python(m.toolchain["python"])
    minor = used.rsplit(".", 1)[0]
    if ver == minor:
        return None
    if nixpkgs == DEFAULT_NIXPKGS and _python_in_range(ver):
        return None  # a met range: nothing stands in
    # The patch in the table is only known for the default pin.
    if nixpkgs != DEFAULT_NIXPKGS:
        return (
            f"Python {ver} was asked for; this nixpkgs revision's {minor} is used, "
            "its patch release is not checked."
        )
    if ver == used:
        return None
    return f"Python {ver} was asked for; the pinned nixpkgs has {used}, which is used."


def python_version_note(env: dict[str, Any], *, nixpkgs: str = DEFAULT_NIXPKGS) -> str | None:
    """One line when the asked patch is not what is known to run, else None.

    For a consumer's check evidence. Refuses exactly what ``generate_flake``
    refuses for the same manifest and revision, because it renders it first.
    """
    generate_flake(env, nixpkgs=nixpkgs)
    m = Manifest.from_contract(env)
    # A committed flake locks exact versions: nothing stands in for another.
    return None if m.provisioning_committed else _python_note(m, nixpkgs)


# go toolchain version -> nixpkgs attr. Bare `go` tracks the pinned nixpkgs'
# default Go (always present); a requested minor only maps to an explicit
# attr for versions we know exist in the pin, else degrades to `go` rather
# than emitting a non-existent attr (which would fail the flake eval).
# Go minors that EXIST at DEFAULT_NIXPKGS. Verified against the pin, not assumed:
# go_1_21 and go_1_22 are gone ("Did you mean go_1_23, go_1_25 or go_1_26?") and
# go_1_23 throws outright ("Go 1.23 is end-of-life and 'go_1_23' has been
# removed"). Mapping to any of the three produced a flake that could not
# EVALUATE, so a manifest naming a Go minor got a runner failure rather than a
# test result -- the same defect as Factory#1007 and #1012, in a fourth table.
#
# It stayed invisible because two assertions PINNED the broken output: a text
# check for `pkgs.go_1_22` in the test module and another in this file's own
# self-test. Both asserted the attribute was emitted; neither evaluated it.
#
# An unpinnable minor now falls back to the default `go` rather than naming an
# attribute that does not exist. That is a deliberate widening, not a silent
# one: the alternative is a dead shell, and refusing would break manifests that
# work today on a Go the pin no longer carries.
_GO_ATTR = {
    "1.25": "go_1_25",
    "1.26": "go_1_26",
}


def _go_attr(m: Manifest) -> str:
    ver = m.toolchain.get("go")
    return _GO_ATTR.get(ver or "", "go")


# nixpkgs top-level attrs we know how to map system_packages onto. Browser libs
# come bundled with playwright-driver.browsers, so a bare 'chromium' is dropped
# in favour of the playwright stack (added separately) to avoid version skew.
# `python`/`pip` are not here (#1020): dropping them is right only on the Python
# branch, whose harness supplies them, so _system_pkg_attrs decides per language.
_DROP_SYSTEM_PKGS = {
    "chromium",
    "playwright",
    "browser",
    "playwright-driver",
    # Same reason as the browser attrs above: `jest` is the TRIGGER token, not a
    # top-level nixpkgs attr. It is dropped here and buys nodejs below; the
    # runner itself comes from npm at lane setup, because nixpkgs has no jest
    # attribute to name (see the jest block in generate_flake).
    "jest",
    # The Python harness already supplies pytest via `withPackages` a few
    # lines below, and it is not a top-level nixpkgs attr -- `pkgs.pytest`
    # does not exist (nixpkgs suggests "btest, cpptest, evtest"), so emitting it
    # failed the WHOLE flake eval, not just that package. A manifest naming
    # `pytest` in system_packages is the most obvious thing a planner writes for
    # a Python lane, and it produced a dev shell that could not be realised.
    #
    # Found by the generated-flake evaluation gate in factory-runners, on its
    # first run. Same defect class as the `nodePackages.jest` emission
    # (Factory#1007) and invisible for the same reason: the unit tests assert on
    # the flake's TEXT, and nothing evaluated one.
    "pytest",
    # `selenium` is a PyPI/npm package, not a nixpkgs top-level attr — the same
    # shape as `jest` above. Unlike `jest` it does NOT name a toolchain we can
    # infer: selenium bindings exist for Python and for node, and the manifest's
    # `language` already decides which harness runs, so buying node here would
    # be a guess that is wrong half the time (and a ~200MB one). Drop it and let
    # the lane's own package manager install the bindings, exactly as it does
    # for the driver itself.
    "selenium",
}

# Common name a planner writes -> the nixpkgs attr that actually exists at the
# pinned rev (Factory#1009). These differ from _DROP_SYSTEM_PKGS: they name a
# REAL toolchain, so dropping them would silently take the toolchain away rather
# than fix the flake. Each token below was measured against nixpkgs 567a49d1 —
# `pkgs.node`, `pkgs.npm` and `pkgs.vitest` do not exist, and a missing attr
# fails the WHOLE devShell eval, so the lane reports a runner failure instead of
# a test result (reads as flakiness, is not).
#
#   node/npm -> nodejs_22, the same attr the jest and browser blocks add; npm
#               ships inside the nodejs derivation, so it needs no attr of its own.
#   vitest   -> nodejs_22 too: no nixpkgs attr exists, but unlike selenium it is
#               unambiguously a node runner, so the token buys node and the
#               runner comes from npm at lane setup (the jest contract).
#
# `rust` and `dotnet` left this table (#1020): as a system_package `rust` meant
# rustc alone while `language: rust` meant rustc + cargo, so `cargo test` died.
# _system_pkg_attrs now reads _LANG_ATTRS for any language token, one meaning.
#
# Aliasing makes collisions routine — `node` + `npm` is the likeliest pair a
# planner writes, and `vitest` beside a browser lane is another — so
# generate_flake dedupes the final attr list. Measured: a duplicate is NOT an
# eval or build failure (both forms realise and run `node --version`), so this
# is tidiness in a committed deliverable, not correctness.
_SYSTEM_PKG_ALIASES = {
    "node": "nodejs_22",
    "npm": "nodejs_22",
    "vitest": "nodejs_22",
    # Real attrs at the pin that are also _LANG_ATTRS keys. As a system_package
    # they keep their own meaning: `typescript` is tsc, not just node (#1020).
    "typescript": "typescript",
    "nodejs": "nodejs",
}


def _system_pkg_attrs(m: Manifest, lang: str) -> list[str]:
    """One lookup per token, lower-cased (#1020): python/pip, drop, alias, language."""
    attrs: list[str] = []
    for raw in m.system_packages:
        package = raw.lower()
        if package in ("python", "pip"):
            if lang != "python":
                attrs.append("python313")
        elif package in _DROP_SYSTEM_PKGS:
            continue
        elif package in _SYSTEM_PKG_ALIASES:
            attrs.append(_SYSTEM_PKG_ALIASES[package])
        elif package in _LANG_ATTRS:
            attrs.extend(_LANG_ATTRS[package])
        elif package in ("rustc", "cargo"):
            # The tool as named, and what a crate needs to build (#4102).
            attrs.extend([package, "pkg-config", "openssl"])
        else:
            attrs.append(package)
    return attrs


# Declared `language` -> the nixpkgs attrs that put its toolchain on PATH
# (Factory#1012). Third sibling of _DROP_SYSTEM_PKGS / _SYSTEM_PKG_ALIASES, and
# the same contract as those two: a token in, real attrs out, every attr
# measured against the pinned rev 567a49d1 (rustc-1.95.0, cargo-1.95.0,
# openjdk-21.0.12, maven-3.9.12, dotnet-sdk-8.0.422, nodejs-22.22.3) because a
# missing attr fails the WHOLE devShell eval, not just that package.
#
# Why a table and a refusal rather than only one of them. generate_flake used to
# branch on `go` and let EVERYTHING else fall through to the Python harness, so
# `language: rust` got a shell whose entire package list was `pkgs.python313`.
# That fails OPEN, into a plausible-but-wrong toolchain: the flake evaluates,
# the shell realises, and the defect only surfaces later as `cargo: command not
# found`, at which point it reads as a flaky environment rather than a
# provisioning bug (the #1007 / #1009 symptom class). The table makes the four
# languages a planner actually emits work; the `else: raise` below makes the
# fifth one FAIL CLOSED, loudly, at generation time.
#
# The distinction that has to survive: `(m.language or "python")` for an ABSENT
# language stays deliberate and correct -- a manifest that omits `language` gets
# the pytest harness, as it always has. Only a language that was DECLARED and is
# unrecognised is refused. Absent is a default; declared-but-unknown is a
# statement the generator cannot honour.
#
# Aliases are spelled out rather than normalised because the planner's spelling
# is not ours to predict: `dotnet` / `csharp` / `c#` all name one SDK, and
# `node` / `javascript` / `typescript` / `js` / `ts` all name one runtime. A
# missing alias here costs a false refusal, which is loud and cheap to fix; the
# alternative (falling back) is the bug this table exists to kill.
#
# Not in the table: `go` and `python`, which keep their own version-aware
# resolvers below (_go_attr, _python_attr + the withPackages set) -- they map to
# an attr computed from `toolchain`, not to a fixed list.
_LANG_ATTRS = {
    # rustc alone has no cargo; every Rust verify command in practice is
    # `cargo test`, so the pair ships together. pkg-config and openssl because a
    # dependency of a dependency may need openssl-sys, unknown to the plan (#4102).
    "rust": ["rustc", "cargo", "pkg-config", "openssl"],
    # maven rides along for the same reason cargo does: `mvn test` is the
    # declared command far more often than a bare `javac`. gradle is NOT
    # included -- a project that wants it names it in system_packages, and
    # buying both build tools unasked is ~200MB of store for nothing.
    "java": ["jdk21", "maven"],
    "dotnet": ["dotnet-sdk"],
    "csharp": ["dotnet-sdk"],
    "c#": ["dotnet-sdk"],
    # Same attr the jest and browser blocks add, so the dedupe in generate_flake
    # collapses the overlap when a node project also has one of those lanes.
    "node": ["nodejs_22"],
    "nodejs": ["nodejs_22"],
    "javascript": ["nodejs_22"],
    "typescript": ["nodejs_22"],
    "js": ["nodejs_22"],
    "ts": ["nodejs_22"],
}


def _descriptor_for_language(lang: str) -> LanguageDescriptor | None:
    """The language descriptor to provision from, or None.

    None when the builtin branches own the language (go/python and everything in
    _LANG_ATTRS stay authoritative — the descriptor path EXTENDS the generator,
    it never shadows a version-aware resolver), and None when the token matches
    no descriptor (the caller's fail-closed refusal then stands).
    """
    if _resolve_descriptor is None:
        return None
    if lang in ("go", "python") or lang in _LANG_ATTRS:
        return None
    try:
        descriptor: LanguageDescriptor | None = _resolve_descriptor(lang)
    except _DescriptorError as exc:
        # This module's documented failure type is ProvisionError; a caller
        # catching that to fail a provisioning cleanly must not be surprised by
        # a DescriptorError (a ValueError subclass it has never heard of)
        # escaping from a broken or missing languages/ vendoring — exactly the
        # state a consumer is in before its descriptors land.
        raise ProvisionError(
            f"language descriptors could not be loaded while resolving {lang!r}: {exc}"
        ) from exc
    return descriptor


# A toolchain version or package name that reaches the generated flake verbatim
# (a comment, a Nix string, a shellHook) must not be able to end that context:
# a newline, `"`, `''` or `${` in a manifest value would otherwise become Nix code.
_VERSION_RE = re.compile(r"\d+(\.\d+){0,2}")
_PIP_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


def _checked_version(tool: str, ver: object) -> str:
    # A YAML/JSON number is refused, not stringified: 3.10 parses as 3.1 and the
    # lane would get the wrong interpreter with no sign of why.
    if not isinstance(ver, str) or not _VERSION_RE.fullmatch(ver):
        raise ProvisionError(
            f"toolchain.{tool} {ver!r} is not a quoted version string like '3.12' or '1.22.3'"
        )
    return ver


def _installed_go_env(go_ver: object) -> str:
    """GOTOOLCHAIN env for a Go version the pin does not carry, else ''."""
    if not go_ver or go_ver in _GO_ATTR:
        return ""
    ver = _checked_version("go", go_ver)
    parts = [int(x) for x in ver.split(".")]
    # GOTOOLCHAIN can only switch to Go >= 1.21, the first release published as
    # a downloadable toolchain, and only those name their first patch `X.Y.0`.
    if len(parts) < 2 or (parts[0], parts[1]) < (1, 21):  # noqa: PLR2004
        raise ProvisionError(
            f"toolchain.go {ver!r}: only Go 1.21 or later can be installed via GOTOOLCHAIN"
        )
    full = f"{ver}.0" if len(parts) == 2 else ver  # noqa: PLR2004
    logging.getLogger(__name__).warning(
        "Go %s is not in _GO_ATTR; installing go%s via GOTOOLCHAIN", ver, full
    )
    return (
        f"\n        # Go {ver} is not in nixpkgs pin; installed via GOTOOLCHAIN.\n"
        f'        GOTOOLCHAIN = "go{full}";'
    )


def _venv_python_hook(py: str, py_pkgs: list[str]) -> str:
    """shellHook: a venv on the pin's own interpreter, with the packages from PyPI.

    ``|| exit 1`` because ``nix develop`` otherwise goes on to run the command.
    """
    bad = [p for p in py_pkgs if not _PIP_NAME_RE.fullmatch(p)]
    if bad:
        raise ProvisionError(f"python package names not installable via uv: {bad}")
    return (
        "\n        shellHook = ''\n"
        '          export VIRTUAL_ENV="$PWD/.factory-venv"\n'
        "          export UV_PYTHON_DOWNLOADS=never\n"
        f'          uv venv --python ${{pkgs.{py}}}/bin/python "$PWD/.factory-venv"'
        " --allow-existing || exit 1\n"
        f"          uv pip install {' '.join(py_pkgs)} || exit 1\n"
        '          export PATH="$PWD/.factory-venv/bin:$PATH"\n'
        "        '';"
    )


def _python_toolchain(
    m: Manifest, project_dir: Path | str | None = None, nixpkgs: str = DEFAULT_NIXPKGS
) -> tuple[str, str]:
    """(package line, shellHook) for the Python branch.

    The Nix interpreter with its libs via withPackages. For 3.11 the pin's
    package set cannot build pip, fastapi, httpx and more (#1020, "sphinx-9.1.0
    not supported for interpreter python3.11"), so its libs go into a venv.
    """
    py = _python_attr(m)
    note = _python_note(m, nixpkgs)
    if note:
        logging.getLogger(__name__).warning("%s", note)
    py_pkgs = [_PY_PKG_ALIASES.get(p, p) for p in _python_libs(m, project_dir=project_dir)]
    if not py_pkgs:
        return f"pkgs.{py}", ""
    if py not in _PY_ATTR.values():
        return f"pkgs.{py} pkgs.uv", _venv_python_hook(py, py_pkgs)
    # Reference each attr as ``p."name"`` (quoted) rather than
    # ``with p; [ name ]`` so hyphenated attrs (pytest-cov,
    # scikit-learn) don't parse as Nix subtraction.
    joined = " ".join(f'p."{name}"' for name in py_pkgs)
    return f"(pkgs.{py}.withPackages (p: [ {joined} ]))", ""


# An environment that is committed to the app's repository (#4091). It holds the
# tools only: the app's packages come from the language's own lock file.
COMMITTED_SYSTEMS = ("x86_64-linux", "aarch64-linux", "x86_64-darwin", "aarch64-darwin")

# tool -> attr -> version at DEFAULT_NIXPKGS, the default first. A test compares
# this with nixpkgs; change both together when the pin moves.
_COMMITTED_TOOLS = {
    "python": {
        "python313": "3.13.13",
        "python314": "3.14.4",
        "python312": "3.12.13",
        "python311": "3.11.15",
    },
    "node": {"nodejs_22": "22.22.3", "nodejs_24": "24.15.0"},
    "go": {"go_1_26": "1.26.3", "go_1_25": "1.25.11"},
    "rust": {"rustc": "1.95.0"},
}
# The browsers of the shell work with this version of the app's Playwright package
# only, so the app's lock file has to name exactly this one.
COMMITTED_PLAYWRIGHT = "1.60.0"
_COMMITTED_ALIASES = {
    **dict.fromkeys(("nodejs", "javascript", "typescript", "js", "ts"), "node"),
    **dict.fromkeys(("rustc", "cargo"), "rust"),
    "golang": "go",
}
# System packages that stand for a tool of the table, so the shell has one of each.
_COMMITTED_SYSTEM_TOOLS = {
    **dict.fromkeys(("python", "pip"), "python"),
    **dict.fromkeys(("node", "nodejs", "npm", "jest", "vitest"), "node"),
    **dict.fromkeys(("rust", "rustc", "cargo"), "rust"),
    **dict.fromkeys(("go", "golang"), "go"),
}
_NIX_ATTR_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*(\.[A-Za-z_][A-Za-z0-9_-]*)*")


def _committed_attr(tool: str, wanted: str | None) -> str:
    """The attr for a wanted version; refuses what the pin does not have."""
    versions = _COMMITTED_TOOLS[tool]
    if tool == "python":
        wanted = _plain_python(wanted)
    if wanted is None:
        return next(iter(versions))
    parts = 1 if tool == "node" else 2
    for attr, version in versions.items():
        if wanted in (version, ".".join(version.split(".")[:parts])):
            return attr
    ranged = _python_in_range(wanted) if tool == "python" else None
    if ranged:
        return ranged
    raise ProvisionError(
        f"toolchain.{tool} {wanted!r} cannot be locked. Possible: {', '.join(versions.values())}"
    )


def _committed_toolchain(m: Manifest) -> dict[str, str]:
    """tool -> attr for the versions that the plan names."""
    chosen: dict[str, str] = {}
    for name, version in m.toolchain.items():
        tool = _COMMITTED_ALIASES.get(name.lower(), name.lower())
        if tool not in _COMMITTED_TOOLS:
            raise ProvisionError(
                f"toolchain.{name} cannot be locked. Possible: {', '.join(_COMMITTED_TOOLS)}"
            )
        attr = _committed_attr(tool, version)
        if chosen.setdefault(tool, attr) != attr:
            raise ProvisionError(f"toolchain names two versions of {tool}")
    return chosen


def _committed_system(m: Manifest) -> tuple[list[str], list[str]]:
    """(tools of the table, other nixpkgs attrs) that the plan's packages and commands need."""
    needed = [*(["node"] if _needs_browser(m) or _needs_jest(m) else [])]
    system: list[str] = []
    for raw in m.system_packages:
        name = raw.lower()
        if name in _COMMITTED_SYSTEM_TOOLS:
            needed.append(_COMMITTED_SYSTEM_TOOLS[name])
        elif name in _SYSTEM_PKG_ALIASES:
            system.append(_SYSTEM_PKG_ALIASES[name])
        elif name in _LANG_ATTRS:
            system += _LANG_ATTRS[name]
        elif name not in _DROP_SYSTEM_PKGS:
            system.append(raw)  # nixpkgs names have capitals: llvmPackages.clang
    for attr in system:
        if not _NIX_ATTR_RE.fullmatch(attr):
            raise ProvisionError(f"system package {attr!r} is not a nixpkgs name")
    return needed, system


def _committed_flake(m: Manifest, nixpkgs: str) -> str:
    """``flake.nix`` with the tools of a plan, for COMMITTED_SYSTEMS."""
    if m.provisioning_method != "nix":
        raise ProvisionError("provisioning.committed needs provisioning.method nix")
    if nixpkgs != DEFAULT_NIXPKGS:
        raise ProvisionError("provisioning.committed needs DEFAULT_NIXPKGS: no other has a lock")
    declared = (m.language or "python").lower()
    lang = _COMMITTED_ALIASES.get(declared, declared)
    if lang not in _COMMITTED_TOOLS:
        raise ProvisionError(
            f"the packages of {m.language!r} cannot be locked. "
            f"Possible languages: {', '.join(_COMMITTED_TOOLS)}"
        )
    chosen = _committed_toolchain(m)
    needed, system = _committed_system(m)
    for tool in (lang, *needed):
        chosen.setdefault(tool, _committed_attr(tool, None))

    attrs = [*chosen.values(), *system]
    if "rust" in chosen:
        attrs += ["cargo", "pkg-config", "openssl"]  # openssl-sys, as in _LANG_ATTRS
    env = """
            # Never another version than the one of this shell.
            UV_PYTHON_DOWNLOADS = "never";
            GOTOOLCHAIN = "local";"""
    if "python" in chosen:
        attrs.append("uv")
        env += f"""
            UV_PYTHON = "${{pkgs.{chosen["python"]}}}/bin/python3";
            # Packages with compiled code (numpy, greenlet) expect these two on Linux.
            LD_LIBRARY_PATH = pkgs.lib.optionalString pkgs.stdenv.hostPlatform.isLinux (
              pkgs.lib.makeLibraryPath [ pkgs.stdenv.cc.cc.lib pkgs.zlib ]
            );"""
    if _needs_browser(m):
        attrs += ["playwright-test", "dejavu_fonts"]
        env += f"""
            # These browsers need Playwright {COMMITTED_PLAYWRIGHT} in the app's lock file.
            PLAYWRIGHT_BROWSERS_PATH = "${{pkgs.playwright-driver.browsers}}";
            PLAYWRIGHT_NODEJS_PATH = "${{pkgs.{chosen["node"]}}}/bin/node";
            PLAYWRIGHT_SKIP_VALIDATE_HOST_REQUIREMENTS = "true";
            PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD = "1";
            FONTCONFIG_FILE = pkgs.makeFontsConf {{ fontDirectories = [ pkgs.dejavu_fonts ]; }};"""
    packages = "\n".join(f"              pkgs.{a}" for a in dict.fromkeys(attrs))
    systems = "\n".join(f'        "{s}"' for s in COMMITTED_SYSTEMS)
    return f"""{{
  description = "Tools to build, run and test this app (nix develop)";
  # A full commit: with flake.lock, every computer gets the same tools. The app's
  # packages are locked by its own lock file.
  inputs.nixpkgs.url = "{nixpkgs}";
  outputs =
    {{ self, nixpkgs }}:
    {{
      devShells = nixpkgs.lib.genAttrs [
{systems}
      ] (
        system:
        let
          pkgs = nixpkgs.legacyPackages.${{system}};
        in
        {{
          default = pkgs.mkShell {{
            packages = [
{packages}
            ];{env}
          }};
        }}
      );
    }};
}}
"""


def generate_flake(env: dict, *, nixpkgs: str = DEFAULT_NIXPKGS, project_dir=None) -> str:
    """Render a reproducible `flake.nix` from an RFC-0005 environment manifest.

    Mirrors the proven PoC: a single devShell with the language toolchain, any
    system packages, and (when a browser lane is implied) version-matched
    playwright-test + browsers wired via env. The shell's tools are on PATH so
    consumers call the Nix binaries directly.

    Raises ProvisionError when `language` is DECLARED but unrecognised — see
    _LANG_ATTRS for why that is not the same as an absent one.
    """
    m = Manifest.from_contract(env)
    if m.provisioning_committed:
        return _committed_flake(m, nixpkgs)
    lang = (m.language or "python").lower()
    sys_attrs = _system_pkg_attrs(m, lang)

    # Descriptor-declared languages (swift, kotlin, ...): resolved FIRST so the
    # paved road extends the generator without touching it, but only for
    # languages the builtin branches below do not already own — the builtin
    # tables stay authoritative for go/python/node/rust/java/dotnet.
    descriptor = _descriptor_for_language(lang)

    descriptor_env: dict[str, str] = {}
    pkg_lines: list[str] = []
    env_lines = ""
    if descriptor is not None:
        # Same contract as _LANG_ATTRS: a fixed attr list, prepended so it flows
        # through the dedupe; libraries come from the language's own package
        # manager at lane setup. The descriptor may also demand devShell env
        # (Swift's corelibs on LD_LIBRARY_PATH), emitted verbatim below.
        sys_attrs = list(descriptor.nix_packages) + sys_attrs
        descriptor_env = dict(descriptor.nix_shell_env)
    elif lang == "go":
        # Go has no withPackages set — the toolchain is one attr; test/coverage
        # tools (gotestsum, gocover-cobertura) ride in as system_packages.
        pkg_lines.append(f"pkgs.{_go_attr(m)}")
        env_lines += _installed_go_env(m.toolchain.get("go"))
    elif lang in _LANG_ATTRS:
        # Fixed attr list, no withPackages set — the language's own package
        # manager (cargo, maven, nuget, npm) installs libraries at lane setup,
        # exactly as the jest lane does.
        #
        # PREPENDED to sys_attrs rather than emitted into pkg_lines, so it flows
        # through the same dedupe the alias table needs. `language: typescript`
        # beside a jest or browser lane is the obvious collision — both name
        # nodejs_22 — and emitting the toolchain separately doubled the line.
        # (The go and python branches cannot do this: their attr is computed, and
        # python's is a `withPackages` expression, not a bare attr name.)
        sys_attrs = _LANG_ATTRS[lang] + sys_attrs
    elif lang == "python":
        py_line, py_hook = _python_toolchain(m, project_dir, nixpkgs)
        pkg_lines.append(py_line)
        env_lines += py_hook
    else:
        # FAIL CLOSED. Emitting the Python shell here is what #1012 was: the
        # generated flake builds, the lane starts, and the declared command dies
        # with "command not found" hours downstream where it reads as a flaky
        # environment. Refusing costs one loud error at generation time, names
        # the exact fix (add the language to _LANG_ATTRS, or drop the field to
        # get the pytest default on purpose), and cannot be mistaken for
        # anything else.
        hint = (
            "Add a descriptor under contracts/languages/ (the paved road; see "
            "language_descriptors.py)"
            if _resolve_descriptor is not None
            else "language_descriptors is NOT importable beside this module — the "
            "vendoring is broken (module without its sibling); fix that first"
        )
        raise ProvisionError(
            f"unsupported environment.language {m.language!r}: no toolchain mapping. "
            f"Known: go, python, {', '.join(sorted(_LANG_ATTRS))}, plus any "
            f"contracts/languages/ descriptor. {hint}, or omit `language` to get "
            "the default Python harness."
        )
    sys_attrs_with_node = list(sys_attrs)
    browser = _needs_browser(m)
    if browser:
        # dejavu_fonts + a FONTCONFIG_FILE so headless chromium actually renders
        # text in a minimal Nix container (without it, screenshots come out
        # textless — proven in-container 2026-06-17).
        sys_attrs_with_node += ["nodejs_22", "playwright-test", "dejavu_fonts"]
    jest = _needs_jest(m)
    # NODE ONLY -- there is no jest attribute, because nixpkgs has none to give.
    #
    # This used to emit `pkgs.nodePackages.jest`. nixpkgs removed the whole
    # `nodePackages` set on 2026-03-03, and it did not degrade to a no-op: the
    # attribute now THROWS, so a manifest naming jest produced a flake that
    # failed to EVALUATE -- taking the entire dev shell down with it, not just
    # jest. The lane then reported a runner failure rather than a test result,
    # which is the same shape as TFactory#1165 and reads as flakiness rather
    # than a missing package. Measured against nixpkgs 567a49d1: forcing the
    # devShell derivation errored with "nodePackages has been removed" before
    # this change and resolves to a .drv after it. Note `nix eval` of the shell
    # NAME passes either way -- the package list is lazy, so a check that does
    # not force the derivation reports a healthy flake that cannot build.
    #
    # The runner comes from npm instead: nix_env.py installs jest/ts-jest/
    # typescript locally, once per lane, and exits 127 loudly if the install or
    # the binary check fails. So node is all the flake owes this lane, and only
    # when the browser block has not already added it. (This guard used to be
    # justified as avoiding a "duplicate-package eval error" -- measured
    # 2026-08-28 against nixpkgs 567a49d1, that is not true: a doubled attr
    # evaluates and realises fine. It is kept because it is still the clearest
    # way to say "the browser block already brought node", and the dedupe below
    # now covers the collisions the alias table makes routine.)
    if jest and not browser:
        sys_attrs_with_node.append("nodejs_22")
    # dict.fromkeys = order-preserving dedupe (see _SYSTEM_PKG_ALIASES): two
    # manifest tokens can alias to the same attr, and the browser and jest
    # blocks add nodejs_22 too. Cosmetic, not load-bearing — a duplicate still
    # evaluates and realises — but the flake is a committed deliverable and a
    # doubled line reads as a bug to the next person.
    for a in dict.fromkeys(sys_attrs_with_node):
        pkg_lines.append(f"pkgs.{a}")

    packages = "\n          ".join(pkg_lines)

    let_lines = ""
    for var, value in descriptor_env.items():
        # Values are Nix string expressions from the descriptor ("${pkgs...}"
        # interpolation included), emitted verbatim into the devShell.
        env_lines += "\n        " + var + ' = "' + value + '";'
    if browser:
        let_lines = (
            "\n      fontsConf = pkgs.makeFontsConf { fontDirectories = [ pkgs.dejavu_fonts ]; };"
        )
        env_lines += (
            "\n        # Nix-provided, version-matched browsers — no network "
            "download.\n"
            '        PLAYWRIGHT_BROWSERS_PATH = "${pkgs.playwright-driver.browsers}";\n'
            '        PLAYWRIGHT_SKIP_VALIDATE_HOST_REQUIREMENTS = "true";\n'
            '        PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD = "1";\n'
            "        # Headless chromium needs fontconfig to find a font, else "
            "text won't render.\n"
            "        FONTCONFIG_FILE = fontsConf;"
        )

    return f"""{{
  # GENERATED by RFC-0005 nix_provisioner from the task contract environment
  # manifest. Committed as a deliverable so build (AIFactory) and verify
  # (TFactory) share one flake.lock and cannot drift. Edit the manifest, not this.
  description = "Factory per-task toolchain (RFC-0005 Tier A)";
  inputs.nixpkgs.url = "{nixpkgs}";
  outputs = {{ self, nixpkgs }}:
    let
      system = "x86_64-linux";
      pkgs = import nixpkgs {{ inherit system; }};{let_lines}
    in {{
      devShells.${{system}}.default = pkgs.mkShell {{
        packages = [
          {packages}
        ];{env_lines}
      }};
    }};
}}
"""


def _requirements_present(project_dir: Path) -> bool:
    """True when the checkout declares deps in a requirements.txt the lane can install.

    Bounded the same way the runner's discovery is, so this answers the same
    question the Job will ask at run time.
    """
    root = Path(project_dir)
    skip = {".git", ".venv", "venv", "node_modules", "__pycache__"}
    for pattern in ("requirements.txt", "*/requirements.txt", "*/*/requirements.txt"):
        for hit in root.glob(pattern):
            if not any(part in skip for part in hit.relative_to(root).parts):
                return True
    return False


def _python_libs(m: Manifest, project_dir=None) -> list[str]:
    """Python libraries to put in the withPackages set. Always include the verify
    lane's own harness — pytest + pytest-cov (the runner always passes ``--cov``)
    and ``requests`` (the api lane's HTTP client, TFactory#892); add
    fastapi/uvicorn/httpx when the commands imply a web app; and, when
    ``project_dir`` is given, the SUT's own declared deps + test extras read from
    its pyproject.toml (#615) so an ingested repo imports without a hand-written
    manifest."""
    libs: list[str] = []
    hay = " ".join(m.verify_commands + m.build_commands + m.proof_verify).lower()
    # Does this project run a PYTHON harness at all? Reused below: a browser
    # lane only implies a Python web stack when there is Python here to serve
    # with.
    py_harness = (m.language or "").lower() in ("", "python") or "pytest" in hay
    if py_harness:
        # `requests` is HARNESS surface, not app surface, so it rides with pytest
        # rather than waiting on the SUT to declare it. TFactory's pytest
        # descriptor instructs Gen-Functional to drive the api lane with
        # `requests` ("already installed" — true of the legacy docker runner
        # image, false of a generated flake). A SUT that doesn't happen to depend
        # on requests therefore produced an env where EVERY api test died at
        # `import requests`, i.e. at collection, and every HTTP-level acceptance
        # criterion came back unverifiable against correct code (TFactory#892).
        libs += ["pytest", "pytest-cov", "requests"]
    # `_needs_browser` alone is NOT enough. A static HTML/JS page has a browser
    # lane and no Python whatsoever, and this clause was handing it fastapi +
    # uvicorn + httpx purely to serve a static file. That derivation misses the
    # binary cache, builds inside the verify Job's cgroup, and gets OOM-killed:
    # TFactory spec 190/192 each lost a jest verdict to
    #     builder failed due to signal 9 (Killed)
    # on a `python313.withPackages` env the project never needed. The browser
    # lane serves static targets without it (see detect_serve_command).
    #
    # An explicit mention in the commands still pulls the stack in, so a project
    # that really uses it is unaffected -- as is any Python project with a
    # browser lane, which is what this clause was for.
    # The browser clause needs a POSITIVE python signal, not merely "language
    # unset". `py_harness` treats an unset language as python so the pytest
    # harness still lands for manifests that omit it -- correct there, wrong
    # here: a JS spec that declares no language was still buying fastapi +
    # uvicorn + httpx off the back of its browser lane, which is the build that
    # OOM-killed the verify Job (TFactory specs 190/192).
    py_explicit = (m.language or "").lower() == "python" or "pytest" in hay
    if (
        "uvicorn" in hay
        or "fastapi" in hay
        or "httpx" in hay
        or (_needs_browser(m) and py_explicit)
    ):
        libs += ["fastapi", "uvicorn", "httpx"]
    if project_dir is not None:
        libs += _deps_from_pyproject(project_dir)
        # #764: the allowlist above can never be complete, and a repo that
        # declares its deps in requirements.txt gets nothing from it at all.
        # Ship pip so the verify Job can install whatever the map missed — the
        # lane installs into a writable target and prepends it to PYTHONPATH.
        # The allowlist stays: it is the hermetic path when the deps happen to
        # be mapped, and pip only fills the gap.
        if _requirements_present(project_dir):
            libs += ["pip"]
    # de-dup, stable order
    seen: set[str] = set()
    out: list[str] = []
    for x in libs:
        if x not in seen:
            seen.add(x)
            out.append(x)
    return out


# `npx <tool>` re-fetches `<tool>` from the npm registry even when the flake has
# already put a version-matched copy on PATH, then runs THAT copy — so the whole
# point of provisioning is silently undone. Proven live: with the flake's
# playwright-test-1.60.0 on PATH, `npx playwright test` reported
# "not found and will be installed: playwright@1.62.1", then died on
# `Cannot find module '@playwright/test'` and found no tests — while
# `playwright test` on the same shell passed in 6.5s.
#
# Only `playwright` is rewritten. The module header states this rule, and the
# flake provably ships that binary whenever a browser lane is implied. Stripping
# `npx` from a tool the flake does NOT ship would turn a working fetch into
# "command not found", which is worse than the bug — so the other npx commands
# discovery emits (mocha, cypress, nyc) are left alone until their toolchains
# are in the flake too.
_NPX_PROVIDED_BY_FLAKE = ("playwright",)

# argv is ["npx", "<tool>", ...]; anything shorter cannot be a rewrite target.
_NPX_MIN_PARTS = 2


def _strip_npx(command: str) -> str:
    """Drop a leading ``npx`` when the flake supplies the tool itself."""
    parts = command.split()
    if len(parts) >= _NPX_MIN_PARTS and parts[0] == "npx" and parts[1] in _NPX_PROVIDED_BY_FLAKE:
        return " ".join(parts[1:])
    return command


def nix_develop_argv(
    flake_dir: str,
    commands: list[str],
    *,
    binary: str = "nix",
    attr: str = "default",
    path_ref: bool = False,
) -> list[str]:
    """argv that materializes `flake_dir`'s devShell and runs `commands` in it.

    `nix develop <dir>#<attr> -c bash -c "<cmd1> && <cmd2>"`. The flake is GC-rooted
    by the store; first run fetches/builds, later runs are cache hits.

    ``path_ref=True`` uses a ``path:`` flake reference instead of the bare dir.
    REQUIRED for a co-mounted git worktree (proven live 2026-06-17): a bare dir
    makes nix use the git fetcher, which (a) rejects the repo on a uid mismatch
    ("repository not owned by current user") and (b) ignores the untracked
    generated flake.nix. ``path:`` copies the path directly — no git, no
    ownership check, untracked flake visible.
    """
    if not commands:
        raise ProvisionError("no commands to run in the nix dev shell")
    joined = " && ".join(_strip_npx(c) for c in commands)
    ref = f"path:{flake_dir}#{attr}" if path_ref else f"{flake_dir}#{attr}"
    return [
        binary,
        "develop",
        ref,
        "--command",
        "bash",
        "-c",
        joined,
    ]


def materialize_or_halt_argv(flake_dir: str, env: dict, **kw) -> list[str]:
    """Build the proof.verify argv (RFC-0005 §3.4). Empty proof => a no-op `true`
    so the caller still gets a runnable command (never a silent skip)."""
    m = Manifest.from_contract(env)
    return nix_develop_argv(flake_dir, m.proof_verify or ["true"], **kw)


# --------------------------------------------------------------------------- #
def _test_npx_strip() -> None:
    """`npx playwright` must become the flake's own binary (TFactory#1152).

    discovery.py emits "npx playwright test" for any repo with a playwright
    config — correct for the docker runner images, fatal on this substrate: npx
    re-fetches a mismatched playwright from npm, that copy cannot resolve
    @playwright/test, and the lane reports zero tests. Every generated browser
    test is then flagged as a runner error and no AC is ever verified.
    """
    argv = nix_develop_argv("/work", ["npx playwright test tests/e2e"])
    assert argv[-1] == "playwright test tests/e2e", argv  # noqa: S101
    # Tools the flake does NOT ship keep their npx — stripping it there would
    # turn a working fetch into "command not found".
    keep = nix_develop_argv("/work", ["npx cypress run", "npx mocha"])
    assert keep[-1] == "npx cypress run && npx mocha", keep  # noqa: S101
    # A bare `npx`, and a command that merely mentions one, are left alone.
    bare = nix_develop_argv("/work", ["npx", "playwright test"])
    assert bare[-1] == "npx && playwright test", bare  # noqa: S101


def _test_go_manifest() -> None:
    """A go env gets the go toolchain and no python at all."""
    # 3b. go manifest -> go toolchain + test/coverage tools, no python/withPackages.
    env_go = {
        "language": "go",
        # 1.25 is an explicitly mapped minor in _GO_ATTR. This said "1.22" while
        # the assert below demanded go_1_25 — Factory#1019 moved the table but
        # not this env, so `python3 scripts/nix_provisioner.py` failed on a
        # clean main and nothing in CI noticed (CI runs pytest, not this
        # module's __main__). The unmapped-minor fallback keeps its own case
        # below (fg2 asserts bare `pkgs.go`).
        "toolchain": {"go": "1.25"},
        "system_packages": ["gotestsum", "gocover-cobertura"],
        "verify_commands": ["go test ./..."],
        "provisioning": {"method": "nix", "ref": "flake.nix", "generated": True},
    }
    fg = generate_flake(env_go)
    assert "pkgs.go_1_25" in fg, fg  # noqa: S101
    assert "pkgs.gotestsum" in fg and "pkgs.gocover-cobertura" in fg, fg  # noqa: S101
    assert "withPackages" not in fg and "python" not in fg, fg  # noqa: S101
    assert "pytest" not in fg, fg  # noqa: S101 — no python libs inferred for a go env
    assert "requests" not in fg, fg  # noqa: S101 — harness libs are python-lane only


def _test_browser_lane_deps() -> None:
    """A browser lane implies a python web stack ONLY for a python project."""
    # 3c. javascript + a BROWSER lane -> node, and no python web stack.
    # A static HTML/JS page has a browser lane and no python at all. This clause
    # used to hand it fastapi + uvicorn + httpx purely to serve a static file;
    # that env missed the binary cache, built inside the verify Job's cgroup and
    # was OOM-killed, costing a jest verdict per run (TFactory spec 190/192).
    env_js_browser = {
        "language": "javascript",
        "toolchain": {"node": "22"},
        "system_packages": ["playwright"],
        "verify_commands": ["npx playwright test"],
        "provisioning": {"method": "nix", "ref": "flake.nix", "generated": True},
    }
    fjb = generate_flake(env_js_browser)
    assert "nodejs" in fjb, fjb  # noqa: S101
    assert "fastapi" not in fjb, fjb  # noqa: S101 — nothing here to serve with python
    assert "uvicorn" not in fjb, fjb  # noqa: S101
    assert "withPackages" not in fjb, fjb  # noqa: S101

    # 3d. a PYTHON project with a browser lane still gets the web stack -- that
    # is what the clause was for, and narrowing it must not take that away.
    env_py_browser = {
        "language": "python",
        "toolchain": {"python": "3.13"},
        "system_packages": ["playwright"],
        "verify_commands": ["pytest -q"],
        "provisioning": {"method": "nix", "ref": "flake.nix", "generated": True},
    }
    fpb = generate_flake(env_py_browser)
    assert "fastapi" in fpb, fpb  # noqa: S101
    assert "uvicorn" in fpb, fpb  # noqa: S101


def _test_descriptor_languages() -> None:
    """Descriptor-declared languages provision via the paved road (RFC-0005).

    These assert against the REAL vendored descriptors, deliberately: a
    descriptor that fails to load, or a languages/ directory missing from the
    vendoring, must fail this self-test rather than silently narrow the
    generator back to its hardcoded tables.
    """
    assert _resolve_descriptor is not None, (  # noqa: S101
        "language_descriptors must be importable beside this module — "
        "vendor them together (see the verification-core drift gate)"
    )
    env_swift = {
        "language": "swift",
        "verify_commands": ["swift test"],
        "provisioning": {"method": "nix", "generated": True},
    }
    fs = generate_flake(env_swift)
    assert "pkgs.swiftpm" in fs and "pkgs.swiftPackages.XCTest" in fs, fs  # noqa: S101
    # Swift's corelibs must land on LD_LIBRARY_PATH or swiftpm dies at manifest
    # compile ("libdispatch.so: cannot open shared object file") — proven on
    # this substrate 2026-09-03.
    assert 'LD_LIBRARY_PATH = "${pkgs.swiftPackages.Dispatch}/lib' in fs, fs  # noqa: S101
    assert "withPackages" not in fs and "pytest" not in fs, fs  # noqa: S101

    fk = generate_flake({"language": "kotlin", "verify_commands": ["gradle test --no-daemon"]})
    assert "pkgs.kotlin" in fk and "pkgs.gradle" in fk and "pkgs.jdk21" in fk, fk  # noqa: S101

    # Aliases resolve to the same descriptor (`spm` names the Swift toolchain).
    fa = generate_flake({"language": "spm", "verify_commands": ["swift test"]})
    assert "pkgs.swiftpm" in fa, fa  # noqa: S101

    # A language neither the tables nor a descriptor declares still FAILS CLOSED.
    try:
        generate_flake({"language": "elixir", "verify_commands": ["mix test"]})
        raise AssertionError("expected ProvisionError for an undeclared language")
    except ProvisionError:
        pass


def _test() -> None:
    # 1. browser manifest -> flake has playwright + browsers env, drops bare chromium.
    env_browser = {
        "language": "python",
        "toolchain": {"python": "3.13"},
        "system_packages": ["chromium"],
        "verify_commands": ["pytest -q", "playwright test"],
        "proof": {"verify": ["python --version", "playwright --version"]},
        "provisioning": {"method": "nix", "ref": "flake.nix", "generated": True},
    }
    flake = generate_flake(env_browser)
    assert "python313.withPackages" in flake, flake
    assert "playwright-test" in flake and "nodejs_22" in flake, flake
    assert "PLAYWRIGHT_BROWSERS_PATH" in flake, flake
    assert "pkgs.chromium" not in flake, "bare chromium must be dropped for the pw stack"
    assert "fastapi" in flake and "pytest" in flake, flake  # web+test libs inferred
    # fonts: headless chromium needs them to render text in a minimal container.
    assert "dejavu_fonts" in flake and "FONTCONFIG_FILE" in flake, flake
    assert "makeFontsConf" in flake, flake

    # 2. non-browser python manifest -> no playwright, no browser env.
    env_plain = {
        "language": "python",
        "toolchain": {"python": "3.12"},
        "verify_commands": ["pytest -q"],
        "provisioning": {"method": "nix"},
    }
    f2 = generate_flake(env_plain)
    assert "python312" in f2, f2
    assert "playwright" not in f2 and "PLAYWRIGHT_BROWSERS_PATH" not in f2, f2
    assert "pytest" in f2, f2
    # TFactory#892: the api lane's HTTP client is harness surface — it must be in
    # EVERY python verify env, including one whose SUT never declares it (a plain
    # manifest with no project_dir at all). Without it `import requests` fails at
    # collection and every HTTP acceptance criterion is unverifiable.
    assert 'p."requests"' in f2, f2  # noqa: S101

    # 3. system packages pass through (minus browser drops).
    env_sys = {
        "language": "python",
        "system_packages": ["pkg-config", "openssl"],
        "verify_commands": ["pytest"],
    }
    f3 = generate_flake(env_sys)
    assert "pkgs.pkg-config" in f3 and "pkgs.openssl" in f3, f3

    _test_go_manifest()

    _test_descriptor_languages()

    _test_browser_lane_deps()
    # unknown/unset go version degrades to bare `pkgs.go` (no system pkgs here,
    # so `pkgs.go` is the sole package line — no false match on gocover etc.).
    fg2 = generate_flake({"language": "go", "verify_commands": ["go test ./..."]})
    assert "pkgs.go" in fg2 and "pkgs.gocover" not in fg2, fg2  # noqa: S101

    # 4. nix develop argv shape.
    argv = nix_develop_argv("/work", ["pytest -q", "playwright test"])
    assert argv[:3] == ["nix", "develop", "/work#default"], argv
    assert argv[-3:] == ["bash", "-c", "pytest -q && playwright test"], argv
    # path_ref for a co-mounted git worktree (avoids the git-fetcher ownership trap).
    argv_p = nix_develop_argv("/work", ["true"], path_ref=True)
    assert argv_p[2] == "path:/work#default", argv_p
    _test_npx_strip()

    # 5. materialize-or-halt uses proof.verify; empty => true.
    a = materialize_or_halt_argv("/work", env_browser)
    assert a[-1] == "python --version && playwright --version", a
    a0 = materialize_or_halt_argv("/work", env_plain)  # no proof
    assert a0[-1] == "true", a0

    # 6. empty commands rejected.
    try:
        nix_develop_argv("/work", [])
        raise AssertionError("expected ProvisionError")
    except ProvisionError:
        pass

    # 7. generated flake is internally consistent (balanced braces, parseable shape).
    assert flake.count("{") == flake.count("}"), "unbalanced braces in generated flake"

    print("nix_provisioner self-tests: passed")
    # Emit a sample for eyeballing when run with --print.
    import sys

    if "--print" in sys.argv:
        print("\n--- sample generated flake (browser manifest) ---\n")
        print(flake)
        print("--- materialize argv ---")
        print(json.dumps(nix_develop_argv("/work", env_browser["verify_commands"])))


if __name__ == "__main__":
    _test()
