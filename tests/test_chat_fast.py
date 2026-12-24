"""The fast path: a plain price question is one quote call and no model. A fake model that fails if it is asked; no real call."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from athena.agent import tools
from athena.chat import fast, history, loop
from athena.chat.history import ChatSettings

tools.load_all()

NOW = datetime(2026, 12, 24, 10, 0, tzinfo=timezone(timedelta(hours=5, minutes=30)))
ROW = {"symbol": "BAJAJ-AUTO", "name": "Bajaj Auto Limited", "close": 9123.45, "data_as_of": "2026-12-23", "ret_1d": 0.0123, "ret_1y": -0.0456}
QUOTE = {"ok": True, "data": {"rows": [ROW], "not_found": [], "price_note": "x"}, "as_of": "t"}


class NoModel:
    name = "fake"

    def complete(self, system, user):
        raise AssertionError("the model must not be called")


class Model:
    name = "fake"

    def __init__(self):
        self.asked = 0

    def complete(self, system, user):
        self.asked += 1
        return json.dumps({"reply": "from the model"})


class Call:
    def __init__(self, result=QUOTE):
        self.result, self.made = result, []

    def __call__(self, name, args):
        self.made.append((name, args))
        return self.result


def send(tmp_path, text, llm, call, resolve=lambda name: "BAJAJ-AUTO", fast_path=False):
    events = []
    result = loop.run_message(text, llm=llm, call=call, settings=ChatSettings(), root=tmp_path / "chat", emit=events.append,
                              now=lambda: NOW, resolve=resolve, fast_path=fast_path)
    return result, events


@pytest.mark.parametrize("message, name", [
    ("what is the price of bajaj auto", "bajaj auto"),
    ("price of BAJAJ-AUTO?", "BAJAJ-AUTO"),
    ("bajaj auto share price", "bajaj auto"),
    ("What's the current stock price of TCS", "TCS"),
    ("quote for infy", "infy"),
    ("ltp of sbin", "sbin"),
])
def test_price_questions_match(message, name):
    assert fast.match(message) == name


@pytest.mark.parametrize("message", [
    "should I buy bajaj auto", "price of bajaj auto and its pe", "compare tcs and infy prices", "what is the price of " + "x" * 80, "price", "",
    "price of tcs 2020", "tcs target price", "fair price of tcs", "intrinsic price of infy", "price of tcs 2020 03",
])
def test_other_messages_do_not_match(message):
    assert fast.match(message) is None


def test_a_fast_answer_uses_one_quote_call_and_no_model(tmp_path):
    call = Call()

    result, events = send(tmp_path, "what is the price of bajaj auto", NoModel(), call, fast_path=True)

    assert call.made == [("quote", {"symbols": ["BAJAJ-AUTO"]})]
    assert result.route == "fast" and result.steps == 0 and result.source == "" and result.card is None
    assert "9,123.45" in result.reply and events == [{"event": "step", "n": 0, "tool": "quote", "say": "looked up directly"}]


def test_an_ambiguous_name_falls_through_to_the_model(tmp_path):
    llm, call = Model(), Call()

    result, _ = send(tmp_path, "price of bajaj", llm, call, resolve=lambda name: None, fast_path=True)

    assert llm.asked == 1 and call.made == [] and result.route == "model" and result.reply == "from the model"


@pytest.mark.parametrize("quote", [
    {"ok": False, "error": "no data yet", "hint": ""},
    {"ok": True, "data": {"rows": [], "not_found": ["BAJAJ-AUTO"]}, "as_of": "t"},
    {"ok": True, "data": {"rows": [{**ROW, "close": None}]}, "as_of": "t"},
])
def test_a_failed_or_empty_quote_falls_through_to_the_model(tmp_path, quote):
    llm, call = Model(), Call(quote)

    result, _ = send(tmp_path, "price of bajaj auto", llm, call, fast_path=True)

    assert llm.asked == 1 and len(call.made) == 1 and result.route == "model"


def test_a_resolver_that_raises_falls_through_to_the_model(tmp_path):
    def broken(name):
        raise ValueError("no warehouse")

    llm = Model()

    result, _ = send(tmp_path, "price of bajaj auto", llm, Call(), resolve=broken, fast_path=True)

    assert llm.asked == 1 and result.route == "model"


def test_the_fast_turn_is_kept_as_user_tool_and_assistant(tmp_path):
    send(tmp_path, "price of bajaj auto", NoModel(), Call(), fast_path=True)

    entries = history.today(tmp_path / "chat", NOW)[0]
    assert [e.role for e in entries] == ["user", "tool", "assistant"]
    assert entries[1].tool == "quote" and entries[1].ok is True


def test_quote_reply_says_it_is_not_a_live_price_and_names_the_day():
    text = fast.quote_reply(ROW)

    assert "not a live price" in text and "2026-12-23" in text and "Bajaj Auto Limited (BAJAJ-AUTO)" in text
    assert "1 day +1.2%" in text and "1 year -4.6%" in text
    bare = fast.quote_reply({"symbol": "TCS", "close": 4000.0, "data_as_of": "2026-12-23"})
    assert "TCS" in bare and "1 day" not in bare and "not a live price" in bare


def test_fast_path_off_by_default_in_run_message(tmp_path):
    llm, call = Model(), Call()

    result, _ = send(tmp_path, "what is the price of bajaj auto", llm, call)

    assert llm.asked == 1 and call.made == [] and result.route == "model"


def test_a_fast_answer_carries_its_tool_args_and_label_and_run_message_records_them(tmp_path, monkeypatch):
    answer = fast.try_fast("price of bajaj auto", resolve=lambda name: "BAJAJ-AUTO", call=Call(), cache=None)
    assert (answer.tool, answer.args, answer.label) == ("quote", {"symbols": ["BAJAJ-AUTO"]}, fast.NOT_LIVE)

    other = fast.FastAnswer("X", QUOTE, "said", tool="other_tool", args={"k": 1}, label="a label")
    monkeypatch.setattr(fast, "try_fast", lambda *a, **k: other)
    recorded = []
    original = loop._Turn.record

    def spy(self, name, args, result, *rest, **kw):
        recorded.append((name, args))
        return original(self, name, args, result, *rest, **kw)

    monkeypatch.setattr(loop._Turn, "record", spy)

    result, events = send(tmp_path, "anything", NoModel(), Call(), fast_path=True)

    assert recorded == [("other_tool", {"k": 1})] and result.route == "fast" and events[0]["tool"] == "other_tool"
