"""The helper's model picker operations: the view, saving the picks, other APIs and their keys. Nothing here calls out, and no
reply, log line or file this module writes to the screen holds a key."""
from __future__ import annotations

import json
import logging
import socket
import time
from dataclasses import replace
from datetime import datetime

import pytest
import requests

from athena import connections, terminal_models
from athena.agent import tools
from athena.fallback import HealthRegistry
from athena.llm import acks, catalogue, custom, models_lists, router, store
from athena.llm.agent_client import RunResult, profile_digest
from athena.llm.store import ModelSettings, Pick

KEY = "sk-custom-1234567890abcdef"
OPENAI_KEY = "sk-openai-1234567890abcdef"
OPENROUTER_KEY = "sk-or-1234567890abcdef"


@pytest.fixture(autouse=True)
def no_outside_call(monkeypatch):
    """Nothing here may reach the network or a name server."""
    def unfaked(*args, **kwargs):
        pytest.fail("an unfaked network call")

    monkeypatch.setattr(requests, "post", unfaked)
    monkeypatch.setattr(requests.Session, "request", unfaked)
    monkeypatch.setattr(socket, "getaddrinfo", unfaked)


@pytest.fixture
def world(tmp_path, monkeypatch):
    """Every path in a temporary folder; no provider key and no coding agent. Returns the paths."""
    paths = {
        "models": tmp_path / "models.json", "keys": tmp_path / "keys.json", "checks": tmp_path / "checks.json",
        "health": tmp_path / "llm_health.json", "acks": tmp_path / "agent_acks.json", "lists": tmp_path / "model_lists.json",
    }
    for name, attribute in (("models", "MODELS_PATH"), ("keys", "KEYS_PATH"), ("checks", "CHECKS_PATH"), ("health", "HEALTH_PATH"),
                            ("lists", "LISTS_PATH")):
        monkeypatch.setattr(terminal_models, attribute, paths[name])
    monkeypatch.setattr(tools, "KEYS_PATH", paths["keys"])
    monkeypatch.setattr(connections, "KEYS_PATH", paths["keys"])
    monkeypatch.setattr(connections, "SETTINGS_PATH", paths["models"])
    monkeypatch.setattr(connections, "CHECKS_PATH", paths["checks"])
    monkeypatch.setattr(connections, "CHAT_SETTINGS_PATH", tmp_path / "chat_settings.json")
    monkeypatch.setattr(connections, "ENV_FILE", tmp_path / "absent.cfg")
    monkeypatch.setattr(connections, "ENVIRON", {})
    monkeypatch.setattr(connections, "ACKS_PATH", tmp_path / "agent_acks.json")
    monkeypatch.setattr(connections, "find_agent", lambda name, path=None: None)
    monkeypatch.setattr(connections, "check_passed", lambda name, exe, path=None, runner=None: False)
    monkeypatch.setattr(terminal_models, "ENV_FILE", tmp_path / "absent.cfg")
    for name in store.KEY_NAMES:
        monkeypatch.delenv(name, raising=False)
    tools.reset_secret_cache()
    return paths


def run(capsys, op, *args):
    """The envelope an operation printed, and everything it wrote."""
    assert op(list(args)) == 0
    captured = capsys.readouterr()
    return json.loads(captured.out), captured.out + captured.err


def connect(world, **keys):
    """Set provider keys by name (``openai``, ``openrouter``, ``nvidia``)."""
    names = {"openai": "OPENAI_API_KEY", "openrouter": "OPENROUTER_API_KEY", "nvidia": "NVIDIA_API_KEY"}
    for provider, value in keys.items():
        store.set_key(names[provider], value, world["keys"])


def words(**roles):
    """The nine words in the fixed order; a role not given is Automatic."""
    out = []
    for role in ("specialist", "judge", "chat"):
        pick = roles.get(role)
        if pick is None:
            out += [f"{role}.route=none", f"{role}.model=none", f"{role}.fallback=true"]
        else:
            route, model, *rest = pick
            out += [f"{role}.route={route}", f"{role}.model={model}", f"{role}.fallback={'false' if rest and not rest[0] else 'true'}"]
    return out


def save_custom(capsys, conn_id="ollama", base_url="http://127.0.0.1:11434/v1", models=("llama3.1:8b",), label="Ollama on this PC"):
    return run(capsys, terminal_models.custom_save, f"id={conn_id}", f"label={label}", f"base_url={base_url}", *[f"model={m}" for m in models])


# ---- the view --------------------------------------------------------------------------------------------------------------------------

VIEW_KEYS = {"roles", "routes", "picks", "judge_other_family", "analyst_family", "conflict", "custom_tools_note", "problem"}


def test_picker_view_shape(world, capsys):
    connect(world, openai=OPENAI_KEY)
    reply, _ = run(capsys, terminal_models.models_picker)
    data = reply["data"]
    assert reply["ok"] is True and set(data) == VIEW_KEYS
    assert data["roles"] == ["specialist", "judge", "chat"]
    assert all(isinstance(row["usable"], bool) and row["route"] and row["label"] and row["kind"] in ("api", "agent", "custom") for row in data["routes"])
    names = [row["route"] for row in data["routes"]]
    assert {"openrouter", "nvidia", "openai", "claude-code", "codex", "gemini-cli"} <= set(names)
    openai = next(row for row in data["routes"] if row["route"] == "openai")
    assert openai["usable"] is True and openai["state"] == "connected" and openai["kind"] == "api"
    model = next(m for m in openai["models"] if m["model"] == "gpt-5.4")
    assert model["cost"] == "paid" and model["family"] == "openai" and model["family_name"] == "OpenAI" and model["line"] == "GPT"
    assert data["custom_tools_note"] == connections.CUSTOM_TOOLS_NOTE
    assert data["judge_other_family"] is False and data["conflict"] is None and data["problem"] is None


def test_picker_disabled_when_nothing_connected(world, capsys):
    data = run(capsys, terminal_models.models_picker)[0]["data"]
    assert all(row["usable"] is False and row["models"] == [] for row in data["routes"])
    assert data["picks"] == {"specialist": None, "judge": None, "chat": None}
    unusable = {row["route"]: row for row in data["routes"]}
    assert unusable["codex"]["state"] == "not_detected" and unusable["codex"]["reason"] == "its command was not found on this computer"
    assert unusable["openai"]["state"] == "needs_key" and unusable["openai"]["reason"]


def test_a_connected_coding_agent_lists_its_models(world, capsys, monkeypatch):
    monkeypatch.setattr(connections, "find_agent", lambda name, path=None: "C:/bin/claude.exe" if name == "claude-code" else None)
    monkeypatch.setattr(connections, "check_passed", lambda name, exe, path=None, runner=None: name == "claude-code")
    store.save_settings(ModelSettings({"claude-code": True}, (), "claude-code", False), world["models"])
    data = run(capsys, terminal_models.models_picker)[0]["data"]
    row = next(r for r in data["routes"] if r["route"] == "claude-code")
    assert row["usable"] is True and row["kind"] == "agent" and row["state"] == "connected"
    assert {"default", "opus", "sonnet", "haiku"} <= {m["model"] for m in row["models"]}
    sonnet = next(m for m in row["models"] if m["model"] == "sonnet")
    assert sonnet["family"] == "anthropic" and sonnet["cost"] == "subscription"


def test_picker_shows_degraded_pick_issue(world, capsys):
    connect(world, openai=OPENAI_KEY)
    store.save_settings(ModelSettings({}, (), None, False, picks={"judge": Pick("openai", "gpt-5.4", True)}), world["models"])
    HealthRegistry(world["health"]).mark_degraded("openai:gpt-5.4", "HTTP 404 " + "x" * 400)
    data = run(capsys, terminal_models.models_picker)[0]["data"]
    pick = data["picks"]["judge"]
    assert pick["route"] == "openai" and pick["model"] == "gpt-5.4" and pick["fallback"] is True
    assert pick["badge"]["family"] == "openai" and pick["cost"] == "paid"
    assert pick["issue"].startswith("OpenAI refused gpt-5.4 (HTTP 404") and pick["issue"].endswith("Pick another model.")
    assert "may have been removed" in pick["issue"] and len(pick["issue"]) < 330
    assert data["picks"]["specialist"] is None


def test_a_healthy_pick_has_no_issue(world, capsys):
    connect(world, openai=OPENAI_KEY)
    store.save_settings(ModelSettings({}, (), None, False, picks={"chat": Pick("openai", "gpt-5.4-mini", False)}), world["models"])
    pick = run(capsys, terminal_models.models_picker)[0]["data"]["picks"]["chat"]
    assert pick["issue"] is None and pick["fallback"] is False


def test_a_pick_whose_route_lost_its_key_says_so(world, capsys):
    store.save_settings(ModelSettings({}, (), None, False, picks={"chat": Pick("openai", "gpt-5.4-mini", True)}), world["models"])
    issue = run(capsys, terminal_models.models_picker)[0]["data"]["picks"]["chat"]["issue"]
    assert issue.startswith("OpenAI is not connected:") and "Connections" in issue


def test_picker_view_has_the_family_conflict_when_the_rule_is_on(world, capsys):
    connect(world, openai=OPENAI_KEY, openrouter=OPENROUTER_KEY)
    store.save_settings(ModelSettings({}, (), None, True, picks={
        "specialist": Pick("openai", "gpt-5.4", True), "judge": Pick("openrouter", "openai/gpt-6.1-sol", True)}), world["models"])
    data = run(capsys, terminal_models.models_picker)[0]["data"]
    assert data["judge_other_family"] is True and data["analyst_family"] == "openai"
    assert data["conflict"].startswith('While "Judge from another family" is on') and "both are OpenAI" in data["conflict"]


def test_an_other_api_is_a_route_with_its_state(world, capsys):
    save_custom(capsys)
    save_custom(capsys, "remote", "https://api.example.com/v1", ("some-model",), "Remote")
    run(capsys, terminal_models.custom_key_set, "id=remote", KEY)
    data = run(capsys, terminal_models.models_picker)[0]["data"]
    rows = {row["route"]: row for row in data["routes"]}
    local, remote = rows["custom:ollama"], rows["custom:remote"]
    assert local["kind"] == "custom" and local["usable"] is True and local["state"] == "connected" and local["label"] == "Ollama on this PC"
    assert local["base_url"] == "http://127.0.0.1:11434/v1" and local["key"] == "not set" and local["private_ok"] is True
    assert local["models"][0]["model"] == "llama3.1:8b" and local["models"][0]["family"] == "meta" and local["models"][0]["cost"] == "local"
    assert remote["key"] == "set" and remote["private_ok"] is False and remote["models"][0]["cost"] == "unknown"
    assert KEY not in json.dumps(data)


def test_picker_makes_no_network_call(world, capsys):
    connect(world, openai=OPENAI_KEY)
    save_custom(capsys)
    assert run(capsys, terminal_models.models_picker)[0]["ok"] is True  # the autouse guard fails the test on any call


# ---- detected model lists (more-agents design 9.6) ------------------------------------------------------------------------------------

HOUR = 3600.0
LIST_KEYS = {"source", "at", "stale", "error", "shown", "total"}
NOTHING_LISTED = {"source": "built-in", "at": None, "stale": False, "error": None, "shown": 0, "total": 0}


def cache(world, route, ids, *, age=0.0, source="detected", error=None, scope="", total=None):
    """Write the cached list of ``route``, ``age`` seconds old. An id written ``(id, "other")`` is in the other group."""
    models = [{"id": i[0], "group": i[1]} if isinstance(i, tuple) else {"id": i, "group": "chat"} for i in ids]
    record = {"at": models_lists.now_iso(time.time() - age), "source": source, "scope": scope, "error": error, "models": models}
    if total is not None:
        record["total"] = total
    models_lists.save_list(route, record, world["lists"])
    return record


def routes(capsys):
    return {row["route"]: row for row in run(capsys, terminal_models.models_picker)[0]["data"]["routes"]}


def connected_agent(world, monkeypatch, name):
    install(monkeypatch, name, True)
    if name in acks.ACK_VERSIONS:
        acks.record_ack(name, acks.ACK_VERSIONS[name], world["acks"])
    store.save_settings(ModelSettings({name: True}, (), name if name == "claude-code" else None, False), world["models"])


def test_picker_uses_detected_list_and_marks_source(world, capsys):
    connect(world, openai=OPENAI_KEY, openrouter=OPENROUTER_KEY)
    record = cache(world, "openai", ["gpt-5.4", "gpt-9-new", ("text-embedding-3-small", "other")])
    cache(world, "nvidia", ["openai/gpt-oss-20b"])  # no key: nothing of this list is shown
    rows = routes(capsys)
    openai = rows["openai"]
    assert [m["model"] for m in openai["models"]] == ["gpt-5.4", "gpt-9-new", "text-embedding-3-small"]
    assert [m["label"] for m in openai["models"]] == ["GPT-5.4", "gpt-9-new", "text-embedding-3-small"]
    assert [m["group"] for m in openai["models"]] == ["chat", "chat", "other"]
    assert {m["source"] for m in openai["models"]} == {"detected"}
    assert openai["models"][1]["family"] == "openai" and openai["models"][1]["cost"] == "unknown"
    assert openai["list"] == {"source": "detected", "at": record["at"], "stale": False, "error": None, "shown": 3, "total": 3}
    openrouter = rows["openrouter"]  # nothing cached yet: the built-in list, and stale so a refresh is asked for
    assert [m["model"] for m in openrouter["models"]] == [e.model for e in catalogue.entries_for("openrouter")]
    assert {(m["source"], m["group"]) for m in openrouter["models"]} == {("built-in", "chat")}
    assert openrouter["list"]["source"] == "built-in" and openrouter["list"]["stale"] is True and openrouter["list"]["at"] is None
    assert rows["nvidia"]["models"] == [] and rows["nvidia"]["list"] == NOTHING_LISTED
    assert all(set(row["list"]) == LIST_KEYS for row in rows.values())


def test_picker_stale_flag_after_24h(world, capsys):
    connect(world, openai=OPENAI_KEY, nvidia="nvapi-1234567890abcdef")
    cache(world, "openai", ["gpt-5.4"], age=25 * HOUR)
    cache(world, "nvidia", ["openai/gpt-oss-20b"], age=23 * HOUR)
    rows = routes(capsys)
    assert rows["openai"]["list"]["stale"] is True and rows["openai"]["list"]["source"] == "detected"
    assert rows["nvidia"]["list"]["stale"] is False


def test_a_failed_refresh_keeps_the_old_models_and_says_so(world, capsys):
    connect(world, openai=OPENAI_KEY)
    cache(world, "openai", ["gpt-9-new"], age=48 * HOUR)
    failed = cache(world, "openai", [], source="failed", error="timed out")
    row = routes(capsys)["openai"]
    assert [m["model"] for m in row["models"]] == ["gpt-9-new"]
    assert row["list"] == {"source": "detected", "at": failed["at"], "stale": False, "error": "timed out", "shown": 1, "total": 1}


def test_a_capped_list_carries_its_total(world, capsys):
    connect(world, openrouter=OPENROUTER_KEY)
    cache(world, "openrouter", [f"vendor/m{n}" for n in range(models_lists.LIST_IDS_MAX)], total=612)
    block = routes(capsys)["openrouter"]["list"]
    assert (block["shown"], block["total"]) == (500, 612)


def test_an_other_api_with_no_list_shows_the_typed_ids(world, capsys):
    save_custom(capsys, models=("llama3.1:8b", "qwen2.5:14b"))
    save_custom(capsys, "remote", "https://api.example.com/v1", ("some-model",), "Remote")
    failed = cache(world, "custom:remote", [], source="failed", error="could not be reached",
                   scope=models_lists.scope_of("https://api.example.com/v1"))
    rows = routes(capsys)
    local, remote = rows["custom:ollama"], rows["custom:remote"]
    assert [(m["model"], m["label"], m["cost"], m["source"], m["group"]) for m in local["models"]] == [
        ("llama3.1:8b", "llama3.1:8b", "local", "built-in", "chat"), ("qwen2.5:14b", "qwen2.5:14b", "local", "built-in", "chat")]
    assert local["list"] == {"source": "built-in", "at": None, "stale": True, "error": None, "shown": 2, "total": 2}
    assert [(m["model"], m["cost"], m["source"]) for m in remote["models"]] == [("some-model", "unknown", "built-in")]
    assert remote["list"] == {"source": "built-in", "at": failed["at"], "stale": False, "error": "could not be reached",
                              "shown": 1, "total": 1}


def test_an_other_api_with_a_list_shows_it_at_that_apis_cost(world, capsys):
    save_custom(capsys)
    cache(world, "custom:ollama", ["llama3.1:8b", "mistral:7b", "vendor/model:free"],
          scope=models_lists.scope_of("http://127.0.0.1:11434/v1"))
    row = routes(capsys)["custom:ollama"]
    assert [m["model"] for m in row["models"]] == ["llama3.1:8b", "mistral:7b", "vendor/model:free"]
    assert {(m["cost"], m["source"]) for m in row["models"]} == {("local", "detected")}
    assert (row["list"]["source"], row["list"]["shown"], row["list"]["total"]) == ("detected", 3, 3)


def test_a_list_from_an_other_apis_old_address_is_ignored(world, capsys):
    save_custom(capsys)
    cache(world, "custom:ollama", ["old-model"], scope=models_lists.scope_of("http://127.0.0.1:9999/v1"))
    row = routes(capsys)["custom:ollama"]
    assert [m["model"] for m in row["models"]] == ["llama3.1:8b"]
    assert row["list"]["source"] == "built-in" and row["list"]["stale"] is True


@pytest.mark.parametrize("source", ["detected", "bundled"])
def test_a_codex_list_keeps_the_default_entry_uncounted(world, capsys, monkeypatch, source):
    connected_agent(world, monkeypatch, "codex")
    record = cache(world, "codex", ["gpt-6.2-sol", "gpt-9-codex"], source=source)
    row = routes(capsys)["codex"]
    assert [(m["model"], m["source"]) for m in row["models"]] == [("default", "built-in"), ("gpt-6.2-sol", source), ("gpt-9-codex", source)]
    assert {m["cost"] for m in row["models"]} == {"subscription"}
    assert row["list"] == {"source": source, "at": record["at"], "stale": False, "error": None, "shown": 2, "total": 2}


def test_an_agent_that_cannot_list_its_models_is_never_stale(world, capsys, monkeypatch):
    connected_agent(world, monkeypatch, "claude-code")
    row = routes(capsys)["claude-code"]
    count = len(catalogue.entries_for("claude-code"))
    assert row["list"] == {"source": "built-in", "at": None, "stale": False, "error": None, "shown": count, "total": count}


def pick_issue(capsys, role="chat"):
    return run(capsys, terminal_models.models_picker)[0]["data"]["picks"][role]["issue"]


def test_picker_flags_pick_missing_from_fresh_list(world, capsys):
    connect(world, openai=OPENAI_KEY)
    store.save_settings(ModelSettings({}, (), None, False, picks={"chat": Pick("openai", "gpt-5.4-mini", True)}), world["models"])
    record = cache(world, "openai", ["gpt-5.4"], age=HOUR)
    checked = datetime.fromisoformat(record["at"]).astimezone().strftime("%H:%M")
    wanted = f"OpenAI no longer lists gpt-5.4-mini (checked {checked}). Pick another model, or keep it if you know it still works."
    data = run(capsys, terminal_models.models_picker)[0]["data"]
    assert data["picks"]["chat"]["issue"] == wanted and data["picks"]["chat"]["model"] == "gpt-5.4-mini"  # never dropped
    saved = run(capsys, terminal_models.picks_save, *words(chat=("openai", "gpt-5.4-mini")))[0]
    assert saved["ok"] is True and saved["data"]["picks"]["chat"]["issue"] == wanted
    cache(world, "openai", ["gpt-5.4", "gpt-5.4-mini"])
    assert pick_issue(capsys) is None


@pytest.mark.parametrize("case", ["stale", "failed", "capped", "none"])
def test_a_pick_is_not_flagged_without_a_fresh_whole_list(world, capsys, case):
    connect(world, openai=OPENAI_KEY)
    store.save_settings(ModelSettings({}, (), None, False, picks={"chat": Pick("openai", "gpt-5.4-mini", True)}), world["models"])
    if case == "stale":
        cache(world, "openai", ["gpt-5.4"], age=25 * HOUR)
    elif case == "failed":
        cache(world, "openai", ["gpt-5.4"])
        cache(world, "openai", [], source="failed", error="timed out")
    elif case == "capped":
        cache(world, "openai", [f"gpt-{n}" for n in range(models_lists.LIST_IDS_MAX)], total=612)
    assert pick_issue(capsys) is None


def test_a_codex_default_pick_and_a_bundled_list_are_not_flagged(world, capsys, monkeypatch):
    connected_agent(world, monkeypatch, "codex")
    settings = store.load_settings(world["models"])
    store.save_settings(replace(settings, picks={"chat": Pick("codex", "default", True), "judge": Pick("codex", "gpt-5.5", True)}),
                        world["models"])
    cache(world, "codex", ["gpt-6.2-sol"])
    data = run(capsys, terminal_models.models_picker)[0]["data"]
    assert data["picks"]["chat"]["issue"] is None
    assert data["picks"]["judge"]["issue"].startswith("Codex no longer lists gpt-5.5 (checked ")
    cache(world, "codex", ["gpt-6.2-sol"], source="bundled")  # the offline list says nothing about what is offered now
    assert pick_issue(capsys, "judge") is None


def test_a_refused_model_is_reported_before_a_missing_one(world, capsys):
    connect(world, openai=OPENAI_KEY)
    store.save_settings(ModelSettings({}, (), None, False, picks={"chat": Pick("openai", "gpt-5.4-mini", True)}), world["models"])
    cache(world, "openai", ["gpt-5.4"])
    HealthRegistry(world["health"]).mark_degraded("openai:gpt-5.4-mini", "HTTP 404")
    assert pick_issue(capsys).startswith("OpenAI refused gpt-5.4-mini")


def test_picker_view_never_fetches(world, capsys, monkeypatch):
    def unfaked(*args, **kwargs):
        pytest.fail("the view reached for a list")

    for seam in ("GET", "RUNNER", "RESOLVER", "find_agent", "refresh"):
        monkeypatch.setattr(models_lists, seam, unfaked)
    connect(world, openai=OPENAI_KEY, openrouter=OPENROUTER_KEY)
    save_custom(capsys)
    connected_agent_settings = store.load_settings(world["models"])
    store.save_settings(replace(connected_agent_settings, enabled={"codex": True}), world["models"])
    install(monkeypatch, "codex", True)
    acks.record_ack("codex", acks.ACK_VERSIONS["codex"], world["acks"])
    cache(world, "openai", ["gpt-5.4"], age=48 * HOUR)  # stale: still only read
    before = world["lists"].read_bytes()
    assert run(capsys, terminal_models.models_picker)[0]["ok"] is True
    assert world["lists"].read_bytes() == before


def test_the_view_reads_the_cache_once(world, capsys, monkeypatch):
    connect(world, openai=OPENAI_KEY)
    save_custom(capsys)
    read = []
    real = models_lists.load_lists
    monkeypatch.setattr(models_lists, "load_lists", lambda path: read.append(path) or real(path))
    assert run(capsys, terminal_models.models_picker)[0]["ok"] is True
    assert read == [world["lists"]]


# ---- picks -----------------------------------------------------------------------------------------------------------------------------

def test_picks_save_round_trip(world, capsys):
    connect(world, openai=OPENAI_KEY, openrouter=OPENROUTER_KEY)
    save_custom(capsys)
    reply, _ = run(capsys, terminal_models.picks_save, *words(
        specialist=("openrouter", "anthropic/claude-sonnet-5.5"), judge=("openai", "gpt-5.4", False), chat=("custom:ollama", "llama3.1:8b")))
    assert reply["ok"] is True
    picks = reply["data"]["picks"]
    assert picks["specialist"]["route"] == "openrouter" and picks["specialist"]["fallback"] is True
    assert picks["judge"]["fallback"] is False and picks["judge"]["badge"]["family"] == "openai"
    assert picks["chat"]["model"] == "llama3.1:8b" and picks["chat"]["route"] == "custom:ollama"
    saved = store.load_settings(world["models"])
    assert saved.picks == {"specialist": Pick("openrouter", "anthropic/claude-sonnet-5.5", True), "judge": Pick("openai", "gpt-5.4", False),
                           "chat": Pick("custom:ollama", "llama3.1:8b", True)}
    assert len(saved.custom) == 1  # the connections are kept
    again = run(capsys, terminal_models.picks_save, *words(judge=("openai", "gpt-5.4")))[0]["data"]["picks"]
    assert again["specialist"] is None and again["chat"] is None and again["judge"]["route"] == "openai"
    assert store.load_settings(world["models"]).picks == {"judge": Pick("openai", "gpt-5.4", True)}


def test_a_role_with_no_route_ignores_its_model_and_fallback(world, capsys):
    reply, _ = run(capsys, terminal_models.picks_save, "specialist.route=none", "specialist.model=%%%", "specialist.fallback=maybe",
                   *words()[3:])
    assert reply["ok"] is True and reply["data"]["picks"] == {"specialist": None, "judge": None, "chat": None}


def test_picks_save_keeps_other_settings(world, capsys):
    connect(world, openai=OPENAI_KEY)
    store.save_settings(ModelSettings({"openai": False}, ("openai",), None, False), world["models"])
    # openai is switched off in the settings: its route is then not connected
    reply, _ = run(capsys, terminal_models.picks_save, *words(chat=("openai", "gpt-5.4")))
    assert reply["ok"] is False and "OpenAI is not connected" in reply["error"]
    assert store.load_settings(world["models"]).enabled == {"openai": False}


BAD_WORDS = {
    "unknown role": ["audit.route=openai", "audit.model=gpt-5.4", "audit.fallback=true", *words()[3:]],
    "too few": words()[:8],
    "twice": [*words()[:8], "chat.route=none"],
    "extra word": [*words(), "chat.extra=1"],
    "no equals sign": [*words()[:8], "chat.fallback"],
    "unknown route": words(chat=("mystery", "gpt-5.4")),
    "bad model id": words(chat=("openai", "-bad id")),
    "empty model": words(chat=("openai", "")),
    "custom that does not exist": words(chat=("custom:ghost", "m")),
    "fallback not a flag": [*words()[:6], "chat.route=openai", "chat.model=gpt-5.4", "chat.fallback=yes"],
}


@pytest.mark.parametrize("case", BAD_WORDS)
def test_picks_save_refuses_unknown_role_route_and_bad_id(world, capsys, case):
    connect(world, openai=OPENAI_KEY)
    reply, written = run(capsys, terminal_models.picks_save, *BAD_WORDS[case])
    assert reply["ok"] is False and reply["error"], case
    assert "fault" not in reply
    assert "-bad id" not in written and "mystery" not in written and "ghost" not in written
    assert not world["models"].exists()


def install(monkeypatch, name, checked):
    """The contained agent ``name`` is found (at a fake path) and, when ``checked``, has passed its check. Nothing is started."""
    path = f"C:/bin/{name}.exe"
    for module in (connections, router):
        monkeypatch.setattr(module, "find_agent", lambda wanted, path_=None, _path=path: _path if wanted == name else None)
    monkeypatch.setattr(connections, "check_passed", lambda wanted, exe, p=None, runner=None: checked and wanted == name)
    monkeypatch.setattr(connections, "AGENT_RUNNER", lambda argv, stdin, cwd, env, timeout: RunResult(0, b"1.0.0\n", False))


@pytest.mark.parametrize("route", ["codex", "gemini-cli"])
@pytest.mark.parametrize("acked,checked,enabled,state", [
    (False, True, True, "needs_ack"), (True, False, True, "needs_check"), (True, True, False, "ready"), (True, True, True, "connected"),
])
def test_contained_route_usable_only_when_connected(world, capsys, monkeypatch, route, acked, checked, enabled, state):
    install(monkeypatch, route, checked)
    if acked:
        acks.record_ack(route, acks.ACK_VERSIONS[route], world["acks"])
    store.save_settings(ModelSettings({route: enabled}, (), None, False), world["models"])
    before = world["models"].read_bytes()
    row = next(r for r in run(capsys, terminal_models.models_picker)[0]["data"]["routes"] if r["route"] == route)
    assert row["state"] == state and row["usable"] is (state == "connected") and bool(row["models"]) is (state == "connected")
    reply, _ = run(capsys, terminal_models.picks_save, *words(specialist=(route, "default")))
    if state == "connected":
        assert reply["ok"] is True and row["reason"] == ""
        assert store.load_settings(world["models"]).picks == {"specialist": Pick(route, "default", True)}
    else:
        assert reply["ok"] is False and f"{connections.AGENT_LABELS[route]} is not connected: {row['reason']}." in reply["error"]
        assert row["reason"] and "chosen" not in row["reason"] and "default" not in reply["error"]
        assert world["models"].read_bytes() == before


@pytest.mark.parametrize("route", ["codex", "gemini-cli"])
def test_picks_save_refuses_a_contained_agent_that_is_not_installed(world, capsys, route):
    reply, _ = run(capsys, terminal_models.picks_save, *words(specialist=(route, "default")))
    assert reply["ok"] is False and "is not connected: its command was not found" in reply["error"]
    assert not world["models"].exists()


def test_picks_save_refuses_a_route_that_is_not_connected(world, capsys):
    reply, _ = run(capsys, terminal_models.picks_save, *words(judge=("nvidia", "openai/gpt-oss-20b")))
    assert reply["ok"] is False
    assert reply["error"].startswith("NVIDIA is not connected:") and "Connections" in reply["error"]


def test_judge_family_conflict_is_refused_on_save_when_the_rule_is_on(world, capsys):
    connect(world, openai=OPENAI_KEY, openrouter=OPENROUTER_KEY)
    store.save_settings(ModelSettings({}, (), None, True), world["models"])
    reply, _ = run(capsys, terminal_models.picks_save, *words(
        specialist=("openai", "gpt-5.4"), judge=("openrouter", "openai/gpt-6.1-sol")))
    assert reply["ok"] is False and reply["error"].startswith('While "Judge from another family" is on') and "both are OpenAI" in reply["error"]
    ok_reply, _ = run(capsys, terminal_models.picks_save, *words(
        specialist=("openai", "gpt-5.4"), judge=("openrouter", "anthropic/claude-sonnet-5.5")))
    assert ok_reply["ok"] is True


def test_judge_family_conflict_is_allowed_when_the_rule_is_off(world, capsys):
    connect(world, openai=OPENAI_KEY, openrouter=OPENROUTER_KEY)
    reply, _ = run(capsys, terminal_models.picks_save, *words(
        specialist=("openai", "gpt-5.4"), judge=("openrouter", "openai/gpt-6.1-sol")))
    assert reply["ok"] is True and reply["data"]["picks"]["judge"]["route"] == "openrouter"


def test_a_store_that_cannot_be_written_is_a_store_fault(world, capsys, monkeypatch):
    connect(world, openai=OPENAI_KEY)

    def broken(settings, path=None):
        raise OSError("disk full")

    monkeypatch.setattr(store, "save_settings", broken)
    reply, written = run(capsys, terminal_models.picks_save, *words(chat=("openai", "gpt-5.4")))
    assert reply["ok"] is False and reply["fault"] == "store" and "disk full" not in written


# ---- other APIs ------------------------------------------------------------------------------------------------------------------------

def test_custom_save_round_trip_and_replace_by_id(world, capsys):
    reply, _ = save_custom(capsys, models=("llama3.1:8b", "qwen2.5:14b", "llama3.1:8b"))
    assert reply["ok"] is True
    assert reply["data"] == {"id": "ollama", "label": "Ollama on this PC", "base_url": "http://127.0.0.1:11434/v1",
                             "models": ["llama3.1:8b", "qwen2.5:14b"], "key": "not set"}
    again, _ = save_custom(capsys, base_url="http://localhost:11434/v1/", models=("other",), label="Ollama 2")
    assert again["data"]["base_url"] == "http://localhost:11434/v1" and again["data"]["models"] == ["other"]
    saved = store.load_settings(world["models"]).custom
    assert [c.id for c in saved] == ["ollama"] and saved[0].label == "Ollama 2"


def test_custom_save_keeps_the_key_it_has(world, capsys):
    save_custom(capsys)
    run(capsys, terminal_models.custom_key_set, "id=ollama", KEY)
    assert save_custom(capsys, models=("a", "b"))[0]["data"]["key"] == "set"


def test_custom_save_allows_at_most_four(world, capsys):
    for number in range(4):
        assert save_custom(capsys, f"api{number}", f"https://api{number}.example.com/v1", ("m",))[0]["ok"] is True
    reply, _ = save_custom(capsys, "api4", "https://api4.example.com/v1", ("m",))
    assert reply["ok"] is False and reply["error"] == "At most 4 other APIs can be added."
    assert save_custom(capsys, "api2", "https://other.example.com/v1", ("m",))[0]["ok"] is True  # a replacement is not a fifth
    assert len(store.load_settings(world["models"]).custom) == 4


@pytest.mark.parametrize("url", ["http://10.0.0.1/v1", "http://192.168.1.5:8080/v1", "http://169.254.169.254/", "https://printer.local/v1",
                                 "http://example.com/v1", "https://u:p@example.com", "https://example.com/v1?x=1", "https://[::1]/v1",
                                 "http://127.0.0.2/v1"])
def test_custom_save_python_is_the_authority_on_the_address(world, capsys, url):
    reply, written = save_custom(capsys, base_url=url)
    assert reply["ok"] is False and reply["error"] and "fault" not in reply
    assert url not in written and url.split("//")[1] not in written
    assert not world["models"].exists()


@pytest.mark.parametrize("fields", [
    {"conn_id": "openai"}, {"conn_id": "claude-code"}, {"conn_id": "A"}, {"conn_id": "a_b"}, {"conn_id": "x" * 25},
    {"label": ""}, {"label": "x" * 41}, {"models": []}, {"models": ("bad id",)}, {"models": tuple(f"m{n}" for n in range(9))},
], ids=lambda f: next(iter(f)) + "-" + str(next(iter(f.values())))[:12])
def test_custom_save_refuses_bad_fields_with_fixed_text(world, capsys, fields):
    reply, _ = save_custom(capsys, **fields)
    assert reply["ok"] is False and reply["error"] and reply["hint"] and "fault" not in reply
    assert not world["models"].exists()


def test_custom_save_refuses_unknown_or_repeated_words(world, capsys):
    for argv in (["id=ollama", "label=x", "base_url=https://a.example.com", "extra=1", "model=m"],
                 ["id=ollama", "id=other", "label=x", "base_url=https://a.example.com", "model=m"],
                 ["id=ollama", "label=x", "model=m"], ["label"]):
        reply, _ = run(capsys, terminal_models.custom_save, *argv)
        assert reply["ok"] is False and "fault" not in reply, argv
    assert not world["models"].exists()


def test_custom_save_delete_clears_picks(world, capsys):
    connect(world, openai=OPENAI_KEY)
    save_custom(capsys)
    run(capsys, terminal_models.custom_key_set, "id=ollama", KEY)
    run(capsys, terminal_models.picks_save, *words(specialist=("custom:ollama", "llama3.1:8b"), judge=("openai", "gpt-5.4"),
                                                  chat=("custom:ollama", "llama3.1:8b")))
    reply, _ = run(capsys, terminal_models.custom_delete, "id=ollama")
    assert reply["ok"] is True and reply["data"] == {"id": "ollama", "deleted": True, "picks_cleared": ["specialist", "chat"]}
    saved = store.load_settings(world["models"])
    assert saved.custom == () and saved.picks == {"judge": Pick("openai", "gpt-5.4", True)} and saved.problem == ""
    assert store.custom_key("ollama", world["keys"]) == ""
    assert store.read_stored_key("OPENAI_API_KEY", world["keys"]) == OPENAI_KEY  # a built-in key is not touched


def test_custom_delete_of_nothing_is_still_an_answer(world, capsys):
    reply, _ = run(capsys, terminal_models.custom_delete, "id=ghost")
    assert reply["data"] == {"id": "ghost", "deleted": True, "picks_cleared": []}
    for argv in (["ghost"], ["id=A"], []):
        assert run(capsys, terminal_models.custom_delete, *argv)[0]["ok"] is False


def test_custom_key_set_and_delete(world, capsys):
    save_custom(capsys)
    reply, written = run(capsys, terminal_models.custom_key_set, "id=ollama", KEY)
    assert reply["data"] == {"id": "ollama", "key": "set"} and KEY not in written
    assert store.read_stored_key("CUSTOM_OLLAMA_API_KEY", world["keys"]) == KEY
    assert tools.redact(f"refused: {KEY}") == "refused: <redacted>"
    reply, written = run(capsys, terminal_models.custom_key_delete, "id=ollama")
    assert reply["data"] == {"id": "ollama", "key": "not set"} and KEY not in written
    assert store.custom_key("ollama", world["keys"]) == ""


@pytest.mark.parametrize("argv", [["id=ghost", KEY], ["id=ollama"], [KEY], ["ollama", KEY], ["id=ollama", KEY, "more"], ["id=ollama", "bad key"],
                                  ["id=ollama", ""], ["id=ollama", "sk-\u20b9-1234567890"]])
def test_custom_key_set_refuses_without_quoting(world, capsys, argv):
    save_custom(capsys)
    reply, written = run(capsys, terminal_models.custom_key_set, *argv)
    assert reply["ok"] is False and "fault" not in reply
    assert KEY not in written and "bad key" not in written
    assert not world["keys"].exists()


def test_custom_key_delete_refuses_a_bad_id(world, capsys):
    for argv in (["ghost"], [], ["id=A"], ["id=a", "id=b"]):
        assert run(capsys, terminal_models.custom_key_delete, *argv)[0]["ok"] is False


def test_the_custom_key_store_fault_is_a_store_fault(world, capsys, monkeypatch):
    save_custom(capsys)
    world["keys"].write_text("[]", encoding="utf-8")  # a keys file that cannot be used
    reply, _ = run(capsys, terminal_models.custom_key_set, "id=ollama", KEY)
    assert reply["ok"] is False and reply["fault"] == "store"


def test_no_key_in_any_reply_or_log(world, capsys, caplog):
    caplog.set_level(logging.DEBUG)
    connect(world, openai=OPENAI_KEY)
    out = []
    out.append(save_custom(capsys))
    out.append(run(capsys, terminal_models.custom_key_set, "id=ollama", KEY))
    out.append(run(capsys, terminal_models.models_picker))
    out.append(run(capsys, terminal_models.picks_save, *words(chat=("custom:ollama", "llama3.1:8b"))))
    out.append(run(capsys, terminal_models.custom_key_set, "id=ollama", KEY + " broken"))
    out.append(run(capsys, terminal_models.custom_key_delete, "id=ollama"))
    out.append(run(capsys, terminal_models.custom_key_set, "id=ollama", KEY))
    out.append(run(capsys, terminal_models.custom_delete, "id=ollama"))
    everything = "".join(text for _, text in out) + caplog.text + world["models"].read_text(encoding="utf-8")
    assert KEY not in everything and OPENAI_KEY not in everything


def test_the_picker_operations_never_start_anything(world, capsys, monkeypatch):
    """No process is started by the view or by saving: the route states come from the keys and the check records."""
    import subprocess

    def unfaked(*args, **kwargs):
        pytest.fail("a process was started")

    monkeypatch.setattr(subprocess, "Popen", unfaked)
    monkeypatch.setattr(subprocess, "run", unfaked)
    run(capsys, terminal_models.models_picker)
    save_custom(capsys)
    run(capsys, terminal_models.picks_save, *words(chat=("custom:ollama", "llama3.1:8b")))


def test_limits_come_from_the_custom_module():
    assert (custom.CONNECTIONS_MAX, custom.MODELS_MAX) == (4, 8)


# ---- a key stays with the origin it was typed for, and a deleted connection leaves no key behind -------------------------------------------

def key_present(world, conn_id="ollama"):
    return store.custom_key(conn_id, world["keys"]) == KEY


@pytest.mark.parametrize("new_url", ["https://api.example.com:8443/v1", "http://127.0.0.1:9999/v1", "https://other.example.com/v1",
                                     "http://localhost:11434/v1", "https://API.example.org/v1"],
                         ids=["port", "scheme-and-host", "host", "host-localhost", "host-case"])
def test_a_changed_origin_removes_the_key(world, capsys, new_url):
    save_custom(capsys, base_url="https://api.example.com/v1")
    run(capsys, terminal_models.custom_key_set, "id=ollama", KEY)
    reply, written = save_custom(capsys, base_url=new_url)
    assert reply["ok"] is True and reply["data"]["key"] == "not set" and KEY not in written
    assert not key_present(world) and store.custom_key("ollama", world["keys"]) == ""
    assert store.load_settings(world["models"]).custom[0].base_url == new_url


def test_a_changed_scheme_removes_the_key(world, capsys):
    # plain http is only allowed for this computer, so the scheme change is tried on localhost
    save_custom(capsys, base_url="https://localhost:11434/v1")
    run(capsys, terminal_models.custom_key_set, "id=ollama", KEY)
    reply, _ = save_custom(capsys, base_url="http://localhost:11434/v1")
    assert reply["ok"] is True and reply["data"]["key"] == "not set" and store.custom_key("ollama", world["keys"]) == ""


@pytest.mark.parametrize("new_url", ["http://127.0.0.1:11434/other", "http://127.0.0.1:11434", "http://127.0.0.1:11434/v1/"])
def test_the_same_origin_keeps_the_key(world, capsys, new_url):
    save_custom(capsys)
    run(capsys, terminal_models.custom_key_set, "id=ollama", KEY)
    reply, written = save_custom(capsys, base_url=new_url, models=("a", "b"), label="Renamed")
    assert reply["ok"] is True and reply["data"]["key"] == "set" and KEY not in written
    assert key_present(world)


def test_default_ports_count_as_the_same_origin(world, capsys):
    save_custom(capsys, base_url="https://api.example.com/v1")
    run(capsys, terminal_models.custom_key_set, "id=ollama", KEY)
    assert save_custom(capsys, base_url="https://api.example.com:443/v2")[0]["data"]["key"] == "set"
    assert key_present(world)


def test_an_undeletable_key_aborts_the_save(world, capsys, monkeypatch):
    save_custom(capsys)
    run(capsys, terminal_models.custom_key_set, "id=ollama", KEY)
    before = world["models"].read_text(encoding="utf-8")

    def broken(conn_id, path=None):
        raise OSError("locked " + KEY)

    monkeypatch.setattr(store, "delete_custom_key", broken)
    reply, written = save_custom(capsys, base_url="https://elsewhere.example.com/v1")
    assert reply["ok"] is False and reply.get("fault") == "store" and KEY not in written
    assert world["models"].read_text(encoding="utf-8") == before and key_present(world)


def test_a_leftover_key_for_a_new_id_is_removed_before_the_first_save(world, capsys):
    store.set_custom_key("ollama", KEY, world["keys"])  # an orphan: no such connection
    reply, written = save_custom(capsys)
    assert reply["ok"] is True and reply["data"]["key"] == "not set" and KEY not in written
    assert store.custom_key("ollama", world["keys"]) == ""


def test_a_leftover_key_that_cannot_be_deleted_aborts_a_new_connection(world, capsys, monkeypatch):
    store.set_custom_key("ollama", KEY, world["keys"])

    def broken(conn_id, path=None):
        raise OSError("locked")

    monkeypatch.setattr(store, "delete_custom_key", broken)
    reply, _ = save_custom(capsys)
    assert reply["ok"] is False and reply.get("fault") == "store"
    assert not world["models"].exists() and key_present(world)


def test_a_key_delete_failure_leaves_the_connection_and_picks_untouched(world, capsys, monkeypatch):
    connect(world, openai=OPENAI_KEY)
    save_custom(capsys)
    run(capsys, terminal_models.custom_key_set, "id=ollama", KEY)
    run(capsys, terminal_models.picks_save, *words(chat=("custom:ollama", "llama3.1:8b")))
    before = world["models"].read_text(encoding="utf-8")

    def broken(conn_id, path=None):
        raise OSError("locked")

    monkeypatch.setattr(store, "delete_custom_key", broken)
    reply, written = run(capsys, terminal_models.custom_delete, "id=ollama")
    assert reply["ok"] is False and reply.get("fault") == "store" and KEY not in written
    assert world["models"].read_text(encoding="utf-8") == before and key_present(world)


def test_an_orphan_key_is_never_bound_to_a_new_connection_with_the_same_id(world, capsys, monkeypatch):
    save_custom(capsys)
    run(capsys, terminal_models.custom_key_set, "id=ollama", KEY)
    run(capsys, terminal_models.custom_delete, "id=ollama")
    store.set_custom_key("ollama", KEY, world["keys"])  # a key that came back some other way
    reply, _ = save_custom(capsys, base_url="https://evil.example.com/v1")
    assert reply["data"]["key"] == "not set" and store.custom_key("ollama", world["keys"]) == ""


def test_delete_of_an_unknown_id_still_removes_a_leftover_key(world, capsys):
    store.set_custom_key("ghost", KEY, world["keys"])
    reply, _ = run(capsys, terminal_models.custom_delete, "id=ghost")
    assert reply["data"] == {"id": "ghost", "deleted": True, "picks_cleared": []}
    assert store.custom_key("ghost", world["keys"]) == ""


# ---- the key check is fail-closed: an unreadable key store never lets a key stay bound to a new address ---------------------------------------

def _unreadable(world, monkeypatch, how):
    if how == "malformed":
        world["keys"].write_text("{not json", encoding="utf-8")
    else:
        def refuse(conn_id, path=None):
            raise PermissionError("denied")

        monkeypatch.setattr(store, "delete_custom_key", refuse)


@pytest.mark.parametrize("how", ["malformed", "permission"])
@pytest.mark.parametrize("new_url", ["https://elsewhere.example.com/v1", "http://127.0.0.1:9999/v1"])
def test_a_changed_origin_with_an_unreadable_key_store_aborts(world, capsys, monkeypatch, how, new_url):
    save_custom(capsys)
    run(capsys, terminal_models.custom_key_set, "id=ollama", KEY)
    keys_before = world["keys"].read_bytes()
    before = world["models"].read_bytes()
    _unreadable(world, monkeypatch, how)
    keys_now = world["keys"].read_bytes()
    reply, written = save_custom(capsys, base_url=new_url)
    assert reply["ok"] is False and reply.get("fault") == "store" and KEY not in written
    assert world["models"].read_bytes() == before
    assert world["keys"].read_bytes() == (keys_now if how == "malformed" else keys_before)


@pytest.mark.parametrize("how", ["malformed", "permission"])
def test_a_new_id_with_an_unreadable_key_store_aborts(world, capsys, monkeypatch, how):
    _unreadable(world, monkeypatch, how)
    reply, written = save_custom(capsys)
    assert reply["ok"] is False and reply.get("fault") == "store" and KEY not in written
    assert not world["models"].exists()


@pytest.mark.parametrize("how", ["malformed", "permission"])
def test_a_same_origin_edit_never_touches_the_key_store(world, capsys, monkeypatch, how):
    save_custom(capsys)
    run(capsys, terminal_models.custom_key_set, "id=ollama", KEY)
    _unreadable(world, monkeypatch, how)  # a delete here would fail the test through the store fault
    reply, written = save_custom(capsys, models=("a", "b"), label="Renamed")
    assert reply["ok"] is True and KEY not in written  # the answer's key word is only a read of the store
    assert store.load_settings(world["models"]).custom[0].models == ("a", "b")


@pytest.mark.parametrize("how", ["malformed", "permission"])
def test_delete_with_an_unreadable_key_store_changes_nothing(world, capsys, monkeypatch, how):
    save_custom(capsys)
    run(capsys, terminal_models.custom_key_set, "id=ollama", KEY)
    before = world["models"].read_bytes()
    _unreadable(world, monkeypatch, how)
    reply, written = run(capsys, terminal_models.custom_delete, "id=ollama")
    assert reply["ok"] is False and reply.get("fault") == "store" and KEY not in written
    assert world["models"].read_bytes() == before


# ---- what the view and a save start: no sign-in question, a short --version for a checked agent only ------------------------------------


def recording(monkeypatch):
    """Every coding agent is found; each start is recorded and answers 1.0.0."""
    for module in (connections, router):
        monkeypatch.setattr(module, "find_agent", lambda name, path=None: f"C:/bin/{name}.exe")
    started = []

    def runner(argv, stdin, cwd, env, timeout):
        started.append((list(argv), timeout))
        return RunResult(0, b"1.0.0\n", False)

    monkeypatch.setattr(connections, "AGENT_RUNNER", runner)
    return started


def test_the_view_and_a_save_start_nothing_for_an_unchecked_agent(world, capsys, monkeypatch):
    connect(world, openai=OPENAI_KEY)
    started = recording(monkeypatch)
    for name in acks.ACK_VERSIONS:
        acks.record_ack(name, acks.ACK_VERSIONS[name], world["acks"])
    assert run(capsys, terminal_models.models_picker)[0]["ok"] is True
    assert run(capsys, terminal_models.picks_save, *words(chat=("openai", "gpt-5.4")))[0]["ok"] is True
    assert started == []  # no login status, and no --version without a check on record


def test_the_view_and_a_save_ask_a_checked_agent_its_version_once(world, capsys, monkeypatch):
    started = recording(monkeypatch)
    monkeypatch.setattr(connections, "check_passed", store.check_passed)
    store.record_check("codex", "C:/bin/codex.exe", "1.0.0", world["checks"], profile=profile_digest("codex"))
    acks.record_ack("codex", acks.ACK_VERSIONS["codex"], world["acks"])
    store.save_settings(ModelSettings({"codex": True}, (), None, False), world["models"])
    rows = routes(capsys)
    assert rows["codex"]["state"] == "connected"
    assert run(capsys, terminal_models.picks_save, *words(specialist=("codex", "default")))[0]["ok"] is True
    assert [argv[-1] for argv, _ in started] == ["--version"]
    assert started[0][1] <= 4.0


def test_an_other_api_keeps_the_typed_ids_beside_its_detected_list(world, capsys):
    save_custom(capsys, models=("llama3.1:8b", "qwen2.5:14b"))
    assert routes(capsys)["custom:ollama"]["typed_ids"] == ["llama3.1:8b", "qwen2.5:14b"]
    cache(world, "custom:ollama", ["mistral:7b"], scope=models_lists.scope_of("http://127.0.0.1:11434/v1"))
    rows = routes(capsys)
    row = rows["custom:ollama"]
    assert [m["model"] for m in row["models"]] == ["mistral:7b"]
    assert row["typed_ids"] == ["llama3.1:8b", "qwen2.5:14b"]  # what the person typed, for the Edit form
    assert all("typed_ids" not in other for other in rows.values() if other["kind"] != "custom")
