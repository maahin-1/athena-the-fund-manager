"""The router follows the owner's model settings and key store. Offline: temporary paths, a fake agent and a fake
runner; no model is asked."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from athena.contracts import AthenaError
from athena.llm import router as routing
from athena.llm import store
from athena.llm.agent_client import AGENTS, AgentClient, RunResult, profile_digest
from athena.llm.cache import CachedLLM, ReplyCache
from athena.llm.cache import key as cache_key
from athena.llm.probe import probe_models
from athena.llm.router import PROVIDERS, TIERS, build_router
from athena.llm.store import ModelSettings
from llm_fakes import FakePost, FakeResponse

ALL_KEYS = {"NVIDIA_API_KEY": "k1", "OPENROUTER_API_KEY": "k2", "OPENAI_API_KEY": "k3"}
SECRET = "sk-test-do-not-show-1234567890"


@pytest.fixture
def settings_path(tmp_path):
    return tmp_path / ".athena" / "models.json"


@pytest.fixture
def keys_path(tmp_path):
    return tmp_path / ".athena" / "keys.json"


@pytest.fixture
def build(tmp_path, settings_path, keys_path, checks_path):
    def make(environ=None, **options):
        options = {"settings_path": settings_path, "keys_path": keys_path, "checks_path": checks_path, "health_path": None, **options}
        return build_router(env_file=tmp_path / "no-settings-file", environ=ALL_KEYS if environ is None else environ, **options)

    return make


@pytest.fixture
def checks_path(tmp_path):
    return tmp_path / ".athena" / "agent_checks.json"


VERSION = "9.9.9 (fake)"


@pytest.fixture
def unchecked(monkeypatch, tmp_path):
    """Every agent is found, as a file in the temporary folder, and answers ``--version`` with ``VERSION``."""
    executable = tmp_path / "agent.py"
    executable.write_text("", encoding="utf-8")
    monkeypatch.setattr(routing, "find_agent", lambda name, path=None: str(executable))
    monkeypatch.setattr(store, "agent_version", lambda name, path, runner=None: VERSION)
    return executable


@pytest.fixture
def installed(unchecked, checks_path):
    """As ``unchecked``, with a passed check on record."""
    store.record_check("claude-code", str(unchecked), VERSION, checks_path, profile=profile_digest("claude-code"))
    return unchecked


def choose(path, *, enabled=None, order=(), agent=None):
    store.save_settings(ModelSettings(enabled or {}, tuple(order), agent, False), path)


def names(router):
    """By role: two roles can share a tier and still be served differently."""
    return {role: router.client_for(role).names for role in routing.ROLE_TIERS}


def providers(router):
    return {tier: [n.split(":")[0] for n in found] for tier, found in names(router).items()}


def configured():
    return {role: [f"{provider}:{model}" for provider, model in TIERS[tier]] for role, tier in routing.ROLE_TIERS.items()}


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
    assert providers(router)["judge"] == ["openai", "nvidia", "openrouter"]


LEADS = ("specialist", "judge", "chat")
BACKGROUND = ("resolver", "reader", "reader_retry")


def test_a_chosen_agent_leads_the_analysts_and_the_judge_only(build, settings_path, installed):
    choose(settings_path, enabled={"claude-code": True}, order=("openai",), agent="claude-code")

    found = names(build())

    assert set(found) == {*LEADS, *BACKGROUND}
    for role in LEADS:
        assert found[role][0] == "claude-code:default", role
        assert sorted(found[role][1:]) == sorted(configured()[role]), role
    for role in BACKGROUND:
        assert sorted(found[role]) == sorted(configured()[role]), role
    assert found["reader_retry"][0].startswith("openai:")  # it shares the specialists' tier, and the owner's order


def test_background_readers_keep_their_cache_keys_and_the_analysts_do_not(build, settings_path, installed, tmp_path, answering):
    choose(settings_path, enabled={"claude-code": True}, agent="claude-code")
    router = build(cache=kept(tmp_path), agent_runner=agent_replies)

    assert router.client_for("reader_retry").complete("s", "u") == "old"
    assert router.client_for("specialist").complete("s", "u") == "new"


def test_an_agent_without_any_key_serves_every_role(build, settings_path, installed):
    choose(settings_path, enabled={"claude-code": True}, agent="claude-code")

    router = build(environ={})

    assert names(router) == {role: ["claude-code:default"] for role in routing.ROLE_TIERS}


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
    assert AGENTS["codex"].contained  # a contained agent never leads the chains (spec 4.1)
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


JUDGE_EXTRA = "openrouter:google/gemma-4-26b-a4b-it:free"


def judge_names(router):
    return router.client_for("judge").names


def test_the_extra_judge_model_is_there_only_with_another_family_asked_for(build, settings_path):
    off = judge_names(build())
    store.save_settings(ModelSettings({}, (), None, True), settings_path)
    on = judge_names(build())

    assert JUDGE_EXTRA not in off and off == configured()["judge"]
    assert on == off[:2] + [JUDGE_EXTRA] + off[2:]


@pytest.fixture
def answering(monkeypatch):
    """The providers answer "new" without any request."""
    monkeypatch.setattr(routing.OpenAICompatibleClient, "complete", lambda self, system, user: "new")


def agent_replies(argv, stdin, cwd, env, timeout):
    events = (
        {"type": "system", "subtype": "init", "tools": [], "mcp_servers": []},
        {"type": "result", "is_error": False, "result": "new"},
    )
    return RunResult(0, "\n".join(map(json.dumps, events)).encode(), False)


def kept(tmp_path, tier="mid"):
    """A cache holding a reply under the key used before there were model settings."""
    cache = ReplyCache(tmp_path / "cache.sqlite")
    cache.put(cache_key(tier, "s", "u"), "openrouter:x", "old")
    return cache


@pytest.mark.parametrize(
    "settings",
    [None, ModelSettings({}, (), None, False), ModelSettings({"openai": True}, (), None, False),
     ModelSettings({}, ("openrouter", "nvidia"), None, False), ModelSettings({}, (), None, True)],
    ids=["no-file", "empty", "all-on", "the-usual-order", "judge-only"],
)
def test_settings_that_leave_the_models_of_a_tier_alone_leave_its_cache_keys_alone(
    build, settings_path, tmp_path, answering, settings
):
    if settings is not None:
        store.save_settings(settings, settings_path)

    assert build(cache=kept(tmp_path)).client_for("specialist").complete("s", "u") == "old"


@pytest.mark.parametrize(
    "settings",
    [ModelSettings({"openrouter": False}, (), None, False), ModelSettings({}, ("openai",), None, False),
     ModelSettings({"claude-code": True}, (), "claude-code", False)],
    ids=["provider-off", "reordered", "agent"],
)
def test_settings_that_change_the_models_of_a_tier_change_its_cache_keys(
    build, settings_path, tmp_path, installed, answering, settings
):
    store.save_settings(settings, settings_path)
    client = build(cache=kept(tmp_path), agent_runner=agent_replies).client_for("specialist")

    assert client.complete("s", "u") == "new"
    assert client.complete("s", "u") == "new" and client.last_source.startswith("cache (")


def test_the_judge_with_the_extra_model_does_not_take_a_reply_kept_without_it(build, settings_path, tmp_path, answering):
    store.save_settings(ModelSettings({}, (), None, True), settings_path)
    router = build(cache=kept(tmp_path, "judge"))

    client, choice = router.judge_client("nvidia:nvidia/nemotron")

    assert choice == "other" and client.complete("s", "u") == "new"
    assert router.client_for("judge").complete("s", "u") == "new"


@pytest.mark.parametrize("options,expected", [({}, 120.0), ({"timeout": 7.0}, 7.0)], ids=["its-own", "the-callers"])
def test_the_agent_gets_the_callers_timeout(build, settings_path, installed, options, expected):
    choose(settings_path, enabled={"claude-code": True}, agent="claude-code")

    agent = build(**options).client_for("specialist").clients[0]

    assert agent.timeout == expected


def test_the_probe_uses_a_stored_key_and_the_environment_first(tmp_path, keys_path):
    store.set_key("OPENAI_API_KEY", SECRET, keys_path)
    sent = []

    def post(url, **kwargs):
        sent.append(kwargs["headers"]["Authorization"])
        return FakeResponse(content="OK")

    missing = tmp_path / "no-settings-file"
    results = probe_models(env_file=missing, environ={}, post=post, keys_path=keys_path)
    assert results and {r.provider for r in results} == {"openai"} and set(sent) == {f"Bearer {SECRET}"}

    sent.clear()
    probe_models(env_file=missing, environ={"OPENAI_API_KEY": "from-environment"}, post=post, keys_path=keys_path)
    assert set(sent) == {"Bearer from-environment"}


def test_the_probe_reads_no_stored_key_without_a_keys_path(tmp_path, keys_path):
    store.set_key("OPENAI_API_KEY", SECRET, keys_path)

    assert probe_models(env_file=tmp_path / "no-settings-file", environ={}, keys_path=None) == []


def test_an_undecodable_settings_file_of_the_environment_is_warned_about_once_by_name(tmp_path, keys_path, caplog):
    undecodable = tmp_path / "another-undecodable-settings"
    undecodable.write_bytes(b"\xff\xfe" + SECRET.encode())
    store.set_key("OPENAI_API_KEY", SECRET, keys_path)

    for _ in range(2):
        build_router(env_file=undecodable, environ={}, settings_path=None, keys_path=keys_path, health_path=None)

    warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == 1 and undecodable.name in warnings[0]
    assert str(tmp_path) not in warnings[0] and SECRET not in caplog.text and "codec" not in caplog.text


@pytest.mark.parametrize("record", ["none", "another-path", "another-version", "no-version-now", "another-profile"])
def test_an_agent_without_a_matching_passed_check_is_left_out_with_one_warning(
    build, settings_path, checks_path, unchecked, monkeypatch, caplog, tmp_path, record
):
    choose(settings_path, enabled={"claude-code": True}, agent="claude-code")
    if record != "none":
        where = tmp_path / "elsewhere.py" if record == "another-path" else unchecked
        profile = "0" * 16 if record == "another-profile" else profile_digest("claude-code")
        store.record_check("claude-code", str(where), "0.1" if record == "another-version" else VERSION, checks_path,
                           profile=profile)
    if record == "no-version-now":
        monkeypatch.setattr(store, "agent_version", lambda name, path, runner=None: "")

    assert names(build()) == configured()

    warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == 1 and "athena models check" in warnings[0]
    with pytest.raises(AthenaError, match="athena models check"):
        build(environ={})


def test_an_unusable_record_of_checks_counts_as_not_checked(build, settings_path, checks_path, unchecked):
    choose(settings_path, enabled={"claude-code": True}, agent="claude-code")
    checks_path.parent.mkdir(exist_ok=True)
    checks_path.write_text("{", encoding="utf-8")

    assert names(build()) == configured()


def test_without_a_record_no_process_is_started(build, settings_path, unchecked, monkeypatch):
    choose(settings_path, enabled={"claude-code": True}, agent="claude-code")
    monkeypatch.setattr(store, "agent_version", lambda *a, **k: pytest.fail("asked for a version"))

    assert names(build()) == configured()


def checking_runner(*, tools: tuple = (), version: str = VERSION):
    sent = []

    def runner(argv, stdin, cwd, env, timeout):
        sent.append(argv[-1])
        if argv[-1] == "--version":
            return RunResult(0, f"{version}\n".encode(), False)
        lines = (
            {"type": "system", "subtype": "init", "tools": list(tools), "mcp_servers": []},
            {"type": "result", "is_error": False, "result": "NO TOOLS"},
        )
        return RunResult(0, "\n".join(map(json.dumps, lines)).encode(), False)

    runner.sent = sent
    return runner


def test_a_passed_check_is_recorded_and_lets_the_agent_in(build, settings_path, checks_path, tmp_path, monkeypatch):
    executable = tmp_path / "agent.py"
    executable.write_text("", encoding="utf-8")
    monkeypatch.setattr(routing, "find_agent", lambda name, path=None: str(executable))
    choose(settings_path, enabled={"claude-code": True}, agent="claude-code")
    runner = checking_runner()

    passed, reason, version = store.run_check("claude-code", str(executable), checks_path, runner)

    assert (passed, version) == (True, VERSION) and reason
    assert runner.sent[0] == "--version" and len(runner.sent) == 2
    saved = json.loads(checks_path.read_text(encoding="utf-8"))
    assert saved["claude-code"]["path"] == os.path.realpath(executable) and saved["claude-code"]["version"] == VERSION
    assert saved["claude-code"]["profile"] == profile_digest("claude-code")
    assert list(checks_path.parent.glob("*.tmp")) == []
    router = build(agent_runner=runner)
    assert router.client_for("specialist").names[0] == "claude-code:default"


def test_a_failed_check_removes_the_earlier_pass(checks_path, tmp_path):
    executable = tmp_path / "agent.py"
    executable.write_text("", encoding="utf-8")
    store.record_check("claude-code", str(executable), VERSION, checks_path, profile=profile_digest("claude-code"))

    passed, reason, _ = store.run_check("claude-code", str(executable), checks_path, checking_runner(tools=("Bash",)))

    assert passed is False and "tool" in reason
    assert not store.check_passed("claude-code", str(executable), checks_path, checking_runner())


def test_an_agent_that_gives_no_version_is_not_asked_anything_else(checks_path, tmp_path):
    executable = tmp_path / "agent.py"
    executable.write_text("", encoding="utf-8")
    runner = checking_runner(version="")

    passed, reason, _ = store.run_check("claude-code", str(executable), checks_path, runner)

    assert passed is False and "--version" in reason and runner.sent == ["--version"]


def test_the_guard_covers_the_record_of_checks():
    assert store.CHECKS_PATH.parent == store.SETTINGS_PATH.parent
    with pytest.raises(AssertionError, match="owner's"):
        store.record_check("claude-code", "agent", VERSION, profile=profile_digest("claude-code"))


def test_chat_role_uses_the_mid_tier_and_a_chosen_agent_leads_it(build, settings_path, installed):
    assert routing.ROLE_TIERS["chat"] == "mid" and "chat" in routing.LEAD_ROLES
    assert build().client_for("chat").names == build().client_for("specialist").names
    choose(settings_path, enabled={"claude-code": True}, agent="claude-code")

    assert build().client_for("chat").names[0] == "claude-code:default"


def test_chat_client_built_without_a_cache_is_never_cached(build):
    client = build(cache=None).client_for("chat")

    assert not isinstance(client, CachedLLM) and isinstance(client, routing.FallbackLLM)


PREFERENCES = {"data_collection": "deny", "zdr": True}


def sent_by(router, post):
    """Ask every model of the chat chain once; the URL and body of each request."""
    for client in router.client_for("chat").clients:
        client.complete("s", "u")
    return [(call["url"], call["json"]) for call in post.calls]


def test_private_router_sends_the_provider_preferences_to_openrouter_only(build):
    post = FakePost(FakeResponse())

    sent = sent_by(build(private=True, allow_free_private=True, post=post), post)

    assert {("openrouter.ai" in url, "provider" in body) for url, body in sent} == {(True, True), (False, False)}
    assert all(body["provider"] == PREFERENCES for url, body in sent if "openrouter.ai" in url)


def test_private_router_leaves_out_free_models_unless_allowed(build):
    without = build(private=True).client_for("chat").names

    assert without and not [name for name in without if name.endswith(":free")]
    assert {name.split(":")[0] for name in without} == {"openai"}  # NVIDIA's catalogue is a free tier too: left out with the free OpenRouter models
    assert build(private=True, allow_free_private=True).client_for("chat").names == build().client_for("chat").names


def test_private_router_with_only_free_models_has_none_for_chat(build):
    router = build(environ={"OPENROUTER_API_KEY": "k"}, private=True)

    with pytest.raises(AthenaError, match="no models configured"):
        router.client_for("chat")


def test_private_data_reaches_only_providers_that_are_switched_on(build, settings_path):
    choose(settings_path, enabled={"openai": False, "openrouter": False})

    private = build(private=True, allow_free_private=True).client_for("chat").names

    assert private and {name.split(":")[0] for name in private} == {"nvidia"}  # allowed: the free catalogue is used
    choose(settings_path, enabled={"openai": False, "openrouter": False})
    with pytest.raises(AthenaError, match="no models configured"):  # not allowed: no private route remains
        build(private=True).client_for("chat")


def test_a_private_chain_without_free_models_has_no_openrouter_model_in_the_mid_tier(build):
    """Every OpenRouter model of the mid tier is a free one, so a private turn does not reach OpenRouter unless free models are allowed; the same for NVIDIA's free catalogue."""
    assert {"openrouter", "nvidia"}.isdisjoint(name.split(":")[0] for name in build(private=True).client_for("chat").names)
    assert {"openrouter", "nvidia"} <= {name.split(":")[0] for name in build(private=True, allow_free_private=True).client_for("chat").names}


def test_without_private_the_payload_is_unchanged(build):
    post = FakePost(FakeResponse())

    sent = sent_by(build(post=post), post)

    assert [body for url, body in sent if "provider" in body] == []
    assert set(sent[0][1]) == {"model", "messages", "max_tokens", "temperature"}
    assert build().client_for("chat").names == [f"{provider}:{model}" for provider, model in TIERS["mid"]]


def test_a_private_refusal_does_not_mark_the_model_unusable_for_the_other_calls(build, tmp_path):
    """OpenRouter answers 404 when no endpoint of a model fits the data policy; that says nothing about an ordinary call."""
    health = tmp_path / "llm_health.json"
    only = {"OPENROUTER_API_KEY": "k"}
    private = build(environ=only, private=True, allow_free_private=True, health_path=health,
                    post=FakePost(FakeResponse(404, text="no endpoints match your data policy")))

    with pytest.raises(AthenaError):
        private.client_for("chat").complete("s", "u")

    ordinary = build(environ=only, post=FakePost(FakeResponse()), health_path=health).client_for("chat")
    assert ordinary.complete("s", "u") == "hello"
    assert ordinary.last_source == ordinary.names[0]
