"""The router follows the owner's model settings and key store. Offline: temporary paths, a fake agent and a fake
runner; no model is asked."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from athena.contracts import AthenaError
from athena.llm import router as routing
from athena.llm import store
from athena.llm.agent_client import AGENTS, AgentClient, RunResult
from athena.llm.router import PROVIDERS, TIERS, build_router
from athena.llm.store import ModelSettings

ALL_KEYS = {"NVIDIA_API_KEY": "k1", "OPENROUTER_API_KEY": "k2", "OPENAI_API_KEY": "k3"}
SECRET = "sk-test-do-not-show-1234567890"


@pytest.fixture
def settings_path(tmp_path):
    return tmp_path / ".athena" / "models.json"


@pytest.fixture
def keys_path(tmp_path):
    return tmp_path / ".athena" / "keys.json"


@pytest.fixture
def build(tmp_path, settings_path, keys_path):
    def make(environ=None, **options):
        options = {"settings_path": settings_path, "keys_path": keys_path, "health_path": None, **options}
        return build_router(env_file=tmp_path / "no-settings-file", environ=ALL_KEYS if environ is None else environ, **options)

    return make


@pytest.fixture
def installed(monkeypatch, tmp_path):
    """Every agent is found, as a file in the temporary folder."""
    executable = tmp_path / "agent.py"
    executable.write_text("", encoding="utf-8")
    monkeypatch.setattr(routing, "find_agent", lambda name, path=None: str(executable))
    return executable


def choose(path, *, enabled=None, order=(), agent=None):
    store.save_settings(ModelSettings(enabled or {}, tuple(order), agent, False), path)


def names(router):
    return {tier: router.client_for(role).names for role, tier in routing.ROLE_TIERS.items()}


def providers(router):
    return {tier: [n.split(":")[0] for n in found] for tier, found in names(router).items()}


def configured():
    return {tier: [f"{provider}:{model}" for provider, model in TIERS[tier]] for tier in routing.ROLE_TIERS.values()}


def test_without_a_settings_file_every_tier_is_as_configured(build):
    assert names(build()) == configured()


def test_a_stored_key_is_used_when_the_environment_has_none(build, keys_path):
    store.set_key("OPENAI_API_KEY", SECRET, keys_path)

    client = build(environ={}).client_for("specialist")

    assert client.names == ["openai:gpt-5.4-mini"]
    assert client.clients[0]._api_key == SECRET


def test_an_environment_key_wins_over_a_stored_one(build, keys_path):
    store.set_key("OPENAI_API_KEY", SECRET, keys_path)

    client = build(environ={"OPENAI_API_KEY": "from-environment"}).client_for("specialist")

    assert client.clients[0]._api_key == "from-environment"


def test_no_stored_keys_are_read_without_a_keys_path(build, keys_path):
    store.set_key("OPENAI_API_KEY", SECRET, keys_path)
    with pytest.raises(AthenaError, match="no LLM provider key"):
        build(environ={}, keys_path=None)


def test_a_settings_file_of_the_environment_that_cannot_be_decoded_counts_as_not_set(tmp_path, keys_path):
    undecodable = tmp_path / "undecodable-settings"
    undecodable.write_bytes(b"\xff\xfe\x00")
    store.set_key("OPENAI_API_KEY", SECRET, keys_path)

    router = build_router(env_file=undecodable, environ={}, settings_path=None, keys_path=keys_path, health_path=None)

    assert router.client_for("specialist").names == ["openai:gpt-5.4-mini"]
    assert store.key_status(undecodable, {}, keys_path)["OPENAI_API_KEY"] is True


def test_a_disabled_provider_is_in_no_tier(build, settings_path):
    choose(settings_path, enabled={"openrouter": False, "nvidia": True})

    for found in providers(build()).values():
        assert set(found) == {"nvidia", "openai"}


def test_order_moves_providers_within_each_tier_and_keeps_their_models_in_order(build, settings_path):
    choose(settings_path, order=("openai", "nvidia"))

    router = build()

    assert router.client_for("specialist").names == [
        "openai:gpt-5.4-mini",
        "nvidia:nvidia/nemotron-3-super-120b-a12b",
        "nvidia:nvidia/nemotron-3-ultra-550b-a55b",
        "openrouter:nvidia/nemotron-3-super-120b-a12b:free",
        "openrouter:nvidia/nemotron-3-ultra-550b-a55b:free",
    ]
    assert providers(router)["judge"] == ["openai", "nvidia", "openrouter", "openrouter"]


def test_a_chosen_agent_is_first_in_every_tier(build, settings_path, installed):
    choose(settings_path, enabled={"claude-code": True}, order=("openai",), agent="claude-code")

    for tier, clients in names(build()).items():
        assert clients[0] == "claude-code:default", tier
        assert sorted(clients[1:]) == sorted(configured()[tier]), tier


def test_an_agent_without_any_key_serves_every_tier(build, settings_path, installed):
    choose(settings_path, enabled={"claude-code": True}, agent="claude-code")

    router = build(environ={})

    assert names(router) == {tier: ["claude-code:default"] for tier in routing.ROLE_TIERS.values()}


def test_the_agent_answers_through_the_given_runner(build, settings_path, installed):
    choose(settings_path, enabled={"claude-code": True}, agent="claude-code")
    events = (
        {"type": "system", "subtype": "init", "tools": [], "mcp_servers": []},
        {"type": "result", "is_error": False, "result": "from the agent"},
    )
    started = []

    def runner(argv, stdin, cwd, env, timeout):
        started.append(argv)
        return RunResult(0, "\n".join(map(json.dumps, events)).encode(), False)

    client = build(environ={}, agent_runner=runner, max_tokens=5).client_for("specialist")

    assert client.complete("s", "u") == "from the agent"
    assert client.last_source == "claude-code:default"
    assert str(installed) in started[0]
    assert isinstance(client.clients[0], AgentClient)


@pytest.mark.parametrize(
    "enabled,agent",
    [({}, "claude-code"), ({"claude-code": False}, "claude-code"), ({"claude-code": True}, None),
     ({"codex": True}, "codex")],
    ids=["not-switched-on", "switched-off", "not-chosen", "unsupported"],
)
def test_an_agent_that_may_not_be_used_is_left_out(build, settings_path, installed, enabled, agent):
    assert not AGENTS["codex"].supported
    choose(settings_path, enabled=enabled, agent=agent)

    assert names(build()) == configured()


def test_an_agent_that_is_not_installed_is_left_out(build, settings_path, monkeypatch, caplog):
    monkeypatch.setattr(routing, "find_agent", lambda name, path=None: None)
    choose(settings_path, enabled={"claude-code": True}, agent="claude-code")

    assert names(build()) == configured()
    assert "claude-code" in caplog.text
    with pytest.raises(AthenaError, match="no LLM provider key"):
        build(environ={})


def test_the_error_without_a_provider_names_both_routes(build, settings_path):
    choose(settings_path, enabled={name: False for name in PROVIDERS})

    with pytest.raises(AthenaError, match="no LLM provider key") as raised:
        build()

    assert "OPENROUTER_API_KEY" in str(raised.value) and "coding agent" in str(raised.value)


def test_a_settings_problem_is_logged(build, settings_path, caplog):
    settings_path.parent.mkdir()
    settings_path.write_text("{", encoding="utf-8")

    assert names(build()) == configured()
    assert "models.json" in caplog.text


def test_the_default_paths_never_reach_the_owners_files_in_a_test(tmp_path, monkeypatch):
    read_text = Path.read_text

    def spy(path, *args, **kwargs):
        assert path not in (store.SETTINGS_PATH, store.KEYS_PATH), "a test read the owner's file"
        return read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", spy)

    router = build_router(env_file=tmp_path / "no-settings-file", environ={"NVIDIA_API_KEY": "k"}, health_path=None)

    assert router.client_for("judge").names == ["nvidia:nvidia/nemotron-3-ultra-550b-a55b"]
    with pytest.raises(AssertionError, match="owner's"):
        store.set_key("OPENAI_API_KEY", SECRET)
