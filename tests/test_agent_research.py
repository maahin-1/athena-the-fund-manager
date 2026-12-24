"""The research tools: fundamentals, valuation, verdict, research, analyse, screen and search.

Every wrapped ``main`` and the warehouse are fakes: nothing here reads a real store, calls a
model or touches the network.
"""
from __future__ import annotations

import json
import sys
from datetime import date, datetime, timezone

import duckdb
import pytest

from athena.agent import cli, tools
from athena.fundamentals import store as fundamentals_store
from athena.reference import store as reference_store
from athena.warehouse import warehouse as market

tools.load_all()

MADE_AT = datetime(2026, 12, 1, 9, 30, tzinfo=timezone.utc)
PRICE_FLAGS = ["--price", "812.5", "--price-note", "warehouse close 2026-11-30"]  # the default screen row of ``World``


def _row(symbol: str = "SBIN") -> dict:
    return {
        "symbol": symbol, "made_at": MADE_AT, "data_as_of": date(2026, 11, 30), "close": 812.5,
        "annual_period": "FY26", "quarter": "Q2", "payload": {"verdict": {"verdict": "hold", "conviction": 55}},
    }


class World:
    """What the fakes serve and what they were asked."""

    def __init__(self) -> None:
        self.verdicts: dict[str, dict] = {}
        self.universe: list[dict] = [{"symbol": "SBIN", "kind": "stock", "name": "State Bank of India", "isin": "INE062A01020"}]
        self.screen: list[dict] = [{"symbol": "SBIN", "kind": "stock", "close": 812.5, "data_as_of": date(2026, 11, 30)}]
        self.opened: list[tuple[str, bool]] = []
        self.screen_kinds: list = []
        self.calls: list[tuple[str, list[str]]] = []


@pytest.fixture
def world(tmp_path, monkeypatch) -> World:
    """Every store exists (empty files) and the warehouse is a fake that serves ``world``."""
    state = World()
    for module, name in ((fundamentals_store, "fund"), (reference_store, "ref"), (market, "wh")):
        path = tmp_path / f"{name}.duckdb"
        path.write_bytes(b"")
        monkeypatch.setattr(module, "DEFAULT_PATH", path)

    class FakeWarehouse:
        def __init__(self, path, read_only: bool = False, **_: object) -> None:
            state.opened.append((str(path), read_only))

        def __enter__(self):
            return self

        def __exit__(self, *exc: object) -> None:
            return None

        def latest_verdict(self, symbol: str):
            return state.verdicts.get(symbol)

        def universe(self, kind=None):
            return state.universe

        def screen_rows(self, kinds=None):
            state.screen_kinds.append(kinds)
            return state.screen

        def screen_rows_for(self, symbols, columns=None):  # as the real one: only the asked rows, cut to ``columns`` (a missing one is None)
            wanted = set(symbols)
            return [row if columns is None else {name: row.get(name) for name in columns} for row in state.screen if row.get("symbol") in wanted]

    monkeypatch.setattr(market, "Warehouse", FakeWarehouse)
    return state


def _page_main(state: World, label: str, doc: dict):
    """A fake page ``main`` that writes ``doc`` the way the real pages do."""

    def main(argv):
        state.calls.append((label, list(argv)))
        sys.stdout.write(json.dumps(doc))
        sys.stderr.write("a library warning\n")
        return 0

    return main


def _fake_fundamentals(monkeypatch, state: World, doc: dict | None = None) -> None:
    doc = doc if doc is not None else {"symbol": "SBIN", "basis": "consolidated", "key": [{"label": "ROE %", "value": 17.2}]}
    monkeypatch.setattr("athena.fundamentals.page.main", _page_main(state, "fundamentals", doc))


def _fake_valuation(monkeypatch, state: World, doc: dict | None = None) -> None:
    doc = doc if doc is not None else {"symbol": "SBIN", "ok": True, "low": 600.0, "base": 780.0, "high": 960.0}
    monkeypatch.setattr("athena.valuation.page.main", _page_main(state, "valuation", doc))


def _fake_verdict_cli(monkeypatch, state: World, store: bool = True):
    def main(argv):
        state.calls.append(("verdict_cli", list(argv)))
        if store:
            state.verdicts[argv[1]] = _row(argv[1])
        print("SBIN: hold, conviction 55")
        return 0

    monkeypatch.setattr("athena.verdicts.cli.main", main)


def _no_call_made(monkeypatch, state: World) -> None:
    """Every wrapped entry point records itself and fails the test if it is reached."""

    def trap(label):
        def main(argv):
            state.calls.append((label, list(argv)))
            raise AssertionError(f"{label} was called")

        return main

    monkeypatch.setattr("athena.fundamentals.page.main", trap("fundamentals"))
    monkeypatch.setattr("athena.valuation.page.main", trap("valuation"))
    monkeypatch.setattr("athena.verdicts.cli.main", trap("verdict_cli"))
    monkeypatch.setattr("athena.cli.main", trap("analyse"))


def test_tools_are_registered_with_the_right_flags():
    registry = tools.REGISTRY
    for name in ("fundamentals", "valuation", "research", "screen", "search"):
        assert registry[name].read_only and not registry[name].calls_model, name
    assert registry["verdict"].calls_model and not registry["verdict"].read_only
    assert registry["analyse"].calls_model and not registry["analyse"].read_only
    assert "spends model calls" in registry["analyse"].summary
    assert registry["screen"].params[0].many and not registry["screen"].params[0].required


def test_fundamentals_returns_page_json(world, monkeypatch, capsys):
    _fake_fundamentals(monkeypatch, world)
    got = tools.call("fundamentals", {"symbol": " sbin ", "basis": "standalone"})
    assert got["ok"] is True
    assert got["data"]["key"][0]["label"] == "ROE %"
    store = str(fundamentals_store.DEFAULT_PATH)  # the path that was checked is the path the page is told to read
    assert world.calls == [("fundamentals", ["SBIN", "--basis", "standalone", "--store", store, *PRICE_FLAGS])]
    shown = capsys.readouterr()
    assert shown.out == "" and shown.err == ""  # nothing the page wrote reached the console


def test_fundamentals_defaults_to_consolidated(world, monkeypatch):
    _fake_fundamentals(monkeypatch, world)
    assert tools.call("fundamentals", {"symbol": "SBIN"})["ok"] is True
    assert world.calls[0][1][:3] == ["SBIN", "--basis", "consolidated"]


def test_fundamentals_refuses_an_unknown_basis(world, monkeypatch):
    _no_call_made(monkeypatch, world)
    assert tools.call("fundamentals", {"symbol": "SBIN", "basis": "pro-forma"})["ok"] is False
    assert world.calls == []


def test_fundamentals_unknown_symbol_is_a_failure_with_a_search_hint(world, monkeypatch):
    _fake_fundamentals(monkeypatch, world, {"symbol": "NOTASTOCK", "basis": "consolidated", "error": "no statements stored"})
    got = tools.call("fundamentals", {"symbol": "NOTASTOCK"})
    assert got["ok"] is False
    assert "NOTASTOCK" in got["error"]
    assert "athena search NOTASTOCK" in got["hint"]


def test_fundamentals_page_that_prints_nothing_is_a_failure(world, monkeypatch):
    monkeypatch.setattr("athena.fundamentals.page.main", lambda argv: 0)
    got = tools.call("fundamentals", {"symbol": "SBIN"})
    assert got["ok"] is False and got["hint"]


def test_fundamentals_busy_store_keeps_its_reason_and_hides_queries(world, monkeypatch):
    doc = {"symbol": "SBIN", "basis": "consolidated", "error": "the fundamentals store is busy: see https://x.test/p?key=SECRET", "busy": True}
    _fake_fundamentals(monkeypatch, world, doc)
    got = tools.call("fundamentals", {"symbol": "SBIN"})
    assert got["ok"] is False
    assert "busy" in got["error"] and "SECRET" not in json.dumps(got)


def test_valuation_returns_page_json(world, monkeypatch):
    _fake_valuation(monkeypatch, world)
    got = tools.call("valuation", {"symbol": "SBIN"})
    assert got["ok"] is True and got["data"]["base"] == 780.0
    expected = ["SBIN", "--basis", "consolidated", "--store", str(fundamentals_store.DEFAULT_PATH), "--reference", str(reference_store.DEFAULT_PATH), *PRICE_FLAGS]
    assert world.calls == [("valuation", expected)]


def test_valuation_takes_the_basis_as_fundamentals_does(world, monkeypatch):
    _fake_valuation(monkeypatch, world)
    assert tools.call("valuation", {"symbol": "SBIN", "basis": "standalone"})["ok"] is True
    assert world.calls[0][1][:3] == ["SBIN", "--basis", "standalone"]
    assert tools.call("valuation", {"symbol": "SBIN", "basis": "pro-forma"})["ok"] is False
    assert len(world.calls) == 1


# ---- the price the terminal passes ---------------------------------------------------------------


def _terminal_flags(close: float, day: str) -> list[str]:
    """What ``terminal/src/fundamentals.rs`` ``args`` appends for a warehouse row: ``close.to_string()`` and ``format!("warehouse close {day}")``."""
    text = repr(close)
    text = text[:-2] if text.endswith(".0") else text  # Rust writes 100.0 as 100
    return ["--price", text, "--price-note", f"warehouse close {day}"]


@pytest.mark.parametrize("close", [812.5, 100.0, 3200.0, 0.05, 1234567.89, 99.95])
@pytest.mark.parametrize("tool", ["fundamentals", "valuation"])
def test_the_page_is_given_the_warehouse_close_the_way_the_terminal_gives_it(world, monkeypatch, tool, close):
    world.screen = [{"symbol": "OTHER", "close": 1.0, "data_as_of": date(2026, 11, 1)}, {"symbol": "SBIN", "close": close, "data_as_of": date(2026, 11, 27)}]
    _fake_fundamentals(monkeypatch, world)
    _fake_valuation(monkeypatch, world)
    assert tools.call(tool, {"symbol": "SBIN"})["ok"] is True
    assert world.calls[0][1][-4:] == _terminal_flags(close, "2026-11-27")
    assert all(read_only for _, read_only in world.opened)  # the warehouse is only read


@pytest.mark.parametrize("tool", ["fundamentals", "valuation"])
@pytest.mark.parametrize("rows", [[], [{"symbol": "TCS", "close": 3200.0, "data_as_of": date(2026, 11, 27)}], [{"symbol": "SBIN", "close": None}], [{"symbol": "SBIN", "close": 0.0}], [{"symbol": "SBIN", "close": float("nan")}]])
def test_no_price_flags_when_the_warehouse_has_no_usable_close(world, monkeypatch, tool, rows):
    world.screen = rows
    _fake_fundamentals(monkeypatch, world)
    _fake_valuation(monkeypatch, world)
    assert tools.call(tool, {"symbol": "SBIN"})["ok"] is True
    assert "--price" not in world.calls[0][1] and "--price-note" not in world.calls[0][1]


@pytest.mark.parametrize("tool", ["fundamentals", "valuation"])
def test_no_price_flags_when_there_is_no_warehouse_or_it_cannot_be_read(world, monkeypatch, tool):
    _fake_fundamentals(monkeypatch, world)
    _fake_valuation(monkeypatch, world)
    market.DEFAULT_PATH.unlink()
    assert tools.call(tool, {"symbol": "SBIN"})["ok"] is True
    assert "--price" not in world.calls[-1][1]

    def locked(*args, **kwargs):
        raise duckdb.IOException("cannot open: held by a writer")

    market.DEFAULT_PATH.write_bytes(b"")
    monkeypatch.setattr(market, "Warehouse", locked)
    assert tools.call(tool, {"symbol": "SBIN"})["ok"] is True  # the page is still asked for, without a price
    assert "--price" not in world.calls[-1][1]


def test_valuation_that_cannot_value_the_company_is_still_an_answer(world, monkeypatch):
    _fake_valuation(monkeypatch, world, {"symbol": "SBIN", "ok": False, "missing": ["cash flow"], "flags": []})
    got = tools.call("valuation", {"symbol": "SBIN"})
    assert got["ok"] is True and got["data"]["ok"] is False


def test_verdict_stored_and_missing(world, monkeypatch):
    world.verdicts["SBIN"] = _row()
    _no_call_made(monkeypatch, world)  # reading a stored verdict runs no page and no model
    got = tools.call("verdict", {"symbol": "SBIN"})
    assert got["ok"] is True
    assert got["data"]["payload"]["verdict"]["verdict"] == "hold"
    assert got["data"]["made_at"] == MADE_AT.isoformat() and got["data"]["data_as_of"] == "2026-11-30"
    assert world.opened and all(read_only for _, read_only in world.opened)

    world.universe.append({"symbol": "TCS", "kind": "stock", "name": "Tata Consultancy Services", "isin": ""})
    missing = tools.call("verdict", {"symbol": "TCS"})
    assert missing["ok"] is False
    assert missing["error"] == "no verdict stored for TCS"
    assert missing["hint"] == "athena verdict TCS --fresh"
    assert world.calls == []


def test_verdict_unknown_symbol_is_a_failure_with_a_search_hint(world, monkeypatch):
    _no_call_made(monkeypatch, world)
    got = tools.call("verdict", {"symbol": "NOTASTOCK"})
    assert got["ok"] is False
    assert "NOTASTOCK" in got["error"]
    assert got["hint"] == "athena search NOTASTOCK"


def test_verdict_without_fresh_makes_no_model_call(world, monkeypatch):
    world.verdicts["SBIN"] = _row()
    _fake_verdict_cli(monkeypatch, world)
    assert tools.call("verdict", {"symbol": "SBIN"})["ok"] is True
    assert tools.call("verdict", {"symbol": "SBIN", "fresh": False})["ok"] is True
    assert [label for label, _ in world.calls if label == "verdict_cli"] == []  # the verdict CLI fake was never called


def test_verdict_fresh_is_marked_model_calling_and_runs_the_cli_once(world, monkeypatch, capsys):
    assert tools.REGISTRY["verdict"].calls_model is True
    _fake_verdict_cli(monkeypatch, world)
    got = tools.call("verdict", {"symbol": "SBIN", "fresh": True})
    assert got["ok"] is True and got["data"]["fresh"] is True
    assert got["data"]["close"] == 812.5
    assert world.calls == [("verdict_cli", ["--symbol", "SBIN"])]
    assert capsys.readouterr().out == ""  # the CLI's own printout was captured


def test_verdict_fresh_null_counts_as_false(world, monkeypatch):
    world.verdicts["SBIN"] = _row()
    _fake_verdict_cli(monkeypatch, world)
    got = tools.call("verdict", {"symbol": "SBIN", "fresh": None})
    assert got["ok"] is True and "fresh" not in got["data"]
    assert world.calls == []  # no model call
    assert tools.call("verdict", {"symbol": "SBIN", "fresh": "yes"})["ok"] is False


def test_verdict_fresh_that_stores_nothing_is_a_failure(world, monkeypatch):
    _fake_verdict_cli(monkeypatch, world, store=False)
    got = tools.call("verdict", {"symbol": "SBIN", "fresh": True})
    assert got["ok"] is False and "no verdict stored" in got["error"]


def test_verdict_fresh_refuses_an_unknown_symbol_before_spending_a_model_call(world, monkeypatch):
    _no_call_made(monkeypatch, world)
    got = tools.call("verdict", {"symbol": "NOTASTOCK", "fresh": True})
    assert got["ok"] is False and got["hint"] == "athena search NOTASTOCK"
    assert world.calls == []


def test_verdict_fresh_failure_exit_code_is_reported(world, monkeypatch):
    monkeypatch.setattr("athena.verdicts.cli.main", lambda argv: 1)
    got = tools.call("verdict", {"symbol": "SBIN", "fresh": True})
    assert got["ok"] is False and "failed" in got["error"]


def test_research_keeps_parts_when_one_fails(world, monkeypatch):
    _fake_fundamentals(monkeypatch, world)
    monkeypatch.setattr("athena.valuation.page.main", lambda argv: (_ for _ in ()).throw(RuntimeError("boom")))
    world.verdicts["SBIN"] = _row()
    got = tools.call("research", {"symbol": "SBIN"})
    assert got["ok"] is True
    data = got["data"]
    assert set(data) == {"fundamentals", "valuation", "verdict"}
    assert data["fundamentals"]["key"][0]["value"] == 17.2
    assert "error" in data["valuation"] and "boom" not in json.dumps(data)  # the error text is hidden
    assert data["verdict"]["payload"]["verdict"]["conviction"] == 55


def test_research_reports_a_missing_verdict_beside_the_other_parts(world, monkeypatch):
    _fake_fundamentals(monkeypatch, world)
    _fake_valuation(monkeypatch, world)
    got = tools.call("research", {"symbol": "SBIN"})
    assert got["ok"] is True
    assert got["data"]["verdict"]["error"] == "no verdict stored for SBIN"
    assert got["data"]["fundamentals"]["symbol"] == "SBIN"


def test_research_for_an_unknown_symbol_is_a_failure_with_a_search_hint(world, monkeypatch):
    unknown = {"symbol": "NOTASTOCK", "basis": "consolidated", "error": "no statements stored"}
    _fake_fundamentals(monkeypatch, world, unknown)
    _fake_valuation(monkeypatch, world, unknown)
    got = tools.call("research", {"symbol": "NOTASTOCK"})
    assert got["ok"] is False
    assert "athena search NOTASTOCK" in got["hint"]


def test_research_on_a_fresh_clone_names_every_fill_command(world, monkeypatch):
    _no_call_made(monkeypatch, world)
    for module in (fundamentals_store, reference_store, market):
        module.DEFAULT_PATH.unlink()
    got = tools.call("research", {"symbol": "SBIN"})
    assert got["ok"] is False
    for command in ("python -m athena.fundamentals.ingest", "python -m athena.reference load", "python -m athena.warehouse.build"):
        assert command in got["hint"], command
    assert got["hint"].count("python -m athena.fundamentals.ingest") == 1  # shared hints are not repeated
    assert world.calls == []


@pytest.mark.parametrize("name", ["fundamentals", "valuation", "verdict", "research", "analyse"])
def test_bad_symbol_refused_before_any_call(world, monkeypatch, name):
    _no_call_made(monkeypatch, world)
    got = tools.call(name, {"symbol": "SBIN;rm"})
    assert got["ok"] is False
    assert world.calls == [] and world.opened == []


def test_missing_store_gives_hint(world, monkeypatch):
    _no_call_made(monkeypatch, world)
    fundamentals_store.DEFAULT_PATH.unlink()
    got = tools.call("fundamentals", {"symbol": "SBIN"})
    assert got["ok"] is False
    assert got["error"].startswith("no data yet: ") and str(fundamentals_store.DEFAULT_PATH) in got["error"]
    assert got["hint"] == "python -m athena.fundamentals.ingest"

    reference_store.DEFAULT_PATH.unlink()
    valuation = tools.call("valuation", {"symbol": "SBIN"})
    assert valuation["ok"] is False and valuation["error"].startswith("no data yet: ")

    market.DEFAULT_PATH.unlink()
    for name, args in (("verdict", {"symbol": "SBIN"}), ("analyse", {"symbol": "SBIN"}), ("screen", {}), ("search", {"text": "state bank"})):
        got = tools.call(name, args)
        assert got["ok"] is False, name
        assert got["error"].startswith("no data yet: ") and str(market.DEFAULT_PATH) in got["error"], name
        assert got["hint"] == "python -m athena.warehouse.build", name
    assert world.calls == [] and world.opened == []


def test_only_the_reference_store_missing_stops_valuation_on_the_reference_check(world, monkeypatch):
    _no_call_made(monkeypatch, world)
    reference_store.DEFAULT_PATH.unlink()
    got = tools.call("valuation", {"symbol": "SBIN"})
    assert got["ok"] is False
    assert str(reference_store.DEFAULT_PATH) in got["error"]
    assert got["hint"] == "python -m athena.reference load"
    assert world.calls == []


def test_a_library_file_not_found_error_becomes_no_data_yet(world, monkeypatch):
    def main(argv):
        raise FileNotFoundError(2, "No such file", "somewhere.duckdb")

    monkeypatch.setattr("athena.fundamentals.page.main", main)
    got = tools.call("fundamentals", {"symbol": "SBIN"})
    assert got["ok"] is False and got["error"] == "no data yet: somewhere.duckdb"


def test_screen_passes_the_kinds_and_reads_read_only(world):
    assert tools.call("screen", {})["data"] == world.screen
    got = tools.call("screen", {"kinds": ["stock", "etf"]})
    assert got["ok"] is True
    assert world.screen_kinds == [None, ["stock", "etf"]]
    assert all(read_only for _, read_only in world.opened)
    assert tools.call("screen", {"kinds": [1]})["ok"] is False


def test_search_limits_results_to_ten(world):
    world.universe = [{"symbol": f"ABC{n:03d}", "kind": "stock", "name": f"Abc Industries {n}", "isin": ""} for n in range(30)]
    got = tools.call("search", {"text": "abc"})
    assert got["ok"] is True
    assert len(got["data"]) == 10
    assert set(got["data"][0]) == {"symbol", "name", "exchange"}
    assert len({row["symbol"] for row in got["data"]}) == 10


def test_search_finds_a_ticker_and_a_name_without_a_model(world):
    exact = tools.call("search", {"text": "sbin"})
    assert exact["ok"] is True
    assert exact["data"] == [{"symbol": "SBIN", "name": "State Bank of India", "exchange": "NSE"}]
    by_name = tools.call("search", {"text": "State Bank of India"})
    assert by_name["data"][0]["symbol"] == "SBIN"


def test_search_with_no_match_is_an_empty_list(world):
    got = tools.call("search", {"text": "zzzzqqqq"})
    assert got["ok"] is True and got["data"] == []


def test_search_text_is_free_but_limited_to_eighty_characters(world):
    assert tools.call("search", {"text": "state bank of india & co."})["ok"] is True  # not a symbol shape, and that is fine
    assert tools.call("search", {"text": "x" * 81})["ok"] is False
    assert tools.call("search", {"text": "x" * 80})["ok"] is True
    assert tools.call("search", {"text": "   "})["ok"] is False
    assert tools.call("search", {})["ok"] is False


def test_analyse_returns_the_report_text(world, monkeypatch, capsys):
    def main(argv):
        world.calls.append(("analyse", list(argv)))
        print("SBIN: a fresh analysis")
        return 0

    monkeypatch.setattr("athena.cli.main", main)
    got = tools.call("analyse", {"symbol": "sbin"})
    assert got["ok"] is True
    assert got["data"] == {"text": "SBIN: a fresh analysis"}
    assert world.calls == [("analyse", ["SBIN"])]
    assert capsys.readouterr().out == ""


def test_analyse_refuses_an_unknown_symbol_before_spending_a_model_call(world, monkeypatch):
    _no_call_made(monkeypatch, world)
    got = tools.call("analyse", {"symbol": "NOTASTOCK"})
    assert got["ok"] is False and got["error"] == "unknown symbol: NOTASTOCK" and got["hint"] == "athena search NOTASTOCK"
    assert world.calls == []  # the analysis, which calls the models, was never started


def test_analyse_hides_a_key_that_reaches_its_report(world, monkeypatch):
    def main(argv):
        print("SBIN: hold. sent with Authorization: Bearer TOK12345 and token=abc123")
        return 0

    monkeypatch.setattr("athena.cli.main", main)
    got = tools.call("analyse", {"symbol": "SBIN"})
    assert got["ok"] is True
    assert "TOK12345" not in json.dumps(got) and "abc123" not in json.dumps(got)
    assert "SBIN: hold." in got["data"]["text"]


def test_analyse_that_needs_clarification_is_a_failure_with_a_search_hint(world, monkeypatch):
    world.universe.append({"symbol": "NOTASTOCK", "kind": "stock", "name": "Not A Stock Ltd", "isin": ""})  # known, but the name fits more than one

    def main(argv):
        print("Which instrument did you mean?\n  1. NOTASTOCK LTD")
        return 2

    monkeypatch.setattr("athena.cli.main", main)
    got = tools.call("analyse", {"symbol": "NOTASTOCK"})
    assert got["ok"] is False and got["hint"] == "athena search NOTASTOCK"


def test_analyse_error_exit_is_a_failure(world, monkeypatch):
    def main(argv):
        print("error: nothing came back from https://x.test/p?key=SECRET")
        return 1

    monkeypatch.setattr("athena.cli.main", main)
    got = tools.call("analyse", {"symbol": "SBIN"})
    assert got["ok"] is False and "SECRET" not in json.dumps(got)


def test_research_error_paths_hide_every_secret_shape(world, monkeypatch):
    monkeypatch.setattr(tools, "read_setting", lambda name, *a, **k: "sk-test-1234567890" if name == "OPENROUTER_API_KEY" else "")
    monkeypatch.setattr(tools, "_secret_cache", None)
    leaks = ("TOK12345", "u:p@", "abc123", "hunter22", "sk-test-1234567890")

    def analyse(argv):
        print("error: Bearer TOK12345 via https://u:p@h.io/x token=abc123")
        return 1

    monkeypatch.setattr("athena.cli.main", analyse)
    got = tools.call("analyse", {"symbol": "SBIN"})
    assert got["ok"] is False and not any(leak in json.dumps(got) for leak in leaks)

    doc = {"symbol": "SBIN", "basis": "consolidated", "error": "busy: password=hunter22 sk-test-1234567890", "busy": True}
    _fake_fundamentals(monkeypatch, world, doc)
    got = tools.call("fundamentals", {"symbol": "SBIN"})
    assert got["ok"] is False and not any(leak in json.dumps(got) for leak in leaks)

    def locked(*args, **kwargs):
        raise duckdb.IOException("cannot open: Bearer TOK12345")

    monkeypatch.setattr(market, "Warehouse", locked)
    got = tools.call("screen", {})
    assert got["ok"] is False and not any(leak in json.dumps(got) for leak in leaks)


def test_the_command_prints_exactly_one_json_object(world, monkeypatch, capsys):
    _fake_fundamentals(monkeypatch, world)
    assert cli.main(["fundamentals", "SBIN", "--basis", "standalone"]) == 0
    out = capsys.readouterr().out
    assert len(out.splitlines()) == 1
    assert json.loads(out)["ok"] is True
    assert cli.main(["screen", "--kinds", "stock", "etf"]) == 0
    assert world.screen_kinds[-1] == ["stock", "etf"]
    capsys.readouterr()
    assert cli.main(["verdict", "NOTASTOCK"]) == 1
    failed = json.loads(capsys.readouterr().out)
    assert failed["ok"] is False and failed["hint"] == "athena search NOTASTOCK"


# ---- quote, screen filters and resolve_symbol ------------------------------------------------------


def _market(world: World) -> None:
    world.screen = [
        {"symbol": "SBIN", "name": "State Bank of India", "kind": "stock", "sector": "Financials", "close": 812.5, "data_as_of": date(2026, 11, 30),
         "ret_1d": 0.5, "ret_1m": 2.0, "ret_1y": 20.0, "from_52w_high": -3.0, "from_52w_low": 40.0, "pe": 9.0},
        {"symbol": "TCS", "name": "Tata Consultancy Services", "kind": "stock", "sector": "IT", "close": 3900.0, "data_as_of": date(2026, 11, 30),
         "ret_1d": -0.2, "ret_1m": 1.0, "ret_1y": 35.0, "from_52w_high": -8.0, "from_52w_low": 25.0, "pe": 28.0},
        {"symbol": "INFY", "name": "Infosys", "kind": "stock", "sector": "IT", "close": 1500.0, "data_as_of": date(2026, 11, 29),
         "ret_1d": 0.1, "ret_1m": -1.0, "ret_1y": None, "from_52w_high": -12.0, "from_52w_low": 18.0, "pe": 24.0},
        {"symbol": "NIFTYBEES", "name": "Nifty BeES", "kind": "etf", "sector": None, "close": 270.0, "data_as_of": date(2026, 11, 30),
         "ret_1d": 0.3, "ret_1m": 1.5, "ret_1y": 12.0, "from_52w_high": -1.0, "from_52w_low": 15.0, "pe": None},
    ]


def test_quote_gives_the_close_and_its_day_for_one_symbol(world):
    _market(world)
    got = tools.call("quote", {"symbols": ["sbin"]})
    assert got["ok"] is True
    data = got["data"]
    assert data["price_note"] == "last stored daily close from the warehouse, not a live price"
    assert data["not_found"] == []
    (row,) = data["rows"]
    assert tuple(row) == ("symbol", "name", "kind", "sector", "close", "data_as_of", "ret_1d", "ret_1m", "ret_1y", "from_52w_high", "from_52w_low")
    assert row["symbol"] == "SBIN" and row["close"] == 812.5 and row["data_as_of"] == "2026-11-30"
    assert "disclaimer" not in got and "disclaimer" not in data
    assert all(read_only for _, read_only in world.opened)


def test_quote_lists_symbols_it_does_not_know(world):
    _market(world)
    got = tools.call("quote", {"symbols": ["SBIN", "NOPE", "TCS"]})
    assert got["ok"] is True
    assert got["data"]["not_found"] == ["NOPE"]
    assert [row["symbol"] for row in got["data"]["rows"]] == ["SBIN", "TCS"]


def test_quote_with_no_known_symbol_fails_with_a_search_hint(world):
    _market(world)
    got = tools.call("quote", {"symbols": ["NOPE"]})
    assert got["ok"] is False
    assert got["error"] == "unknown symbol: NOPE"
    assert "athena search" in got["hint"]


def test_quote_refuses_more_than_twenty_symbols(world):
    _market(world)
    got = tools.call("quote", {"symbols": [f"AB{n}" for n in range(21)]})
    assert got["ok"] is False and "20" in got["error"]
    assert world.opened == []
    assert tools.call("quote", {"symbols": []})["ok"] is False


def test_quote_without_a_warehouse_says_no_data_yet(world):
    market.DEFAULT_PATH.unlink()
    got = tools.call("quote", {"symbols": ["SBIN"]})
    assert got["ok"] is False and got["error"].startswith("no data yet")
    assert got["hint"] == "python -m athena.warehouse.build"


def test_screen_filters_by_symbols(world):
    _market(world)
    got = tools.call("screen", {"symbols": ["tcs", "SBIN", "NOPE"]})
    assert got["ok"] is True
    assert [row["symbol"] for row in got["data"]["rows"]] == ["SBIN", "TCS"]  # the warehouse order is kept
    assert got["data"]["not_found"] == ["NOPE"]  # an unknown ticker is said, as quote says it
    assert tools.call("screen", {"symbols": ["SBIN"]})["data"]["not_found"] == []
    assert tools.call("screen", {"symbols": [f"AB{n}" for n in range(51)]})["ok"] is False


def test_screen_with_symbols_and_a_sort_keeps_not_found_as_tickers_only(world):
    _market(world)
    got = tools.call("screen", {"symbols": ["SBIN", "TCS", "INFY", "NOPE"], "sort": "ret_1y"})
    assert got["ok"] is True
    assert got["data"]["not_found"] == ["NOPE"]  # only the unknown tickers, as strings
    assert [row["symbol"] for row in got["data"]["rows"]] == ["TCS", "SBIN", "INFY"]  # INFY has no ret_1y figure: still shown, last


def test_screen_sorts_and_limits(world):
    _market(world)
    got = tools.call("screen", {"sort": "ret_1y", "limit": 2})
    assert [row["symbol"] for row in got["data"]] == ["TCS", "SBIN"]
    ascending = tools.call("screen", {"sort": "ret_1y", "descending": False})
    assert [row["symbol"] for row in ascending["data"]] == ["NIFTYBEES", "SBIN", "TCS", "INFY"]  # a row with no figure goes last either way
    assert tools.call("screen", {"limit": 0})["ok"] is False
    assert tools.call("screen", {"limit": 101})["ok"] is False


def test_screen_refuses_an_unknown_sort_column(world):
    _market(world)
    assert tools.call("screen", {"sort": "name"})["ok"] is False
    assert tools.call("screen", {"sort": "nonsense"})["ok"] is False


def test_screen_without_filters_is_unchanged(world):
    _market(world)
    assert tools.call("screen", {})["data"] == world.screen
    assert tools.call("screen", {"descending": True})["data"] == world.screen


def test_resolve_symbol_takes_an_exact_ticker(world):
    from athena.agent.t_research import resolve_symbol

    assert resolve_symbol("sbin") == "SBIN"
    assert resolve_symbol("NOTHING AT ALL") is None


def test_resolve_symbol_takes_a_unique_name(world):
    from athena.agent.t_research import resolve_symbol

    assert resolve_symbol("State Bank of India") == "SBIN"


def test_resolve_symbol_takes_an_exact_unique_name_with_relatives(world):
    from athena.agent.t_research import resolve_symbol

    world.universe = [
        {"symbol": "BAJAJ-AUTO", "kind": "stock", "name": "Bajaj Auto Limited", "isin": "INE917I01010"},
        {"symbol": "BAJFINANCE", "kind": "stock", "name": "Bajaj Finance Limited", "isin": "INE296A01024"},
        {"symbol": "BAJAJFINSV", "kind": "stock", "name": "Bajaj Finserv Limited", "isin": "INE918I01026"},
        {"symbol": "BAJAJST", "kind": "stock", "name": "Bajaj Steel Industries Limited", "isin": "INE704C01027"},
        {"symbol": "HDFCBANK", "kind": "stock", "name": "HDFC Bank Limited", "isin": "INE040A01034"},
        {"symbol": "HDFCLIFE", "kind": "stock", "name": "HDFC Life Insurance Company Limited", "isin": "INE795G01014"},
        {"symbol": "ICICIBANK", "kind": "stock", "name": "ICICI Bank Limited", "isin": "INE090A01021"},
    ]
    assert resolve_symbol("bajaj auto") == "BAJAJ-AUTO"
    assert resolve_symbol("Bajaj Auto Limited") == "BAJAJ-AUTO"
    assert resolve_symbol("hdfc bank") == "HDFCBANK"
    assert resolve_symbol("bajaj-auto") == "BAJAJ-AUTO" and resolve_symbol("INE040A01034") == "HDFCBANK"


def test_resolve_symbol_does_not_settle_a_partial_or_fuzzy_name(world):
    from athena.agent.t_research import resolve_symbol

    world.universe = [
        {"symbol": "BAJAJ-AUTO", "kind": "stock", "name": "Bajaj Auto Limited", "isin": "INE917I01010"},
        {"symbol": "BAJFINANCE", "kind": "stock", "name": "Bajaj Finance Limited", "isin": "INE296A01024"},
        {"symbol": "HDFCBANK", "kind": "stock", "name": "HDFC Bank Limited", "isin": "INE040A01034"},
    ]
    assert resolve_symbol("bajaj") is None
    assert resolve_symbol("hdfc bnk") is None  # a typo of one name is a fuzzy match: the person is asked
    assert resolve_symbol("hdfc") is None


def test_search_still_lists_the_relatives_of_an_exact_name(world):
    world.universe = [
        {"symbol": "BAJAJ-AUTO", "kind": "stock", "name": "Bajaj Auto Limited", "isin": "INE917I01010"},
        {"symbol": "BAJFINANCE", "kind": "stock", "name": "Bajaj Finance Limited", "isin": "INE296A01024"},
    ]
    got = tools.call("search", {"text": "bajaj auto"})
    assert [row["symbol"] for row in got["data"]] == ["BAJAJ-AUTO", "BAJFINANCE"]


def test_resolve_symbol_gives_none_for_an_ambiguous_name(world):
    from athena.agent.t_research import resolve_symbol

    world.universe = [
        {"symbol": "TATAPOWER", "kind": "stock", "name": "Tata Power Company", "isin": "INE245A01021"},
        {"symbol": "TATASTEEL", "kind": "stock", "name": "Tata Steel", "isin": "INE081A01020"},
    ]
    assert resolve_symbol("Tata") is None
