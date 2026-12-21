"""The pin of today's default-window numbers. Nothing in this module may be edited to make a change pass: if a test here fails,
the change to the engine, the request or the world is wrong, not the pin (tests/golden/backtest_default.json)."""
import importlib.util
import json
import os
import subprocess
import sys
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
from bar_factory import NOW, make_bars

from athena.backtest.cli import run_rules
from athena.backtest.engine import WARMUP_BARS, Config, run_backtest
from athena.backtest.rules import RULES, Rule
from athena.backtest.window import (
    DEFAULT_YEARS,
    HOLIDAY_WEEKDAYS_ALLOWED,
    MIN_WINDOW_BARS,
    WARMUP_CALENDAR_DAYS,
    fetch_since,
    plan_window,
)
from athena.contracts import Bar
from athena.trading_calendar import ist_date

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "backtest_golden.py"
GOLDEN = ROOT / "tests" / "golden" / "backtest_default.json"


def load_script():
    spec = importlib.util.spec_from_file_location("backtest_golden", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_recorded_default_runs_are_what_the_engine_gives_now():
    done = subprocess.run(
        [sys.executable, str(SCRIPT), "--check"], capture_output=True, text=True, env={**os.environ, "PYTHONIOENCODING": "utf-8"}, timeout=900
    )
    assert done.returncode == 0, done.stdout + done.stderr


def test_the_recorded_text_is_the_report_python_m_athena_backtest_prints(capsys):
    from athena.backtest.cli import main

    golden = load_script()
    recorded = json.loads(GOLDEN.read_text(encoding="utf-8"))
    world, _ = golden.fake_world()
    for symbol, pinned in recorded["symbols"].items():
        assert main([symbol, "--rule", "both", "--preset", "golden_cross"], factory=lambda years: world) == 0
        assert capsys.readouterr().out == pinned["text"] + "\n"


def test_the_pin_holds_no_market_data():
    from athena.loaders.nse_masters import EQUITY_DATASET

    golden = load_script()
    recorded = json.loads(GOLDEN.read_text(encoding="utf-8"))
    assert set(recorded["symbols"]) == set(golden.SYMBOLS) and all(name.startswith("ZZTEST") for name in recorded["symbols"])
    assert {pinned["source"] for pinned in recorded["symbols"].values()} == {"synthetic"}
    world, sources = golden.fake_world()
    assert {bar.source for symbol in golden.SYMBOLS for bar in world.fetch_bars(symbol)} == {"synthetic"} and set(sources.values()) == {"synthetic"}
    assert EQUITY_DATASET  # the made-up master records are the only instruments the world knows
    assert all(world.resolver.resolve(name).identifier == name for name in golden.SYMBOLS)


# ---- the window: where a dated run starts and ends ----

IN_OUT = Rule("inout", "enter when flat, leave when long", lambda p: True, lambda p: True)
SMALL = Config(warmup_bars=20, window_bars=60, stop_atr_multiple=None, cost_bps_per_side=0.0)


def wiggly(count, base=100.0):
    return [base + i * 0.1 + ((i * 7) % 11) * 1.5 for i in range(count)]


def bars_on(days, base=100.0):
    """One bar on each of `days`, the way jugaad-data stamps IST midnight."""
    closes = wiggly(len(days), base)
    return [
        Bar("X", datetime(d.year, d.month, d.day, 18, 30, tzinfo=timezone.utc) - timedelta(days=1), c, c + 1, c - 1, c, 1000.0, NOW, "t")
        for d, c in zip(days, closes)
    ]


def weekdays(first, last, holidays=()):
    out, day = [], first
    while day <= last:
        if day.weekday() < 5 and day not in holidays:
            out.append(day)
        day += timedelta(days=1)
    return out


def day_of(bar):
    return ist_date(bar.timestamp)


def test_without_dates_the_window_is_todays_with_the_warm_up_inside():
    bars = make_bars(wiggly(700))
    window = plan_window(bars, None, None)
    assert window.start_index == WARMUP_BARS == 330 and window.start == day_of(bars[330]) and window.end == day_of(bars[-1])
    assert window.bars == tuple(bars) and window.moved is None and window.clipped is None
    assert window.requested_start is None and window.requested_end is None
    today = run_backtest(bars, RULES["trend"])  # what the engine has always done with these bars
    planned = run_backtest(window.bars, RULES["trend"], start_index=window.start_index)
    assert (today.days, today.equity, today.trades, today.benchmark) == (planned.days, planned.equity, planned.trades, planned.benchmark)


def test_a_start_with_enough_history_keeps_its_date_and_warms_on_earlier_bars():
    bars = make_bars(wiggly(700))
    window = plan_window(bars, day_of(bars[500]), None)
    assert window.start == day_of(bars[500]) and window.start_index == 500 and window.moved is None
    assert run_backtest(window.bars, RULES["trend"], start_index=window.start_index).days[0] == day_of(bars[500])


def test_a_start_before_the_earliest_possible_bar_is_moved_and_the_note_says_from_what_to_what():
    bars = make_bars(wiggly(700))
    requested = day_of(bars[100])
    window = plan_window(bars, requested, None)
    assert window.start_index == 330 and window.start == day_of(bars[330]) and window.requested_start == requested
    for part in (str(requested), str(day_of(bars[330])), "100 trading days", "330"):
        assert part in window.moved
    assert plan_window(bars, day_of(bars[330]), None).moved is None  # exactly enough history is not a move


def test_a_start_on_a_holiday_goes_to_the_next_trading_day_without_a_note():
    holiday = date(2025, 8, 15)  # a Friday the exchange is shut
    days = weekdays(date(2023, 1, 2), date(2026, 3, 31), holidays={holiday})
    bars = bars_on(days)
    window = plan_window(bars, holiday, None)
    assert window.start == date(2025, 8, 18) and window.moved is None and window.start_index == days.index(date(2025, 8, 18))
    saturday = plan_window(bars, date(2025, 8, 23), None)
    assert saturday.start == date(2025, 8, 25) and saturday.moved is None


def test_an_end_after_the_last_bar_is_the_last_bar_and_says_so():
    bars = make_bars(wiggly(700))
    last = day_of(bars[-1])
    window = plan_window(bars, None, last + timedelta(days=30))
    assert window.end == last and window.bars == tuple(bars) and window.requested_end == last + timedelta(days=30)
    assert str(last) in window.clipped and str(last + timedelta(days=30)) in window.clipped
    assert plan_window(bars, None, last).clipped is None
    friday = max(i for i, bar in enumerate(bars[:-5]) if day_of(bar).weekday() == 4)
    sunday = plan_window(bars, None, day_of(bars[friday]) + timedelta(days=2))  # the data goes on after it, so nothing is clipped
    assert sunday.clipped is None and sunday.end == day_of(bars[friday]) and len(sunday.bars) == friday + 1


def test_bars_after_the_end_are_dropped():
    bars = make_bars(wiggly(700))
    end = day_of(bars[600])
    window = plan_window(bars, day_of(bars[400]), end)
    assert window.bars == tuple(bars[:601]) and window.end == end and max(day_of(b) for b in window.bars) == end
    for rule in (RULES["trend"], IN_OUT):
        planned = run_backtest(window.bars, rule, SMALL, window.start_index)
        by_hand = run_backtest(bars[:601], rule, SMALL, 400)
        assert (planned.days, planned.equity, planned.in_market, planned.trades, planned.benchmark) == (
            by_hand.days, by_hand.equity, by_hand.in_market, by_hand.trades, by_hand.benchmark
        )


def test_no_bar_after_the_end_reaches_a_decision_or_the_blinded_run():
    bars = make_bars(wiggly(700))
    end = day_of(bars[600])
    wild = [*bars[:601], *[replace(b, open=b.open * 5, high=b.high * 5, low=b.low * 5, close=b.close * 5) for b in bars[601:]]]
    days = [day_of(b) for b in bars]
    rate, index = {d: 100.0 * 1.0002**i for i, d in enumerate(days)}, {d: 1000.0 + i for i, d in enumerate(days)}
    runs = []
    for source in (bars, wild):
        window = plan_window(source, day_of(bars[400]), end)
        runs.append(run_rules(list(window.bars), ["trend", "persona"], rate, index, SMALL, start_index=window.start_index))
    for a, b in zip(*runs):
        assert (a.result.equity, a.result.in_market, a.result.trades, a.summary) == (b.result.equity, b.result.in_market, b.result.trades, b.summary)
        assert a.blinded_identical == b.blinded_identical and a.result.days[-1] == end and a.result.days[0] == day_of(bars[400])


def test_a_start_after_the_end_or_after_the_last_bar_is_refused():
    bars = make_bars(wiggly(700))
    first, last = day_of(bars[500]), day_of(bars[-1])
    with pytest.raises(ValueError, match=f"start {last} is after the end {first}"):
        plan_window(bars, last, first)
    with pytest.raises(ValueError, match=f"start {last + timedelta(days=5)} is after the last price bar, {last}"):
        plan_window(bars, last + timedelta(days=5), None)
    with pytest.raises(ValueError, match="no price bars up to"):
        plan_window(bars, None, day_of(bars[0]) - timedelta(days=1))


def test_a_window_shorter_than_twenty_trading_days_is_refused():
    assert MIN_WINDOW_BARS == 20
    bars = make_bars(wiggly(120))
    with pytest.raises(ValueError, match=r"window has 6 trading days .*at least 20"):
        plan_window(bars, None, day_of(bars[25]), warmup_bars=20)
    with pytest.raises(ValueError, match=r"window has 10 trading days"):
        plan_window(bars, day_of(bars[110]), None, warmup_bars=20)
    with pytest.raises(ValueError, match="at least 20"):
        plan_window(bars[:340], None, None)  # the default warm-up leaves ten bars
    assert plan_window(bars, day_of(bars[100]), None, warmup_bars=20).start_index == 100  # twenty bars exactly is allowed


def test_fetch_since_without_a_start_is_todays_eight_years():
    today = date(2026, 12, 21)
    assert DEFAULT_YEARS == 8 and fetch_since(None, None, today) == today - timedelta(days=365 * 8)
    assert fetch_since(None, date(2023, 5, 5), today) == date(2023, 5, 5) - timedelta(days=365 * 8)
    assert fetch_since(None, None, today, years=5) == today - timedelta(days=365 * 5)


def test_fetch_since_reaches_back_far_enough_for_the_warm_up():
    start = date(2023, 6, 1)
    since = fetch_since(start, date(2024, 1, 1), date(2026, 12, 21))
    assert since == start - timedelta(days=WARMUP_CALENDAR_DAYS) and WARMUP_CALENDAR_DAYS >= WARMUP_BARS * 7 // 5
    span = weekdays(since, start - timedelta(days=1))
    # the heaviest case the margin allows for: every holiday of a heavy stretch falls inside the warm-up, bunched together
    for holidays in (set(span[:HOLIDAY_WEEKDAYS_ALLOWED]), set(span[-HOLIDAY_WEEKDAYS_ALLOWED:]), set(span[::13][:HOLIDAY_WEEKDAYS_ALLOWED])):
        before = [d for d in span if d not in holidays]
        assert len(before) >= WARMUP_BARS
        bars = bars_on([*before, *weekdays(start, date(2023, 9, 29), holidays=holidays)])
        assert plan_window(bars, start, None).moved is None  # the start keeps its date: the history was enough
