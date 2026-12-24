"""What keeps a plain price question quick: one quote reads only the asked rows, and a fast turn does not import what only the other routes need.

A real (tiny) DuckDB warehouse in a temporary folder; no model, broker or network. The import checks run in a fresh process, since this one has imported everything.
"""
from __future__ import annotations

import json
import math
import subprocess
import sys
from datetime import date, datetime, timezone

import pytest

from athena.agent import t_research, tools
from athena.warehouse import warehouse as market
from athena.warehouse.screen import SCREEN_COLUMNS

tools.load_all()

NOW = datetime(2026, 12, 24, 4, 0, tzinfo=timezone.utc)
DAY = date(2026, 12, 23)
SYMBOLS = ("ACME", "BETA", "GAMMA", "DELTA", "O'NEIL")


def _row(symbol: str, n: int) -> dict:
    row: dict = {name: None for name in SCREEN_COLUMNS}
    row.update(symbol=symbol, kind="stock", name=f"{symbol.title()} Industries Limited", sector="Tech", data_as_of=DAY, close=100.0 + n,
                ret_1d=0.01 * n, ret_1m=0.02 * n, ret_1y=None if n == 2 else 0.1 * n, from_52w_high=-0.1, from_52w_low=0.4, pe=12.5, flags=3)
    if n == 3:
        row["ret_1m"] = float("nan")  # a stored NaN: the answer carries it as before
    return row


@pytest.fixture
def path(tmp_path, monkeypatch):
    where = tmp_path / "warehouse.duckdb"
    with market.Warehouse(where) as warehouse:
        warehouse.put_screen([_row(symbol, n) for n, symbol in enumerate(SYMBOLS)], NOW)
        warehouse.set_universe([(symbol, "stock", f"{symbol.title()} Industries Limited", "") for symbol in SYMBOLS], NOW)
    monkeypatch.setattr(market, "DEFAULT_PATH", where)
    return where


def _same(left: object, right: object) -> bool:
    if isinstance(left, float) and isinstance(right, float) and math.isnan(left) and math.isnan(right):
        return True
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(_same(left[key], right[key]) for key in left)
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(_same(a, b) for a, b in zip(left, right, strict=True))
    return left == right


def _before(path, symbols: list[str]) -> dict:
    """What ``quote`` answered when it read the whole screen table, rebuilt here from ``screen_rows``."""
    with market.Warehouse(path, read_only=True) as warehouse:
        rows = {row.get("symbol"): row for row in warehouse.screen_rows()}
    found = [{field: t_research._iso(rows[s].get(field)) for field in t_research.QUOTE_FIELDS} for s in symbols if s in rows]
    return {"rows": found, "not_found": [s for s in symbols if s not in rows], "price_note": t_research.PRICE_NOTE}


@pytest.mark.parametrize("symbols", [["BETA"], ["GAMMA", "ACME", "BETA"], ["DELTA", "NOPE", "ACME"], ["ACME", "ACME"]])
def test_quote_gives_the_rows_it_gave_when_it_read_the_whole_table(path, symbols):
    got = tools.call("quote", {"symbols": symbols})
    assert got["ok"] is True
    assert _same(got["data"], _before(path, list(dict.fromkeys(symbols))))
    assert [row["symbol"] for row in got["data"]["rows"]] == [s for s in dict.fromkeys(symbols) if s != "NOPE"]  # the order asked for


def test_quote_keeps_a_stored_nan_and_a_missing_figure(path):
    rows = tools.call("quote", {"symbols": ["DELTA", "GAMMA"]})["data"]["rows"]
    delta, gamma = rows
    assert math.isnan(delta["ret_1m"]) and delta["data_as_of"] == "2026-12-23"
    assert gamma["ret_1y"] is None


def test_quote_of_nothing_known_is_the_same_failure(path):
    got = tools.call("quote", {"symbols": ["NOPE", "NADA"]})
    assert got["ok"] is False and got["error"] == "unknown symbol: NOPE, NADA" and "athena search NOPE" in got["hint"]


def test_screen_rows_for_equals_the_filtered_screen_rows(path):
    with market.Warehouse(path, read_only=True) as warehouse:
        whole = warehouse.screen_rows()
        for wanted in (["BETA"], ["ACME", "GAMMA", "DELTA"], ["NOPE"], []):
            got = warehouse.screen_rows_for(wanted)
            assert _same(got, [row for row in whole if row["symbol"] in wanted]), wanted
        cut = warehouse.screen_rows_for(["BETA"], ("symbol", "close", "no_such_column"))
        assert cut == [{"symbol": "BETA", "close": 101.0, "no_such_column": None}]


def test_screen_rows_for_refuses_a_symbol_that_could_cut_the_query_short(path):
    with market.Warehouse(path, read_only=True) as warehouse:
        for bad in ("AC\x00ME", 5, None):
            with pytest.raises(ValueError, match="NUL"):
                warehouse.screen_rows_for(["BETA", bad])
        assert warehouse.screen_rows_for(["O'NEIL"])[0]["symbol"] == "O'NEIL"  # a quote is doubled, not refused


def test_screen_rows_for_takes_the_columns_from_a_generator_for_every_row(path):
    with market.Warehouse(path, read_only=True) as warehouse:
        got = warehouse.screen_rows_for(["ACME", "BETA", "GAMMA"], (name for name in ("symbol", "close")))
    assert got == [{"symbol": "ACME", "close": 100.0}, {"symbol": "BETA", "close": 101.0}, {"symbol": "GAMMA", "close": 102.0}]


def test_a_quote_mark_in_a_symbol_is_text_not_sql(path):
    with market.Warehouse(path, read_only=True) as warehouse:
        assert [row["symbol"] for row in warehouse.screen_rows_for(["O'NEIL"])] == ["O'NEIL"]
        assert warehouse.screen_rows_for(["x') OR ('1'='1"]) == []  # nothing is read that was not named
        assert len(warehouse.screen_rows()) == len(SYMBOLS)


_TURN = r"""
import json, sys
from datetime import date
from pathlib import Path
sys.path[:0] = json.loads(sys.argv[1])
from athena.chat import job, loop
from athena.warehouse import warehouse as market
market.DEFAULT_PATH = Path(sys.argv[2])


class Model:  # the only model there is: no real one is ever built
    name = "fake"

    def complete(self, system, user):
        if sys.argv[5] != "model":
            raise AssertionError("the model must not be asked")
        return json.dumps({"reply": "ok"})


loop.chat_llm = lambda settings: Model()
events = []
job.run(json.dumps({"kind": "message", "text": sys.argv[3]}), events.append, root=Path(sys.argv[4]) / "chat", settings_path=Path(sys.argv[4]) / "settings.json")
from athena.agent import tools
print(json.dumps({"events": events, "modules": sorted(sys.modules), "tools": sorted(tools.REGISTRY)}))
"""

HEAVY = ("pandas", "numpy", "talib", "pyarrow", "requests", "athena.agent.t_backtest", "athena.agent.t_trade", "athena.agent.t_status", "athena.llm.router",
         "athena.valuation.page", "athena.fundamentals.page", "athena.backtest.engine")


def _turn(path, tmp_path, text: str, may_ask: bool = False) -> dict:
    command = [sys.executable, "-c", _TURN, json.dumps(sys.path), str(path), text, str(tmp_path), "model" if may_ask else "never"]
    done = subprocess.run(command, capture_output=True, timeout=120, check=False)
    assert done.returncode == 0, done.stderr.decode()[-2000:]
    return json.loads(done.stdout.decode().splitlines()[-1])


def test_a_fast_turn_imports_none_of_what_only_the_other_routes_need(path, tmp_path):
    out = _turn(path, tmp_path, "what is the price of acme industries")
    final = out["events"][-1]
    assert final["event"] == "done" and final["route"] == "fast" and final["steps"] == 0
    assert final["reply"].startswith("Acme Industries Limited (ACME): close 100.00 on 2026-12-23")
    loaded = [name for name in HEAVY if name in out["modules"]]
    assert loaded == [], loaded
    assert "quote" in out["tools"] and "backtest" not in out["tools"]  # only the tools a quote needs were registered


def test_a_turn_that_is_not_fast_still_has_every_tool(path, tmp_path):
    out = _turn(path, tmp_path, "how are things", may_ask=True)  # not a price question: the loop runs, and a fake model answers it
    final = out["events"][-1]
    assert final["event"] == "done" and final["route"] == "model" and final["steps"] == 1 and final["reply"] == "ok"
    assert {"backtest", "trade_preview", "status", "quote", "research", "jobs_run", "brokers_status"} <= set(out["tools"])


def test_the_loop_still_offers_the_names_it_imports_late():
    from athena.chat import loop

    for name in ("build_router", "t_trade", "t_backtest", "Meter", "AGENTS", "BudgetExceeded", "HEALTH_PATH"):
        assert getattr(loop, name) is not None, name
    with pytest.raises(AttributeError):
        loop.no_such_name  # noqa: B018
    from athena.chat.loop import build_router  # a ``from`` import takes the same road

    assert callable(build_router)


def test_a_cacheable_tool_already_registered_loads_no_other_tool_module(monkeypatch):
    from athena.chat import toolcache

    def refuse():
        raise AssertionError("load_all was called")

    monkeypatch.setattr(tools, "load_all", refuse)
    assert toolcache.cacheable("quote") is True  # registered by the import above: no other module is needed to know it
    monkeypatch.delitem(tools.REGISTRY, "quote")
    with pytest.raises(AssertionError):
        toolcache.cacheable("quote")  # an unregistered name still goes the old road, which loads every tool module
