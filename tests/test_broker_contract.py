"""One contract suite, run for every live broker adapter over a fake transport that answers in that broker's documented shape.

Nothing here logs in, reads a settings file or reaches a network. A case that fails for an adapter is a finding: it is marked
`xfail(strict=True, reason="finding N, fixed in Task 6")` in `FINDINGS` below (and listed in
.superpowers/sdd/2026-12-21-broker-verification/findings.md), and the mark is removed when the fix lands.
"""
from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from athena.brokers import safety
from athena.brokers.audit import AuditLog
from athena.brokers.desk import Desk
from athena.brokers.live import ADAPTERS
from athena.brokers.live.base import BrokerApiError, OutcomeUnknown
from athena.brokers.model import Holding, Price
from athena.trading_calendar import TradingCalendar
from broker_fakes import ORDER_ID, Script, fake_broker, profile_of, transport_of
from test_brokers import CHARGES, Clock, req

KEYS = sorted(ADAPTERS)
KEY = b"k" * 32
IST_OFFSET = timedelta(hours=5, minutes=30)

# (test name, adapter key) -> finding number. Each is a defect found by this suite; Task 6 fixes it and removes the entry.
FINDINGS: dict[tuple[str, str], int] = {
    **{("test_an_expired_token_or_session_says_so_and_names_the_daily_step", key): 1 for key in ("angelone", "groww", "upstox")},
    **{("test_no_credential_appears_in_any_error_text", key): 2 for key in KEYS},
}


@pytest.fixture(autouse=True)
def _known_findings(request):
    params = getattr(request.node, "callspec", None)
    key = params.params.get("key") if params else None
    number = FINDINGS.get((request.node.originalname, key))
    if number is not None:
        request.applymarker(pytest.mark.xfail(strict=True, reason=f"finding {number}, fixed in Task 6"))


def rig(key, tmp_path, **script):
    profile = profile_of(key)
    broker = fake_broker(key, Script(**script), tmp_path)
    return profile, broker, transport_of(broker)


def ask(request):
    from athena.brokers.model import OrderRequest

    return OrderRequest("SBIN", "BUY", 5, 101.0, "NSE", reason="a contract test")


@pytest.mark.parametrize("key", KEYS)
def test_funds_holdings_and_orders_map_to_the_shared_model(key, tmp_path):
    p, broker, _ = rig(key, tmp_path)
    t = transport_of(broker)
    t.script.funds, t.script.holdings, t.script.orders = p.funds_reply(9000.0), p.holdings_reply(), p.orders_reply([p.order_row()])
    assert broker.funds().available == 9000.0
    assert broker.holdings() == [Holding("SBIN", "NSE", 10, 600.5)]
    [order] = broker.orders()
    assert (order.order_id, order.status, order.filled_quantity) == (ORDER_ID, "open", 0)
    assert (order.request.symbol, order.request.side, order.request.quantity, order.request.limit_price, order.request.exchange) == ("SBIN", "BUY", 5, 101.0, "NSE")


@pytest.mark.parametrize("key", KEYS)
def test_an_unknown_order_status_raises_and_is_never_read_as_filled(key, tmp_path):
    p, broker, _ = rig(key, tmp_path)
    transport_of(broker).script.orders = p.orders_reply([p.order_row(raw="A STATUS NOBODY DOCUMENTED")])
    with pytest.raises(BrokerApiError):
        broker.orders()


@pytest.mark.parametrize("key", KEYS)
def test_a_partly_filled_open_order_keeps_its_filled_quantity(key, tmp_path):
    p, broker, _ = rig(key, tmp_path)
    transport_of(broker).script.orders = p.orders_reply([p.order_row(status="open", quantity=10, filled=4, average=100.5)])
    [order] = broker.orders()
    assert order.status == "open" and order.filled_quantity == 4


@pytest.mark.parametrize("key", KEYS)
def test_a_complete_order_with_fewer_shares_filled_than_ordered_raises(key, tmp_path):
    p, broker, _ = rig(key, tmp_path)
    transport_of(broker).script.orders = p.orders_reply([p.order_row(status="filled", quantity=10, filled=4, average=100.5)])
    with pytest.raises(BrokerApiError):
        broker.orders()


@pytest.mark.parametrize("key", KEYS)
def test_place_sends_a_delivery_limit_day_order_and_nothing_else(key, tmp_path):
    p, broker, t = rig(key, tmp_path, orders=None)
    t.script.orders, t.script.place = p.orders_reply([]), p.place_reply()
    broker.place(ask(None), "ath-0123456789-abcdef")
    [call] = t.of("place")
    assert p.placed(call) == {"symbol": "SBIN", "exchange": "NSE", "side": "BUY", "quantity": 5, "price": 101.0, "product": "delivery", "order_type": "limit", "validity": "day"}
    assert set(call.sent()) == set(p.PLACE_KEYS)  # no field beyond the ones the broker documents for this order
    assert p.neutral(call) == p.NEUTRAL  # and the ones that could make it something else (stop loss, disclosed quantity, after-market, slicing) are off


@pytest.mark.parametrize("cid", ["ath-0123456789-abcdef", "ath-a1", "a client id with spaces & symbols!", "x" * 60])
@pytest.mark.parametrize("key", KEYS)
def test_the_client_order_id_fits_the_brokers_tag_rule_and_is_the_same_on_retry(key, cid, tmp_path):
    tags = []
    for attempt in ("first", "after a restart"):  # a new adapter and a new ledger: the tag depends on the id alone
        p, broker, t = rig(key, tmp_path / attempt, orders=None)
        t.script.orders, t.script.place = p.orders_reply([]), p.place_reply()
        broker.place(ask(None), cid)
        tags.append(p.tag(t.of("place")[0]))
    assert profile_of(key).tag_ok(tags[0]), tags[0]
    assert tags[0] == tags[1]
    assert profile_of(key).tag(t.of("place")[0]) != ""


def _unknown_cases(p):
    return {
        "a timeout": BrokerApiError("the request did not complete: ReadTimeout"),
        "a dropped connection": TimeoutError("timed out"),
        "a reply without an order id": p.place_reply_without_id(),
    }


@pytest.mark.parametrize("case", ["a timeout", "a dropped connection", "a reply without an order id"])
@pytest.mark.parametrize("key", KEYS)
def test_a_timeout_or_a_reply_without_an_order_id_is_outcome_unknown_and_blocks_a_second_send(key, case, tmp_path):
    p, broker, t = rig(key, tmp_path)
    t.script.orders, t.script.place = p.orders_reply([]), _unknown_cases(p)[case]
    with pytest.raises((BrokerApiError, TimeoutError)):
        broker.place(ask(None), "ath-0123456789-abcdef")
    assert list(broker.unresolved()) == ["ath-0123456789-abcdef"]  # recorded in the ledger before anything else
    t.script.place = p.place_reply()  # the broker would now accept it: a second send must still not happen
    with pytest.raises(OutcomeUnknown):
        broker.place(ask(None), "ath-0123456789-abcdef")  # the same client order id
    with pytest.raises(OutcomeUnknown):
        broker.place(ask(None), "ath-0123456789-ghijkl")  # a new preview of the identical order
    assert t.count("place") == 1


@pytest.mark.parametrize("key", KEYS)
def test_a_4xx_refusal_on_place_is_a_refusal_and_nothing_is_left_unknown(key, tmp_path):
    p, broker, t = rig(key, tmp_path)
    t.script.orders, t.script.place = p.orders_reply([]), [p.refusal_reply("insufficient funds"), p.place_reply()]
    with pytest.raises(BrokerApiError) as refused:
        broker.place(ask(None), "ath-0123456789-abcdef")
    assert 400 <= refused.value.status < 500 and not isinstance(refused.value, OutcomeUnknown)
    assert broker.unresolved() == {}
    broker.place(ask(None), "ath-0123456789-ghijkl")  # an identical order, previewed again, is not blocked by the refused one
    assert t.count("place") == 2


@pytest.mark.parametrize("key", KEYS)
def test_an_expired_token_or_session_says_so_and_names_the_daily_step(key, tmp_path):
    p, broker, t = rig(key, tmp_path)
    t.script.funds = p.expired_reply()
    with pytest.raises(BrokerApiError) as caught:
        broker.funds()
    text = str(caught.value).lower()
    assert "expired" in text or "invalid" in text
    assert any(word in text for word in ("daily", "log in", "login", "every day", "every morning")), text


def _failures(p, broker, t):
    """Every way a call can fail with a broker's error text in it, each echoing every credential back."""
    echo = " ".join(p.secrets) + " " + " ".join(t.secrets_sent())
    t.script.orders = p.orders_reply([])
    cases = [
        ("funds", lambda: broker.funds(), p.refusal_reply(echo)),
        ("funds", lambda: broker.funds(), p.expired_reply(echo)),
        ("funds", lambda: broker.funds(), p.server_error_reply(echo)),
        ("holdings", lambda: broker.holdings(), p.refusal_reply(echo)),
        ("orders", lambda: broker.orders(), p.refusal_reply(echo)),
        ("place", lambda: broker.place(ask(None), f"ath-{len(echo)}-{id(echo) % 99999:05d}"), p.refusal_reply(echo)),
        ("place", lambda: broker.place(ask(None), f"ath-{len(echo)}-{id(echo) % 88888:05d}"), p.server_error_reply(echo)),
    ]
    messages = []
    for kind, run, reply in cases:
        setattr(t.script, kind, reply)
        try:
            run()
        except Exception as exc:  # noqa: BLE001 - the text of whatever was raised is what is searched
            messages += [str(exc), repr(exc), *map(str, exc.args), str(exc.__cause__), str(exc.__context__)]
        else:
            pytest.fail(f"{kind} did not raise for an error reply")
    return messages


@pytest.mark.parametrize("key", KEYS)
def test_no_credential_appears_in_any_error_text(key, tmp_path):
    p, broker, t = rig(key, tmp_path)
    t.script.funds = p.funds_reply(1.0)
    broker.funds()  # one good call, so the headers the adapter really sends are known
    messages = _failures(p, broker, t) + [repr(broker), str(broker)]
    credentials = {c for c in (*p.secrets, *t.secrets_sent()) if len(c) >= 4}
    assert credentials
    leaked = sorted(c for c in credentials for m in messages if c in m)
    assert leaked == []


@pytest.mark.parametrize("key", KEYS)
def test_orders_athena_did_not_write_are_left_out_before_their_status_is_read(key, tmp_path):
    p, broker, _ = rig(key, tmp_path)
    transport_of(broker).script.orders = p.orders_reply([p.foreign_row(), p.order_row()])
    assert [o.order_id for o in broker.orders()] == [ORDER_ID]


@pytest.mark.parametrize("key", KEYS)
def test_order_times_without_a_zone_are_india_time(key, tmp_path):
    p, broker, _ = rig(key, tmp_path)
    transport_of(broker).script.orders = p.orders_reply([p.order_row()])
    [order] = broker.orders()
    stamp = datetime.fromisoformat(order.placed_at)
    assert stamp.utcoffset() == IST_OFFSET
    assert (stamp.year, stamp.month, stamp.day, stamp.hour, stamp.minute) == (2026, 10, 26, 10, 5)


@pytest.mark.parametrize("key", KEYS)
def test_cancel_of_an_order_the_broker_does_not_know_sends_nothing(key, tmp_path):
    p, broker, t = rig(key, tmp_path)
    t.script.orders, t.script.cancel = p.orders_reply([p.order_row(order_id="1111")]), p.cancel_reply("NOPE")
    with pytest.raises(KeyError):
        broker.cancel("NOPE")
    assert t.count("cancel") == 0


def _live_desk(broker, tmp_path):
    clock = Clock()
    quote = lambda symbol, exchange: Price(100.0, 99.9, 100.1, "stream", 0.5)  # noqa: E731
    limits = safety.Limits(mode="live_delivery", broker=broker.name, allowlist=("SBIN",), daily_loss_enforcement="advisory")
    return Desk(broker, limits, quote, AuditLog(tmp_path / "audit.jsonl", clock, key=KEY), safety.Tokens(tmp_path / "tokens.json", clock), clock, tmp_path / "KILL", CHARGES,
                human=lambda phrase, summary: True, limits_pinned=lambda: True, calendar=TradingCalendar(frozenset()))


@pytest.mark.parametrize("key", KEYS)
def test_the_desk_path_preview_confirm_and_cancel_runs_offline_through_each_adapter(key, tmp_path):
    p, broker, t = rig(key, tmp_path / "broker")

    def book(call):
        if call.transport.count("cancel"):
            return p.orders_reply([p.order_row(status="cancelled")])
        if call.transport.count("place"):
            return p.orders_reply([p.order_row()])
        return p.orders_reply([])

    t.script.funds, t.script.holdings, t.script.orders, t.script.place, t.script.cancel = p.funds_reply(100_000.0), p.holdings_reply(), book, p.place_reply(), p.cancel_reply()
    desk = _live_desk(broker, tmp_path)
    view = desk.preview(req())
    assert view.ok, view.lines()
    order = desk.confirm(view.token)
    assert (order.order_id, order.status) == (ORDER_ID, "open")
    assert t.count("place") == 1
    assert desk.cancel(ORDER_ID).status == "cancelled"
    assert t.count("cancel") == 1
    events = [row["event"] for row in desk.audit.rows()]
    assert [e for e in events if e in ("preview", "placing", "placed", "cancelled")] == ["preview", "placing", "placed", "cancelled"]
    assert desk.audit.verify(KEY) == (True, None)
