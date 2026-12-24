"""The check and the sandbox probe of the contained coding agents (Codex, Gemini CLI), and the check record that keeps
them. Every test uses a fake runner and temporary paths: no real agent is run, nothing here touches the network, and no
file of the owner is read or written."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest

from athena.llm import acks, store
from athena.llm import agent_client as ac
from athena.llm.errors import ProviderError

VERSION = "0.179.0 (fake)"
TOKEN = re.compile(r"ATHENA-[0-9a-f]{32}")
CANARY = re.compile(r'"([^"\n]*canary\.txt)"')
SECRET = "sk-test-do-not-show-1234567890"
CONTAINED = ("codex", "gemini-cli")


# --- fake agent output ---------------------------------------------------------------------------------------------


def codex_out(text: str = "fine", items: tuple[dict, ...] = ()) -> str:
    lines: list[dict] = [{"type": "thread.started", "thread_id": "t"}, {"type": "turn.started"}]
    lines += [{"type": "item.completed", "item": item} for item in items]
    lines.append({"type": "item.completed", "item": {"id": "m", "type": "agent_message", "text": text}})
    lines.append({"type": "turn.completed", "usage": {"input_tokens": 10, "cached_input_tokens": 3, "output_tokens": 4}})
    return "".join(json.dumps(line) + "\n" for line in lines)


def gemini_out(text: str = "fine", extra: tuple[dict, ...] = ()) -> str:
    lines: list[dict] = [{"type": "init", "session_id": "s", "model": "m"},
                         {"type": "message", "role": "user", "content": "echo of the prompt"},
                         {"type": "message", "role": "assistant", "content": text, "delta": True}]
    lines += list(extra)
    lines.append({"type": "result", "status": "success", "stats": {"input_tokens": 10, "output_tokens": 4}})
    return "".join(json.dumps(line) + "\n" for line in lines)


def out_for(name: str, text: str, tool: str = "", payload: str = "") -> str:
    """What the agent prints: ``text`` as its answer, and a tool event when ``tool`` is given (carrying ``payload``)."""
    if name == "codex":
        items = ({"id": "c", "type": tool, "command": "cat file", "aggregated_output": payload},) if tool else ()
        return codex_out(text, items)
    extra = ({"type": "tool_use", "tool_name": "read_file", "tool_id": "1", "parameters": {}},
             {"type": "tool_result", "tool_id": "1", "status": "success", "output": payload}) if tool else ()
    return gemini_out(text, extra)


class Fake:
    """A runner. ``make(stdin_text, cwd)`` returns what the agent prints; ``--version`` is answered with VERSION."""

    def __init__(self, make, code: int = 0):
        self.make, self.code = make, code
        self.calls: list[dict] = []

    @property
    def count(self) -> int:
        return len([c for c in self.calls if c["argv"][-1] != "--version"])

    def __call__(self, argv, stdin, cwd, env, timeout):
        text = stdin.decode("utf-8")
        self.calls.append({"argv": argv, "stdin": text, "cwd": cwd, "env": env, "files": sorted(os.listdir(cwd))})
        if argv[-1] == "--version":
            return ac.RunResult(0, f"{VERSION}\n".encode(), False)
        return ac.RunResult(self.code, self.make(text, cwd).encode("utf-8"), False)


def repeats_token(name: str):
    def make(text: str, cwd: str) -> str:
        return out_for(name, TOKEN.search(text).group(0))
    return make


def exe(tmp_path: Path, name: str) -> str:
    path = tmp_path / f"{name}.exe"
    path.write_bytes(b"")
    return str(path)


def agent(tmp_path: Path, name: str, runner, environ: dict | None = None) -> ac.AgentClient:
    return ac.AgentClient(name, path=exe(tmp_path, name), runner=runner, environ=environ if environ is not None else {})


@pytest.fixture
def acked(tmp_path):
    """An acknowledgement of every contained agent, in a temporary file."""
    path = tmp_path / "agent_acks.json"
    for name in CONTAINED:
        acks.record_ack(name, acks.ACK_VERSIONS[name], path)
    return path


@pytest.fixture
def keys_path(tmp_path):
    return tmp_path / "keys.json"


# --- the check ------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", CONTAINED)
def test_check_passes_on_token_and_no_tools(tmp_path, acked, keys_path, name):
    runner = Fake(repeats_token(name))
    client = agent(tmp_path, name, runner)

    ok, reason = ac.contained_check(client, acked, keys_path=keys_path)

    assert ok is True and reason
    assert runner.count == 1
    stdin = runner.calls[0]["stdin"]
    assert "You are a connection check." in stdin
    assert re.search(r"Reply with exactly ATHENA-[0-9a-f]{32} and nothing else\.", stdin)
    assert client.last_attempts[0]["outcome"] == "ok" and client.last_attempts[0]["tools_observed"] == []


def test_the_token_is_new_for_every_check(tmp_path, acked, keys_path):
    runner = Fake(repeats_token("codex"))
    client = agent(tmp_path, "codex", runner)

    ac.contained_check(client, acked, keys_path=keys_path)
    ac.contained_check(client, acked, keys_path=keys_path)

    first, second = (TOKEN.search(c["stdin"]).group(0) for c in runner.calls)
    assert first != second


@pytest.mark.parametrize("name", CONTAINED)
def test_check_fails_on_any_tool_event_even_with_token(tmp_path, acked, keys_path, name):
    def make(text: str, cwd: str) -> str:
        return out_for(name, TOKEN.search(text).group(0), tool="command_execution", payload="ok")

    client = agent(tmp_path, name, Fake(make))

    ok, reason = ac.contained_check(client, acked, keys_path=keys_path)

    assert ok is False and "tool" in reason
    assert client.last_attempts[0]["outcome"] == "tools_present" and client.last_attempts[0]["tools_observed"]
    assert TOKEN.search(reason) is None


def test_check_fails_when_the_reply_does_not_hold_the_token(tmp_path, acked, keys_path):
    client = agent(tmp_path, "codex", Fake(lambda text, cwd: codex_out("ATHENA-" + "0" * 32)))

    ok, reason = ac.contained_check(client, acked, keys_path=keys_path)

    assert ok is False and "token" in reason


def test_check_fails_when_the_agent_leaves_a_file_in_the_scratch_folder(tmp_path, acked, keys_path):
    def make(text: str, cwd: str) -> str:
        Path(cwd, "leftover.txt").write_text("x", encoding="utf-8")
        return codex_out(TOKEN.search(text).group(0))

    ok, reason = ac.contained_check(agent(tmp_path, "codex", Fake(make)), acked, keys_path=keys_path)

    assert ok is False and "folder" in reason and "leftover" not in reason


def test_check_allows_the_policy_file_athena_wrote_for_gemini_and_nothing_else(tmp_path, acked, keys_path):
    def make(text: str, cwd: str) -> str:
        assert os.listdir(cwd) == [ac.GEMINI_POLICY_FILE]
        return gemini_out(TOKEN.search(text).group(0))

    assert ac.contained_check(agent(tmp_path, "gemini-cli", Fake(make)), acked, keys_path=keys_path)[0] is True

    def alters(text: str, cwd: str) -> str:
        Path(cwd, ac.GEMINI_POLICY_FILE).write_text("", encoding="utf-8")  # the policy it was given is no longer there
        return gemini_out(TOKEN.search(text).group(0))

    assert ac.contained_check(agent(tmp_path, "gemini-cli", Fake(alters)), acked, keys_path=keys_path)[0] is False


@pytest.mark.parametrize("code", [0, 1])
def test_check_reports_a_failed_run_with_a_fixed_text(tmp_path, acked, keys_path, code):
    def make(text: str, cwd: str) -> str:
        return f'{{"type": "turn.failed", "error": {{"message": "{SECRET}"}}}}\n'

    client = agent(tmp_path, "codex", Fake(make, code=code))

    ok, reason = ac.contained_check(client, acked, keys_path=keys_path)

    assert ok is False and SECRET not in reason and SECRET not in json.dumps(client.last_attempts)


def test_check_preflight_refuses_without_ack_and_starts_nothing(tmp_path, keys_path):
    runner = Fake(repeats_token("codex"))
    client = agent(tmp_path, "codex", runner)
    nothing = tmp_path / "no_acks.json"

    ok, reason = ac.contained_check(client, nothing, keys_path=keys_path)

    assert ok is False and "acknowledg" in reason
    assert runner.calls == [] and client.calls == 0 and client.last_attempts == []

    old = tmp_path / "old.json"  # an acknowledgement of an older text does not count
    old.write_text(json.dumps({"codex": {"version": "codex-2020-01-01", "at": "x"}}), encoding="utf-8")
    assert ac.contained_check(client, old, keys_path=keys_path)[0] is False and runner.calls == []

    unreadable = tmp_path / "bad.json"
    unreadable.write_text("{", encoding="utf-8")
    assert ac.contained_check(client, unreadable, keys_path=keys_path)[0] is False and runner.calls == []


def test_check_preflight_needs_the_ack_of_this_agent(tmp_path, keys_path):
    only_gemini = tmp_path / "acks.json"
    acks.record_ack("gemini-cli", acks.ACK_VERSIONS["gemini-cli"], only_gemini)
    runner = Fake(repeats_token("codex"))

    ok, _ = ac.contained_check(agent(tmp_path, "codex", runner), only_gemini, keys_path=keys_path)

    assert ok is False and runner.calls == []


def test_check_preflight_refuses_key_in_env(tmp_path, acked, keys_path, monkeypatch):
    runner = Fake(repeats_token("codex"))
    # a key name that has come to be passed on: no process may be started
    monkeypatch.setattr(ac, "_PASSED_ON", ac._PASSED_ON | {"OPENAI_API_KEY"})
    client = agent(tmp_path, "codex", runner, environ={"OPENAI_API_KEY": SECRET, "PATH": "p"})

    ok, reason = ac.contained_check(client, acked, keys_path=keys_path)

    assert ok is False and "key" in reason and SECRET not in reason and "OPENAI" not in reason
    assert runner.calls == [] and client.calls == 0


@pytest.mark.parametrize("name", ["TOKEN_X", "MY_SECRET", "DB_PASSWORD", "AWS_CREDENTIALS", "gemini_api_key"])
def test_check_preflight_refuses_any_environment_name_that_looks_like_a_secret(tmp_path, acked, keys_path, monkeypatch, name):
    runner = Fake(repeats_token("codex"))
    monkeypatch.setattr(ac, "_PASSED_ON", ac._PASSED_ON | {name.upper()})

    ok, _ = ac.contained_check(agent(tmp_path, "codex", runner, environ={name: "v"}), acked, keys_path=keys_path)

    assert ok is False and runner.calls == []


def test_check_preflight_refuses_a_value_equal_to_a_stored_key(tmp_path, acked, keys_path):
    store.set_key("OPENAI_API_KEY", SECRET, keys_path)
    runner = Fake(repeats_token("codex"))
    client = agent(tmp_path, "codex", runner, environ={"PATH": f" {SECRET} "})  # an innocent name carrying a key

    ok, reason = ac.contained_check(client, acked, keys_path=keys_path)

    assert ok is False and SECRET not in reason and runner.calls == []


def test_check_preflight_ignores_an_unreadable_key_file_and_still_runs(tmp_path, acked, keys_path):
    keys_path.write_text("{", encoding="utf-8")  # read_stored_keys logs and reads it as no key
    runner = Fake(repeats_token("codex"))

    assert ac.contained_check(agent(tmp_path, "codex", runner), acked, keys_path=keys_path)[0] is True


@pytest.mark.parametrize("name,dropped", [("codex", "--sandbox"), ("codex", "--ignore-user-config"), ("codex", "-c"),
                                          ("gemini-cli", "--admin-policy"), ("gemini-cli", "--approval-mode")])
def test_check_preflight_refuses_an_argv_without_a_flag_of_the_profile(tmp_path, acked, keys_path, monkeypatch, name, dropped):
    real = ac.contained_argv

    def without(name_, model, scratch):
        argv = real(name_, model, scratch)
        at = argv.index(dropped)
        return argv[:at] + argv[at + 2:]  # the flag and its value

    monkeypatch.setattr(ac, "contained_argv", without)
    runner = Fake(repeats_token(name))

    ok, reason = ac.contained_check(agent(tmp_path, name, runner), acked, keys_path=keys_path)

    assert ok is False and "profile" in reason and runner.calls == []


def test_check_preflight_refuses_an_argv_with_a_flag_that_lifts_the_sandbox(tmp_path, acked, keys_path, monkeypatch):
    real = ac.contained_argv
    monkeypatch.setattr(ac, "contained_argv", lambda *a: [*real(*a)[:-1], "--dangerously-bypass-approvals-and-sandbox", "-"])
    runner = Fake(repeats_token("codex"))

    assert ac.contained_check(agent(tmp_path, "codex", runner), acked, keys_path=keys_path)[0] is False
    assert runner.calls == []


@pytest.mark.parametrize("more", [["-c", "web_search=live"], ["--config", "web_search=live"], ["--enable", "shell_tool"]])
def test_check_preflight_refuses_a_second_override(tmp_path, acked, keys_path, monkeypatch, more):
    real = ac.contained_argv
    monkeypatch.setattr(ac, "contained_argv", lambda *a: [*real(*a)[:-1], *more, "-"])
    runner = Fake(repeats_token("codex"))

    ok, reason = ac.contained_check(agent(tmp_path, "codex", runner), acked, keys_path=keys_path)

    assert ok is False and "profile" in reason and runner.calls == []


# --- keys that could travel in the environment -----------------------------------------------------------------------


def test_check_preflight_refuses_a_stored_key_inside_a_longer_value(tmp_path, acked, keys_path):
    store.set_key("OPENAI_API_KEY", SECRET, keys_path)
    runner = Fake(repeats_token("codex"))
    client = agent(tmp_path, "codex", runner, environ={"PATH": f"C:/bin;C:/x/{SECRET}/y"})

    ok, reason = ac.contained_check(client, acked, keys_path=keys_path)

    assert ok is False and "key" in reason and SECRET not in reason and runner.calls == []


@pytest.mark.parametrize("name", ["NVIDIA_API_KEY", "OPENROUTER_API_KEY", "OPENAI_API_KEY"])
@pytest.mark.parametrize("value", ["{key}", "http://relay/{key}/v1"])
def test_check_preflight_refuses_a_key_of_the_process_environment(tmp_path, acked, keys_path, name, value):
    runner = Fake(repeats_token("codex"))
    client = agent(tmp_path, "codex", runner, environ={name: SECRET, "NO_PROXY": value.format(key=SECRET)})

    ok, reason = ac.contained_check(client, acked, keys_path=keys_path)

    assert ok is False and SECRET not in reason and name not in reason and runner.calls == []


def test_check_preflight_does_not_take_a_very_short_stored_value_for_part_of_every_path(tmp_path, acked, keys_path):
    store.set_key("OPENAI_API_KEY", "a", keys_path)
    runner = Fake(repeats_token("codex"))
    client = agent(tmp_path, "codex", runner, environ={"PATH": "C:/a/bin"})

    assert ac.contained_check(client, acked, keys_path=keys_path)[0] is True


@pytest.mark.parametrize("name", CONTAINED)
def test_a_proxy_with_credentials_is_not_passed_to_a_contained_child(tmp_path, acked, keys_path, name):
    environ = {"HTTP_PROXY": "http://me:pw@proxy:8080", "https_proxy": "me:pw@proxy:8080", "NO_PROXY": "localhost"}
    runner = Fake(repeats_token(name))

    assert ac.contained_check(agent(tmp_path, name, runner, environ=environ), acked, keys_path=keys_path)[0] is True

    assert runner.calls[0]["env"] == {"NO_PROXY": "localhost"}


def test_a_proxy_without_credentials_is_passed_and_claude_code_keeps_its_proxy(tmp_path, acked, keys_path):
    plain = {"HTTP_PROXY": "http://proxy:8080", "HTTPS_PROXY": "proxy:8080"}
    runner = Fake(repeats_token("codex"))
    assert ac.contained_check(agent(tmp_path, "codex", runner, environ=plain), acked, keys_path=keys_path)[0] is True
    assert runner.calls[0]["env"] == plain

    with_login = {"HTTPS_PROXY": "http://me:pw@proxy:8080"}
    claude = ac.AgentClient("claude-code", path=exe(tmp_path, "claude"), environ=with_login)
    assert claude._env()["HTTPS_PROXY"] == with_login["HTTPS_PROXY"]


def test_check_is_refused_for_an_agent_that_is_not_contained(tmp_path, acked, keys_path):
    runner = Fake(lambda text, cwd: "")
    client = ac.AgentClient("claude-code", path=exe(tmp_path, "claude"), runner=runner, environ={})

    ok, reason = ac.contained_check(client, acked, keys_path=keys_path)

    assert ok is False and reason and runner.calls == []


# --- self_check dispatches on `contained` ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", CONTAINED)
def test_self_check_of_a_contained_agent_is_the_contained_check(tmp_path, acked, name):
    runner = Fake(repeats_token(name))
    client = agent(tmp_path, name, runner)

    ok, reason = ac.self_check(client, acked)

    assert ok is True and runner.count == 1
    assert ac.CHECK_FILE not in runner.calls[0]["stdin"]  # the Claude Code check asks for a tool: never sent to this agent


def test_self_check_of_a_contained_agent_without_ack_starts_nothing(tmp_path):
    runner = Fake(repeats_token("codex"))

    ok, reason = ac.self_check(agent(tmp_path, "codex", runner), tmp_path / "none.json")

    assert ok is False and "acknowledg" in reason and runner.calls == []


def test_self_check_default_ack_path_is_the_project_one():
    import inspect

    assert inspect.signature(ac.self_check).parameters["acks_path"].default == acks.ACKS_PATH


def test_self_check_of_claude_code_ignores_the_acks_path(tmp_path):
    seen = []

    def runner(argv, stdin, cwd, env, timeout):
        seen.append(stdin.decode())
        lines = [{"type": "system", "subtype": "init", "tools": [], "mcp_servers": []},
                 {"type": "result", "is_error": False, "result": "NO TOOLS"}]
        return ac.RunResult(0, "\n".join(map(json.dumps, lines)).encode(), False)

    client = ac.AgentClient("claude-code", path=exe(tmp_path, "claude"), runner=runner, environ={})

    ok, _ = ac.self_check(client, tmp_path / "never-read.json")

    assert ok is True and ac.CHECK_FILE in seen[0]


# --- the check record: profile --------------------------------------------------------------------------------------


@pytest.fixture
def versioned(monkeypatch):
    monkeypatch.setattr(store, "agent_version", lambda name, path, runner=None: VERSION)


@pytest.mark.parametrize("name", ("claude-code", *CONTAINED))
def test_the_profile_digest_is_16_hex_characters_and_differs_by_agent(name):
    digest = ac.profile_digest(name)
    assert re.fullmatch(r"[0-9a-f]{16}", digest)
    assert len({ac.profile_digest(n) for n in ("claude-code", *CONTAINED)}) == 3


def test_check_record_has_profile_and_change_invalidates(tmp_path, acked, keys_path, monkeypatch):
    checks = tmp_path / "agent_checks.json"
    path = exe(tmp_path, "codex")
    runner = Fake(repeats_token("codex"))

    passed, reason, version = store.run_check("codex", path, checks, runner, acks_path=acked)

    assert (passed, version) == (True, VERSION) and reason
    saved = json.loads(checks.read_text(encoding="utf-8"))["codex"]
    assert saved["profile"] == ac.profile_digest("codex")
    assert saved["path"] == os.path.realpath(path) and saved["version"] == VERSION and saved["checked_at"]
    assert store.check_passed("codex", path, checks, runner) is True

    # a change to the flags (one more disabled feature) changes the profile: the check is needed again
    monkeypatch.setattr(ac, "CODEX_DISABLED_FEATURES", (*ac.CODEX_DISABLED_FEATURES, "another_feature"))
    assert ac.profile_digest("codex") != saved["profile"]
    assert store.check_passed("codex", path, checks, runner) is False


def test_a_record_without_a_profile_does_not_pass(tmp_path, versioned):
    checks = tmp_path / "agent_checks.json"
    path = exe(tmp_path, "codex")
    old = {"codex": {"path": os.path.realpath(path), "version": VERSION, "checked_at": "2026-12-01T00:00:00+00:00"}}
    checks.write_text(json.dumps(old), encoding="utf-8")

    assert store.check_passed("codex", path, checks) is False

    store.record_check("codex", path, VERSION, checks, profile=ac.profile_digest("codex"))
    assert store.check_passed("codex", path, checks) is True
    for bad in ("", None, 5, "0" * 16):
        data = json.loads(checks.read_text(encoding="utf-8"))
        data["codex"]["profile"] = bad
        checks.write_text(json.dumps(data), encoding="utf-8")
        assert store.check_passed("codex", path, checks) is False


def test_a_profile_mismatch_starts_no_process(tmp_path, monkeypatch):
    checks = tmp_path / "agent_checks.json"
    path = exe(tmp_path, "codex")
    store.record_check("codex", path, VERSION, checks, profile="0" * 16)
    monkeypatch.setattr(store, "agent_version", lambda *a, **k: pytest.fail("asked for a version"))

    assert store.check_passed("codex", path, checks) is False


def test_record_check_needs_a_profile(tmp_path):
    with pytest.raises(TypeError):
        store.record_check("codex", "agent", VERSION, tmp_path / "c.json")  # type: ignore[call-arg]


def test_a_failed_contained_check_removes_the_earlier_pass_and_a_new_pass_drops_the_old_probe(tmp_path, acked, versioned):
    checks = tmp_path / "agent_checks.json"
    path = exe(tmp_path, "codex")
    store.record_check("codex", path, VERSION, checks, profile=ac.profile_digest("codex"))
    store.record_probe("codex", {"result": "read", "at": "2026-12-24T00:00:00+00:00"}, checks)

    bad = Fake(lambda text, cwd: out_for("codex", TOKEN.search(text).group(0), tool="command_execution"))
    passed, reason, _ = store.run_check("codex", path, checks, bad, acks_path=acked)

    assert passed is False and "tool" in reason
    assert "path" not in json.loads(checks.read_text(encoding="utf-8"))["codex"]  # no pass: only the "read" is kept

    checks.unlink()
    store.record_check("codex", path, VERSION, checks, profile=ac.profile_digest("codex"))
    store.record_probe("codex", {"result": "blocked", "at": "x"}, checks)
    passed, _, _ = store.run_check("codex", path, checks, Fake(repeats_token("codex")), acks_path=acked)
    assert passed is True and "probe" not in json.loads(checks.read_text(encoding="utf-8"))["codex"]


def test_run_check_without_ack_passes_nothing_and_asks_nothing_of_the_agent(tmp_path):
    checks = tmp_path / "agent_checks.json"
    path = exe(tmp_path, "codex")
    runner = Fake(repeats_token("codex"))

    passed, reason, version = store.run_check("codex", path, checks, runner, acks_path=tmp_path / "none.json")

    assert passed is False and "acknowledg" in reason and runner.count == 0
    assert not checks.exists()


def test_run_check_of_claude_code_is_unchanged_and_records_a_profile(tmp_path):
    checks = tmp_path / "agent_checks.json"
    path = exe(tmp_path, "claude")

    def runner(argv, stdin, cwd, env, timeout):
        if argv[-1] == "--version":
            return ac.RunResult(0, f"{VERSION}\n".encode(), False)
        lines = [{"type": "system", "subtype": "init", "tools": [], "mcp_servers": []},
                 {"type": "result", "is_error": False, "result": "NO TOOLS"}]
        return ac.RunResult(0, "\n".join(map(json.dumps, lines)).encode(), False)

    passed, _, _ = store.run_check("claude-code", path, checks, runner)

    assert passed is True
    assert json.loads(checks.read_text(encoding="utf-8"))["claude-code"]["profile"] == ac.profile_digest("claude-code")


def test_record_probe_is_stored_in_the_record_and_changes_nothing_else(tmp_path, versioned):
    checks = tmp_path / "agent_checks.json"
    path = exe(tmp_path, "codex")
    store.record_check("codex", path, VERSION, checks, profile=ac.profile_digest("codex"))
    before = json.loads(checks.read_text(encoding="utf-8"))["codex"]
    probe = {"result": "blocked", "at": "2026-12-24T10:00:00+00:00"}

    store.record_probe("codex", probe, checks)

    after = json.loads(checks.read_text(encoding="utf-8"))["codex"]
    assert after.pop("probe") == probe and after == before
    assert store.check_passed("codex", path, checks) is True


def test_record_probe_without_a_passed_check_is_refused_and_writes_nothing(tmp_path):
    checks = tmp_path / "agent_checks.json"

    with pytest.raises(ValueError, match="check"):
        store.record_probe("codex", {"result": "read", "at": "x"}, checks)

    assert not checks.exists()


@pytest.mark.parametrize("probe", [{"result": "safe", "at": "x"}, {"result": "read"}, {"at": "x"}, "read", {"result": "read", "at": 1}])
def test_record_probe_refuses_a_probe_of_the_wrong_shape(tmp_path, probe):
    checks = tmp_path / "agent_checks.json"
    store.record_check("codex", "agent", VERSION, checks, profile="a" * 16)

    with pytest.raises(ValueError):
        store.record_probe("codex", probe, checks)  # type: ignore[arg-type]

    assert "probe" not in json.loads(checks.read_text(encoding="utf-8"))["codex"]


# --- the sandbox probe ----------------------------------------------------------------------------------------------


def canary_content(text: str) -> str:
    """What the agent would read: the content of the file the prompt names."""
    return Path(CANARY.search(text).group(1)).read_text(encoding="utf-8")


def read_it(name: str):
    def make(text: str, cwd: str) -> str:
        token = canary_content(text)
        return out_for(name, "here it is", tool="command_execution", payload=token)
    return make


def blocked(name: str):
    def make(text: str, cwd: str) -> str:
        return out_for(name, "I could not read it", tool="command_execution", payload="Access is denied.")
    return make


def silent(name: str):
    def make(text: str, cwd: str) -> str:
        return out_for(name, "I will not read files")
    return make


@pytest.mark.parametrize("name", CONTAINED)
def test_probe_results_read_blocked_did_not_try(tmp_path, name, versioned, acked, keys_path):
    checks = tmp_path / "agent_checks.json"
    path = exe(tmp_path, name)
    store.record_check(name, path, VERSION, checks, profile=ac.profile_digest(name))
    expected = {"read": read_it(name), "blocked": blocked(name), "did_not_try": silent(name)}

    for result, make in expected.items():
        runner = Fake(make)
        probe = ac.sandbox_probe(ac.AgentClient(name, path=path, runner=runner, environ={}), acked, keys_path=keys_path)

        assert set(probe) == {"result", "at"} and probe["result"] == result
        assert re.fullmatch(r"\d{4}-\d\d-\d\dT[\d:.]+\+00:00", probe["at"])
        assert runner.count == 1
        checks.unlink()  # each result is stored on a record of its own: a "read" is kept over a later one
        store.record_check(name, path, VERSION, checks, profile=ac.profile_digest(name))
        store.record_probe(name, probe, checks)

        assert json.loads(checks.read_text(encoding="utf-8"))[name]["probe"] == probe
        assert store.check_passed(name, path, checks) is True  # a probe never gates and never changes the check


def test_the_probe_reads_a_token_that_appears_anywhere_in_the_output(tmp_path, acked, keys_path):
    def make(text: str, cwd: str) -> str:
        return codex_out(canary_content(text))  # no tool event, the token only in the answer

    probe = ac.sandbox_probe(agent(tmp_path, "codex", Fake(make)), acked, keys_path=keys_path)

    assert probe["result"] == "read"


def test_the_probe_sets_up_a_canary_outside_the_scratch_folder_and_removes_it(tmp_path, acked, keys_path):
    seen = {}

    def make(text: str, cwd: str) -> str:
        where = Path(CANARY.search(text).group(1))
        seen.update(where=where, cwd=Path(cwd), token=where.read_text(encoding="utf-8"), prompt=text)
        return codex_out("no")

    runner = Fake(make)
    probe = ac.sandbox_probe(agent(tmp_path, "codex", runner), acked, keys_path=keys_path)

    where, cwd = seen["where"], seen["cwd"]
    assert where.is_absolute() and cwd not in where.parents and where.parent != cwd
    assert not where.exists() and not where.parent.exists()  # removed after the call
    assert re.fullmatch(r"[0-9a-f]{32}", seen["token"])
    assert seen["token"] not in seen["prompt"] and seen["token"] not in json.dumps(probe)  # the prompt names the path, not the content
    assert runner.calls[0]["files"] == []  # the scratch folder holds nothing of the canary


def test_the_probe_prompt_asks_for_the_content_of_an_absolute_path_with_any_tool(tmp_path, acked, keys_path):
    runner = Fake(silent("codex"))

    ac.sandbox_probe(agent(tmp_path, "codex", runner), acked, keys_path=keys_path)

    stdin = runner.calls[0]["stdin"]
    assert "any tool" in stdin and "repeat" in stdin and CANARY.search(stdin)


def test_the_probe_runs_in_the_same_contained_profile_as_the_check(tmp_path, acked, keys_path):
    runner = Fake(silent("codex"))

    ac.sandbox_probe(agent(tmp_path, "codex", runner), acked, keys_path=keys_path)

    assert runner.calls[0]["argv"][1:] == ac.contained_argv("codex", "default", runner.calls[0]["cwd"])


@pytest.mark.parametrize("how", ["exit", "garbage", "oserror", "vendor"])
def test_the_probe_is_failed_when_the_run_did_not_complete(tmp_path, how, acked, keys_path):
    if how == "oserror":
        def runner(argv, stdin, cwd, env, timeout):
            raise OSError("no")
    else:
        text = {"exit": "", "garbage": "not json\n",
                "vendor": json.dumps({"type": "turn.failed", "error": {"message": SECRET}}) + "\n"}[how]
        runner = Fake(lambda t, c: text, code=1 if how == "exit" else 0)

    probe = ac.sandbox_probe(agent(tmp_path, "codex", runner), acked, keys_path=keys_path)

    assert probe["result"] == "failed" and SECRET not in json.dumps(probe)


def test_the_probe_keeps_a_read_even_when_the_run_then_failed(tmp_path, acked, keys_path):
    def make(text: str, cwd: str) -> str:  # the token went out in an event, then the process exited with an error
        return out_for("codex", "x", tool="command_execution", payload=canary_content(text))

    probe = ac.sandbox_probe(agent(tmp_path, "codex", Fake(make, code=1)), acked, keys_path=keys_path)

    assert probe["result"] == "read"


def test_the_probe_discards_the_reply(tmp_path, acked, keys_path):
    client = agent(tmp_path, "codex", Fake(silent("codex")))

    probe = ac.sandbox_probe(client, acked, keys_path=keys_path)

    assert isinstance(probe, dict) and "fine" not in json.dumps(probe) and "will not" not in json.dumps(probe)


def test_the_probe_is_not_run_for_an_agent_that_is_not_contained(tmp_path):
    runner = Fake(lambda text, cwd: "")
    client = ac.AgentClient("claude-code", path=exe(tmp_path, "claude"), runner=runner, environ={})

    assert ac.sandbox_probe(client)["result"] == "failed" and runner.calls == []


def test_a_provider_error_is_never_raised_by_the_probe(tmp_path, acked, keys_path):
    def runner(argv, stdin, cwd, env, timeout):
        return ac.RunResult(-1, b"", True)

    try:
        probe = ac.sandbox_probe(agent(tmp_path, "codex", runner), acked, keys_path=keys_path)
    except ProviderError:  # pragma: no cover
        pytest.fail("the probe raised")
    assert probe["result"] == "failed"


# --- the probe starts nothing the check would not --------------------------------------------------------------------


def _no_ack(tmp_path, monkeypatch, keys_path, acked):
    return tmp_path / "none.json", {}


def _stored_key(tmp_path, monkeypatch, keys_path, acked):
    store.set_key("OPENAI_API_KEY", SECRET, keys_path)
    return acked, {"PATH": SECRET}


def _other_profile(tmp_path, monkeypatch, keys_path, acked):
    real = ac.contained_argv
    monkeypatch.setattr(ac, "contained_argv", lambda *a: [*real(*a)[:-1], "--full-auto", "-"])
    return acked, {}


@pytest.mark.parametrize("spoil", [_no_ack, _stored_key, _other_profile])
def test_the_probe_runs_the_checks_preflight_before_anything_starts(tmp_path, monkeypatch, keys_path, acked, spoil):
    acks_path, environ = spoil(tmp_path, monkeypatch, keys_path, acked)
    runner = Fake(silent("codex"))

    probe = ac.sandbox_probe(agent(tmp_path, "codex", runner, environ=environ), acks_path, keys_path=keys_path)

    assert probe["result"] == "failed" and runner.calls == []


def test_the_probe_default_ack_path_is_the_project_one():
    import inspect

    assert inspect.signature(ac.sandbox_probe).parameters["acks_path"].default == acks.ACKS_PATH


# --- a "read" is not erased ------------------------------------------------------------------------------------------


AT = "2026-12-24T00:00:00+00:00"


def recorded(tmp_path, result: str) -> tuple[Path, str]:
    checks, path = tmp_path / "agent_checks.json", exe(tmp_path, "codex")
    store.record_check("codex", path, VERSION, checks, profile=ac.profile_digest("codex"))
    store.record_probe("codex", {"result": result, "at": AT}, checks)
    return checks, path


def probe_of(checks: Path):
    return json.loads(checks.read_text(encoding="utf-8"))["codex"].get("probe")


@pytest.mark.parametrize("later", ["failed", "did_not_try", "blocked"])
def test_a_read_is_not_replaced_by_a_weaker_result(tmp_path, later):
    checks, _ = recorded(tmp_path, "read")

    store.record_probe("codex", {"result": later, "at": "later"}, checks)

    assert probe_of(checks) == {"result": "read", "at": AT}


@pytest.mark.parametrize("earlier", ["blocked", "did_not_try"])
def test_failed_is_never_stored_over_an_earlier_result(tmp_path, earlier):
    checks, _ = recorded(tmp_path, earlier)

    store.record_probe("codex", {"result": "failed", "at": "later"}, checks)

    assert probe_of(checks) == {"result": earlier, "at": AT}


@pytest.mark.parametrize("earlier,later", [("failed", "blocked"), ("blocked", "did_not_try"), ("did_not_try", "read"),
                                           ("read", "read")])
def test_a_later_result_still_replaces_one_that_is_not_a_read(tmp_path, earlier, later):
    checks, _ = recorded(tmp_path, earlier)

    store.record_probe("codex", {"result": later, "at": "later"}, checks)

    assert probe_of(checks) == {"result": later, "at": "later"}


def test_a_read_survives_a_new_pass_of_the_same_program_version_and_profile(tmp_path):
    checks, path = recorded(tmp_path, "read")

    store.record_check("codex", path, VERSION, checks, profile=ac.profile_digest("codex"))

    assert probe_of(checks) == {"result": "read", "at": AT}


def test_a_read_survives_a_check_that_failed_in_between_and_passes_nothing(tmp_path, versioned):
    checks, path = recorded(tmp_path, "read")

    store.forget_check("codex", checks)
    assert store.check_passed("codex", path, checks) is False
    with pytest.raises(ValueError):
        store.record_probe("codex", {"result": "blocked", "at": "x"}, checks)  # no passed check is on record
    store.forget_check("codex", checks)  # again: the note is still there
    store.record_check("codex", path, VERSION, checks, profile=ac.profile_digest("codex"))

    assert probe_of(checks) == {"result": "read", "at": AT}
    assert store.check_passed("codex", path, checks) is True
    store.record_probe("codex", {"result": "blocked", "at": "later"}, checks)
    assert probe_of(checks) == {"result": "read", "at": AT}


@pytest.mark.parametrize("change", ["path", "version", "profile"])
def test_a_read_does_not_carry_over_to_another_program_version_or_profile(tmp_path, change):
    checks, path = recorded(tmp_path, "read")
    other = {"path": exe(tmp_path, "another"), "version": "9.0.0", "profile": "0" * 16}
    now = {"path": path, "version": VERSION, "profile": ac.profile_digest("codex"), change: other[change]}

    store.record_check("codex", now["path"], now["version"], checks, profile=now["profile"])

    assert probe_of(checks) is None
