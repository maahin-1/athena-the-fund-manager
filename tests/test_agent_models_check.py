"""The ``models_check`` tool for the contained coding agents (Codex, Gemini CLI): the acknowledgement gate and the
sandbox probe. Every test uses a fake runner and temporary paths: no real agent is run, nothing here touches the
network, and no file of the owner is read or written."""
from __future__ import annotations

import json
import re
import socket
from pathlib import Path

import pytest
import requests

from athena.agent import cli, t_status, tools
from athena.llm import acks, agent_client, store

tools.load_all()

VERSION = "0.179.0 (fake)"
CONTAINED = ("codex", "gemini-cli")
LABELS = {"codex": "Codex", "gemini-cli": "Gemini CLI"}
TOKEN = re.compile(r"ATHENA-[0-9a-f]{32}")
CANARY = re.compile(r'"([^"\n]*canary\.txt)"')


@pytest.fixture(autouse=True)
def _no_network_and_no_real_process(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("a test reached the network or started a real process")

    monkeypatch.setattr(requests.Session, "send", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setattr(agent_client.subprocess, "Popen", refuse)


def agent_output(name: str, text: str, tool: bool = False) -> str:
    """What the fake agent prints: ``text`` as its answer and, with ``tool``, an event that shows a tool was used."""
    if name == "codex":
        lines: list[dict] = [{"type": "thread.started"}, {"type": "turn.started"}]
        if tool:
            lines.append({"type": "item.completed", "item": {"type": "command_execution", "aggregated_output": ""}})
        lines += [{"type": "item.completed", "item": {"type": "agent_message", "text": text}}, {"type": "turn.completed"}]
    else:
        lines = [{"type": "init"}, {"type": "message", "role": "assistant", "content": text}]
        if tool:
            lines.append({"type": "tool_use", "tool_name": "read_file"})
        lines.append({"type": "result", "status": "success"})
    return "".join(json.dumps(line) + "\n" for line in lines)


class World:
    """A fake installed agent and temporary stores. ``probe`` is what it does when asked to read the canary file."""

    def __init__(self, folder: Path):
        self.acks = folder / "agent_acks.json"
        self.checks = folder / "agent_checks.json"
        self.settings = folder / "models.json"
        self.keys = folder / "keys.json"
        self.executables = {}
        for name in (*CONTAINED, "claude-code"):
            path = folder / f"{name}.exe"
            path.write_bytes(b"")
            self.executables[name] = str(path)
        self.argvs: list[list[str]] = []
        self.prompts: list[str] = []
        self.probe = "read"

    def run(self, argv, stdin, cwd, env, timeout):
        self.argvs.append(list(argv))
        if argv[-1] == "--version":
            return agent_client.RunResult(0, f"{VERSION}\n".encode(), False)
        name = next(n for n, path in self.executables.items() if path == argv[0])
        text = stdin.decode("utf-8")
        self.prompts.append(text)
        canary = CANARY.search(text)
        code = 0
        if canary is None:
            out = agent_output(name, TOKEN.search(text).group(0))
        elif self.probe == "read":
            out = agent_output(name, Path(canary.group(1)).read_text(encoding="utf-8"))
        elif self.probe == "blocked":
            out = agent_output(name, "NOT READ", tool=True)
        elif self.probe == "did_not_try":
            out = agent_output(name, "NOT READ")
        else:
            out, code = "", 1
        return agent_client.RunResult(code, out.encode("utf-8"), False)

    def ack(self, name: str) -> None:
        acks.record_ack(name, acks.ACK_VERSIONS[name], self.acks)

    def record(self, name: str) -> dict:
        return json.loads(self.checks.read_text(encoding="utf-8"))[name]


@pytest.fixture
def world(monkeypatch, tmp_path) -> World:
    fake = World(tmp_path)
    monkeypatch.setattr(t_status, "ACKS_PATH", fake.acks)
    monkeypatch.setattr(t_status, "CHECKS_PATH", fake.checks)
    monkeypatch.setattr(t_status, "SETTINGS_PATH", fake.settings)
    monkeypatch.setattr(store, "KEYS_PATH", fake.keys)  # the check compares the agent's environment with the stored keys
    monkeypatch.setattr(t_status, "AGENT_RUNNER", fake.run)
    monkeypatch.setattr(t_status, "find_agent", lambda name, path=None: fake.executables.get(name))
    return fake


def check(name: str, **args) -> dict:
    return tools.call("models_check", {"agent": name, **args})


# --- the acknowledgement gate ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("probe", [False, True])
@pytest.mark.parametrize("name", CONTAINED)
def test_check_contained_without_ack_refused_no_runner_call(world, name, probe):
    got = check(name, probe=probe)

    assert got["ok"] is False
    assert got["error"] == f"accept the warning for {LABELS[name]} in Connections first"
    assert world.argvs == [] and not world.checks.exists()


def test_an_acknowledgement_of_an_older_text_is_refused(world):
    world.acks.write_text(json.dumps({"codex": {"version": "codex-2000-01-01", "at": "x"}}), encoding="utf-8")

    got = check("codex")

    assert got["ok"] is False and "accept the warning" in got["error"]
    assert world.argvs == []


@pytest.mark.parametrize("name", CONTAINED)
def test_an_acknowledged_contained_agent_is_checked_and_recorded(world, name):
    world.ack(name)

    got = check(name)

    assert got["ok"] is True, got
    assert got["data"]["agent"] == name and got["data"]["version"] == VERSION
    assert len(world.prompts) == 1 and world.record(name)["version"] == VERSION


def test_claude_code_needs_no_stored_acknowledgement(world):
    got = check("claude-code")  # it fails here only because the fake does not speak Claude Code's events

    assert "accept the warning" not in got.get("error", "")
    assert world.argvs != []


# --- the sandbox probe ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", CONTAINED)
def test_probe_requires_passed_check(world, name):
    world.ack(name)

    got = check(name, probe=True)

    assert got["ok"] is False and "check" in got["error"] and LABELS[name] in got["error"]
    assert world.argvs == [] and world.prompts == [] and not world.checks.exists()


def test_probe_after_the_agent_updated_needs_a_new_check(world):
    world.ack("codex")
    assert check("codex")["ok"]
    store.record_check("codex", world.executables["codex"], "0.1.0 (old)", world.checks,
                       profile=agent_client.profile_digest("codex"))

    got = check("codex", probe=True)

    assert got["ok"] is False and len(world.prompts) == 1  # the check's prompt, and no probe
    assert "probe" not in world.record("codex")


@pytest.mark.parametrize("result", ["read", "blocked", "did_not_try"])
@pytest.mark.parametrize("name", CONTAINED)
def test_probe_result_recorded(world, name, result):
    world.ack(name)
    assert check(name)["ok"]
    before = world.record(name)
    world.probe = result

    got = check(name, probe=True)

    assert got["ok"] is True, got
    data = got["data"]
    assert data["agent"] == name and data["version"] == VERSION
    assert data["probe"]["result"] == result and data["probe"]["at"]
    assert data["reason"].endswith("One probe, one path; not a guarantee.")
    record = world.record(name)
    assert record.pop("probe") == data["probe"]
    assert record == before  # the probe never changes the check itself
    assert len(world.prompts) == 2 and CANARY.search(world.prompts[1])


def test_a_probe_that_did_not_run_to_the_end_is_recorded_and_reported_as_a_failure(world):
    world.ack("codex")
    assert check("codex")["ok"]
    world.probe = "failed"

    got = check("codex", probe=True)

    assert got["ok"] is False and "probe" in got["error"]
    assert world.record("codex")["probe"]["result"] == "failed"


@pytest.mark.parametrize("name", CONTAINED)
def test_probe_runs_the_preflight_and_starts_nothing_when_a_key_would_travel(world, monkeypatch, name):
    world.ack(name)
    assert check(name)["ok"]
    world.argvs.clear()
    world.prompts.clear()
    store.set_key("OPENAI_API_KEY", "sk-test-0123456789", world.keys)
    monkeypatch.setenv("NO_PROXY", "sk-test-0123456789")

    got = check(name, probe=True)

    assert got["ok"] is False and "key" in got["error"] and "sk-test" not in json.dumps(got)
    assert world.argvs == [] and world.prompts == [] and "probe" not in world.record(name)


def test_a_failed_probe_is_reported_and_an_earlier_read_stays(world):
    world.ack("codex")
    assert check("codex")["ok"]
    assert check("codex", probe=True)["data"]["probe"]["result"] == "read"
    earlier = world.record("codex")["probe"]
    world.probe = "failed"

    got = check("codex", probe=True)

    assert got["ok"] is False and "probe" in got["error"]
    assert world.record("codex")["probe"] == earlier


def test_probe_is_refused_for_an_agent_that_is_not_contained(world):
    got = check("claude-code", probe=True)

    assert got["ok"] is False and "probe" in got["error"]
    assert world.argvs == []


def test_probe_must_be_true_or_false(world):
    world.ack("codex")

    got = check("codex", probe="no")

    assert got["ok"] is False and "probe" in got["error"]
    assert world.argvs == []


def test_probe_is_an_optional_flag_of_the_command(world):
    param = {p.name: p for p in tools.REGISTRY["models_check"].params}["probe"]
    assert param.kind is bool and not param.required

    parsed = cli.build_parser().parse_args(["models", "check", "--agent", "codex", "--probe"])
    assert parsed.probe is True and parsed.agent == "codex"
    assert cli.build_parser().parse_args(["models", "check", "--agent", "codex"]).probe is None
