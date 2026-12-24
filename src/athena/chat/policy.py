"""Which registry tools the chat offers, and which of them wait for a click.

A policy table and no tools of its own (decision D11): anything that changes state or spends model calls waits for a
click on a confirm card. A tool that is not in ``RULES`` is hidden, and a test fails until a new one is listed.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from athena.agent import tools


class Policy(str, Enum):
    RUN = "run"
    CONFIRM = "confirm"
    HIDDEN = "hidden"


@dataclass(frozen=True)
class Rule:
    policy: Policy
    broker: bool = False  # offered only when the broker tools are switched on
    confirm_if: str | None = None  # a boolean argument that turns a ``RUN`` into a ``CONFIRM``


_RUN, _CONFIRM, _HIDDEN = Rule(Policy.RUN), Rule(Policy.CONFIRM), Rule(Policy.HIDDEN)
_BROKER_RUN, _BROKER_CONFIRM = Rule(Policy.RUN, broker=True), Rule(Policy.CONFIRM, broker=True)

RULES: dict[str, Rule] = {
    "status": _RUN,
    "models_status": _RUN,
    "jobs_list": _RUN,
    "dashboard_status": _RUN,
    "strategies_list": _RUN,
    "strategies_show": _RUN,
    "fundamentals": _RUN,
    "valuation": _RUN,
    "research": _RUN,
    "screen": _RUN,
    "quote": _RUN,
    "search": _RUN,
    "verdict": Rule(Policy.RUN, confirm_if="fresh"),
    "jobs_on": _CONFIRM,  # each of these changes what the data jobs do, or starts one (network use; some call a model)
    "jobs_off": _CONFIRM,
    "jobs_every": _CONFIRM,
    "jobs_run": _CONFIRM,
    "jobs_schedule": _HIDDEN,  # an operating-system task that runs network jobs while the dashboard is closed is set from a console or by the person's own agent, never by the chat
    "analyse": _CONFIRM,
    "backtest": _CONFIRM,
    "strategies_save": _CONFIRM,  # it writes the saved strategies the panel shows
    "brokers_status": _BROKER_RUN,
    "brokers_portfolio": _BROKER_RUN,
    "trade_book": _BROKER_RUN,
    "trade_orders": _BROKER_RUN,
    "trade_preview": _BROKER_RUN,  # a preview sends nothing; placing the order is a card of its own
    "trade_cancel": _BROKER_CONFIRM,
    "trade_kill": _BROKER_CONFIRM,
    "trade_confirm": _HIDDEN,  # only a click on a paper order card calls it
    "dashboard_start": _HIDDEN,
    "dashboard_stop": _HIDDEN,
    "models_check": _HIDDEN,  # the settings area has its own button
    "models_refresh": _HIDDEN,  # the model picker has its own button; it calls provider hosts with the stored keys
    "agents_setup": _HIDDEN,
    "tools": _HIDDEN,
}


def is_offered(name: str, broker_tools: bool) -> bool:
    rule = RULES.get(name)
    return rule is not None and rule.policy is not Policy.HIDDEN and (broker_tools or not rule.broker)


def offered(broker_tools: bool) -> list[tools.Tool]:
    """The tools the chat's model is told about, in registry order."""
    return [tool for name, tool in tools.load_all().items() if is_offered(name, broker_tools)]


def needs_confirm(name: str, args: dict) -> bool:
    """Whether this call waits for a click. A name that is not listed does, so that nothing unknown ever just runs."""
    rule = RULES.get(name)
    if rule is None or rule.policy is not Policy.RUN:
        return True
    if rule.confirm_if is None:
        return False
    value = args.get(rule.confirm_if)
    return value is not None and value is not False  # anything but "not given" or a plain false is asked about
