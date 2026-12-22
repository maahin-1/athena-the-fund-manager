from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from bar_factory import NOW, make_bars

from athena.backtest import world as world_module
from athena.backtest.cli import BacktestWorld
from athena.backtest import request as request_module
from athena.backtest.request import parse_request, run_request
from athena.contracts import AthenaError
from athena.backtest.world import CACHE_ENTRIES, build_world
from athena.dashboard.risk import RiskWorld
from athena.price_integrity.events import PriceEvent
from athena.store import DataStore
from athena.trading_calendar import ist_date
from athena.warehouse.warehouse import DEFAULT_PATH as DEFAULT_WAREHOUSE
from test_backtest_request import resolver as request_resolver

BARS = make_bars([100.0 + i * 0.3 + ((i * 7) % 11) for i in range(500)], symbol="SBIN")
NOON_IST = datetime(2026, 10, 5, 6, 30, tzinfo=timezone.utc)  # 12:00 in India on 5 October
AFTER_MIDNIGHT_IST = datetime(2026, 10, 5, 18, 31, tzinfo=timezone.utc)  # 00:01 on the 6th in India


class Clock:
    def __init__(self, moment=NOON_IST):
        self.moment = moment

    def __call__(self):
        return self.moment


class FakeChain:
    """Like an OHLCV fallback chain: `run(symbol, since=...)` answers with an object whose `.value` is the bars."""

    def __init__(self, bars=BARS):
        self.calls, self.bars = [], bars

    def run(self, symbol, since):
        self.calls.append((symbol, since))
        return SimpleNamespace(value=[replace(bar, symbol=symbol) for bar in self.bars if ist_date(bar.timestamp) >= since])


class Loads:
    """Stands for `refresh_risk_data_from` and `risk_world_from_store`: records each refresh and what it asked for."""

    def __init__(self):
        self.refreshes = []
        self.version = 0

    def refresh(self, store, since, warehouse, clock=None, **rest):
        self.refreshes.append((since, warehouse))
        self.version += 1
        return [f"note {self.version}"]

    def risk_world(self, store):
        return RiskWorld({date(2026, 1, 1): float(self.version)}, {date(2026, 1, 1): float(self.version) + 0.5}, {})


@pytest.fixture(autouse=True)  # every test builds a world, and building one loads the market series: never from the network
def loads(monkeypatch):
    loads = Loads()
    monkeypatch.setattr(world_module, "refresh_risk_data_from", loads.refresh)
    monkeypatch.setattr(world_module, "risk_world_from_store", loads.risk_world)
    return loads


def make_world(chain=None, clock=None, events=lambda symbol: [], warehouse=Path("market.duckdb"), **extra):
    return build_world(DataStore(), "RESOLVER", chain or FakeChain(), events, None, warehouse, clock=clock or Clock(), **extra)


# ---- one function builds the world for both paths ----

def test_the_command_and_the_dashboard_build_their_world_with_the_same_function(monkeypatch):
    from athena.backtest import cli
    from athena.dashboard import service

    class Chain:
        pass

    built = []

    def fake_build_world(*args, **kwargs):
        built.append((args, kwargs))
        return BacktestWorld("RESOLVER", lambda s: [], {}, {})

    monkeypatch.setattr(world_module, "build_world", fake_build_world)
    nothing = SimpleNamespace(refresh=lambda *args, **kwargs: None)
    monkeypatch.setattr(cli, "NseMasterLoader", lambda store: nothing)
    monkeypatch.setattr(cli, "NseHolidayLoader", lambda store: nothing)
    monkeypatch.setattr(cli, "InstrumentIndex", SimpleNamespace(from_store=lambda *args, **kwargs: "INDEX"))
    monkeypatch.setattr(cli, "InstrumentResolver", lambda *args, **kwargs: "RESOLVER")
    monkeypatch.setattr(cli, "SymbolChanges", lambda: None)
    monkeypatch.setattr(cli, "JugaadPriceAdapter", lambda: None)
    monkeypatch.setattr(cli, "YahooPriceAdapter", lambda: None)
    monkeypatch.setattr(cli, "ohlcv_chain", lambda adapters, calendar: Chain())
    monkeypatch.setattr(cli, "live_price_checks", lambda: ("EVENTS", "ACTIONS"))
    cli.live_world(years=5)

    sources = SimpleNamespace(
        store=DataStore(), resolver="RESOLVER", chain=Chain(), events="EVENTS", actions="ACTIONS", llm_router=None, bars=None, fundamentals=None,
        history=SimpleNamespace(notes=lambda s: (), events_found=None, price_flags=None), served=None, warnings=(), news=None,
    )
    monkeypatch.setattr(service, "live_sources", lambda env_file, warehouse=None: sources)
    monkeypatch.setattr(service, "build_orchestrator", lambda *args, **kwargs: None)
    monkeypatch.setattr(service, "live_runner", lambda *args, **kwargs: None)
    monkeypatch.setattr(service, "AngelFeed", SimpleNamespace(from_settings=lambda: None))
    monkeypatch.setattr(service, "LiveQuotes", lambda feed: None)
    monkeypatch.setattr(service, "risk_world_from_store", lambda store: RiskWorld({}, {}, {}))
    live = service.live_service()

    assert len(built) == 2
    (command_args, command_kwargs), (dash_args, dash_kwargs) = built
    assert type(command_args[2]) is type(dash_args[2]) is Chain  # the same kind of price chain
    assert command_args[5] == dash_args[5] == DEFAULT_WAREHOUSE  # and the warehouse the market series are read from first
    assert command_args[3:5] == dash_args[3:5] == ("EVENTS", "ACTIONS") and command_args[1] == dash_args[1] == "RESOLVER"
    assert command_kwargs == {"years": 5} and "years" not in dash_kwargs  # the command's --years; the dashboard keeps the default eight
    assert live._backtest_world is not None and live._backtest_world.resolver == "RESOLVER"


def test_market_series_are_read_warehouse_first_on_every_path(loads):
    warehouse = Path("market.duckdb")
    world = make_world(warehouse=warehouse, clock=Clock(NOON_IST), years=8)
    ((since, used),) = loads.refreshes
    assert used == warehouse and since == ist_date(NOON_IST) - timedelta(days=365 * 8)  # asked of the warehouse first; the index site is the fallback inside
    assert world.riskfree == {date(2026, 1, 1): 1.5} and world.index == {date(2026, 1, 1): 1.0}  # rate and NIFTY 50, not swapped
    sink = []
    make_world(notes_sink=sink)
    assert sink == ["note 2"]  # the dashboard shows what loading said


def test_an_earlier_start_extends_the_market_series_once(loads):
    world = make_world(years=8)
    first = world.market_since(date(2018, 1, 1))  # before the eight years loaded
    assert len(loads.refreshes) == 2 and loads.refreshes[1][0] == date(2018, 1, 1)
    again = world.market_since(date(2018, 1, 1))
    later = world.market_since(date(2023, 1, 1))
    assert len(loads.refreshes) == 2 and again == later == first  # asked for again or later: no second download
    assert first[0] == {date(2026, 1, 1): 2.5}  # the extended series replaced the first
    world.market_since(date(2015, 6, 1))
    assert len(loads.refreshes) == 3 and loads.refreshes[2][0] == date(2015, 6, 1)  # only a still earlier start reaches back again


# ---- bars ----

def test_bars_are_cached_by_symbol_start_and_india_day():
    chain, clock = FakeChain(), Clock()
    world = make_world(chain, clock)
    since = date(2025, 1, 1)
    first = world.fetch_since("SBIN", since)
    assert world.fetch_since("SBIN", since) == first and len(chain.calls) == 1
    first.clear()  # a caller changing its copy does not change the cache
    assert len(world.fetch_since("SBIN", since)) > 0
    world.fetch_since("SBIN", date(2025, 2, 1))
    world.fetch_since("TCS", since)
    assert len(chain.calls) == 3
    world.fetch_bars("SBIN")
    world.fetch_bars("SBIN")
    assert chain.calls[-1] == ("SBIN", ist_date(NOON_IST) - timedelta(days=365 * 8)) and len(chain.calls) == 4  # the undated request's own entry
    clock.moment = AFTER_MIDNIGHT_IST  # the next day in India
    world.fetch_since("SBIN", since)
    assert len(chain.calls) == 5


def test_the_cache_keeps_at_most_sixteen_fetches_and_drops_the_least_recently_used():
    chain = FakeChain()
    world = make_world(chain)
    starts = [date(2025, 1, 1) + timedelta(days=n) for n in range(CACHE_ENTRIES + 1)]
    for start in starts:
        world.fetch_since("SBIN", start)
    assert len(chain.calls) == 17
    world.fetch_since("SBIN", starts[-1])  # the newest is still there
    assert len(chain.calls) == 17
    world.fetch_since("SBIN", starts[0])  # the oldest was dropped
    assert len(chain.calls) == 18


def test_what_was_adjusted_is_noted_for_the_symbol_of_the_latest_fetch():
    split_day = ist_date(BARS[300].timestamp)
    unadjusted = [replace(b, open=b.open * 2, high=b.high * 2, low=b.low * 2, close=b.close * 2) if i < 300 else b for i, b in enumerate(BARS)]
    world = make_world(FakeChain(unadjusted), events=lambda symbol: [PriceEvent(split_day, 2.0)] if symbol == "SBIN" else [])
    assert world.notes("SBIN") == ()
    world.fetch_since("SBIN", ist_date(BARS[0].timestamp))
    assert any("recorded split" in note for note in world.notes("SBIN")) and world.notes("TCS") == ()
    world.fetch_since("SBIN", ist_date(BARS[0].timestamp))  # a cached answer still brings its notes
    assert any("recorded split" in note for note in world.notes("SBIN"))


def test_the_world_knows_the_india_date_from_its_clock():
    clock = Clock()
    world = make_world(clock=clock)
    assert world.today() == date(2026, 10, 5)
    clock.moment = AFTER_MIDNIGHT_IST
    assert world.today() == date(2026, 10, 6)


def test_a_dated_request_on_a_world_without_fetch_since_fails_that_symbol_with_a_reason():
    from athena.contracts import Record
    from athena.loaders.nse_masters import EQUITY_DATASET, ETF_DATASET
    from athena.resolver import InstrumentIndex, InstrumentResolver

    store = DataStore()
    store.put(Record(EQUITY_DATASET, "SBIN", NOW, "x", {"name": "State Bank of India", "isin": "INE000000000"}))
    store.put(Record(ETF_DATASET, "NIFTYBEES", NOW, "x", {"name": "NIPINDETFNIFTYBEES", "isin": "INF000000000"}))
    days = [ist_date(bar.timestamp) for bar in BARS]
    resolver = InstrumentResolver(InstrumentIndex.from_store(store, now=NOW))
    old_fake = BacktestWorld(resolver, lambda symbol: list(BARS), {d: 100.0 for d in days}, {d: 1000.0 + i for i, d in enumerate(days)})
    assert old_fake.fetch_since is None and old_fake.market_since is None  # fakes that leave them out still build
    assert run_request(old_fake, parse_request({"symbols": "SBIN", "preset": "golden_cross"})).ok
    dated = run_request(old_fake, parse_request({"symbols": "SBIN", "preset": "golden_cross", "from": "2025-06-01"}))
    assert not dated.ok and "cannot fetch history from a given date" in dated.symbols[0].error


# ---- the market series live as long as the India day, as the bars do (review M1, M2) ----

def test_the_market_series_are_reloaded_on_a_new_india_day_and_not_before(loads):
    clock = Clock()
    world = make_world(clock=clock, years=8)
    assert len(loads.refreshes) == 1
    first = world.market()
    assert first == (world.riskfree, world.index) and len(loads.refreshes) == 1  # the same day: what was loaded at the start
    clock.moment = NOON_IST + timedelta(hours=5)  # 17:00 in India, still the 5th
    assert world.market() == first and len(loads.refreshes) == 1
    clock.moment = AFTER_MIDNIGHT_IST  # the 6th in India
    rate, index = world.market()
    assert len(loads.refreshes) == 2 and loads.refreshes[1][0] == date(2026, 10, 6) - timedelta(days=365 * 8)  # asked again, warehouse first, from the new day's start
    assert rate == {date(2026, 1, 1): 2.5} and index == {date(2026, 1, 1): 2.0}  # the new series, not Monday's
    assert world.market() == (rate, index) and len(loads.refreshes) == 2  # once per day


def test_an_undated_request_after_midnight_runs_on_the_new_days_series(loads, monkeypatch):
    clock = Clock()
    world = replace(make_world(FakeChain(), clock, years=8), resolver=request_resolver())
    seen = []
    real = request_module.run_rules
    monkeypatch.setattr(request_module, "run_rules", lambda bars, rules, rate, index, **kw: seen.append((rate, index)) or real(bars, rules, rate, index, **kw))
    request = parse_request({"symbols": "SBIN", "rule": "trend"})
    run_request(world, request)
    clock.moment = AFTER_MIDNIGHT_IST
    run_request(world, request)
    assert seen[0] == ({date(2026, 1, 1): 1.5}, {date(2026, 1, 1): 1.0})
    assert seen[1] == ({date(2026, 1, 1): 2.5}, {date(2026, 1, 1): 2.0})  # the second day's run did not use the first day's series


def test_a_failed_market_extension_is_not_retried_for_each_symbol_or_each_call_that_day(loads, monkeypatch):
    clock = Clock()
    world = make_world(clock=clock, years=8)
    attempts = []

    def down(store, since, warehouse, clock=None, **rest):
        attempts.append(since)
        raise AthenaError("the index site said no: https://example.test/x?apikey=SECRET")

    monkeypatch.setattr(world_module, "refresh_risk_data_from", down)
    for _ in range(3):
        with pytest.raises(AthenaError) as raised:
            world.market_since(date(2018, 1, 1))
        assert "SECRET" not in str(raised.value) and "example.test" not in str(raised.value) and "minutes" in str(raised.value)
    assert attempts == [date(2018, 1, 1)]  # one try, then it fails fast
    with pytest.raises(AthenaError):
        world.market_since(date(2010, 1, 1))  # a still earlier start is a different question
    assert attempts == [date(2018, 1, 1), date(2010, 1, 1)]
    assert world.market_since(date(2026, 1, 1)) == (world.riskfree, world.index)  # what is loaded is still served
    with pytest.raises(AthenaError):
        world.market_since(date(2012, 1, 1))  # no earlier than what failed already: not tried again
    assert len(attempts) == 2
    clock.moment = AFTER_MIDNIGHT_IST  # a new day tries again
    for _ in range(2):
        with pytest.raises(AthenaError):
            world.market()
    assert len(attempts) == 3


def test_three_symbols_with_the_extension_down_make_one_attempt(loads, monkeypatch):
    world = replace(make_world(FakeChain(), years=8), resolver=request_resolver())
    attempts = []

    def down(store, since, warehouse, clock=None, **rest):
        attempts.append(since)
        raise AthenaError("down")

    monkeypatch.setattr(world_module, "refresh_risk_data_from", down)
    report = run_request(world, parse_request({"symbols": ["SBIN", "TCS", "SBILIFE"], "preset": "golden_cross", "from": "2015-01-01"}))
    assert not report.ok and len(report.symbols) == 3 and all("market" in (s.error or "") for s in report.symbols)
    assert len(attempts) == 1


def test_a_dated_request_after_midnight_reloads_once_and_reaches_back_in_the_same_load(loads, monkeypatch):
    clock = Clock()
    world = replace(make_world(FakeChain(), clock, years=8), resolver=request_resolver())
    seen = []
    real = request_module.run_rules
    monkeypatch.setattr(request_module, "run_rules", lambda bars, rules, rate, index, **kw: seen.append((rate, index)) or real(bars, rules, rate, index, **kw))
    request = parse_request({"symbols": "SBIN", "rule": "trend", "from": "2025-06-02"})
    assert run_request(world, request).ok and len(loads.refreshes) == 1  # (the series loaded at the start reach back far enough)
    clock.moment = AFTER_MIDNIGHT_IST
    assert run_request(world, request).ok
    assert len(loads.refreshes) == 2 and loads.refreshes[1][0] == date(2026, 10, 6) - timedelta(days=365 * 8)
    assert seen[0] != seen[1]  # the second day's run used the reloaded series


def test_a_failed_reload_is_tried_again_after_a_cooldown_not_the_next_day(loads, monkeypatch):
    clock = Clock()
    world = make_world(clock=clock, years=8)
    attempts = []

    def down(store, since, warehouse, clock=None, **rest):
        attempts.append(since)
        raise AthenaError("down")

    monkeypatch.setattr(world_module, "refresh_risk_data_from", down)
    clock.moment = AFTER_MIDNIGHT_IST  # the first request of a new day finds the index site down
    with pytest.raises(AthenaError):
        world.market()
    assert len(attempts) == 1
    clock.moment = AFTER_MIDNIGHT_IST + timedelta(minutes=5)
    with pytest.raises(AthenaError):
        world.market()
    assert len(attempts) == 1  # inside the cooldown: no second download, a fast refusal
    clock.moment = AFTER_MIDNIGHT_IST + timedelta(minutes=16)
    with pytest.raises(AthenaError):
        world.market()
    assert len(attempts) == 2  # after it: exactly one more try
    monkeypatch.setattr(world_module, "refresh_risk_data_from", loads.refresh)  # the site is back
    clock.moment = AFTER_MIDNIGHT_IST + timedelta(minutes=40)
    rate, _ = world.market()
    assert rate and len(loads.refreshes) == 2  # build, then the successful reload
    assert world.market() == (rate, _) and len(loads.refreshes) == 2


def test_a_reload_does_not_fetch_the_total_return_index_backtests_never_use(monkeypatch):
    seen = []

    def refresh(store, since, warehouse, clock=None, tri_fetch=None, **rest):
        seen.append(tri_fetch)
        return []

    monkeypatch.setattr(world_module, "refresh_risk_data_from", refresh)
    monkeypatch.setattr(world_module, "risk_world_from_store", Loads().risk_world)
    clock = Clock()
    world = make_world(clock=clock, years=8)
    clock.moment = AFTER_MIDNIGHT_IST
    world.market()
    world.market_since(date(2012, 1, 1))
    assert seen[0] is None  # the first load is the dashboard's own, as it was
    assert all(fetch is not None and fetch("TRI", date(2020, 1, 1), date(2020, 2, 1)) == [] for fetch in seen[1:]) and len(seen) == 3


def test_the_downloads_run_with_no_lock_held(loads, monkeypatch):
    import threading

    world = make_world(years=8)
    started, release = threading.Event(), threading.Event()

    def slow(store, since, warehouse, clock=None, **rest):
        started.set()
        release.wait(5)
        return []

    monkeypatch.setattr(world_module, "refresh_risk_data_from", slow)
    loader = threading.Thread(target=lambda: world.market_since(date(2012, 1, 1)))
    loader.start()
    assert started.wait(5)
    answered = []
    reader = threading.Thread(target=lambda: answered.append(world.market()))  # another request, meanwhile
    reader.start()
    reader.join(2)
    release.set()
    loader.join(5)
    assert answered and not reader.is_alive()  # it was not made to wait for the download
