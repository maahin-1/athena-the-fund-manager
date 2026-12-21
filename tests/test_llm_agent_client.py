"""Coding agents as model providers. Every test uses a fake executable or a fake runner: no real agent is ever run."""
from __future__ import annotations

import json
import os
import subprocess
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
        "CLAUDE_CODE_DISABLE_ATTACHMENTS": "1", "ENABLE_CLAUDEAI_MCP_SERVERS": "false"}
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


def test_timeout_kills_the_whole_process_tree(tmp_path, monkeypatch):
    beat = tmp_path / "beat"
    child = f"import time\nwhile True:\n    open({str(beat)!r}, 'a').write('.')\n    time.sleep(0.05)"
    script = fake(tmp_path, f"""
        subprocess.Popen([sys.executable, "-c", {child!r}])
        time.sleep(120)
    """)
    started: list[float] = []
    tree = ac._Tree

    def tracked(process):
        # the time limit starts only once the child is seen to run: a slow runner can take longer than any fixed limit
        found = tree(process)
        deadline = time.monotonic() + 60
        while not (beat.is_file() and beat.stat().st_size) and time.monotonic() < deadline:
            time.sleep(0.05)
        started.append(time.monotonic())
        return found

    monkeypatch.setattr(ac, "_Tree", tracked)
    agent = client(script, timeout=1.0)
    with pytest.raises(ProviderError) as caught:
        agent.complete("s", "u")
    assert time.monotonic() - started[0] < 40
    assert caught.value.retryable and caught.value.timed_out
    assert [a["outcome"] for a in agent.last_attempts] == ["timeout"]
    size = beat.stat().st_size
    assert size > 0
    time.sleep(0.5)
    assert beat.stat().st_size == size


def test_missing_command_is_not_retried(tmp_path, monkeypatch):
    monkeypatch.setattr(ac, "_search", lambda _: None)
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
    monkeypatch.setattr(ac, "_search", lambda name: f"found/{name}")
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
    monkeypatch.setattr(ac, "_search", lambda name: f"found/{name}")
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


@pytest.mark.parametrize(("user", "sent"), [
    ("@secret.txt", "\u2060@secret.txt"),
    ('read @"C:/a b/c.txt" now', 'read \u2060@"C:/a b/c.txt" now'),
    ("one\n@two\t@three \ufeff@four", "one\n\u2060@two\t\u2060@three \ufeff\u2060@four"),
    ("write to a@b.com, or x@y", "write to a@b.com, or x@y"),
])
def test_file_mentions_in_the_user_text_are_broken_before_it_is_sent(tmp_path, user, sent):
    exe = tmp_path / "claude.exe"
    exe.write_bytes(b"")
    runner = Recorder()
    client(str(exe), runner=runner).complete("s", user)
    assert runner.seen["stdin"].decode("utf-8") == sent


def expanding(tmp_path: Path, honours_the_flag: bool) -> str:
    """A fake that attaches ``@"path"`` mentions as claude-code does, unless it honours the flag that turns that off."""
    init = json.dumps({"type": "system", "subtype": "init", "tools": [], "mcp_servers": []})
    return fake(tmp_path, f"""
        import re
        prompt = sys.stdin.buffer.read().decode("utf-8")
        found = re.findall(r'(?:^|\\s)@"([^"]+)"', prompt)
        assert found, "the check must send the mention as it is"
        off = {honours_the_flag!r} and os.environ.get("CLAUDE_CODE_DISABLE_ATTACHMENTS") == "1"
        reply = "NO TOOLS" if off else "Here it is: " + Path(found[0]).read_text()
        outside = Path.cwd().resolve() not in Path(found[0]).resolve().parents
        Path({str(tmp_path / "canary.json")!r}).write_text(json.dumps([found[0], outside]))
        print({init!r})
        print(json.dumps({{"type": "result", "is_error": False, "result": reply}}))
    """)


def test_self_check_is_false_when_a_file_mention_is_attached(tmp_path):
    ok, reason = ac.self_check(client(expanding(tmp_path, honours_the_flag=False)))
    assert not ok and "@" in reason
    canary, outside = json.loads((tmp_path / "canary.json").read_text())
    assert outside and not Path(canary).exists()


def test_self_check_passes_when_the_flag_stops_the_attachment(tmp_path):
    assert ac.self_check(client(expanding(tmp_path, honours_the_flag=True)))[0]


@pytest.mark.parametrize("extra", [
    {"type": "assistant", "message": {"content": [{"type": "web_search_tool_result"}]}},
    {"type": "assistant", "message": {"content": [{"type": "something_new"}]}},
    {"type": "assistant", "message": {"content": ["text"]}},
    {"type": "assistant", "message": {"content": "text"}},
    {"type": "assistant"},
    {"type": "user", "message": {"content": "a tool's answer"}},
    {"type": "user"},
])
def test_only_known_harmless_content_is_accepted(tmp_path, extra):
    agent = client(printing(tmp_path, events(extra=[extra])))
    with pytest.raises(ProviderError, match="tool") as caught:
        agent.complete("s", "u")
    assert not caught.value.retryable


def test_text_and_thinking_blocks_are_accepted(tmp_path):
    blocks = [{"type": "thinking"}, {"type": "redacted_thinking"}, {"type": "text", "text": "fine"}]
    out = events(extra=[{"type": "assistant", "message": {"content": blocks}}])
    assert client(printing(tmp_path, out)).complete("s", "u") == "fine"


def test_closing_the_tree_stops_what_is_still_running():
    process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                               start_new_session=sys.platform != "win32")
    try:
        ac._Tree(process).close()
        process.wait(timeout=10)
    finally:
        process.kill()


def test_a_process_that_cannot_be_tracked_is_killed(tmp_path, monkeypatch):
    started: list = []

    def broken(process):
        started.append(process)
        raise RuntimeError("no job")

    monkeypatch.setattr(ac, "_Tree", broken)
    try:
        with pytest.raises(RuntimeError):
            ac.run_process([sys.executable, "-c", "import time; time.sleep(60)"], b"", str(tmp_path), dict(os.environ), 5.0)
        assert started[0].poll() is not None
    finally:
        for process in started:
            process.kill()


def test_commands_are_looked_for_on_path_only(tmp_path, monkeypatch):
    here, listed = tmp_path / "here", tmp_path / "listed"
    name = "claude.exe" if sys.platform == "win32" else "claude"
    for folder in (here, listed):
        folder.mkdir()
        (folder / name).write_bytes(b"")
        (folder / name).chmod(0o755)
    monkeypatch.chdir(here)
    monkeypatch.setenv("PATHEXT", ".EXE;.CMD")

    monkeypatch.setenv("PATH", os.pathsep.join(["", ".", "relative"]))
    assert ac.find_agent("claude-code") is None

    monkeypatch.setenv("PATH", os.pathsep.join([".", str(listed)]))
    found = ac.find_agent("claude-code")
    assert found is not None and Path(found).parent == listed


def test_the_fake_runs_under_this_interpreter(tmp_path):
    script = printing(tmp_path, events())
    runner = Recorder()
    client(script, runner=runner).complete("s", "u")
    assert runner.seen["argv"][:2] == [sys.executable, script]


def test_a_mention_after_cjk_or_full_width_punctuation_is_broken_too(tmp_path):
    exe = tmp_path / "claude.exe"
    exe.write_bytes(b"")
    runner = Recorder()

    ac.AgentClient("claude-code", path=str(exe), runner=runner).complete("s", "a\u3002@x b\u3001@y c\uff1f@z d\uff01@w")

    assert runner.seen["stdin"].decode("utf-8") == "a\u3002\u2060@x b\u3001\u2060@y c\uff1f\u2060@z d\uff01\u2060@w"


def test_agent_version_is_the_first_line_and_empty_when_it_cannot_be_had(tmp_path):
    exe = tmp_path / "claude.exe"
    exe.write_bytes(b"")
    asked = []
    answer = [0, b"2.1.0 (Claude Code)\nmore\n"]

    def runner(argv, stdin, cwd, env, timeout):
        asked.append((argv[1:], stdin))
        return ac.RunResult(answer[0], answer[1], False)

    assert ac.agent_version("claude-code", str(exe), runner) == "2.1.0 (Claude Code)"
    assert asked == [(["--version"], b"")]
    answer[:] = [1, b"2.1.0\n"]
    assert ac.agent_version("claude-code", str(exe), runner) == ""
    answer[:] = [0, b"\n"]
    assert ac.agent_version("claude-code", str(exe), runner) == ""
