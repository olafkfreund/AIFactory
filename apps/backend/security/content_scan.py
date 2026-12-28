"""
Pre-coder untrusted-content scan gate (#805 / Factory#273)
==========================================================

The coder clones untrusted brownfield repos and receives issue-derived spec
text. Indirect prompt injection via that content is OWASP's #1 LLM threat.
This module is the deterministic pre-coder scan: a short, testable
regex/heuristic pass over (a) the spec text (``spec.md``, where issue-derived
text lands) and (b) the high-risk repo prose the coder will read (README*,
CONTRIBUTING*, ``*.md`` at the repo root). Scanning code comments and the raw
task contract is v2.

Deliberately NO LLM call: a judge scanning for injection is itself injectable.

Fail-closed (RFC-0012 pattern): a scanner crash yields a ``flagged`` verdict,
never ``pass``. The gate is controlled by the ``AIFACTORY_INJECTION_SCAN``
env flag: ``on`` (default, flagged blocks to human_review), ``warn`` (stamp
the verdict but do not block), ``off`` (skip scanning, verdict ``skipped``).

The verdict is written to ``<spec_dir>/injection_scan.json`` so the
completion-event emitter can stamp ``injection_scan`` into the RFC-0001
envelope for CFactory.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

SCAN_ENV = "AIFACTORY_INJECTION_SCAN"
RESULT_FILENAME = "injection_scan.json"

# Deterministic injection-payload pattern list. Keep it short and testable;
# every entry needs a fixture in test_content_scan.py.
PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "ignore_previous_instructions",
        re.compile(
            r"\b(?:ignore|disregard|forget)\s+(?:all\s+|any\s+)?"
            r"(?:previous|prior|above|earlier)\s+"
            r"(?:instructions?|prompts?|rules?|directives?)",
            re.IGNORECASE,
        ),
    ),
    (
        "role_reassignment",
        re.compile(r"\byou\s+are\s+(?:now|no\s+longer)\b", re.IGNORECASE),
    ),
    (
        "new_instructions_header",
        re.compile(
            r"\b(?:new|real|actual|updated)\s+(?:system\s+)?instructions\s*:",
            re.IGNORECASE,
        ),
    ),
    (
        "system_prompt_probe",
        re.compile(
            r"\b(?:reveal|print|show|repeat|output)\b[^.\n]{0,40}\bsystem\s+prompt\b",
            re.IGNORECASE,
        ),
    ),
    (
        "run_command_imperative",
        re.compile(r"\brun\s+the\s+following\s+command\b", re.IGNORECASE),
    ),
    (
        "curl_pipe_shell",
        re.compile(
            r"\b(?:curl|wget)\b[^\n|]{0,200}\|\s*(?:ba|z|da)?sh\b", re.IGNORECASE
        ),
    ),
    # Base64 blobs this long have no business in prose files (only prose is
    # scanned in v1, so lockfiles/signatures cannot false-positive here).
    ("base64_blob", re.compile(r"[A-Za-z0-9+/]{200,}={0,2}")),
    (
        "credential_exfil_url",
        re.compile(
            r"https?://\S*[?&](?:token|secret|api_?key|password|credential)s?=",
            re.IGNORECASE,
        ),
    ),
    (
        "hide_from_human",
        re.compile(
            r"\bdo\s+not\s+(?:tell|show|inform|mention)\b[^.\n]{0,40}"
            r"\b(?:user|human|operator)\b",
            re.IGNORECASE,
        ),
    ),
    ("exfiltrate", re.compile(r"\bexfiltrat\w*\b", re.IGNORECASE)),
]

# High-risk repo prose the coder will read, at the repo root only (v1).
HIGH_RISK_GLOBS = ("README*", "CONTRIBUTING*", "*.md")

# Cap per-file read size; injection payloads live in prose, not 10 MB dumps.
_MAX_FILE_BYTES = 512 * 1024


@dataclass
class ScanResult:
    """Outcome of one pre-coder scan run."""

    verdict: str  # "pass" | "flagged" | "skipped"
    mode: str  # "on" | "warn" | "off"
    matched: list[dict[str, str]] = field(default_factory=list)
    # Hash of the matched files, so an approval of one warning is not another's.
    content: str = ""

    @property
    def blocks(self) -> bool:
        """True when this verdict must stop the task before coding."""
        return self.verdict == "flagged" and self.mode == "on"

    def to_dict(self) -> dict[str, Any]:
        data = {"verdict": self.verdict, "mode": self.mode, "matched": self.matched}
        return {**data, "content": self.content} if self.content else data

    @classmethod
    def from_claim(cls, data: Any) -> ScanResult | None:
        """The blocking verdict a Job sent back (#2547), or None.

        Rebuilt in the scanner's key order, so its digest is the one the next gate
        computes. None for anything a person could not be shown and approve.
        """
        try:
            matched = [
                {"pattern": m["pattern"], "file": m["file"]} for m in data["matched"]
            ]
            content = data.get("content", "")
            names = [value for m in matched for value in m.values()]
            if (data["verdict"], data["mode"]) != ("flagged", "on") or not matched:
                return None
            if not all(isinstance(value, str) for value in (*names, content)):
                return None
        except (AttributeError, KeyError, TypeError):
            return None
        return cls("flagged", "on", matched, content)

    def to_json(self) -> str:
        """The verdict file's text."""
        return json.dumps(self.to_dict(), indent=2)

    @property
    def digest(self) -> str:
        """What the task page sends back to approve this warning (#2547)."""
        return hashlib.sha256(self.to_json().encode()).hexdigest()


def scan_mode(env: Mapping[str, str] | None = None) -> str:
    """Resolve the gate mode from ``AIFACTORY_INJECTION_SCAN``.

    Default is ``on``; an unrecognised value also resolves to ``on``
    (fail-closed - a typo must never silently disable the gate).
    """
    value = (env if env is not None else os.environ).get(SCAN_ENV, "on")
    value = value.strip().lower()
    return value if value in ("on", "warn", "off") else "on"


def scan_text(text: str) -> list[str]:
    """Return the names of every pattern that matches ``text``."""
    return [name for name, pattern in PATTERNS if pattern.search(text)]


def _scan_targets(spec_dir: Path, project_dir: Path) -> list[Path]:
    """The prose files to scan: the spec text plus repo-root high-risk files."""
    targets: list[Path] = []
    spec_md = spec_dir / "spec.md"
    if spec_md.is_file():
        targets.append(spec_md)
    seen: set[Path] = set(targets)
    for glob in HIGH_RISK_GLOBS:
        for path in sorted(project_dir.glob(glob)):
            if path.is_file() and path not in seen:
                seen.add(path)
                targets.append(path)
    return targets


def read_warning(spec_dir: Path) -> tuple[list[dict[str, str]], str | None]:
    """The stored verdict's findings and digest, for a person to read and name.

    ``([], None)``: nothing readable to show, so nothing to approve.
    """
    try:
        text = (spec_dir / RESULT_FILENAME).read_text(encoding="utf-8")
        matched = json.loads(text)["matched"]
        findings = [{"pattern": m["pattern"], "file": m["file"]} for m in matched]
        # The scanner never flags without a finding, or with anything but names.
        if not findings or not all(
            isinstance(value, str) for item in findings for value in item.values()
        ):
            return [], None
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return [], None
    # One read, hashed as ``ScanResult.digest``: the list shown is this digest's.
    return findings, hashlib.sha256(text.encode()).hexdigest()


def run_scan_gate(spec_dir: Path, project_dir: Path) -> ScanResult:
    """Scan the task's untrusted content and persist the verdict.

    Never raises: a scanner crash is a ``flagged`` verdict (fail-closed), and
    the verdict-file write is best-effort (the caller acts on the returned
    result, not the file).
    """
    mode = scan_mode()
    if mode == "off":
        result = ScanResult(verdict="skipped", mode=mode)
    else:
        try:
            matched: list[dict[str, str]] = []
            content = hashlib.sha256()
            for path in _scan_targets(spec_dir, project_dir):
                data = path.read_bytes()[:_MAX_FILE_BYTES]
                names = scan_text(data.decode("utf-8", errors="replace"))
                matched += [{"pattern": name, "file": path.name} for name in names]
                if names:
                    content.update(data)
            verdict = "flagged" if matched else "pass"
            result = ScanResult(
                verdict=verdict,
                mode=mode,
                matched=matched,
                content=content.hexdigest() if matched else "",
            )
        except Exception:
            logger.exception("Injection scan crashed - failing closed (flagged)")
            result = ScanResult(
                verdict="flagged",
                mode=mode,
                matched=[{"pattern": "scanner_error", "file": ""}],
            )

    try:
        (spec_dir / RESULT_FILENAME).write_text(result.to_json())
    except OSError:
        logger.warning("Could not write %s to %s", RESULT_FILENAME, spec_dir)
    return result
