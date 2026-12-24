import pytest
from bar_factory import NOW, make_bars
from dash_fakes import FUNDAMENTALS, INDEX, RATE, TREND_BARS, ambiguous_result, resolution

from athena.contracts import AthenaError, EmptyRefreshError
from athena.dashboard.risk import RiskWorld
from athena.dashboard.service import DashboardService
from athena.strategies.compile import strategy_rule
from athena.strategies.presets import PRESETS
from athena.orchestrator.builders import RequestCache
from athena.orchestrator.orchestrator import OK, OrchestrationResult

BARS = make_bars([100.0 + i * 0.5 for i in range(320)], symbol="SBIN")
VERDICT = {"verdict": "Hold", "conviction": 20, "key_risks": [], "resolution_path": "blend"}


class CountingFetch:
    def __init__(self):
        self.symbols = []

    def __call__(self, symbol):
        self.symbols.append(symbol)
        return BARS


class FakeOrchestrator:
    """Like the real one, it pulls the bars through the shared cache while it works."""

    def __init__(self, cache, result=None):
        self.cache, self.result, self.queries, self.overlays, self.relatives = cache, result, [], [], []

    def analyze(self, query, overlay=None, list_relatives=False):
        self.queries.append(query)
        self.relatives.append(list_relatives)
        self.overlays.append(overlay)
        result = self.result or OrchestrationResult(OK, query, resolution(), None, {}, {}, None, 0.0, VERDICT, ())
        if result.resolution:
            self.cache(result.resolution.identifier)
        return result


def make_service(result=None, price_notes=None, event_notes=None):
    fetch = CountingFetch()
    cache = RequestCache(fetch)
    orchestrator = FakeOrchestrator(cache, result)
    service = DashboardService(orchestrator, cache, RiskWorld({}, {}, {}), clock=lambda: NOW, price_notes=price_notes, event_notes=event_notes)
    return service, fetch, orchestrator


def test_a_view_shares_one_download_between_the_specialists_and_the_charts():
    service, fetch, orchestrator = make_service()
    view = service.view("sbin")
    assert orchestrator.queries == ["sbin"] and fetch.symbols == ["SBIN"]
    assert view.identifier == "SBIN" and view.candles
    assert [panel.title.split()[0] for panel in view.panels] == ["Technical", "Risk"]


def test_the_technical_panel_is_computed_and_the_risk_panel_reports_what_it_could_not():
    view = make_service()[0].view("sbin")
    technical, risk = view.panels
    assert technical.coverage == "full" and any(row.name == "rsi_14" for row in technical.rows)
    assert risk.coverage == "partial" and {"volatility_annualized", "max_drawdown"} <= {r.name for r in risk.rows}
    assert "beta" in risk.missing  # the (empty) market series were not available


def test_every_request_starts_with_a_fresh_download():
    service, fetch, _ = make_service()
    service.view("sbin")
    service.view("sbin")
    assert fetch.symbols == ["SBIN", "SBIN"]


def test_an_ambiguous_query_downloads_nothing_and_returns_candidates():
    service, fetch, _ = make_service(ambiguous_result())
    view = service.view("sbi")
    assert fetch.symbols == [] and view.candidates and view.candles == ()


# ---- fundamentals source
class FakeFundamentals:
    def __init__(self, packet=None, error=None):
        self.packet, self.error, self.calls, self.clears = packet, error, [], 0

    def __call__(self, resolution):
        self.calls.append(resolution.identifier)
        if self.error:
            raise self.error
        return self.packet

    def clear(self):
        self.clears += 1


def service_with(fundamentals, asset_class="equity"):
    fetch = CountingFetch()
    cache = RequestCache(fetch)
    result = OrchestrationResult(OK, "sbin", resolution(asset_class), None, {}, {}, None, 0.0, VERDICT, ())
    orchestrator = FakeOrchestrator(cache, result)
    return DashboardService(orchestrator, cache, RiskWorld({}, {}, {}), clock=lambda: NOW, fundamentals=fundamentals)


def test_a_stock_view_gets_the_fundamentals_panels_built_from_the_same_bars():
    source = FakeFundamentals(FUNDAMENTALS)
    view = service_with(source).view("sbin")
    assert source.calls == ["SBIN"]
    assert [p.title for p in view.panels][2:] == ["Valuation", "Business quality", "Earnings"]


def test_each_request_starts_by_clearing_the_fundamentals_cache():
    source = FakeFundamentals(FUNDAMENTALS)
    service = service_with(source)
    service.view("sbin")
    service.view("sbin")
    assert source.clears == 2


def test_an_etf_never_asks_for_fundamentals():
    source = FakeFundamentals(FUNDAMENTALS)
    view = service_with(source, "etf").view("niftybees")
    assert source.calls == [] and len(view.panels) == 2


def test_a_fundamentals_failure_becomes_a_note_and_the_rest_of_the_page_survives():
    view = service_with(FakeFundamentals(error=EmptyRefreshError("no statements for 'SBIN'"))).view("sbin")
    assert len(view.panels) == 2 and view.candles
    assert "fundamentals unavailable: no statements for 'SBIN'" in view.notes


def test_without_a_fundamentals_source_nothing_changes():
    assert len(service_with(None).view("sbin").panels) == 2


def backtest_service(histories=None):
    from athena.backtest.cli import BacktestWorld
    from athena.contracts import Record
    from athena.loaders.nse_masters import EQUITY_DATASET, ETF_DATASET
    from athena.resolver import InstrumentIndex, InstrumentResolver
    from athena.store import DataStore

    store = DataStore()
    store.put(Record(EQUITY_DATASET, "SBIN", NOW, "x", {"name": "State Bank of India", "isin": "INE000000000"}))
    store.put(Record(ETF_DATASET, "NIFTYBEES", NOW, "x", {"name": "NIPINDETFNIFTYBEES", "isin": "INF000000000"}))
    asked = []

    def fetch_bars(symbol):
        asked.append(symbol)
        return TREND_BARS

    cache = RequestCache(CountingFetch())
    world = BacktestWorld(InstrumentResolver(InstrumentIndex.from_store(store, now=NOW)), fetch_bars, INDEX_RATE_PAIR[0], INDEX_RATE_PAIR[1])
    return DashboardService(FakeOrchestrator(cache), cache, RiskWorld(INDEX, RATE, {}), clock=lambda: NOW, backtest_world=world), asked


INDEX_RATE_PAIR = (RATE, INDEX)  # the world's (rate, index) series


def test_a_backtest_needs_a_world():
    from athena.backtest.request import BacktestRequest

    service = make_service()[0]
    with pytest.raises(AthenaError, match="backtests are not available"):
        service.backtest(BacktestRequest(("SBIN",)))


def test_a_backtest_request_runs_through_run_request():
    from athena.backtest.request import BacktestReport, BacktestRequest, run_request

    service, asked = backtest_service()
    request = BacktestRequest(("SBIN",))
    report = service.backtest(request)
    assert isinstance(report, BacktestReport) and asked == ["SBIN"] and report.ok
    assert [run.summary.rule for run in report.symbols[0].runs] == ["trend", "persona"]  # nothing chosen: both built-in rules, as before
    assert "15 bps per side" in report.symbols[0].assumptions and all(run.blinded_identical for run in report.symbols[0].runs)
    assert [run.summary for run in report.symbols[0].runs] == [run.summary for run in run_request(service._backtest_world, request).symbols[0].runs]
    late = service.backtest(BacktestRequest(("SBIN", "NIFTYBEES")), deadline=0.0)  # a deadline already past starts nothing
    assert late.not_run == ("SBIN", "NIFTYBEES") and late.symbols == ()


def test_a_strategy_request_runs_that_strategy_alone():
    from athena.backtest.request import parse_request

    service, _ = backtest_service()
    report = service.backtest(parse_request({"symbols": "SBIN", "preset": "rsi_reversion"}))
    (symbol,) = report.symbols
    assert [run.summary.rule for run in symbol.runs] == ["RSI mean reversion"]
    assert symbol.runs[0].description.startswith("Buy when the RSI (length 14) is below 30.")
    assert "a stop that depends on the rule" not in symbol.assumptions
    mixed = service.backtest_view("SBIN", [strategy_rule(PRESETS["rsi_reversion"]), "trend"])  # the Streamlit page's form
    assert [panel.rule for panel in mixed.panels] == ["RSI mean reversion", "trend"]
    assert [panel.rule for panel in service.backtest_view("SBIN").panels] == ["trend", "persona"]


def test_a_view_passes_the_risk_overlay_to_the_orchestrator_only_when_there_is_one():
    from athena.risk_overlay.model import PRESETS, Overlay

    service, _, orchestrator = make_service()
    service.view("sbin")
    overlay = Overlay(PRESETS["moderate"], (), 5000.0)
    service.view("sbin", overlay)
    assert orchestrator.overlays == [None, overlay]


def test_the_price_notes_for_the_symbol_are_added_after_the_other_view_notes():
    view = make_service(price_notes=lambda symbol: (f"Prices adjusted for {symbol}.",))[0].view("sbin")
    assert view.notes[-1] == "Prices adjusted for SBIN."


def test_without_a_price_notes_source_no_price_note_appears():
    assert all("Prices adjusted" not in note for note in make_service()[0].view("sbin").notes)


def test_reload_models_swaps_in_a_new_orchestrator_and_verdicts():
    service, _, first = make_service()
    second = FakeOrchestrator(service._bars)
    service._models = lambda: (second, "new verdicts")

    service.reload_models()
    service.view("sbin")

    assert second.queries == ["sbin"] and first.queries == [] and service.verdicts == "new verdicts"


def test_reload_models_without_a_source_of_models_changes_nothing():
    service, _, orchestrator = make_service()
    service.reload_models()
    service.view("sbin")
    assert orchestrator.queries == ["sbin"]


def test_the_live_service_builds_a_new_router_when_its_models_are_reloaded(monkeypatch):
    from types import SimpleNamespace

    from athena.backtest import world as world_module
    from athena.dashboard import service as service_module

    routers, built = [], []
    history = SimpleNamespace(events_found=None, price_flags=None, notes=lambda symbol: ())
    sources = SimpleNamespace(store=None, resolver="resolver", chain="chain", events=None, actions=None, bars="bars",
                              fundamentals=None, news=None, history=history, served=None, warnings=(), llm_router="router 0")

    def build_router(**kwargs):
        assert set(kwargs) == {"env_file", "meter", "cache"}
        routers.append(f"router {len(routers) + 1}")
        return routers[-1]

    monkeypatch.setattr(service_module, "live_sources", lambda env_file, warehouse=None: sources)
    monkeypatch.setattr(service_module, "build_router", build_router)
    monkeypatch.setattr(service_module, "build_orchestrator", lambda resolver, router, chain, **kw: built.append(router) or f"orchestrator of {router}")
    monkeypatch.setattr(service_module, "live_runner", lambda path, router=None: f"verdicts of {router}")
    monkeypatch.setattr(service_module, "risk_world_from_store", lambda store: None)
    monkeypatch.setattr(service_module, "LiveQuotes", lambda feed=None: None)
    monkeypatch.setattr(service_module, "AngelFeed", SimpleNamespace(from_settings=lambda: None))
    monkeypatch.setattr(world_module, "build_world", lambda *a, **k: None)

    service = service_module.live_service("no-settings-file")
    assert (service._orchestrator, service.verdicts) == ("orchestrator of router 0", "verdicts of router 0") and routers == []

    service.reload_models()

    assert (service._orchestrator, service.verdicts) == ("orchestrator of router 1", "verdicts of router 1")
    assert built == ["router 0", "router 1"]


def test_event_notes_get_the_symbol_and_company_name_and_come_after_the_price_notes():
    seen = []

    def events(symbol, company):
        seen.append((symbol, company))
        return ("Kotak split on 2026-01-14: confirmed by 1 headline(s).",)

    view = make_service(price_notes=lambda symbol: ("Prices adjusted.",), event_notes=events)[0].view("sbin")
    assert seen == [("SBIN", "State Bank of India")] and view.notes[-2:] == ("Prices adjusted.", "Kotak split on 2026-01-14: confirmed by 1 headline(s).")
