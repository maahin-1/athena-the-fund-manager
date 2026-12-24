"""Pick validation, the judge family rule and the models-used summary (`athena.llm.picks`). No model or network call."""
from __future__ import annotations

import pytest

from athena.llm import picks
from athena.llm.custom import CustomConnection
from athena.llm.store import ModelSettings, Pick

CONFLICT = (
    'While "Judge from another family" is on, the judge must come from another family than the analysts: '
    "both are Anthropic. Pick a judge of another family, or switch that setting off."
)
OLLAMA = CustomConnection("ollama", "Ollama on this PC", "http://127.0.0.1:11434/v1", ("llama3.1:8b",))
ALL_USABLE = {r: (True, "") for r in ("openrouter", "nvidia", "openai", "claude-code", "custom:ollama")}


def _settings(rule=True, **picks_by_role):
    return ModelSettings({}, (), None, rule, picks=dict(picks_by_role), custom=(OLLAMA,))


def test_judge_conflict_refused_when_rule_on():
    sonnet, opus = Pick("claude-code", "sonnet"), Pick("claude-code", "opus")
    family = picks.analyst_family(_settings(specialist=sonnet), None)
    assert family == "anthropic"
    assert picks.family_conflict(family, opus, True) == CONFLICT
    assert picks.family_conflict(family, Pick("openai", "gpt-5.4"), True) is None
    assert picks.family_conflict(family, None, True) is None
    message = picks.validate({"judge": opus}, _settings(specialist=sonnet), ALL_USABLE, None)
    assert message == CONFLICT


def test_judge_conflict_allowed_when_rule_off_with_note():
    opus = Pick("claude-code", "opus")
    assert picks.family_conflict("anthropic", opus, False) is None
    assert picks.conflict_note("anthropic", opus) == "judge and analysts are both Anthropic"
    assert picks.conflict_note("openai", opus) is None
    assert picks.conflict_note("anthropic", None) is None
    settings = _settings(rule=False, specialist=Pick("claude-code", "sonnet"))
    assert picks.validate({"judge": opus}, settings, ALL_USABLE, None) is None


def test_unknown_family_is_not_a_conflict():
    mystery = Pick("custom:ollama", "my-private-model")
    assert picks.family_conflict("unknown", Pick("claude-code", "opus"), True) is None
    assert picks.family_conflict("anthropic", mystery, True) is None
    assert picks.conflict_note("anthropic", mystery) == "family not known"
    assert picks.conflict_note("unknown", Pick("claude-code", "opus")) == "family not known"


def test_conflict_uses_specialist_chain_when_automatic():
    settings = _settings()  # no specialist pick
    assert picks.analyst_family(settings, "openrouter:anthropic/claude-sonnet-5.5") == "anthropic"
    assert picks.analyst_family(settings, "nvidia:nvidia/nemotron-x") == "nvidia"
    assert picks.analyst_family(settings, None) == "unknown"
    assert picks.analyst_family(_settings(specialist=Pick("openai", "gpt-5.4")), "nvidia:nvidia/nemotron-x") == "openai"
    message = picks.validate({"judge": Pick("claude-code", "opus")}, settings, ALL_USABLE,
                             "openrouter:anthropic/claude-sonnet-5.5")
    assert message == CONFLICT


def test_validate_refuses_unknown_role_route_bad_id_and_unusable_route():
    settings = _settings(rule=False)
    ok = Pick("openai", "gpt-5.4")
    assert picks.ROLES == ("specialist", "judge", "chat")
    assert picks.validate({"specialist": ok, "judge": None}, settings, ALL_USABLE, None) is None
    assert picks.validate({"resolver": ok}, settings, ALL_USABLE, None) == "That role cannot be picked."
    assert picks.validate({"chat": Pick("mystery", "x")}, settings, ALL_USABLE, None) == "That route is not one this program knows."
    assert picks.validate({"chat": Pick("custom:gone", "x")}, settings, ALL_USABLE, None) == (
        "That route is not one this program knows.")
    bad_id = picks.validate({"chat": Pick("openai", "bad id; rm")}, settings, ALL_USABLE, None)
    assert bad_id == "A model id is 1 to 100 letters, digits and . _ : / [ ] -, starting with a letter or digit."
    off = {**ALL_USABLE, "openai": (False, "no key is set")}
    assert picks.validate({"chat": ok}, settings, off, None) == (
        "OpenAI is not connected: no key is set. Connect it in the Connections tab or pick another.")
    custom_off = {**ALL_USABLE, "custom:ollama": (False, "switched off")}
    assert picks.validate({"chat": Pick("custom:ollama", "llama3.1:8b")}, settings, custom_off, None) == (
        "Ollama on this PC is not connected: switched off. Connect it in the Connections tab or pick another.")
    missing = {k: v for k, v in ALL_USABLE.items() if k != "nvidia"}
    assert picks.validate({"chat": Pick("nvidia", "x")}, settings, missing, None).startswith("NVIDIA is not connected")


def test_route_ok():
    assert picks.route_ok("claude-code", ()) and picks.route_ok("openrouter", ())
    assert picks.route_ok("custom:ollama", {"ollama"})
    assert not picks.route_ok("custom:ollama", set())
    assert not picks.route_ok("custom:", {""})
    assert picks.route_ok("codex", ()) and picks.route_ok("gemini-cli", ())
    assert picks.ROUTE_LABELS["codex"] == "Codex" and picks.ROUTE_LABELS["gemini-cli"] == "Gemini CLI"
    assert not picks.route_ok("mystery", ()) and not picks.route_ok("", ())


def _call(role, asked, answered, origin="live", outcome="answered"):
    return {"role": role, "asked": asked, "responding_model": answered, "origin": origin, "outcome": outcome}


def test_models_used_marks_fallback():
    rows = picks.models_used([_call("specialist", "openrouter:a", "nvidia:b")])
    assert len(rows) == 1
    row = rows[0]
    assert row["role"] == "specialist" and row["asked"] == "openrouter:a"
    assert row["answered"] == ["nvidia:b"] and row["fallback"] is True and row["from_cache"] == 0
    assert row["badge"]["source"] == "openrouter:a" and row["badge"]["provider"] == "openrouter"
    assert [b["source"] for b in row["answered_badges"]] == ["nvidia:b"]
    same = picks.models_used([_call("judge", "claude-code:sonnet", "claude-code:sonnet")])[0]
    assert same["fallback"] is False


def test_models_used_unwraps_cache():
    row = picks.models_used([_call("judge", "openai:gpt-5.4", "cache (openai:gpt-5.4)", origin="cache")])[0]
    assert row["answered"] == ["openai:gpt-5.4"] and row["fallback"] is False and row["from_cache"] == 1
    other = picks.models_used([_call("judge", "openai:gpt-5.4", "cache (nvidia:b)", origin="cache")])[0]
    assert other["fallback"] is True


def test_models_used_orders_roles():
    calls = [
        _call("reader", "nvidia:r", "nvidia:r"),
        _call("chat", "openai:c", "openai:c"),
        _call("judge", "openai:j", "openai:j"),
        _call("specialist", "openai:s", "openai:s"),
        _call("specialist", "openai:s", "openai:s2"),
        _call("specialist", "openai:s", "", outcome="refused"),
        {"tier": "x"},  # a call recorded with no role is not a row
    ]
    rows = picks.models_used(calls)
    assert [r["role"] for r in rows] == ["specialist", "judge", "chat", "reader"]
    assert rows[0]["answered"] == ["openai:s", "openai:s2"] and rows[0]["fallback"] is True


@pytest.mark.parametrize("calls", [[], [{}]])
def test_models_used_of_nothing_is_empty(calls):
    assert picks.models_used(calls) == []
