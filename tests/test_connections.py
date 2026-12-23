"""Connections status and the broker guide: seams on tmp_path, fake agents, a fake environment; no process, no network."""
import json

import pytest

from athena import connections
from athena.agent.envelope import dumps
from athena.brokers.registry import BROKERS
from athena.llm import store

SECRET = "sk-or-v1-SECRETSECRETSECRET"


@pytest.fixture(autouse=True)
def seams(tmp_path, monkeypatch):
    monkeypatch.setattr(connections, "KEYS_PATH", tmp_path / "keys.json")
    monkeypatch.setattr(connections, "SETTINGS_PATH", tmp_path / "models.json")
    monkeypatch.setattr(connections, "CHECKS_PATH", tmp_path / "checks.json")
    monkeypatch.setattr(connections, "CHAT_SETTINGS_PATH", tmp_path / "chat_settings.json")
    monkeypatch.setattr(connections, "LIMITS_PATH", tmp_path / "limits.json")
    monkeypatch.setattr(connections, "ENV_FILE", tmp_path / "absent.cfg")
    monkeypatch.setattr(connections, "ENVIRON", {})
    monkeypatch.setattr(connections, "find_agent", lambda name, path=None: None)
    monkeypatch.setattr(connections, "check_passed", lambda name, exe, path=None, runner=None: False)

    def no_process(*args, **kwargs):
        raise AssertionError("a process was started")

    monkeypatch.setattr(connections, "AGENT_RUNNER", no_process)
    return tmp_path


def put_key(name, value="nvapi-placeholder-value"):
    store.set_key(name, value, connections.KEYS_PATH)


def save(enabled=None, order=(), agent=None):
    store.save_settings(store.ModelSettings(enabled or {}, tuple(order), agent, False), connections.SETTINGS_PATH)


def provider(data, name):
    return next(row for row in data["providers"] if row["name"] == name)


def agent(data, name):
    return next(row for row in data["agents"] if row["name"] == name)


def test_provider_states_follow_key_and_switch():
    put_key("OPENROUTER_API_KEY")
    put_key("NVIDIA_API_KEY")
    save({"nvidia": False})
    data = connections.status()
    assert provider(data, "openrouter")["state"] == "connected"
    assert provider(data, "nvidia")["state"] == "off"
    assert provider(data, "openai")["state"] == "needs_key"


def test_openrouter_offers_oauth_and_a_key_the_others_a_key():
    data = connections.status()
    assert provider(data, "openrouter")["connect"] == ["oauth", "key"]
    assert provider(data, "openai")["connect"] == ["key"]
    assert provider(data, "nvidia")["connect"] == ["key"]
    assert all(row["key_hint"] and row["label"] for row in data["providers"])


def test_an_agent_without_its_cli_is_not_detected_and_says_what_to_install():
    row = agent(connections.status(), "claude-code")
    assert row["state"] == "not_detected" and row["found"] is False
    assert "npm install -g @anthropic-ai/claude-code" in row["install"]
    assert row["models"] == []


def test_unsupported_agents_carry_their_reason(monkeypatch):
    monkeypatch.setattr(connections, "find_agent", lambda name, path=None: f"C:/bin/{name}.exe")
    data = connections.status()
    for name in ("codex", "gemini-cli"):
        row = agent(data, name)
        assert row["state"] == "not_supported" and row["reason"] and row["can_sign_in"] is False
        assert row["models"] == []


def test_an_installed_unchecked_agent_needs_a_check(monkeypatch):
    monkeypatch.setattr(connections, "find_agent", lambda name, path=None: "C:/bin/claude.exe" if name == "claude-code" else None)
    row = agent(connections.status(), "claude-code")
    assert row["state"] == "needs_check" and row["found"] is True and row["models"] == []


def test_a_checked_switched_on_chosen_agent_is_connected(monkeypatch):
    monkeypatch.setattr(connections, "find_agent", lambda name, path=None: "C:/bin/claude.exe" if name == "claude-code" else None)
    monkeypatch.setattr(connections, "check_passed", lambda name, exe, path=None, runner=None: name == "claude-code")
    assert agent(connections.status(), "claude-code")["state"] == "ready"  # checked, but not switched on or chosen
    save({"claude-code": True}, agent="claude-code")
    row = agent(connections.status(), "claude-code")
    assert row["state"] == "connected" and row["enabled"] is True and row["chosen"] is True
    assert row["models"][0]["model"] == "default" and row["models"][0]["line"] == "Claude"


def test_can_sign_in_needs_a_known_login_command(monkeypatch):
    assert agent(connections.status(), "claude-code")["can_sign_in"] is False  # LOGIN_ARGS is filled in Task 9
    monkeypatch.setattr(connections, "LOGIN_ARGS", {"claude-code": ("auth", "login")})
    data = connections.status()
    assert agent(data, "claude-code")["can_sign_in"] is True
    assert agent(data, "codex")["can_sign_in"] is False


def test_antigravity_is_listed_as_not_supported_with_the_mcp_pointer():
    others = connections.status()["others"]
    row = next(row for row in others if row["name"] == "antigravity")
    assert row["label"] == "Google Antigravity" and row["state"] == "not_supported"
    assert "MCP" in row["reason"] and "docs/agents.md" in row["reason"]


def test_the_notes_say_a_subscription_cannot_be_connected():
    data = connections.status()
    joined = " ".join(data["notes"])
    assert "ChatGPT" in joined and "cannot" in joined
    assert any("Codex" in note for note in data["notes"])
    assert "terms" in data["warning"]


def test_usable_models_are_the_tier_models_of_connected_providers_only():
    put_key("OPENROUTER_API_KEY")
    put_key("NVIDIA_API_KEY")
    save({"nvidia": False})
    data = connections.status()
    models = provider(data, "openrouter")["models"]
    ultra = next(m for m in models if m["model"] == "nvidia/nemotron-3-ultra-550b-a55b:free")
    assert ultra["line"] == "Nemotron" and ultra["family_name"] == "NVIDIA"
    assert len({m["model"] for m in models}) == len(models)  # each model once, though tiers repeat it
    assert provider(data, "nvidia")["models"] == []  # switched off
    assert provider(data, "openai")["models"] == []  # no key


def test_chat_model_is_a_badge_or_none():
    assert connections.status()["chat_model"] is None
    put_key("OPENROUTER_API_KEY")
    badge = connections.status()["chat_model"]
    assert badge["provider"] == "openrouter" and badge["route"] == "api" and badge["family"] == "nvidia"


def test_no_key_value_is_in_the_status():
    put_key("OPENROUTER_API_KEY", SECRET)
    text = dumps(connections.status())
    assert "SECRETSECRET" not in text
    assert provider(connections.status(), "openrouter")["state"] == "connected"


def test_the_broker_guide_lists_every_registry_broker_with_names_and_booleans_only(monkeypatch):
    monkeypatch.setattr(connections, "ENVIRON", {"KITE_API_KEY": "ZZTOPVALUE"})
    guide = connections.broker_guide()
    assert [b["key"] for b in guide["brokers"]] == [b.key for b in BROKERS]
    zerodha = next(b for b in guide["brokers"] if b["key"] == "zerodha")
    assert zerodha["settings"] == [{"name": "KITE_API_KEY", "set": True}, {"name": "KITE_ACCESS_TOKEN", "set": False}]
    assert set(zerodha) == {"key", "name", "settings", "docs_checked", "live_tested", "notes"}
    assert "ZZTOPVALUE" not in dumps(guide)
    assert guide["configured"] is None and guide["mode"] == "paper"
    assert len(guide["steps"]) == 3 and "Orders stay paper" in guide["steps"][2]


def test_the_broker_guide_reads_the_limits_file_without_a_login(seams):
    (seams / "limits.json").write_text(json.dumps({"mode": "live_delivery", "broker": "zerodha"}), encoding="utf-8")
    guide = connections.broker_guide()
    assert guide["configured"] == "zerodha" and guide["mode"] == "live_delivery"
    (seams / "limits.json").write_text("{not json", encoding="utf-8")
    broken = connections.broker_guide()
    assert broken["configured"] is None and broken["mode"] == "unknown"


def test_the_broker_guide_never_logs_in(monkeypatch):
    import importlib

    def refuse(*args, **kwargs):
        raise AssertionError("the guide opened a broker")

    for module in ("athena.brokers.desk", "athena.brokers.live"):
        try:
            target = importlib.import_module(module)
        except ImportError:
            continue
        for name in ("login", "open_desk", "build_desk", "get_desk", "adapter", "make"):
            if hasattr(target, name):
                monkeypatch.setattr(target, name, refuse)
    assert connections.broker_guide()["brokers"]


def test_the_helper_operations_print_one_envelope(capsys, monkeypatch):
    monkeypatch.setattr(connections, "ENVIRON", {"KITE_API_KEY": "ZZTOPVALUE"})
    for operation, key in ((connections.connections_status, "providers"), (connections.broker_guide_op, "brokers")):
        assert operation([]) == 0
        out = capsys.readouterr().out
        assert out.count("\n") == 1
        envelope = json.loads(out)
        assert envelope["ok"] is True and key in envelope["data"]
        assert "ZZTOPVALUE" not in out
