import io
import json
import time
from dataclasses import dataclass
from datetime import date

from dash_fakes import trend_runs

from athena.backtest.request import BacktestReport, SymbolReport, report_json
from athena.dashboard.worker import MAX_QUERY, handle, serve


@dataclass(frozen=True)
class FakeView:
    status: str
    query: str
    notes: tuple[str, ...] = ()


class FakeService:
    def __init__(self):
        self.calls = []

    def view(self, query, overlay=None, list_relatives=False):
        self.calls.append((query, overlay, list_relatives))
        if query == "BOOM":
            raise RuntimeError("the model is down")
        return FakeView("ok", query, ("a note",))


def test_a_view_request_is_answered_with_the_dashboard_view_as_plain_data():
    service = FakeService()
    reply = handle(service, {"id": 7, "op": "view", "query": " TCS ", "relatives": True})
    assert reply == {"id": 7, "ok": True, "result": {"status": "ok", "query": "TCS", "notes": ("a note",)}}
    assert service.calls == [("TCS", None, True)]


def test_a_failure_is_a_reply_and_the_worker_goes_on():
    out = io.StringIO()
    serve(FakeService(), ['{"id": 1, "op": "view", "query": "BOOM"}', "not json", '[1]', "", '{"id": 2, "op": "view", "query": "INFY"}', '{"id": 3, "op": "nope"}'], out)
    replies = [json.loads(line) for line in out.getvalue().splitlines()]
    assert [r["id"] for r in replies] == [1, None, None, 2, 3]
    assert replies[0] == {"id": 1, "ok": False, "error": "the analysis failed (RuntimeError)"}  # the library message is not forwarded
    assert not replies[1]["ok"] and not replies[2]["ok"]
    assert replies[3]["ok"] and replies[3]["result"]["query"] == "INFY"
    assert "unknown operation" in replies[4]["error"]


def test_an_empty_or_long_query_is_refused_before_the_service_is_asked():
    service = FakeService()
    assert not handle(service, {"id": 1, "op": "view", "query": "  "})["ok"]
    assert not handle(service, {"id": 2, "op": "view", "query": "X" * (MAX_QUERY + 1)})["ok"]
    assert service.calls == []


def a_report(request, assumptions="assumed costs", failed=()):
    """What the service answers for a request: the trend and persona runs of the shared fake for each symbol, or the reason for those in `failed`."""
    reports = tuple(
        SymbolReport(symbol, None, f"{symbol} has too little history", None, (), (), "")
        if symbol in failed
        else SymbolReport(symbol, symbol, None, None, tuple(trend_runs()), ("a note",), assumptions)
        for symbol in request.symbols
    )
    return BacktestReport(request, reports, (), ())


def test_a_backtest_request_with_symbols_and_dates_returns_one_report():
    seen = {}

    class Service(FakeService):
        def backtest(self, request, deadline=None):
            seen["request"] = request
            return a_report(request)

    reply = handle(Service(), {"id": 4, "op": "backtest", "symbols": ["sbin", "TCS"], "from": "2019-01-01", "to": "2023-12-31", "rule": "trend", "preset": "golden_cross"})
    assert reply["ok"] and json.dumps(reply)  # plain data all the way down
    request = seen["request"]
    assert request.symbols == ("SBIN", "TCS") and request.start == date(2019, 1, 1) and request.end == date(2023, 12, 31)
    assert request.rule == "trend" and request.presets == ("golden_cross",)
    result = reply["result"]
    assert result == report_json(a_report(request), curves=True)  # the report's own JSON, curves included, and no plotting figure
    assert [s["identifier"] for s in result["symbols"]] == ["SBIN", "TCS"]
    first = result["symbols"][0]["panels"][0]
    assert first["rule"] == "trend" and first["rows"][0][0] == "Total return" and "figure" not in first
    assert len(first["curve"]["days"]) == len(first["curve"]["strategy"]) == len(first["curve"]["buy_and_hold"])
    assert result["request"]["from"] == "2019-01-01" and result["request"]["to"] == "2023-12-31"


def test_the_old_single_symbol_request_still_works():
    seen = {}

    class Service(FakeService):
        def backtest(self, request, deadline=None):
            seen["request"] = request
            return a_report(request)

    reply = handle(Service(), {"id": 4, "op": "backtest", "symbol": "SBIN"})
    assert reply["ok"] and seen["request"].symbols == ("SBIN",) and seen["request"].start is None and seen["request"].end is None
    assert [s["identifier"] for s in reply["result"]["symbols"]] == ["SBIN"]
    assert not handle(Service(), {"id": 5, "op": "backtest", "symbol": ""})["ok"]
    too_many = [f"S{n}" for n in range(11)]
    assert "at most 10" in handle(Service(), {"id": 6, "op": "backtest", "symbols": too_many})["error"]
    assert "after the end" in handle(Service(), {"id": 7, "op": "backtest", "symbol": "SBIN", "from": "2024-02-01", "to": "2024-01-01"})["error"]


def test_a_strategy_request_runs_that_strategy_alone():
    seen = {}

    class Service(FakeService):
        def backtest(self, request, deadline=None):
            seen["request"] = request
            return a_report(request)

    strategy = {"version": 1, "name": "My cross", "entry": {"op": "crosses_above", "left": {"ind": "sma", "params": {"length": 20}}, "right": {"ind": "sma", "params": {"length": 50}}},
                "exit": {"op": "crosses_below", "left": {"ind": "sma", "params": {"length": 20}}, "right": {"ind": "sma", "params": {"length": 50}}}, "stop_atr": 2}
    reply = handle(Service(), {"id": 6, "op": "backtest", "symbol": "SBIN", "strategy": strategy})
    assert reply["ok"]
    (strategy,) = seen["request"].strategies
    assert strategy.name == "My cross" and seen["request"].symbols == ("SBIN",) and seen["request"].presets == ()
    assert reply["result"]["request"]["strategies"] == ["My cross"]  # the name, never the tree


def test_all_symbols_failing_is_a_failed_reply_with_each_reason():
    class Service(FakeService):
        def backtest(self, request, deadline=None):
            return a_report(request, failed=request.symbols)

    reply = handle(Service(), {"id": 8, "op": "backtest", "symbols": ["AAA", "BBB"]})
    assert reply["ok"] is False
    assert len(reply["error"]) < 120  # a short summary: the reasons are kept apart, one per symbol, so none is lost to a length limit
    assert reply["symbols"] == [{"symbol": "AAA", "error": "AAA has too little history"}, {"symbol": "BBB", "error": "BBB has too little history"}]

    class Partial(FakeService):
        def backtest(self, request, deadline=None):
            return a_report(request, failed=("BBB",))

    reply = handle(Partial(), {"id": 9, "op": "backtest", "symbols": ["AAA", "BBB"]})
    assert reply["ok"]  # one ran: the failure is inside the report (BT9)
    assert [s["ok"] for s in reply["result"]["symbols"]] == [True, False]
    assert reply["result"]["symbols"][1]["error"] == "BBB has too little history"


def test_the_worker_passes_its_deadline_to_the_runner():
    seen = []

    class Service(FakeService):
        def backtest(self, request, deadline=None):
            seen.append(deadline)
            return a_report(request)

    before = time.monotonic()
    assert handle(Service(), {"id": 1, "op": "backtest", "symbol": "SBIN", "deadline_seconds": 270})["ok"]
    after = time.monotonic()
    assert before + 270 <= seen[0] <= after + 270  # a time.monotonic() value, as the runner reads it
    assert handle(Service(), {"id": 2, "op": "backtest", "symbol": "SBIN"})["ok"] and seen[1] is None
    for bad in (0, -5, "soon", True):
        assert not handle(Service(), {"id": 3, "op": "backtest", "symbol": "SBIN", "deadline_seconds": bad})["ok"]
    assert len(seen) == 2  # a bad deadline stops the request before the service is asked


def test_a_strategy_that_is_not_valid_is_refused_with_the_engines_own_words_and_nothing_runs():
    ran = []

    class Service(FakeService):
        def backtest(self, request, deadline=None):
            ran.append(request)

    bad = {"version": 1, "name": "x", "entry": {"op": "gt", "left": {"price": "close"}, "right": {"ind": "nonsense"}}, "exit": {"op": "gt", "left": {"price": "close"}, "right": {"const": 1}}}
    reply = handle(Service(), {"id": 7, "op": "backtest", "symbol": "SBIN", "strategy": bad})
    assert not reply["ok"] and "entry.right.ind" in reply["error"] and ran == []
    assert not handle(Service(), {"id": 8, "op": "backtest", "symbol": "SBIN", "strategy": "close > 1"})["ok"]  # text is not a tree
    assert not handle(Service(), {"id": 9, "op": "backtest", "symbol": "SBIN", "strategy": {"entry": 1}})["ok"]


def test_an_absolute_deadline_counts_from_when_the_terminal_set_it_not_from_when_the_worker_got_the_job():
    seen = []

    class Service(FakeService):
        def backtest(self, request, deadline=None):
            seen.append(deadline)
            return a_report(request)

    before = time.monotonic()
    ahead = lambda seconds: (time.time() + seconds) * 1000  # noqa: E731 - as the terminal writes it: milliseconds since the epoch
    assert handle(Service(), {"id": 1, "op": "backtest", "symbol": "SBIN", "deadline_unix_ms": ahead(100)})["ok"]
    assert before + 99 <= seen[0] <= time.monotonic() + 101
    # a deadline that has passed while the job waited in the queue: nothing is started, every symbol is listed as not run
    handle(Service(), {"id": 2, "op": "backtest", "symbols": ["AAA", "BBB"], "deadline_unix_ms": ahead(-5)})
    assert seen[1] < time.monotonic()  # (the real service starts no symbol at or after it)
    for bad in (0, -1, "soon", True, ahead(10_000)):
        assert not handle(Service(), {"id": 3, "op": "backtest", "symbol": "SBIN", "deadline_unix_ms": bad})["ok"]
    assert len(seen) == 2
    assert not handle(Service(), {"id": 4, "op": "backtest", "symbol": "SBIN", "deadline_seconds": 0.5})["ok"]  # 1 to 3600, as the message says
