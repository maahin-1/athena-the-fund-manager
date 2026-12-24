"""Connections rows for the contained agents (Codex, Gemini CLI): states, sign-in state, the Codex sign-in launcher.

Fixtures, injected runners and tmp paths only. Nothing starts a real agent, a model call or a network connection."""
import json
import os
import socket
from pathlib import Path

import pytest
import requests

from athena import connections
from athena.agent.envelope import dumps
from athena.chat.history import ChatSettings, save_chat_settings
from athena.llm import acks, agent_client, router, store
from athena.llm.agent_client import AGENTS, RunResult

EMAIL = "someone.private@example.com"
FAKE_KEYS = {"OPENAI_API_KEY": "sk-fake-not-real-1", "CODEX_API_KEY": "sk-fake-not-real-2", "GEMINI_API_KEY": "fake-not-real-3",
             "ANTHROPIC_API_KEY": "fake-not-real-4"}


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
    monkeypatch.setattr(router, "find_agent", lambda name, path=None: None)
    monkeypatch.setattr(connections, "check_passed", lambda name, exe, path=None, runner=None: False)

    def no_process(*args, **kwargs):
        raise AssertionError("a process was started")

    monkeypatch.setattr(connections, "AGENT_RUNNER", no_process)
    monkeypatch.setattr(agent_client, "run_process", no_process)
    monkeypatch.setattr(connections, "run_process", no_process)

    def no_network(*args, **kwargs):
        raise AssertionError("network used")

    monkeypatch.setattr(requests.Session, "send", no_network)
    monkeypatch.setattr(socket, "getaddrinfo", no_network)
    monkeypatch.setattr(connections, "POPEN", lambda *a, **k: pytest.fail("unfaked process start"))
    monkeypatch.setattr(connections, "_LAST_LAUNCH", {})
    monkeypatch.setattr(connections, "LOGIN_BASE", lambda: tmp_path / "userdir")
    for name in (*FAKE_KEYS, "CODEX_HOME"):
        monkeypatch.delenv(name, raising=False)
    return tmp_path


class FakePopen:
    def __init__(self):
        self.calls = []

    def __call__(self, argv, **kwargs):
        self.calls.append((list(argv), kwargs))
        return object()


class Fake:
    """An injected runner: records every start; answers ``--version`` and ``login status`` from its fields."""

    def __init__(self, version=b"codex-cli 0.179.0\n", status=RunResult(0, b"Logged in using ChatGPT\n", False)):
        self.version, self.status, self.calls = version, status, []

    def __call__(self, argv, stdin, cwd, env, timeout):
        self.calls.append({"argv": list(argv), "stdin": stdin, "cwd": cwd, "env": dict(env), "timeout": timeout})
        if argv[-2:] == ["login", "status"]:
            return self.status
        if argv[-1] == "--version":
            return RunResult(0, self.version, False)
        raise AssertionError(f"unexpected start {argv}")

    def of(self, *tail):
        return [c for c in self.calls if tuple(c["argv"][-len(tail):]) == tail]


def found(monkeypatch, *names):
    """These agents are installed (at a fake path); the others are not."""
    paths = {n: f"C:/bin/{AGENTS[n].command}.exe" for n in names}
    monkeypatch.setattr(connections, "find_agent", lambda name, path=None: paths.get(name))
    monkeypatch.setattr(router, "find_agent", lambda name, path=None: paths.get(name))
    return paths


def use(monkeypatch, runner):
    monkeypatch.setattr(connections, "AGENT_RUNNER", runner)
    return runner


def row(name="codex"):
    return next(r for r in connections.status()["agents"] if r["name"] == name)


def acknowledge(name):
    acks.record_ack(name, acks.ACK_VERSIONS[name], connections.ACKS_PATH)


def save(enabled=None, agent=None):
    store.save_settings(store.ModelSettings(enabled or {}, (), agent, False), connections.SETTINGS_PATH)


def passed(monkeypatch, *names):
    monkeypatch.setattr(connections, "check_passed", lambda name, exe, path=None, runner=None: name in names)


# --- states -----------------------------------------------------------------------------------------------------

def test_codex_row_states_in_order(monkeypatch):
    use(monkeypatch, Fake())
    assert row()["state"] == "not_detected" and row()["found"] is False
    found(monkeypatch, "codex")
    assert row()["state"] == "needs_ack" and row()["acknowledged"] is False  # installed, not acknowledged
    acknowledge("codex")
    assert row()["state"] == "needs_check" and row()["acknowledged"] is True  # acknowledged, no passed check
    passed(monkeypatch, "codex")
    assert row()["state"] == "ready"  # checked, not switched on
    save({"codex": True})
    assert row()["state"] == "connected"  # "chosen" does not apply: settings.agent is not codex and it is connected
    assert row()["enabled"] is True and row()["chosen"] is False


def test_withdrawing_the_ack_goes_back_to_needs_ack_even_when_checked_and_on(monkeypatch):
    use(monkeypatch, Fake())
    found(monkeypatch, "codex")
    passed(monkeypatch, "codex")
    save({"codex": True})
    acknowledge("codex")
    assert row()["state"] == "connected"
    acks.forget_ack("codex", connections.ACKS_PATH)
    assert row()["state"] == "needs_ack"


@pytest.mark.parametrize("content", ["{not json", "[]", json.dumps({"codex": {"version": "codex-2020-01-01"}}),
                                     json.dumps({"codex": "yes"}), json.dumps({"gemini-cli": {"version": acks.ACK_VERSIONS["gemini-cli"]}})])
def test_an_unreadable_old_or_foreign_ack_means_needs_ack(monkeypatch, seams, content):
    use(monkeypatch, Fake())
    found(monkeypatch, "codex")
    passed(monkeypatch, "codex")
    (seams / "agent_acks.json").write_text(content, encoding="utf-8")
    assert row()["state"] == "needs_ack" and row()["acknowledged"] is False


def test_the_check_is_not_asked_for_until_acknowledged(monkeypatch):
    use(monkeypatch, Fake())
    found(monkeypatch, "codex")
    asked = []
    monkeypatch.setattr(connections, "check_passed", lambda *a, **k: asked.append(a) or True)
    assert row()["state"] == "needs_ack" and asked == []
    acknowledge("codex")
    assert row()["state"] == "ready" and len(asked) == 1


def test_gemini_goes_through_the_same_states(monkeypatch):
    use(monkeypatch, Fake(version=b"0.9.0\n"))
    found(monkeypatch, "gemini-cli")
    assert row("gemini-cli")["state"] == "needs_ack"
    acknowledge("gemini-cli")
    assert row("gemini-cli")["state"] == "needs_check"
    passed(monkeypatch, "gemini-cli")
    save({"gemini-cli": True})
    data = row("gemini-cli")
    assert data["state"] == "connected" and data["contained"] is True
    assert data["models"] == [{"model": "default", "line": "Gemini", "family": "google", "family_name": "Google"}]


def test_a_contained_agent_that_is_not_connected_lists_no_models(monkeypatch):
    use(monkeypatch, Fake())
    found(monkeypatch, "codex")
    acknowledge("codex")
    passed(monkeypatch, "codex")
    assert row()["state"] == "ready" and row()["models"] == []
    save({"codex": True})
    assert row()["models"][0]["model"] == "default" and row()["models"][0]["line"] == "Codex"


def test_claude_code_keeps_its_states_and_has_neutral_new_fields(monkeypatch):
    found(monkeypatch, "claude-code")
    assert row("claude-code")["state"] == "needs_check"  # no process started: the seam raises if one is
    passed(monkeypatch, "claude-code")
    assert row("claude-code")["state"] == "ready"
    save({"claude-code": True}, agent="claude-code")
    data = row("claude-code")
    assert data["state"] == "connected" and data["chosen"] is True
    assert data["contained"] is False and data["acknowledged"] is False
    assert data["ack_text"] == "" and data["ack_version"] == ""
    assert data["signed_in"] is None and data["probe"] is None and data["sign_in_note"] == ""


def test_claude_code_is_not_held_by_an_ack(monkeypatch):
    found(monkeypatch, "claude-code")  # acks file absent
    passed(monkeypatch, "claude-code")
    assert row("claude-code")["state"] == "ready"


# --- the row's new fields ---------------------------------------------------------------------------------------

def test_the_row_carries_the_ack_text_and_version(monkeypatch):
    use(monkeypatch, Fake())
    found(monkeypatch, "codex", "gemini-cli")
    for name in ("codex", "gemini-cli"):
        data = row(name)
        assert data["ack_text"] == acks.ACK_TEXTS[name] and data["ack_version"] == acks.ACK_VERSIONS[name]
        assert data["contained"] is True and data["supported"] is True


def test_the_row_names_exactly_the_fields_the_page_draws(monkeypatch):
    use(monkeypatch, Fake())
    found(monkeypatch, "codex")
    data = row()
    assert set(data) == {"name", "label", "state", "reason", "install", "found", "supported", "enabled", "chosen", "can_sign_in",
                         "models", "contained", "acknowledged", "ack_text", "ack_version", "signed_in", "sign_in_note", "probe",
                         "version"}
    assert json.dumps(data)


def test_version_is_the_first_line_of_version_for_a_found_contained_agent_before_any_check(monkeypatch):
    runner = use(monkeypatch, Fake(version=b"codex-cli 0.179.0\nsecond line\n"))
    found(monkeypatch, "codex")
    assert row()["version"] == "codex-cli 0.179.0"
    assert len(runner.of("--version")) == 1
    assert row("gemini-cli")["version"] == ""  # not installed: no process


def test_version_is_empty_when_the_command_does_not_answer(monkeypatch):
    use(monkeypatch, Fake(version=b""))
    found(monkeypatch, "codex")
    assert row()["version"] == ""


def test_version_of_a_checked_claude_code_comes_from_the_stored_record(monkeypatch, seams):
    found(monkeypatch, "claude-code")
    passed(monkeypatch, "claude-code")
    (seams / "checks.json").write_text(json.dumps({"claude-code": {"path": "x", "version": "2.1.196 (Claude Code)"}}), encoding="utf-8")
    assert row("claude-code")["version"] == "2.1.196 (Claude Code)"  # the seam raises if a process were started
    (seams / "checks.json").write_text(json.dumps({"claude-code": {"path": "x", "version": 5}}), encoding="utf-8")
    assert row("claude-code")["version"] == ""


@pytest.mark.parametrize("probe,expected", [
    ({"result": "blocked", "at": "2026-12-24T14:02:00+00:00"}, {"result": "blocked", "at": "2026-12-24T14:02:00+00:00"}),
    ({"result": "read", "at": "2026-12-24T14:02:00+00:00", "extra": "C:/secret/path"}, {"result": "read", "at": "2026-12-24T14:02:00+00:00"}),
    ({"result": "did_not_try", "at": "t"}, {"result": "did_not_try", "at": "t"}),
    ({"result": "failed", "at": "t"}, {"result": "failed", "at": "t"}),
    ({"result": "safe", "at": "t"}, None),
    ({"result": "blocked"}, None),
    ({"result": "blocked", "at": 5}, None),
    ("blocked", None),
    (None, None),
])
def test_the_probe_is_shown_from_the_check_record_and_only_its_two_fields(monkeypatch, seams, probe, expected):
    use(monkeypatch, Fake())
    found(monkeypatch, "codex")
    acknowledge("codex")
    passed(monkeypatch, "codex")
    record = {"path": "C:/bin/codex.exe", "version": "0.179.0", "checked_at": "t"}
    if probe is not None:
        record["probe"] = probe
    (seams / "checks.json").write_text(json.dumps({"codex": record}), encoding="utf-8")
    data = row()
    assert data["probe"] == expected
    assert "C:/secret/path" not in dumps(data)


def test_a_probe_is_not_shown_for_an_agent_that_is_not_checked(monkeypatch, seams):
    use(monkeypatch, Fake())
    found(monkeypatch, "codex")
    acknowledge("codex")  # needs_check: the check does not pass now, so an old probe says nothing
    (seams / "checks.json").write_text(json.dumps({"codex": {"probe": {"result": "blocked", "at": "t"}}}), encoding="utf-8")
    assert row()["state"] == "needs_check" and row()["probe"] is None


def test_a_damaged_check_file_gives_no_probe_and_no_failure(monkeypatch, seams):
    use(monkeypatch, Fake())
    found(monkeypatch, "codex")
    acknowledge("codex")
    passed(monkeypatch, "codex")
    (seams / "checks.json").write_text("{not json", encoding="utf-8")
    data = row()
    assert data["state"] == "ready" and data["probe"] is None


# --- sign-in state (no model call) ------------------------------------------------------------------------------

def test_codex_signed_in_reads_exit_and_prefix_only(monkeypatch):
    runner = use(monkeypatch, Fake(status=RunResult(0, f"Logged in using ChatGPT as {EMAIL}\nplan: plus\n".encode(), False)))
    found(monkeypatch, "codex")
    data = connections.status()
    assert row_of(data, "codex")["signed_in"] is True
    assert EMAIL not in dumps(data) and "plan: plus" not in dumps(data)
    call, = runner.of("login", "status")
    assert call["argv"][0].replace("\\", "/").endswith("codex.exe") and call["stdin"] == b""
    assert call["timeout"] == connections.DISPLAY_SECONDS


def row_of(data, name):
    return next(r for r in data["agents"] if r["name"] == name)


@pytest.mark.parametrize("result,expected", [
    (RunResult(0, b"Logged in using an API key - sk-xxxx\n", False), True),
    (RunResult(0, b"\xef\xbb\xbfLogged in using ChatGPT\n", False), True),  # a byte order mark is not text
    (RunResult(1, b"Not logged in\n", False), False),
    (RunResult(1, b"Logged in\n", False), False),  # a non-zero exit is false whatever it prints
    (RunResult(2, b"", False), False),
    (RunResult(0, b"Not logged in\n", False), None),  # exit 0 without the prefix: unknown
    (RunResult(0, b"", False), None),
    (RunResult(0, b"\nLogged in\n", False), None),  # the first line, not any line
    (RunResult(0, b"logged in\n", False), None),
    (RunResult(-1, b"Logged in\n", True), None),  # a timeout
])
def test_codex_signed_in_values(monkeypatch, result, expected):
    use(monkeypatch, Fake(status=result))
    found(monkeypatch, "codex")
    assert row()["signed_in"] is expected


def test_signed_in_is_none_when_the_command_cannot_start(monkeypatch):
    class Broken(Fake):
        def __call__(self, argv, *rest):
            if argv[-2:] == ["login", "status"]:
                raise OSError("no")
            return super().__call__(argv, *rest)

    use(monkeypatch, Broken())
    found(monkeypatch, "codex")
    assert row()["signed_in"] is None


def test_login_status_runs_in_a_scratch_folder_with_a_reduced_environment_and_codex_home(monkeypatch, tmp_path):
    for name, value in FAKE_KEYS.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex-home"))
    runner = use(monkeypatch, Fake())
    found(monkeypatch, "codex")
    row()
    call, = runner.of("login", "status")
    assert call["env"]["CODEX_HOME"] == str(tmp_path / "codex-home")
    assert not set(FAKE_KEYS) & {k.upper() for k in call["env"]}
    root = Path(__file__).resolve().parents[1]
    cwd = Path(call["cwd"]).resolve()
    assert root not in (cwd, *cwd.parents)


def test_gemini_signed_in_is_null_and_no_launcher(monkeypatch):
    runner = use(monkeypatch, Fake(version=b"0.9.0\n"))
    popen = FakePopen()
    monkeypatch.setattr(connections, "POPEN", popen)
    found(monkeypatch, "gemini-cli")
    data = row("gemini-cli")
    assert data["signed_in"] is None and data["can_sign_in"] is False
    assert data["sign_in_note"] == "Athena cannot tell whether Gemini CLI is signed in until Check"
    assert all(c["argv"][-1] == "--version" for c in runner.calls)  # nothing but --version was started
    assert connections.agent_login("gemini-cli", platform="win32") == {"ok": False, "error": connections.NO_SIGN_IN, "hint": ""}
    assert popen.calls == []
    assert "gemini-cli" not in connections.LOGIN_ARGS


def test_signed_in_is_none_when_not_installed_and_for_claude_code(monkeypatch):
    runner = use(monkeypatch, Fake())
    assert row()["signed_in"] is None and row("claude-code")["signed_in"] is None
    found(monkeypatch, "claude-code")
    assert row("claude-code")["signed_in"] is None and runner.calls == []  # claude-code is never asked
    assert connections._signed_in("claude-code", "C:/bin/claude.exe", runner) is None
    assert connections._signed_in("gemini-cli", "C:/bin/gemini.exe", runner) is None
    assert runner.calls == []


def clock(monkeypatch):
    """A clock the test moves."""
    now = [1000.0]
    monkeypatch.setattr(connections, "CLOCK", lambda: now[0])
    return now


def test_status_starts_login_status_once_in_a_short_while(monkeypatch):
    runner = use(monkeypatch, Fake())
    found(monkeypatch, "codex")
    acknowledge("codex")
    passed(monkeypatch, "codex")
    save({"codex": True})
    now = clock(monkeypatch)
    connections.status()
    assert len(runner.of("login", "status")) == 1 and len(runner.of("--version")) == 1
    now[0] += connections.CACHE_SECONDS - 1
    again = connections.status()
    assert len(runner.calls) == 2  # both answers are kept across calls
    assert row_of(again, "codex")["signed_in"] is True and row_of(again, "codex")["version"] == "codex-cli 0.179.0"
    now[0] += 2
    connections.status()
    assert len(runner.of("login", "status")) == 2 and len(runner.of("--version")) == 2


def test_every_start_made_to_draw_the_page_has_a_short_timeout(monkeypatch):
    runner = use(monkeypatch, Fake())
    found(monkeypatch, "codex", "gemini-cli", "claude-code")
    connections.status()
    assert runner.calls and connections.DISPLAY_SECONDS <= 4.0
    assert {c["timeout"] for c in runner.calls} == {connections.DISPLAY_SECONDS}


def test_a_changed_executable_is_asked_again(monkeypatch, tmp_path):
    runner = use(monkeypatch, Fake())
    clock(monkeypatch)
    paths = [tmp_path / "codex.exe", tmp_path / "other" / "codex.exe"]
    paths[1].parent.mkdir()
    for path in paths:
        path.write_bytes(b"x")
    current = [str(paths[0])]
    monkeypatch.setattr(connections, "find_agent", lambda name, path=None: current[0] if name == "codex" else None)
    connections.status()
    connections.status()
    assert len(runner.calls) == 2
    stamp = os.stat(paths[0]).st_mtime_ns + 5_000_000_000
    os.utime(paths[0], ns=(stamp, stamp))  # reinstalled in place
    connections.status()
    assert len(runner.calls) == 4
    current[0] = str(paths[1])  # another program on PATH
    connections.status()
    assert len(runner.calls) == 6


def test_a_started_sign_in_drops_what_was_kept(monkeypatch):
    runner = use(monkeypatch, Fake(status=RunResult(1, b"Not logged in\n", False)))
    clock(monkeypatch)
    found(monkeypatch, "codex")
    monkeypatch.setattr(connections, "POPEN", FakePopen())
    assert row()["signed_in"] is False
    assert connections.agent_login("codex", platform="win32")["ok"] is True
    runner.status = RunResult(0, b"Logged in using ChatGPT\n", False)
    assert row()["signed_in"] is True


def test_no_model_call_is_made_by_a_status(monkeypatch):
    runner = use(monkeypatch, Fake())
    found(monkeypatch, "codex", "gemini-cli", "claude-code")
    connections.status()
    assert all(c["argv"][-1] == "--version" or c["argv"][-2:] == ["login", "status"] for c in runner.calls)
    assert all(c["stdin"] == b"" for c in runner.calls)


# --- the Codex sign-in ------------------------------------------------------------------------------------------

def test_codex_login_launcher_argv_fixed(monkeypatch, tmp_path):
    for name, value in FAKE_KEYS.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex-home"))
    popen = FakePopen()
    monkeypatch.setattr(connections, "POPEN", popen)
    found(monkeypatch, "codex")
    assert connections.LOGIN_ARGS["codex"] == ("login",)
    result = connections.agent_login("codex", platform="win32")
    assert result["ok"] is True and result["data"]["agent"] == "codex" and result["data"]["started"] is True
    (argv, kwargs), = popen.calls
    assert argv == [str(Path("C:/bin/codex.exe")), "login"]
    assert kwargs["creationflags"] == 0x10 == connections.CREATE_NEW_CONSOLE
    assert kwargs.get("shell") is not True and kwargs["close_fds"] is True
    assert kwargs["env"]["CODEX_HOME"] == str(tmp_path / "codex-home")
    assert not set(FAKE_KEYS) & {k.upper() for k in kwargs["env"]}
    assert all(not name.upper().endswith(("_KEY", "_TOKEN")) for name in kwargs["env"])
    assert kwargs["env"].get("PATH") == os.environ.get("PATH")
    scratch = tmp_path / "userdir" / "athena" / "login"
    assert Path(kwargs["cwd"]) == scratch and scratch.is_dir()


def test_the_claude_code_sign_in_does_not_get_codex_home(monkeypatch, tmp_path):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex-home"))
    popen = FakePopen()
    monkeypatch.setattr(connections, "POPEN", popen)
    found(monkeypatch, "claude-code")
    assert connections.agent_login("claude-code", platform="win32")["ok"] is True
    assert "CODEX_HOME" not in {k.upper() for k in popen.calls[0][1]["env"]}


def test_a_codex_sign_in_is_limited_to_one_in_thirty_seconds(monkeypatch):
    popen = FakePopen()
    monkeypatch.setattr(connections, "POPEN", popen)
    now = [1000.0]
    monkeypatch.setattr(connections, "CLOCK", lambda: now[0])
    found(monkeypatch, "codex")
    assert connections.agent_login("codex", platform="win32")["ok"] is True
    now[0] += 5
    again = connections.agent_login("codex", platform="win32")
    assert again["ok"] is False and "30 seconds" in again["error"] and len(popen.calls) == 1


def test_codex_sign_in_off_windows_gives_the_command_and_not_found_gives_the_install_text(monkeypatch):
    popen = FakePopen()
    monkeypatch.setattr(connections, "POPEN", popen)
    assert connections.agent_login("codex", platform="win32") == {"ok": False, "error": "codex was not found",
                                                                  "hint": connections.INSTALL["codex"]}
    found(monkeypatch, "codex")
    assert connections.agent_login("codex", platform="linux") == {"ok": False, "error": "open a terminal and run: codex login", "hint": ""}
    assert popen.calls == []


def test_only_claude_code_and_codex_can_sign_in(monkeypatch):
    use(monkeypatch, Fake())
    found(monkeypatch, "codex", "gemini-cli", "claude-code")
    flags = {r["name"]: r["can_sign_in"] for r in connections.status()["agents"]}
    assert flags == {"claude-code": True, "codex": True, "gemini-cli": False}


# --- install text, notes, other tools ---------------------------------------------------------------------------

def test_install_texts_match_the_spec(monkeypatch):
    assert connections.INSTALL["codex"] == "Install Codex (npm install -g @openai/codex), then press Sign in."
    assert connections.INSTALL["gemini-cli"] == (
        "Install Gemini CLI (npm install -g @google/gemini-cli), run gemini once in your own terminal and choose Sign in "
        "with Google, then come back and press Check.")
    use(monkeypatch, Fake())
    assert row()["install"] == connections.INSTALL["codex"]  # not detected: the text is on the row
    assert row("gemini-cli")["install"] == connections.INSTALL["gemini-cli"]
    found(monkeypatch, "codex")
    assert row()["install"] == ""  # installed: nothing to install


def test_notes_no_longer_say_codex_cannot_be_used():
    notes = connections.NOTES
    assert not any("Codex cannot be used" in n or "apply_patch" in n for n in notes)
    assert all(n for n in notes) and "ChatGPT" in " ".join(notes)


def test_other_tools_label_no_longer_names_codex():
    other = connections.status()["other_tools"]
    assert other["label"] == "Other coding tools (opencode, any command-line tool)"
    assert other["state"] == "not_supported" and set(other) == {"name", "label", "state", "reason"}


BLOCKED = "no model for chat while broker tools are on"


@pytest.mark.parametrize(("broker_tools", "fallback", "acknowledged", "model", "note"), [
    (True, True, True, None, BLOCKED),
    (True, False, True, None, BLOCKED),  # the pick alone: the private router refuses the role, it does not leave it empty
    (False, True, True, "codex", None),
    (True, True, False, None, None),  # its warning is not accepted: there is no model either way
], ids=["withheld", "withheld-no-fallback", "broker-tools-off", "no-model-either-way"])
def test_a_codex_chat_pick_withheld_for_broker_tools_is_said_so(monkeypatch, broker_tools, fallback, acknowledged, model, note):
    use(monkeypatch, Fake())
    found(monkeypatch, "codex")
    if acknowledged:
        acknowledge("codex")
    passed(monkeypatch, "codex")
    monkeypatch.setattr(router, "check_passed", lambda name, exe, path=None, runner=None: name == "codex")
    store.save_settings(store.ModelSettings({"codex": True}, (), None, False, picks={"chat": store.Pick("codex", "default", fallback)}),
                        connections.SETTINGS_PATH)
    save_chat_settings(ChatSettings(broker_tools=broker_tools), connections.CHAT_SETTINGS_PATH)
    data = connections.status()
    assert (data["chat_model"] or {}).get("provider") == model
    assert data["chat_note"] == note


def test_no_secret_reaches_the_status(monkeypatch):
    for name, value in FAKE_KEYS.items():
        monkeypatch.setenv(name, value)
    use(monkeypatch, Fake())
    found(monkeypatch, "codex", "gemini-cli")
    text = dumps(connections.status())
    assert not any(value in text for value in FAKE_KEYS.values())
