"""The helper's chat operations: history, clearing, chat settings, model settings and the set-up status."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from athena import terminal_chat, terminal_helper
from athena.agent.t_status import SUBSCRIPTION_WARNING
from athena.chat import history
from athena.chat.history import Entry
from athena.llm import acks, store

TOKEN = "PAPERTOKEN-7f3a9c1d5b2e8a40"


def run(op, *argv, capsys):
    assert op(list(argv)) == 0
    return json.loads(capsys.readouterr().out)


@pytest.fixture(autouse=True)
def folders(tmp_path, monkeypatch):
    monkeypatch.setattr(terminal_chat, "CHAT_DIR", tmp_path / "chat")
    monkeypatch.setattr(terminal_chat, "SETTINGS_PATH", tmp_path / "chat" / "settings.json")
    monkeypatch.setattr(terminal_chat, "MODELS_PATH", tmp_path / "models.json")
    monkeypatch.setattr(terminal_chat, "ACKS_PATH", tmp_path / "agent_acks.json")


def now():
    return datetime.now(timezone.utc).isoformat()


def test_history_op_never_shows_a_secret(capsys, tmp_path):
    root = tmp_path / "chat"
    card = {"id": "0123456789abcdef", "kind": "paper_order", "tool": "trade_confirm", "title": "Place this paper order?",
            "lines": ["BUY 5 SBIN"], "secret": TOKEN, "token": TOKEN}
    history.append(Entry(at=now(), role="user", text="hello"), root)
    history.append(Entry(at=now(), role="card", text="Place this paper order?", tool="trade_confirm", args={"token": TOKEN}, card=card), root)
    # a hand-edited day file holding a secret in the text
    path = next(root.glob("*.jsonl"))
    path.write_text(path.read_text(encoding="utf-8").replace("hello", f"hello Authorization: Bearer {TOKEN}"), encoding="utf-8")
    out = run(terminal_chat.chat_history, capsys=capsys)
    assert out["ok"] and out["data"]["problem"] == ""
    text = json.dumps(out)
    assert TOKEN not in text and "secret" not in text
    assert out["data"]["entries"][1]["card"] == {"id": "0123456789abcdef", "kind": "paper_order", "title": "Place this paper order?", "lines": ["BUY 5 SBIN"],
                                                 "open": False}


def test_a_card_is_open_while_it_waits_for_a_click_and_not_after(capsys, tmp_path):
    root = tmp_path / "chat"
    stamp = datetime.now(timezone.utc)
    for number, age in ((1, 1000), (0, 0)):  # the old one first: saving a card drops those far from its own time
        card_id = f"{number:016x}"
        created = (stamp - timedelta(seconds=age)).isoformat()
        history.save_pending(history.Pending(card_id, "tool", "backtest", {}, 5, created), root)
        history.append(Entry(at=now(), role="card", text="Run a backtest?", card={"id": card_id, "kind": "tool", "title": "Run a backtest?", "lines": ["x"]}), root)
    history.append(Entry(at=now(), role="card", text="Gone", card={"id": "f" * 16, "kind": "tool", "title": "Gone", "lines": []}), root)
    opened = lambda: [e["card"]["open"] for e in run(terminal_chat.chat_history, capsys=capsys)["data"]["entries"]]  # noqa: E731
    assert opened() == [False, True, False]
    history.take_pending(f"{0:016x}", root)
    assert opened() == [False, False, False]


def test_a_long_entry_is_cut_with_the_marker_the_live_answer_uses(capsys, tmp_path):
    history.append(Entry(at=now(), role="assistant", text="x" * 9000), tmp_path / "chat")
    text = run(terminal_chat.chat_history, capsys=capsys)["data"]["entries"][0]["text"]
    assert text == "x" * history.PAGE_TEXT_CHARS + history.CUT_MARKER


def test_history_op_names_a_damaged_file_without_its_content(capsys, tmp_path):
    root = tmp_path / "chat"
    history.append(Entry(at=now(), role="user", text="hello"), root)
    next(root.glob("*.jsonl")).write_text("SECRETCONTENT not json\n", encoding="utf-8")
    out = run(terminal_chat.chat_history, capsys=capsys)
    assert out["data"]["entries"] == [] and out["data"]["problem"] and "SECRETCONTENT" not in json.dumps(out)


def test_clear_deletes_the_days_and_says_how_many(capsys, tmp_path):
    history.append(Entry(at=now(), role="user", text="hello"), tmp_path / "chat")
    assert run(terminal_chat.chat_clear, capsys=capsys)["data"] == {"deleted": 1}
    assert run(terminal_chat.chat_history, capsys=capsys)["data"]["entries"] == []


def test_chat_settings_are_read_and_written_by_name(capsys):
    assert run(terminal_chat.chat_settings_get, capsys=capsys)["data"] == {"broker_tools": False, "allow_free_private": False, "always_use_model": False, "problem": ""}
    assert run(terminal_chat.chat_settings_set, "broker_tools=true", capsys=capsys)["data"] == {"broker_tools": True, "allow_free_private": False, "always_use_model": False}
    assert run(terminal_chat.chat_settings_set, "broker_tools=true", "allow_free_private=true", capsys=capsys)["data"]["allow_free_private"] is True
    assert run(terminal_chat.chat_settings_set, "broker_tools=false", capsys=capsys)["data"] == {"broker_tools": False, "allow_free_private": True, "always_use_model": False}
    for bad in (["broker_tools=yes"], [], ["broker_tools=true", "broker_tools=false"], ["x=true"], ["broker_tools"], ["allow_free_private=maybe"]):
        assert run(terminal_chat.chat_settings_set, *bad, capsys=capsys)["ok"] is False, bad


def test_chat_settings_set_needs_no_broker_tools_and_keeps_what_is_not_named(capsys):
    run(terminal_chat.chat_settings_set, "broker_tools=true", "always_use_model=true", capsys=capsys)
    only_free = run(terminal_chat.chat_settings_set, "allow_free_private=true", capsys=capsys)
    assert only_free["ok"] is True and only_free["data"] == {"broker_tools": True, "allow_free_private": True, "always_use_model": True}
    only_always = run(terminal_chat.chat_settings_set, "always_use_model=false", capsys=capsys)["data"]
    assert only_always == {"broker_tools": True, "allow_free_private": True, "always_use_model": False}
    before = terminal_chat.SETTINGS_PATH.read_bytes()
    assert run(terminal_chat.chat_settings_set, "allow_free_private=yes", capsys=capsys)["ok"] is False  # a value that is named is still checked
    assert terminal_chat.SETTINGS_PATH.read_bytes() == before


def test_chat_settings_set_accepts_always_use_model(capsys):
    on = run(terminal_chat.chat_settings_set, "broker_tools=false", "always_use_model=true", capsys=capsys)
    assert on["data"] == {"broker_tools": False, "allow_free_private": False, "always_use_model": True}
    kept = run(terminal_chat.chat_settings_set, "broker_tools=true", capsys=capsys)["data"]  # not named: stays as it was
    assert kept["always_use_model"] is True
    before = terminal_chat.SETTINGS_PATH.read_bytes()
    for bad in (["broker_tools=true", "always_use_model=yes"], ["broker_tools=true", "always_use_model=true", "always_use_model=false"]):
        assert run(terminal_chat.chat_settings_set, *bad, capsys=capsys)["ok"] is False, bad
    assert terminal_chat.SETTINGS_PATH.read_bytes() == before  # a refused request leaves the file as it was
    assert run(terminal_chat.chat_settings_get, capsys=capsys)["data"]["always_use_model"] is True


def saved(tmp_path):
    return store.load_settings(tmp_path / "models.json")


def test_settings_save_refuses_an_agent_without_the_acknowledgement(capsys, tmp_path):
    out = run(terminal_chat.models_settings_save, "enable=claude-code", "agent=claude-code", capsys=capsys)
    assert out["ok"] is False and out["error"] == SUBSCRIPTION_WARNING
    assert saved(tmp_path) is None, "nothing was written"
    assert run(terminal_chat.models_settings_save, "enable=claude-code", "acknowledged=false", capsys=capsys)["ok"] is False
    assert run(terminal_chat.models_settings_save, "enable=claude-code", "acknowledged=true", capsys=capsys)["ok"]
    assert saved(tmp_path).enabled == {"claude-code": True}
    # already on: saving again needs no new acknowledgement; switching off never does
    assert run(terminal_chat.models_settings_save, "enable=claude-code", "judge_other_family=true", capsys=capsys)["ok"]
    assert run(terminal_chat.models_settings_save, "disable=claude-code", capsys=capsys)["ok"]


@pytest.mark.parametrize("name", ["codex", "gemini-cli"])
def test_enable_contained_needs_stored_ack(capsys, tmp_path, name):
    for words in ([f"enable={name}"], [f"enable={name}", "acknowledged=true"], ["enable=claude-code", f"enable={name}", "acknowledged=true"]):
        out = run(terminal_chat.models_settings_save, *words, capsys=capsys)
        assert out["ok"] is False and out["error"] == terminal_chat.CONTAINED_NEEDS_ACK, words
        assert saved(tmp_path) is None, "nothing was written"
    acks.record_ack(name, acks.ACK_VERSIONS[name], tmp_path / "agent_acks.json")
    assert run(terminal_chat.models_settings_save, f"enable={name}", capsys=capsys)["ok"]  # the stored acknowledgement is enough
    assert saved(tmp_path).enabled == {name: True}
    acks.forget_ack(name, tmp_path / "agent_acks.json")
    assert run(terminal_chat.models_settings_save, f"enable={name}", capsys=capsys)["ok"] is False  # already on: still refused without it
    assert run(terminal_chat.models_settings_save, f"disable={name}", capsys=capsys)["ok"]  # switching off never needs it
    assert saved(tmp_path).enabled == {name: False}


@pytest.mark.parametrize("name", ["codex", "gemini-cli"])
def test_agent_cannot_be_contained(capsys, tmp_path, name):
    acks.record_ack(name, acks.ACK_VERSIONS[name], tmp_path / "agent_acks.json")
    out = run(terminal_chat.models_settings_save, f"agent={name}", "acknowledged=true", capsys=capsys)
    assert out["ok"] is False
    assert out["error"] == "Codex and Gemini CLI can be picked for a role in Models for the analysis; they do not lead every role."
    assert saved(tmp_path) is None


def test_settings_save_writes_enabled_order_agent_and_judge(capsys, tmp_path):
    out = run(terminal_chat.models_settings_save, "enable=openai", "disable=nvidia", "order=openrouter,openai", "agent=claude-code",
              "judge_other_family=true", capsys=capsys)
    assert out["ok"]
    settings = saved(tmp_path)
    assert (settings.enabled, settings.order, settings.agent, settings.judge_other_family) == (
        {"openai": True, "nvidia": False}, ("openrouter", "openai"), "claude-code", True)
    run(terminal_chat.models_settings_save, "agent=none", "order=", "judge_other_family=false", capsys=capsys)
    settings = saved(tmp_path)
    assert (settings.agent, settings.order, settings.judge_other_family, settings.enabled) == (None, (), False, {"openai": True, "nvidia": False})


def test_turning_judge_rule_on_with_conflicting_picks_is_refused(capsys, tmp_path):
    picks = {"specialist": store.Pick("claude-code", "opus", True), "judge": store.Pick("claude-code", "sonnet", True)}
    store.save_settings(store.ModelSettings({}, (), None, False, picks=picks), tmp_path / "models.json")
    out = run(terminal_chat.models_settings_save, "judge_other_family=true", capsys=capsys)
    assert out["ok"] is False and out["error"].startswith('While "Judge from another family" is on') and "both are Anthropic" in out["error"]
    assert saved(tmp_path).judge_other_family is False and saved(tmp_path).picks == picks, "nothing was written"
    # switching it off, or leaving it as it is, is not refused
    assert run(terminal_chat.models_settings_save, "judge_other_family=false", capsys=capsys)["ok"]
    assert run(terminal_chat.models_settings_save, "order=openai", capsys=capsys)["ok"]
    # a judge of another family is not a conflict
    other = {**picks, "judge": store.Pick("openai", "gpt-5.4", True)}
    store.save_settings(store.ModelSettings({}, (), None, False, picks=other), tmp_path / "models.json")
    assert run(terminal_chat.models_settings_save, "judge_other_family=true", capsys=capsys)["ok"]
    assert saved(tmp_path).judge_other_family is True and saved(tmp_path).picks == other


def test_turning_judge_rule_on_with_an_automatic_specialist_uses_the_first_model_of_its_chain(capsys, tmp_path, monkeypatch):
    from athena import terminal_models

    judge = {"judge": store.Pick("openai", "gpt-5.4", True)}
    store.save_settings(store.ModelSettings({}, (), None, False, picks=judge), tmp_path / "models.json")
    monkeypatch.setattr(terminal_models, "specialist_first", lambda settings: "openrouter:openai/gpt-6.1-sol")
    out = run(terminal_chat.models_settings_save, "judge_other_family=true", capsys=capsys)
    assert out["ok"] is False and "both are OpenAI" in out["error"]
    monkeypatch.setattr(terminal_models, "specialist_first", lambda settings: "openrouter:nvidia/nemotron-3-super-120b-a12b:free")
    assert run(terminal_chat.models_settings_save, "judge_other_family=true", capsys=capsys)["ok"]


@pytest.fixture
def chain_by_order(monkeypatch):
    """The first model of the analysts' chain follows the order: OpenAI leads when it is first, else NVIDIA does."""
    from athena import terminal_models

    monkeypatch.setattr(terminal_models, "specialist_first",
                        lambda settings: "openai:gpt-5.4" if settings.order[:1] == ("openai",) else "nvidia:nemotron")


def _judge_openai(tmp_path, **fields):
    store.save_settings(store.ModelSettings(fields.pop("enabled", {}), fields.pop("order", ()), None, fields.pop("rule", False),
                                            picks={"judge": store.Pick("openai", "gpt-5.4", True)}), tmp_path / "models.json")


def test_a_save_that_turns_the_rule_on_and_makes_the_conflict_in_the_same_save_is_refused(capsys, tmp_path, chain_by_order):
    _judge_openai(tmp_path)
    out = run(terminal_chat.models_settings_save, "judge_other_family=true", "order=openai", capsys=capsys)
    assert out["ok"] is False and "both are OpenAI" in out["error"]
    assert saved(tmp_path).judge_other_family is False and saved(tmp_path).order == (), "nothing was written"


def test_an_order_change_that_creates_a_conflict_while_the_rule_is_on_is_refused(capsys, tmp_path, chain_by_order):
    _judge_openai(tmp_path, rule=True)
    out = run(terminal_chat.models_settings_save, "judge_other_family=true", "order=openai", capsys=capsys)
    assert out["ok"] is False and "both are OpenAI" in out["error"]
    assert saved(tmp_path).order == ()
    assert run(terminal_chat.models_settings_save, "order=openai", capsys=capsys)["ok"] is False  # the page need not send the rule: it is on already


def test_the_hint_does_not_tell_the_owner_to_leave_a_rule_off_that_is_already_on(capsys, tmp_path, chain_by_order):
    _judge_openai(tmp_path, rule=True)
    on = run(terminal_chat.models_settings_save, "order=openai", capsys=capsys)
    assert on["ok"] is False and "leave the setting off" not in json.dumps(on) and "switch the setting off" in json.dumps(on)
    store.save_settings(store.ModelSettings({}, (), None, False, picks={"judge": store.Pick("openai", "gpt-5.4", True)}), tmp_path / "models.json")
    off = run(terminal_chat.models_settings_save, "judge_other_family=true", "order=openai", capsys=capsys)
    assert off["ok"] is False and "leave the setting off" in json.dumps(off)  # turning the rule on: the old wording stands


def test_a_save_that_removes_the_conflict_is_accepted_when_it_turns_the_rule_on(capsys, tmp_path, chain_by_order):
    _judge_openai(tmp_path, order=("openai",))
    assert run(terminal_chat.models_settings_save, "judge_other_family=true", capsys=capsys)["ok"] is False  # the saved order conflicts
    assert run(terminal_chat.models_settings_save, "judge_other_family=true", "order=nvidia,openai", capsys=capsys)["ok"]
    assert saved(tmp_path).judge_other_family is True and saved(tmp_path).order == ("nvidia", "openai")


def test_an_unrelated_save_with_the_rule_on_and_no_conflict_is_accepted(capsys, tmp_path, chain_by_order):
    _judge_openai(tmp_path, rule=True)
    assert run(terminal_chat.models_settings_save, "judge_other_family=true", "disable=nvidia", capsys=capsys)["ok"]
    assert saved(tmp_path).enabled == {"nvidia": False} and saved(tmp_path).judge_other_family is True


def test_an_existing_conflict_does_not_block_a_save_that_resolves_it_or_one_that_is_unrelated(capsys, tmp_path, chain_by_order):
    _judge_openai(tmp_path, rule=True, order=("openai",))  # a stale conflict: the rule is on and the analysts lead with OpenAI
    assert run(terminal_chat.models_settings_save, "judge_other_family=true", "disable=nvidia", capsys=capsys)["ok"]  # unrelated: not refused
    assert run(terminal_chat.models_settings_save, "judge_other_family=true", "order=nvidia,openai", capsys=capsys)["ok"]  # resolves it
    assert saved(tmp_path).order == ("nvidia", "openai")


def test_settings_save_refuses_names_it_does_not_know(capsys, tmp_path):
    for bad in (["enable=azure"], ["order=openai,azure"], ["agent=emacs"], ["enable=openai", "disable=openai"], ["order=openai,openai"],
                ["judge_other_family=maybe"], ["bogus=1"], ["enable"], ["acknowledged=yes"]):
        assert run(terminal_chat.models_settings_save, *bad, capsys=capsys)["ok"] is False, bad
    assert saved(tmp_path) is None


def status_with(monkeypatch, models, brokers):
    answers = {"models_status": models, "brokers_status": brokers}
    monkeypatch.setattr(terminal_chat, "_tool", lambda name: answers[name])


def models(providers=(), agents=()):
    return {"ok": True, "data": {"providers": list(providers), "agents": list(agents)}}


def test_setup_status_needs_a_key_or_a_checked_agent(capsys, monkeypatch):
    broker = {"ok": True, "data": {"mode": "paper", "configured_broker": "angel", "broker": "paper"}}
    agent = {"name": "claude-code", "chosen": True, "enabled": True, "check": "checked"}
    cases = [
        (models([{"name": "openai", "key": "not set", "enabled": True}]), False),
        (models([{"name": "openai", "key": "set", "enabled": False}]), False),
        (models([{"name": "openai", "key": "set", "enabled": True}]), True),
        (models(agents=[{**agent, "check": "not checked"}]), False),
        (models(agents=[{**agent, "enabled": False}]), False),
        (models(agents=[{**agent, "chosen": False}]), False),
        (models(agents=[agent]), True),
    ]
    for answer, ready in cases:
        status_with(monkeypatch, answer, broker)
        assert run(terminal_chat.setup_status, capsys=capsys)["data"] == {"model_ready": ready, "broker": "angel", "mode": "paper"}
    status_with(monkeypatch, models(), {"ok": True, "data": {"mode": "paper", "configured_broker": ""}})
    assert run(terminal_chat.setup_status, capsys=capsys)["data"]["broker"] is None
    status_with(monkeypatch, models(), {"ok": False, "error": "x", "hint": ""})
    assert run(terminal_chat.setup_status, capsys=capsys)["data"] == {"model_ready": False, "broker": None, "mode": "unknown"}
    status_with(monkeypatch, {"ok": False, "error": "x", "hint": ""}, broker)
    assert run(terminal_chat.setup_status, capsys=capsys)["ok"] is False


def test_the_helper_lists_the_chat_operations():
    ops = terminal_helper.operations()
    for name in ("chat_history", "chat_clear", "chat_settings_get", "chat_settings_set", "models_settings_save", "setup_status"):
        assert name in ops and ops[name].__name__ == name
    reply = terminal_helper.handle(ops, {"id": 1, "op": "chat_settings_set", "args": ["broker_tools=maybe"]})
    assert reply["ok"] is True and json.loads(reply["out"])["ok"] is False


@pytest.mark.parametrize("name", ["codex", "gemini-cli"])
def test_setup_status_counts_a_working_contained_pick(capsys, monkeypatch, tmp_path, name):
    broker = {"ok": True, "data": {"mode": "paper", "configured_broker": "angel"}}
    agent = {"name": name, "chosen": False, "enabled": True, "check": "checked"}
    picked = store.ModelSettings({name: True}, (), None, False, picks={"specialist": store.Pick(name, "default", True)})

    def ready(row):
        status_with(monkeypatch, models(agents=[row]), broker)
        return run(terminal_chat.setup_status, capsys=capsys)["data"]["model_ready"]

    assert ready(agent) is False  # no settings file: nothing is picked
    store.save_settings(picked, tmp_path / "models.json")
    assert ready(agent) is False  # its warning is not accepted
    acks.record_ack(name, acks.ACK_VERSIONS[name], tmp_path / "agent_acks.json")
    assert ready(agent) is True
    assert ready({**agent, "enabled": False}) is False
    assert ready({**agent, "check": "not checked"}) is False
    other = "gemini-cli" if name == "codex" else "codex"
    assert ready({**agent, "name": other}) is False  # checked, but not the one picked
    store.save_settings(store.ModelSettings({name: True}, (), None, False), tmp_path / "models.json")
    assert ready(agent) is False  # switched on and checked, but picked for nothing
