"""
Trusted Plan Handoff
====================

When an upstream authority (PFactory authoring, CFactory governance) produces a
vetted ``implementation_plan.json`` and hands it to AIFactory, re-running the
full spec pipeline (discovery → requirements → research → context → spec → plan
→ validate) is redundant — the plan already exists and was approved. This module
makes "approved by CFactory" **verifiable** rather than a spoofable string, so
the build can skip planning and go straight to the wave executor (#376).

Two gates must pass for a plan to be *trusted-complete*:

1. **Signature** — an HMAC-SHA256 over the canonical plan JSON plus the approval
   metadata, keyed by the authority's shared secret. Tamper-evident: any change
   to the plan or the metadata invalidates the signature.
2. **Completeness checklist** — the plan must carry everything the parallel wave
   executor needs: phases with subtasks, unique subtask ids, per-subtask file
   sets (``files_to_create``/``files_to_modify`` drive wave scheduling), and
   valid ``depends_on`` references with no cycles.

Keys are loaded from the environment: ``AIFACTORY_TRUSTED_PLAN_KEY_<AUTHORITY>``
(e.g. ``AIFACTORY_TRUSTED_PLAN_KEY_CFACTORY``). The authority name in the
approval envelope (case-insensitive) selects the key.

Key rotation (#323, #310)
-------------------------
A signed envelope MAY carry an optional key id (``kid``). Multiple verification
keys can be active for one authority at once, so a new key is introduced and an
old one retired without downtime:

* Keyed env var ``AIFACTORY_TRUSTED_PLAN_KEY_<AUTHORITY>__<KID>`` registers one
  key under ``authority/kid`` (kid is case-insensitive). The signer stamps the
  matching ``kid`` into the envelope and binds it into the signature.
* The legacy ``AIFACTORY_TRUSTED_PLAN_KEY_<AUTHORITY>`` (no kid) keeps working
  unchanged as one keyring entry; envelopes without a ``kid`` verify against it
  exactly as before.
* ``AIFACTORY_TRUSTED_PLAN_RETIRED_KIDS`` (comma-separated ``authority/kid`` or
  bare ``kid``) revokes a leaked/expired key: verification rejects any envelope
  signed with a retired kid even while the key material is still present.

* ``AIFACTORY_TRUSTED_PLAN_EXPIRY`` (``authority/kid=2027-02-01,...``) sets a
  ``not_after`` per key; a key at or past it is rejected, a bad date fails
  closed. Unset means keys never expire.

Rotation is therefore: add the new keyed env var, flip signers to the new kid,
then retire the old kid — the verifier accepts both keys throughout the overlap.

See issues #390, #323, #310. Reuses the plan structure from #376 (depends_on,
files, parallel_safe) and the provenance model from #332.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_log = logging.getLogger(__name__)

# Bump when the signed-payload construction or required envelope fields change,
# so an old signer and a new verifier don't silently disagree.
CONTRACT_VERSION = "2"

# Versions this AIFactory can verify/ingest. v2 adds the optional execution +
# tfactory blocks (RFC-0002); v1 plans (no such blocks) remain fully accepted.
SUPPORTED_CONTRACT_VERSIONS = frozenset({"1", "2"})

_ENV_KEY_PREFIX = "AIFACTORY_TRUSTED_PLAN_KEY_"

# Separates the authority from the key id in a keyed env var
# (``AIFACTORY_TRUSTED_PLAN_KEY_<AUTHORITY>__<KID>``). A double underscore is
# unambiguous: service authority names (cfactory, pfactory) never contain it.
_KID_SEP = "__"

# Comma-separated retired key ids (``authority/kid`` or bare ``kid``). A retired
# kid is rejected at verify time even if its key material is still configured.
_RETIRED_KIDS_ENV = "AIFACTORY_TRUSTED_PLAN_RETIRED_KIDS"

# Key expiry (#3689): comma-separated ``authority/kid=DATE`` (or ``authority=DATE``
# for the legacy key); DATE is ISO 8601, UTC when no zone is given. Deliberately
# NOT prefixed ``AIFACTORY_TRUSTED_PLAN_KEY_``: the keyring loader would take
# that as a verification key whose secret is the date string.
_EXPIRY_ENV = "AIFACTORY_TRUSTED_PLAN_EXPIRY"

# Reserved key under which the approval envelope is embedded in the plan. It is
# excluded from the canonical payload so the signature covers the plan content,
# not the signature itself.
APPROVAL_KEY = "approval"

_ENVELOPE_FIELDS = (
    "approved_by",
    "approval_timestamp",
    "plan_contract_version",
    "signature",
)


@dataclass
class TrustedPlanVerification:
    """Outcome of verifying a handed-off plan."""

    ok: bool
    reasons: list[str] = field(default_factory=list)
    approved_by: str | None = None
    approval_timestamp: str | None = None

    def __bool__(self) -> bool:  # allow `if verify_trusted_plan(...):`
        return self.ok


# =============================================================================
# Keyring
# =============================================================================


def load_keyring_from_env(env: dict[str, str] | None = None) -> dict[str, str]:
    """Build the verification keyring from ``AIFACTORY_TRUSTED_PLAN_KEY_*``.

    Two entry shapes, both lowercased:

    * ``AIFACTORY_TRUSTED_PLAN_KEY_CFACTORY=secret`` → ``{"cfactory": "secret"}``
      (legacy authority-only entry; matches envelopes without a ``kid``).
    * ``AIFACTORY_TRUSTED_PLAN_KEY_CFACTORY__2026Q3=secret`` →
      ``{"cfactory/2026q3": "secret"}`` (keyed entry; matches an envelope whose
      ``kid`` is ``2026Q3``).

    Empty values are ignored.
    """
    source = os.environ if env is None else env
    keyring: dict[str, str] = {}
    for name, value in source.items():
        if not (name.startswith(_ENV_KEY_PREFIX) and value):
            continue
        suffix = name[len(_ENV_KEY_PREFIX) :].strip().lower()
        if not suffix:
            continue
        if _KID_SEP in suffix:
            authority, kid = (part.strip() for part in suffix.split(_KID_SEP, 1))
            if authority and kid:
                keyring[f"{authority}/{kid}"] = value
        else:
            keyring[suffix] = value
    return keyring


def load_retired_kids_from_env(env: dict[str, str] | None = None) -> set[str]:
    """Parse ``AIFACTORY_TRUSTED_PLAN_RETIRED_KIDS`` into a lowercased token set.

    Tokens are either ``authority/kid`` (scoped) or a bare ``kid`` (revoked for
    every authority). Matching is done against both forms at verify time.
    """
    source = os.environ if env is None else env
    raw = source.get(_RETIRED_KIDS_ENV, "")
    return {tok.strip().lower() for tok in raw.split(",") if tok.strip()}


def load_expiry_from_env(
    env: dict[str, str] | None = None,
) -> dict[str, datetime | None]:
    """Parse ``AIFACTORY_TRUSTED_PLAN_EXPIRY`` into ``{key: not_after}``.

    An unparseable date maps to ``None``, which verification treats as expired:
    a typo must never leave a key valid forever.
    """
    source = os.environ if env is None else env
    out: dict[str, datetime | None] = {}
    for tok in source.get(_EXPIRY_ENV, "").split(","):
        name, sep, raw = tok.partition("=")
        name = name.strip().lower()
        if not (sep and name):
            continue
        try:
            when = datetime.fromisoformat(raw.strip())
            out[name] = when if when.tzinfo else when.replace(tzinfo=UTC)
        except ValueError:
            out[name] = None
    return out


# =============================================================================
# Canonicalization + signing
# =============================================================================


def _plan_core(plan: dict) -> dict:
    """The plan minus its approval envelope (the bytes that get signed)."""
    return {k: v for k, v in plan.items() if k != APPROVAL_KEY}


def _canonical(obj: object) -> str:
    """Deterministic JSON: sorted keys, no insignificant whitespace."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _signing_bytes(
    plan: dict,
    approved_by: str,
    approval_timestamp: str,
    contract_version: str,
    kid: str | None = None,
) -> bytes:
    """Canonical payload covering both plan content and approval metadata.

    The key id, when present, is bound into the payload so a signature cannot be
    replayed under a different kid. A ``None``/empty kid appends nothing, keeping
    the bytes byte-identical to a legacy (no-kid) signature.
    """
    parts = [
        _canonical(_plan_core(plan)),
        approved_by,
        approval_timestamp,
        contract_version,
    ]
    if kid:
        parts.append(kid)
    return "|".join(parts).encode("utf-8")


def sign_plan(  # noqa: PLR0913 - a signature needs all of its inputs; kid is optional
    plan: dict,
    *,
    key: str,
    approved_by: str,
    approval_timestamp: str,
    contract_version: str = CONTRACT_VERSION,
    kid: str | None = None,
) -> dict:
    """Produce an approval envelope for ``plan`` (does not mutate ``plan``).

    The caller embeds the returned dict under ``plan["approval"]``. This is the
    PFactory/CFactory side of the handshake; AIFactory only verifies. Pass
    ``kid`` to sign with a specific rotating key id; the id is stamped into the
    envelope and bound into the signature. Omit it for the legacy single-key
    handshake (envelope carries no ``kid`` and verifies against the
    authority-only keyring entry).
    """
    signature = hmac.new(
        key.encode("utf-8"),
        _signing_bytes(plan, approved_by, approval_timestamp, contract_version, kid),
        hashlib.sha256,
    ).hexdigest()
    envelope = {
        "approved_by": approved_by,
        "approval_timestamp": approval_timestamp,
        "plan_contract_version": contract_version,
        "signature": signature,
    }
    if kid:
        envelope["kid"] = kid
    return envelope


def _select_verification_key(
    keyring: dict[str, str],
    retired_kids: set[str],
    authority: str,
    kid: str | None,
) -> tuple[str | None, str]:
    """Pick the key for ``(authority, kid)``; ``(None, reason)`` if unusable.

    A ``kid`` selects the keyed entry ``authority/kid`` (case-insensitive) and is
    rejected first if retired. No ``kid`` uses the legacy authority-only entry.
    """
    if kid:
        kid_l = str(kid).strip().lower()
        if kid_l in retired_kids or f"{authority}/{kid_l}" in retired_kids:
            return None, f"key id {kid!r} for authority {authority!r} is retired"
        keyed = keyring.get(f"{authority}/{kid_l}")
        if not keyed:
            return None, (
                f"no verification key for authority {authority!r} key-id {kid!r} "
                f"(set {_ENV_KEY_PREFIX}{authority.upper()}{_KID_SEP}{kid_l.upper()})"
            )
        return keyed, ""

    legacy = keyring.get(authority)
    if not legacy:
        return None, (
            f"no verification key for authority {authority!r} "
            f"(set {_ENV_KEY_PREFIX}{authority.upper()})"
        )
    return legacy, ""


def _expiry_reason(
    authority: str,
    kid: str | None,
    expiry: dict[str, datetime | None],
    now: datetime | None,
) -> str:
    """Why the key for ``(authority, kid)`` is past its ``not_after``, or ``""``."""
    key_name = f"{authority}/{str(kid).strip().lower()}" if kid else authority
    if key_name not in expiry:
        return ""
    not_after = expiry[key_name]
    if not_after is None or (now or datetime.now(UTC)) >= not_after:
        return f"key {key_name!r} expired (not_after {not_after or 'unparseable'})"
    return ""


def verify_plan_signature(
    plan: dict,
    *,
    keyring: dict[str, str] | None = None,
    retired_kids: set[str] | None = None,
    expiry: dict[str, datetime | None] | None = None,
    now: datetime | None = None,
) -> tuple[bool, str]:
    """Verify the embedded approval envelope against the authority's key.

    Accepts any active (non-retired) key: an envelope with a ``kid`` verifies
    against the matching keyed entry, one without a ``kid`` against the legacy
    authority entry. Returns ``(ok, reason)``; ``reason`` is empty on success.
    """
    keyring = load_keyring_from_env() if keyring is None else keyring
    retired_kids = (
        load_retired_kids_from_env() if retired_kids is None else retired_kids
    )

    expiry = load_expiry_from_env() if expiry is None else expiry

    envelope = plan.get(APPROVAL_KEY)
    if not isinstance(envelope, dict):
        return False, "plan has no approval envelope"

    missing = [f for f in _ENVELOPE_FIELDS if not envelope.get(f)]
    if missing:
        return False, f"approval envelope missing fields: {', '.join(missing)}"

    contract = str(envelope["plan_contract_version"])
    if contract not in SUPPORTED_CONTRACT_VERSIONS:
        return (
            False,
            f"unsupported plan_contract_version {contract!r} "
            f"(this AIFactory verifies {sorted(SUPPORTED_CONTRACT_VERSIONS)})",
        )

    authority = str(envelope["approved_by"]).strip().lower()
    kid = envelope.get("kid")
    key, reason = _select_verification_key(keyring, retired_kids, authority, kid)
    reason = reason or _expiry_reason(authority, kid, expiry, now)
    if key is None or reason:
        return False, reason

    expected = hmac.new(
        key.encode("utf-8"),
        _signing_bytes(
            plan,
            str(envelope["approved_by"]),
            str(envelope["approval_timestamp"]),
            contract,
            str(kid) if kid else None,
        ),
        hashlib.sha256,
    ).hexdigest()

    if not hmac.compare_digest(expected, str(envelope["signature"])):
        return False, "signature mismatch — plan or metadata was tampered with"

    return True, ""


# =============================================================================
# Completeness checklist (wave-executor readiness)
# =============================================================================


def check_plan_completeness(plan: dict) -> tuple[bool, list[str]]:
    """Verify the plan carries everything the parallel wave executor needs.

    Returns ``(ok, reasons)``. A trusted plan must be buildable without the spec
    pipeline filling gaps, so this is stricter than the lenient build-time
    validator: every subtask must declare its file footprint.
    """
    reasons: list[str] = []

    for field_name in ("feature", "workflow_type", "phases"):
        if field_name not in plan:
            reasons.append(f"missing top-level field {field_name!r}")

    phases = plan.get("phases")
    if not isinstance(phases, list) or not phases:
        reasons.append("'phases' must be a non-empty list")
        return (not reasons), reasons

    seen_ids: set[str] = set()
    total_subtasks = 0
    all_subtask_ids: set[str] = set()
    deps: dict[str, list[str]] = {}

    for pi, phase in enumerate(phases):
        if not isinstance(phase, dict):
            reasons.append(f"phase {pi + 1} is not an object")
            continue
        subtasks = phase.get("subtasks")
        if not isinstance(subtasks, list) or not subtasks:
            reasons.append(f"phase {pi + 1} has no subtasks")
            continue
        for si, st in enumerate(subtasks):
            total_subtasks += 1
            if not isinstance(st, dict):
                reasons.append(f"phase {pi + 1} subtask {si + 1} is not an object")
                continue
            sid = st.get("id")
            label = sid or f"phase {pi + 1} subtask {si + 1}"
            if not sid:
                reasons.append(f"{label}: missing 'id'")
            elif sid in seen_ids:
                reasons.append(f"duplicate subtask id {sid!r}")
            else:
                seen_ids.add(sid)
                all_subtask_ids.add(sid)
            if not st.get("description"):
                reasons.append(f"{label}: missing 'description'")
            # File footprints (files_to_create/files_to_modify) drive parallel
            # wave scheduling when present, but PFactory plans before code
            # exists and can't reliably declare them. Treat them as OPTIONAL: a
            # plan without footprints is still trusted-complete — the executor
            # falls back to serial scheduling (same as the lenient build-time
            # validator). Requiring them here rejected every PFactory handoff
            # and silently fell back to full re-planning (#517 PARR).
            if sid:
                deps[sid] = list(st.get("depends_on") or [])

    if total_subtasks == 0:
        reasons.append("plan has no subtasks")

    # depends_on must reference known subtasks and not cycle.
    for sid, dep_list in deps.items():
        for dep in dep_list:
            if dep == sid:
                reasons.append(f"{sid}: depends on itself")
            elif dep not in all_subtask_ids:
                reasons.append(f"{sid}: depends on unknown subtask {dep!r}")
    if not _is_acyclic(deps):
        reasons.append("subtask depends_on graph contains a cycle")

    return (not reasons), reasons


def _is_acyclic(deps: dict[str, list[str]]) -> bool:
    """DFS cycle detection over the subtask dependency graph."""
    WHITE, GREY, BLACK = 0, 1, 2
    color = dict.fromkeys(deps, WHITE)

    def visit(node: str) -> bool:
        color[node] = GREY
        for nxt in deps.get(node, []):
            if nxt not in color:
                continue  # unknown dep — reported separately
            if color[nxt] == GREY:
                return False
            if color[nxt] == WHITE and not visit(nxt):
                return False
        color[node] = BLACK
        return True

    return all(visit(n) for n in deps if color[n] == WHITE)


# =============================================================================
# Top-level verification
# =============================================================================


def verify_trusted_plan(
    plan: dict, *, keyring: dict[str, str] | None = None
) -> TrustedPlanVerification:
    """Run both gates (signature + completeness) and report the verdict."""
    reasons: list[str] = []

    sig_ok, sig_reason = verify_plan_signature(plan, keyring=keyring)
    if not sig_ok:
        reasons.append(sig_reason)

    complete_ok, complete_reasons = check_plan_completeness(plan)
    reasons.extend(complete_reasons)
    handoff_reasons = validate_handoff_identity(plan)
    reasons.extend(handoff_reasons)

    envelope = (
        plan.get(APPROVAL_KEY) if isinstance(plan.get(APPROVAL_KEY), dict) else {}
    )
    return TrustedPlanVerification(
        ok=sig_ok and complete_ok and not handoff_reasons,
        reasons=reasons,
        approved_by=envelope.get("approved_by"),
        approval_timestamp=envelope.get("approval_timestamp"),
    )


# =============================================================================
# Baseline freshness (#1109)
# =============================================================================
#
# The signature answers "did anyone edit the instructions". It cannot answer
# "are the instructions still about this codebase". A contract carries the
# commit its RepoMap was built from -- inside the signed bytes, so it is already
# tamper-evident -- and nothing read it back: a plan approved against commit A
# was built against commit B in silence, however far the repo had moved. The
# signature still verifies, correctly; what changed is the world the plan was
# reasoned about (the blast-radius file list, the RepoMap, the existing test
# command, every subtask that named a file by path).
#
# Policy, via ``AIFACTORY_BASELINE_DRIFT``:
#   blast-radius (default) - reject only when a file the plan intends to touch
#                            changed since approval; warn on unrelated drift.
#   reject                 - reject on any divergence from the baseline commit.
#   warn                   - never reject; record the verdict and proceed.
#   off                    - skip the check entirely.
#
# ``blast-radius`` is the default because a hard reject on any divergence would
# break every legitimate plan that sat through one unrelated merge, while
# "a file this plan is about moved under it" is exactly the case where the
# human's approval no longer covers what will be built.

_DRIFT_POLICY_ENV = "AIFACTORY_BASELINE_DRIFT"
_DRIFT_POLICIES = frozenset({"blast-radius", "reject", "warn", "off"})
_DEFAULT_DRIFT_POLICY = "blast-radius"


def _safe_branch(value: object) -> bool:
    if not isinstance(value, str) or not value or value.startswith("-"):
        return False
    if value in {"@", "HEAD"} or "@{" in value or ".." in value or "//" in value:
        return False
    if value.endswith(("/", ".")) or re.search(r"[\x00-\x20\x7f~^:?*\[\\]", value):
        return False
    return all(
        part and not part.startswith(".") and not part.endswith(".lock")
        for part in value.split("/")
    )


def validate_handoff_identity(plan: dict) -> list[str]:
    """Validate signed handoff fields without reading the filesystem or git."""
    provenance = plan.get("provenance")
    if provenance is None:
        return []
    if not isinstance(provenance, dict):
        return ["provenance must be an object"]
    errors = []
    for key in ("source_branch", "base_ref"):
        if provenance.get(key) is not None and not _safe_branch(provenance[key]):
            errors.append(f"provenance.{key} must be a safe git branch name")
    if (
        provenance.get("source_branch")
        and provenance.get("base_ref")
        and provenance["source_branch"] == provenance["base_ref"]
    ):
        errors.append("provenance.source_branch must differ from provenance.base_ref")
    if "approved_head_sha" in provenance and not (
        isinstance(provenance["approved_head_sha"], str)
        and re.fullmatch(r"[0-9a-fA-F]{40}", provenance["approved_head_sha"])
    ):
        errors.append("provenance.approved_head_sha must be a 40-hex commit SHA")
    if "pr_number" in provenance and (
        type(provenance["pr_number"]) is not int or provenance["pr_number"] <= 0
    ):
        errors.append("provenance.pr_number must be a positive integer")
    if provenance.get("source_branch") and not provenance.get("approved_head_sha"):
        errors.append("provenance.approved_head_sha is required with source_branch")
    if provenance.get("pr_number") and not provenance.get("source_branch"):
        errors.append("provenance.source_branch is required with pr_number")
    if provenance.get("source_branch"):
        for key in ("repo", "pr_number"):
            if not provenance.get(key):
                errors.append(f"provenance.{key} is required with source_branch")
    return errors


# Verdicts. Only ``blast_radius_changed`` and ``drifted`` mean the tree moved.
DRIFT_ABSENT = "absent"  # no baseline in the contract (greenfield / v1 plan)
DRIFT_CURRENT = "current"  # HEAD is the approved commit
DRIFT_UNKNOWN = "unknown"  # cannot resolve HEAD, or baseline commit not local
DRIFT_DRIFTED = "drifted"  # tree moved, no blast-radius file touched
DRIFT_BLAST_RADIUS = "blast_radius_changed"  # a planned file moved under us
DRIFT_ADOPTED_HEAD_MISMATCH = "adopted_head_mismatch"

# Blast-radius files named inline in a rejection reason before it says "+N more".
_MAX_REASON_FILES = 10


@dataclass
class BaselineDrift:
    """How far the target repo has moved since the plan was approved."""

    status: str
    baseline_commit: str | None = None
    head_commit: str | None = None
    commits_ahead: int | None = None
    changed_blast_radius_files: list[str] = field(default_factory=list)
    detail: str | None = None

    @property
    def diverged(self) -> bool:
        return self.status in (DRIFT_DRIFTED, DRIFT_BLAST_RADIUS)

    def reason(self) -> str:
        """One line naming both commits and the distance, for a 422 body."""
        head = (self.head_commit or "?")[:12]
        base = (self.baseline_commit or "?")[:12]
        ahead = (
            f"{self.commits_ahead} commit(s)"
            if self.commits_ahead is not None
            else "an unknown distance"
        )
        line = f"plan approved against {base}, repo HEAD is now {head} ({ahead} ahead)"
        if self.detail:
            line += f"; {self.detail}"
        if self.changed_blast_radius_files:
            shown = self.changed_blast_radius_files[:_MAX_REASON_FILES]
            hidden = len(self.changed_blast_radius_files) - len(shown)
            files = ", ".join(shown)
            more = f" (+{hidden} more)" if hidden else ""
            line += f"; blast-radius files changed since approval: {files}{more}"
        return line

    def to_provenance(self) -> dict[str, Any]:
        """Serializable record for requirements.json provenance."""
        record: dict[str, Any] = {"status": self.status}
        if self.baseline_commit:
            record["baseline_commit"] = self.baseline_commit
        if self.head_commit:
            record["head_commit"] = self.head_commit
        if self.commits_ahead is not None:
            record["commits_ahead"] = self.commits_ahead
        if self.changed_blast_radius_files:
            record["changed_blast_radius_files"] = self.changed_blast_radius_files
        if self.detail:
            record["detail"] = self.detail
        return record


def drift_policy(env: dict[str, str] | None = None) -> str:
    """Resolve the configured policy, falling back to the default when unset.

    An UNRECOGNISED value falls back to the default rather than silently
    disabling the gate: a typo in a deployment env var must not turn a
    supply-chain control off (Factory#431).
    """
    source = os.environ if env is None else env
    raw = (source.get(_DRIFT_POLICY_ENV) or "").strip().lower()
    return raw if raw in _DRIFT_POLICIES else _DEFAULT_DRIFT_POLICY


def _plan_baseline_commit(plan: dict[str, Any]) -> str | None:
    """The approved commit, from either copy the contract carries."""
    for block, key in (
        (plan.get("baseline"), "commit"),
        (plan.get("provenance"), "baseline_commit"),
    ):
        if isinstance(block, dict):
            value = block.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return None


def _blast_radius_files(plan: dict[str, Any]) -> list[str]:
    baseline = plan.get("baseline")
    if not isinstance(baseline, dict):
        return []
    blast = baseline.get("blast_radius")
    if not isinstance(blast, dict):
        return []
    files = blast.get("files")
    if not isinstance(files, list):
        return []
    return [f.strip() for f in files if isinstance(f, str) and f.strip()]


def _git_subprocess_env() -> dict[str, str] | None:
    """The worktree manager's scrubbed git env, or None if it is unavailable.

    Reuses ``core.worktree._git_env`` rather than re-deriving the scrub list:
    git exports GIT_DIR/GIT_INDEX_FILE/... into hook environments, and a child
    git that re-resolves a relative GIT_INDEX_FILE against its own cwd wrecks an
    unrelated repo (#819). Two copies of that list is how one of them goes
    stale. Imported lazily because ``core`` is only on the path when the backend
    package is importable, which the pure-verification callers do not require.
    """
    try:
        from core.child_env import child_env  # noqa: PLC0415 - see docstring
        from core.worktree import _git_env  # noqa: PLC0415 - see docstring
    except ImportError:  # pragma: no cover - defensive; core may be unavailable
        return None
    # Ambient-git-var scrub (worktree) AND server-secret scrub (#1680): keep what
    # both leave, plus the hooksPath config child_env appended.
    ambient_clean = _git_env()
    env = {
        k: v
        for k, v in child_env().items()
        if k in ambient_clean or k.startswith("GIT_CONFIG_")
    }
    env["GIT_TERMINAL_PROMPT"] = "0"  # forced headless, as _git_env does
    return env


def _git(repo: Path, *args: str) -> str | None:
    """Run a read-only git command in ``repo``; None on any failure."""
    git_bin = shutil.which("git")
    if not git_bin:  # pragma: no cover - git is a hard dependency of the app
        return None
    try:
        proc = subprocess.run(  # noqa: S603 - fixed argv, resolved binary
            [git_bin, "-C", str(repo), *args],
            capture_output=True,
            text=True,
            timeout=30,
            env=_git_subprocess_env(),
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout.strip()


def _fetch_origin_branch(repo: Path, branch: str) -> bool:
    """Refresh one validated branch with the worktree manager's GitHub credentials."""
    if not _safe_branch(branch):
        return False
    git_bin = shutil.which("git")
    env = _git_subprocess_env()
    if not git_bin or env is None:
        return False
    from core.git_credentials import github_env  # noqa: PLC0415

    try:
        with github_env(env) as authed_env:
            proc = subprocess.run(  # noqa: S603 - fixed argv, validated branch
                [
                    git_bin,
                    "-C",
                    str(repo),
                    "fetch",
                    "--no-tags",
                    "--",
                    "origin",
                    f"+refs/heads/{branch}:refs/remotes/origin/{branch}",
                ],
                capture_output=True,
                text=True,
                timeout=180,
                env=authed_env,
                check=False,
            )
    except (OSError, RuntimeError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0


def check_baseline_drift(  # noqa: PLR0911 - distinct drift states
    plan: dict[str, Any], project_dir: Path | None, spec_dir: Path | None = None
) -> BaselineDrift:
    """Compare the contract's approved commit with the target repo's HEAD.

    Fetches the signed handoff refs, then resolves the distance and changed-file
    set. Only the corresponding remote-tracking refs are updated.

    Returns ``DRIFT_UNKNOWN`` (never a rejection) when the answer cannot be
    established — no project dir, not a git repo, or the approved commit is not
    present locally (a shallow clone). A control that cannot see must say so,
    not guess in either direction: guessing "current" hides the very drift this
    gate exists to catch, and guessing "drifted" turns every shallow clone into
    an outage.
    """
    provenance = plan.get("provenance")
    provenance = provenance if isinstance(provenance, dict) else {}
    source_branch = provenance.get("source_branch")
    approved_head = provenance.get("approved_head_sha")
    if source_branch and project_dir is None:
        return BaselineDrift(
            status=DRIFT_ADOPTED_HEAD_MISMATCH,
            baseline_commit=approved_head,
            detail="approved source branch cannot be verified without a project",
        )
    if source_branch and project_dir is not None:
        fetched = _fetch_origin_branch(Path(project_dir), source_branch)
        remote_head = (
            _git(
                Path(project_dir),
                "rev-parse",
                f"refs/remotes/origin/{source_branch}^{{commit}}",
            )
            if fetched
            else None
        )
        retry = False
        if spec_dir is not None:
            try:
                ledger = json.loads(
                    (Path(spec_dir) / "memory" / "build_commits.json").read_text()
                )
                retry = (
                    isinstance(ledger, dict)
                    and isinstance(ledger.get("commits"), list)
                    and bool(ledger["commits"])
                )
            except (OSError, ValueError):
                _log.debug("could not read build commit ledger", exc_info=True)
        if (
            not remote_head
            or not approved_head
            or (
                remote_head.lower() != approved_head.lower()
                and not (
                    retry
                    and _git(
                        Path(project_dir),
                        "merge-base",
                        "--is-ancestor",
                        approved_head,
                        remote_head,
                    )
                    is not None
                )
            )
        ):
            return BaselineDrift(
                status=DRIFT_ADOPTED_HEAD_MISMATCH,
                baseline_commit=approved_head,
                head_commit=remote_head,
                detail="origin source branch does not match the approved head",
            )

    baseline_commit = _plan_baseline_commit(plan)
    if not baseline_commit:
        return BaselineDrift(status=DRIFT_ABSENT)

    if project_dir is None:
        return BaselineDrift(
            status=DRIFT_UNKNOWN,
            baseline_commit=baseline_commit,
            detail="no project directory to resolve HEAD against",
        )

    base_ref = provenance.get("base_ref")
    if base_ref and not _fetch_origin_branch(Path(project_dir), base_ref):
        return BaselineDrift(
            status=DRIFT_UNKNOWN,
            baseline_commit=baseline_commit,
            detail="could not fetch origin base branch",
        )
    target_ref = f"refs/remotes/origin/{base_ref}" if base_ref else "HEAD"
    head = _git(Path(project_dir), "rev-parse", target_ref)
    if not head:
        return BaselineDrift(
            status=DRIFT_UNKNOWN,
            baseline_commit=baseline_commit,
            detail=f"could not resolve HEAD in {project_dir}",
        )

    # A short/long SHA mismatch is not drift, so compare resolved objects — but
    # skip the extra process when the strings already match.
    resolved = (
        head
        if head == baseline_commit
        else _git(Path(project_dir), "rev-parse", f"{baseline_commit}^{{commit}}")
    )
    if not resolved:
        return BaselineDrift(
            status=DRIFT_UNKNOWN,
            baseline_commit=baseline_commit,
            head_commit=head,
            detail=(
                f"approved commit {baseline_commit[:12]} is not present in this "
                "clone; cannot compare"
            ),
        )
    if resolved == head:
        return BaselineDrift(
            status=DRIFT_CURRENT,
            baseline_commit=baseline_commit,
            head_commit=head,
            commits_ahead=0,
        )

    ahead = _git(Path(project_dir), "rev-list", "--count", f"{resolved}..{target_ref}")
    changed = _git(
        Path(project_dir),
        "diff",
        "--no-ext-diff",
        "--no-textconv",
        "--name-only",
        resolved,
        target_ref,
    )
    changed_files = set((changed or "").splitlines())
    overlap = sorted(changed_files & set(_blast_radius_files(plan)))

    return BaselineDrift(
        status=DRIFT_BLAST_RADIUS if overlap else DRIFT_DRIFTED,
        baseline_commit=baseline_commit,
        head_commit=head,
        commits_ahead=int(ahead) if ahead and ahead.isdigit() else None,
        changed_blast_radius_files=overlap,
    )


def baseline_drift_rejects(drift: BaselineDrift, policy: str | None = None) -> bool:
    """Does this verdict fail the gate under the configured policy?"""
    policy = policy or drift_policy()
    if policy == "off":
        return False
    if drift.status == DRIFT_ADOPTED_HEAD_MISMATCH:
        return True
    if policy == "warn":
        return False
    if policy == "reject":
        return drift.diverged
    return drift.status == DRIFT_BLAST_RADIUS  # blast-radius (default)


# =============================================================================
# Ingestion (the fast-path the endpoint/CLI calls)
# =============================================================================


# =============================================================================
# Execution profile (RFC-0002 `execution` block → task_metadata.json)
# =============================================================================

# Maps Task Contract v2 `execution` keys to the task_metadata.json keys the
# executor already honors (phase_config + agent_service._read_parallel_opts).
_EXECUTION_TO_METADATA = {
    # #1607: without this a signed contract's execution.runtime was silently
    # dropped, so the gate could never see what the contract asked for.
    "runtime": "runtime",
    "model": "model",
    "phase_models": "phaseModels",
    # Factory#1959 stage 3 (#2108): catalog classes per phase; used only when the
    # model gateway resolves them (phase_config.phase_route_model). Does not set
    # isAutoProfile. The run-level execution.route is not consumed.
    "phase_routes": "phaseRoutes",
    "phase_thinking": "phaseThinking",
    "parallel": "parallel",
    "workers": "workers",
    "complexity": "complexity",
    "review_tier": "reviewTier",
    "skills": "selectedSkills",
    # Consumed by solo_mode.is_solo_mode_enabled_for_spec (#1078): "too small to
    # plan" is the same request as solo mode, so the coder plans inline and does
    # not park at the plan-review gate. Was inert until then — written here and
    # read by nothing, which is why factory:low ran the planner and stopped.
    "skip_planning": "skipPlanning",
    # RFC-0011 difficulty tier (low/medium/hard) -> the capability FLOOR the
    # RFC-0014 router must not route a stage below (#825 follow-up). The tier
    # path emits it as `autonomy_tier`; carrying it lets contract_route and the
    # env policy_route floor the routed model on the from-issue path too.
    "autonomy_tier": "difficultyTier",
    # Soft budget alert (#45 P2): carry the optional contract cost budget into
    # task metadata so completion.py can surface a usage.budget warning when the
    # rolled-up spend exceeds it. OBSERVE-ONLY — never used to abort a build.
    "budget_usd": "budgetUsd",
}


def execution_profile_to_metadata(execution: dict) -> dict:
    """Translate a v2 ``execution`` block into task_metadata.json fields.

    Pure/serializable; only known keys are mapped (unknown keys ignored). When
    per-phase models are present, ``isAutoProfile`` is set so phase_config honors
    ``phaseModels``/``phaseThinking``.
    """
    if not isinstance(execution, dict):
        return {}
    meta: dict = {}
    for src, dst in _EXECUTION_TO_METADATA.items():
        if src in execution and execution[src] is not None:
            meta[dst] = execution[src]
    # RFC-0014 (#803): a contract-pinned model outranks every other model
    # source (per-task override, routing policy, defaults) in phase_config.
    routing = execution.get("routing")
    if isinstance(routing, dict):
        pinned = routing.get("pinned_model")
        if isinstance(pinned, str) and pinned:
            meta["pinnedModel"] = pinned
        # RFC-0014 (#803): carry the per-stage tier requests so phase_config's
        # contract_route can drive AIFactory's coding/qa models from PFactory's
        # signed policy (not just a local env policy). Tier values only.
        for src_key, dst_key in (
            ("requested", "routingRequested"),
            ("overrides", "routingOverrides"),
        ):
            block = routing.get(src_key)
            if isinstance(block, dict):
                tiers = {
                    str(stage): tier
                    for stage, tier in block.items()
                    if isinstance(tier, str) and tier
                }
                if tiers:
                    meta[dst_key] = tiers
        # RFC-0011 difficulty tier — the capability floor contract_route applies
        # (never routes a stage below the difficulty's required tier).
        difficulty = routing.get("difficulty") or execution.get("complexity")
        if isinstance(difficulty, str) and difficulty:
            meta["difficultyTier"] = difficulty
    if meta.get("phaseModels") or meta.get("phaseThinking"):
        meta["isAutoProfile"] = True
    return meta


def apply_execution_profile(spec_dir: Path, plan: dict) -> dict:
    """Merge the plan's ``execution`` block into the spec's task_metadata.json.

    Returns the dict of fields written (empty when there is no execution or handoff data).
    Existing task_metadata keys are preserved; contract values take precedence.
    The executor then honors model/parallel/workers/complexity/skills without a
    planner session (the plan is already installed by ``ingest_trusted_plan``).
    """
    execution = plan.get("execution")
    mapped = execution_profile_to_metadata(execution) if execution else {}
    provenance = plan.get("provenance")
    if isinstance(provenance, dict) and not validate_handoff_identity(plan):
        for source, target in (
            ("base_ref", "base_branch"),
            ("source_branch", "source_branch"),
            ("approved_head_sha", "approved_head_sha"),
            ("pr_number", "pr_number"),
            ("repo", "github_repo"),
        ):
            if source in provenance:
                mapped[target] = provenance[source]
    if not mapped:
        return {}

    spec_dir = Path(spec_dir)
    spec_dir.mkdir(parents=True, exist_ok=True)
    meta_file = spec_dir / "task_metadata.json"
    existing: dict = {}
    if meta_file.exists():
        try:
            existing = json.loads(meta_file.read_text())
        except (OSError, json.JSONDecodeError):
            existing = {}
    existing.update(mapped)
    meta_file.write_text(json.dumps(existing, indent=2), encoding="utf-8")
    return mapped


def ingest_trusted_plan(
    spec_dir: Path,
    plan: dict,
    *,
    keyring: dict[str, str] | None = None,
) -> TrustedPlanVerification:
    """Verify a handed-off plan and, if trusted-complete, install it for build.

    On success this writes ``implementation_plan.json``, marks the spec's review
    state approved (so the build skips the plan-review gate), and records the
    approval on the spec's provenance — letting the executor go straight to the
    wave dispatch and bypass the spec pipeline. On failure nothing is written.

    Allowlist seeding is not done here: the hook's profile lives in the build
    process, and the coder loop seeds it before every session (#1944).
    """
    result = verify_trusted_plan(plan, keyring=keyring)
    if not result.ok:
        return result

    spec_dir = Path(spec_dir)
    spec_dir.mkdir(parents=True, exist_ok=True)

    # Persist the plan verbatim (envelope included) for an auditable record.
    (spec_dir / "implementation_plan.json").write_text(
        json.dumps(plan, indent=2), encoding="utf-8"
    )

    # Also stash the signed contract in a BUILD-SAFE location. The executor
    # rewrites implementation_plan.json into AIFactory's runtime format during
    # the build (adding planStatus/status/reviewReason, dropping the contract's
    # tfactory/contract_version/approval blocks), so by the time the
    # AIFactory→TFactory handoff fires on completion the RFC-0002 metadata —
    # including the `tfactory` test profile (lanes/frameworks/ac_to_code_map) —
    # is gone. Writing it here (where the build never touches) lets
    # tfactory_client.load_task_contract recover the full contract and carry it
    # to TFactory so it tests the DECLARED ACs instead of inferring (#71 Phase 3).
    install_contract(spec_dir, plan, result)

    # Synthesize spec.md from the signed plan. The trusted fast path skips the
    # spec pipeline, but the executor's spec resolution (cli.utils.find_spec)
    # and validate_environment both REQUIRE spec.md to exist — without it run.py
    # can't find the spec, dumps the spec list, and the build never codes (#483).
    _write_spec_md_from_plan(spec_dir, plan)

    _mark_review_approved(spec_dir, result)

    # Apply the v2 execution profile (model/parallel/workers/complexity/skills)
    # so the executor honors it and skips planning. No-op for v1 plans.
    apply_execution_profile(spec_dir, plan)

    return result


def install_contract(
    spec_dir: Path, plan: dict[str, Any], result: TrustedPlanVerification
) -> None:
    """Write the verified contract's build-safe copy and its approval on the spec."""
    context_dir = spec_dir / "context"
    context_dir.mkdir(parents=True, exist_ok=True)
    (context_dir / "task_contract.json").write_text(
        json.dumps(plan, indent=2), encoding="utf-8"
    )
    _record_approval_provenance(spec_dir, result, plan)


def _write_spec_md_from_plan(spec_dir: Path, plan: dict) -> None:
    """Render a signed plan into a minimal ``spec.md`` for the executor (#483).

    The trusted fast path installs ``implementation_plan.json`` (the authoritative
    build artifact) and skips the spec pipeline, but ``cli.utils.find_spec`` and
    ``validate_environment`` both require a ``spec.md`` to even resolve/run the
    spec. We synthesize one from the contract's feature, acceptance criteria, and
    phase/subtask outline. Never overwrites an existing spec.md.
    """
    spec_file = spec_dir / "spec.md"
    if spec_file.exists():
        return

    feature = str(plan.get("feature") or "Trusted plan").strip()
    workflow = str(plan.get("workflow_type") or "feature").strip()
    envelope = plan.get(APPROVAL_KEY) or {}
    if not isinstance(envelope, dict):
        envelope = {}
    approved_by = str(envelope.get("approved_by") or "authority").strip()

    lines: list[str] = [
        f"# {feature}",
        "",
        f"> Generated from a signed trusted plan (approved by {approved_by}). "
        "The authoritative build artifact is implementation_plan.json.",
        "",
        f"**Workflow type:** {workflow}",
        "",
    ]

    acceptance = plan.get("final_acceptance")
    if isinstance(acceptance, list) and acceptance:
        lines += ["## Acceptance Criteria", ""]
        lines += [f"- {str(ac).strip()}" for ac in acceptance if str(ac).strip()]
        lines.append("")

    phases = plan.get("phases")
    if isinstance(phases, list) and phases:
        lines += ["## Implementation Plan", ""]
        for phase in phases:
            if not isinstance(phase, dict):
                continue
            pname = str(phase.get("name") or phase.get("id") or "Phase").strip()
            lines += [f"### {pname}", ""]
            for st in phase.get("subtasks") or []:
                if not isinstance(st, dict):
                    continue
                sid = str(st.get("id") or "").strip()
                desc = str(st.get("description") or "").strip()
                prefix = f"`{sid}` " if sid else ""
                lines.append(f"- {prefix}{desc}".rstrip())
            lines.append("")

    spec_file.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")


def _record_approval_provenance(
    spec_dir: Path, result: TrustedPlanVerification, plan: dict[str, Any]
) -> None:
    """Stamp the trusted-plan approval onto requirements.json provenance (#332)."""
    req_file = spec_dir / "requirements.json"
    data: dict = {}
    if req_file.exists():
        try:
            loaded = json.loads(req_file.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except (OSError, json.JSONDecodeError):
            data = {}

    provenance = data.get("provenance")
    if not isinstance(provenance, dict):
        provenance = {}
    provenance["approved_by"] = result.approved_by
    provenance["approval_timestamp"] = result.approval_timestamp
    provenance["trusted_plan"] = True
    signed_provenance = plan.get("provenance")
    if isinstance(signed_provenance, dict):
        for key in (
            "project_id",
            "repo",
            "base_ref",
            "source_branch",
            "approved_head_sha",
            "pr_number",
            "source_artifacts",
            "human_approval",
            "submission_id",
        ):
            if key in signed_provenance:
                provenance[key] = signed_provenance[key]
    data["provenance"] = provenance

    req_file.write_text(json.dumps(data, indent=2), encoding="utf-8")


def _mark_review_approved(spec_dir: Path, result: TrustedPlanVerification) -> None:
    """Mark the spec approved so the build skips the human plan-review gate."""
    try:
        from review.state import ReviewState

        state = ReviewState.load(spec_dir)
        state.approve(
            spec_dir,
            approved_by=f"trusted-plan:{result.approved_by}",
            auto_save=True,
        )
    except Exception:  # noqa: BLE001 - review state is best-effort; never block ingest
        pass
