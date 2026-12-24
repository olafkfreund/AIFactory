"""Whether a spec belongs to TFactory, so the AIFactory coder must not run on it.

One reader for ``start_task`` (which hands the spec over) and
``AgentService.start_task_execution`` (which every coder start passes) (#2474).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from fastapi import HTTPException

_BACKEND_DIR = str(Path(__file__).resolve().parents[3] / "backend")

BELONGS_TO_TFACTORY = (
    "This task belongs to TFactory (`handoff:tfactory` / `type:testing`), so the "
    "AIFactory coder does not run on it. Use Start to hand it over."
)
LABELS_UNREADABLE = (
    "requirements.json cannot be read, so it is unknown where this task should "
    "run. Fix the file and start again."
)


class SpecRoutingError(HTTPException):
    """The coder is refused for this spec (409)."""

    def __init__(self, detail: str) -> None:
        super().__init__(status_code=409, detail=detail)


def tfactory_route(spec_dir: Path) -> tuple[dict[str, Any], Any] | None:
    """``(requirements, classification)`` for a TFactory spec, else ``None``.

    A missing ``requirements.json`` means the coder. Raises ``OSError`` or
    ``ValueError`` when it cannot be read: its labels may say TFactory.
    """
    if _BACKEND_DIR not in sys.path:
        sys.path.insert(0, _BACKEND_DIR)
    from pfactory.routing import TFACTORY, routing_target  # noqa: PLC0415
    from pfactory.taxonomy import classify_requirements  # noqa: PLC0415

    req_file = spec_dir / "requirements.json"
    if not req_file.exists():
        return None
    requirements = json.loads(req_file.read_text())
    classification = classify_requirements(requirements)
    issue = requirements.get("issue") if isinstance(requirements, dict) else None
    if isinstance(issue, dict) and classification == classify_requirements({}):
        # Auto-Fix records the labels under ``issue`` (#2474).
        classification = classify_requirements({"metadata": issue})
    if routing_target(classification) != TFACTORY:
        return None
    return requirements, classification


def refuse_tfactory_spec(spec_dir: Path) -> None:
    """Raise ``SpecRoutingError`` unless the coder may run on this spec."""
    try:
        route = tfactory_route(spec_dir)
    except (OSError, ValueError):
        raise SpecRoutingError(LABELS_UNREADABLE) from None
    if route is not None:
        raise SpecRoutingError(BELONGS_TO_TFACTORY)


def coder_allowed(spec_dir: Path) -> bool:
    """``refuse_tfactory_spec`` for a caller whose "no" is a return value."""
    try:
        refuse_tfactory_spec(spec_dir)
    except SpecRoutingError:
        return False
    return True
