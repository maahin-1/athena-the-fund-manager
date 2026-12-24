"""The router's gate for the contained coding agents (Codex, Gemini CLI): when one may be sent a prompt.

Offline: temporary paths, fake executables, a fake runner and a fake post. No agent is started and no model is asked; an
autouse guard fails the test if a real process, request or name lookup is reached."""
from __future__ import annotations

import inspect
import json
import os
import socket
import subprocess

import pytest
import requests

from athena.contracts import AthenaError
from athena.llm import acks, envelope, picks, store
from athena.llm import router as routing
from athena.llm.agent_client import AgentClient, RunResult, profile_digest
from athena.llm.budget import Meter
from athena.llm.cache import ReplyCache
from athena.llm.router import TIERS, PickUnusable, build_router
from athena.llm.store import ModelSettings, Pick
from llm_fakes import FakeResponse

ALL_KEYS = {"NVIDIA_API_KEY": "k1-nvidia-key", "OPENROUTER_API_KEY": "k2-openrouter-key", "OPENAI_API_KEY": "k3-openai-key"}
CONTAINED = ("codex", "gemini-cli")
LABELS = {"codex": "Codex", "gemini-cli": "Gemini CLI"}
VERSION = "9.9.9 (fake)"
PRIVATE_REASON = "{label} can use tools Athena cannot switch off, so broker data is not sent to it"
OFF_REASON = "{label} is switched off"
ACK_REASON = "{label}'s warning has not been accepted in Connections"
FOUND_REASON = "{label} was not found on this computer"
CHECK_REASON = "{label} has not passed its check for this program, version and settings (`athena models check`)"
ROLES = ("specialist", "judge", "chat")
OTHER_ROLES = ("resolver", "reader", "reader_retry", "something_else")


@pytest.fixture(autouse=True)
def nothing_real_is_reached(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("a test reached a real process, request or name lookup")

    monkeypatch.setattr(requests, "post", refuse)
    monkeypatch.setattr(requests.Session, "send", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setattr(routing, "run_process", refuse)
    monkeypatch.setattr(subprocess, "Popen", refuse)


class Post:
    """A provider post that answers ``content``."""

    def __init__(self, content="from a provider"):
        self.content, self.calls = content, []

    def __call__(self, url, **kwargs):
        self.calls.append({"url": url, **kwargs})
        return FakeResponse(200, self.content)


class Runner:
    """A fake agent process. ``--version`` is answered with ``version``; a prompt with a reply, after ``tool`` if given."""

    def __init__(self, version=VERSION, tool=""):
        self.version, self.tool = version, tool
        self.calls: list[list[str]] = []

    @property
    def prompts(self) -> list[list[str]]:
        return [argv for argv in self.calls if argv[-1] != "--version"]

    def __call__(self, argv, stdin, cwd, env, timeout):
        self.calls.append(argv)
        if argv[-1] == "--version":
            return RunResult(0, f"{self.version}\n".encode(), False)
        if "exec" in argv:  # codex
            items = [{"id": "c", "type": self.tool}] if self.tool else []
            items.append({"id": "m", "type": "agent_message", "text": "from the agent"})
            events = [{"type": "thread.started"}, *({"type": "item.completed", "item": item} for item in items), {"type": "turn.completed"}]
        elif "--admin-policy" in argv:  # gemini
            events = [{"type": "init"}, {"type": "message", "role": "assistant", "content": "from the agent"}, {"type": "result", "status": "success"}]
        else:  # claude-code
            events = [{"type": "system", "subtype": "init", "tools": [], "mcp_servers": []}, {"type": "result", "is_error": False, "result": "from claude"}]
        return RunResult(0, "\n".join(map(json.dumps, events)).encode(), False)


@pytest.fixture
def paths(tmp_path):
    folder = tmp_path / ".athena"
    return {"settings_path": folder / "models.json", "keys_path": folder / "keys.json", "checks_path": folder / "agent_checks.json",
            "acks_path": folder / "agent_acks.json"}


@pytest.fixture
def executables(monkeypatch, tmp_path):
    """A file standing for each agent, found as if it were on PATH."""
    found = {}
    for name in ("claude-code", *CONTAINED):
        found[name] = tmp_path / f"{name}.exe"
        found[name].write_bytes(b"")
    monkeypatch.setattr(routing, "find_agent", lambda name, path=None: str(found[name]) if name in found else None)
    return found


@pytest.fixture
def ready(executables, paths):
    """Every agent has a passed check, and each contained one an acknowledgement. Being switched on is the settings' part."""
    for name, executable in executables.items():
        store.record_check(name, str(executable), VERSION, paths["checks_path"], profile=profile_digest(name))
    for name in CONTAINED:
        acks.record_ack(name, acks.ACK_VERSIONS[name], paths["acks_path"])
    return executables


@pytest.fixture
def build(tmp_path, paths):
    def make(picked=None, enabled=None, agent=None, environ=None, judge_other_family=False, **options):
        enabled = dict.fromkeys(CONTAINED, True) if enabled is None else enabled
        store.save_settings(ModelSettings(enabled, (), agent, judge_other_family, picks=dict(picked or {})), paths["settings_path"])
        options = {**paths, "health_path": None, "agent_runner": Runner(), "post": Post(), **options}
        return build_router(env_file=tmp_path / "no-settings-file", environ=ALL_KEYS if environ is None else environ, **options)

    return make


def usual(role):
    return [f"{provider}:{model}" for provider, model in TIERS[routing.ROLE_TIERS[role]]]


def agent_names(chain) -> list[str]:
    return [name for name in chain.names if name.split(":", 1)[0] in ("claude-code", *CONTAINED)]


# --- a usable pick ---


@pytest.mark.parametrize("name", CONTAINED)
@pytest.mark.parametrize("role", ROLES)
def test_a_ready_contained_pick_leads_its_role_and_answers(build, ready, name, role):
    runner = Runner()
    router = build({role: Pick(name, "default", True)}, agent_runner=runner)

    client = router.client_for(role)

    assert isinstance(client.clients[0], AgentClient)
    assert client.names == [f"{name}:default", *usual(role)]
    assert runner.prompts == []  # building asks nothing
    assert client.complete("s", "u") == "from the agent"
    assert len(runner.prompts) == 1 and client.last_source == f"{name}:default"


def test_a_picked_model_reaches_the_command(build, ready):
    runner = Runner()

    build({"specialist": Pick("codex", "gpt-5.4", False)}, agent_runner=runner).client_for("specialist").complete("s", "u")

    argv = runner.prompts[0]
    assert argv[argv.index("-m") + 1] == "gpt-5.4" and str(ready["codex"]) in argv


# --- each missing condition refuses, with a fixed reason, and starts nothing ---


def _switched_off(paths, name, executables):
    return {"enabled": {}}


def _switched_off_explicitly(paths, name, executables):
    return {"enabled": {name: False}}


def _no_ack(paths, name, executables):
    paths["acks_path"].unlink()


def _old_ack(paths, name, executables):
    paths["acks_path"].write_text(json.dumps({name: {"version": f"{name}-2000-01-01"}}), encoding="utf-8")


def _unreadable_acks(paths, name, executables):
    paths["acks_path"].write_text("{ not json", encoding="utf-8")


def _acks_is_a_folder(paths, name, executables):
    paths["acks_path"].unlink()
    paths["acks_path"].mkdir()


def _no_acks_path(paths, name, executables):
    return {"acks_path": None}


def _no_check(paths, name, executables):
    store.forget_check(name, paths["checks_path"])


def _unreadable_checks(paths, name, executables):
    paths["checks_path"].write_text("{ not json", encoding="utf-8")


def _no_checks_path(paths, name, executables):
    return {"checks_path": None}


def _other_profile(paths, name, executables):
    store.record_check(name, str(executables[name]), VERSION, paths["checks_path"], profile="0" * 16)


def _other_program(paths, name, executables):
    other = executables[name].with_name("another.exe")
    other.write_bytes(b"")
    store.record_check(name, str(other), VERSION, paths["checks_path"], profile=profile_digest(name))


@pytest.mark.parametrize("name", CONTAINED)
@pytest.mark.parametrize("spoil,reason", [
    (_switched_off, OFF_REASON),
    (_switched_off_explicitly, OFF_REASON),
    (_no_ack, ACK_REASON),
    (_old_ack, ACK_REASON),
    (_unreadable_acks, ACK_REASON),
    (_acks_is_a_folder, ACK_REASON),
    (_no_acks_path, ACK_REASON),
    (_no_check, CHECK_REASON),
    (_unreadable_checks, CHECK_REASON),
    (_no_checks_path, CHECK_REASON),
    (_other_profile, CHECK_REASON),
    (_other_program, CHECK_REASON),
], ids=lambda value: value.__name__.lstrip("_") if callable(value) else "")
def test_codex_pick_needs_enable_check_and_ack(build, ready, paths, name, spoil, reason):
    changed = spoil(paths, name, ready) or {}
    runner = Runner()
    reason = reason.format(label=LABELS[name])

    with_fallback = build({"specialist": Pick(name, "default", True)}, agent_runner=runner, **changed).client_for("specialist")
    assert with_fallback.names == usual("specialist")

    alone = build({"specialist": Pick(name, "default", False)}, agent_runner=runner, **changed)
    with pytest.raises(PickUnusable) as caught:
        alone.client_for("specialist")

    assert str(caught.value) == f"Your specialist pick is not usable: {reason}. Pick another model or turn fallback on."
    assert runner.calls == []  # a refusal starts no process


@pytest.mark.parametrize("name", CONTAINED)
def test_a_contained_agent_that_is_not_found_is_refused(build, ready, monkeypatch, name):
    monkeypatch.setattr(routing, "find_agent", lambda agent, path=None: None)
    runner = Runner()

    with pytest.raises(PickUnusable, match=FOUND_REASON.format(label=LABELS[name])):
        build({"chat": Pick(name, "default", False)}, agent_runner=runner).client_for("chat")

    assert runner.calls == []


@pytest.mark.parametrize("name", CONTAINED)
def test_another_version_is_refused_and_no_prompt_is_sent(build, ready, name):
    runner = Runner(version="10.0.0 (newer)")

    with pytest.raises(PickUnusable, match="has not passed its check"):
        build({"judge": Pick(name, "default", False)}, agent_runner=runner).client_for("judge")

    assert runner.calls and runner.prompts == []  # only --version was asked


def test_a_refused_pick_does_not_make_the_agent_the_only_route(build, ready, paths):
    paths["acks_path"].unlink()
    runner = Runner()

    with pytest.raises(AthenaError, match="no LLM provider key"):
        build({"specialist": Pick("codex", "default", True)}, environ={}, agent_runner=runner)

    assert runner.calls == []


def test_the_acks_path_defaults_to_the_stored_acknowledgements():
    assert inspect.signature(build_router).parameters["acks_path"].default == acks.ACKS_PATH


# --- the gate again, just before each prompt: the router may have been built long ago ---


def _switch_off(paths, name, executables):
    store.save_settings(ModelSettings({name: False}, (), None, False, picks={"specialist": Pick(name, "default", True)}),
                        paths["settings_path"])


def _settings_gone(paths, name, executables):
    paths["settings_path"].unlink()


def _withdraw(paths, name, executables):
    acks.forget_ack(name, paths["acks_path"])


@pytest.mark.parametrize("name", CONTAINED)
@pytest.mark.parametrize("spoil,reason", [
    (_switch_off, OFF_REASON),
    (_settings_gone, OFF_REASON),
    (_withdraw, ACK_REASON),
    (_old_ack, ACK_REASON),
    (_unreadable_acks, ACK_REASON),
    (_no_check, CHECK_REASON),
    (_unreadable_checks, CHECK_REASON),
    (_other_profile, CHECK_REASON),
    (_other_program, CHECK_REASON),
], ids=lambda value: value.__name__.lstrip("_") if callable(value) else "")
def test_a_change_after_the_router_was_built_stops_the_next_prompt(build, ready, paths, name, spoil, reason):
    runner = Runner()
    client = build({"specialist": Pick(name, "default", True)}, agent_runner=runner).client_for("specialist")
    spoil(paths, name, ready)
    runner.calls.clear()

    assert client.complete("s", "u") == "from a provider"

    assert runner.calls == []  # the agent is not started at all
    assert client.last_failures[0][0] == f"{name}:default"
    assert reason.format(label=LABELS[name]) in client.last_failures[0][1]
    assert all(not a["model"].startswith(name) for a in client.last_attempts)  # nothing was asked of it


def test_a_refusal_at_the_gate_gives_no_reply_without_fallback_and_is_not_remembered(build, ready, paths, tmp_path):
    runner = Runner()
    health = tmp_path / "health.json"
    client = build({"specialist": Pick("codex", "default", False)}, agent_runner=runner, health_path=health).client_for("specialist")
    acks.forget_ack("codex", paths["acks_path"])
    runner.calls.clear()

    with pytest.raises(AthenaError, match="warning has not been accepted in Connections, so nothing was sent"):
        client.complete("s", "u")
    assert runner.calls == [] and client.last_attempts == []  # not counted against the ceiling

    acks.record_ack("codex", acks.ACK_VERSIONS["codex"], paths["acks_path"])
    assert client.complete("s", "u") == "from the agent"  # accepted again: it was not marked unusable for hours


def test_the_version_is_asked_again_only_when_the_program_has_changed(build, ready):
    runner = Runner()
    client = build({"specialist": Pick("codex", "default", False)}, agent_runner=runner).client_for("specialist")
    runner.calls.clear()

    client.complete("s", "one")
    client.complete("s", "two")
    assert len(runner.prompts) == 2 and len(runner.calls) == 3  # one --version for both

    runner.version = "10.0.0 (upgraded)"
    stat = ready["codex"].stat()
    os.utime(ready["codex"], ns=(stat.st_atime_ns, stat.st_mtime_ns + 5_000_000_000))
    with pytest.raises(AthenaError, match="has not passed its check"):
        client.complete("s", "three")
    assert len(runner.prompts) == 2


def test_the_gate_fails_closed_when_it_cannot_be_judged(build, ready, monkeypatch):
    runner = Runner()
    client = build({"specialist": Pick("codex", "default", False)}, agent_runner=runner).client_for("specialist")

    def broken(*args, **kwargs):
        raise RuntimeError("C:/secret/path")

    monkeypatch.setattr(routing, "check_passed", broken)
    runner.calls.clear()

    with pytest.raises(AthenaError, match="nothing was sent") as caught:
        client.complete("s", "u")
    assert runner.calls == [] and "secret" not in str(caught.value)


# --- picks only: never the tiers, the background roles or the chosen agent ---


@pytest.mark.parametrize("name", CONTAINED)
def test_contained_never_leads_tiers_or_background(build, ready, name, caplog):
    runner = Runner()
    router = build(agent=name, agent_runner=runner)

    for role in (*ROLES, *OTHER_ROLES):
        assert agent_names(router.client_for(role)) == []
    assert runner.calls == []
    assert "does not lead every role" in caplog.text


@pytest.mark.parametrize("name", CONTAINED)
def test_a_chosen_contained_agent_is_no_route_without_a_key(build, ready, name):
    runner = Runner()

    with pytest.raises(AthenaError, match="no LLM provider key"):
        build(agent=name, environ={}, agent_runner=runner)

    assert runner.calls == []


@pytest.mark.parametrize("name", CONTAINED)
def test_a_chosen_contained_agent_does_not_make_its_pick_usable(build, ready, paths, name):
    paths["acks_path"].unlink()

    with pytest.raises(PickUnusable, match="warning has not been accepted"):
        build({"specialist": Pick(name, "default", False)}, agent=name).client_for("specialist")


def test_a_contained_pick_serves_its_role_only(build, ready):
    router = build({"specialist": Pick("codex", "default", True)}, agent="claude-code",
                   enabled={"claude-code": True, "codex": True})

    assert agent_names(router.client_for("specialist")) == ["codex:default", "claude-code:default"]  # pick, then the usual chain
    assert agent_names(router.client_for("chat")) == ["claude-code:default"]
    for role in OTHER_ROLES:
        assert agent_names(router.client_for(role)) == []


def test_with_no_key_a_contained_pick_serves_no_other_role(build, ready):
    router = build({"specialist": Pick("codex", "default", True)}, environ={})

    assert router.client_for("specialist").names == ["codex:default"]
    for role in ("chat", "judge", *OTHER_ROLES):
        with pytest.raises(AthenaError, match="no models configured"):
            router.client_for(role)


# --- private (broker data) requests ---


@pytest.mark.parametrize("name", CONTAINED)
@pytest.mark.parametrize("role", ROLES)
def test_contained_excluded_from_private(build, ready, name, role):
    runner, post = Runner(), Post()
    router = build({role: Pick(name, "default", True)}, private=True, agent_runner=runner, post=post)

    chain = router.client_for(role)
    assert agent_names(chain) == [] and chain.names  # the usual private-eligible chain
    assert chain.complete("s", "broker data") == "from a provider"

    with pytest.raises(PickUnusable) as caught:
        build({role: Pick(name, "default", False)}, private=True, agent_runner=runner).client_for(role)

    assert PRIVATE_REASON.format(label=LABELS[name]) in str(caught.value)
    assert runner.calls == []  # not even --version


def test_a_private_request_with_a_contained_pick_and_no_key_asks_no_agent(build, ready):
    runner = Runner()

    with pytest.raises(AthenaError, match="no LLM provider key"):
        build({"chat": Pick("codex", "default", True)}, private=True, environ={}, agent_runner=runner)

    assert runner.calls == []


# --- the judge, fallback, the cache and the models-used line ---


def test_gemini_judge_counts_as_other_family_than_claude(build, ready):
    router = build({"judge": Pick("gemini-cli", "default", True)}, judge_other_family=True)

    judge, choice = router.judge_client("claude-code:default")

    assert choice == "other" and judge.names[0] == "gemini-cli:default"
    assert routing.family_of("gemini-cli:default") == "google" and routing.family_of("claude-code:default") == "anthropic"
    assert routing.family_of("codex:default") == "openai"


def test_tools_present_marks_degraded_and_falls_back(build, ready, tmp_path):
    runner, post = Runner(tool="command_execution"), Post()
    picked = {"specialist": Pick("codex", "default", True)}
    health = tmp_path / "health.json"
    client = build(picked, agent_runner=runner, post=post, health_path=health).client_for("specialist")

    assert client.complete("s", "u") == "from a provider"
    assert client.last_attempts[0]["outcome"] == "tools_present" and len(runner.prompts) == 1

    assert client.complete("s", "again") == "from a provider"
    later = build(picked, agent_runner=runner, post=post, health_path=health).client_for("specialist")
    assert later.complete("s", "a third") == "from a provider"
    assert len(runner.prompts) == 1  # the model is skipped, by this router and by a later one


def test_tools_present_with_fallback_off_gives_no_reply(build, ready):
    client = build({"specialist": Pick("codex", "default", False)}, agent_runner=Runner(tool="command_execution")).client_for("specialist")

    with pytest.raises(AthenaError, match="used a tool"):
        client.complete("s", "u")


def test_a_cached_reply_is_not_served_after_the_acknowledgement_is_withdrawn(build, ready, paths, tmp_path):
    cache = ReplyCache(tmp_path / "cache.sqlite")
    picked = {"specialist": Pick("codex", "default", True)}
    assert build(picked, cache=cache).client_for("specialist").complete("s", "u") == "from the agent"

    acks.forget_ack("codex", paths["acks_path"])

    assert build(picked, cache=cache).client_for("specialist").complete("s", "u") == "from a provider"


def test_models_used_marks_contained(build, ready, tmp_path):
    meter = Meter(tmp_path / "u.jsonl", tmp_path / "b.json")
    router = build({"specialist": Pick("codex", "default", False), "judge": Pick("gemini-cli", "default", False),
                    "chat": Pick("openrouter", "x", False)}, meter=meter, cache=ReplyCache(tmp_path / "cache.sqlite"))

    with envelope.record_run() as recorder:
        router.client_for("specialist").complete("s", "u")
        router.client_for("specialist").complete("s", "u")  # from the cache: still Codex's words
        router.client_for("judge").complete("s", "u")
        router.client_for("chat").complete("s", "u")

    rows = {row["role"]: row for row in picks.models_used(recorder.calls)}
    assert rows["specialist"]["contained"] is True and rows["judge"]["contained"] is True
    assert "contained" not in rows["chat"]
    attempt = recorder.calls[0]["attempts"][0]
    assert (attempt["contained"], attempt["sandbox"], attempt["tools_observed"]) == (True, "read-only", [])


@pytest.mark.parametrize("answered,contained", [
    ("codex:default", True), ("cache (gemini-cli:pro)", True), ("claude-code:default", False),
    ("openrouter:openai/codex", False), ("custom:codex:m", False),
])
def test_models_used_marks_by_the_route_that_answered(answered, contained):
    row = picks.models_used([{"role": "chat", "asked": "codex:default", "outcome": "answered", "responding_model": answered}])[0]

    assert row.get("contained", False) is contained


def test_an_unanswered_contained_request_is_not_marked():
    row = picks.models_used([{"role": "chat", "asked": "codex:default", "outcome": "failed", "responding_model": "unknown"}])[0]

    assert "contained" not in row
