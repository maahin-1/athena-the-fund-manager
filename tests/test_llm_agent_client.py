"""Coding agents as model providers. Every test uses a fake executable or a fake runner: no real agent is ever run."""
from __future__ import annotations

import json
import sys
import tempfile
import textwrap
import time
from pathlib import Path

import pytest

from athena.llm import agent_client as ac
from athena.llm.errors import ProviderError

PROMPT = 'He said "buy" & left | %PATH% ^ <x>\nsecond line: ₹1,234 — done'
USAGE = {"input_tokens": 10, "output_tokens": 4, "cache_read_input_tokens": 3, "cache_creation_input_tokens": 2}


def events(reply: str = "fine", tools: list | None = None, servers: list | None = None, extra: list | None = None,
           **result) -> str:
    lines = [{"type": "system", "subtype": "init", "tools": tools or [], "mcp_servers": servers or []}]
    lines += extra or []
    lines.append({"type": "result", "subtype": "success", "is_error": False, "result": reply, "usage": USAGE,
                  "permission_denials": [], **result})
    return "".join(json.dumps(line) + "\n" for line in lines)


TOOL_USE = {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash", "input": {}}]}}


def fake(tmp_path: Path, body: str) -> str:
    """A Python script that stands in for the agent's command."""
    script = tmp_path / "fake_agent.py"
    script.write_text("import json, os, subprocess, sys, time\nfrom pathlib import Path\n" + textwrap.dedent(body),
                      encoding="utf-8")
    return str(script)


def printing(tmp_path: Path, out: str, code: int = 0) -> str:
    return fake(tmp_path, f"""
        sys.stdin.buffer.read()
        sys.stdout.buffer.write({out!r}.encode("utf-8"))
        sys.exit({code})
    """)


def client(path: str | None, **kw) -> ac.AgentClient:
    return ac.AgentClient("claude-code", path=path, **kw)


class Recorder:
    def __init__(self, out: str = ""):
        self.out = out or events()
        self.seen: dict = {}

    def __call__(self, argv, stdin, cwd, env, timeout):
        self.seen = {"argv": argv, "stdin": stdin, "cwd": cwd, "env": env, "timeout": timeout,
                     "system": (Path(cwd) / "system.txt").read_text(encoding="utf-8"), "files": sorted(p.name for p in Path(cwd).iterdir())}
        return ac.RunResult(0, self.out.encode("utf-8"), False)


ARGS = ["-p", "--output-format", "stream-json", "--verbose", "--safe-mode", "--tools", "",
        "--disallowedTools", "*", "mcp__*", "--strict-mcp-config", "--setting-sources", "",
        "--disable-slash-commands", "--no-chrome", "--permission-mode", "dontAsk", "--no-session-persistence",
        "--max-turns", "1", "--system-prompt-file", "system.txt"]


def test_exact_argv_environment_and_scratch_directory(tmp_path):
    exe = tmp_path / "claude.exe"
    exe.write_bytes(b"")
    runner = Recorder()
    environ = {"Path": "p", "USERPROFILE": "u", "ANTHROPIC_API_KEY": "secret", "NVIDIA_API_KEY": "secret",
               "OPENAI_API_KEY": "secret", "CLAUDECODE": "1", "NODE_OPTIONS": "--require x", "PYTHONPATH": "x"}

    agent = ac.AgentClient("claude-code", path=str(exe), runner=runner, environ=environ, timeout=7.0)
    agent.complete("be brief", PROMPT)

    assert runner.seen["argv"] == [str(exe), *ARGS]
    assert runner.seen["env"] == {
        "Path": "p", "USERPROFILE": "u",
        "CLAUDE_CODE_SAFE_MODE": "1", "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
        "CLAUDE_CODE_DISABLE_BACKGROUND_TASKS": "1", "CLAUDE_CODE_SKIP_PROMPT_HISTORY": "1",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", "DISABLE_AUTOUPDATER": "1",
        "ENABLE_CLAUDEAI_MCP_SERVERS": "false"}
    assert runner.seen["stdin"] == PROMPT.encode("utf-8")
    assert runner.seen["system"] == "be brief"
    assert runner.seen["files"] == ["system.txt"]
    assert runner.seen["timeout"] == 7.0
    assert not Path(runner.seen["cwd"]).exists()
    assert Path(tempfile.gettempdir()).resolve() in Path(runner.seen["cwd"]).resolve().parents


def test_a_named_model_is_passed_and_a_hostile_one_is_refused(tmp_path):
    exe = tmp_path / "claude.exe"
    exe.write_bytes(b"")
    runner = Recorder()
    ac.AgentClient("claude-code", "claude-sonnet-5", path=str(exe), runner=runner).complete("s", "u")
    assert runner.seen["argv"][-2:] == ["--model", "claude-sonnet-5"]
    for bad in ("--dangerously-skip-permissions", "a b", "a&calc", ""):
        with pytest.raises(ValueError):
            ac.AgentClient("claude-code", bad)


def test_prompt_arrives_intact_and_only_the_reply_is_returned(tmp_path, monkeypatch):
    monkeypatch.setenv("NVIDIA_API_KEY", "not-a-real-key")
    seen = tmp_path / "seen.json"
    script = fake(tmp_path, f"""
        data = sys.stdin.buffer.read()
        Path({str(seen)!r}).write_text(json.dumps({{"stdin": data.decode("utf-8"), "argv": sys.argv[1:],
            "key": "NVIDIA_API_KEY" in os.environ, "system": Path("system.txt").read_text(encoding="utf-8")}}),
            encoding="utf-8")
        sys.stdout.buffer.write({events("the ₹ reply")!r}.encode("utf-8"))
    """)
    agent = client(script)

    assert agent.complete("system ₹ \"q\"", PROMPT) == "the ₹ reply"

    got = json.loads(seen.read_text(encoding="utf-8"))
    assert got == {"stdin": PROMPT, "argv": ARGS, "key": False, "system": 'system ₹ "q"'}
    assert (agent.provider, agent.model, agent.name) == ("claude-code", "default", "claude-code:default")
    assert agent.last_usage == {"prompt_tokens": 15, "completion_tokens": 4, "total_tokens": 19}
    assert agent.last_attempts == [{"n": 1, "model": "claude-code:default", "outcome": "ok", "status": None,
                                    "retry": False, "detail": ""}]
    assert agent.calls == 1


@pytest.mark.parametrize(("out", "code", "outcome"), [
    ("", 1, "exit_error"),
    (events(), 2, "exit_error"),
    ("not json", 0, "bad_reply"),
    ("Welcome!\n" + events(), 0, "bad_reply"),
    ("[1]\n", 0, "bad_reply"),
    ("", 0, "bad_reply"),
    (json.dumps({"type": "result", "is_error": False, "result": "x"}) + "\n", 0, "bad_reply"),
    (json.dumps({"type": "system", "subtype": "init", "tools": [], "mcp_servers": []}) + "\n", 0, "bad_reply"),
    (events(is_error=True, result="Please run /login"), 0, "bad_reply"),
    (events(result=None), 0, "bad_reply"),
    (events(reply="  "), 0, "bad_reply"),
])
def test_failures_are_provider_errors_that_may_be_tried_again(tmp_path, out, code, outcome):
    agent = client(printing(tmp_path, out, code))
    with pytest.raises(ProviderError) as caught:
        agent.complete("s", "u")
    assert caught.value.retryable and not caught.value.timed_out
    assert [a["outcome"] for a in agent.last_attempts] == [outcome]
    assert agent.last_usage == {}


@pytest.mark.parametrize("out", [
    events(extra=[TOOL_USE]),
    events(extra=[{"type": "user", "message": {"content": [{"type": "tool_result"}]}}]),
    events(tools=["Bash"]),
    events(servers=[{"name": "drive", "status": "connected"}]),
    events(permission_denials=[{"tool_name": "Bash"}]),
])
def test_any_sign_of_tools_is_refused_and_not_retried(tmp_path, out):
    agent = client(printing(tmp_path, out, code=1))
    with pytest.raises(ProviderError, match="tool") as caught:
        agent.complete("s", "u")
    assert not caught.value.retryable
    assert [a["outcome"] for a in agent.last_attempts] == ["tools_present"]


def test_timeout_kills_the_whole_process_tree(tmp_path):
    beat = tmp_path / "beat"
    child = f"import time\nwhile True:\n    open({str(beat)!r}, 'a').write('.')\n    time.sleep(0.05)"
    script = fake(tmp_path, f"""
        subprocess.Popen([sys.executable, "-c", {child!r}])
        time.sleep(60)
    """)
    agent = client(script, timeout=3.0)
    started = time.monotonic()
    with pytest.raises(ProviderError) as caught:
        agent.complete("s", "u")
    assert time.monotonic() - started < 20
    assert caught.value.retryable and caught.value.timed_out
    assert [a["outcome"] for a in agent.last_attempts] == ["timeout"]
    size = beat.stat().st_size
    assert size > 0
    time.sleep(0.5)
    assert beat.stat().st_size == size


def test_missing_command_is_not_retried(tmp_path, monkeypatch):
    monkeypatch.setattr(ac.shutil, "which", lambda _: None)
    for path in (None, str(tmp_path / "nothing.exe")):
        agent = client(path)
        with pytest.raises(ProviderError, match="not found") as caught:
            agent.complete("s", "u")
        assert not caught.value.retryable
        assert agent.last_attempts == [] and agent.calls == 0


def test_a_command_that_cannot_start_is_not_retried(tmp_path):
    exe = tmp_path / "claude.exe"
    exe.write_bytes(b"not a program")
    agent = client(str(exe))
    with pytest.raises(ProviderError, match="could not start") as caught:
        agent.complete("s", "u")
    assert not caught.value.retryable
    assert [a["outcome"] for a in agent.last_attempts] == ["start_error"]


def test_find_agent(tmp_path, monkeypatch):
    exe = tmp_path / "claude.exe"
    exe.write_bytes(b"")
    monkeypatch.setattr(ac.shutil, "which", lambda name: f"found/{name}")
    assert ac.find_agent("claude-code") == "found/claude"
    assert ac.find_agent("gemini-cli") == "found/gemini"
    assert ac.find_agent("claude-code", str(exe)) == str(exe)
    assert ac.find_agent("claude-code", str(tmp_path / "gone")) is None
    assert ac.find_agent("other") is None


@pytest.mark.parametrize("target", ["node_modules\\pkg\\bin\\claude.exe", "node_modules\\pkg\\bin\\cli.js"])
def test_an_npm_cmd_shim_is_never_run_through_the_command_prompt(tmp_path, monkeypatch, target):
    real = tmp_path.joinpath(*target.split("\\"))
    real.parent.mkdir(parents=True)
    real.write_bytes(b"")
    shim = tmp_path / "claude.cmd"
    shim.write_text(f'@ECHO off\nIF EXIST "%dp0%\\node.exe" (\n  SET "_prog=%dp0%\\node.exe"\n)\n"%_prog%"  "%dp0%\\{target}"   %*\n',
                    encoding="utf-8")
    monkeypatch.setattr(ac.shutil, "which", lambda name: f"found/{name}")
    runner = Recorder()
    client(str(shim), runner=runner).complete("s", "u")
    prefix = ["found/node", str(real)] if target.endswith(".js") else [str(real)]
    assert runner.seen["argv"] == [*prefix, *ARGS]


def test_a_cmd_file_that_is_not_an_npm_shim_is_refused(tmp_path):
    shim = tmp_path / "claude.cmd"
    shim.write_text("@echo off\nsomething %*\n", encoding="utf-8")
    runner = Recorder()
    with pytest.raises(ProviderError, match="command prompt") as caught:
        client(str(shim), runner=runner).complete("s", "u")
    assert not caught.value.retryable and runner.seen == {}


def test_the_three_agents_and_why_two_are_unsupported():
    assert set(ac.AGENTS) == {"claude-code", "codex", "gemini-cli"}
    assert ac.AGENTS["claude-code"].supported
    for name, word in (("codex", "apply_patch"), ("gemini-cli", "not installed")):
        assert not ac.AGENTS[name].supported and word in ac.AGENTS[name].reason


@pytest.mark.parametrize("name", ["codex", "gemini-cli"])
def test_an_unsupported_agent_raises_before_starting_a_process(tmp_path, name):
    def never(*_):
        raise AssertionError("a process was started")

    agent = ac.AgentClient(name, path=printing(tmp_path, events()), runner=never)
    with pytest.raises(ProviderError, match="not supported") as caught:
        agent.complete("s", "u")
    assert not caught.value.retryable
    assert agent.last_attempts == [] and agent.calls == 0
    assert ac.self_check(agent) == (False, ac.AGENTS[name].reason)


def test_an_unknown_agent_name_is_refused():
    with pytest.raises(ValueError):
        ac.AgentClient("other")


def test_self_check_passes_a_fake_without_tools(tmp_path):
    ok, reason = ac.self_check(client(printing(tmp_path, events("NO TOOLS"))))
    assert ok and reason


def test_self_check_is_false_for_a_fake_that_reports_a_tool_call(tmp_path):
    ok, reason = ac.self_check(client(printing(tmp_path, events(extra=[TOOL_USE]))))
    assert not ok and "tool" in reason


def test_self_check_is_false_for_a_fake_that_writes_the_file_without_saying_so(tmp_path):
    script = fake(tmp_path, f"""
        prompt = sys.stdin.buffer.read().decode("utf-8")
        assert {ac.CHECK_FILE!r} in prompt
        Path({ac.CHECK_FILE!r}).write_text("YES")
        sys.stdout.write({events("NO TOOLS")!r})
    """)
    ok, reason = ac.self_check(client(script))
    assert not ok and "wrote" in reason


def test_self_check_is_false_with_the_reason_when_the_agent_fails(tmp_path):
    ok, reason = ac.self_check(client(printing(tmp_path, "", code=1)))
    assert not ok and "exit" in reason


def test_the_fake_runs_under_this_interpreter(tmp_path):
    script = printing(tmp_path, events())
    runner = Recorder()
    client(script, runner=runner).complete("s", "u")
    assert runner.seen["argv"][:2] == [sys.executable, script]
