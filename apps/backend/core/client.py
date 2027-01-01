"""
Claude SDK Client Configuration
===============================

Functions for creating and configuring the Claude Agent SDK client.

All AI interactions should use `create_client()` to ensure consistent OAuth authentication
and proper tool/MCP configuration. For simple message calls without full agent sessions,
use `create_simple_client()` from `core.simple_client`.

The client factory now uses AGENT_CONFIGS from agents/tools_pkg/models.py as the
single source of truth for phase-aware tool and MCP server configuration.
"""

import copy
import json
import logging
import os
import re
import threading
import time
import weakref
from functools import partial
from pathlib import Path
from typing import Any

from core.outbound_scrub import wrap_client_outbound_scrub
from factory_common.org_context import build_org_context

logger = logging.getLogger(__name__)

# =============================================================================
# SDK Message Parser Patch
# =============================================================================
# The Claude Agent SDK's message_parser raises MessageParseError for unknown
# message types (e.g., "rate_limit_event"). Since parse_message runs inside an
# async generator, the exception kills the entire agent session stream.
# Patch to log a warning and return a SystemMessage instead of crashing.
# This is needed until the SDK natively handles all CLI message types.


def _patch_sdk_message_parser() -> None:
    """Patch the SDK's parse_message to handle unknown message types gracefully.

    The Claude CLI may emit message types that the installed SDK version doesn't
    recognize (e.g., rate_limit_event, usage_event). Without this patch, any
    unrecognized type raises MessageParseError inside the SDK's async generator,
    which terminates the entire response stream and kills the agent session.

    The patch converts unknown types into SystemMessage objects with a
    'unknown_<type>' subtype, which all message consumers silently skip.
    """
    try:
        import claude_agent_sdk._internal.message_parser as _parser
        from claude_agent_sdk._errors import MessageParseError
        from claude_agent_sdk.types import SystemMessage

        _original_parse = _parser.parse_message

        def _patched_parse(data):
            try:
                parsed = _original_parse(data)
                if getattr(parsed, "error", None) == "rate_limit":
                    try:
                        from core.phase_event import (  # noqa: PLC0415 - parse hot path stays import-light
                            emit_rate_limit,
                        )

                        emit_rate_limit()
                    except Exception:  # noqa: BLE001 - must never break parsing
                        logger.debug("rate-limit marker emit failed", exc_info=True)
                return parsed
            except MessageParseError as e:
                msg = str(e)
                if "Unknown message type" in msg:
                    msg_type = (
                        data.get("type", "unknown")
                        if isinstance(data, dict)
                        else "unknown"
                    )
                    # Rate limit events deserve a visible warning; others just debug-level
                    if "rate_limit" in msg_type:
                        retry_after = (
                            data.get("retry_after")
                            or data.get("data", {}).get("retry_after")
                            if isinstance(data, dict)
                            else None
                        )
                        retry_info = (
                            f" (retry_after={retry_after}s)" if retry_after else ""
                        )
                        logger.warning(
                            f"Rate limit event received from CLI{retry_info} — "
                            f"the SDK will handle backoff automatically"
                        )
                    else:
                        logger.debug(
                            f"SDK received unhandled message type '{msg_type}', skipping"
                        )
                    return SystemMessage(
                        subtype=f"unknown_{msg_type}",
                        data=data if isinstance(data, dict) else {},
                    )
                raise

        _parser.parse_message = _patched_parse
    except Exception as e:
        logger.warning(f"Failed to patch SDK message parser: {e}")


_patch_sdk_message_parser()

# =============================================================================
# Project Index Cache
# =============================================================================
# Caches project index and capabilities to avoid reloading on every create_client() call.
# This significantly reduces the time to create new agent sessions.

_PROJECT_INDEX_CACHE: dict[str, tuple[dict[str, Any], dict[str, bool], float]] = {}
_CACHE_TTL_SECONDS = 300  # 5 minute TTL
_CACHE_LOCK = threading.Lock()  # Protects _PROJECT_INDEX_CACHE access


def _get_cached_project_data(
    project_dir: Path,
) -> tuple[dict[str, Any], dict[str, bool]]:
    """
    Get project index and capabilities with caching.

    Args:
        project_dir: Path to the project directory

    Returns:
        Tuple of (project_index, project_capabilities)
    """

    key = str(project_dir.resolve())
    now = time.time()
    debug = os.environ.get("DEBUG", "").lower() in ("true", "1")

    # Check cache with lock
    with _CACHE_LOCK:
        if key in _PROJECT_INDEX_CACHE:
            cached_index, cached_capabilities, cached_time = _PROJECT_INDEX_CACHE[key]
            cache_age = now - cached_time
            if cache_age < _CACHE_TTL_SECONDS:
                if debug:
                    print(
                        f"[ClientCache] Cache HIT for project index (age: {cache_age:.1f}s / TTL: {_CACHE_TTL_SECONDS}s)"
                    )
                logger.debug(f"Using cached project index for {project_dir}")
                # Return deep copies to prevent callers from corrupting the cache
                return copy.deepcopy(cached_index), copy.deepcopy(cached_capabilities)
            elif debug:
                print(
                    f"[ClientCache] Cache EXPIRED for project index (age: {cache_age:.1f}s > TTL: {_CACHE_TTL_SECONDS}s)"
                )

    # Cache miss or expired - load fresh data (outside lock to avoid blocking)
    load_start = time.time()
    logger.debug(f"Loading project index for {project_dir}")
    project_index = load_project_index(project_dir)
    project_capabilities = detect_project_capabilities(project_index)

    if debug:
        load_duration = (time.time() - load_start) * 1000
        print(
            f"[ClientCache] Cache MISS - loaded project index in {load_duration:.1f}ms"
        )

    # Store in cache with lock - use double-checked locking pattern
    # Re-check if another thread populated the cache while we were loading
    with _CACHE_LOCK:
        if key in _PROJECT_INDEX_CACHE:
            cached_index, cached_capabilities, cached_time = _PROJECT_INDEX_CACHE[key]
            cache_age = time.time() - cached_time
            if cache_age < _CACHE_TTL_SECONDS:
                # Another thread already cached valid data while we were loading
                if debug:
                    print(
                        "[ClientCache] Cache was populated by another thread, using cached data"
                    )
                # Return deep copies to prevent callers from corrupting the cache
                return copy.deepcopy(cached_index), copy.deepcopy(cached_capabilities)
        # Either no cache entry or it's expired - store our fresh data
        _PROJECT_INDEX_CACHE[key] = (project_index, project_capabilities, time.time())

    # Return the freshly loaded data (no need to copy since it's not from cache)
    return project_index, project_capabilities


def invalidate_project_cache(project_dir: Path | None = None) -> None:
    """
    Invalidate the project index cache.

    Args:
        project_dir: Specific project to invalidate, or None to clear all
    """
    with _CACHE_LOCK:
        if project_dir is None:
            _PROJECT_INDEX_CACHE.clear()
            logger.debug("Cleared all project index cache entries")
        else:
            key = str(project_dir.resolve())
            if key in _PROJECT_INDEX_CACHE:
                del _PROJECT_INDEX_CACHE[key]
                logger.debug(f"Invalidated project index cache for {project_dir}")


from agents.tools_pkg import (
    AI_FACTORY_TOOLS,
    CONTEXT7_TOOLS,
    GRAPHITI_MCP_TOOLS,
    PLAYWRIGHT_TOOLS,
    create_magestic_ai_mcp_server,
    get_allowed_tools,
    get_required_mcp_servers,
    is_tools_available,
)
from agents.tools_pkg.models import TOOL_ASK_HUMAN  # noqa: E402
from claude_agent_sdk import ClaudeAgentOptions, ClaudeSDKClient
from claude_agent_sdk.types import HookMatcher
from core import process_hardening  # noqa: E402
from core.agent_home import AgentHome  # noqa: E402
from core.auth import (
    get_agent_env_blanks,
    get_sdk_env_vars,
    is_denied_env_key,
    require_auth_token,
)
from memory.hooks import make_failure_hook, taint_hook  # noqa: E402
from prompts_pkg.project_context import (
    detect_infra_markers,
    detect_project_capabilities,
    load_project_index,
)
from security import bash_security_hook, web_fetch_security_hook
from security.hooks import git_dir_write_hook  # noqa: E402


def _validate_custom_mcp_server(server: dict) -> bool:
    """
    Validate a custom MCP server configuration for security.

    Ensures only expected fields with valid types are present.
    Rejects configurations that could lead to command injection.

    Args:
        server: Dict representing a custom MCP server configuration

    Returns:
        True if valid, False otherwise
    """
    if not isinstance(server, dict):
        return False

    # Required fields
    required_fields = {"id", "name", "type"}
    if not all(field in server for field in required_fields):
        logger.warning(
            f"Custom MCP server missing required fields: {required_fields - server.keys()}"
        )
        return False

    # Validate field types
    if not isinstance(server.get("id"), str) or not server["id"]:
        return False
    if not isinstance(server.get("name"), str) or not server["name"]:
        return False
    # FIX: Changed from ('command', 'url') to ('command', 'http') to match actual usage
    if server.get("type") not in ("command", "http"):
        logger.warning(f"Invalid MCP server type: {server.get('type')}")
        return False

    # Allowlist of safe executable commands for MCP servers
    # Only allow known package managers and interpreters - NO shell commands
    SAFE_COMMANDS = {
        "npx",
        "npm",
        "node",
        "python",
        "python3",
        "uv",
        "uvx",
    }

    # Blocklist of dangerous shell commands that should never be allowed
    DANGEROUS_COMMANDS = {
        "bash",
        "sh",
        "cmd",
        "powershell",
        "pwsh",  # PowerShell Core
        "/bin/bash",
        "/bin/sh",
        "/bin/zsh",
        "/usr/bin/bash",
        "/usr/bin/sh",
        "zsh",
        "fish",
    }

    # Dangerous interpreter flags that allow arbitrary code execution
    # Covers Python (-e, -c, -m, -p), Node.js (--eval, --print, loaders), and general
    DANGEROUS_FLAGS = {
        "--eval",
        "-e",
        "-c",
        "--exec",
        "-m",  # Python module execution
        "-p",  # Python eval+print
        "--print",  # Node.js print
        "--input-type=module",  # Node.js ES module mode
        "--experimental-loader",  # Node.js custom loaders
        "--require",  # Node.js require injection
        "-r",  # Node.js require shorthand
    }

    # Type-specific validation
    if server["type"] == "command":
        if not isinstance(server.get("command"), str) or not server["command"]:
            logger.warning("Command-type MCP server missing 'command' field")
            return False

        # SECURITY FIX: Validate command is in safe list and not in dangerous list
        command = server.get("command", "")

        # Reject paths - commands must be bare names only (no / or \)
        # This prevents path traversal like '/custom/malicious' or './evil'
        if "/" in command or "\\" in command:
            logger.warning(
                f"Rejected command with path in MCP server: {command}. "
                f"Commands must be bare names without path separators."
            )
            return False

        if command in DANGEROUS_COMMANDS:
            logger.warning(
                f"Rejected dangerous command in MCP server: {command}. "
                f"Shell commands are not allowed for security reasons."
            )
            return False

        if command not in SAFE_COMMANDS:
            logger.warning(
                f"Rejected unknown command in MCP server: {command}. "
                f"Only allowed commands: {', '.join(sorted(SAFE_COMMANDS))}"
            )
            return False

        # Validate args is a list of strings if present
        if "args" in server:
            if not isinstance(server["args"], list):
                return False
            if not all(isinstance(arg, str) for arg in server["args"]):
                return False
            # Check for dangerous interpreter flags that allow code execution
            for arg in server["args"]:
                if arg in DANGEROUS_FLAGS:
                    logger.warning(
                        f"Rejected dangerous flag '{arg}' in MCP server args. "
                        f"Interpreter code execution flags are not allowed."
                    )
                    return False
    elif server["type"] == "http":
        if not isinstance(server.get("url"), str) or not server["url"]:
            logger.warning("HTTP-type MCP server missing 'url' field")
            return False
        # Validate headers is a dict of strings if present
        if "headers" in server:
            if not isinstance(server["headers"], dict):
                return False
            if not all(
                isinstance(k, str) and isinstance(v, str)
                for k, v in server["headers"].items()
            ):
                return False

    # Optional description must be string if present
    if "description" in server and not isinstance(server.get("description"), str):
        return False

    if "env_keys" in server and (
        not isinstance(server["env_keys"], list)
        or not all(
            isinstance(name, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name)
            for name in server["env_keys"]
        )
    ):
        return False

    # Reject any unexpected fields that could be exploited
    allowed_fields = {
        "id",
        "name",
        "type",
        "command",
        "args",
        "url",
        "headers",
        "description",
        "env_keys",
    }
    unexpected_fields = set(server.keys()) - allowed_fields
    if unexpected_fields:
        logger.warning(f"Custom MCP server has unexpected fields: {unexpected_fields}")
        return False

    return True


def _externalize_secret_env(cfg: dict, sink: dict) -> dict:
    """Move a catalog MCP server's ``env`` into the claude process environment.

    SECURITY (#599): the claude-agent-sdk serialises the whole mcpServers dict —
    including each server's ``env`` VALUES — into a ``--mcp-config <json>`` argv,
    visible via ``ps aux``. Leaving the GitHub PAT (et al.) in the server config
    would leak it on the command line. So we pop the server's ``env`` into
    ``sink`` (the claude process env -> ``options.env``); the MCP server
    subprocess inherits those vars, and nothing secret reaches argv. Mutates and
    returns ``cfg``.
    """
    secret_env = cfg.pop("env", None)
    if isinstance(secret_env, dict) and secret_env:
        sink.update({k: str(v) for k, v in secret_env.items()})
    return cfg


def _custom_server_env(custom: dict[str, Any], sdk_env: dict[str, str]) -> None:
    """Pass named host values to the CLI env, never its MCP config argv."""
    for name in custom.get("env_keys", []):
        if is_denied_env_key(name):
            logger.warning("Custom MCP server env key denied: %s", name)
        elif name in os.environ:
            sdk_env[name] = os.environ[name]


_MCP_KEYS = {
    "CONTEXT7_ENABLED",
    "PLAYWRIGHT_MCP_ENABLED",
    "PUPPETEER_MCP_ENABLED",  # backward compat: mapped to PLAYWRIGHT_MCP_ENABLED
}


def _apply_mcp_setting(config: dict, key: str, value: str) -> None:
    # Include global MCP toggles
    if key in _MCP_KEYS or key.startswith("AGENT_MCP_"):
        config[key] = value
    # Include custom MCP servers (parse JSON with schema validation)
    elif key == "CUSTOM_MCP_SERVERS":
        try:
            parsed = json.loads(value)
            if not isinstance(parsed, list):
                logger.warning("CUSTOM_MCP_SERVERS must be a JSON array")
                config["CUSTOM_MCP_SERVERS"] = []
            else:
                # Validate each server and filter out invalid ones
                valid_servers = []
                for i, server in enumerate(parsed):
                    if _validate_custom_mcp_server(server):
                        valid_servers.append(server)
                    else:
                        logger.warning(
                            f"Skipping invalid custom MCP server at index {i}"
                        )
                config["CUSTOM_MCP_SERVERS"] = valid_servers
        except json.JSONDecodeError:
            logger.warning("Failed to parse CUSTOM_MCP_SERVERS JSON")
            config["CUSTOM_MCP_SERVERS"] = []


def load_project_mcp_config(project_dir: Path) -> dict:
    """
    Load project MCP configuration from ``AIFACTORY_PROJECT_MCP_CONFIG`` when
    set by the web-server; the ``.aifactory/.env`` file is read only by the CLI.

    Returns a dict of MCP-related env vars:
    - CONTEXT7_ENABLED (default: true)
    - PLAYWRIGHT_MCP_ENABLED (default: false) [also accepts legacy PUPPETEER_MCP_ENABLED]
    - AGENT_MCP_<agent>_ADD (per-agent MCP additions)
    - AGENT_MCP_<agent>_REMOVE (per-agent MCP removals)
    - CUSTOM_MCP_SERVERS (JSON array of custom server configs)

    Args:
        project_dir: Path to the project directory

    Returns:
        Dict of MCP configuration values (string values, except CUSTOM_MCP_SERVERS which is parsed JSON)
    """
    raw = os.environ.get("AIFACTORY_PROJECT_MCP_CONFIG")
    if raw is not None:
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            logger.warning("Failed to parse AIFACTORY_PROJECT_MCP_CONFIG JSON")
            return {}
        if not isinstance(data, dict):
            logger.warning("AIFACTORY_PROJECT_MCP_CONFIG must be a JSON object")
            return {}
        config: dict = {}
        for k, v in data.items():
            if isinstance(k, str) and isinstance(v, str):
                _apply_mcp_setting(config, k, v)
        return config

    env_path = project_dir / ".aifactory" / ".env"
    if not env_path.exists():
        return {}

    config = {}
    try:
        with open(env_path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if "=" in line:
                    key, value = line.split("=", 1)
                    key = key.strip()
                    value = value.strip().strip("\"'")
                    _apply_mcp_setting(config, key, value)
    except Exception as e:
        logger.debug(f"Failed to load project MCP config from {env_path}: {e}")

    return config


def is_graphiti_mcp_enabled() -> bool:
    """
    Check if Graphiti MCP server integration is enabled.

    Requires GRAPHITI_MCP_URL to be set (e.g., http://localhost:3101/mcp/)
    This is separate from GRAPHITI_ENABLED which controls the Python library integration.
    """
    return bool(os.environ.get("GRAPHITI_MCP_URL"))


def get_graphiti_mcp_url() -> str:
    """Get the Graphiti MCP server URL."""
    return os.environ.get("GRAPHITI_MCP_URL", "http://localhost:3101/mcp/")


def should_use_claude_md() -> bool:
    """Check if CLAUDE.md instructions should be included in system prompt."""
    return os.environ.get("USE_CLAUDE_MD", "").lower() == "true"


def load_claude_md(project_dir: Path) -> str | None:
    """
    Load CLAUDE.md content from project root if it exists.

    Args:
        project_dir: Root directory of the project

    Returns:
        Content of CLAUDE.md if found, None otherwise
    """
    claude_md_path = project_dir / "CLAUDE.md"
    if claude_md_path.exists():
        try:
            return claude_md_path.read_text(encoding="utf-8")
        except Exception:
            return None
    return None


def should_use_org_context() -> bool:
    """Check if the repository's org context pack replaces the CLAUDE.md injection."""
    return os.environ.get("AIFACTORY_ORG_CONTEXT", "").lower() == "true"


def _system_prompt(base_instructions: str, project_dir: Path, model: str | None) -> str:
    """Static repository content first, then *base_instructions*, as one string."""
    from core.cache import build_cached_system_str

    _claude_md_content: str | None = None
    _org_context: str | None = None
    if should_use_org_context():
        # #2331: the pack holds CLAUDE.md, so the separate injection stays off.
        _pack = build_org_context(project_dir)
        if _pack:
            _org_context = _pack.text
            _status = f"Org context: {len(_pack.sources)} source(s) in system prompt"
        else:
            _status = "Org context: no org files found"
    elif should_use_claude_md():
        _claude_md_content = load_claude_md(project_dir)
        if _claude_md_content:
            _status = "CLAUDE.md: included in system prompt"
        else:
            _status = "CLAUDE.md: not found in project root"
    else:
        _status = "CLAUDE.md: disabled by project settings"
    print(f"   - {_status}")
    print()

    # Collapse into a single string for ClaudeAgentOptions.system_prompt.
    # Static prefix (CLAUDE.md or the org context pack) comes first so the
    # server-side cache prefix hash covers the largest stable portion of the prompt.
    _prompt: str = build_cached_system_str(
        base_instructions=base_instructions,
        claude_md_content=_claude_md_content,
        project_context=_org_context,
        model=model,
        project_dir=str(project_dir.resolve()),
    )
    return _prompt


def _graphify_server_config(agent_type: str, graph_json: Path) -> dict[str, Any] | None:
    """MCP server dict for the opt-in graphify code-graph tool, or None.

    Returns None (tool stays off) unless ALL hold: agent is the coder, the
    ``AIFACTORY_GRAPHIFY_ENABLED`` flag is "true", and the graph file exists.
    Pure — no side effects — so the gate is unit-testable. Graph building is the
    caller's job.
    """
    if agent_type != "coder":
        return None
    if os.environ.get("AIFACTORY_GRAPHIFY_ENABLED") != "true":
        return None
    if not graph_json.exists():
        return None
    return {"command": "graphify-mcp", "args": [str(graph_json)]}


def create_client(
    project_dir: Path,
    spec_dir: Path,
    model: str,
    agent_type: str = "coder",
    max_thinking_tokens: int | None = None,
    output_format: dict | None = None,
    agents: dict | None = None,
    betas: list[str] | None = None,
    effort_level: str | None = None,
    fast_mode: bool = False,
    thinking_level: str | None = None,
    remote_control_session: str | None = None,
    # v1.2 / #207 — opt-in per-call enforcement plane.
    # When org_id is supplied AND AIFACTORY_CLAUDE_ENFORCEMENT_ENABLED=true,
    # returns _EnforcedClaudeSDKClient (allowlist + budget + audit).
    # When either condition is absent, returns bare ClaudeSDKClient (v1.1 compat).
    org_id: str | None = None,
    user_id: str | None = None,
    allowed_models: list[str] | None = None,
    question_budget_spec_dir: Path | None = None,
    prior_task_count: int | None = None,
    ask_human_enabled: bool = False,
) -> "ClaudeSDKClient":
    """
    Create a Claude Agent SDK client with multi-layered security.

    Uses AGENT_CONFIGS for phase-aware tool and MCP server configuration.
    Only starts MCP servers that the agent actually needs, reducing context
    window bloat and startup latency.

    Args:
        project_dir: Root directory for the project (working directory)
        spec_dir: Directory containing the spec (for settings file)
        model: Claude model to use
        agent_type: Agent type identifier from AGENT_CONFIGS
                   (e.g., 'coder', 'planner', 'qa_reviewer', 'spec_gatherer')
        max_thinking_tokens: Token budget for extended thinking (None = disabled)
                            - max: 65536 (maximum reasoning, Opus only)
                            - high: 16384 (deep thinking for QA review)
                            - medium: 4096 (moderate analysis)
                            - low: 1024 (light thinking)
                            - None: disabled (coding)
        output_format: Optional structured output format for validated JSON responses.
                      Use {"type": "json_schema", "schema": Model.model_json_schema()}
                      See: https://platform.claude.com/docs/en/agent-sdk/structured-outputs
        agents: Optional dict of subagent definitions for SDK parallel execution.
               Format: {"agent-name": {"description": "...", "prompt": "...",
                        "tools": [...], "model": "inherit"}}
               See: https://platform.claude.com/docs/en/agent-sdk/subagents
        betas: Optional list of SDK beta header strings (e.g., ["context-1m-2025-08-07"]
               for 1M context window). Use get_phase_model_betas() to compute from config.
        effort_level: Optional effort level for adaptive thinking models (e.g., "low",
                     "medium", "high"). When set, injected as CLAUDE_CODE_EFFORT_LEVEL
                     env var for the SDK subprocess. Only meaningful for models that
                     support adaptive thinking (e.g., Opus 4.6).
        fast_mode: Enable Fast Mode for faster Opus 4.6 output. When True, enables
                  the "user" setting source so the CLI reads fastMode from
                  ~/.claude/settings.json.
        thinking_level: Optional thinking level ("none", "low", "medium", "high").
                       When provided, drives the SDK-native `thinking` parameter
                       via phase_config.thinking_config_for(). On Opus 4.7 this
                       enables {"type": "adaptive"}; on other models it maps
                       to {"type": "enabled", "budget_tokens": N}.
                       Falls back to max_thinking_tokens path when None.

    Returns:
        Configured ClaudeSDKClient

    Raises:
        ValueError: If agent_type is not found in AGENT_CONFIGS

    Security layers (defense in depth):
    1. Sandbox - OS-level bash command isolation prevents filesystem escape
    2. Permissions - File operations restricted to project_dir only
    3. Security hooks - Bash commands validated against an allowlist
       (see security.py for ALLOWED_COMMANDS)
    4. Tool filtering - Each agent type only sees relevant tools (prevents misuse)
    """
    process_hardening.require_non_dumpable()
    oauth_token = require_auth_token()
    # Ensure SDK can access it via its expected env var
    os.environ["CLAUDE_CODE_OAUTH_TOKEN"] = oauth_token

    # Collect env vars to pass to SDK (ANTHROPIC_BASE_URL, etc.)
    sdk_env = get_sdk_env_vars()

    # #363 (H1, slice 1): the SDK merges the full host environment into the
    # agent subprocess. Neutralize host/infra secrets (AIFactory API_TOKEN,
    # JWT_SECRET, DATABASE_URL, cloud/Vault creds, provider keys) so a
    # prompt-injected command can't read them via `env`/`printenv`. options.env
    # wins over the inherited environment, so empty values override the secrets.
    sdk_env.update(get_agent_env_blanks())

    # Inject effort level for adaptive thinking models (e.g., Opus 4.6)
    if effort_level:
        sdk_env["CLAUDE_CODE_EFFORT_LEVEL"] = effort_level

    # Fast mode requires the CLI to read "fastMode" from user settings.
    # The SDK default (setting_sources=None) passes --setting-sources "" which
    # blocks ALL filesystem settings. We must explicitly enable "user" source
    # so the CLI reads ~/.claude/settings.json where fastMode: true lives.
    if fast_mode:
        try:
            from core.fast_mode import ensure_fast_mode_in_user_settings

            ensure_fast_mode_in_user_settings()
        except ImportError:
            logger.warning(
                "Fast mode requested but core.fast_mode module not available"
            )
        logger.info("[Fast Mode] ACTIVE — will enable user setting source for fastMode")
        print(
            "[Fast Mode] ACTIVE — enabling user settings source for CLI to read fastMode"
        )
    else:
        logger.info("[Fast Mode] inactive — not requested for this client")

    # #1732: copy settings after fast mode updates them.
    home = AgentHome("claude")
    sdk_env.update(home.env)

    # Check if custom aifactory tools are available
    aifactory_tools_enabled = is_tools_available()

    # Load project capabilities for dynamic MCP tool selection
    # This enables context-aware tool injection based on project type
    # Uses caching to avoid reloading on every create_client() call
    project_index, project_capabilities = _get_cached_project_data(project_dir)

    # Filesystem-only scan for infra markers (k8s/, terraform/, *.bicep, ...).
    # Cheap enough that we recompute every spawn rather than cache —
    # operators often add infra directories mid-task and expect immediate effect.
    infra_markers = detect_infra_markers(project_dir)

    # Load per-project MCP configuration from .aifactory/.env
    mcp_config = load_project_mcp_config(project_dir)

    # Get allowed tools using phase-aware configuration
    # This respects AGENT_CONFIGS and only includes tools the agent needs
    # Also respects per-project MCP configuration
    allowed_tools_list = get_allowed_tools(
        agent_type,
        project_capabilities,
        mcp_config,
    )

    # Get required MCP servers for this agent type
    # This is the key optimization - only start servers the agent needs
    # Now also respects per-project MCP configuration AND the catalog of
    # default infra servers (github/k8s/aws/azure) which auto-enable when
    # markers + credentials line up.
    required_servers = get_required_mcp_servers(
        agent_type,
        project_capabilities,
        mcp_config,
        infra_markers,
    )

    # Check if Graphiti MCP is enabled (already filtered by get_required_mcp_servers)
    graphiti_mcp_enabled = "graphiti" in required_servers

    # Determine browser tools for permissions (already in allowed_tools_list)
    browser_tools_permissions = []
    if "playwright" in required_servers:
        browser_tools_permissions = PLAYWRIGHT_TOOLS

    # Create comprehensive security settings
    # Note: Using both relative paths ("./**") and absolute paths to handle
    # cases where Claude uses absolute paths for file operations
    project_path_str = str(project_dir.resolve())
    spec_path_str = str(spec_dir.resolve())

    # Detect if we're running in a worktree and get the original project directory
    # Worktrees are located in either:
    # - .aifactory/worktrees/tasks/{spec-name}/ (new location)
    # - .worktrees/{spec-name}/ (legacy location)
    # When running in a worktree, we need to allow access to both the worktree
    # and the original project's .aifactory/ directory for spec files
    original_project_permissions = []
    resolved_project_path = project_dir.resolve()

    worktree_markers = [
        "/.aifactory/worktrees/tasks/",  # Spec/task worktrees
        "/.aifactory/github/pr/worktrees/",  # PR review worktrees
        "/.worktrees/",  # Legacy worktree location
    ]
    project_path_posix = str(resolved_project_path).replace("\\", "/")

    for marker in worktree_markers:
        if marker in project_path_posix:
            original_project_str = project_path_posix.rsplit(marker, 1)[0]
            original_project_dir = Path(original_project_str)

            # Original project directories are read-only in worktree sessions (#1985).
            permission_ops = ["Read", "Glob", "Grep"]
            dirs_to_permit = [
                original_project_dir / ".aifactory",
                original_project_dir / ".worktrees",  # Legacy support
            ]

            for dir_path in dirs_to_permit:
                if dir_path.exists():
                    path_str = str(dir_path.resolve())
                    original_project_permissions.extend(
                        [f"{op}({path_str}/**)" for op in permission_ops]
                    )
            break

    # OS-level bash sandbox (bubblewrap/bwrap). It requires a runtime that
    # permits unprivileged proc-mounts. On k3d/Kind — where the node is itself a
    # container — bwrap cannot mount /proc and EVERY agent bash command fails
    # ("bwrap: Can't mount proc on /newroot/proc: Operation not permitted"),
    # even with CAP_SYS_ADMIN / procMount=Unmasked. Gate it behind a flag so
    # such clusters disable it (isolation then rests on the K8s pod boundary +
    # the command allowlist) until a gVisor-capable runtime is available (#363).
    # Default on, to preserve behaviour where bwrap works (local dev, gVisor).
    bash_sandbox_enabled = os.environ.get(
        "AIFACTORY_BASH_SANDBOX", "true"
    ).strip().lower() not in ("0", "false", "no", "off")

    security_settings = {
        "sandbox": {"enabled": bash_sandbox_enabled, "autoAllowBashIfSandboxed": True},
        "enabledPlugins": {},  # Explicitly disable ALL plugins to prevent hook errors
        "permissions": {
            "defaultMode": "bypassPermissions",  # Bypass all permission prompts for headless operation
            "allow": [
                # Allow all file operations within the project directory
                # Include both relative (./**) and absolute paths for compatibility
                "Read(./**)",
                "Write(./**)",
                "Edit(./**)",
                "Glob(./**)",
                "Grep(./**)",
                # Also allow absolute paths (Claude sometimes uses full paths)
                f"Read({project_path_str}/**)",
                f"Write({project_path_str}/**)",
                f"Edit({project_path_str}/**)",
                f"Glob({project_path_str}/**)",
                f"Grep({project_path_str}/**)",
                # Allow spec directory explicitly (needed when spec is in worktree)
                f"Read({spec_path_str}/**)",
                f"Write({spec_path_str}/**)",
                f"Edit({spec_path_str}/**)",
                # Allow original project's .aifactory/ and .worktrees/ directories
                # when running in a worktree (fixes permission errors)
                *original_project_permissions,
                # Bash permission granted here, but actual commands are validated
                # by the bash_security_hook (see security.py for allowed commands)
                "Bash(*)",
                # Allow web tools for documentation and research.
                # "WebFetch(*)" is deliberately absent (#1269): the PreToolUse
                # hook can only vet the FIRST url, so a public URL that 302s to
                # 169.254.169.254 is decided by a fetcher we do not control and
                # cannot pin. mcp__aifactory__web_fetch replaces it and
                # validates every hop. Adding this line back re-opens that.
                "WebSearch(*)",
                # Allow MCP tools based on required servers
                # Format: tool_name(*) allows all arguments
                *(
                    [f"{tool}(*)" for tool in CONTEXT7_TOOLS]
                    if "context7" in required_servers
                    else []
                ),
                *(
                    [f"{tool}(*)" for tool in GRAPHITI_MCP_TOOLS]
                    if graphiti_mcp_enabled
                    else []
                ),
                *[f"{tool}(*)" for tool in browser_tools_permissions],
                # Magestic AI MCP tools for build management
                *(
                    [f"{tool}(*)" for tool in AI_FACTORY_TOOLS]
                    if "aifactory" in required_servers
                    else []
                ),
            ],
        },
    }

    # Write settings to a file in the project directory
    # Use headless settings to avoid hook errors in subprocess
    settings_file = Path.home() / ".claude" / "settings-headless.json"
    settings_file.parent.mkdir(parents=True, exist_ok=True)
    with open(settings_file, "w") as f:
        json.dump(security_settings, f, indent=2)

    print(f"Security settings: {settings_file}")
    if bash_sandbox_enabled:
        print("   - Sandbox enabled (OS-level bash isolation)")
    else:
        print(
            "   - Bash sandbox disabled via AIFACTORY_BASH_SANDBOX "
            "(runtime can't host bwrap; isolation via pod boundary + allowlist)"
        )
    print(f"   - Filesystem restricted to: {project_dir.resolve()}")
    if original_project_permissions:
        print("   - Worktree permissions: granted for original project directories")
    print("   - Bash commands restricted to allowlist")
    if max_thinking_tokens:
        thinking_info = f"{max_thinking_tokens:,} tokens"
        if effort_level:
            thinking_info += f" + effort={effort_level}"
        if fast_mode:
            thinking_info += " + fast mode"
        print(f"   - Extended thinking: {thinking_info}")
    else:
        print("   - Extended thinking: disabled")

    # Build list of MCP servers for display based on required_servers
    mcp_servers_list = []
    if "context7" in required_servers:
        mcp_servers_list.append("context7 (documentation)")
    if "playwright" in required_servers:
        mcp_servers_list.append("playwright (browser automation)")
    if graphiti_mcp_enabled:
        mcp_servers_list.append("graphiti-memory (knowledge graph)")
    if "aifactory" in required_servers and aifactory_tools_enabled:
        mcp_servers_list.append(f"aifactory ({agent_type} tools)")
    if mcp_servers_list:
        print(f"   - MCP servers: {', '.join(mcp_servers_list)}")
    else:
        print("   - MCP servers: none (minimal configuration)")

    # Show detected project capabilities for QA agents
    if agent_type in ("qa_reviewer", "qa_fixer") and any(project_capabilities.values()):
        caps = [
            k.replace("is_", "").replace("has_", "")
            for k, v in project_capabilities.items()
            if v
        ]
        print(f"   - Project capabilities: {', '.join(caps)}")
    print()

    # Configure MCP servers - ONLY start servers that are required
    # This is the key optimization to reduce context bloat and startup latency
    mcp_servers = {}

    if "context7" in required_servers:
        mcp_servers["context7"] = {
            "command": "npx",
            "args": ["-y", "@upstash/context7-mcp"],
        }

    if "playwright" in required_servers:
        # Playwright for web frontends (headless Chromium). No `@latest` tag: the
        # server is pre-baked into the runner image (#816), and a version tag
        # makes npx hit the registry to check for a newer release even when a
        # copy is installed — defeating the offline pre-bake. Bare name resolves
        # to the globally installed version.
        mcp_servers["playwright"] = {
            "command": "npx",
            "args": [
                "@playwright/mcp",
                "--headless",
                "--browser",
                "chromium",
                "--viewport-size",
                "1280x720",
            ],
        }

    # Graphiti MCP server for knowledge graph memory
    if graphiti_mcp_enabled:
        mcp_servers["graphiti-memory"] = {
            "type": "http",
            "url": get_graphiti_mcp_url(),
        }

    # Add custom aifactory MCP server if required and available
    if "aifactory" in required_servers and aifactory_tools_enabled:
        coder_model = model if ask_human_enabled and agent_type == "coder" else None
        magestic_ai_mcp_server = create_magestic_ai_mcp_server(
            spec_dir,
            project_dir,
            coder_model=coder_model,
            question_budget_spec_dir=question_budget_spec_dir,
            prior_task_count=prior_task_count,
        )
        if magestic_ai_mcp_server:
            mcp_servers["aifactory"] = magestic_ai_mcp_server
            if coder_model is not None:
                allowed_tools_list.append(TOOL_ASK_HUMAN)

    # ========== Catalog-driven servers (github, kubernetes, aws, azure, ...) =====
    # ``get_required_mcp_servers`` already filtered the catalog by agent +
    # markers + credentials. Here we just materialize the launcher config.
    # ImportError is tolerated so a broken framework module doesn't take down
    # the whole agent boot path; failures show up as missing tools, not a
    # subprocess crash.
    try:
        from agents.tools_pkg.mcp_catalog import (
            get_catalog_entry,
            unusable_credential_reason,
        )
        from core.mcp_credentials import get_credential_status

        for server_id in required_servers:
            if server_id in mcp_servers:
                continue  # already configured above
            entry = get_catalog_entry(server_id)
            if entry is None:
                continue
            creds = (
                get_credential_status(entry.credential_provider)
                if entry.credential_provider
                else None
            )
            if (why := unusable_credential_reason(entry, creds)) is not None:
                logger.warning("MCP server %s skipped: %s", entry.id, why)
                continue
            cfg = entry.build_server_config(creds, read_only=True)
            mcp_servers[entry.id] = _externalize_secret_env(cfg, sdk_env)
    except ImportError as exc:
        print(f"   - MCP catalog unavailable ({exc}); catalog servers skipped")

    # Add custom MCP servers from project config
    custom_servers = mcp_config.get("CUSTOM_MCP_SERVERS", [])
    for custom in custom_servers:
        server_id = custom.get("id")
        if not server_id:
            continue
        # Only include if agent has it in their effective server list
        if server_id not in required_servers:
            continue
        server_type = custom.get("type", "command")
        if server_type == "command":
            mcp_servers[server_id] = {
                "command": custom.get("command", "npx"),
                "args": custom.get("args", []),
            }
            _custom_server_env(custom, sdk_env)
        elif server_type == "http":
            server_config = {
                "type": "http",
                "url": custom.get("url", ""),
            }
            if custom.get("headers"):
                server_config["headers"] = custom["headers"]
            mcp_servers[server_id] = server_config

    # Graphify code-graph query server (opt-in, coder only). Lets the coder pull a
    # scoped subgraph via mcp__graphify__query_graph instead of blind file reads —
    # a build-quality A/B showed ~23% fewer input tokens with correctness preserved.
    # Self-contained + gated: only when AIFACTORY_GRAPHIFY_ENABLED=true, and the
    # graph is built here on demand (token-free Tree-sitter, best-effort). We append
    # the tool straight onto the allowlist rather than threading it through
    # AGENT_CONFIGS/permissions, since permission_mode is bypassPermissions anyway.
    # ponytail: one place, flag-gated, no-op unless the flag and graph both exist.
    if agent_type == "coder" and os.environ.get("AIFACTORY_GRAPHIFY_ENABLED") == "true":
        graph_json = project_dir / "graphify-out" / "graph.json"
        if not graph_json.exists():
            # Cache-first fetch-or-build (#804): an exact repo+commit hit from
            # MinIO skips the token-free build; a miss builds then uploads
            # best-effort. Cache errors are swallowed — never fail the task.
            from core.graphify_cache import ensure_graph  # noqa: PLC0415

            ensure_graph(project_dir, graph_json)
        graphify_cfg = _graphify_server_config(agent_type, graph_json)
        if graphify_cfg:
            mcp_servers["graphify"] = graphify_cfg
            if "mcp__graphify__query_graph" not in allowed_tools_list:
                allowed_tools_list.append("mcp__graphify__query_graph")

    # Build system prompt
    # Static content (CLAUDE.md) is placed before the dynamic base instructions so
    # the Anthropic API's automatic prompt caching can reuse the prefix hash across
    # sessions.  build_cached_system_str keeps the static portion byte-identical;
    # any change there would invalidate the cached prefix.
    # For direct Anthropic API callers (not SDK sessions) use
    # core.cache.build_cached_system_blocks instead — it attaches an explicit
    # cache_control marker so the 5-min (or 1-h) KV cache is guaranteed.
    _base_instructions = (
        f"You are an expert full-stack developer building production-quality software. "
        f"Your working directory is: {project_dir.resolve()}\n"
        f"Your filesystem access is RESTRICTED to this directory only. "
        f"Use relative paths (starting with ./) for all file operations. "
        f"Never use absolute paths or try to access files outside your working directory.\n\n"
        f"You follow existing code patterns, write clean maintainable code, and verify "
        f"your work through thorough testing. You communicate progress through Git commits "
        f"and build-progress.txt updates."
    )

    base_prompt = _system_prompt(_base_instructions, project_dir, model)

    # Act-loop hardening (#474/#475/#476). Bind this worktree to a per-run
    # guardrail controller + mutation ledger; the bridge hooks below are all
    # flag-gated and no-op unless their AIFACTORY_* flag is set, so the launch
    # path is unchanged by default. Lazy import to avoid any import cycle.
    from agents.act_loop_hooks import (
        guardrail_posttool_hook,
        guardrail_pretool_hook,
        mutation_posttool_hook,
        mutation_pretool_hook,
        precompact_summary_hook,
        register_session,
        test_evidence_posttool_hook,
    )

    register_session(project_dir, spec_dir)

    # Build options dict, conditionally including output_format
    options_kwargs: dict[str, Any] = {
        "model": model,
        "system_prompt": base_prompt,
        "allowed_tools": allowed_tools_list,
        "mcp_servers": mcp_servers,
        "hooks": {
            "PreToolUse": [
                HookMatcher(matcher="Bash", hooks=[bash_security_hook]),
                # #370: SSRF guard on the agent's web tools — block LLM-chosen
                # URLs to cloud metadata / loopback / private / non-http(s).
                HookMatcher(matcher="WebFetch", hooks=[web_fetch_security_hook]),
                HookMatcher(matcher="WebSearch", hooks=[web_fetch_security_hook]),
                # RFC-0021 Phase 4: external content opens the untrusted window.
                HookMatcher(matcher="WebFetch", hooks=[taint_hook]),
                HookMatcher(matcher="WebSearch", hooks=[taint_hook]),
                # #1719: refuse agent writes into git metadata
                HookMatcher(
                    matcher="Write|Edit|MultiEdit|NotebookEdit",
                    hooks=[partial(git_dir_write_hook, project_dir=str(project_dir))],
                ),
                # #474 anti-loop guardrail + #476 pre-mutation checkpoint — run on
                # every tool (matcher=None); each no-ops unless its flag is on.
                HookMatcher(hooks=[guardrail_pretool_hook, mutation_pretool_hook]),
            ],
            "PostToolUse": [
                # #474 record tool outcomes + #476 record mutations.
                HookMatcher(hooks=[guardrail_posttool_hook, mutation_posttool_hook]),
            ],
            "PostToolUseFailure": [
                # RFC-0021 Phase 3: count normalised tool errors per spec.
                HookMatcher(hooks=[make_failure_hook(spec_dir / "memory")]),
                HookMatcher(hooks=[test_evidence_posttool_hook]),
            ],
            "PreCompact": [
                # #475 refresh the structured active-task summary at the
                # (authoritative) compaction boundary for post-compact re-anchor.
                HookMatcher(hooks=[precompact_summary_hook]),
            ],
        },
        "max_turns": int(os.environ.get("AIFACTORY_MAX_TURNS", ""))
        if os.environ.get("AIFACTORY_MAX_TURNS", "").isdigit()
        else 1000,
        "cwd": str(project_dir.resolve()),
        "settings": str(settings_file.resolve()),
        "env": sdk_env,  # Pass ANTHROPIC_BASE_URL etc. to subprocess
        "permission_mode": "bypassPermissions",  # Bypass all permission prompts for headless execution
        "max_buffer_size": 10
        * 1024
        * 1024,  # 10MB buffer (default: 1MB) - fixes large tool results
        # Enable file checkpointing to track file read/write state across tool calls
        # This prevents "File has not been read yet" errors in recovery sessions
        "enable_file_checkpointing": True,
    }

    # Fast mode: enable user setting source so CLI reads fastMode from
    # ~/.claude/settings.json. Without this, the SDK's default --setting-sources ""
    # blocks all filesystem settings and the CLI never sees fastMode: true.
    if fast_mode:
        options_kwargs["setting_sources"] = ["user"]

    # Add structured output format if specified
    # See: https://platform.claude.com/docs/en/agent-sdk/structured-outputs
    if output_format:
        options_kwargs["output_format"] = output_format

    # Add subagent definitions if specified
    # See: https://platform.claude.com/docs/en/agent-sdk/subagents
    if agents:
        options_kwargs["agents"] = agents

    # Issue #7 — Choose between SDK-native `thinking` config and legacy
    # `max_thinking_tokens` path. The helper returns None when there's no
    # reason to use the new shape, in which case we preserve the legacy
    # behaviour exactly so the 11+ call sites that don't pass `thinking_level`
    # see no change.
    from phase_config import interleaved_thinking_betas_for, thinking_config_for

    _level = thinking_level or (
        "high"
        if (max_thinking_tokens or 0) >= 16384
        else "medium"
        if max_thinking_tokens
        else "none"
    )
    _thinking_param = thinking_config_for(
        model_id=model,
        thinking_level=_level,
        explicit_budget=max_thinking_tokens,
    )
    if _thinking_param is not None:
        options_kwargs["thinking"] = _thinking_param  # type: ignore[typeddict-item]
    else:
        options_kwargs["max_thinking_tokens"] = max_thinking_tokens

    # Add beta headers — merge caller-provided (e.g. context-1m) with the
    # interleaved-thinking beta when the (model, agent_type) pair qualifies.
    # TODO: drop the `type: ignore` once the SDK's SdkBeta Literal includes
    # interleaved-thinking-2025-05-14 (currently only context-1m-2025-08-07).
    _all_betas: list[str] = list(betas or []) + interleaved_thinking_betas_for(
        model_id=model,
        agent_type=agent_type,
    )
    if _all_betas:
        options_kwargs["betas"] = _all_betas  # type: ignore[arg-type]

    # Remote Control session naming (#149). The Claude Agent SDK forwards
    # ``extra_args`` to the underlying ``claude`` CLI, so passing
    # ``{"remote-control": "AIFactory: <spec-id>"}`` makes the spawned
    # claude register a Remote Control session under that name. The
    # session shows up in the user's claude.ai/code session list and the
    # mobile app, so they can drive the same conversation from anywhere.
    #
    # Caller is responsible for env scrubbing (CLAUDE_CODE_OAUTH_TOKEN,
    # ANTHROPIC_AUTH_TOKEN) so the subprocess falls back to the
    # full-scope ~/.claude/.credentials.json. See agent_service.py for
    # that scrubbing — it must happen at subprocess spawn time, not here.
    if remote_control_session:
        existing_extra = dict(options_kwargs.get("extra_args") or {})
        existing_extra["remote-control"] = remote_control_session
        options_kwargs["extra_args"] = existing_extra  # type: ignore[typeddict-item]

    # v1.2 / #207 — enforcement wrapper wiring.
    # Allowlist defaults to ['*'] (backward compat) when the caller does
    # not supply one.  The enforcement helper returns a noop context when
    # org_id is None or enforcement is disabled via env.
    from core.enforcement import build_enforcement_context, wrap_client_if_enforced

    _effective_allowed_models = allowed_models if allowed_models is not None else ["*"]
    enforcement = build_enforcement_context(
        org_id=org_id,
        user_id=user_id,
        model=model,
        allowed_models=_effective_allowed_models,
    )
    # enforce_allowlist() is synchronous; raises ModelNotAllowedError before
    # the SDK subprocess is ever constructed (fail-fast, no orphaned process).
    enforcement.enforce_allowlist()

    bare_client = ClaudeSDKClient(options=ClaudeAgentOptions(**options_kwargs))
    weakref.finalize(bare_client, home.close)

    # #1128 outbound PII scrub. The provider adapters get this from
    # BaseLLMProvider, but agents/coder.py and agents/planner.py call
    # create_client() directly whenever the model is Claude (the fleet
    # default), so the highest-volume coding path never touches
    # providers/ at all. Applied INNERMOST so the enforcement wrapper
    # still audits the raw prompt while the wire carries the scrubbed one.
    return wrap_client_if_enforced(wrap_client_outbound_scrub(bare_client), enforcement)
