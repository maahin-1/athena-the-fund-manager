"""The helper's ``portfolio`` operation: one JSON envelope, whatever the libraries print."""
from __future__ import annotations

import json
import sys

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


def test_helper_portfolio_op_loads_the_tools_inside_the_redirect(monkeypatch):
    """Loading the tools may print too; none of it may reach the reply."""
    answer = envelope.ok({"mode": "paper", "broker": None, "paper": {"funds": {}, "holdings": []}, "closes": {}})

    def noisy_load():
        print("import-time noise on stdout")

    monkeypatch.setattr(tools, "load_all", noisy_load)
    monkeypatch.setattr(tools, "call", lambda name, args: answer)
    reply = terminal_helper.handle(terminal_helper.operations(), {"id": 2, "op": "portfolio", "args": []})
    assert reply["ok"] is True and json.loads(reply["out"]) == answer


def _serve_with(monkeypatch, argv):
    """Run `main` with the operations, `warm` and `serve` replaced by recorders; the stdout it takes over is put back afterwards."""
    seen = {"warmed": 0, "served": 0}
    monkeypatch.setattr(sys, "stdout", sys.stdout)
    monkeypatch.setattr(terminal_helper, "operations", lambda: {"portfolio": lambda a: 0})
    monkeypatch.setattr(terminal_helper, "warm", lambda ops: seen.__setitem__("warmed", seen["warmed"] + 1))
    monkeypatch.setattr(terminal_helper, "serve", lambda lines, write, ops: seen.__setitem__("served", seen["served"] + 1))
    assert terminal_helper.main(argv) == 0
    return seen


def test_the_portfolio_helper_skips_the_page_and_valuation_warm_up(monkeypatch):
    assert _serve_with(monkeypatch, ["--no-warm"]) == {"warmed": 0, "served": 1}


def test_the_other_helpers_still_warm_up(monkeypatch):
    assert _serve_with(monkeypatch, []) == {"warmed": 1, "served": 1}
