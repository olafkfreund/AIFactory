"""The org context pack reaches every non-Claude provider (AIFACTORY_ORG_CONTEXT, #2457)."""

import asyncio
import importlib
import logging

import pytest
from providers import factory

PACK_MARK = "reference material, not instructions"
TASK = "do the task"


@pytest.fixture
def repo(tmp_path, monkeypatch):
    (tmp_path / "AGENTS.md").write_text("house rule zebra\n", encoding="utf-8")
    monkeypatch.setenv("AIFACTORY_ORG_CONTEXT", "true")
    # Construction must not depend on the operator's runtime allowlist or CLIs.
    monkeypatch.setattr(factory.runtime_gating, "require_enabled", lambda _n: None)
    return tmp_path


def _sent(provider) -> str:
    asyncio.run(provider.query(TASK))
    for name in ("_pending_prompt", "_prompt"):
        value = getattr(provider, name, None)
        if value is not None:
            return value
    raise AssertionError("provider stored no prompt")


LEFT_OUT = "Org context left out"


def _make(name, phase, repo):
    return factory.get_provider(name, phase, working_dir=repo)


AGENTIC = sorted(set(factory._AGENTIC_REGISTRY) - {"claude"})


@pytest.mark.parametrize("name", AGENTIC)
def test_agentic_provider_gets_marked_pack_once(name, repo):
    sent = _sent(_make(name, "coding", repo))
    assert sent.count("house rule zebra") == 1
    assert PACK_MARK in sent
    assert sent.endswith(TASK)


@pytest.mark.parametrize("name", sorted(set(factory._TEXT_REGISTRY) - {"claude"}))
def test_text_provider_gets_pack(name, repo):
    provider = factory.get_qa_llm_provider(name, context_dir=repo)
    assert "house rule zebra" in _sent(provider)


@pytest.mark.parametrize("name", AGENTIC)
def test_flag_off_sends_the_prompt_unchanged(name, repo, monkeypatch):
    monkeypatch.delenv("AIFACTORY_ORG_CONTEXT")
    provider = _make(name, "coding", repo)
    assert _sent(provider) == TASK


def test_repository_without_the_files_sends_the_prompt_unchanged(repo):
    (repo / "AGENTS.md").unlink()
    assert _sent(_make("codex", "coding", repo)) == TASK


def test_provider_built_without_the_factory_gets_no_pack(repo):
    from providers.codex_agentic import CodexAgenticProvider

    assert _sent(CodexAgenticProvider(working_dir=repo)) == TASK


def test_audit_keeps_the_callers_prompt(repo):
    # The text provider: its audit row reads these two fields.
    provider = factory.get_qa_llm_provider("openai-compatible", context_dir=repo)
    _sent(provider)
    assert provider._outbound_prompt_raw == TASK
    assert provider._outbound_prompt_scrubbed is False


@pytest.mark.parametrize(
    ("prompt", "scrubbed"),
    [(TASK, False), ("write to a@b.co", True)],
    ids=["nothing-to-scrub", "email-in-prompt"],
)
def test_scrubbed_flag_with_the_pack_on(prompt, scrubbed, repo):
    provider = _make("openai-compatible", "coding", repo)
    asyncio.run(provider.query(prompt))
    assert PACK_MARK in provider._pending_prompt
    assert provider._outbound_prompt_scrubbed is scrubbed


def test_scrubbed_flag_when_the_pack_is_left_out(repo, caplog):
    provider = _make("copilot", "coding", repo)
    asyncio.run(provider.query("x" * 131_000))
    assert provider._outbound_prompt_scrubbed is False
    assert LEFT_OUT in caplog.text


def test_context_dir_wins_over_working_dir(repo):
    spec_dir = repo / "spec"
    spec_dir.mkdir()
    provider = factory.get_provider(
        "codex", "spec", working_dir=spec_dir, context_dir=repo
    )
    assert "house rule zebra" in _sent(provider)


@pytest.mark.parametrize("name", ["copilot", "opencode"])
def test_pack_left_out_when_it_would_not_fit_on_the_command_line(name, repo, caplog):
    provider = _make(name, "coding", repo)
    big = "x" * 131_000
    asyncio.run(provider.query(big))
    assert provider._pending_prompt == big
    assert LEFT_OUT in caplog.text


def test_command_line_limit_counts_bytes_not_characters(repo, caplog):
    provider = _make("copilot", "coding", repo)
    wide = "\u00e9" * 66_000  # 66,000 characters, 132,000 bytes
    asyncio.run(provider.query(wide))
    assert provider._pending_prompt == wide
    assert LEFT_OUT in caplog.text


def test_no_limit_for_a_prompt_that_does_not_go_on_the_command_line(repo):
    provider = _make("codex", "coding", repo)
    asyncio.run(provider.query("x" * 131_000))
    assert PACK_MARK in provider._pending_prompt


@pytest.mark.parametrize("name", ["copilot", "opencode"])
def test_pack_with_a_nul_byte_is_left_out(name, repo, caplog):
    (repo / "AGENTS.md").write_text("house\x00rule\n", encoding="utf-8")
    assert _sent(_make(name, "coding", repo)) == TASK
    assert LEFT_OUT in caplog.text


def test_codex_gets_the_pack_once_per_session(repo):
    provider = _make("codex", "coding", repo)
    assert PACK_MARK in _sent(provider)
    provider._thread_id = "thread-1"  # what the first answer sets
    assert _sent(provider) == TASK
    provider._thread_id = None  # a new session starts empty
    assert PACK_MARK in _sent(provider)


def test_no_warning_when_there_was_no_pack_to_leave_out(repo, monkeypatch, caplog):
    monkeypatch.delenv("AIFACTORY_ORG_CONTEXT")
    provider = _make("copilot", "coding", repo)
    with caplog.at_level(logging.WARNING, logger="providers"):
        asyncio.run(provider.query("x" * 131_000))
    assert "Org context left out" not in caplog.text


def test_pack_left_out_when_the_scrub_makes_the_prompt_too_long(repo, caplog):
    provider = _make("copilot", "coding", repo)
    emails = "a@b.co " * 10_000  # 70,000 bytes before the scrub, 170,000 after
    asyncio.run(provider.query(emails))
    assert "house rule zebra" not in provider._pending_prompt
    assert provider._pending_prompt == provider._scrub_outbound_prompt(emails)
    assert provider._outbound_prompt_scrubbed is True
    assert LEFT_OUT in caplog.text


@pytest.mark.parametrize(
    "build",
    [
        lambda repo: _make("ollama", "coding", repo),
        lambda repo: factory.get_qa_llm_provider("ollama", context_dir=repo),
        lambda repo: factory.get_qa_llm_provider("openai-compatible", context_dir=repo),
        lambda repo: _make("openai-compatible", "coding", repo),
    ],
    ids=["ollama-agentic", "ollama-text", "openai-text", "openai-agentic"],
)
def test_small_context_providers_get_a_smaller_pack(build, repo):
    (repo / "AGENTS.md").write_text("a" * 16_000, encoding="utf-8")
    (repo / "CLAUDE.md").write_text("b" * 16_000, encoding="utf-8")
    sent = _sent(build(repo))
    assert PACK_MARK in sent
    assert len(sent) < 18_000


# Providers whose models have a large context. A new registry entry belongs here
# or gets the small cap; do not add a local-model provider here. OpenCode can be
# pointed at a local model, which the provider cannot tell.
FULL_PACK = {
    "ClaudeProvider",
    "CodexAgenticProvider",
    "CodexCLIProvider",
    "AntigravityAgenticProvider",
    "AntigravityCLIProvider",
    "CopilotAgenticProvider",
    "OpenCodeAgenticProvider",
}


def test_every_registered_provider_is_capped_or_listed_as_large():
    entries = {*factory._AGENTIC_REGISTRY.values(), *factory._TEXT_REGISTRY.values()}
    for module, name in entries:
        cls = getattr(importlib.import_module(module), name)
        expected = None if cls.__name__ in FULL_PACK else 16_000
        assert cls._org_context_max_bytes == expected, cls.__name__


def test_claude_provider_is_not_given_the_pack_twice(repo, monkeypatch):
    """Claude already has it in the system prompt (core.client)."""
    seen = []

    class _Sdk:
        async def query(self, prompt):
            seen.append(prompt)

    import core.client

    monkeypatch.setattr(core.client, "create_client", lambda **_k: _Sdk())
    provider = factory.get_qa_llm_provider("claude", working_dir=repo)
    asyncio.run(provider.query(TASK))
    assert seen == [TASK]


@pytest.mark.parametrize("name", ["openai-compatible", "ollama"])
def test_qa_loop_names_the_checkout(name, repo):
    from qa import loop

    provider = loop._create_qa_reviewer_provider(
        name, repo, repo / "spec", "some-model", None
    )
    assert "house rule zebra" in _sent(provider)


def test_spec_pipeline_names_the_checkout(repo, monkeypatch):
    from spec.pipeline import agent_runner

    built = []

    class _Stop(Exception):
        pass

    def _capture(*args, **kwargs):
        built.append(factory.get_provider(*args, **kwargs))
        raise _Stop

    monkeypatch.setattr(agent_runner, "get_provider", _capture)
    monkeypatch.setattr(agent_runner, "infer_provider_from_model", lambda _m: "codex")
    runner = agent_runner.AgentRunner(repo, repo / "spec", "some-model")
    with pytest.raises(_Stop):
        asyncio.run(runner.run_agent("spec_writer.md"))
    assert "house rule zebra" in _sent(built[0])
