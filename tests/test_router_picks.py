"""A model the owner picked leads its role, and every run records which role asked which model (design 3.8 and 3.9).

Offline: temporary paths, fake posts, a fake runner and an injected resolver. No socket is opened and no model is asked;
an autouse guard fails the test if a real post or a real name lookup is reached."""
from __future__ import annotations

import json
import socket

import pytest
import requests

from athena.contracts import AllSourcesFailed, AthenaError
from athena.llm import envelope
from athena.llm import router as routing
from athena.llm import store
from athena.llm.agent_client import AgentClient, RunResult, profile_digest
from athena.llm.budget import BudgetExceeded, Meter, MeteredLLM
from athena.llm.cache import CachedLLM, ReplyCache
from athena.llm.cache import key as cache_key
from athena.llm.client import OpenAICompatibleClient
from athena.llm.custom import CustomConnection
from athena.llm.router import OTHER_FAMILY_TIERS, TIERS, PickUnusable, build_router
from athena.llm.store import ModelSettings, Pick
from llm_fakes import FakeResponse

ALL_KEYS = {"NVIDIA_API_KEY": "k1-nvidia-key", "OPENROUTER_API_KEY": "k2-openrouter-key", "OPENAI_API_KEY": "k3-openai-key"}
PUBLIC = lambda host: ["93.184.216.34"]  # noqa: E731  an address that is global
LOOPBACK = lambda host: ["127.0.0.1"]  # noqa: E731
PRIVATE = lambda host: ["10.0.0.5"]  # noqa: E731
REMOTE = CustomConnection("remote", "A remote API", "https://api.example.com/v1", ("m1", "m2"))
LOCAL = CustomConnection("local", "Ollama here", "http://127.0.0.1:11434/v1", ("llama3",))
VERSION = "9.9.9 (fake)"


@pytest.fixture(autouse=True)
def nothing_reaches_the_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("a test reached the network or a name lookup unfaked")

    monkeypatch.setattr(requests, "post", refuse)
    monkeypatch.setattr(requests.Session, "post", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)


class Post:
    """A post that answers ``content`` and keeps what it was sent. It takes any keyword, as the guarded post adds one."""

    def __init__(self, content="fresh", status=200):
        self.content, self.status, self.calls = content, status, []

    def __call__(self, url, **kwargs):
        self.calls.append({"url": url, **kwargs})
        return FakeResponse(self.status, self.content)


@pytest.fixture
def paths(tmp_path):
    return {"settings_path": tmp_path / ".athena" / "models.json", "keys_path": tmp_path / ".athena" / "keys.json",
            "checks_path": tmp_path / ".athena" / "agent_checks.json"}


@pytest.fixture
def build(tmp_path, paths):
    def make(picks=None, custom=(), environ=None, agent=None, enabled=None, judge_other_family=False, **options):
        store.save_settings(ModelSettings(enabled or {}, (), agent, judge_other_family, picks=dict(picks or {}), custom=tuple(custom)), paths["settings_path"])
        options = {**paths, "health_path": None, "resolver": PUBLIC, **options}
        return build_router(env_file=tmp_path / "no-settings-file", environ=ALL_KEYS if environ is None else environ, **options)

    return make


@pytest.fixture
def unchecked(monkeypatch, tmp_path):
    executable = tmp_path / "agent.py"
    executable.write_text("", encoding="utf-8")
    monkeypatch.setattr(routing, "find_agent", lambda name, path=None: str(executable))
    monkeypatch.setattr(store, "agent_version", lambda name, path, runner=None: VERSION)
    return executable


@pytest.fixture
def installed(unchecked, paths):
    store.record_check("claude-code", str(unchecked), VERSION, paths["checks_path"], profile=profile_digest("claude-code"))
    return unchecked


def usual(role):
    return [f"{provider}:{model}" for provider, model in TIERS[routing.ROLE_TIERS[role]]]


def agent_runner(started=None):
    events = ({"type": "system", "subtype": "init", "tools": [], "mcp_servers": []}, {"type": "result", "is_error": False, "result": "from the agent"})

    def run(argv, stdin, cwd, env, timeout):
        if started is not None:
            started.append(argv)
        return RunResult(0, "\n".join(map(json.dumps, events)).encode(), False)

    return run


# --- the chain a pick makes ---

def test_specialist_pick_leads_the_specialist_chain(build):
    router = build({"specialist": Pick("openrouter", "anthropic/x")})

    assert router.client_for("specialist").names == ["openrouter:anthropic/x", *usual("specialist")]
    assert router.client_for("judge").names == usual("judge")  # a role with no pick is as before


def test_a_pick_already_in_the_tier_is_not_asked_twice(build):
    member = "nvidia/nemotron-3-ultra-550b-a55b"
    names = build({"specialist": Pick("nvidia", member)}).client_for("specialist").names

    assert names[0] == f"nvidia:{member}"
    assert len(names) == len(set(names)) == len(usual("specialist"))


def test_fallback_off_is_pick_alone(build):
    assert build({"chat": Pick("openrouter", "x", False)}).client_for("chat").names == ["openrouter:x"]


def test_the_pick_is_built_with_the_provider_own_key_and_options(build):
    client = build({"specialist": Pick("openai", "gpt-5.4", False)}).client_for("specialist").clients[0]

    assert (client._api_key, client.token_param, client.send_temperature) == (ALL_KEYS["OPENAI_API_KEY"], "max_completion_tokens", False)


def test_unusable_pick_with_fallback_off_raises_with_message(build):
    router = build({"judge": Pick("openai", "gpt-5.4", False)}, environ={"OPENROUTER_API_KEY": "k"})

    with pytest.raises(PickUnusable) as caught:
        router.client_for("judge")

    text = str(caught.value)
    assert text.startswith("Your judge pick is not usable: ") and text.endswith(". Pick another model or turn fallback on.")
    assert isinstance(caught.value, AthenaError)
    assert router.client_for("specialist")  # the other roles still work


def test_unusable_pick_with_fallback_on_uses_the_usual_chain(build):
    router = build({"judge": Pick("openai", "gpt-5.4", True)}, environ={"OPENROUTER_API_KEY": "k"})

    assert router.client_for("judge").names == [n for n in usual("judge") if n.startswith("openrouter:")]


def test_a_switched_off_provider_makes_its_pick_unusable(build):
    router = build({"specialist": Pick("openai", "gpt-5.4", False)}, enabled={"openai": False})

    with pytest.raises(PickUnusable, match="OpenAI"):
        router.client_for("specialist")


@pytest.mark.parametrize("agent,checked", [("claude-code", False), (None, True)], ids=["no-passed-check", "not-chosen"])
def test_claude_code_pick_needs_passed_check(build, unchecked, paths, agent, checked):
    if checked:
        store.record_check("claude-code", str(unchecked), VERSION, paths["checks_path"], profile=profile_digest("claude-code"))
    kept = {"claude-code": True}

    ignored = build({"specialist": Pick("claude-code", "sonnet", True)}, agent=agent, enabled=kept).client_for("specialist")
    assert not any(name.startswith("claude-code:") for name in ignored.names) and ignored.names == usual("specialist")

    with pytest.raises(PickUnusable, match="Claude Code"):
        build({"specialist": Pick("claude-code", "sonnet", False)}, agent=agent, enabled=kept).client_for("specialist")


def test_claude_code_pick_passes_model_flag(build, installed):
    started = []
    router = build({"specialist": Pick("claude-code", "sonnet", False)}, agent="claude-code", enabled={"claude-code": True}, agent_runner=agent_runner(started))

    client = router.client_for("specialist")

    assert isinstance(client.clients[0], AgentClient) and client.names == ["claude-code:sonnet"]
    assert client.complete("s", "u") == "from the agent"
    assert started[-1][-2:] == ["--model", "sonnet"] and str(installed) in started[-1]


def test_pick_wins_over_chosen_agent_for_its_role_only(build, installed):
    router = build({"specialist": Pick("openrouter", "x")}, agent="claude-code", enabled={"claude-code": True}, agent_runner=agent_runner())

    assert router.client_for("specialist").names[0] == "openrouter:x"
    assert router.client_for("chat").names[0] == "claude-code:default"
    assert router.client_for("judge").names[0] == "claude-code:default"


def test_a_pick_can_be_the_only_route(build):
    router = build({"specialist": Pick("custom:local", "llama3", False)}, custom=[LOCAL], environ={}, resolver=LOOPBACK)

    assert router.client_for("specialist").names == ["custom:local:llama3"]


# --- the cache, the meter and the envelope ---

def test_cached_reply_of_another_model_is_not_served_for_a_pick(build, tmp_path):
    cache = ReplyCache(tmp_path / "cache.sqlite")
    cache.put(cache_key("mid", "s", "u"), "openrouter:old", "old")
    post = Post("fresh")

    plain = build(cache=cache, post=post).client_for("specialist")
    assert plain.complete("s", "u") == "old" and post.calls == []  # the control: with no pick the primed reply is served

    picked = build({"specialist": Pick("openrouter", "x", False)}, cache=cache, post=post).client_for("specialist")
    assert picked.complete("s", "u") == "fresh" and len(post.calls) == 1
    assert picked.complete("s", "u") == "fresh" and len(post.calls) == 1  # its own reply is kept under its own scope

    other = build({"specialist": Pick("openrouter", "y", False)}, cache=cache, post=post).client_for("specialist")
    assert other.complete("s", "u") == "fresh" and len(post.calls) == 2  # not the reply another pick made


def test_a_custom_pick_is_not_served_the_reply_of_another_server_under_the_same_id(build, tmp_path):
    cache = ReplyCache(tmp_path / "cache.sqlite")
    post = Post("fresh")
    first = CustomConnection("remote", "A remote API", "https://api.example.com/v1", ("m1",))
    moved = CustomConnection("remote", "A remote API", "https://other.example.org/v1", ("m1",))
    pick = {"specialist": Pick("custom:remote", "m1", False)}

    one = build(pick, custom=[first], cache=cache, post=post).client_for("specialist")
    assert one.complete("s", "u") == "fresh" and len(post.calls) == 1
    again = build(pick, custom=[first], cache=cache, post=post).client_for("specialist")
    assert again.complete("s", "u") == "fresh" and len(post.calls) == 1  # the same server: served from the cache

    other = build(pick, custom=[moved], cache=cache, post=post).client_for("specialist")
    assert other.complete("s", "u") == "fresh" and len(post.calls) == 2  # another server under the same id is asked


def test_a_picked_judge_on_a_custom_connection_is_not_served_another_servers_reply(build, tmp_path):
    cache = ReplyCache(tmp_path / "cache.sqlite")
    post = Post("fresh")
    first = CustomConnection("remote", "A remote API", "https://api.example.com/v1", ("llama3",))
    moved = CustomConnection("remote", "A remote API", "https://other.example.org/v1", ("llama3",))
    pick = {"judge": Pick("custom:remote", "llama3", False)}

    def judge(conn):
        client, how = build(pick, custom=[conn], judge_other_family=True, cache=cache, post=post).judge_client("openai:gpt-4o")
        assert how == "other"
        return client

    assert judge(first).complete("s", "u") == "fresh" and len(post.calls) == 1
    assert judge(first).complete("s", "u") == "fresh" and len(post.calls) == 1  # the same server: served from the cache
    assert judge(moved).complete("s", "u") == "fresh" and len(post.calls) == 2  # another server under the same id is asked


def test_the_scope_of_a_pick_off_another_api_is_unchanged(build, tmp_path):
    cache = ReplyCache(tmp_path / "cache.sqlite")
    client, how = build({"judge": Pick("openrouter", "meta-llama/llama-3", False)}, judge_other_family=True, cache=cache, post=Post()).judge_client("openai:gpt-4o")
    client.complete("s", "u")
    assert how == "other" and client._last_key == cache_key("judge-other", "s", "u", "pick\x02openrouter:meta-llama/llama-3")


def _collision(build, tmp_path, role):
    """NVIDIA off: the tier chain differs from the usual list, so the tier is cached under its model names. A pick equal to the tier's first model has the same chain."""
    cache = ReplyCache(tmp_path / "cache.sqlite")
    post = Post("fresh")
    plain = build(enabled={"nvidia": False}, cache=cache, post=post).client_for(role)
    names = plain.names
    tier = routing.ROLE_TIERS[role]
    cache.put(cache_key(tier, "s", "u", "\n".join(names)), names[1], "reply made by " + names[1])
    assert plain.complete("s", "u") == "reply made by " + names[1] and post.calls == []  # the control: the tier is served what it holds
    provider, model = names[0].split(":", 1)
    return cache, post, names, Pick(provider, model, True)


@pytest.mark.parametrize("role", ["specialist", "chat", "judge"])
def test_a_pick_is_not_served_a_reply_another_model_made_under_an_equal_chain(build, tmp_path, role):
    cache, post, names, pick = _collision(build, tmp_path, role)

    picked = build({role: pick}, enabled={"nvidia": False}, cache=cache, post=post).client_for(role)
    assert picked.names == names  # the collision: the pick's chain equals the tier's
    assert picked.complete("s", "u") == "fresh" and len(post.calls) == 1  # the model was asked
    assert picked.complete("s", "u") == "fresh" and len(post.calls) == 1  # its own earlier reply is served from the cache


def test_a_picked_judge_with_the_rule_on_is_not_served_another_models_reply(build, tmp_path):
    cache = ReplyCache(tmp_path / "cache.sqlite")
    post = Post("fresh")
    router = build({"judge": Pick("openrouter", "x", True)}, judge_other_family=True, cache=cache, post=post)
    chain = router.client_for("judge").names
    ordered = [chain[0], *sorted(chain[1:], key=lambda name: routing.family_of(name) == routing.family_of("openai:gpt"))]
    cache.put(cache_key("judge-other", "s", "u", "\n".join(ordered)), "openai:other", "reply made by openai:other")  # the key the picked judge used to share

    client, _ = router.judge_client("openai:gpt")
    assert client.complete("s", "u") == "fresh" and len(post.calls) == 1


def test_a_pick_is_served_only_what_the_asked_model_made(build, tmp_path):
    """The read check holds even for a key that does carry the pick marker: a stored entry made by another model is skipped."""
    cache = ReplyCache(tmp_path / "cache.sqlite")
    post = Post("fresh")
    picked = build({"specialist": Pick("openrouter", "x", False)}, cache=cache, post=post).client_for("specialist")
    picked.complete("s", "u")
    cache.put(picked._last_key, "openrouter:y", "reply made by y")  # a stored entry under the pick's own key, made by another model
    assert picked.complete("s", "u") == "fresh" and len(post.calls) == 2


def test_a_picked_judge_is_metered_under_the_judge_tier(build, tmp_path):
    (tmp_path / "b.json").write_text(json.dumps({"judge": {"calls_per_month": 1}}), encoding="utf-8")
    meter = Meter(tmp_path / "u.jsonl", tmp_path / "b.json")
    post = Post()
    judge = build({"judge": Pick("openrouter", "x", False)}, meter=meter, post=post).client_for("judge")

    assert judge.complete("s", "one") == "fresh"
    with pytest.raises(BudgetExceeded, match="judge tier"):
        judge.complete("s", "two")
    assert len(post.calls) == 1  # the second call was refused before any model was asked


def test_envelope_records_role_and_asked(build, tmp_path):
    meter = Meter(tmp_path / "u.jsonl", tmp_path / "b.json")
    router = build({"specialist": Pick("openrouter", "x", False)}, meter=meter, cache=ReplyCache(tmp_path / "cache.sqlite"), post=Post())

    with envelope.record_run() as recorder:
        router.client_for("specialist").complete("s", "u")
        router.client_for("specialist").complete("s", "u")  # answered from the cache
        router.client_for("reader").complete("s", "u")

    live, cached, reader = recorder.calls
    assert (live["role"], live["asked"], live["origin"]) == ("specialist", "openrouter:x", "live")
    assert (cached["role"], cached["asked"], cached["origin"]) == ("specialist", "openrouter:x", "cache")
    assert (reader["role"], reader["asked"]) == ("reader", usual("reader")[0])


def test_the_unmetered_cache_records_role_and_asked_too(build, tmp_path):
    router = build({"chat": Pick("openrouter", "x", False)}, cache=ReplyCache(tmp_path / "cache.sqlite"), post=Post())

    with envelope.record_run() as recorder:
        router.client_for("chat").complete("s", "u")

    assert [(c["role"], c["asked"]) for c in recorder.calls] == [("chat", "openrouter:x")]


def test_metered_and_cached_clients_default_to_no_role(tmp_path):
    class Inner:
        names = ["a:b"]
        last_source, last_usage, last_attempts = "a:b", {}, []

        def complete(self, system, user):
            return "r"

    with envelope.record_run() as recorder:
        MeteredLLM(Inner(), "mid", Meter(tmp_path / "u.jsonl", tmp_path / "b.json")).complete("s", "u")
        CachedLLM(Inner(), "mid", ReplyCache(tmp_path / "c.sqlite")).complete("s", "u")

    assert [c["role"] for c in recorder.calls] == ["", ""] and [c["asked"] for c in recorder.calls][0] == "a:b"


# --- the judge ---

JUDGE_FAMILY = "openrouter:nvidia/nemotron-3-ultra-550b-a55b:free"  # an analyst answer of the NVIDIA family


def test_judge_pick_with_rule_on_orders_fallback_away_from_family(build):
    router = build({"judge": Pick("openai", "gpt-5.4", True)}, judge_other_family=True)

    judge, choice = router.judge_client(JUDGE_FAMILY)

    assert choice == "other"
    assert judge.names == ["openai:gpt-5.4", "openrouter:google/gemma-4-26b-a4b-it:free",
                           "openrouter:nvidia/nemotron-3-ultra-550b-a55b:free", "nvidia:nvidia/nemotron-3-ultra-550b-a55b"]
    assert set(judge.names) == {f"{p}:{m}" for p, m in OTHER_FAMILY_TIERS["judge"]}


def test_judge_pick_of_the_analysts_family_is_the_same_choice(build):
    judge, choice = build({"judge": Pick("nvidia", "nvidia/nemotron-3-ultra-550b-a55b", True)}, judge_other_family=True).judge_client(JUDGE_FAMILY)

    assert choice == "same" and judge.names[0] == "nvidia:nvidia/nemotron-3-ultra-550b-a55b"


def test_judge_pick_with_the_rule_off_is_plainly_the_pick(build):
    judge, choice = build({"judge": Pick("openai", "gpt-5.4", True)}).judge_client(JUDGE_FAMILY)

    assert choice == "off" and judge.names == ["openai:gpt-5.4", *usual("judge")[:-1]]


def test_judge_pick_unknown_family_is_not_another(build):
    judge, choice = build({"judge": Pick("custom:remote", "my-model", False)}, custom=[REMOTE], judge_other_family=True).judge_client(JUDGE_FAMILY)

    assert choice == "same" and judge.names == ["custom:remote:my-model"]


def test_judge_with_an_unusable_pick_and_no_fallback_raises(build):
    router = build({"judge": Pick("openai", "gpt-5.4", False)}, environ={"OPENROUTER_API_KEY": "k"}, judge_other_family=True)

    with pytest.raises(PickUnusable):
        router.judge_client(JUDGE_FAMILY)


# --- custom connections ---

def test_builtin_keys_never_sent_to_custom_base_url(build, paths):
    store.set_custom_key("remote", "custom-secret-key-1", paths["keys_path"])
    post = Post()
    client = build({"specialist": Pick("custom:remote", "m1", False)}, custom=[REMOTE], post=post).client_for("specialist")

    assert client.complete("s", "u") == "fresh"
    assert len(post.calls) == 1
    for secret in ALL_KEYS.values():
        assert secret not in json.dumps(post.calls[0], default=str)
    assert post.calls[0]["headers"] == {"Authorization": "Bearer custom-secret-key-1"}
    assert post.calls[0]["allow_redirects"] is False


def test_custom_without_key_sends_no_authorization_header(build):
    post = Post()
    client = build({"specialist": Pick("custom:remote", "m1", False)}, custom=[REMOTE], post=post).client_for("specialist")

    client.complete("s", "u")

    assert "Authorization" not in post.calls[0]["headers"]
    assert post.calls[0]["url"] == "https://api.example.com/v1/chat/completions"


def test_the_client_omits_authorization_when_the_key_is_empty():
    post = Post()
    OpenAICompatibleClient("custom:x", "m", "https://h/v1", "", post=post).complete("s", "u")
    OpenAICompatibleClient("openai", "m", "https://h/v1", "sk-live", post=post).complete("s", "u")

    assert post.calls[0]["headers"] == {} and post.calls[1]["headers"] == {"Authorization": "Bearer sk-live"}


def test_a_private_resolution_sends_nothing(build):
    post = Post()
    client = build({"specialist": Pick("custom:remote", "m1", False)}, custom=[REMOTE], post=post, resolver=PRIVATE).client_for("specialist")

    with pytest.raises(AllSourcesFailed, match="private network"):
        client.complete("s", "u")
    assert post.calls == []


def test_a_redirect_is_an_error_not_followed(build):
    post = Post(status=302)
    client = build({"specialist": Pick("custom:remote", "m1", False)}, custom=[REMOTE], post=post).client_for("specialist")

    with pytest.raises(AllSourcesFailed, match="redirect"):
        client.complete("s", "u")
    assert len(post.calls) == 1


def test_remote_custom_excluded_from_private_calls(build):
    picks = {"chat": Pick("custom:remote", "m1", True)}
    kept = build(picks, custom=[REMOTE, LOCAL], private=True).client_for("chat")
    assert not any(name.startswith("custom:") for name in kept.names)

    with pytest.raises(PickUnusable, match="broker data"):
        build({"chat": Pick("custom:remote", "m1", False)}, custom=[REMOTE, LOCAL], private=True).client_for("chat")

    local = build({"chat": Pick("custom:local", "llama3", False)}, custom=[REMOTE, LOCAL], private=True, resolver=LOOPBACK).client_for("chat")
    assert local.names == ["custom:local:llama3"]


def test_a_deleted_connection_makes_the_pick_unusable_at_run_time(build, paths):
    # the settings file still names a connection that is gone: the store drops such a pick on load, so build one by hand
    router = routing.StaticRouter({}, unusable={"specialist": "that connection was deleted"})

    with pytest.raises(PickUnusable, match="that connection was deleted"):
        router.client_for("specialist")


# --- what is kept in the cache ---

class PickFails:
    """The picked model ``x`` is refused (404, not retryable) unless ``x_answers``; any other model answers ``fallback``. Keeps what was asked."""

    def __init__(self, x_answers=False):
        self.asked, self.x_answers = [], x_answers

    def __call__(self, url, **kwargs):
        model = kwargs["json"]["model"]
        self.asked.append(model)
        if model == "x" and not self.x_answers:
            return FakeResponse(404, text="gone")
        return FakeResponse(200, "from x" if model == "x" else "fallback")


def test_a_fallback_answer_is_not_kept_under_the_picks_key(build, tmp_path):
    cache = ReplyCache(tmp_path / "cache.sqlite")
    post = PickFails()
    picks = {"specialist": Pick("openrouter", "x", True)}

    first = build(picks, cache=cache, post=post).client_for("specialist")  # a new run builds a new router
    assert first.complete("s", "u") == "fallback"

    second = build(picks, cache=cache, post=post).client_for("specialist")
    assert second.complete("s", "u") == "fallback"
    assert post.asked.count("x") == 2  # the pick was asked again, not served the fallback's reply from the cache


def test_a_fallback_answer_is_still_recorded_in_the_envelope(build, tmp_path):
    router = build({"specialist": Pick("openrouter", "x", True)}, cache=ReplyCache(tmp_path / "cache.sqlite"), meter=Meter(tmp_path / "u.jsonl", tmp_path / "b.json"), post=PickFails())

    with envelope.record_run() as recorder:
        router.client_for("specialist").complete("s", "u")

    call = recorder.calls[0]
    assert (call["role"], call["asked"], call["origin"]) == ("specialist", "openrouter:x", "live")
    assert call["responding_model"] != "openrouter:x" and call["fallbacks"]


def test_the_picks_own_answer_is_kept_and_served_labelled_with_the_pick(build, tmp_path):
    cache = ReplyCache(tmp_path / "cache.sqlite")
    post = PickFails(x_answers=True)
    picks = {"specialist": Pick("openrouter", "x", True)}

    assert build(picks, cache=cache, post=post).client_for("specialist").complete("s", "u") == "from x"
    again = build(picks, cache=cache, post=post).client_for("specialist")
    with envelope.record_run() as recorder:
        assert again.complete("s", "u") == "from x"

    assert post.asked == ["x"] and again.last_source == "cache (openrouter:x)"
    assert (recorder.calls[0]["origin"], recorder.calls[0]["asked"]) == ("cache", "openrouter:x")


def test_without_a_pick_a_fallback_answer_is_kept_as_ever(build, tmp_path):
    cache = ReplyCache(tmp_path / "cache.sqlite")
    post = Post("fallback")

    assert build(cache=cache, post=post).client_for("specialist").complete("s", "u") == "fallback"
    assert build(cache=cache, post=post).client_for("specialist").complete("s", "u") == "fallback"

    assert len(post.calls) == 1  # the second run is served from the cache, as before picks existed


def test_a_judge_pick_that_fails_is_asked_again_next_run(build, tmp_path):
    cache = ReplyCache(tmp_path / "cache.sqlite")
    post = PickFails()
    picks = {"judge": Pick("openrouter", "x", True)}

    for _ in range(2):
        assert build(picks, cache=cache, post=post, judge_other_family=True).judge_client(JUDGE_FAMILY)[0].complete("s", "u") == "fallback"

    assert post.asked.count("x") == 2


def test_an_unusable_specialist_pick_ends_the_cli_with_the_message(build, capsys):
    from athena.cli import build_orchestrator, main

    router = build({"specialist": Pick("openai", "gpt-5.4", False)}, environ={"OPENROUTER_API_KEY": "k"})

    def factory(env_file):
        return build_orchestrator(None, router, None, fetch_bars=lambda symbol: [])

    assert main(["sbin"], factory=factory) == 1
    assert capsys.readouterr().out.startswith("error: Your specialist pick is not usable: ")
