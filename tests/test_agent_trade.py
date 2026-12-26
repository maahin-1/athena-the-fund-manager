"""The brokers status and paper trade tools.

The desk, the limits and the broker are fakes: nothing here builds a real desk, logs in to a
broker, reads the limits file or places an order. The recorded ``desk_calls`` show whether a
tool asked for a desk at all.
"""
from __future__ import annotations

import json
import types
from datetime import date, datetime, timedelta

import pytest

from athena.agent import cli, schema, t_research, t_status, t_trade, tools
from athena.brokers import audit, human
from athena.brokers.desk import BrokerError, KillReport, Refused
from athena.brokers.live.base import BrokerApiError
from athena.brokers.lock import LockTimeout
from athena.brokers.model import Funds, Holding, Order, OrderError, OrderRequest
from athena.brokers import safety
from athena.brokers.safety import LimitsError
from athena.contracts import AthenaError

tools.load_all()

TOKEN = "tok-AbCd1234EfGh"
LIVE = "live_delivery"
CONFIRM_AT_CONSOLE = "a person runs python -m athena.brokers preview SYMBOL SIDE QTY PRICE --reason ... at a console and confirms there"
CANCEL_AT_CONSOLE = "a person runs python -m athena.brokers cancel ORDER_ID at a console, or python -m athena.brokers kill there switches trading off and cancels every open order"
REAL_CANCEL_AT_CONSOLE = "real orders are cancelled by a person at a console"


class FakeLimits:
    def __init__(self, mode: str = "paper", broker: str = "") -> None:
        self.mode = mode
        self.broker = broker


class FakeView:
    """What ``Desk.preview`` returns: ``lines()`` prints the token, as the real one does."""

    def __init__(self, request: OrderRequest, ok: bool, token: str, mode: str, no_price: bool = False) -> None:
        self.request, self.ok, self.token, self.mode = request, ok, token, mode
        if no_price:  # what ``safety.check`` adds when the dashboard gave no quote
            self.findings = types.SimpleNamespace(items=[("price check", False, "no live price for this symbol, so the limit price cannot be checked")])

    def lines(self) -> list[str]:
        out = [f"{self.request.side} {self.request.quantity} {self.request.symbol} at Rs {self.request.limit_price:,.2f}", "  ok     limits: within"]
        out.append(f"confirm with: python -m athena.brokers confirm {self.token}  (once, before 10:15:00)" if self.ok else "refused: nothing was issued, so nothing can be confirmed")
        return out


class FakeDesk:
    def __init__(self, world: "World") -> None:
        self.world = world
        self.limits = FakeLimits(world.desk_mode)  # what `_desk` read, which can differ from an earlier read

    def preview(self, request: OrderRequest) -> FakeView:
        self.world.previews.append(request)
        if self.world.preview_error:
            raise self.world.preview_error
        view_mode = self.world.view_mode or self.world.limits.mode
        return FakeView(request, self.world.view_ok, TOKEN if self.world.view_ok else "", view_mode, self.world.no_price)

    def confirm(self, token: str) -> Order:
        self.world.confirms.append(token)
        if token in self.world.used:
            raise Refused("that token was already used or has expired")
        self.world.used.add(token)
        return _order()

    def cancel(self, order_id: str) -> Order:
        self.world.cancels.append(order_id)
        if self.world.cancel_error:
            raise self.world.cancel_error
        return _order(status="cancelled")

    def kill(self) -> KillReport:
        self.world.kills += 1
        if self.world.kill_error:
            raise self.world.kill_error
        return self.world.kill_report


class FakeBroker:
    def __init__(self, live: bool = False) -> None:
        self.live = live

    def funds(self) -> Funds:
        return Funds(cash=100000.0, reserved=2500.0)

    def holdings(self) -> list[Holding]:
        return [Holding("SBIN", "NSE", 5, 812.5)]

    def orders(self) -> list[Order]:
        return [_order(), _order(status="open")]


class World:
    def __init__(self) -> None:
        self.limits = FakeLimits()
        self.limits_error: Exception | None = None
        self.desk_mode = "paper"
        self.broker_live = False
        self.desk_error: Exception | None = None
        self.view_ok = True
        self.view_mode = ""
        self.no_price = False
        self.dashboard_up = True
        self.dashboard_probes: list[int] = []
        self.unknown_symbol = False
        self.preview_error: Exception | None = None
        self.cancel_error: Exception | None = None
        self.kill_error: Exception | None = None
        self.kill_report = KillReport(["ath-1", "ath-2"])
        self.desk_calls = 0
        self.previews: list[OrderRequest] = []
        self.confirms: list[str] = []
        self.cancels: list[str] = []
        self.used: set[str] = set()
        self.kills = 0


def _order(status: str = "filled") -> Order:
    request = OrderRequest("SBIN", "BUY", 5, 940.5, "NSE", reason="a test")
    return Order("paper-1", "ath-x", request, status=status, filled_quantity=5 if status == "filled" else 0, average_price=940.5, charges=12.34, message="")


@pytest.fixture
def kill_path(monkeypatch, tmp_path):
    """The kill file of the test, never the real ``.athena/broker/KILL``; the audit log beside it and its signing key are the test's too."""
    path = tmp_path / ".athena" / "broker" / "KILL"
    monkeypatch.setattr(safety, "KILL_PATH", path)
    monkeypatch.setattr(audit, "AUDIT_PATH", path.parent / "audit.jsonl")
    monkeypatch.setenv("ATHENA_USER_DIR", str(tmp_path / "user"))
    return path


@pytest.fixture
def world(monkeypatch, kill_path) -> World:
    state = World()

    def limits():
        if state.limits_error:
            raise state.limits_error
        return state.limits

    def desk():
        state.desk_calls += 1
        if state.desk_error:
            raise state.desk_error
        return FakeDesk(state), FakeBroker(state.broker_live)

    def probe(port: int) -> bool:
        state.dashboard_probes.append(port)
        return state.dashboard_up

    monkeypatch.setattr(t_trade, "_limits", limits)
    monkeypatch.setattr(t_trade, "_desk", desk)
    monkeypatch.setattr(t_status, "_probe_dashboard", probe)
    monkeypatch.setattr(t_research, "symbol_is_unknown", lambda symbol: state.unknown_symbol)
    return state


PREVIEW = {"symbol": "sbin", "side": "BUY", "quantity": 5, "price": 940.5, "reason": "a small starter position"}


# ---- registry ----------------------------------------------------------------------------------

def test_tools_are_registered_with_the_right_flags_and_paths():
    registry = tools.REGISTRY
    for name in ("brokers_status", "trade_book", "trade_orders"):
        assert registry[name].read_only, name
    for name in ("trade_preview", "trade_confirm", "trade_cancel", "trade_kill"):
        assert not registry[name].read_only, name
    assert registry["brokers_status"].cli_path == ["brokers", "status"]
    assert registry["trade_preview"].cli_path == ["trade", "preview"]
    preview = {p.name: p for p in registry["trade_preview"].params}
    assert [n for n, p in preview.items() if p.required] == ["symbol", "side", "quantity", "price", "reason"]
    assert preview["exchange"].default == "NSE" and not preview["exchange"].required
    assert preview["side"].choices == ("BUY", "SELL")


def test_no_tool_for_resume_pin_or_resolve():
    for name in ("trade_resume", "trade_pin_limits", "trade_resolve", "trade_resolve_send", "trade_settle"):
        assert name not in tools.REGISTRY, name
    trade_like = [n for n in tools.REGISTRY if n.startswith(("trade_", "brokers_"))]
    assert sorted(trade_like) == ["brokers_portfolio", "brokers_status", "trade_book", "trade_cancel", "trade_confirm", "trade_kill", "trade_orders", "trade_preview"]


def test_kill_is_registered_and_not_read_only():
    kill = tools.REGISTRY["trade_kill"]
    assert kill.read_only is False
    assert kill.summary.startswith("Kill switch: switch trading off")


# ---- brokers status ----------------------------------------------------------------------------

def test_brokers_status_gives_mode_broker_and_the_known_brokers(world):
    got = tools.call("brokers_status", {})
    assert got["ok"] is True
    assert got["data"]["mode"] == "paper"
    assert got["data"]["broker"] == "paper"
    assert got["data"]["configured_broker"] == ""
    assert any("Zerodha" in line for line in got["data"]["known"])
    assert world.desk_calls == 0

    world.limits = FakeLimits(LIVE, "zerodha")
    live = tools.call("brokers_status", {})["data"]
    assert live["broker"] == "zerodha" and live["configured_broker"] == "zerodha"


def test_brokers_status_in_paper_mode_names_the_configured_broker_separately(world):
    world.limits = FakeLimits("paper", "zerodha")
    data = tools.call("brokers_status", {})["data"]
    assert data["mode"] == "paper"
    assert data["broker"] == "paper"  # orders go to the paper broker
    assert data["configured_broker"] == "zerodha"


def test_brokers_status_with_a_bad_limits_file_is_a_failure(world):
    world.limits_error = LimitsError("mode live_delivery needs a broker")
    got = tools.call("brokers_status", {})
    assert got["ok"] is False and "needs a broker" in got["error"]


# ---- preview -----------------------------------------------------------------------------------

def test_preview_paper_returns_token_and_lines(world):
    got = tools.call("trade_preview", PREVIEW)
    assert got["ok"] is True
    data = got["data"]
    assert data["ok_to_send"] is True
    assert data["token"] == TOKEN
    assert data["mode"] == "paper"
    assert data["lines"][0].startswith("BUY 5 SBIN")
    assert "confirm" not in data
    assert world.previews == [OrderRequest("SBIN", "BUY", 5, 940.5, "NSE", reason="a small starter position")]


def test_preview_in_live_mode_returns_no_token(world):
    world.limits = FakeLimits(LIVE, "zerodha")
    got = tools.call("trade_preview", PREVIEW)
    assert got["ok"] is True
    data = got["data"]
    assert data["token"] is None
    assert data["confirm"] == CONFIRM_AT_CONSOLE
    assert data["mode"] == LIVE
    assert data["ok_to_send"] is True
    assert TOKEN not in json.dumps(got)  # not in `lines`, not anywhere
    assert CONFIRM_AT_CONSOLE in data["lines"]  # the line that carried the token says what a person does instead
    assert not any("confirm TOKEN" in line for line in data["lines"])


def test_preview_is_live_when_the_desk_says_so_even_if_the_limits_read_says_paper(world):
    world.view_mode = LIVE
    got = tools.call("trade_preview", PREVIEW)
    assert got["data"]["token"] is None and TOKEN not in json.dumps(got)


def test_preview_of_a_refused_order_has_no_token_and_says_so(world):
    world.view_ok = False
    got = tools.call("trade_preview", PREVIEW)
    assert got["ok"] is True
    assert got["data"]["ok_to_send"] is False
    assert got["data"]["token"] is None
    assert any(line.startswith("refused") for line in got["data"]["lines"])


def test_preview_treats_null_exchange_as_the_default(world):
    assert tools.call("trade_preview", {**PREVIEW, "exchange": None})["ok"]
    assert world.previews[0].exchange == "NSE"
    assert tools.call("trade_preview", {**PREVIEW, "exchange": "bse"})["ok"]
    assert world.previews[1].exchange == "BSE"


@pytest.mark.parametrize(
    "bad",
    [
        {"side": "HOLD"},
        {"quantity": 0},
        {"quantity": True},
        {"quantity": 2.5},
        {"quantity": "5"},
        {"price": 0},
        {"price": "940"},
        {"price": float("nan")},
        {"symbol": "not a symbol!"},
        {"exchange": "NYSE"},
        {"reason": None},
    ],
)
def test_preview_refuses_a_bad_order_without_building_a_desk(world, bad):
    got = tools.call("trade_preview", {**PREVIEW, **bad})
    assert got["ok"] is False
    assert world.desk_calls == 0 and world.previews == []


def test_preview_needs_the_dashboard_for_a_live_price_and_says_how_to_start_it(world):
    world.dashboard_up = False
    got = tools.call("trade_preview", PREVIEW)
    assert got["ok"] is False
    assert got["error"] == "no live price: the dashboard on port 8700 is not running"
    assert got["hint"] == "athena dashboard start"
    assert world.dashboard_probes == [8700]
    assert world.desk_calls == 0 and world.previews == []  # no desk was built, so nothing was logged in to or written


def test_preview_with_a_running_dashboard_asks_the_desk(world):
    assert tools.call("trade_preview", PREVIEW)["ok"] is True
    assert world.dashboard_probes == [8700] and len(world.previews) == 1


def test_preview_where_the_desk_found_no_price_is_a_failure_not_a_refused_order(world):
    world.no_price = True
    got = tools.call("trade_preview", PREVIEW)
    assert got["ok"] is False
    assert got["error"].startswith("no live price: the dashboard on port 8700 has no live price for SBIN")
    assert "athena dashboard" in got["hint"]
    assert len(world.previews) == 1  # the desk was asked, and it was the desk that said there is no price


def test_preview_of_an_unknown_symbol_points_at_search(world):
    world.no_price = True
    world.unknown_symbol = True
    got = tools.call("trade_preview", {**PREVIEW, "symbol": "notastock"})
    assert got["ok"] is False
    assert got["error"] == "unknown symbol: NOTASTOCK"
    assert got["hint"] == "athena search NOTASTOCK"


def test_preview_without_a_reason_is_refused_by_the_desk_text(world):
    world.preview_error = Refused("say why, in your own words: the reason is kept in the audit log")
    got = tools.call("trade_preview", {**PREVIEW, "reason": "x"})
    assert got["ok"] is False and "say why" in got["error"]


# ---- confirm -----------------------------------------------------------------------------------

def test_confirm_refused_in_live_mode_without_touching_the_desk(world):
    world.limits = FakeLimits(LIVE, "zerodha")
    got = tools.call("trade_confirm", {"token": TOKEN})
    assert got["ok"] is False
    assert got["error"] == "real orders are confirmed by a person at a console"
    assert got["hint"] == CONFIRM_AT_CONSOLE
    assert world.desk_calls == 0 and world.confirms == []
    assert TOKEN not in json.dumps(got)


@pytest.mark.parametrize("flip", ["desk_mode", "broker_live"])
def test_confirm_refuses_when_the_desk_is_live_though_the_first_read_said_paper(world, flip):
    """The limits file switched to live between the tool's read and the desk's own read."""
    assert world.limits.mode == "paper"
    if flip == "desk_mode":
        world.desk_mode = LIVE
    else:
        world.broker_live = True
    got = tools.call("trade_confirm", {"token": TOKEN})
    assert got["ok"] is False
    assert got["error"] == "real orders are confirmed by a person at a console"
    assert got["hint"] == CONFIRM_AT_CONSOLE
    assert world.confirms == []  # confirm was never called
    assert TOKEN not in json.dumps(got)


_NO_LIMITS = object()


@pytest.mark.parametrize(
    ("desk_limits", "broker"),
    [
        (_NO_LIMITS, FakeBroker(False)),  # a desk that does not say what mode it is in
        (None, FakeBroker(False)),
        (FakeLimits("read_only"), FakeBroker(False)),  # anything but "paper"
        (FakeLimits("paper"), object()),  # a broker that does not say whether it is live
        (FakeLimits("paper"), types.SimpleNamespace(live=None)),
        (FakeLimits("paper"), types.SimpleNamespace(live=0)),  # only the value False is paper
    ],
)
def test_confirm_is_refused_unless_the_desk_and_the_broker_both_say_paper(world, monkeypatch, desk_limits, broker):
    desk = FakeDesk(world)
    if desk_limits is _NO_LIMITS:
        del desk.limits
    else:
        desk.limits = desk_limits
    monkeypatch.setattr(t_trade, "_desk", lambda: (desk, broker))
    got = tools.call("trade_confirm", {"token": TOKEN})
    assert got["ok"] is False
    assert got["error"] == "real orders are confirmed by a person at a console"
    assert world.confirms == []  # confirm was never called


def test_confirm_with_unreadable_limits_fails_without_touching_the_desk(world):
    world.limits_error = LimitsError("the limits file is not valid JSON")
    got = tools.call("trade_confirm", {"token": TOKEN})
    assert got["ok"] is False
    assert world.desk_calls == 0 and world.confirms == []


def test_confirm_paper_returns_order(world):
    got = tools.call("trade_confirm", {"token": TOKEN})
    assert got["ok"] is True
    assert got["data"] == _order().to_dict()
    assert got["data"]["request"]["symbol"] == "SBIN"
    assert world.confirms == [TOKEN]


def test_reused_token_is_a_failure(world):
    assert tools.call("trade_confirm", {"token": TOKEN})["ok"] is True
    second = tools.call("trade_confirm", {"token": TOKEN})
    assert second["ok"] is False
    assert "already used" in second["error"]
    assert second["hint"]


@pytest.mark.parametrize("token", [None, "", "   ", 5, ["x"], "t" * 500])
def test_confirm_needs_a_short_text_token(world, token):
    got = tools.call("trade_confirm", {"token": token})
    assert got["ok"] is False
    assert world.confirms == []


# ---- book, orders, cancel, kill ----------------------------------------------------------------

def test_book_gives_funds_and_holdings(world):
    got = tools.call("trade_book", {})
    assert got["ok"] is True
    assert got["data"]["funds"] == {"cash": 100000.0, "reserved": 2500.0, "available": 97500.0}
    assert got["data"]["holdings"] == [{"symbol": "SBIN", "exchange": "NSE", "quantity": 5, "average_price": 812.5}]


def test_orders_gives_the_order_list(world):
    got = tools.call("trade_orders", {})
    assert got["ok"] is True
    assert [row["status"] for row in got["data"]] == ["filled", "open"]
    assert got["data"][0]["request"]["symbol"] == "SBIN"


def test_cancel_in_paper_mode_still_cancels_one_order(world):
    got = tools.call("trade_cancel", {"order_id": "paper-1"})
    assert got["ok"] is True and got["data"]["status"] == "cancelled"
    assert world.cancels == ["paper-1"]


def test_cancel_refused_in_live_mode_without_touching_the_desk(world, monkeypatch):
    world.limits = FakeLimits(LIVE, "zerodha")

    def _never():
        raise AssertionError("a desk was built for a live cancel")

    monkeypatch.setattr(t_trade, "_desk", _never)
    got = tools.call("trade_cancel", {"order_id": "ord-1"})
    assert got["ok"] is False
    assert got["error"] == REAL_CANCEL_AT_CONSOLE
    assert got["hint"] == CANCEL_AT_CONSOLE
    assert world.desk_calls == 0 and world.cancels == []


@pytest.mark.parametrize("flip", ["desk_mode", "broker_live"])
def test_cancel_refuses_when_the_desk_is_live_though_the_first_read_said_paper(world, flip):
    """The limits file switched to live between the tool's read and the desk's own read."""
    assert world.limits.mode == "paper"
    if flip == "desk_mode":
        world.desk_mode = LIVE
    else:
        world.broker_live = True
    got = tools.call("trade_cancel", {"order_id": "ord-1"})
    assert got["ok"] is False
    assert got["error"] == REAL_CANCEL_AT_CONSOLE
    assert got["hint"] == CANCEL_AT_CONSOLE
    assert world.cancels == []  # cancel was never called


@pytest.mark.parametrize(
    ("desk_limits", "broker"),
    [
        (_NO_LIMITS, FakeBroker(False)),  # a desk that does not say what mode it is in
        (None, FakeBroker(False)),
        (FakeLimits("read_only"), FakeBroker(False)),  # anything but "paper"
        (FakeLimits("paper"), object()),  # a broker that does not say whether it is live
        (FakeLimits("paper"), types.SimpleNamespace(live=None)),
        (FakeLimits("paper"), types.SimpleNamespace(live=0)),  # only the value False is paper
        (FakeLimits("paper"), FakeBroker(True)),  # a live broker
    ],
)
def test_cancel_is_refused_unless_the_desk_and_the_broker_both_say_paper(world, monkeypatch, desk_limits, broker):
    desk = FakeDesk(world)
    if desk_limits is _NO_LIMITS:
        del desk.limits
    else:
        desk.limits = desk_limits
    monkeypatch.setattr(t_trade, "_desk", lambda: (desk, broker))
    got = tools.call("trade_cancel", {"order_id": "ord-1"})
    assert got["ok"] is False
    assert got["error"] == REAL_CANCEL_AT_CONSOLE
    assert world.cancels == []  # cancel was never called


def test_cancel_with_unreadable_limits_fails_without_touching_the_desk(world):
    world.limits_error = LimitsError("the limits file is not valid JSON")
    got = tools.call("trade_cancel", {"order_id": "ord-1"})
    assert got["ok"] is False
    assert world.desk_calls == 0 and world.cancels == []


def _left_to_a_person(got: dict) -> None:
    """The answer of a kill that wrote the switch and touched no order: it says so, and who cancels."""
    assert got["ok"] is True
    data = got["data"]
    assert set(data) == {"switched_off", "open_orders_cancelled", "reason"}
    assert data["switched_off"] is True and data["open_orders_cancelled"] is False
    assert "python -m athena.brokers kill" in data["reason"] and "console" in data["reason"]


def test_kill_in_live_mode_switches_off_and_asks_for_no_desk(world, kill_path, monkeypatch):
    """A desk that raises proves nothing here, because ``_kill`` catches any failure to build one: the asking is recorded too."""
    world.limits = FakeLimits(LIVE, "zerodha")
    asked: list[str] = []

    def _never():
        asked.append("desk")
        raise AssertionError("a desk was built for a live kill")

    monkeypatch.setattr(t_trade, "_desk", _never)
    _left_to_a_person(tools.call("trade_kill", {}))
    assert asked == []
    assert kill_path.is_file()
    datetime.fromisoformat(kill_path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("error", [LimitsError("the limits file is not valid JSON, token=abc12345"), OSError("disk error"), RuntimeError("boom")])
def test_kill_with_unreadable_limits_switches_off_and_cancels_nothing(world, kill_path, error):
    world.limits_error = error
    got = tools.call("trade_kill", {})
    _left_to_a_person(got)
    assert "abc12345" not in json.dumps(got)
    assert world.desk_calls == 0 and world.kills == 0
    assert kill_path.is_file()


@pytest.mark.parametrize(
    ("desk_limits", "broker"),
    [
        (_NO_LIMITS, FakeBroker(False)),
        (None, FakeBroker(False)),
        (FakeLimits(LIVE), FakeBroker(False)),  # the limits file switched to live between the two reads
        (FakeLimits("paper"), FakeBroker(True)),  # a live broker
        (FakeLimits("paper"), object()),
        (FakeLimits("paper"), types.SimpleNamespace(live=None)),
        (FakeLimits("paper"), types.SimpleNamespace(live=0)),
    ],
)
def test_kill_cancels_nothing_unless_the_desk_and_the_broker_both_say_paper(world, monkeypatch, kill_path, desk_limits, broker):
    """The first read said paper; the desk that was then built does not."""
    desk = FakeDesk(world)
    if desk_limits is _NO_LIMITS:
        del desk.limits
    else:
        desk.limits = desk_limits
    monkeypatch.setattr(t_trade, "_desk", lambda: (desk, broker))
    _left_to_a_person(tools.call("trade_kill", {}))
    assert world.kills == 0
    assert kill_path.is_file()


def test_kill_with_the_real_paper_desk_still_cancels(monkeypatch, tmp_path):
    """The console's own desk and paper book pass the paper check, which the fakes above cannot show."""
    monkeypatch.chdir(tmp_path)  # every store the desk touches is a path relative to here
    monkeypatch.setenv("ATHENA_USER_DIR", str(tmp_path / "user"))  # not the person's audit key
    limits = safety.Limits(mode="paper")
    monkeypatch.setattr(safety, "load_limits", lambda *args, **kwargs: limits)
    monkeypatch.setattr(t_trade, "_limits", lambda: limits)
    got = tools.call("trade_kill", {})
    assert got["ok"] is True
    assert got["data"]["cancelled"] == [] and got["data"]["message"].startswith("trading is off")  # `desk.kill` ran
    assert (tmp_path / ".athena" / "broker" / "KILL").is_file()


def test_a_live_kill_that_cannot_write_the_switch_says_it_was_not_set(world, monkeypatch, tmp_path):
    blocker = tmp_path / "a-file-not-a-folder"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setattr(safety, "KILL_PATH", blocker / "broker" / "KILL")
    world.limits = FakeLimits(LIVE, "zerodha")
    got = tools.call("trade_kill", {})
    assert got["ok"] is False
    assert got["error"].startswith("the kill switch was NOT set: ")
    assert got["hint"] == "run python -m athena.brokers kill at a console"
    assert world.desk_calls == 0
    assert _audit_rows() == []  # no switch was set, so no kill is recorded


def _audit_rows() -> list[dict]:
    return audit.AuditLog(audit.AUDIT_PATH).rows()


@pytest.mark.parametrize("case", ["mode not paper", "unreadable limits", "live desk after a paper read"])
def test_a_kill_that_leaves_orders_open_is_a_signed_line_in_the_audit_log(world, monkeypatch, case):
    if case == "mode not paper":
        world.limits = FakeLimits(LIVE, "zerodha")
    elif case == "unreadable limits":
        world.limits_error = LimitsError("the limits file is not valid JSON")
    else:
        world.desk_mode = LIVE
    monkeypatch.setattr(t_trade, "_build_live", lambda name: pytest.fail("the broker was contacted"))
    key = human.audit_key()
    audit.AuditLog(audit.AUDIT_PATH, key=key).append("preview", ok=True)  # the log already holds signed lines
    got = tools.call("trade_kill", {})
    _left_to_a_person(got)
    assert world.desk_calls == (1 if case == "live desk after a paper read" else 0) and world.kills == 0
    rows = _audit_rows()
    assert [row["event"] for row in rows] == ["preview", "kill"]
    line = rows[-1]
    assert line["data"]["cancelled"] == [] and line["data"]["orders_cancelled"] is False
    assert "no open order was cancelled" in line["data"]["why"]
    assert line["mac"]
    assert audit.AuditLog(audit.AUDIT_PATH).verify(key) == (True, None)


def _raise_os_error(*args, **kwargs):
    raise OSError("disk full, token=abc12345")


@pytest.mark.parametrize("fault", ["the log cannot be written", "the key cannot be had", "the key is damaged"])
def test_an_audit_fault_never_stops_the_switch_and_is_said(world, monkeypatch, kill_path, tmp_path, fault):
    world.limits = FakeLimits(LIVE, "zerodha")
    if fault == "the log cannot be written":
        monkeypatch.setattr(audit.AuditLog, "append", _raise_os_error)
    elif fault == "the key cannot be had":
        monkeypatch.setattr(human, "audit_key", _raise_os_error)
    else:  # an unsigned line after signed ones would make the whole log fail to verify, so none is written
        (tmp_path / "user").mkdir()
        (tmp_path / "user" / human.AUDIT_KEY).write_text("not a key", encoding="utf-8")
    got = tools.call("trade_kill", {})
    assert got["ok"] is True
    assert got["data"]["switched_off"] is True and got["data"]["open_orders_cancelled"] is False
    assert "NOT written to the audit log" in got["data"]["audit_warning"]
    assert "abc12345" not in json.dumps(got)
    assert kill_path.is_file()
    assert _audit_rows() == []


def test_the_agents_guide_says_no_tool_cancels_a_real_order():
    from pathlib import Path

    text = " ".join((Path(__file__).resolve().parents[1] / "docs" / "agents.md").read_text(encoding="utf-8").split())
    assert "only `trade_kill` acts on real orders" not in text
    assert "the cancels reach real orders" not in text
    assert "No tool cancels a real order" in text


def test_trade_cancel_summary_says_paper_only_and_promises_no_other_way():
    summary = tools.REGISTRY["trade_cancel"].summary
    assert summary == "Cancel one open paper order (in live mode a person cancels at a console)"
    text = schema.describe(tools.REGISTRY["trade_cancel"])
    assert text.startswith(summary) and "paper" in text and "trade_kill" not in text
    assert "acts on real orders" not in text


def test_trade_kill_summary_says_live_orders_are_not_cancelled():
    text = schema.describe(tools.REGISTRY["trade_kill"])
    assert "in live mode it cancels no order" in text
    assert "python -m athena.brokers kill" in text
    assert "acts on real orders" not in text and "always safe" not in text


def test_cancel_of_an_unknown_order_is_a_failure(world):
    world.cancel_error = Refused("no such order")
    got = tools.call("trade_cancel", {"order_id": "nope"})
    assert got["ok"] is False and "no such order" in got["error"]


def test_cancel_on_a_busy_book_says_so_and_not_internal_error(world):
    world.cancel_error = LockTimeout("paper.json.lock is held by pid 1")
    got = tools.call("trade_cancel", {"order_id": "paper-1"})
    assert got["ok"] is False and "nothing was cancelled" in got["error"] and "internal error" not in got["error"]


@pytest.mark.parametrize("order_id", [None, "", 7, "x" * 300])
def test_cancel_needs_a_short_text_order_id(world, order_id):
    assert tools.call("trade_cancel", {"order_id": order_id})["ok"] is False
    assert world.cancels == []


def test_kill_switches_trading_off_and_reports_what_was_cancelled(world):
    world.kill_report.partial.append("ath-2: 1 of 5 filled")
    got = tools.call("trade_kill", {})
    assert got["ok"] is True
    assert world.kills == 1
    assert got["data"]["cancelled"] == ["ath-1", "ath-2"]
    assert got["data"]["message"].startswith("trading is off; cancelled: ath-1, ath-2")
    assert got["data"]["unresolved"] == [] and got["data"]["failed"] == []
    assert "part-filled" in got["data"]["message"]


@pytest.mark.parametrize("error", [LimitsError("the limits file is missing"), BrokerError("login failed for Bearer TOK12345"), RuntimeError("boom")])
def test_kill_that_cannot_build_a_desk_still_writes_the_switch(world, kill_path, error):
    """The switch is only a file: a broken limits file or a broker that will not log in must not leave trading on."""
    world.desk_error = error
    got = tools.call("trade_kill", {})
    assert got["ok"] is True
    data = got["data"]
    assert set(data) == {"switched_off", "open_orders_cancelled", "reason"}
    assert data["switched_off"] is True and data["open_orders_cancelled"] is False
    assert data["reason"] and "TOK12345" not in json.dumps(got)
    assert kill_path.is_file()
    datetime.fromisoformat(kill_path.read_text(encoding="utf-8"))  # written as the desk writes it: a time
    assert world.kills == 0


def test_kill_that_cannot_write_the_switch_says_it_was_not_set(world, monkeypatch, tmp_path):
    blocker = tmp_path / "a-file-not-a-folder"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setattr(safety, "KILL_PATH", blocker / "broker" / "KILL")  # its folder cannot be made
    world.desk_error = BrokerError("login failed for Bearer TOK12345")
    got = tools.call("trade_kill", {})
    assert got["ok"] is False
    assert got["error"].startswith("the kill switch was NOT set: ")
    assert got["hint"] == "run python -m athena.brokers kill at a console"
    assert "TOK12345" not in json.dumps(got)


def test_kill_with_an_unresolved_send_is_a_failure_that_says_trading_is_off(world):
    world.kill_error = BrokerError("a send's outcome is not known: look at the broker's order list")
    got = tools.call("trade_kill", {})
    assert got["ok"] is False
    assert "outcome is not known" in got["error"]
    assert "off" in got["hint"]


# ---- errors ------------------------------------------------------------------------------------

@pytest.mark.parametrize(
    "error",
    [
        Refused("the desk will not send this order"),
        BrokerError("the broker failed"),
        BrokerApiError("the broker answered 500"),
        OrderError("a limit price above zero is required"),
        LimitsError("the limits file is missing"),
    ],
)
def test_desk_and_broker_errors_become_failures_with_a_hint(world, error):
    world.preview_error = error
    got = tools.call("trade_preview", PREVIEW)
    assert got["ok"] is False
    assert str(error) in got["error"]
    assert got["hint"]


def test_error_text_is_redacted(world):
    world.preview_error = BrokerError("login failed: https://u:p@broker.example/x?api_key=ZZTOP999 Bearer TOK12345")
    got = tools.call("trade_preview", PREVIEW)
    assert got["ok"] is False
    for leaked in ("u:p@", "ZZTOP999", "TOK12345"):
        assert leaked not in json.dumps(got), leaked


# ---- the command -------------------------------------------------------------------------------

def test_the_commands_run_through_the_desk(world, capsys):
    assert cli.main(["trade", "preview", "SBIN", "BUY", "5", "940.5", "a small starter position", "--exchange", "NSE"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["data"]["token"] == TOKEN
    assert cli.main(["trade", "confirm", TOKEN]) == 0
    assert json.loads(capsys.readouterr().out)["data"]["order_id"] == "paper-1"
    assert cli.main(["trade", "kill"]) == 0
    assert cli.main(["brokers", "status"]) == 0


# ---- brokers portfolio -------------------------------------------------------------------------

class RecordingAdapter:
    """A live adapter that records every call. The tool may read ``funds`` and ``holdings`` and nothing else."""

    def __init__(self, holdings: list[Holding] | None = None) -> None:
        self.calls: list[str] = []
        self.touched: list[str] = []
        self._holdings = [Holding("INFY", "NSE", 3, 1500.0)] if holdings is None else holdings

    def funds(self) -> Funds:
        self.calls.append("funds")
        return Funds(cash=50000.0, reserved=1000.0)

    def holdings(self) -> list[Holding]:
        self.calls.append("holdings")
        return list(self._holdings)

    def __getattr__(self, name: str):  # only reached for an attribute the class does not have: place, cancel, orders, kill ...
        self.touched.append(name)
        raise AttributeError(name)


@pytest.fixture(autouse=True)
def login_records(monkeypatch, tmp_path):
    """No test reads or writes the login records under the real ``.athena``."""
    folder = tmp_path / "broker"
    monkeypatch.setattr(t_trade, "RECORD_DIR", folder)
    return folder


@pytest.fixture
def portfolio(monkeypatch, world):
    """The portfolio tool with its four seams replaced: the live adapter, the paper book, the stored closes."""
    state = types.SimpleNamespace(adapter=RecordingAdapter(), build_error=None, built=[], screen=[], screen_error=None, paper_error=None, day=date(2026, 12, 19), now=datetime(2026, 12, 19, 10, 0, tzinfo=t_trade.IST), mtime=1)

    def build(name: str):
        state.built.append(name)
        if state.build_error:
            raise state.build_error
        return state.adapter

    def paper_book():
        if state.paper_error:
            raise state.paper_error
        return FakeBroker()  # funds 100000 / 2500, holdings SBIN 5 @ 812.5

    def screen_rows():
        if state.screen_error:
            raise state.screen_error
        return state.screen

    monkeypatch.setattr(t_trade, "_LIVE", {})  # the helper keeps adapters between calls; a test starts with none
    monkeypatch.setattr(t_trade, "_today", lambda: state.day)
    monkeypatch.setattr(t_trade, "_now", lambda: state.now)
    monkeypatch.setattr(t_trade, "_settings_mtime", lambda: state.mtime)
    monkeypatch.setattr(t_trade, "_build_live", build)
    monkeypatch.setattr(t_trade, "_paper_broker", paper_book)
    monkeypatch.setattr(t_trade, "_screen_rows", screen_rows)
    state.world = world
    return state


PAPER_BOOK = {"funds": {"cash": 100000.0, "reserved": 2500.0, "available": 97500.0}, "holdings": [{"symbol": "SBIN", "exchange": "NSE", "quantity": 5, "average_price": 812.5}]}


def test_portfolio_without_a_configured_broker_has_null_broker_and_the_paper_book(portfolio):
    got = tools.call("brokers_portfolio", {})
    assert got["ok"] is True
    data = got["data"]
    assert data["mode"] == "paper"
    assert data["broker"] is None
    assert data["paper"] == PAPER_BOOK
    assert portfolio.built == []  # nothing to log in to
    assert portfolio.world.desk_calls == 0  # no desk: it can never place anything


def test_portfolio_reads_the_configured_broker_read_only(portfolio):
    portfolio.world.limits = FakeLimits(LIVE, "angelone")
    data = tools.call("brokers_portfolio", {})["data"]
    assert data["mode"] == LIVE
    assert data["broker"] == {
        "name": "angelone",
        "funds": {"cash": 50000.0, "reserved": 1000.0, "available": 49000.0},
        "holdings": [{"symbol": "INFY", "exchange": "NSE", "quantity": 3, "average_price": 1500.0}],
    }
    assert portfolio.built == ["angelone"]
    assert portfolio.adapter.calls == ["funds", "holdings"]
    assert portfolio.adapter.touched == []  # no place, cancel, orders, kill or anything else
    assert portfolio.world.desk_calls == 0


def test_portfolio_login_failure_is_a_state_not_empty_holdings(portfolio):
    portfolio.world.limits = FakeLimits(LIVE, "angelone")
    portfolio.build_error = BrokerApiError("token=abc12345 refused")
    got = tools.call("brokers_portfolio", {})
    assert got["ok"] is True
    broker = got["data"]["broker"]
    assert set(broker) == {"name", "error"}
    assert broker["name"] == "angelone"
    assert "abc12345" not in broker["error"] and "refused" in broker["error"]
    assert "holdings" not in broker and "funds" not in broker
    assert got["data"]["paper"] == PAPER_BOOK  # the paper part is still returned


@pytest.mark.parametrize("error", [BrokerError("broker down"), LimitsError("bad file"), OSError("network is unreachable")])
def test_portfolio_other_broker_errors_are_a_state_too(portfolio, error):
    portfolio.world.limits = FakeLimits(LIVE, "angelone")
    portfolio.build_error = error
    data = tools.call("brokers_portfolio", {})["data"]
    assert data["broker"]["name"] == "angelone" and str(error) in data["broker"]["error"]
    assert data["paper"] == PAPER_BOOK


def test_portfolio_a_failing_read_after_login_is_a_state_too(portfolio):
    portfolio.world.limits = FakeLimits(LIVE, "angelone")

    def broken_funds():
        raise BrokerApiError("session expired, token=zzz98765")

    portfolio.adapter.funds = broken_funds
    broker = tools.call("brokers_portfolio", {})["data"]["broker"]
    assert set(broker) == {"name", "error"} and "zzz98765" not in broker["error"]


def test_portfolio_paper_mode_still_reads_the_real_broker_when_configured(portfolio):
    portfolio.world.limits = FakeLimits("paper", "angelone")
    data = tools.call("brokers_portfolio", {})["data"]
    assert data["mode"] == "paper"
    assert data["broker"]["name"] == "angelone"
    assert data["broker"]["holdings"] == [{"symbol": "INFY", "exchange": "NSE", "quantity": 3, "average_price": 1500.0}]
    assert data["paper"] == PAPER_BOOK
    assert portfolio.adapter.calls == ["funds", "holdings"]


def test_portfolio_closes_cover_both_books(portfolio):
    portfolio.world.limits = FakeLimits(LIVE, "angelone")
    portfolio.screen = [
        {"symbol": "SBIN", "close": 801.25, "data_as_of": datetime(2026, 12, 18).date()},  # the paper book
        {"symbol": "INFY", "close": 1612, "data_as_of": "2026-12-18"},  # the broker book, an int close
        {"symbol": "TCS", "close": 3900.0, "data_as_of": "2026-12-18"},  # held nowhere
        {"symbol": "ZERO", "close": 0, "data_as_of": "2026-12-18"},
    ]
    data = tools.call("brokers_portfolio", {})["data"]
    assert data["closes"] == {"SBIN": {"close": 801.25, "date": "2026-12-18"}, "INFY": {"close": 1612.0, "date": "2026-12-18"}}


def test_portfolio_closes_are_found_for_suffixed_broker_symbols(portfolio):
    """Angel One names holdings SBIN-EQ; the warehouse stores SBIN. The result is keyed by the holding's own symbol."""
    portfolio.world.limits = FakeLimits(LIVE, "angelone")
    portfolio.adapter = RecordingAdapter([Holding("SBIN-EQ", "NSE", 2, 700.0), Holding("IDEA-BE", "NSE", 9, 7.0), Holding("RELIANCE", "NSE", 1, 1000.0), Holding("NOSUCH-EQ", "NSE", 1, 5.0)])
    portfolio.screen = [
        {"symbol": "SBIN", "close": 801.25, "data_as_of": "2026-12-18"},
        {"symbol": "IDEA", "close": 8.5, "data_as_of": "2026-12-18"},
        {"symbol": "RELIANCE", "close": 1500.0, "data_as_of": "2026-12-18"},
        {"symbol": "RELIANCE-EQ", "close": 1.0, "data_as_of": "2026-12-18"},  # an exact match is never replaced by a stripped one
    ]
    closes = tools.call("brokers_portfolio", {})["data"]["closes"]
    assert closes["SBIN-EQ"] == {"close": 801.25, "date": "2026-12-18"}
    assert closes["IDEA-BE"] == {"close": 8.5, "date": "2026-12-18"}
    assert closes["RELIANCE"] == {"close": 1500.0, "date": "2026-12-18"}
    assert "SBIN" in closes and "NOSUCH-EQ" not in closes and "NOSUCH" not in closes  # SBIN is the paper book's own holding


def test_portfolio_closes_are_not_found_under_a_shorter_name_for_a_name_that_is_not_a_series(portfolio):
    """Only the cash-market series suffixes are cut: BAJAJ-AUTO, MCDOWELL-N, FOO-N1 and FOO-NA are names of their own."""
    portfolio.world.limits = FakeLimits(LIVE, "angelone")
    portfolio.adapter = RecordingAdapter([Holding(s, "NSE", 1, 10.0) for s in ("BAJAJ-AUTO", "MCDOWELL-N", "FOO-N1", "FOO-NA", "SBIN-EQ", "A-BE", "B-BZ", "C-SM", "D-ST", "E-XX")])
    portfolio.screen = [{"symbol": s, "close": 5.0, "data_as_of": "2026-12-18"} for s in ("BAJAJ", "MCDOWELL", "FOO", "SBIN", "A", "B", "C", "D", "E")]
    closes = tools.call("brokers_portfolio", {})["data"]["closes"]
    assert {"BAJAJ-AUTO", "MCDOWELL-N", "FOO-N1", "FOO-NA", "E-XX"}.isdisjoint(closes)
    assert {"SBIN-EQ", "A-BE", "B-BZ", "C-SM", "D-ST"} <= set(closes)


def test_the_series_list_is_the_one_the_angel_one_adapter_uses():
    from athena.brokers.live import angelone
    from athena.brokers.model import SERIES_SUFFIXES, strip_series

    assert angelone.SUFFIXES is SERIES_SUFFIXES == ("-EQ", "-BE", "-BZ", "-SM", "-ST")
    assert [strip_series(s) for s in ("SBIN-EQ", "BAJAJ-AUTO", "MCDOWELL-N", "FOO-N1", "FOO-NA", "sbin-eq")] == ["SBIN", "BAJAJ-AUTO", "MCDOWELL-N", "FOO-N1", "FOO-NA", "sbin-eq"]


def test_portfolio_has_no_close_for_a_symbol_without_a_usable_one(portfolio):
    portfolio.screen = [{"symbol": "SBIN", "close": None, "data_as_of": "2026-12-18"}]
    assert tools.call("brokers_portfolio", {})["data"]["closes"] == {}
    portfolio.screen = [{"symbol": "SBIN", "close": float("nan"), "data_as_of": "2026-12-18"}]
    assert tools.call("brokers_portfolio", {})["data"]["closes"] == {}


def test_portfolio_without_a_warehouse_has_no_closes_but_the_books(portfolio):
    portfolio.screen_error = ValueError("the market warehouse cannot be opened right now")
    got = tools.call("brokers_portfolio", {})
    assert got["ok"] is True and got["data"]["closes"] == {} and got["data"]["paper"] == PAPER_BOOK


def test_portfolio_with_an_unreadable_limits_file_is_a_failure(portfolio):
    portfolio.world.limits_error = LimitsError("mode live_delivery needs a broker")
    got = tools.call("brokers_portfolio", {})
    assert got["ok"] is False and "needs a broker" in got["error"]


def test_portfolio_is_registered_read_only():
    tool = tools.REGISTRY["brokers_portfolio"]
    assert tool.read_only is True and tool.calls_model is False
    assert tool.params == ()
    assert tool.cli_path == ["brokers", "portfolio"]


def test_portfolio_missing_setting_is_named_and_no_value_is_shown(portfolio):
    """Building the adapter raises an AthenaError naming the missing setting; the answer says which one and holds nothing else."""
    portfolio.world.limits = FakeLimits(LIVE, "angelone")
    portfolio.build_error = AthenaError("missing in the settings file: ANGEL_PIN")
    got = tools.call("brokers_portfolio", {})
    assert got["ok"] is True
    assert got["data"]["broker"] == {"name": "angelone", "error": "missing in the settings file: ANGEL_PIN"}
    assert got["data"]["paper"] == PAPER_BOOK


class TokenAdapter(RecordingAdapter):
    """An adapter whose token the broker can refuse: it counts how many logins (adapters) the run has made."""

    def __init__(self, serial: int, refuse: Exception | None = None) -> None:
        super().__init__()
        self.serial, self.refuse = serial, refuse

    def funds(self) -> Funds:
        if self.refuse is not None:
            raise self.refuse
        return super().funds()


def _issue_adapters(portfolio, refusals: dict[int, Exception] | None = None):
    """Every build gives a new adapter with the next serial number; ``refusals`` says which serials have a refused token."""
    refusals = refusals or {}

    def build(name):
        portfolio.built.append(name)
        return TokenAdapter(len(portfolio.built), refusals.get(len(portfolio.built)))

    portfolio.build = build


@pytest.fixture
def issued(portfolio, monkeypatch):
    portfolio.world.limits = FakeLimits(LIVE, "angelone")
    _issue_adapters(portfolio)
    monkeypatch.setattr(t_trade, "_build_live", lambda name: portfolio.build(name))
    return portfolio


def test_two_portfolio_calls_make_one_adapter_and_so_one_login(issued):
    first = tools.call("brokers_portfolio", {})["data"]["broker"]
    second = tools.call("brokers_portfolio", {})["data"]["broker"]
    assert first == second and "error" not in first
    assert issued.built == ["angelone"]


def test_a_refused_token_is_a_new_login_and_one_retry(issued):
    refuse = BrokerApiError("angelone refused: Invalid Token (errorcode AG8002)")
    _issue_adapters(issued, {1: refuse})
    got = tools.call("brokers_portfolio", {})["data"]["broker"]
    assert "error" not in got and got["funds"]["cash"] == 50000.0
    assert issued.built == ["angelone", "angelone"]  # the first adapter was refused, the second one read
    tools.call("brokers_portfolio", {})
    assert len(issued.built) == 2  # and the second one is the one that is kept


@pytest.mark.parametrize("refusal", [BrokerApiError("angelone answered HTTP 401: x", 401), BrokerApiError("zerodha answered HTTP 403: x", 403), BrokerApiError("the session has expired")])
def test_every_kind_of_refused_login_is_retried_once(issued, refusal):
    _issue_adapters(issued, {1: refusal})
    assert "error" not in tools.call("brokers_portfolio", {})["data"]["broker"]
    assert len(issued.built) == 2


def test_a_second_refusal_is_a_state_and_costs_no_third_login(issued):
    refuse = BrokerApiError("angelone refused: Invalid Token (errorcode AG8002)")
    _issue_adapters(issued, {1: refuse, 2: refuse})
    got = tools.call("brokers_portfolio", {})["data"]["broker"]
    assert set(got) == {"name", "error"} and "Invalid Token" in got["error"]
    assert len(issued.built) == 2


@pytest.mark.parametrize("failure", [BrokerApiError("angelone answered HTTP 500: busy", 500), BrokerApiError("the request did not complete: ConnectionError"), OSError("network is unreachable")])
def test_any_other_failure_keeps_the_adapter_and_does_not_log_in_again(issued, failure):
    assert "error" not in _broker(issued)  # the first read succeeds, so the adapter is logged in
    adapter = t_trade._LIVE["angelone"].adapter
    adapter.refuse = failure
    got = _broker(issued)
    assert set(got) == {"name", "error"} and "not tried again" not in got["error"]
    adapter.refuse = None
    assert "error" not in _broker(issued)  # no wait: read again at once
    assert len(issued.built) == 1


def test_a_failed_login_is_not_retried_in_the_same_call(issued):
    _issue_adapters(issued, {1: BrokerApiError("angelone login failed: Angel One refused the login: Invalid totp")})
    got = tools.call("brokers_portfolio", {})["data"]["broker"]
    assert "login failed" in got["error"] and len(issued.built) == 1


# ---- a failed login is not repeated ------------------------------------------------------------

BAD_PIN = BrokerApiError("angelone login failed: Angel One refused the login: Invalid PIN, token=abc12345")


def _broker(state) -> dict:
    got = tools.call("brokers_portfolio", {})
    assert got["ok"] is True and got["data"]["paper"] == PAPER_BOOK
    return got["data"]["broker"]


def test_corrected_settings_are_picked_up_at_once(issued):
    _issue_adapters(issued, {1: BAD_PIN})
    assert "Invalid PIN" in _broker(issued)["error"]
    issued.mtime = 2  # the owner saved the settings file
    assert "error" not in _broker(issued)
    assert len(issued.built) == 2


def test_no_second_login_inside_fifteen_minutes(issued):
    _issue_adapters(issued, {1: BAD_PIN})
    _broker(issued)
    for minutes in (0, 1, 13):
        issued.now += timedelta(minutes=minutes)
        got = _broker(issued)
        assert set(got) == {"name", "error"} and got["name"] == "angelone"
        assert "Invalid PIN" in got["error"] and "abc12345" not in got["error"]
        assert "not tried again before 10:15 India time" in got["error"]
    assert len(issued.built) == 1


def test_a_new_attempt_is_made_after_fifteen_minutes(issued):
    _issue_adapters(issued, {1: BAD_PIN})
    _broker(issued)
    issued.now += timedelta(minutes=15)
    assert "error" not in _broker(issued)
    assert len(issued.built) == 2


@pytest.mark.parametrize("error", [AthenaError("missing in the settings file: ANGEL_PIN"), OSError("network is unreachable"), BrokerError("broker down")])
def test_a_failed_build_is_not_repeated_inside_the_wait(portfolio, error):
    portfolio.world.limits = FakeLimits(LIVE, "angelone")
    portfolio.build_error = error
    _broker(portfolio)
    assert str(error) in _broker(portfolio)["error"]
    assert portfolio.built == ["angelone"]


def test_a_refusal_after_the_fresh_retry_starts_the_wait(issued):
    refuse = BrokerApiError("angelone refused: Invalid Token (errorcode AG8002)")
    _issue_adapters(issued, {1: refuse, 2: refuse})
    _broker(issued)
    assert "not tried again" in _broker(issued)["error"]
    assert len(issued.built) == 2


@pytest.mark.parametrize("failure", [BrokerApiError("angelone answered HTTP 500: busy", 500), OSError("network is unreachable")])
def test_a_new_adapter_whose_first_read_fails_is_dropped(issued, failure):
    _issue_adapters(issued, {1: failure})
    _broker(issued)
    assert "not tried again" in _broker(issued)["error"]
    assert len(issued.built) == 1 and "angelone" not in t_trade._LIVE


def test_a_login_failure_on_an_adapter_that_had_read_starts_the_wait(issued):
    _broker(issued)
    kept = t_trade._LIVE["angelone"]
    kept.adapter.refuse = BAD_PIN
    _broker(issued)
    assert "angelone" not in t_trade._LIVE
    assert "not tried again" in _broker(issued)["error"]
    assert len(issued.built) == 1


def test_an_unexpected_login_error_waits_too_and_its_text_is_not_kept(issued):
    _issue_adapters(issued, {1: ImportError("secret-looking detail")})
    assert tools.call("brokers_portfolio", {})["ok"] is False  # as before: the tool hides it
    got = _broker(issued)
    assert "ImportError" in got["error"] and "secret-looking" not in got["error"]
    assert len(issued.built) == 1


def test_settings_saved_while_the_login_runs_end_the_wait(portfolio, monkeypatch):
    portfolio.world.limits = FakeLimits(LIVE, "angelone")

    def build(name):
        portfolio.built.append(name)
        portfolio.mtime += 1
        raise BrokerError("broker down")

    monkeypatch.setattr(t_trade, "_build_live", build)
    _broker(portfolio)
    _broker(portfolio)
    assert len(portfolio.built) == 2


def test_the_settings_stamp_is_the_file_time_and_a_missing_file_is_none(monkeypatch, tmp_path):
    path = tmp_path / "settings.txt"
    monkeypatch.setattr(t_trade, "DEFAULT_ENV_FILE", path)
    assert t_trade._settings_mtime() is None
    path.write_text("", encoding="utf-8")
    assert t_trade._settings_mtime() == path.stat().st_mtime_ns


# ---- the record of a login, on disk --------------------------------------------------------------

class Killed(BaseException):
    """The terminal's deadline killing the helper while a login is in flight."""


def _new_process() -> None:
    t_trade._LIVE.clear()


def test_the_record_is_written_before_the_login_and_removed_after_it(portfolio, login_records, monkeypatch):
    portfolio.world.limits = FakeLimits(LIVE, "angelone")
    seen = []

    def build(name):
        seen.append(json.loads((login_records / "login-angelone.json").read_text(encoding="utf-8")))
        return portfolio.adapter

    monkeypatch.setattr(t_trade, "_build_live", build)
    assert "error" not in _broker(portfolio)
    assert seen == [{"broker": "angelone", "stamp": 1, "at": "2026-12-19T10:00:00+05:30", "error": ""}]
    assert not (login_records / "login-angelone.json").exists()


def test_a_process_killed_during_a_login_leaves_a_wait(portfolio, monkeypatch):
    portfolio.world.limits = FakeLimits(LIVE, "angelone")

    def build(name):
        portfolio.built.append(name)
        raise Killed

    monkeypatch.setattr(t_trade, "_build_live", build)
    with pytest.raises(Killed):
        t_trade._real_book("angelone")
    _new_process()
    portfolio.now += timedelta(minutes=14)
    got = _broker(portfolio)
    assert set(got) == {"name", "error"} and "has not finished" in got["error"] and "10:15 India time" in got["error"]
    assert len(portfolio.built) == 1
    portfolio.now += timedelta(minutes=1)
    with pytest.raises(Killed):
        t_trade._real_book("angelone")
    assert len(portfolio.built) == 2


def test_a_new_process_keeps_the_wait_of_a_failed_login_and_no_secret_is_stored(issued, login_records):
    _issue_adapters(issued, {1: BAD_PIN})
    _broker(issued)
    _new_process()
    assert "Invalid PIN" in _broker(issued)["error"]
    assert len(issued.built) == 1
    text = (login_records / "login-angelone.json").read_text(encoding="utf-8")
    assert "abc12345" not in text and set(json.loads(text)) == {"broker", "stamp", "at", "error"}
    issued.mtime = 2
    assert "error" not in _broker(issued)


@pytest.mark.parametrize("content", [b"", b"{", b"[]", b"\xff\xfe", b'{"at": 5, "stamp": 1}', b'{"at": "2026-12-19T10:00:00", "stamp": 1}'])
def test_a_corrupt_record_does_not_crash(issued, login_records, content):
    login_records.mkdir()
    (login_records / "login-angelone.json").write_bytes(content)
    assert "error" not in _broker(issued)
    assert len(issued.built) == 1


@pytest.mark.parametrize("block", ["folder", "record"])
def test_a_record_that_cannot_be_written_means_no_login(issued, login_records, block):
    if block == "folder":
        login_records.write_text("a file where the folder should be", encoding="utf-8")
    else:
        (login_records / "login-angelone.json").mkdir(parents=True)
    got = _broker(issued)
    assert set(got) == {"name", "error"} and "cannot be written" in got["error"]
    assert issued.built == []


def test_a_refused_token_does_not_override_the_wait_of_another_process(issued, login_records):
    _broker(issued)
    login_records.mkdir(exist_ok=True)
    record = {"broker": "angelone", "stamp": 1, "at": issued.now.isoformat(), "error": "the other process failed"}
    (login_records / "login-angelone.json").write_text(json.dumps(record), encoding="utf-8")
    assert "error" not in _broker(issued)  # a logged-in adapter reads on: that is no login
    t_trade._LIVE["angelone"].adapter.refuse = BrokerApiError("angelone refused: Invalid Token (errorcode AG8002)")
    assert "the other process failed" in _broker(issued)["error"]
    assert len(issued.built) == 1


@pytest.mark.parametrize("failure", [BrokerApiError("angelone answered HTTP 500: busy", 500), OSError("network is unreachable")])
def test_holdings_failing_after_funds_on_a_new_adapter_keeps_the_login(portfolio, login_records, failure):
    portfolio.world.limits = FakeLimits(LIVE, "angelone")

    def broken_holdings():
        raise failure

    portfolio.adapter.holdings = broken_holdings
    assert set(_broker(portfolio)) == {"name", "error"}
    assert "not tried again" not in _broker(portfolio)["error"]
    assert portfolio.built == ["angelone"] and "angelone" in t_trade._LIVE
    assert not (login_records / "login-angelone.json").exists()


def test_the_adapter_is_built_again_when_the_india_day_changes(issued):
    tools.call("brokers_portfolio", {})
    tools.call("brokers_portfolio", {})
    assert len(issued.built) == 1
    issued.day = date(2026, 12, 20)
    tools.call("brokers_portfolio", {})
    tools.call("brokers_portfolio", {})
    assert len(issued.built) == 2


def test_the_day_is_the_india_day():
    from datetime import timezone

    assert t_trade.IST.utcoffset(None).total_seconds() == 5.5 * 3600
    assert isinstance(t_trade._today(), date) and datetime.now(timezone.utc).date() in (t_trade._today(), date.fromordinal(t_trade._today().toordinal() - 1))


def test_a_failed_build_leaves_no_adapter_kept(portfolio):
    portfolio.world.limits = FakeLimits(LIVE, "angelone")
    portfolio.build_error = BrokerError("broker down")
    tools.call("brokers_portfolio", {})
    portfolio.build_error = None
    portfolio.now += timedelta(minutes=15)
    assert "error" not in tools.call("brokers_portfolio", {})["data"]["broker"]
    assert portfolio.built == ["angelone", "angelone"]


def test_a_paper_failure_is_a_failure_that_costs_no_broker_login(portfolio):
    portfolio.world.limits = FakeLimits(LIVE, "angelone")
    portfolio.paper_error = ValueError("paper.json is damaged, token=abc12345")
    got = tools.call("brokers_portfolio", {})
    assert got["ok"] is False and "paper book could not be read" in got["error"] and "damaged" in got["error"] and "abc12345" not in got["error"]
    assert portfolio.built == [] and portfolio.adapter.calls == []  # the broker was never asked


def test_book_gives_the_same_view_as_the_portfolio_tool(world):
    data = tools.call("trade_book", {})["data"]
    assert set(data) == {"funds", "holdings"} and data["funds"] == {"cash": 100000.0, "reserved": 2500.0, "available": 97500.0}
    assert data["holdings"] == [{"symbol": "SBIN", "exchange": "NSE", "quantity": 5, "average_price": 812.5}]


def test_portfolio_without_a_broker_file_uses_the_defaults(monkeypatch, tmp_path):
    """No `.athena/broker.json` is the paper defaults, which name no broker."""
    monkeypatch.setattr(safety, "LIMITS_PATH", tmp_path / "absent.json")
    monkeypatch.setattr(t_trade, "_limits", lambda: safety.load_limits(tmp_path / "absent.json"))
    monkeypatch.setattr(t_trade, "_paper_broker", lambda: FakeBroker())
    monkeypatch.setattr(t_trade, "_screen_rows", lambda: [])
    monkeypatch.setattr(t_trade, "_build_live", lambda name: pytest.fail("no broker is configured"))
    data = tools.call("brokers_portfolio", {})["data"]
    assert data["mode"] == "paper" and data["broker"] is None and data["closes"] == {}
