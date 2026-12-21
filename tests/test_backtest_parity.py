"""The agent and the dashboard give the same numbers: one fake world is handed to a `DashboardService` (driven through the worker's `handle`),
to the `backtest` tool (through its `_world` seam) and to `python -m athena.backtest` (through its `factory`)."""
import importlib.util
import json
from pathlib import Path

from test_backtest_request import GOLDEN, GOLDEN_RULES, world

from athena.agent import t_backtest, tools
from athena.backtest import cli as backtest_cli
from athena.dashboard.service import DashboardService
from athena.dashboard.worker import handle
from athena.strategies.presets import PRESET_DATA

ROOT = Path(__file__).resolve().parents[1]
tools.load_all()
DATED = {"symbols": ["SBIN", "TCS"], "from": "2026-03-02", "to": "2026-09-01", "rule": "both", "preset": "golden_cross"}


def dashboard(fake):
    return DashboardService(None, None, None, backtest_world=fake)


def worker_result(fake, request):
    reply = handle(dashboard(fake), {"id": 1, "op": "backtest", **request})
    assert reply["ok"], reply
    return reply["result"]


def tool_answer(monkeypatch, fake, request):
    monkeypatch.setattr(t_backtest, "_world", lambda: fake)
    got = tools.call("backtest", request)
    assert got["ok"], got
    return got


def without_curves(result):
    """The report as `report_json(curves=False)` writes it: the worker always sends the curves, the tool only when asked."""
    return {
        **result,
        "symbols": [{**symbol, "panels": [{key: value for key, value in panel.items() if key != "curve"} for panel in symbol["panels"]]} for symbol in result["symbols"]],
    }


def load_golden_script():
    spec = importlib.util.spec_from_file_location("backtest_golden", ROOT / "scripts" / "backtest_golden.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_worker_and_the_tool_give_identical_numbers_for_the_same_request(monkeypatch):
    fake = world()
    from_worker = without_curves(worker_result(fake, DATED))
    answer = tool_answer(monkeypatch, fake, DATED)
    from_tool = {key: value for key, value in answer["data"].items() if key != "text"}
    assert from_worker == from_tool  # every summary, trade, table row and comparison row; `as_of` is the envelope's, outside the report
    assert len(from_tool["symbols"][0]["panels"]) == 3  # trend, persona and the preset
    assert len(from_tool["comparison"]) == 6  # two symbols, both built-in rules and the preset
    # with the curves asked for, the whole of the worker's reply is the tool's
    assert worker_result(fake, DATED) == {key: value for key, value in tool_answer(monkeypatch, fake, {**DATED, "curves": True})["data"].items() if key != "text"}
    # a request that names one preset and no rule: the same again
    only = {"symbols": ["SBIN"], "preset": "golden_cross"}
    assert without_curves(worker_result(fake, only)) == {key: value for key, value in tool_answer(monkeypatch, fake, only)["data"].items() if key != "text"}


def test_the_python_command_and_the_tool_print_the_same_text_for_one_symbol(monkeypatch, capsys):
    fake = world()
    args = ["SBIN", "--rule", "both", "--preset", "golden_cross"]
    assert backtest_cli.main(args, factory=lambda years=backtest_cli.BACKTEST_YEARS: fake) == 0
    printed = capsys.readouterr().out
    text = tool_answer(monkeypatch, fake, {"symbols": ["SBIN"], "rule": "both", "preset": "golden_cross"})["data"]["text"]
    assert printed.rstrip("\n") == text.rstrip("\n")


def test_a_preset_by_name_and_the_panels_tree_for_it_give_the_same_numbers(monkeypatch):
    fake = world()
    for name in ("golden_cross", "rsi_reversion"):
        tree = json.loads(json.dumps(PRESET_DATA[name]))  # as the page sends it: the tree, as JSON
        by_name = worker_result(fake, {"symbols": ["SBIN", "TCS"], "preset": name})
        by_tree = worker_result(fake, {"symbols": ["SBIN", "TCS"], "strategy": tree})
        assert by_name["symbols"] == by_tree["symbols"] and by_name["comparison"] == by_tree["comparison"], name
        via_tool = tool_answer(monkeypatch, fake, {"symbols": ["SBIN", "TCS"], "strategy": json.dumps(tree), "curves": True})["data"]
        assert via_tool["symbols"] == by_name["symbols"] and via_tool["comparison"] == by_name["comparison"], name


def test_no_dates_on_every_path_gives_the_pinned_numbers(monkeypatch, capsys):
    golden = load_golden_script()
    pinned = json.loads(GOLDEN.read_text(encoding="utf-8"))
    fake, _ = golden.fake_world()
    request = {"symbols": list(golden.SYMBOLS), **GOLDEN_RULES}
    answer = tool_answer(monkeypatch, fake, request)["data"]
    reply = worker_result(fake, request)
    for result in (reply, answer):
        for symbol in result["symbols"]:
            recorded = pinned["symbols"][symbol["symbol"]]
            assert [golden._clean(panel["summary"]) for panel in symbol["panels"]] == [run["summary"] for run in recorded["runs"]], symbol["symbol"]
            assert [[golden._clean(trade) for trade in panel["trades"]] for panel in symbol["panels"]] == [run["trades"] for run in recorded["runs"]]
            assert [panel["blinded_identical"] for panel in symbol["panels"]] == [run["blinded_identical"] for run in recorded["runs"]]
    for symbol in reply["symbols"]:  # the worker's curves: the first and last ten points are the pinned ones
        recorded = pinned["symbols"][symbol["symbol"]]
        for panel, run in zip(symbol["panels"], recorded["runs"]):
            assert golden._clean(panel["curve"]["strategy"][:10]) == [point[1] for point in run["curve_first"]]
            assert golden._clean(panel["curve"]["strategy"][-10:]) == [point[1] for point in run["curve_last"]]
            assert golden._clean(panel["curve"]["buy_and_hold"][:10]) == [point[2] for point in run["curve_first"]]
    # one symbol: the text of the tool and of the command is the pinned text
    first = next(iter(golden.SYMBOLS))
    one = tool_answer(monkeypatch, fake, {"symbols": [first], **GOLDEN_RULES})["data"]["text"]
    assert one.rstrip("\n") == pinned["symbols"][first]["text"].rstrip("\n")
    assert backtest_cli.main([first, "--rule", "both", "--preset", "golden_cross"], factory=lambda years=backtest_cli.BACKTEST_YEARS: fake) == 0
    assert capsys.readouterr().out.rstrip("\n") == pinned["symbols"][first]["text"].rstrip("\n")
