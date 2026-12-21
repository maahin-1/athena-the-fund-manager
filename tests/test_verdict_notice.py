"""The "not investment advice" notice: wherever a rating leaves the Python side, and in the two repository notices."""
from __future__ import annotations

import json
from datetime import date, datetime, timezone
from pathlib import Path

from athena.agent import cli, envelope, tools
from athena.agent import mcp as mcp_server
from athena.dashboard import verdict_panel
from athena.verdicts import cli as verdicts_cli
from test_agent_research import _fake_fundamentals, _fake_valuation, _row, world  # noqa: F401 - ``world`` is a fixture

tools.load_all()

VERDICT = (
    "Software-generated rating from public data, not investment advice or a recommendation. "
    "Not shown to beat simple baselines. Check the figures yourself; any trade is your decision."
)
FIELD = "Software-generated rating from public data, not investment advice or a recommendation; not shown to beat simple baselines."
ROOT = Path(__file__).resolve().parents[1]


def _stored() -> dict:
    return {
        "symbol": "SBIN", "made_at": datetime(2026, 12, 1, 9, 30, tzinfo=timezone.utc), "data_as_of": date(2026, 11, 30),
        "payload": {
            "verdict": {"verdict": "Buy", "conviction": 10, "calibration": "uncalibrated", "raw_conviction": 30, "key_risks": []},
            "why": "asked", "specialists": {}, "skipped": {},
        },
    }


def test_a_printed_verdict_carries_the_notice_under_the_rating():
    lines = verdicts_cli.describe(_stored()).splitlines()
    assert lines[0].startswith("SBIN: Buy") and lines[1].strip() == VERDICT


def test_the_verdict_list_carries_the_notice(monkeypatch, capsys):
    class Runner:
        def __init__(self, *args: object) -> None:
            pass

        def status(self, symbol: str) -> dict:
            return {"verdict": _stored(), "inputs": {"fresh": True}, "reasons": []}

    class Store:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc: object) -> None:
            return None

        def verdict_symbols(self) -> list[str]:
            return ["SBIN"]

    monkeypatch.setattr(verdicts_cli, "VerdictRunner", Runner)
    monkeypatch.setattr(verdicts_cli, "Warehouse", Store)
    assert verdicts_cli.main(["--list"]) == 0
    assert VERDICT in capsys.readouterr().out


def test_the_verdict_tool_has_the_disclaimer_field_and_leaves_the_stored_verdict_alone(world):
    world.verdicts["SBIN"] = _row()
    got = tools.call("verdict", {"symbol": "SBIN"})
    assert got["disclaimer"] == FIELD
    assert "disclaimer" not in got["data"] and world.verdicts["SBIN"] == _row()
    assert json.loads(envelope.dumps(got))["disclaimer"] == FIELD  # the text the MCP server sends


def test_a_failed_verdict_has_no_disclaimer(world):
    assert "disclaimer" not in tools.call("verdict", {"symbol": "SBIN"})


def test_the_research_tool_has_the_disclaimer(world, monkeypatch):
    _fake_fundamentals(monkeypatch, world)
    _fake_valuation(monkeypatch, world)
    world.verdicts["SBIN"] = _row()
    assert tools.call("research", {"symbol": "SBIN"})["disclaimer"] == FIELD


def test_the_analyse_tool_has_the_disclaimer(world, monkeypatch):
    monkeypatch.setattr("athena.cli.main", lambda argv: print("Verdict: Buy") or 0)
    assert tools.call("analyse", {"symbol": "SBIN"})["disclaimer"] == FIELD


def test_the_backtest_tool_has_the_disclaimer(monkeypatch):
    from athena.agent import t_backtest
    from test_backtest_request import world as backtest_world

    monkeypatch.setattr(t_backtest, "_world", backtest_world)
    assert tools.call("backtest", {"symbols": ["SBIN"]})["disclaimer"] == FIELD


def test_the_text_form_keeps_the_disclaimer(world):
    world.verdicts["SBIN"] = _row()
    assert cli.render_text(tools.call("verdict", {"symbol": "SBIN"})).splitlines()[-1] == FIELD
    assert cli.render_text({**envelope.ok({"text": "report"}), "disclaimer": FIELD}) == f"report\n{FIELD}"


def test_the_readme_has_the_disclaimer_and_points_to_the_third_party_notice():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    section = readme.split("\n## Disclaimer\n", 1)[1].split("\n## ", 1)[0]
    assert "not investment advice" in section and "research software" in section
    assert "(NOTICE)" in readme


def test_the_notice_file_gives_the_chart_library_attribution_and_link():
    notice = (ROOT / "NOTICE").read_text(encoding="utf-8")
    assert "TradingView Lightweight Charts" in notice and "https://www.tradingview.com/" in notice


class _Screen:
    """A stand-in for ``streamlit``: keeps what is written, in order, and presses no button."""

    def __init__(self) -> None:
        self.shown: list[tuple[str, str]] = []

    def __getattr__(self, name: str):
        def call(*args: object, **kwargs: object) -> bool:
            self.shown.append((name, str(args[0]) if args else ""))
            return False

        return call


def test_the_streamlit_market_screen_shows_the_notice_under_the_headline(monkeypatch):
    screen = _Screen()
    monkeypatch.setattr(verdict_panel, "st", screen)

    class Runner:
        def status(self, symbol: str) -> dict:
            return {"verdict": {**_stored(), "made_at": datetime(2026, 12, 1, tzinfo=timezone.utc)}, "reasons": []}

    verdict_panel.render_verdict(Runner(), "SBIN")
    headline = screen.shown.index(("write", "**Buy, conviction 10 of 100 (uncalibrated)**"))
    assert screen.shown[headline + 1] == ("caption", VERDICT)


def test_a_coding_agent_is_told_to_pass_the_disclaimer_on():
    skill = (ROOT / ".agents" / "skills" / "athena-operate" / "SKILL.md").read_text(encoding="utf-8")
    for text in (mcp_server.INSTRUCTIONS, skill):
        assert "`disclaimer`" in text and "pass it on with any rating" in text
