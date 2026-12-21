import importlib.util
import json
from dataclasses import asdict, replace
from datetime import date, timedelta
from pathlib import Path

import pytest
from bar_factory import NOW, make_bars

from athena.agent.envelope import dumps
from athena.clock import utc_now
from athena.backtest.cli import BacktestWorld, run_rules
from athena.backtest.request import (
    MAX_SYMBOLS,
    BacktestReport,
    SymbolReport,
    format_report,
    parse_request,
    report_json,
    rules_for,
    run_request,
)
from athena.backtest.rules import RULES
from athena.backtest.summary import facts, table_rows
from athena.contracts import AthenaError, Record
from athena.dashboard.backtest_view import build_backtest_view
from athena.loaders.nse_masters import EQUITY_DATASET, ETF_DATASET
from athena.resolver import InstrumentIndex, InstrumentResolver
from athena.store import DataStore
from athena.strategies.parse import StrategyError, parse_strategy
from athena.trading_calendar import ist_date

ROOT = Path(__file__).resolve().parents[1]
GOLDEN = ROOT / "tests" / "golden" / "backtest_default.json"
GOLDEN_RULES = {"rule": "both", "preset": "golden_cross"}


def wiggly(count, base=100.0, tilt=0.1):
    """Rises and falls in long swings with some jitter, so that moving-average and RSI strategies trade on it."""
    return [base + i * tilt + 25.0 * abs((i % 220) - 110) / 110 + ((i * 7) % 11) * 0.5 for i in range(count)]


def day_of(bar):
    return ist_date(bar.timestamp)


def resolver():
    store = DataStore()
    for symbol, name in (("SBIN", "State Bank of India"), ("SBILIFE", "SBI Life Insurance Company Limited"), ("TCS", "Tata Consultancy Services Limited")):
        store.put(Record(EQUITY_DATASET, symbol, NOW, "x", {"name": name, "isin": "INE000000000"}))
    store.put(Record(ETF_DATASET, "NIFTYBEES", NOW, "x", {"name": "NIPINDETFNIFTYBEES", "isin": "INF000000000"}))
    return InstrumentResolver(InstrumentIndex.from_store(store, now=NOW))


def world(histories=None, calls=None, **extra):
    """A fake world: SBIN has 700 bars, TCS 450 (listed later), NIFTYBEES 700. `calls` records what was asked of it."""
    histories = histories or {
        "SBIN": make_bars(wiggly(700), symbol="SBIN"),
        "TCS": make_bars(wiggly(450, base=300.0, tilt=0.2), symbol="TCS"),
        "NIFTYBEES": make_bars(wiggly(700, base=50.0, tilt=0.05), symbol="NIFTYBEES"),
    }
    calls = calls if calls is not None else []
    longest = max(histories.values(), key=len)
    days = [day_of(bar) for bar in longest]
    rate = {day: 100.0 * 1.0002**i for i, day in enumerate(days)}
    index = {day: 1000.0 + i for i, day in enumerate(days)}

    def fetch_bars(symbol):
        calls.append(("fetch_bars", symbol))
        return list(histories[symbol])

    def fetch_since(symbol, since):
        calls.append(("fetch_since", symbol, since))
        return [bar for bar in histories[symbol] if day_of(bar) >= since]

    def market_since(since):
        calls.append(("market_since", since))
        return rate, index

    fields = dict(fetch_since=fetch_since, market_since=market_since, today=lambda: ist_date(longest[-1].timestamp) + timedelta(days=1))
    return BacktestWorld(resolver(), fetch_bars, rate, index, **{**fields, **extra})


def _sma(length):
    return {"ind": "sma", "params": {"length": length}}


SWING = {  # trades often on the swings wiggly() makes
    "name": "swing",
    "entry": {"op": "crosses_above", "left": {"price": "close"}, "right": _sma(30)},
    "exit": {"op": "crosses_below", "left": {"price": "close"}, "right": _sma(30)},
}


def summaries(report):
    return [(s.symbol, [run.summary for run in s.runs]) for s in report.symbols]


# ---- parsing ----

def test_parse_takes_one_symbol_or_several_and_drops_repeats():
    assert parse_request({"symbols": "sbin"}).symbols == ("SBIN",)
    assert parse_request({"symbols": ["sbin", "TCS", " SBIN ", "tcs"]}).symbols == ("SBIN", "TCS")
    assert parse_request({"symbol": "tcs"}).symbols == ("TCS",)  # the old single form, for the worker
    for raw in ({}, {"symbols": []}, {"symbols": ""}):
        with pytest.raises(ValueError, match="at least one symbol"):
            parse_request(raw)
    with pytest.raises(ValueError, match="not a symbol"):
        parse_request({"symbols": ["SBIN", "not a ticker!"]})


def test_parse_refuses_more_than_ten_symbols_and_names_the_limit():
    names = [f"SYM{n}" for n in range(MAX_SYMBOLS + 1)]
    assert len(parse_request({"symbols": names[:MAX_SYMBOLS]}).symbols) == MAX_SYMBOLS == 10
    with pytest.raises(ValueError, match="at most 10 symbols, got 11"):
        parse_request({"symbols": names})
    with pytest.raises(ValueError, match="got 13"):
        parse_request({"symbols": names[:10] + names[:3]})  # repeats count: the number asked for is what is bounded
    assert len(parse_request({"symbols": names[:5] + names[:3]}).symbols) == 5  # and a few repeats under the limit are folded


def test_parse_refuses_bad_dates_and_a_start_after_the_end():
    request = parse_request({"symbols": "SBIN", "from": "2020-01-31", "to": "2021-02-28"})
    assert (request.start.isoformat(), request.end.isoformat()) == ("2020-01-31", "2021-02-28")
    assert parse_request({"symbols": "SBIN", "from": None, "to": ""}).start is None
    for bad in ("2020-13-01", "yesterday", 20200131, "31/01/2020"):
        with pytest.raises(ValueError, match="'from' must be a date written like 2024-01-31"):
            parse_request({"symbols": "SBIN", "from": bad})
    with pytest.raises(ValueError, match="'to' must be a date"):
        parse_request({"symbols": "SBIN", "to": "soon"})
    with pytest.raises(ValueError, match="start 2022-01-01 is after the end 2021-01-01"):
        parse_request({"symbols": "SBIN", "from": "2022-01-01", "to": "2021-01-01"})
    assert parse_request({"symbols": "SBIN", "from": "2022-01-01", "to": "2022-01-01"}).end == parse_request({"symbols": "SBIN", "from": "2022-01-01"}).start


def test_parse_reads_the_rule_presets_strategy_trees_and_saved_names():
    mine = {"name": "mine", "entry": {"op": "gt", "left": {"price": "close"}, "right": {"const": 1}}, "exit": {"op": "lt", "left": {"price": "close"}, "right": {"const": 0}}}
    kept = {"name": "kept", **{k: v for k, v in mine.items() if k != "name"}}
    asked = []

    def saved(name):
        asked.append(name)
        return parse_strategy(kept)

    request = parse_request({"symbols": "SBIN", "rule": "trend", "preset": ["golden_cross", "rsi_reversion"], "strategy": mine, "saved": "kept"}, saved)
    assert request.rule == "trend" and request.presets == ("golden_cross", "rsi_reversion") and request.saved == ("kept",) and asked == ["kept"]
    assert [s.name for s in request.strategies] == ["mine", "kept"]
    assert parse_request({"symbols": "SBIN", "preset": "golden_cross", "strategy": [mine]}).presets == ("golden_cross",)
    for raw, words in (({"rule": "magic"}, "rule must be one of"), ({"preset": "nope"}, "unknown preset 'nope'"), ({"saved": "x"}, "saved strategies are not available")):
        with pytest.raises(ValueError, match=words):
            parse_request({"symbols": "SBIN", **raw})
    with pytest.raises(ValueError, match="two rules are named 'mine'"):
        parse_request({"symbols": "SBIN", "strategy": [mine, mine]})


def test_nothing_chosen_means_both_built_in_rules():
    assert rules_for(parse_request({"symbols": "SBIN"})) == ["trend", "persona"] == list(RULES)
    assert rules_for(parse_request({"symbols": "SBIN", "rule": "both"})) == ["trend", "persona"]
    assert rules_for(parse_request({"symbols": "SBIN", "rule": "persona"})) == ["persona"]
    only = rules_for(parse_request({"symbols": "SBIN", "preset": "golden_cross"}))
    assert [rule.name for rule in only] == ["Golden cross"]  # a preset alone replaces the built-in rules, as the command does
    both = rules_for(parse_request({"symbols": "SBIN", "rule": "trend", "preset": "golden_cross"}))
    assert both[0] == "trend" and both[1].name == "Golden cross"


def test_a_bad_strategy_is_refused_with_the_engines_words_and_nothing_runs():
    broken = {"name": "x", "entry": {"op": "nope"}, "exit": {"op": "lt"}}
    with pytest.raises(StrategyError) as direct:
        parse_strategy(broken)
    with pytest.raises(ValueError) as through:
        parse_request({"symbols": "SBIN", "strategy": broken})
    assert str(through.value) == str(direct.value)
    with pytest.raises(ValueError):  # no request exists, so there is nothing for the world to be asked
        parse_request({"symbols": ["SBIN", "TCS"], "preset": "golden_cross", "strategy": broken})


# ---- running ----

def test_a_request_without_dates_gives_exactly_todays_runs():
    short = {"SBIN": make_bars(wiggly(420), symbol="SBIN"), "TCS": make_bars(wiggly(420, base=300.0, tilt=0.2), symbol="TCS")}
    fake = world(short)
    report = run_request(fake, parse_request({"symbols": ["SBIN", "TCS"]}))
    for symbol in report.symbols:
        today = run_rules(short[symbol.symbol], list(RULES), fake.riskfree, fake.index)
        assert [run.summary for run in symbol.runs] == [run.summary for run in today]
        assert [run.result for run in symbol.runs] == [run.result for run in today]
        assert [run.blinded_identical for run in symbol.runs] == [run.blinded_identical for run in today]
        assert symbol.window.start_index == 330 and symbol.window.requested_start is None and symbol.window.start == symbol.runs[0].summary.start


def test_a_request_without_dates_fetches_the_long_history_and_keeps_todays_short_history_behaviour():
    calls = []
    only_just = {"SBIN": make_bars(wiggly(340), symbol="SBIN")}  # today this runs a nine-day backtest; a window of under twenty days must not stop it
    report = run_request(world(only_just, calls), parse_request({"symbols": "SBIN", "preset": "golden_cross"}))
    assert report.ok and report.symbols[0].runs[0].summary.bars == 340 - 330 and [c[0] for c in calls] == ["fetch_bars"]
    too_few = run_request(world({"SBIN": make_bars(wiggly(300), symbol="SBIN")}), parse_request({"symbols": "SBIN", "preset": "golden_cross"}))
    assert not too_few.ok and "needs more than 331 daily bars, got 300" in too_few.symbols[0].error


def test_each_symbol_has_its_own_summary_against_buy_and_hold():
    fake = world()
    report = run_request(fake, parse_request({"symbols": ["SBIN", "NIFTYBEES"], "preset": "golden_cross"}))
    a, b = report.symbols
    assert a.identifier == "SBIN" and b.identifier == "NIFTYBEES"
    alone = run_request(fake, parse_request({"symbols": "NIFTYBEES", "preset": "golden_cross"}))
    assert b.runs[0].summary == alone.symbols[0].runs[0].summary  # another symbol in the request changes nothing
    assert a.runs[0].summary.benchmark_total_return != b.runs[0].summary.benchmark_total_return
    assert a.runs[0].summary.total_return == pytest.approx(a.runs[0].result.equity[-1] / 100.0 - 1)
    assert a.runs[0].summary.benchmark_total_return == pytest.approx(a.runs[0].result.benchmark[-1] / 100.0 - 1)


def test_the_comparison_has_one_row_per_symbol_and_rule_and_flags_different_windows():
    fake = world()
    dated = parse_request({"symbols": ["SBIN", "NIFTYBEES"], "preset": ["golden_cross", "rsi_reversion"], "from": day_of(fake_bars(fake, "SBIN", 500)).isoformat()})
    report = run_request(fake, dated)
    assert [(row.symbol, row.rule) for row in report.comparison] == [
        ("SBIN", "Golden cross"), ("SBIN", "RSI mean reversion"), ("NIFTYBEES", "Golden cross"), ("NIFTYBEES", "RSI mean reversion"),
    ]
    assert not any(row.window_differs for row in report.comparison)
    for row, run in zip(report.comparison, [r for s in report.symbols for r in s.runs]):
        assert (row.start, row.end, row.total_return, row.excess_return, row.trades, row.sharpe) == (
            run.summary.start, run.summary.end, run.summary.total_return, run.summary.excess_return, run.summary.trades, run.summary.sharpe
        )
    # TCS listed later: asked for a start earlier than it can have, it moves, and every row says the windows differ
    moved = run_request(fake, parse_request({"symbols": ["SBIN", "TCS"], "preset": "golden_cross", "from": day_of(fake_bars(fake, "SBIN", 400)).isoformat()}))
    assert {row.symbol: row.start for row in moved.comparison}["TCS"] != {row.symbol: row.start for row in moved.comparison}["SBIN"]
    assert all(row.window_differs for row in moved.comparison)


def fake_bars(fake, symbol, index):
    return fake.fetch_bars(symbol)[index]


def test_a_failing_or_ambiguous_symbol_is_reported_and_the_others_run():
    fake = world()
    report = run_request(fake, parse_request({"symbols": ["SBIN", "SBI", "ZZNOPE", "TCS"], "preset": "golden_cross"}))
    by_name = {s.symbol: s for s in report.symbols}
    assert [s.symbol for s in report.symbols] == ["SBIN", "SBI", "ZZNOPE", "TCS"]
    assert by_name["SBIN"].ok and by_name["TCS"].ok and report.ok
    assert not by_name["SBI"].ok and "could be more than one instrument" in by_name["SBI"].error and "SBILIFE" in by_name["SBI"].error
    assert not by_name["ZZNOPE"].ok and by_name["ZZNOPE"].error
    assert {row.symbol for row in report.comparison} == {"SBIN", "TCS"}
    thin = run_request(world({"SBIN": make_bars(wiggly(100), symbol="SBIN")}), parse_request({"symbols": "SBIN", "preset": "golden_cross", "from": "2026-09-01"}))
    assert not thin.ok and "SBIN" == thin.symbols[0].symbol and thin.symbols[0].error


def test_a_non_equity_or_a_crashing_fetch_is_a_reason_not_a_crash():
    def broken(symbol):
        raise RuntimeError("socket closed for https://host/path?apikey=abcdefgh12345678")

    report = run_request(replace(world(), fetch_bars=broken), parse_request({"symbols": ["SBIN"], "preset": "golden_cross"}))
    assert not report.ok and report.symbols[0].error == "the run failed (RuntimeError)"


def test_all_symbols_failing_is_not_ok():
    report = run_request(world(), parse_request({"symbols": ["ZZNOPE", "SBI"], "preset": "golden_cross"}))
    assert not report.ok and report.comparison == () and all(not s.ok for s in report.symbols) and len(report.symbols) == 2
    assert report_json(report)["symbols"][0]["ok"] is False
    assert format_report(report).count("not run -") == 2


def slow_world(seconds_each, clock):
    """A world in which each symbol takes `seconds_each` of the fake clock."""
    fake = world()
    fetch = fake.fetch_bars

    def slow(symbol):
        clock[0] += seconds_each
        return fetch(symbol)

    return replace(fake, fetch_bars=slow)


def test_symbols_not_started_by_the_deadline_are_listed_as_not_run():
    clock = [0.0]
    calls = []
    fake = slow_world(10, clock)
    report = run_request(
        replace(fake, fetch_bars=lambda s: calls.append(s) or fake.fetch_bars(s)), parse_request({"symbols": ["SBIN", "TCS", "NIFTYBEES"], "preset": "golden_cross"}),
        deadline=25.0, now=lambda: clock[0], min_seconds=0,
    )
    assert [s.symbol for s in report.symbols] == ["SBIN", "TCS"] and report.not_run == ("NIFTYBEES",)  # a third would start at 20 s and, at 10 s a symbol, end at 30 s, after the deadline
    assert "NIFTYBEES" not in calls
    assert report_json(report)["not_run"] == ["NIFTYBEES"] and "NIFTYBEES" in format_report(report)
    late = run_request(world(), parse_request({"symbols": ["SBIN", "TCS"], "preset": "golden_cross"}), deadline=0.0, now=lambda: 5.0)
    assert late.symbols == () and late.not_run == ("SBIN", "TCS") and not late.ok


def test_a_symbol_that_would_not_finish_before_the_deadline_is_not_started():
    from athena.backtest.request import MIN_SYMBOL_SECONDS

    assert MIN_SYMBOL_SECONDS == 45
    clock = [0.0]
    report = run_request(
        slow_world(100, clock), parse_request({"symbols": ["SBIN", "TCS"], "preset": "golden_cross"}), deadline=190.0, now=lambda: clock[0],
    )
    # the first symbol took 100 s; at 100 s there are 90 s left, less than a symbol takes: the second is not started, and the first is kept
    assert [s.symbol for s in report.symbols] == ["SBIN"] and report.not_run == ("TCS",) and report.ok
    # with no time known yet, a first symbol needs a margin of its own: 45 s must be left
    clock[0] = 0.0
    nothing = run_request(slow_world(1, clock), parse_request({"symbols": ["SBIN"], "preset": "golden_cross"}), deadline=44.0, now=lambda: clock[0])
    assert nothing.symbols == () and nothing.not_run == ("SBIN",)
    clock[0] = 0.0
    started = run_request(slow_world(1, clock), parse_request({"symbols": ["SBIN"], "preset": "golden_cross"}), deadline=46.0, now=lambda: clock[0])
    assert [s.symbol for s in started.symbols] == ["SBIN"]


def test_a_date_is_written_year_month_day_and_lies_between_1990_and_a_year_ahead():
    for text in ("20240131", "2024-W05-3", "2024-1-31", "31-01-2024", "2024-01-31T00:00", "0001-01-01", "1989-12-31"):
        with pytest.raises(ValueError):
            parse_request({"symbols": "SBIN", "from": text})
    assert parse_request({"symbols": "SBIN", "from": "1990-01-01"}).start == date(1990, 1, 1)


def test_at_most_ten_rules_are_run_at_once():
    trees = [{**SWING, "name": f"swing {n}"} for n in range(11)]
    with pytest.raises(ValueError, match="at most 10"):
        parse_request({"symbols": "SBIN", "strategy": trees})
    assert len(parse_request({"symbols": "SBIN", "strategy": trees[:10]}).strategies) == 10


def test_a_moved_start_is_in_the_notes_and_the_text():
    fake = world()
    early = day_of(fake_bars(fake, "TCS", 100))
    report = run_request(fake, parse_request({"symbols": "TCS", "preset": "golden_cross", "from": early.isoformat()}))
    symbol = report.symbols[0]
    assert symbol.window.moved and str(early) in symbol.window.moved and str(symbol.window.start) in symbol.window.moved
    assert symbol.window.moved in symbol.notes and symbol.window.start > early
    text = format_report(report)
    assert symbol.window.moved in text and f"Window {symbol.window.start} to {symbol.window.end}" in text and "Comparison" in text
    assert report_json(report)["symbols"][0]["window"]["moved"] == symbol.window.moved


def test_a_dated_request_runs_inside_its_window_and_no_later_bar_matters():
    fake = world()
    bars = fake.fetch_bars("SBIN")
    start, end = day_of(bars[400]), day_of(bars[600])
    request = parse_request({"symbols": "SBIN", "preset": "golden_cross", "strategy": SWING, "from": start.isoformat(), "to": end.isoformat()})
    report = run_request(fake, request)
    wild = [*bars[:601], *[replace(b, open=b.open * 5, high=b.high * 5, low=b.low * 5, close=b.close * 5) for b in bars[601:]]]
    other = run_request(world({"SBIN": wild}), request)
    assert summaries(report) == summaries(other) and report.symbols[0].window.end == end
    for run in report.symbols[0].runs:
        assert run.result.days[0] == start and run.result.days[-1] == end and run.blinded_identical
        assert all(trade.entry_day > start and trade.exit_day <= end for trade in run.result.trades)
    assert sum(len(run.result.trades) for run in report.symbols[0].runs) >= 3  # the check above is not an empty one
    calls = []
    run_request(world(calls=calls), request)
    assert calls[0][0] == "fetch_since" and calls[0][2] < start  # the fetch reaches back before the start, for the warm-up


def test_the_market_series_reach_back_to_the_fetch_when_the_worlds_do_not():
    calls = []
    fake = world(calls=calls)
    early = fake.fetch_bars("SBIN")[400]
    run_request(fake, parse_request({"symbols": "SBIN", "preset": "golden_cross", "from": day_of(early).isoformat()}))
    assert not any(call[0] == "market_since" for call in calls)  # the world's own series already cover the fetch
    shorter = replace(fake, riskfree={d: v for d, v in fake.riskfree.items() if d >= day_of(early)})
    run_request(shorter, parse_request({"symbols": "SBIN", "preset": "golden_cross", "from": day_of(early).isoformat()}))
    assert [c[0] for c in calls].count("market_since") == 1


def test_a_dated_request_on_a_world_that_cannot_fetch_from_a_date_fails_that_symbol_with_a_reason():
    plain = replace(world(), fetch_since=None)
    report = run_request(plain, parse_request({"symbols": "SBIN", "preset": "golden_cross", "from": "2025-01-01"}))
    assert not report.ok and "cannot fetch history from a given date" in report.symbols[0].error
    assert run_request(plain, parse_request({"symbols": "SBIN", "preset": "golden_cross"})).ok  # no dates: unchanged


# ---- the report ----

def dated_report():
    fake = world()
    bars = fake.fetch_bars("SBIN")
    return run_request(fake, parse_request({"symbols": ["SBIN", "TCS"], "preset": "golden_cross", "strategy": SWING, "from": day_of(bars[400]).isoformat()}))


def strip_curves(value):
    if isinstance(value, dict):
        return {k: strip_curves(v) for k, v in value.items() if k != "curve"}
    if isinstance(value, list):
        return [strip_curves(v) for v in value]
    return value


def test_report_json_without_curves_has_the_same_numbers():
    report = dated_report()
    full, lean = report_json(report), report_json(report, curves=False)
    assert all("curve" in panel for s in full["symbols"] for panel in s["panels"])
    assert not any("curve" in panel for s in lean["symbols"] for panel in s["panels"])
    assert strip_curves(full) == lean
    first = full["symbols"][0]["panels"][0]
    assert first["summary"]["total_return"] == report.symbols[0].runs[0].summary.total_return and first["summary"]["start"] == str(report.symbols[0].runs[0].summary.start)
    assert set(first["summary"]) == set(report.symbols[0].runs[0].summary.__dataclass_fields__)
    assert first["rows"] == [list(r) for r in table_rows(report.symbols[0].runs[0].summary)] and full["version"] == 1 and "not financial advice" in full["disclaimer"]
    assert set(full["symbols"][0]["window"]) == {"requested_from", "requested_to", "from", "to", "bars", "warmup_bars", "moved", "clipped"}


def test_report_json_is_strict_json():
    report = dated_report()
    nan_run = replace(report.symbols[0].runs[0], summary=replace(report.symbols[0].runs[0].summary, cagr=float("nan"), sharpe=float("inf")))
    report = replace(report, symbols=(replace(report.symbols[0], runs=(nan_run, *report.symbols[0].runs[1:])), *report.symbols[1:]))
    text = dumps(report_json(report))
    def refuse(token):
        raise AssertionError(token)
    loaded = json.loads(text, parse_constant=refuse)
    json.dumps(loaded, allow_nan=False)
    assert loaded["symbols"][0]["panels"][0]["summary"]["cagr"] is None and loaded["symbols"][0]["panels"][0]["summary"]["sharpe"] is None


def test_no_combined_curve_is_ever_reported():
    report = dated_report()
    data = report_json(report)
    forbidden = {"portfolio", "combined", "total_equity", "mean", "average_equity", "sum", "total_curve", "basket"}

    def keys(value):
        if isinstance(value, dict):
            for key, item in value.items():
                yield key
                yield from keys(item)
        elif isinstance(value, list):
            for item in value:
                yield from keys(item)

    assert not [key for key in keys(data) if forbidden & set(key.split("_"))]
    assert "curve" not in data and "curve" not in data["request"]
    equities = [run.result.equity for s in report.symbols for run in s.runs]
    lengths = {len(e) for e in equities}
    candidates = [panel["curve"]["strategy"] for s in data["symbols"] for panel in s["panels"]]
    for i, a in enumerate(equities):
        for b in equities[i + 1 :]:
            if len(a) == len(b) and a != b:  # two flat curves of a rule that never traded would add up to a curve of their own
                assert [x + y for x, y in zip(a, b)] not in candidates and [(x + y) / 2 for x, y in zip(a, b)] not in candidates
    assert lengths


def test_error_text_is_redacted():
    class Leaky:
        def resolve(self, query):
            raise AthenaError("the lookup failed for https://user:hunter2pw@host/x?api_key=abcdef1234567890 with api_key=sk-livesecretvalue1234")

    leaky = replace(world(), resolver=Leaky())
    report = run_request(leaky, parse_request({"symbols": "SBIN", "preset": "golden_cross"}))
    error = report.symbols[0].error
    assert error and "hunter2pw" not in error and "livesecretvalue1234" not in error and "abcdef1234567890" not in error and "<redacted>" in error
    assert "hunter2pw" not in dumps(report_json(report)) and "hunter2pw" not in format_report(report)


def test_the_tables_moved_out_of_the_plotly_module_are_the_strings_the_page_gets():
    fake = world({"SBIN": make_bars(wiggly(420), symbol="SBIN")})
    runs = run_request(fake, parse_request({"symbols": "SBIN"})).symbols[0].runs
    panels = build_backtest_view("SBIN", runs, "").panels
    assert [p.rows for p in panels] == [table_rows(r.summary) for r in runs] and [p.facts for p in panels] == [facts(r.summary) for r in runs]


# ---- the pin ----

def load_golden_script():
    spec = importlib.util.spec_from_file_location("backtest_golden", ROOT / "scripts" / "backtest_golden.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_default_window_request_gives_the_numbers_the_task_one_pin_recorded():
    golden = load_golden_script()
    pinned = json.loads(GOLDEN.read_text(encoding="utf-8"))
    fake, _ = golden.fake_world()
    request = parse_request({"symbols": list(golden.SYMBOLS), **GOLDEN_RULES})
    report = run_request(fake, request)
    for symbol in report.symbols:
        recorded = pinned["symbols"][symbol.symbol]
        assert [golden._clean(asdict(run.summary)) for run in symbol.runs] == [r["summary"] for r in recorded["runs"]]
        assert [[golden._clean(asdict(t)) for t in run.result.trades] for run in symbol.runs] == [r["trades"] for r in recorded["runs"]]
        assert [run.blinded_identical for run in symbol.runs] == [r["blinded_identical"] for r in recorded["runs"]]
        one = BacktestReport(replace(request, symbols=(symbol.symbol,)), (symbol,), (), ())
        assert format_report(one) == recorded["text"]  # the exact text python -m athena.backtest prints for one symbol


# ---- review fixes: bounds, types, per-row flags, messages and limits ----

def test_dates_are_bounded_and_odd_values_are_value_errors_not_overflow(monkeypatch):
    assert parse_request({"symbols": "SBIN", "from": "1990-01-01"}).start == date(1990, 1, 1)
    for bad in ("0001-01-01", "1989-12-31", "9999-12-31", "2999-01-01"):
        with pytest.raises(ValueError, match="between 1990-01-01"):
            parse_request({"symbols": "SBIN", "from": bad})
        with pytest.raises(ValueError, match="between 1990-01-01"):
            parse_request({"symbols": "SBIN", "to": bad})
    soon = ist_date(utc_now()) + timedelta(days=300)
    assert parse_request({"symbols": "SBIN", "to": soon.isoformat()}).end == soon  # a year ahead is allowed: it only clips
    for field, value in (("preset", [["golden_cross"]]), ("preset", 5), ("preset", [{}]), ("saved", [1]), ("saved", [["x"]]), ("symbols", [["SBIN"]]), ("symbols", [1]), ("symbols", [{"a": 1}])):
        with pytest.raises(ValueError):
            parse_request({"symbols": "SBIN", **{field: value}}, lambda name: parse_strategy(SWING))


def test_the_raw_symbol_count_is_checked_before_any_symbol_is_cleaned():
    with pytest.raises(ValueError, match="at most 10 symbols, got 11"):
        parse_request({"symbols": ["SBIN"] * 11})  # eleven asked, one distinct: still too many
    cleaned = []
    import athena.agent.tools as agent_tools

    original = agent_tools.clean_symbol
    agent_tools.clean_symbol = lambda text: cleaned.append(text) or original(text)
    try:
        with pytest.raises(ValueError):
            parse_request({"symbols": ["SBIN"] * 50_000})
    finally:
        agent_tools.clean_symbol = original
    assert cleaned == []


def _symbol_report(name, runs, start_shift=0, bars_shift=0):
    shifted = tuple(
        replace(run, summary=replace(run.summary, start=run.summary.start + timedelta(days=start_shift), bars=run.summary.bars + bars_shift)) for run in runs
    )
    return SymbolReport(name, name, None, None, shifted, (), "")


def test_window_differs_is_per_row_and_a_different_bar_count_counts():
    from athena.backtest.request import _comparison

    runs = run_request(world(), parse_request({"symbols": "SBIN", "preset": "golden_cross"})).symbols[0].runs
    same = [_symbol_report("AAA", runs), _symbol_report("BBB", runs), _symbol_report("CCC", runs, start_shift=7)]
    flagged = {(row.symbol, row.window_differs) for row in _comparison(same)}
    assert flagged == {("AAA", False), ("BBB", False), ("CCC", True)}  # only the odd one out is marked
    fewer = [_symbol_report("AAA", runs), _symbol_report("BBB", runs), _symbol_report("CCC", runs, bars_shift=-3)]  # the same first and last day, a different number of bars
    assert {(row.symbol, row.window_differs) for row in _comparison(fewer)} == {("AAA", False), ("BBB", False), ("CCC", True)}
    two = [_symbol_report("AAA", runs), _symbol_report("BBB", runs, bars_shift=-3)]  # no window is the usual one: both are marked
    assert all(row.window_differs for row in _comparison(two))
    assert not any(row.window_differs for row in _comparison([_symbol_report("AAA", runs), _symbol_report("BBB", runs)]))


def test_a_library_value_error_does_not_forward_its_text_but_the_engines_own_does():
    from datetime import datetime

    def parse_badly(symbol):
        return datetime.strptime("PRIVATE-WORD", "%Y")  # a standard-library ValueError that quotes its input

    report = run_request(replace(world(), fetch_bars=parse_badly), parse_request({"symbols": "SBIN", "preset": "golden_cross"}))
    assert report.symbols[0].error == "the run failed (ValueError)" and "PRIVATE-WORD" not in report.symbols[0].error
    thin = run_request(world({"SBIN": make_bars(wiggly(100), symbol="SBIN")}), parse_request({"symbols": "SBIN", "preset": "golden_cross"}))
    assert thin.symbols[0].error and "the run failed" not in thin.symbols[0].error  # the engine's own sentence is written to be shown


def test_the_report_states_its_limits_without_touching_the_default_text():
    dated = run_request(world(), parse_request({"symbols": ["SBIN", "TCS"], "preset": "golden_cross"}))
    text = format_report(dated)
    for phrase in ("including any after the end date", "delisted", "seeded"):
        assert phrase in text, phrase
    data = report_json(dated)
    assert len(data["limitations"]) == 3 and all(isinstance(line, str) for line in data["limitations"])
    one = run_request(world(), parse_request({"symbols": "SBIN", "preset": "golden_cross"}))
    assert "delisted" not in format_report(one)  # one symbol, no dates: exactly the command's text (the Task 1 pin)


def test_the_engines_own_value_errors_are_shown():
    fake = world()
    last = day_of(make_bars(wiggly(700), symbol="SBIN")[-1])
    after = run_request(fake, parse_request({"symbols": "SBIN", "preset": "golden_cross", "from": (last + timedelta(days=30)).isoformat()}))
    assert after.symbols[0].error and "the run failed" not in after.symbols[0].error, after.symbols[0].error
    ticker = run_request(fake, parse_request({"symbols": "NIFTYBEES", "preset": "golden_cross"}))
    assert ticker.ok  # an ETF is allowed
    resolved = fake.resolver.resolve("SBIN")
    assert resolved.asset_class == "equity"
    bond = replace(fake, resolver=type("R", (), {"resolve": lambda self, q: replace(resolved, asset_class="index")})())
    bad = run_request(bond, parse_request({"symbols": "SBIN", "preset": "golden_cross"}))
    assert "backtests cover stocks and ETFs" in bad.symbols[0].error
