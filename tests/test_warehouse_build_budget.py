"""Where do the three hours of the `prices` job go? A simulation, offline: `run_build` runs with the real step spacing constants (the 1 s gap of the statements queue, `open_read`'s five
tries 0.4 s apart) and a clock that only the fakes' costs and `sleep` move, over a universe of 2,500 stocks and 300 statement fetches. The costs of the exchange steps and of one Yahoo
request are assumptions written down below; what the test shows is which step can use up the budget by itself.

The leading inferred cause of a `prices` run passing three hours is the Yahoo queue (`yahoo_throttled`). The `busy_store` scenario is NOT one the supervisor produces: it holds `nse` for the whole
`prices` run and every fundamentals writer takes `nse`, so the fundamentals store cannot be held by a writer then. It stands for a writer started by hand outside the runner, or a killed child
that is not confirmed gone; the fix for it (one open for the whole packet step) is a cheap improvement, not the explanation of the 124."""
import contextlib
import json
from datetime import date, datetime, timedelta, timezone

import duckdb
import pytest

from athena.fundamentals import packet_source
from athena.fundamentals import store as fund_store
from athena.warehouse import build
from athena.warehouse.statements import GAP_SECONDS, refresh_statements
from athena.warehouse.warehouse import Warehouse

IST = timezone(timedelta(hours=5, minutes=30))
NOW = datetime(2026, 12, 21, 20, 30, tzinfo=IST)
FIRST = date(2026, 12, 1)
STOCKS = 2500
STATEMENTS = 300
# What one step costs when nothing is wrong (seconds), assumed from the shape of the work: the exchange files are one request per day or per list, with a polite gap.
FIXED_SECONDS = {"prices": 12 * 60, "actions": 3 * 60, "renames": 30, "members": 30, "events": 30, "indices": 2 * 60, "universe": 30}
YAHOO_SECONDS = 4.0  # one stock's statements: several yfinance requests
YAHOO_THROTTLED_SECONDS = 40.0  # the same when Yahoo throttles and the library backs off
PACKET_SECONDS = 0.03  # building one stock's packets from the warehouse
FREE_STORE_SECONDS = 0.005  # opening the fundamentals store for one symbol when no job holds it


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def simulate(monkeypatch, tmp_path, yahoo_seconds=YAHOO_SECONDS, store_busy=False, budget_minutes=None, prices_minutes=12):
    clock = Clock()
    fixed_seconds = {**FIXED_SECONDS, "prices": prices_minutes * 60}
    warehouse = Warehouse(":memory:")
    warehouse.set_universe([(f"S{i}", "stock", f"Stock {i}", "") for i in range(STOCKS)], NOW)
    path = tmp_path / "fund.duckdb"
    path.write_bytes(b"")  # exists, so the store is opened (and found busy), not reported missing

    def fixed(name, result):
        def work(*args, **kwargs):
            clock.sleep(fixed_seconds[name])
            return result

        return work

    for attribute, name, result in (("ingest_prices", "prices", {"stopped": False, "failed": []}), ("ingest_actions", "actions", {}), ("refresh_renames", "renames", {}),
                                   ("refresh_members", "members", {}), ("refresh_events", "events", {}), ("ingest_indices", "indices", {"stopped": False, "failed": []}),
                                   ("ingest_universe", "universe", {})):
        monkeypatch.setattr(build, attribute, fixed(name, result))
    monkeypatch.setattr(build, "packet_lookup", lambda: None)
    monkeypatch.setattr(build, "latest_snapshots", lambda: {})
    real_statements = build.refresh_statements
    monkeypatch.setattr(build, "refresh_statements", lambda w, f, n, b, **kw: real_statements(w, f, n, b, sleep=clock.sleep, **kw))

    real_open_read, real_connect = fund_store.open_read, duckdb.connect

    def open_read(p, **kwargs):
        return real_open_read(p, sleep=clock.sleep, **kwargs)  # the real tries and pauses

    def connect(database, *args, **kwargs):
        if str(database) == str(path):
            raise duckdb.IOException("the store is held by a running job")
        return real_connect(database, *args, **kwargs)

    class Free(contextlib.AbstractContextManager):
        def __exit__(self, *exc):
            return None

    if store_busy:
        monkeypatch.setattr(packet_source, "open_read", open_read)
        monkeypatch.setattr(duckdb, "connect", connect)
    else:
        def free(p, **kwargs):
            clock.sleep(FREE_STORE_SECONDS)
            return Free()

        monkeypatch.setattr(packet_source, "open_read", free)
        monkeypatch.setattr(packet_source, "payload_from_store", lambda store, symbol: None)
    monkeypatch.setattr(build, "packet_filings", lambda: packet_source.packet_filings(path))

    def packets(warehouse_, now, on_progress=None, filings=None, should_stop=lambda: False, **kwargs):
        for i in range(STOCKS):
            if should_stop():
                return {"failed": [], "stopped": True, "reason": "time budget"}
            clock.sleep(PACKET_SECONDS)
            filings(f"S{i}")
        return {"failed": []}

    monkeypatch.setattr(build, "build_packets", packets)
    deadline = None if budget_minutes is None else clock() + budget_minutes * 60
    outcome = build.run_build(warehouse, NOW, FIRST, lambda url: b"[]", object(), lambda: ({}, {}), lambda symbol: {"annual": {"income": {"Net Income": {"2025-03-31": 1.0}}}} if clock.sleep(yahoo_seconds) is None else None,
                              STATEMENTS, clock=clock, renames_fetch=lambda: None, members_get=lambda url: None, events_get=lambda url: None, deadline=deadline)
    minutes = {s["name"]: s["seconds"] / 60 for s in outcome["steps"]}
    return minutes, clock.now / 60, outcome


SCENARIOS = {"normal": {}, "busy_store": {"store_busy": True}, "yahoo_throttled": {"yahoo_seconds": YAHOO_THROTTLED_SECONDS}}


@pytest.mark.parametrize("scenario", SCENARIOS)
def test_simulated_build_stays_inside_the_budget_in_every_scenario(monkeypatch, tmp_path, scenario):
    minutes, total, outcome = simulate(monkeypatch, tmp_path, budget_minutes=150, **SCENARIOS[scenario])
    assert set(minutes) == {"prices", "actions", "renames", "members", "events", "indices", "universe", "statements", "packets"}
    assert sum(minutes.values()) == pytest.approx(total, abs=0.1)  # every simulated minute belongs to a step
    assert total <= 150 and outcome["ok"] is True
    if scenario == "yahoo_throttled":  # three hours of throttled Yahoo requests, cut at its own cap and picked up by the next run
        statements = next(s for s in outcome["steps"] if s["name"] == "statements")
        assert statements["detail"]["stopped"] is True and statements["detail"]["reason"] == "time budget" and statements["ok"] is True
        assert minutes["statements"] <= build.STATEMENTS_MAX_MINUTES + 1
    else:
        assert minutes["statements"] == pytest.approx(STATEMENTS * (GAP_SECONDS + YAHOO_SECONDS) / 60, abs=0.5)


def test_without_a_budget_throttled_yahoo_alone_is_longer_than_the_three_hours_of_the_job(monkeypatch, tmp_path):
    """The finding of the simulation, before the budget: the 300 fetches at 41 s each are 205 minutes (the statement cap is the only bound, so it is lifted here)."""
    monkeypatch.setattr(build, "STATEMENTS_MAX_MINUTES", 10_000)
    minutes, total, _ = simulate(monkeypatch, tmp_path, yahoo_seconds=YAHOO_THROTTLED_SECONDS)
    assert minutes["statements"] > 180 and total > 180


def test_a_busy_fundamentals_store_costs_one_wait_not_one_per_symbol(monkeypatch, tmp_path):
    minutes, _, outcome = simulate(monkeypatch, tmp_path, store_busy=True)
    packets = next(s for s in outcome["steps"] if s["name"] == "packets")
    wait = 4 * 0.4  # open_read's five tries, four pauses, paid once
    assert packets["seconds"] == pytest.approx(wait + STOCKS * PACKET_SECONDS, abs=1.0) and packets["seconds"] / STOCKS < 0.1
    assert "warehouse holds" in packets["detail"]["note"]  # and the run says that it used the warehouse's own statements


def test_a_slow_price_step_is_never_cut_and_the_later_steps_are_skipped(monkeypatch, tmp_path):
    minutes, total, outcome = simulate(monkeypatch, tmp_path, budget_minutes=150, prices_minutes=149)
    by_name = {s["name"]: s for s in outcome["steps"]}
    assert minutes["prices"] == pytest.approx(149) and by_name["prices"]["ok"] is True
    for name in ("statements", "packets"):
        assert by_name[name]["detail"] == "skipped: time budget" and by_name[name]["ok"] is True
    assert outcome["ok"] is True and total < 155


def test_a_long_price_step_with_slow_yahoo_leaves_the_packets_their_time_and_the_monitor_warns(monkeypatch, tmp_path):
    from athena.warehouse.monitor import WARN, assess_build

    minutes, total, outcome = simulate(monkeypatch, tmp_path, budget_minutes=150, prices_minutes=100, yahoo_seconds=YAHOO_THROTTLED_SECONDS)
    by_name = {s["name"]: s for s in outcome["steps"]}
    assert by_name["statements"]["detail"]["stopped"] is True and minutes["statements"] < build.STATEMENTS_MAX_MINUTES  # it stopped at the deadline less the packets' floor
    assert by_name["packets"]["detail"] != "skipped: time budget" and minutes["packets"] > 0 and not by_name["packets"]["detail"].get("stopped")
    assert total <= 150 and outcome["ok"] is True
    record = {**outcome, "started_at": NOW.isoformat(), "finished_at": NOW.isoformat()}
    level, line = assess_build(record, NOW + timedelta(hours=1))
    assert level == WARN and "statements" in line and "time" in line  # exit code 0, but not "build ok"


def test_the_monitor_names_every_step_skipped_for_time():
    from athena.warehouse.monitor import OK, WARN, assess_build

    steps = [{"name": "prices", "ok": True, "detail": {}}, {"name": "indices", "ok": True, "detail": "skipped: time budget"}, {"name": "packets", "ok": True, "detail": "skipped: time budget"}]
    record = {"ok": True, "steps": steps, "last_loaded_day": "2026-12-18", "started_at": NOW.isoformat(), "finished_at": NOW.isoformat(), "finished": True}
    level, line = assess_build(record, NOW + timedelta(hours=1))
    assert level == WARN and "indices, packets" in line
    assert assess_build({**record, "steps": steps[:1]}, NOW + timedelta(hours=1))[0] == OK
