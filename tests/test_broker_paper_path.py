"""The paper path never reaches a live adapter's orders (decision BR2 of the broker verification plan).

In paper mode the desk uses `PaperBroker`; a live adapter is reached only by the read-only `brokers_portfolio` tool (funds and holdings)
and by `python -m athena.brokers check --broker KEY` run by a person. Everything here is a fake: no desk is built over the owner's
folders, no settings file is read, no broker is logged in to.
"""
from __future__ import annotations

import pytest

from athena.agent import t_trade, tools
from athena.brokers import cli, live, safety
from athena.brokers.live import ADAPTERS
from broker_fakes import Script, fake_broker, profile_of, transport_of

tools.load_all()


class Stub:
    def __init__(self, *args, **kwargs):
        self.args, self.kwargs = args, kwargs
        self.live = False


@pytest.mark.parametrize("key", sorted(ADAPTERS))
def test_paper_mode_never_builds_a_live_adapter_whatever_broker_is_set(key, monkeypatch):
    def never(*args, **kwargs):
        raise AssertionError("a live adapter was built in paper mode")

    built = {}

    class FakeDesk(Stub):
        def __init__(self, broker, limits, *rest, **kwargs):
            super().__init__(broker, limits, *rest, **kwargs)
            built["broker"], built["limits"] = broker, limits

    monkeypatch.setattr(live, "build", never)
    monkeypatch.setattr(safety, "load_limits", lambda: safety.Limits(mode="paper", broker=key))
    monkeypatch.setattr(safety, "load_holidays", lambda: None)
    monkeypatch.setattr(cli.human, "audit_key", lambda *a, **k: None)  # the real one may create a key file
    monkeypatch.setattr(cli, "PaperBroker", Stub)  # the real one reads the paper book under .athena
    monkeypatch.setattr(cli, "Desk", FakeDesk)
    desk, broker = cli._desk()
    assert isinstance(broker, Stub) and broker.live is False
    assert built["broker"] is broker and built["limits"].mode == "paper" and built["limits"].broker == key
    assert desk.args[1] is built["limits"]


class OnlyReads:
    """An adapter whose funds and holdings answer and whose every other call raises, recording what was asked."""

    live = True
    name = "zerodha"

    def __init__(self):
        self.touched = []

    def funds(self):
        from athena.brokers.model import Funds

        self.touched.append("funds")
        return Funds(cash=1000.0, reserved=0.0)

    def holdings(self):
        self.touched.append("holdings")
        return []

    def __getattr__(self, attribute):  # only reached for what the class does not have: place, cancel, orders, kill ...
        def refuse(*args, **kwargs):
            self.touched.append(attribute)
            raise AssertionError(f"{attribute} was called on a live adapter from the paper path")

        return refuse


class PaperBook:
    live = False

    def funds(self):
        from athena.brokers.model import Funds

        return Funds(cash=50000.0, reserved=0.0)

    def holdings(self):
        return []


def test_brokers_portfolio_reads_only_funds_and_holdings_of_the_live_adapter(monkeypatch, tmp_path):
    adapter = OnlyReads()
    monkeypatch.setattr(t_trade, "_limits", lambda: safety.Limits(mode="paper", broker="zerodha"))
    monkeypatch.setattr(t_trade, "_build_live", lambda name: adapter)
    monkeypatch.setattr(t_trade, "_paper_broker", lambda: PaperBook())
    monkeypatch.setattr(t_trade, "_screen_rows", lambda: [])
    monkeypatch.setattr(t_trade, "_desk", lambda: pytest.fail("a desk was built for the portfolio read"))
    monkeypatch.setattr(t_trade, "RECORD_DIR", tmp_path / "records")  # the login record is written here, not under .athena
    monkeypatch.setattr(t_trade, "_settings_mtime", lambda: 1)
    monkeypatch.setattr(t_trade, "_LIVE", {})
    got = tools.call("brokers_portfolio", {})
    assert got["ok"] is True and got["data"]["broker"]["funds"]["cash"] == 1000.0
    assert adapter.touched == ["funds", "holdings"]  # no place, cancel, orders or anything else


@pytest.mark.parametrize("key", sorted(ADAPTERS))
def test_check_logs_in_and_reads_funds_and_places_nothing(key, monkeypatch, tmp_path, capsys):
    profile = profile_of(key)
    broker = fake_broker(key, Script(funds=profile.funds_reply(9000.0)), tmp_path)
    asked = []
    monkeypatch.setattr(live, "build", lambda name, **kw: asked.append(name) or broker)
    monkeypatch.setattr(cli, "_desk", lambda: pytest.fail("`check --broker` builds no desk"))
    assert cli.main(["check", "--broker", key]) == 0
    assert asked == [key]
    assert [call.kind for call in transport_of(broker).calls] == ["funds"]  # one read of the funds and nothing else
    shown = capsys.readouterr().out
    assert "available Rs 9,000.00" in shown
    assert not any(secret in shown for secret in profile.secrets)
    assert broker.unresolved() == {}


def test_a_test_that_forgot_a_fake_cannot_reach_a_real_broker_road():
    """The guard in conftest.py: an adapter built with no transport, and every download and login, fail the test instead of going out."""
    from athena.brokers import angel_login
    from athena.brokers.live import angelone, base, icici, upstox
    from athena.brokers.live.zerodha import ZerodhaBroker

    roads = (
        lambda: ZerodhaBroker({"KITE_API_KEY": "a-made-up-key", "KITE_ACCESS_TOKEN": "a-made-up-token"}).funds(),  # no transport given: the real HTTP call
        lambda: base.requests_transport("GET", "https://example.invalid/"),
        lambda: angelone._fetch_master(),
        lambda: upstox._download_instruments("NSE"),
        lambda: icici._fetch_master_bytes(),
    )
    try:
        import SmartApi  # noqa: F401

        roads += (lambda: angel_login.login("a", "b", "c", "d", totp=lambda secret: "000000"),)  # no `connect` given: the SDK's own class
    except ImportError:
        pass
    for road in roads:
        with pytest.raises(pytest.fail.Exception, match="real broker road|owner's own"):
            road()


def test_the_guard_also_closes_the_token_exchanges_the_login_helpers_and_the_default_ledger_folder():
    import requests

    from athena.brokers.live import icici, upstox
    from athena.brokers.live.zerodha import ZerodhaBroker

    roads = (
        lambda: icici.exchange_api_session("a-made-up-key", "a-made-up-session"),  # no transport given
        lambda: upstox.exchange_auth_code("a-made-up-key", "a-made-up-secret", "a-code", "http://127.0.0.1/"),
        lambda: requests.post("https://kite.zerodha.com/api/login", data={"user_id": "made-up"}, timeout=1),  # what the Kite login helper uses
        lambda: requests.get("https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz", timeout=1),
        lambda: ZerodhaBroker({"KITE_API_KEY": "a-made-up-key", "KITE_ACCESS_TOKEN": "a-made-up-token"}, lambda *a, **k: (200, {})),  # no ledger_dir: the owner's own folder
    )
    for road in roads:
        with pytest.raises(pytest.fail.Exception, match="real broker|owner's own"):
            road()
