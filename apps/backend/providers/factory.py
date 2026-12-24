"""
Unified LLM Provider Factory
==============================

Phase-aware factory that routes to the correct provider (agentic vs text-only)
based on the execution phase.

Two entry-points:

1. ``get_provider(provider_name, phase, **kwargs)`` — new, phase-aware factory.
   Automatically selects the agentic or text-only variant of a provider
   based on whether the phase needs file operations (coding, planning, etc.)
   or just text output (QA review).

2. ``get_qa_llm_provider(provider_name, **kwargs)`` — legacy factory.
   Always routes to the text-only provider variant.  Preserved for backward
   compatibility with existing ``qa/loop.py`` callers.

Usage::

    from providers.factory import get_provider

    # Agentic: coding phase with Codex → CodexAgenticProvider
    provider = get_provider("codex", phase="coding",
                            model="gpt-5.3-codex", working_dir=project_dir)

    # Text-only: QA review phase with Antigravity → AntigravityCLIProvider
    # ("gemini" still works as a back-compat alias)
    provider = get_provider("antigravity", phase="qa",
                            model="gemini-2.5-pro", working_dir=project_dir)

    async with provider:
        await provider.query(prompt)
        async for msg in provider.receive_response():
            ...
"""

from __future__ import annotations

import importlib
import logging
import os
from typing import TYPE_CHECKING, Any

from core import process_hardening, runtime_gating
from providers._ollama_http import resolve_ollama_api_key, resolve_ollama_cloud_base_url

if TYPE_CHECKING:
    from providers import BaseLLMProvider

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Two-tier registry: agentic vs text-only providers
# ---------------------------------------------------------------------------

_AGENTIC_REGISTRY: dict[str, tuple[str, str]] = {
    "claude": ("providers.claude", "ClaudeProvider"),
    "codex": ("providers.codex_agentic", "CodexAgenticProvider"),
    "antigravity": ("providers.antigravity_agentic", "AntigravityAgenticProvider"),
    "ollama": ("providers.ollama_agentic", "OllamaAgenticProvider"),
    "copilot": ("providers.copilot_agentic", "CopilotAgenticProvider"),
    "opencode": ("providers.opencode_agentic", "OpenCodeAgenticProvider"),
    "openai-compatible": (
        "providers.openai_compatible_agentic",
        "OpenAICompatibleAgenticProvider",
    ),
    # github-models routes to the openai-compatible backend with GitHub defaults
    # injected in get_provider(). Registered here so the phase registry lookup
    # works before the canonical is swapped to "openai-compatible".
    "github-models": (
        "providers.openai_compatible_agentic",
        "OpenAICompatibleAgenticProvider",
    ),
    # ollama-cloud routes to the same Ollama provider with the hosted endpoint
    # injected in _apply_endpoint_defaults, exactly as github-models above.
    # Registered for the same reason it is: every canonical an alias names must
    # be a key here, which `test_all_aliases_map_to_known_canonical` asserts and
    # which is a good invariant -- an alias pointing at a canonical no registry
    # knows is a KeyError waiting for the first caller (#1213).
    "ollama-cloud": ("providers.ollama_agentic", "OllamaAgenticProvider"),
}

_TEXT_REGISTRY: dict[str, tuple[str, str]] = {
    "claude": ("providers.claude", "ClaudeProvider"),
    "codex": ("providers.codex", "CodexCLIProvider"),
    "antigravity": ("providers.antigravity", "AntigravityCLIProvider"),
    "ollama": ("providers.ollama", "OllamaProvider"),
    # Copilot has no text-only variant; the agentic CLI returns text fine.
    "copilot": ("providers.copilot_agentic", "CopilotAgenticProvider"),
    # OpenCode has no text-only variant; ``opencode run`` returns text fine.
    "opencode": ("providers.opencode", "OpenCodeProvider"),
    "openai-compatible": ("providers.openai_compatible", "OpenAICompatibleProvider"),
    # github-models text-only variant (QA review, complexity assessment)
    "github-models": ("providers.openai_compatible", "OpenAICompatibleProvider"),
    # ollama-cloud text-only variant; see the agentic registry above (#1213).
    "ollama-cloud": ("providers.ollama", "OllamaProvider"),
}

# Phases that need agentic capability (file ops, code execution)
# QA needs agentic capability to update implementation_plan.json with qa_signoff
_AGENTIC_PHASES = {"spec", "planning", "coding", "qa_fixer", "qa"}

# Human-readable aliases (normalised to canonical names)
_PROVIDER_ALIASES: dict[str, str] = {
    "claude": "claude",
    "claude-sdk": "claude",
    "anthropic": "claude",
    "codex": "codex",
    "codex-cli": "codex",
    "openai-codex": "codex",
    # Antigravity CLI (post-Gemini-CLI successor). Canonical name is
    # "antigravity"; the legacy "gemini" / "gemini-cli" / "google" aliases
    # remain so old configs and gemini-* model strings still resolve.
    "antigravity": "antigravity",
    "antigravity-cli": "antigravity",
    "gemini": "antigravity",
    "gemini-cli": "antigravity",
    "google": "antigravity",
    "ollama": "ollama",
    "local": "ollama",
    "local-ollama": "ollama",
    # Hosted Ollama. Its own canonical, not an alias of "ollama" (#1213): the
    # two differ ONLY in which endpoint/credential pair they resolve, and
    # collapsing them here is what made `ollama-cloud` a gating label rather
    # than a routing decision. get_provider() injects the endpoint and then
    # delegates to the same provider classes, exactly as github-models does.
    "ollama-cloud": "ollama-cloud",
    "ollama.com": "ollama-cloud",
    "cloud-ollama": "ollama-cloud",
    # GitHub Copilot CLI (routes to claude-sonnet-4.5 / gpt-5 under the hood)
    "copilot": "copilot",
    "github-copilot": "copilot",
    "gh-copilot": "copilot",
    # OpenCode CLI coding-agent runtime (model form: opencode:<provider/model>)
    "opencode": "opencode",
    "open-code": "opencode",
    # OpenAI-compatible endpoints (LM Studio, vLLM, OpenRouter, Together, Groq, ...)
    "openai": "openai-compatible",
    "openai-api": "openai-compatible",
    "openai-compatible": "openai-compatible",
    "studio": "openai-compatible",
    "oai": "openai-compatible",
    "lm-studio": "openai-compatible",
    "lmstudio": "openai-compatible",
    "vllm": "openai-compatible",
    "openrouter": "openai-compatible",
    "together": "openai-compatible",
    "together-ai": "openai-compatible",
    "groq": "openai-compatible",
    "localai": "openai-compatible",
    "anyscale": "openai-compatible",
    # GitHub Models API (models.github.ai) — OpenAI-compatible endpoint
    # with GITHUB_TOKEN auth.  Do NOT add "github" as an alias — it would
    # shadow the existing gh/GitHub API integration used throughout
    # runners/github/ and the gh CLI wrapper paths.
    "github-models": "github-models",
    "gh-models": "github-models",
}


def _resolve_canonical(provider_name: str) -> str:
    """Resolve a provider name or alias to its canonical name."""
    normalised = provider_name.strip().lower()
    canonical = _PROVIDER_ALIASES.get(normalised)
    if canonical is None:
        known = sorted(_PROVIDER_ALIASES.keys())
        raise ValueError(
            f"Unknown LLM provider: {provider_name!r}. Supported values: {known}"
        )
    return canonical


def _apply_endpoint_defaults(canonical: str, kwargs: dict[str, Any]) -> str:
    """Fill in endpoint/credential for a canonical that is only a DESTINATION.

    Some canonical names do not name a provider class at all -- they name where
    a class should point. ``github-models`` and ``ollama-cloud`` are both that
    shape: the transport is an existing provider, and the only thing that makes
    them distinct is the base URL and credential. So this resolves those, then
    returns the canonical of the class that actually gets built.

    One function rather than one block per entry point (#1213). ``get_provider``
    and ``get_qa_llm_provider`` each carried their own byte-identical copy of the
    github-models block, and adding a second such runtime beside them would have
    made four copies of a rule that must agree -- with the ollama-cloud half in
    only one of them, which is a routing decision that silently applies on the
    agentic path and not the text-only one.

    ``setdefault`` throughout, so an explicitly passed base_url/api_key wins.
    """
    if canonical == "github-models":
        kwargs.setdefault("base_url", "https://models.github.ai/inference")
        kwargs.setdefault(
            "api_key",
            os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN", ""),
        )
        raw_model = kwargs.get("model", "openai/gpt-4.1")
        if raw_model.startswith("github-models/"):
            kwargs["model"] = raw_model[len("github-models/") :]
        return "openai-compatible"

    if canonical == "ollama-cloud":
        kwargs.setdefault("base_url", resolve_ollama_cloud_base_url())
        kwargs.setdefault("api_key", resolve_ollama_api_key())
        # The Ollama providers strip a leading "ollama:" from the model, because
        # /api/chat answers HTTP 400 if the prefix reaches it. They cannot strip
        # "ollama-cloud:" -- that string does not start with "ollama:" -- so it
        # is stripped here, before the class ever sees it.
        raw_model = kwargs.get("model")
        if isinstance(raw_model, str) and raw_model.startswith("ollama-cloud:"):
            kwargs["model"] = raw_model[len("ollama-cloud:") :]
        return "ollama"

    return canonical


def _instantiate(module_path: str, class_name: str, **kwargs: Any) -> BaseLLMProvider:
    """Lazy-import a provider class and instantiate it."""
    # #2457: the checkout the org context pack is read from. It is the working
    # directory unless the caller names another one with ``context_dir``.
    context_dir = kwargs.pop("context_dir", None) or kwargs.get("working_dir")
    try:
        module = importlib.import_module(module_path)
    except ImportError as exc:
        raise ImportError(
            f"Failed to import provider module '{module_path}': {exc}"
        ) from exc

    provider_cls = getattr(module, class_name)
    provider = provider_cls(**kwargs)
    provider._org_context_dir = context_dir
    return provider


# ---------------------------------------------------------------------------
# Phase-aware factory (new)
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# RFC-0014 §6 runtime gating (operator allowlist + contract opt-in)
# ---------------------------------------------------------------------------

# Map an RFC-0014 `execution.runtime` to the canonical provider name the registry
# builds. The two "speed-up" runtimes (claude-subagents / dynamic-workflow) are
# orchestration *modes* over the Claude provider, so they map to "claude"; the
# gating layer (core.runtime_gating) is what makes them manual-enable only.
_RUNTIME_TO_PROVIDER: dict[str, str] = {
    "claude": "claude",
    "codex": "codex",
    "antigravity": "antigravity",
    "ollama": "ollama",
    # Its own canonical since #1213. This said "ollama", so by the time
    # get_provider built anything, "self-hosted" and "cloud" were
    # indistinguishable and both read the same single OLLAMA_BASE_URL --
    # `ollama-cloud` gated at admission and meant nothing at dispatch.
    "ollama-cloud": "ollama-cloud",
    "claude-subagents": "claude",
    "dynamic-workflow": "claude",
}


def runtime_to_provider(runtime: str) -> str:
    """Resolve an RFC-0014 runtime name to the canonical provider it builds.

    Unknown runtimes pass through unchanged so an already-canonical provider name
    (or a future runtime) still resolves via the normal alias path.
    """
    return _RUNTIME_TO_PROVIDER.get((runtime or "").strip().lower(), runtime)


def get_runtime_provider(
    execution: dict[str, Any] | None,
    phase: str,
    *,
    env: dict[str, str] | None = None,
    **kwargs: Any,
) -> BaseLLMProvider:
    """Build a provider for the contract's gated ``execution.runtime`` (RFC-0014 §6).

    Resolves and *gates* the runtime via ``core.runtime_gating``: ``claude`` is
    always available; every other runtime requires BOTH the operator allowlist
    (``AIFACTORY_RUNTIMES``) AND the contract opt-in. A contract that names an
    un-enabled runtime raises ``RuntimeNotEnabledError`` (never a silent fallback
    to claude — a cost/behaviour change is always explicit).

    Back-compat: callers that still pass a provider name directly keep using
    ``get_provider``; this is the new contract-driven entry point.
    """
    runtime = runtime_gating.resolve_runtime(execution, env)
    provider_name = runtime_to_provider(runtime)
    logger.info(
        "get_runtime_provider: runtime=%r -> provider=%r phase=%r",
        runtime,
        provider_name,
        phase,
    )
    return get_provider(provider_name, phase=phase, **kwargs)


def get_provider(provider_name: str, phase: str, **kwargs: Any) -> BaseLLMProvider:
    """Get a provider appropriate for the given phase.

    Routes to agentic or text-only provider based on phase requirements.

    Agentic phases (spec, planning, coding, qa_fixer) use providers that
    support file operations and code execution.  Text-only phases (qa) use
    lightweight providers that just return text analysis.

    Args:
        provider_name: Case-insensitive provider identifier (e.g. "codex",
            "gemini", "claude", "ollama").
        phase: Execution phase ("spec", "planning", "coding", "qa",
            "qa_fixer").
        **kwargs: Forwarded to the provider constructor.

    Returns:
        A ``BaseLLMProvider`` instance (not yet entered).

    Raises:
        ValueError: If provider_name is unrecognised, or if the provider
            doesn't support the requested phase (e.g. Ollama for coding).
    """
    # #1680: a non-Claude runner never reaches create_client, so harden here
    # too, before the provider spawns its agent.
    process_hardening.require_non_dumpable()
    canonical = _resolve_canonical(provider_name)

    # A canonical that names a DESTINATION rather than a class (github-models,
    # ollama-cloud) is resolved to its transport here, with the endpoint and
    # credential injected. Shared with get_qa_llm_provider so the two paths
    # cannot route the same name differently (#1213).
    canonical = _apply_endpoint_defaults(canonical, kwargs)

    # #1607: the RFC-0014 operator allowlist is enforced HERE, at the one point
    # both entry points converge on with the canonical in hand. It used to be
    # enforced nowhere: ``get_runtime_provider`` consulted it and had no
    # production caller, while the live path (``infer_provider_from_model`` ->
    # here, from eight call sites) never did. ``claude`` never reaches this
    # function — every caller short-circuits to ``create_client`` — so the two
    # claude-mapped MANUAL_ENABLE_ONLY runtimes are not gated at this seam.
    runtime_gating.require_enabled(canonical)

    if phase in _AGENTIC_PHASES:
        registry = _AGENTIC_REGISTRY
        if canonical not in registry:
            raise ValueError(
                f"Provider '{provider_name}' does not support agentic mode "
                f"needed for '{phase}' phase. Supported agentic providers: "
                f"{sorted(_AGENTIC_REGISTRY.keys())}"
            )
    else:
        registry = _TEXT_REGISTRY

    module_path, class_name = registry[canonical]

    logger.debug(
        "get_provider: phase=%r canonical=%r class=%s kwargs_keys=%s",
        phase,
        canonical,
        class_name,
        list(kwargs.keys()),
    )

    return _instantiate(module_path, class_name, **kwargs)


# ---------------------------------------------------------------------------
# Legacy factory (backward compatibility)
# ---------------------------------------------------------------------------


def get_qa_llm_provider(provider_name: str, **kwargs: Any) -> BaseLLMProvider:
    """Instantiate a text-only ``BaseLLMProvider`` by name.

    Legacy factory preserved for backward compatibility with ``qa/loop.py``.
    Always routes to the text-only provider variant.

    Raises ValueError with "Unknown QA LLM provider" message for backward
    compatibility with existing tests and callers.

    Args:
        provider_name: Case-insensitive provider identifier.
        **kwargs: Forwarded to the provider constructor.

    Returns:
        A ``BaseLLMProvider`` instance (not yet entered).
    """
    normalised = provider_name.strip().lower()
    canonical = _PROVIDER_ALIASES.get(normalised)
    if canonical is None:
        known = sorted(_PROVIDER_ALIASES.keys())
        raise ValueError(
            f"Unknown QA LLM provider: {provider_name!r}. Supported values: {known}"
        )

    canonical = _apply_endpoint_defaults(canonical, kwargs)

    # #1607: the RFC-0014 operator allowlist is enforced HERE, at the one point
    # both entry points converge on with the canonical in hand. It used to be
    # enforced nowhere: ``get_runtime_provider`` consulted it and had no
    # production caller, while the live path (``infer_provider_from_model`` ->
    # here, from eight call sites) never did. ``claude`` never reaches this
    # function — every caller short-circuits to ``create_client`` — so the two
    # claude-mapped MANUAL_ENABLE_ONLY runtimes are not gated at this seam.
    runtime_gating.require_enabled(canonical)

    module_path, class_name = _TEXT_REGISTRY[canonical]

    logger.debug(
        "get_qa_llm_provider: canonical=%r class=%s kwargs_keys=%s",
        canonical,
        class_name,
        list(kwargs.keys()),
    )

    return _instantiate(module_path, class_name, **kwargs)


# ---------------------------------------------------------------------------
# Convenience helpers
# ---------------------------------------------------------------------------


def list_providers() -> list[str]:
    """Return sorted list of all canonical provider names."""
    return sorted(set(_TEXT_REGISTRY.keys()) | set(_AGENTIC_REGISTRY.keys()))


def list_provider_aliases() -> dict[str, str]:
    """Return a copy of the alias-to-canonical mapping."""
    return dict(_PROVIDER_ALIASES)


# ---------------------------------------------------------------------------
# Tool-use fallback for text-only providers
# ---------------------------------------------------------------------------

# Preferred order for tool-capable fallback providers
_TOOL_FALLBACK_ORDER: list[str] = ["claude", "codex", "antigravity"]


def get_tool_fallback_provider(
    phase: str,
    exclude: str | None = None,
    **kwargs: Any,
) -> BaseLLMProvider | None:
    """Get a tool-capable fallback provider for phases that need tool use.

    When a text-only provider (e.g. Ollama) is used for a phase that requires
    tool operations (updating files, running commands), this function returns
    a fallback provider that CAN do tool use.

    Checks availability in order: Claude → Codex → Antigravity.  Returns the
    first one whose CLI is installed, skipping the ``exclude`` provider.

    Args:
        phase: Execution phase (determines agentic vs text-only routing).
        exclude: Provider name to skip (e.g. the one that already failed).
        **kwargs: Forwarded to the provider constructor (model, working_dir,
            etc.).  For Claude, ``model`` defaults to ``"sonnet"``.

    Returns:
        A ``BaseLLMProvider`` instance, or ``None`` if no fallback is available.
    """
    import shutil

    # CLI executable names for each provider
    _CLI_NAMES: dict[str, str] = {
        "claude": "claude",
        "codex": "codex",
        "antigravity": "antigravity",
    }

    for provider_name in _TOOL_FALLBACK_ORDER:
        if provider_name == exclude:
            continue

        cli_name = _CLI_NAMES.get(provider_name, provider_name)
        if shutil.which(cli_name) is None:
            logger.debug(
                "get_tool_fallback_provider: %s CLI not found, skipping",
                provider_name,
            )
            continue

        try:
            fallback_kwargs = dict(kwargs)
            # Set sensible defaults per provider
            if provider_name == "claude" and "model" not in fallback_kwargs:
                fallback_kwargs["model"] = "sonnet"

            provider = get_provider(provider_name, phase=phase, **fallback_kwargs)
            logger.info(
                "get_tool_fallback_provider: using %s as tool fallback for %s phase",
                provider_name,
                phase,
            )
            return provider
        except (ValueError, ImportError) as exc:
            logger.debug(
                "get_tool_fallback_provider: %s failed: %s", provider_name, exc
            )
            continue

    logger.warning("get_tool_fallback_provider: no fallback available")
    return None


__all__ = [
    "get_provider",
    "get_qa_llm_provider",
    "get_runtime_provider",
    "get_tool_fallback_provider",
    "list_provider_aliases",
    "list_providers",
    "runtime_to_provider",
]
