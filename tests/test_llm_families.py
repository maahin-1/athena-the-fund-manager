"""The model family behind a source string (`athena.llm.families`)."""
from __future__ import annotations

import pytest

from athena.llm.families import family_of
from athena.llm.router import TIERS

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
    ],
)
def test_family_of_a_source(source, family):
    assert family_of(source) == family


@pytest.mark.parametrize(
    "source",
    ["", "unknown", "cache (unknown)", "cache ()", "openrouter:mistralai/mistral-large", "nvidia:some-model"],
)
def test_an_unrecognised_source_is_unknown(source):
    assert family_of(source) == "unknown"
