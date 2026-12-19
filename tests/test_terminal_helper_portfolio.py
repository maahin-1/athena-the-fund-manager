"""The helper's ``portfolio`` operation: one JSON envelope, whatever the libraries print."""
from __future__ import annotations

import json

from athena import terminal_helper
from athena.agent import envelope, tools


def test_helper_portfolio_op_prints_one_json_envelope(monkeypatch):
    calls = []
    answer = envelope.ok({"mode": "paper", "broker": None, "paper": {"funds": {}, "holdings": []}, "closes": {}})

    def fake_call(name, args):
        calls.append((name, args))
        print("library noise on stdout")  # must not reach the reply
        return answer

    monkeypatch.setattr(tools, "call", fake_call)
    ops = terminal_helper.operations()
    assert "portfolio" in ops

    reply = terminal_helper.handle(ops, {"id": 7, "op": "portfolio", "args": []})
    assert reply["ok"] is True
    assert json.loads(reply["out"]) == answer  # exactly one document, the noise is not in it
    assert calls == [("brokers_portfolio", {})]


def test_helper_portfolio_op_reports_a_failed_tool_as_an_envelope_not_an_error(monkeypatch):
    failed = envelope.fail("the limits file .athena/broker.json is not valid", "a person fixes it")
    monkeypatch.setattr(tools, "call", lambda name, args: failed)
    reply = terminal_helper.handle(terminal_helper.operations(), {"id": 1, "op": "portfolio", "args": []})
    assert reply["ok"] is True and json.loads(reply["out"]) == failed
