"""The curated model catalogue (`athena.llm.catalogue`). No model or network call."""
from __future__ import annotations

import pytest

from athena.llm.agent_client import MODEL_ID
from athena.llm.catalogue import CATALOGUE, entries_for, entry_view, cost_of
from athena.llm.families import describe
from athena.llm.router import TIERS

ALL = [(route, entry) for route, entries in CATALOGUE.items() for entry in entries]


@pytest.mark.parametrize(("route", "entry"), ALL, ids=[f"{r}:{e.model}" for r, e in ALL])
def test_every_entry_has_a_valid_model_id(route, entry):
    assert MODEL_ID.fullmatch(entry.model)
    assert entry.label
    assert entry.cost in ("free", "paid", "subscription", "local", "unknown")


def test_families_come_from_describe_not_typed():
    for route, entry in ALL:
        view = entry_view(route, entry)
        badge = describe(f"{route}:{entry.model}")
        assert view["family"] == badge.family
        assert view["family_name"] == badge.family_name
        assert view["line"] == badge.line
        assert view["model"] == entry.model and view["cost"] == entry.cost


def test_claude_code_aliases_present():
    assert {"default", "opus", "sonnet", "haiku"} <= {e.model for e in entries_for("claude-code")}


def test_tier_models_are_in_the_catalogue():
    for tier in TIERS.values():
        for provider, model in tier:
            assert model in {e.model for e in entries_for(provider)}, (provider, model)


def test_codex_and_gemini_have_no_entries():
    assert entries_for("codex") == ()
    assert entries_for("gemini-cli") == ()
    assert entries_for("nope") == ()


def test_cost_of_free_suffix_and_nvidia():
    assert cost_of("openrouter", "anything/x:free") == "free"
    assert cost_of("nvidia", "whatever/model") == "free"
    assert cost_of("claude-code", "opus") == "subscription"
    assert cost_of("openrouter", "unlisted/model") == "unknown"
    assert cost_of("openai", "gpt-5.4") == "paid"
