"""Connections status and the broker guide: seams on tmp_path, fake agents, a fake environment; no process, no network."""
import json
import sys

import pytest

from athena import connections
from athena.agent.envelope import dumps
from athena.brokers.registry import BROKERS
from athena.chat.history import ChatSettings, save_chat_settings
from athena.contracts import AthenaError
from athena.llm import router, store
from athena.llm.agent_client import RunResult, profile_digest

SECRET = "sk-or-v1-SECRETSECRETSECRET"


@pytest.fixture(autouse=True)
def seams(tmp_path, monkeypatch):
    monkeypatch.setattr(connections, "KEYS_PATH", tmp_path / "keys.json")
    monkeypatch.setattr(connections, "SETTINGS_PATH", tmp_path / "models.json")
    monkeypatch.setattr(connections, "CHECKS_PATH", tmp_path / "checks.json")
    monkeypatch.setattr(connections, "ACKS_PATH", tmp_path / "agent_acks.json")
    monkeypatch.setattr(connections, "CHAT_SETTINGS_PATH", tmp_path / "chat_settings.json")
    monkeypatch.setattr(connections, "LIMITS_PATH", tmp_path / "limits.json")
    monkeypatch.setattr(connections, "ENV_FILE", tmp_path / "absent.cfg")
    monkeypatch.setattr(connections, "ENVIRON", {})
    monkeypatch.setattr(connections, "find_agent", lambda name, path=None: None)
    monkeypatch.setattr(connections, "check_passed", lambda name, exe, path=None, runner=None: False)

    def no_process(*args, **kwargs):
        raise AssertionError("a process was started")

    monkeypatch.setattr(connections, "AGENT_RUNNER", no_process)

    def unfaked_start(*args, **kwargs):
        pytest.fail("unfaked process start")

    monkeypatch.setattr(connections, "POPEN", unfaked_start)
    monkeypatch.setattr(connections, "_LAST_LAUNCH", {})
    monkeypatch.setattr(connections, "LOGIN_BASE", lambda: tmp_path / "userdir")
    return tmp_path


class FakePopen:
    """Records what the sign-in would start; nothing is started."""

    def __init__(self):
        self.calls = []

    def __call__(self, argv, **kwargs):
        self.calls.append((list(argv), kwargs))
        return object()


def installed(monkeypatch, path="C:/bin/claude.exe"):
    monkeypatch.setattr(connections, "find_agent", lambda name, path_=None, _p=path: _p if name == "claude-code" else None)
    popen = FakePopen()
    monkeypatch.setattr(connections, "POPEN", popen)
    return popen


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


def test_connections_status_has_other_tools_row_without_inputs():
    data = connections.status()
    row = data["other_tools"]
    assert row["name"] == "other-tools" and row["state"] == "not_supported"
    assert row["label"] == "Other coding tools (opencode, any command-line tool)"
    assert row["reason"] == connections.CUSTOM_TOOLS_NOTE
    assert "MCP" in connections.CUSTOM_TOOLS_NOTE and "OpenAI-compatible" in connections.CUSTOM_TOOLS_NOTE
    assert set(row) == {"name", "label", "state", "reason"}, "no field, route or input for a program path or flags"
    assert row not in data["agents"] and row not in data["providers"]
    assert json.dumps(data)  # plain data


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


def test_contained_agents_carry_their_reason_and_wait_for_an_acknowledgement(monkeypatch):
    monkeypatch.setattr(connections, "find_agent", lambda name, path=None: f"C:/bin/{name}.exe" if name != "claude-code" else None)
    started = []

    def runner(argv, stdin, cwd, env, timeout):  # only --version and `codex login status` may be started
        started.append(list(argv))
        return RunResult(1 if argv[-1] == "status" else 0, b"", False)

    monkeypatch.setattr(connections, "AGENT_RUNNER", runner)
    data = connections.status()
    for name in ("codex", "gemini-cli"):
        row = agent(data, name)
        assert row["state"] == "needs_ack" and row["reason"] and row["contained"] is True and row["supported"] is True
        assert row["models"] == []
    assert agent(data, "codex")["can_sign_in"] is True and agent(data, "gemini-cli")["can_sign_in"] is False
    assert all(argv[-1] == "--version" or argv[-2:] == ["login", "status"] for argv in started)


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


def test_one_status_runs_the_agent_version_command_once(monkeypatch, seams):
    exe = "C:/bin/claude.exe"
    monkeypatch.setattr(connections, "find_agent", lambda name, path=None: exe if name == "claude-code" else None)
    monkeypatch.setattr(connections, "check_passed", store.check_passed)
    monkeypatch.setattr(router, "find_agent", lambda name, path=None: exe if name == "claude-code" else None)  # the router finds it too
    store.record_check("claude-code", exe, "9.9.9", connections.CHECKS_PATH, profile=profile_digest("claude-code"))
    save({"claude-code": True}, agent="claude-code")
    started = []

    def runner(argv, stdin, cwd, env, timeout):
        started.append(list(argv))
        return RunResult(0, b"9.9.9\n", False)

    monkeypatch.setattr(connections, "AGENT_RUNNER", runner)
    now = [1000.0]
    monkeypatch.setattr(connections, "CLOCK", lambda: now[0])

    data = connections.status()

    assert agent(data, "claude-code")["state"] == "connected" and data["chat_model"] is not None
    assert len([argv for argv in started if argv[-1] == "--version"]) == 1
    connections.status()
    assert len(started) == 1  # kept across calls for a short while
    now[0] += connections.CACHE_SECONDS + 1
    connections.status()
    assert len(started) == 2


def test_can_sign_in_follows_login_args(monkeypatch):
    data = connections.status()
    assert agent(data, "claude-code")["can_sign_in"] is True
    assert agent(data, "codex")["can_sign_in"] is True and agent(data, "gemini-cli")["can_sign_in"] is False
    monkeypatch.setattr(connections, "LOGIN_ARGS", {})
    assert agent(connections.status(), "claude-code")["can_sign_in"] is False


def test_sign_in_starts_the_fixed_argv_in_a_new_console(monkeypatch):
    import os
    from pathlib import Path

    popen = installed(monkeypatch)
    monkeypatch.setenv("OPENROUTER_API_KEY", "fake-key-value-not-real")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "fake-other-value-not-real")
    result = connections.agent_login("claude-code", platform="win32")
    assert result["ok"] is True
    assert result["data"] == {"agent": "claude-code", "started": True,
                              "next": "Finish signing in in the window that opened, then press Check."}
    (argv, kwargs), = popen.calls
    assert argv == [str(Path("C:/bin/claude.exe")), "auth", "login"]
    assert kwargs["creationflags"] == 0x10 == connections.CREATE_NEW_CONSOLE
    assert kwargs.get("shell") is not True and kwargs["close_fds"] is True
    root = Path(__file__).resolve().parents[1]
    cwd = Path(kwargs["cwd"]).resolve()
    assert root not in (cwd, *cwd.parents)
    assert "OPENROUTER_API_KEY" not in kwargs["env"] and "ANTHROPIC_API_KEY" not in kwargs["env"]
    assert all(not name.upper().endswith(("_KEY", "_TOKEN")) for name in kwargs["env"])
    assert kwargs["env"].get("PATH") == os.environ.get("PATH")


@pytest.mark.parametrize("name", ["gemini-cli", "antigravity", "claude-code;calc", "SECRET-NAME-TEXT", 5, None])
def test_sign_in_is_refused_for_agents_it_cannot_use(monkeypatch, name):
    popen = installed(monkeypatch)
    result = connections.agent_login(name, platform="win32")
    assert result == {"ok": False, "error": "this agent cannot be signed in from here", "hint": ""}  # fixed text, the caller's is not echoed
    assert popen.calls == []


def test_every_sign_in_shares_one_scratch_folder_in_the_users_own_directory(monkeypatch, tmp_path):
    import tempfile
    from pathlib import Path

    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path / "shared-temp"))  # must not be used
    popen = installed(monkeypatch)
    now = [1000.0]
    monkeypatch.setattr(connections, "CLOCK", lambda: now[0])
    assert connections.agent_login("claude-code", platform="win32")["ok"] is True
    now[0] += 31
    assert connections.agent_login("claude-code", platform="win32")["ok"] is True
    cwds = {Path(kwargs["cwd"]) for _, kwargs in popen.calls}
    scratch = tmp_path / "userdir" / "athena" / "login"
    assert cwds == {scratch} and scratch.is_dir() and not (tmp_path / "shared-temp").exists()


def test_the_scratch_folder_is_emptied_before_each_sign_in(monkeypatch, tmp_path):
    popen = installed(monkeypatch)
    scratch = tmp_path / "userdir" / "athena" / "login"
    (scratch / "old-dir").mkdir(parents=True)
    (scratch / "old-dir" / "x.txt").write_text("left over", encoding="utf-8")
    (scratch / "y.txt").write_text("left over", encoding="utf-8")
    assert connections.agent_login("claude-code", platform="win32")["ok"] is True
    assert list(scratch.iterdir()) == [] and len(popen.calls) == 1


def test_a_scratch_folder_that_is_a_link_is_refused(monkeypatch, tmp_path):
    popen = installed(monkeypatch)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (tmp_path / "userdir" / "athena").mkdir(parents=True)
    link = tmp_path / "userdir" / "athena" / "login"
    try:
        link.symlink_to(elsewhere, target_is_directory=True)
    except OSError:
        pytest.skip("this account may not create links")  # the test only skips where the OS forbids making the link
    result = connections.agent_login("claude-code", platform="win32")
    assert result == {"ok": False, "error": "the sign-in folder is not safe to use", "hint": ""} and popen.calls == []


def test_the_limits_path_does_not_depend_on_the_working_directory():
    import importlib

    from athena.llm.envfile import PROJECT_ROOT

    fresh = importlib.reload(connections)
    try:
        assert fresh.LIMITS_PATH.is_absolute() and fresh.LIMITS_PATH == PROJECT_ROOT / ".athena" / "broker.json"
    finally:
        importlib.reload(connections)


def test_one_damaged_key_file_does_not_fail_the_status(monkeypatch):
    def broken(*args, **kwargs):
        raise ValueError("keys.json holds SECRETSECRETSECRET")

    monkeypatch.setattr(connections, "key_status", broken)
    data = connections.status()
    assert [row["state"] for row in data["providers"]] == ["needs_key"] * len(data["providers"])
    assert data["settings_problem"] and "SECRET" not in dumps(data)
    monkeypatch.setattr(connections, "build_router", lambda **kwargs: (_ for _ in ()).throw(OSError("unreadable")))
    assert connections.status()["chat_model"] is None


def test_a_damaged_keys_file_on_disk_leaves_the_rest_of_the_status(seams):
    (seams / "keys.json").write_text("{not json SECRETSECRETSECRET", encoding="utf-8")
    data = connections.status()
    assert data["agents"] and data["chat_model"] is None and "SECRET" not in dumps(data)


def test_sign_in_without_the_cli_says_what_to_install(monkeypatch):
    result = connections.agent_login("claude-code", platform="win32")  # find_agent is faked to None
    assert result == {"ok": False, "error": "claude was not found", "hint": connections.INSTALL["claude-code"]}


def test_sign_in_off_windows_gives_the_command_to_run(monkeypatch):
    popen = installed(monkeypatch)
    result = connections.agent_login("claude-code", platform="linux")
    assert result == {"ok": False, "error": "open a terminal and run: claude auth login", "hint": ""}
    assert popen.calls == []


def test_a_cmd_shim_is_started_through_its_target(tmp_path, monkeypatch):
    real = tmp_path / "node_modules" / "pkg" / "bin" / "claude.exe"
    real.parent.mkdir(parents=True)
    real.write_bytes(b"")
    shim = tmp_path / "claude.cmd"
    shim.write_text('@ECHO off\n"%dp0%\\node_modules\\pkg\\bin\\claude.exe"   %*\n', encoding="utf-8")
    popen = installed(monkeypatch, str(shim))
    assert connections.agent_login("claude-code", platform="win32")["ok"] is True
    assert popen.calls[0][0] == [str(real), "auth", "login"]


def test_a_cmd_file_that_is_not_a_shim_is_not_started(tmp_path, monkeypatch):
    shim = tmp_path / "claude.cmd"
    shim.write_text("@echo off\nsomething %*\n", encoding="utf-8")
    popen = installed(monkeypatch, str(shim))
    result = connections.agent_login("claude-code", platform="win32")
    assert result["ok"] is False and "command prompt" in result["error"]
    assert popen.calls == []


def test_sign_in_starts_at_most_once_in_thirty_seconds(monkeypatch):
    popen = installed(monkeypatch)
    now = [1000.0]
    monkeypatch.setattr(connections, "CLOCK", lambda: now[0])
    assert connections.agent_login("claude-code", platform="win32")["ok"] is True
    now[0] += 29
    again = connections.agent_login("claude-code", platform="win32")
    assert again["ok"] is False and "30 seconds" in again["error"] and len(popen.calls) == 1
    now[0] += 2
    assert connections.agent_login("claude-code", platform="win32")["ok"] is True and len(popen.calls) == 2


def test_a_start_that_fails_is_reported_and_does_not_block_a_retry(monkeypatch):
    installed(monkeypatch)

    def broken(*args, **kwargs):
        raise OSError("no")

    monkeypatch.setattr(connections, "POPEN", broken)
    result = connections.agent_login("claude-code", platform="win32")
    assert result["ok"] is False and "could not start" in result["error"]
    assert connections._LAST_LAUNCH == {}


def test_the_agent_login_operation_prints_one_envelope(capsys, monkeypatch):
    installed(monkeypatch)
    assert connections.agent_login_op(["claude-code"]) == 0
    out = capsys.readouterr().out
    assert out.count("\n") == 1 and json.loads(out)["ok"] is (sys.platform == "win32")
    assert connections.agent_login_op([]) == 0  # no name: refused, nothing started
    assert json.loads(capsys.readouterr().out)["ok"] is False


def test_antigravity_is_listed_as_not_supported_with_the_mcp_pointer():
    others = connections.status()["others"]
    row = next(row for row in others if row["name"] == "antigravity")
    assert row["label"] == "Google Antigravity" and row["state"] == "not_supported"
    assert "MCP" in row["reason"] and "docs/agents.md" in row["reason"]


def test_the_notes_say_a_subscription_cannot_be_connected():
    data = connections.status()
    joined = " ".join(data["notes"])
    assert "ChatGPT" in joined and "cannot be connected as a model provider" in joined
    assert "codex login" in joined and "your own terminal" in joined  # how the two contained agents are signed in
    assert "offer no sign-in" not in joined  # stale since Codex can use a ChatGPT sign-in
    assert not any("Codex cannot be used" in note for note in data["notes"])  # Codex can be used now, contained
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


def test_a_free_model_left_out_for_broker_tools_is_said_so():
    put_key("NVIDIA_API_KEY")  # a free catalogue: a chat that holds broker data does not use it unless the owner allows it
    save_chat_settings(ChatSettings(broker_tools=True), connections.CHAT_SETTINGS_PATH)
    data = connections.status()
    assert data["chat_model"] is None and data["chat_note"] == "no model for chat while broker tools are on"
    save_chat_settings(ChatSettings(broker_tools=True, allow_free_private=True), connections.CHAT_SETTINGS_PATH)
    data = connections.status()
    assert data["chat_model"]["provider"] == "nvidia" and data["chat_note"] is None


def test_with_no_model_at_all_broker_tools_are_not_blamed(monkeypatch):
    save_chat_settings(ChatSettings(broker_tools=True), connections.CHAT_SETTINGS_PATH)
    data = connections.status()
    assert data["chat_model"] is None and data["chat_note"] is None

    def build(**kwargs):  # the second, non-private build fails: that is no model set up, not a failed page
        raise OSError("unreadable") if not kwargs["private"] else AthenaError("none")

    monkeypatch.setattr(connections, "build_router", build)
    data = connections.status()
    assert data["chat_model"] is None and data["chat_note"] is None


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
