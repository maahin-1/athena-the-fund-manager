"""The model family behind a source string (`athena.llm.families`)."""
from __future__ import annotations

import pytest

from athena.llm import families
from athena.llm.families import FAMILY_NAMES, ModelBadge, badge_dict, describe, family_of, line_of
from athena.llm.router import OTHER_FAMILY_TIERS, TIERS

def test_custom_provider_source_parses():
    badge = describe("custom:mylab:Llama-3-70b")
    assert badge.provider == "custom:mylab"
    assert badge.model == "llama-3-70b"
    assert badge.route == "api"
    assert badge.family == "meta"


ENTRIES = sorted({entry for tier in TIERS.values() for entry in tier})


@pytest.mark.parametrize(("provider", "model"), ENTRIES)
def test_every_model_of_every_tier_has_a_known_family(provider, model):
    assert family_of(f"{provider}:{model}") != "unknown"
    assert family_of(model) == family_of(f"{provider}:{model}")


@pytest.mark.parametrize(
    ("source", "family"),
    [
        ("nvidia:openai/gpt-oss-20b", "openai"),  # the model id decides, not the provider
        ("gpt-5.4-mini", "openai"),
        ("cache (openrouter:google/gemma-4-26b-a4b-it:free)", "google"),
        ("codex", "openai"),
        ("claude-code", "anthropic"),
        ("gemini-cli", "google"),
        ("claude-code:default", "anthropic"),
        ("openrouter:anthropic/claude-sonnet-4.5", "anthropic"),
        ("openrouter:meta-llama/llama-3.3-70b-instruct:free", "meta"),
        ("nvidia:nvidia/llama-3.1-nemotron-70b-instruct", "nvidia"),
        ("openrouter:foo/llama-3.3-70b", "meta"),  # an unlisted vendor: the model name decides
        ("nvidia:acme/gpt-4o", "openai"),
    ],
)
def test_family_of_a_source(source, family):
    assert family_of(source) == family


@pytest.mark.parametrize(
    "source",
    ["", "unknown", "cache (unknown)", "cache ()", "nvidia:some-model"],
)
def test_an_unrecognised_source_is_unknown(source):
    assert family_of(source) == "unknown"


def test_describe_an_openrouter_source():
    source = "openrouter:nvidia/nemotron-3-ultra-550b-a55b:free"
    assert describe(source) == ModelBadge(
        source=source, provider="openrouter", model="nvidia/nemotron-3-ultra-550b-a55b:free",
        family="nvidia", family_name="NVIDIA", line="Nemotron", route="api",
    )


def test_describe_a_coding_agent_source():
    badge = describe("claude-code:default")
    assert (badge.route, badge.family, badge.line, badge.provider) == ("agent", "anthropic", "Claude", "claude-code")


def test_a_bare_model_id_has_no_route():
    assert describe("gpt-5.4-mini").route == "unknown"


def test_describe_a_cached_source_unwraps_it():
    assert describe("cache (openai:gpt-5.4)").line == "GPT"


@pytest.mark.parametrize(
    ("source", "family"),
    [
        ("openrouter:mistralai/mistral-small-3.2", "mistral"),
        ("openrouter:qwen/qwen3-235b-a22b", "qwen"),
        ("openrouter:deepseek/deepseek-chat-v3.1", "deepseek"),
        ("openrouter:x-ai/grok-4", "xai"),
        ("openrouter:moonshotai/kimi-k2", "moonshot"),
        ("openrouter:z-ai/glm-4.6", "zhipu"),
        ("openrouter:microsoft/phi-4", "microsoft"),
    ],
)
def test_new_vendor_families(source, family):
    assert family_of(source) == family


def test_gpt_oss_is_its_own_line():
    assert line_of("nvidia:openai/gpt-oss-20b") == "GPT-OSS"
    assert family_of("nvidia:openai/gpt-oss-20b") == "openai"


def test_an_empty_or_unknown_source():
    badge = describe("")
    assert (badge.route, badge.line, badge.family, badge.family_name) == ("unknown", "Unknown", "unknown", "Unknown")


@pytest.mark.parametrize(("provider", "model"), sorted({e for t in (*TIERS.values(), *OTHER_FAMILY_TIERS.values()) for e in t}))
def test_every_tier_entry_has_a_known_line(provider, model):
    assert line_of(f"{provider}:{model}") != "Unknown"


def test_every_family_has_a_company_name():
    sources = ["", "claude-code", "codex", "gemini-cli", "nvidia:nvidia/x", "meta-llama/llama-3", "mistral-x", "qwen-x",
               "deepseek-x", "grok-x", "kimi-x", "glm-x", "phi-4", "gpt-5", "gemma-3", "claude-3"]
    for source in sources:
        assert family_of(source) in FAMILY_NAMES
    assert set(families._VENDORS.values()) | {f for _, f in families._MODEL_NAMES} | set(families._AGENTS.values()) <= set(FAMILY_NAMES)


def test_badge_dict_is_all_strings():
    data = badge_dict(describe("openai:gpt-5.4"))
    assert data["line"] == "GPT" and data["route"] == "api" and all(isinstance(v, str) for v in data.values())
