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
from athena.brokers.desk import BrokerError, Desk, Refused
from athena.brokers.live import ADAPTERS
from athena.brokers.live.base import BrokerApiError, NotSent, OutcomeUnknown
from athena.brokers.model import Holding, Price
from athena.trading_calendar import TradingCalendar
from broker_fakes import ORDER_ID, Script, fake_broker, profile_of, transport_of
from test_brokers import CHARGES, Clock, req

KEYS = sorted(ADAPTERS)
KEY = b"k" * 32
IST_OFFSET = timedelta(hours=5, minutes=30)

# (test name, adapter key) -> finding number. Each is a defect found by this suite; Task 6 fixes it and removes the entry.
FINDINGS: dict[tuple[str, str], int] = {}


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
    with pytest.raises(BrokerApiError, match="does not know|unknown status"):  # because of the status, not an unrelated missing field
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


@pytest.mark.parametrize("key", KEYS)
def test_an_order_athena_placed_is_listed_with_the_client_order_id_it_was_sent_with(key, tmp_path):
    p, broker, t = rig(key, tmp_path)
    cid = "ath-0123456789-abcdef"  # the id the desk makes: 21 characters, hyphens
    t.script.orders, t.script.place = p.orders_reply([]), p.place_reply()
    broker.place(ask(None), cid)
    sent = p.tag(t.of("place")[0])
    t.script.orders = p.orders_reply([p.order_row(tag=sent), p.order_row(order_id="7777", tag="placed-by-hand")])
    mine, other = broker.orders()
    assert mine.client_order_id == cid  # so that Desk.kill finds an order that filled while the switch was thrown
    assert other.client_order_id == "placed-by-hand"
    t.script.cancel = p.cancel_reply()
    assert broker.cancel(ORDER_ID).client_order_id == cid


def _unknown_cases(p):
    return {
        "a timeout": BrokerApiError("the request did not complete: ReadTimeout"),
        "a dropped connection": TimeoutError("timed out"),
        "a reply without an order id": p.place_reply_without_id(),
        "an HTTP 502 gateway page": p.server_error_reply("bad gateway"),
        "a 200 that is not JSON": (200, "<html>maintenance</html>"),
    }


@pytest.mark.parametrize("case", ["a timeout", "a dropped connection", "a reply without an order id", "an HTTP 502 gateway page", "a 200 that is not JSON"])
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
def test_an_unknown_send_survives_a_restart_over_the_same_ledger(key, tmp_path):
    p, broker, t = rig(key, tmp_path)
    t.script.orders, t.script.place = p.orders_reply([]), BrokerApiError("the request did not complete: ReadTimeout")
    with pytest.raises(BrokerApiError):
        broker.place(ask(None), "ath-0123456789-abcdef")
    p, again, t2 = rig(key, tmp_path)  # a new process: a new adapter, the same files
    t2.script.orders, t2.script.place = p.orders_reply([]), p.place_reply()
    assert list(again.unresolved()) == ["ath-0123456789-abcdef"]
    with pytest.raises(OutcomeUnknown):
        again.place(ask(None), "ath-0123456789-abcdef")
    with pytest.raises(OutcomeUnknown):
        again.place(ask(None), "ath-0123456789-ghijkl")
    assert t2.count("place") == 0


def test_an_icici_envelope_that_says_status_500_inside_an_http_200_stays_unknown(tmp_path):
    p, broker, t = rig("icici", tmp_path)
    t.script.orders, t.script.place = p.orders_reply([]), (200, {"Success": None, "Status": 500, "Error": "internal error"})
    with pytest.raises(BrokerApiError):
        broker.place(ask(None), "ath-0123456789-abcdef")
    assert list(broker.unresolved()) == ["ath-0123456789-abcdef"]


SETTLED = [key for key in KEYS if profile_of(key).REFUSAL_SETTLED]
UNSETTLED = [key for key in KEYS if not profile_of(key).REFUSAL_SETTLED]
MAPPING = [key for key in KEYS if profile_of(key).MAPS_SYMBOLS]


@pytest.mark.parametrize("key", UNSETTLED)
def test_a_refusal_whose_shape_the_documentation_does_not_settle_stays_unknown(key, tmp_path):
    """Fails closed on purpose: it is on the owner's list (is an HTTP 200 with status false a definite refusal?). A clear answer is not guessed to be one."""
    p, broker, t = rig(key, tmp_path)
    t.script.orders, t.script.place = p.orders_reply([]), [p.refusal_reply("insufficient funds"), p.place_reply()]
    with pytest.raises(BrokerApiError):
        broker.place(ask(None), "ath-0123456789-abcdef")
    assert list(broker.unresolved()) == ["ath-0123456789-abcdef"]
    with pytest.raises(OutcomeUnknown):
        broker.place(ask(None), "ath-0123456789-ghijkl")
    assert t.count("place") == 1


@pytest.mark.parametrize("key", SETTLED)
def test_a_retry_of_a_refused_client_order_id_sends_nothing_and_says_it_was_refused(key, tmp_path):
    p, broker, t = rig(key, tmp_path)
    t.script.orders, t.script.place = p.orders_reply([]), [p.refusal_reply("insufficient funds"), p.place_reply()]
    with pytest.raises(BrokerApiError):
        broker.place(ask(None), "ath-0123456789-abcdef")
    with pytest.raises(NotSent, match="already refused") as again:
        broker.place(ask(None), "ath-0123456789-abcdef")
    assert not isinstance(again.value, OutcomeUnknown) and "no answer was recorded" not in str(again.value)
    assert t.count("place") == 1 and broker.unresolved() == {}


@pytest.mark.parametrize("key", MAPPING)
def test_a_symbol_the_adapter_cannot_map_sends_nothing_and_leaves_nothing_unknown(key, tmp_path):
    from athena.brokers.model import OrderRequest

    p, broker, t = rig(key, tmp_path)
    t.script.orders, t.script.place = p.orders_reply([]), p.place_reply()
    with pytest.raises(NotSent):
        broker.place(OrderRequest("NOSUCH", "BUY", 5, 101.0, "NSE", reason="a contract test"), "ath-0123456789-abcdef")
    assert t.count("place") == 0 and broker.unresolved() == {}
    broker.place(ask(None), "ath-0123456789-ghijkl")  # an ordinary order is not blocked by it
    assert t.count("place") == 1


@pytest.mark.parametrize("key", SETTLED)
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


@pytest.mark.parametrize("key", KEYS)
def test_the_expired_token_help_reads_intact_and_still_hides_every_credential(key, tmp_path):
    p, broker, t = rig(key, tmp_path)
    t.script.funds = p.funds_reply(1.0)
    broker.funds()  # one good call: the headers the adapter really sends are now known to the scrubber
    t.script.funds = p.expired_reply(" ".join(p.secrets))
    with pytest.raises(BrokerApiError) as caught:
        broker.funds()
    text = str(caught.value)
    assert p.HELP in text, text  # "token" and "Bearer" are words, not secrets
    assert not any(c in text for c in (*p.secrets, *t.secrets_sent()) if len(c) >= 8)


@pytest.mark.parametrize("pad", [*range(376, 400, 2), *range(576, 600, 2)])  # the cut falls inside the credential for some of these, whatever the broker's envelope puts before the message
@pytest.mark.parametrize("key", KEYS)
def test_a_credential_cut_at_the_end_of_an_error_text_is_not_left_in_part(key, pad, tmp_path):
    p, broker, t = rig(key, tmp_path)
    t.script.funds = p.funds_reply(1.0)
    broker.funds()
    long_secrets = [c for c in (*p.secrets, *t.secrets_sent()) if len(c) >= 8]
    for reply in (p.refusal_reply("x" * pad + p.secrets[0]), (400, "y" * pad + p.secrets[0]), (200, "z" * pad + p.secrets[0])):
        t.script.funds = reply
        with pytest.raises(BrokerApiError) as caught:
            broker.funds()
        text = str(caught.value)
        assert not any(c[:8] in text for c in long_secrets), text[-60:]


@pytest.mark.parametrize("key", KEYS)
def test_an_http_4xx_on_place_is_a_refusal_whatever_the_body_says(key, tmp_path):
    """The base rule (HTTP semantics, not a per-broker documentation claim): a real HTTP 4xx answer means nothing was placed."""
    p, broker, t = rig(key, tmp_path)
    t.script.orders, t.script.place = p.orders_reply([]), (400, {"anything": "at all"})
    with pytest.raises(BrokerApiError) as refused:
        broker.place(ask(None), "ath-0123456789-abcdef")
    assert refused.value.status == 400 and broker.unresolved() == {}


def test_an_icici_envelope_that_says_status_400_inside_an_http_200_is_not_a_definite_refusal(tmp_path):
    p, broker, t = rig("icici", tmp_path)
    t.script.orders, t.script.place = p.orders_reply([]), (200, {"Success": None, "Status": 400, "Error": "bad request"})
    with pytest.raises(BrokerApiError) as caught:
        broker.place(ask(None), "ath-0123456789-abcdef")
    assert caught.value.status == 0 and list(broker.unresolved()) == ["ath-0123456789-abcdef"]
    with pytest.raises(OutcomeUnknown):
        broker.place(ask(None), "ath-0123456789-ghijkl")
    assert t.count("place") == 1


CREDENTIAL_CASES = ["funds refused", "funds expired", "funds gateway page", "holdings refused", "orders refused", "place refused", "place gateway page", "a 200 that is not JSON"]


def _failure(case, p, broker, t):
    """One way a call can fail with a broker's error text in it, the text echoing every credential back. Returns what was raised."""
    echo = " ".join(p.secrets) + " " + " ".join(t.secrets_sent())
    t.script.orders = p.orders_reply([])
    runs = {
        "funds refused": ("funds", lambda: broker.funds(), p.refusal_reply(echo)),
        "funds expired": ("funds", lambda: broker.funds(), p.expired_reply(echo)),
        "funds gateway page": ("funds", lambda: broker.funds(), p.server_error_reply(echo)),
        "holdings refused": ("holdings", lambda: broker.holdings(), p.refusal_reply(echo)),
        "orders refused": ("orders", lambda: broker.orders(), p.refusal_reply(echo)),
        "place refused": ("place", lambda: broker.place(ask(None), "ath-0123456789-abcdef"), p.refusal_reply(echo)),
        "place gateway page": ("place", lambda: broker.place(ask(None), "ath-0123456789-ghijkl"), p.server_error_reply(echo)),
        "a 200 that is not JSON": ("funds", lambda: broker.funds(), (200, f"<html>{echo}</html>")),
    }
    kind, run, reply = runs[case]
    setattr(t.script, kind, reply)
    with pytest.raises(Exception) as caught:  # noqa: PT011 - the text of whatever was raised is what is searched
        run()
    exc = caught.value
    return [str(exc), repr(exc), *map(str, exc.args), str(exc.__cause__), str(exc.__context__)]


@pytest.mark.parametrize("case", CREDENTIAL_CASES)
@pytest.mark.parametrize("key", KEYS)
def test_no_credential_appears_in_any_error_text(key, case, tmp_path):
    p, broker, t = rig(key, tmp_path)
    t.script.funds = p.funds_reply(1.0)
    broker.funds()  # one good call, so the headers the adapter really sends are known
    messages = _failure(case, p, broker, t)
    credentials = {c for c in (*p.secrets, *t.secrets_sent()) if len(c) >= 4}
    assert credentials
    assert sorted(c for c in credentials for m in messages if c in m) == []


@pytest.mark.parametrize("key", KEYS)
def test_no_credential_appears_in_the_adapters_repr(key, tmp_path):
    p, broker, t = rig(key, tmp_path)
    t.script.funds = p.funds_reply(1.0)
    broker.funds()
    assert not any(c in text for c in (*p.secrets, *t.secrets_sent()) if len(c) >= 4 for text in (repr(broker), str(broker)))


@pytest.mark.parametrize("key", KEYS)
def test_removing_a_credential_leaves_order_ids_and_amounts_readable(key, tmp_path):
    p, broker, t = rig(key, tmp_path)
    t.script.funds = p.refusal_reply(f"order {ORDER_ID} for Rs 7391.50 refused; your key {p.secrets[0]} is wrong")
    with pytest.raises(BrokerApiError) as caught:
        broker.funds()
    text = str(caught.value)
    assert ORDER_ID in text and "7391.50" in text and p.secrets[0] not in text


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


def _live_desk(broker, tmp_path, human=lambda phrase, summary: True, allow=("SBIN",)):
    clock = Clock()
    quote = lambda symbol, exchange: Price(100.0, 99.9, 100.1, "stream", 0.5)  # noqa: E731
    limits = safety.Limits(mode="live_delivery", broker=broker.name, allowlist=allow, daily_loss_enforcement="advisory")
    return Desk(broker, limits, quote, AuditLog(tmp_path / "audit.jsonl", clock, key=KEY), safety.Tokens(tmp_path / "tokens.json", clock), clock, tmp_path / "KILL", CHARGES,
                human=human, limits_pinned=lambda: True, calendar=TradingCalendar(frozenset()))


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
    asked = []
    desk = _live_desk(broker, tmp_path, human=lambda phrase, summary: asked.append((phrase, t.count("place"))) or True)
    view = desk.preview(req())
    assert view.ok, view.lines()
    order = desk.confirm(view.token)
    assert (order.order_id, order.status) == (ORDER_ID, "open")
    assert asked == [("BUY 5 SBIN 101.00", 0)]  # a person was asked once, to type this order, before anything was sent
    assert t.count("place") == 1
    assert desk.cancel(ORDER_ID).status == "cancelled"
    assert t.count("cancel") == 1
    events = [row["event"] for row in desk.audit.rows()]
    assert [e for e in events if e in ("preview", "placing", "placed", "cancelled")] == ["preview", "placing", "placed", "cancelled"]
    assert desk.audit.verify(KEY) == (True, None)


@pytest.mark.parametrize("key", KEYS)
def test_the_desk_stops_after_an_unknown_send_and_a_second_confirm_sends_nothing(key, tmp_path):
    p, broker, t = rig(key, tmp_path / "broker")
    t.script.funds, t.script.holdings, t.script.orders = p.funds_reply(100_000.0), p.holdings_reply(), p.orders_reply([])
    t.script.place = BrokerApiError("the request did not complete: ReadTimeout")
    desk = _live_desk(broker, tmp_path)
    with pytest.raises(BrokerError):
        desk.confirm(desk.preview(req()).token)
    assert (tmp_path / "SENDING").exists() and t.count("place") == 1  # the marker says the outcome is unknown
    t.script.place = p.place_reply()
    again = desk.preview(req())
    assert not again.ok and any("no unresolved send" in rule for rule, passed, _ in again.findings.items if not passed)
    with pytest.raises(Refused):
        desk.confirm(again.token)
    assert t.count("place") == 1


@pytest.mark.parametrize("key", MAPPING)
def test_the_desk_does_not_block_trading_after_a_symbol_the_adapter_cannot_map(key, tmp_path):
    p, broker, t = rig(key, tmp_path / "broker")
    t.script.funds, t.script.holdings, t.script.orders, t.script.place = p.funds_reply(100_000.0), p.holdings_reply(), p.orders_reply([]), p.place_reply()
    desk = _live_desk(broker, tmp_path, allow=("SBIN", "NOSUCH"))
    with pytest.raises(BrokerError):
        desk.confirm(desk.preview(req(symbol="NOSUCH")).token)
    assert not (tmp_path / "SENDING").exists() and broker.unresolved() == {} and t.count("place") == 0
    assert desk.confirm(desk.preview(req()).token).order_id == ORDER_ID
