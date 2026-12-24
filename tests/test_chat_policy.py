"""Which tools the chat offers and which wait for a click. Offline."""
from __future__ import annotations

from athena.agent import tools
from athena.chat import policy
from athena.chat.policy import RULES, Policy, is_offered, needs_confirm, offered

tools.load_all()

# The only tools that change state or call a model and still run without a click, with the reason for each.
RUNS_WITHOUT_A_CLICK = {
    "verdict": "without fresh it only reads the stored verdict; fresh makes a card",
    "trade_preview": "it writes a one-time token and an audit line but sends nothing; placing the order is the card",
}


def names(found):
    return [tool.name for tool in found]


def test_every_registry_tool_has_a_rule():
    assert set(tools.REGISTRY) == set(RULES)


def test_trade_confirm_and_the_dashboard_switches_are_never_offered():
    for broker_tools in (False, True):
        for name in ("trade_confirm", "dashboard_start", "dashboard_stop", "models_check", "agents_setup", "tools"):
            assert name not in names(offered(broker_tools))
            assert not is_offered(name, broker_tools)
    assert not is_offered("not_a_tool", True)


def test_broker_tools_are_offered_only_when_switched_on():
    broker = {"brokers_status", "brokers_portfolio", "trade_book", "trade_orders", "trade_preview", "trade_cancel", "trade_kill"}
    assert {name for name, rule in RULES.items() if rule.broker} == broker
    assert not broker & set(names(offered(False)))
    assert broker <= set(names(offered(True)))
    assert names(offered(True)) == [name for name in tools.REGISTRY if RULES[name].policy is not Policy.HIDDEN]  # registry order
    assert all(not is_offered(name, False) and is_offered(name, True) for name in broker)


def test_a_stored_verdict_runs_and_a_fresh_one_needs_a_click():
    assert not needs_confirm("verdict", {"symbol": "SBIN"})
    assert not needs_confirm("verdict", {"symbol": "SBIN", "fresh": False})
    assert not needs_confirm("verdict", {"symbol": "SBIN", "fresh": None})
    assert needs_confirm("verdict", {"symbol": "SBIN", "fresh": True})
    assert needs_confirm("verdict", {"symbol": "SBIN", "fresh": "yes"})
    assert needs_confirm("analyse", {}) and needs_confirm("backtest", {}) and needs_confirm("trade_kill", {})
    assert needs_confirm("not_a_tool", {})
    assert not needs_confirm("research", {"symbol": "SBIN"})


def test_every_tool_that_changes_state_or_calls_a_model_is_confirm_or_hidden_except_the_listed_ones():
    loose = {
        name
        for name, tool in tools.REGISTRY.items()
        if (not tool.read_only or tool.calls_model) and policy.RULES[name].policy is Policy.RUN
    }
    assert loose == set(RUNS_WITHOUT_A_CLICK)


def test_switches_and_run_now_need_a_click_and_the_schedule_is_never_offered():
    for name in ("jobs_on", "jobs_off", "jobs_every", "jobs_run"):
        assert needs_confirm(name, {"name": "prices"}) and is_offered(name, False), name
    assert not needs_confirm("jobs_list", {}) and is_offered("jobs_list", False)
    for broker_tools in (False, True):
        assert not is_offered("jobs_schedule", broker_tools) and "jobs_schedule" not in names(offered(broker_tools))
    assert RULES["jobs_schedule"].policy is Policy.HIDDEN
    assert set(RUNS_WITHOUT_A_CLICK) == {"verdict", "trade_preview"}  # unchanged: no new tool runs without a click


def test_quote_runs_without_a_click():
    assert is_offered("quote", False)
    assert not needs_confirm("quote", {"symbols": ["TCS"]})
