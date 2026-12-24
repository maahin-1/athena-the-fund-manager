"""The backtest, strategies, jobs and dashboard tools.

Nothing here starts a real process, fetches prices or reads the real jobs file or stores.
The wrapped backtest ``main``, ``subprocess.Popen``, the dashboard probe, the port check,
the process lookup and the process kill are fakes that record what they were asked and
answer from the test's own state. The tests that check the Windows and POSIX commands
replace ``subprocess.run`` and ``os.kill`` with recorders. One test opens a loopback
server on a free port to try the real probe and port check against something that is not Athena.
"""
from __future__ import annotations

import json
import re
import sys
import threading
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from bar_factory import make_bars
from test_backtest_request import SWING, wiggly
from test_backtest_request import world as backtest_world

from athena.agent import cli, envelope, paths, schema, t_backtest, t_dashboard, t_jobs, t_status, tools
from athena.contracts import AthenaError
from athena.llm import acks, store
from athena.llm import router as routing
from athena.llm.agent_client import AGENTS, RunResult
from athena.llm.store import ModelSettings
from athena.strategies import saved
from athena.strategies.parse import parse_strategy
from athena.strategies.presets import PRESETS

tools.load_all()


class FakePopen:
    """Records how it was started; never starts anything."""

    started: list["FakePopen"] = []
    pid = 4321

    def __init__(self, command, **kwargs) -> None:
        self.command = list(command)
        self.kwargs = kwargs
        self.terminated = False
        FakePopen.started.append(self)

    def terminate(self) -> None:
        self.terminated = True


class Dash:
    """What the dashboard fakes answer, and what they were asked."""

    def __init__(self) -> None:
        self.up = False
        self.taken = False
        self.images: dict[int, str | None] = {}
        self.killed: list[int] = []
        self.probed: list[int] = []
        self.looked_up: list[int] = []


@pytest.fixture
def dash(monkeypatch) -> Dash:
    state = Dash()
    FakePopen.started = []
    monkeypatch.setattr(t_dashboard.subprocess, "Popen", FakePopen)

    def probe(port: int) -> bool:
        state.probed.append(port)
        return state.up

    def image(pid: int):
        state.looked_up.append(pid)
        return state.images.get(pid)

    def terminate(pid: int) -> None:
        state.killed.append(pid)

    monkeypatch.setattr(t_status, "_probe_dashboard", probe)
    monkeypatch.setattr(t_dashboard, "_port_taken", lambda port: state.taken)
    monkeypatch.setattr(t_dashboard, "_image_name", image)
    monkeypatch.setattr(t_dashboard, "_terminate", terminate)
    return state


def _build(root: Path) -> Path:
    binary = t_dashboard.binary_path(root)
    binary.parent.mkdir(parents=True)
    binary.write_bytes(b"")
    return binary


def _pid_file(root: Path, pid: int = 777, port: int = 8700) -> Path:
    path = root / t_dashboard.PID_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"pid": pid, "port": port, "started": "2026-12-18T09:00:00+00:00"}), encoding="utf-8")
    return path


# ---- registry ----------------------------------------------------------------------------------

def test_tools_are_registered_with_the_right_flags():
    registry = tools.REGISTRY
    for name in ("strategies_list", "strategies_show", "jobs_list", "dashboard_status"):
        assert registry[name].read_only, name
    for name in ("backtest", "dashboard_start", "dashboard_stop"):
        assert not registry[name].read_only, name
    assert "refreshes reference data" in registry["backtest"].summary
    assert registry["dashboard_start"].cli_path == ["dashboard", "start"]
    assert registry["strategies_show"].cli_path == ["strategies", "show"]
    assert registry["jobs_list"].cli_path == ["jobs", "list"]
    start = {p.name: p for p in registry["dashboard_start"].params}
    assert start["fake"].kind is bool and not start["fake"].required
    assert start["port"].default == 8700


# ---- backtest ----------------------------------------------------------------------------------

@pytest.fixture
def fake_world(monkeypatch):
    """The tool's `_world` seam replaced by a synthetic world (SBIN 700 bars, TCS 450); records how often it was built and what was asked of it."""
    seen: dict = {"built": 0, "calls": []}

    def build():
        seen["built"] += 1
        return backtest_world(calls=seen["calls"])

    monkeypatch.setattr(t_backtest, "_world", build)
    return seen


def run_tool(args):
    return tools.call("backtest", args)


def test_backtest_takes_several_symbols_and_a_date_range(fake_world, capsys):
    got = run_tool({"symbols": [" sbin ", "TCS"], "from": "2026-03-02", "to": "2026-09-01", "rule": "trend"})
    assert got["ok"] is True, got
    data = got["data"]
    assert data["request"]["symbols"] == ["SBIN", "TCS"] and data["request"]["from"] == "2026-03-02" and data["request"]["to"] == "2026-09-01"
    assert [s["identifier"] for s in data["symbols"]] == ["SBIN", "TCS"] and all(s["ok"] for s in data["symbols"])
    assert data["symbols"][0]["window"]["from"] >= "2026-03-02" and data["symbols"][0]["window"]["to"] <= "2026-09-01"
    assert [panel["rule"] for panel in data["symbols"][0]["panels"]] == ["trend"]
    assert data["comparison"] and "Comparison" in data["text"]
    assert ("fetch_since", "SBIN") == fake_world["calls"][0][:2]  # a dated request fetches from a date, not the long history
    assert capsys.readouterr().out == ""  # nothing the library printed reaches stdout
    assert all("curve" not in panel for symbol in data["symbols"] for panel in symbol["panels"])  # curves are off unless asked for
    with_curves = run_tool({"symbols": "SBIN", "rule": "trend", "curves": True})
    assert "curve" in with_curves["data"]["symbols"][0]["panels"][0]


def test_backtest_null_options_are_absent(fake_world):
    got = run_tool({"symbols": ["SBIN"], "from": None, "to": "", "rule": None, "preset": None, "strategy": None, "saved": None, "curves": None})
    assert got["ok"] is True, got
    request = got["data"]["request"]
    assert (request["from"], request["to"], request["rule"], request["presets"], request["strategies"], request["saved"]) == (None, None, None, [], [], [])
    assert [panel["rule"] for panel in got["data"]["symbols"][0]["panels"]] == ["trend", "persona"]  # the built-in rules, as always
    assert fake_world["calls"][0][0] == "fetch_bars"  # no dates: today's long fetch


def test_old_symbol_and_years_arguments_are_named_as_unknown_with_the_new_names(fake_world):
    for args in ({"symbol": "SBIN"}, {"symbols": ["SBIN"], "years": 5}, {"symbol": "SBIN", "years": 5}):
        got = schema.unknown_arguments("backtest", args)
        assert got is not None and got["ok"] is False and "unknown argument(s)" in got["error"], args
        assert "symbols, from, to, rule, preset, strategy, saved, curves" in got["hint"]
    assert schema.unknown_arguments("backtest", {"symbol": "SBIN", "years": 5})["error"].endswith("symbol, years")
    assert schema.unknown_arguments("backtest", {"symbols": ["SBIN"], "from": "2020-01-01", "curves": True}) is None
    # and a call that reaches the tool itself with them is refused the same way, never run with a default
    for args in ({"symbol": "SBIN"}, {"symbols": ["SBIN"], "years": 5}):
        got = run_tool(args)
        assert got["ok"] is False and "symbols" in (got["error"] + got["hint"]), args
    assert fake_world["built"] == 0


def test_backtest_strategy_text_and_file_rules_are_unchanged(fake_world, tmp_path, monkeypatch):
    # JSON text is accepted wherever the root is
    monkeypatch.setattr(paths, "ROOT", tmp_path / "root")
    text = json.dumps(SWING)
    got = run_tool({"symbols": ["SBIN"], "strategy": text})
    assert got["ok"] is True and got["data"]["request"]["strategies"] == ["swing"]
    assert [panel["rule"] for panel in got["data"]["symbols"][0]["panels"]] == ["swing"]  # that strategy alone
    # a file inside the root is read where it is, and left alone; a path is relative to the root
    monkeypatch.setattr(paths, "ROOT", tmp_path)
    spec = tmp_path / "strategies" / "mine.json"
    spec.parent.mkdir()
    spec.write_text(text, encoding="utf-8")
    assert run_tool({"symbols": ["SBIN"], "strategy": str(spec)})["ok"] is True
    assert run_tool({"symbols": ["SBIN"], "strategy": "strategies/../strategies/mine.json"})["ok"] is True
    assert spec.exists()
    # a file outside the root is refused, without saying anything about what is in it, and nothing runs
    outside = tmp_path.parent / (tmp_path.name + "-outside")
    outside.mkdir()
    (outside / "secret.json").write_text('{"token": "x"}', encoding="utf-8")
    built = fake_world["built"]
    for path in (outside / "secret.json", "../" + outside.name + "/secret.json", outside / "missing.json"):
        got = run_tool({"symbols": ["SBIN"], "strategy": str(path)})
        assert got["ok"] is False and "inside the Athena folder" in got["error"], path
        assert "secret" not in got["error"]
    assert fake_world["built"] == built  # the world was never built
    # text that is not JSON says where, not what
    bad = run_tool({"symbols": ["SBIN"], "strategy": '{"entry": '})
    assert bad["ok"] is False and "not valid JSON" in bad["error"]


def test_backtest_does_not_echo_the_contents_of_a_bad_strategy(fake_world, tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "ROOT", tmp_path)
    spec = tmp_path / "mine.json"
    spec.write_text(json.dumps({**SWING, "PRIVATE_WORD": 1}), encoding="utf-8")
    got = run_tool({"symbols": ["SBIN"], "strategy": str(spec)})
    assert got["ok"] is False and "PRIVATE_WORD" not in json.dumps(got)
    assert got["error"], got  # what is wrong is still said
    bad_text = run_tool({"symbols": ["SBIN"], "strategy": '{"entry": PRIVATE_WORD'})
    assert bad_text["ok"] is False and "PRIVATE_WORD" not in json.dumps(bad_text) and "line 1 column" in bad_text["error"]
    assert fake_world["built"] == 0


def test_backtest_refuses_bad_arguments_without_running(fake_world):
    for args in (
        {"symbols": ["SBIN"], "rule": "random"},
        {"symbols": ["SBIN"], "preset": "nope"},
        {"symbols": ["SBIN"], "from": "yesterday"},
        {"symbols": ["SBIN"], "from": "2024-02-01", "to": "2024-01-01"},
        {"symbols": ["SBIN"], "strategy": '{"entry": '},
        {"symbols": ["not a symbol!"]},
        {"symbols": [f"S{n}" for n in range(11)]},
        {"symbols": []},
        {},
        {"symbols": ["SBIN"], "saved": "my strategy"},  # no such saved strategy
    ):
        got = run_tool(args)
        assert got["ok"] is False, args
    assert fake_world["built"] == 0


def test_backtest_error_text_hides_every_secret_shape(monkeypatch):
    monkeypatch.setattr(tools, "read_setting", lambda name, *a, **k: "sk-test-1234567890" if name == "NVIDIA_API_KEY" else "")
    monkeypatch.setattr(tools, "_secret_cache", None)

    def on_athena_error(symbol):
        raise AthenaError("refused: Bearer TOK12345 https://u:p@h.io/x token=abc123 sk-test-1234567890")

    def on_value_error(symbol):
        raise ValueError("failed with password=hunter22 and sk-test-1234567890")

    def on_library_error(symbol):
        raise RuntimeError("password=hunter22 sk-test-1234567890")

    for fetch in (on_athena_error, on_value_error, on_library_error):
        monkeypatch.setattr(t_backtest, "_world", lambda fetch=fetch: replace(backtest_world(), fetch_bars=fetch))
        got = run_tool({"symbols": ["SBIN"]})
        assert got["ok"] is False
        for leaked in ("TOK12345", "u:p@", "abc123", "hunter22", "sk-test-1234567890"):
            assert leaked not in json.dumps(got), (fetch.__name__, leaked)


def test_a_failure_building_the_world_names_only_its_class(monkeypatch):
    errors = [
        ConnectionError("HTTPSConnectionPool(host='h.example', port=443): Max retries exceeded url: /private/path"),
        FileNotFoundError(2, "No such file", "D:/owner/secret/path"),
        ValueError("pandas said: PRIVATE-WORD"),
        PermissionError(13, "denied", "C:/Users/owner/.athena/x.duckdb"),
    ]
    for error in errors:
        def build(error=error):
            raise error

        monkeypatch.setattr(t_backtest, "_world", build)
        got = run_tool({"symbols": ["SBIN"]})
        assert got["ok"] is False and type(error).__name__ in got["error"], got
        for leaked in ("h.example", "private", "owner", "PRIVATE-WORD", "secret", ".duckdb", "Max retries"):
            assert leaked not in json.dumps(got), (type(error).__name__, leaked)

    def project_error():
        raise AthenaError("the NSE holiday list is empty")

    monkeypatch.setattr(t_backtest, "_world", project_error)
    assert "holiday list" in run_tool({"symbols": ["SBIN"]})["error"]  # the project's own sentences are written to be shown


def test_curves_means_true_only_when_it_is_true(fake_world):
    assert "curve" not in run_tool({"symbols": ["SBIN"], "rule": "trend", "curves": "false"})["data"]["symbols"][0]["panels"][0]


def test_backtest_answer_carries_the_disclaimer_and_the_text(fake_world):
    got = run_tool({"symbols": ["SBIN"]})
    assert got["ok"] is True
    assert got["disclaimer"] and "not financial advice" in got["data"]["disclaimer"]
    text = got["data"]["text"]
    assert "SBIN" in text and "not financial advice" in text
    assert json.loads(envelope.dumps(got))["data"]["text"] == text  # strict JSON all the way down


def test_backtest_partial_failure_is_ok_and_names_the_failed_symbol(monkeypatch):
    short = {"SBIN": make_bars(wiggly(700), symbol="SBIN"), "TCS": make_bars(wiggly(100, base=300.0), symbol="TCS")}
    monkeypatch.setattr(t_backtest, "_world", lambda: backtest_world(short))
    got = run_tool({"symbols": ["SBIN", "TCS"]})
    assert got["ok"] is True, got  # one ran: the failure is inside the report (BT9)
    ran, failed = got["data"]["symbols"]
    assert ran["ok"] is True and failed["ok"] is False and failed["symbol"] == "TCS" and failed["error"]
    assert "TCS" in got["data"]["text"] and failed["error"] in got["data"]["text"]
    only = run_tool({"symbols": ["TCS"]})  # every symbol failing is a failed call, with the reason of each
    assert only["ok"] is False and "TCS" in only["error"] and failed["error"] in only["error"]


def test_backtest_stops_starting_symbols_after_its_deadline(monkeypatch):
    histories = {name: make_bars(wiggly(700), symbol=name) for name in ("SBIN", "TCS", "SBILIFE")}
    clock = [1000.0]

    def slow(world):
        def fetch(symbol):  # each symbol takes 200 s of the fake clock
            clock[0] += 200
            return world.fetch_bars(symbol)

        return replace(world, fetch_bars=fetch)

    monkeypatch.setattr(t_backtest, "_now", lambda: clock[0])
    monkeypatch.setattr(t_backtest, "_world", lambda: slow(backtest_world(histories)))
    assert t_backtest.TOOL_DEADLINE_SECONDS == 480
    got = run_tool({"symbols": ["SBIN", "TCS", "SBILIFE"]})
    assert got["ok"] is True, got
    assert [s["symbol"] for s in got["data"]["symbols"]] == ["SBIN", "TCS"]  # the second started at 200 s and ends at 400 s; a third would end at 600 s, after the 480 s limit
    assert got["data"]["not_run"] == ["SBILIFE"] and "SBILIFE" in got["data"]["text"] and "Not run" in got["data"]["text"]


def test_the_card_line_names_the_symbols_the_dates_and_the_time():
    line = t_backtest.backtest_card_line({"symbols": ["sbin", "TCS"], "from": "2019-01-01", "to": "2023-12-31"})
    assert "SBIN" in line and "TCS" in line and "2019-01-01" in line and "2023-12-31" in line and "about a minute per symbol" in line
    undated = t_backtest.backtest_card_line({"symbols": ["SBIN"]})
    assert "SBIN" in undated and "about a minute per symbol" in undated and "2019" not in undated
    assert "from 2020-05-01" in t_backtest.backtest_card_line({"symbols": "SBIN", "from": "2020-05-01"})
    assert isinstance(t_backtest.backtest_card_line({"symbols": 5, "from": ["x"]}), str)  # a card is never refused for a bad argument: the call is
    assert isinstance(t_backtest.backtest_card_line({}), str)


# ---- strategies --------------------------------------------------------------------------------

def test_strategies_list_names_presets():
    got = tools.call("strategies_list", {})
    assert got["ok"] is True
    assert [row["name"] for row in got["data"]] == list(PRESETS)
    assert all(row["title"] and row["description"].startswith("Buy when") for row in got["data"])


def test_strategies_show_gives_the_definition_and_refuses_unknown_names():
    got = tools.call("strategies_show", {"name": "golden_cross"})
    assert got["ok"] is True
    assert got["data"]["title"] == "Golden cross"
    assert got["data"]["spec"]["entry"]["op"] == "crosses_above"
    bad = tools.call("strategies_show", {"name": "nope"})
    assert bad["ok"] is False and "golden_cross" in bad["hint"]
    assert tools.call("strategies_show", {})["ok"] is False


@pytest.fixture
def lists(tmp_path, monkeypatch):
    """The shared saved-strategies document, moved to a temporary folder."""
    path = tmp_path / "lists" / "strategies.json"
    monkeypatch.setattr(saved, "SAVED_PATH", path)
    return path


def put_doc(path, *entries):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"version": 1, "strategies": list(entries)}), encoding="utf-8")


def test_strategies_list_shows_presets_and_saved_with_their_kind(lists):
    put_doc(
        lists,
        {"name": "Agent swing", "form": {}, "tree": SWING, "description": "Buy when ...", "source": "agent"},
        {"name": "Typed only", "form": {"entry": "close > 1", "exit": "close < 1"}},
    )
    got = tools.call("strategies_list", {})
    assert got["ok"] is True
    rows = got["data"]
    assert [row["name"] for row in rows if row["kind"] == "preset"] == list(PRESETS) and all(row["runnable"] for row in rows if row["kind"] == "preset")
    mine = {row["name"]: row for row in rows if row["kind"] == "saved"}
    assert list(mine) == ["Agent swing", "Typed only"]
    assert mine["Agent swing"]["runnable"] is True and mine["Agent swing"]["description"] == "Buy when ..."
    assert mine["Typed only"]["runnable"] is False and "panel" in mine["Typed only"]["description"]
    lists.write_text('{"version": 1, "strategies": [oops', encoding="utf-8")  # a damaged document: the presets still list, with the problem said
    damaged = tools.call("strategies_list", {})
    assert [row["kind"] for row in damaged["data"]] == ["preset"] * len(PRESETS) and damaged["note"] and "oops" not in json.dumps(damaged)


def test_a_strategy_file_in_a_private_folder_or_of_an_environment_name_is_refused_alike(fake_world, lists, tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "ROOT", tmp_path)
    for folder in (".athena", "logs", "sub/.athena/x", "sub/logs"):
        (tmp_path / folder).mkdir(parents=True, exist_ok=True)
    for name in (".athena/mine.json", "logs/mine.json", "sub/.athena/x/mine.json", "sub/logs/mine.json"):
        (tmp_path / name).write_text(json.dumps(SWING), encoding="utf-8")
    # names only: nothing is created for the environment-type ones, the refusal comes before any read
    names = [".athena/mine.json", "logs/mine.json", "sub/.athena/x/mine.json", "sub/logs/mine.json", ".athena/none.json", "logs/none.json",
             ".env", "settings.env", ".envrc", ".env.local", "sub/.env.production"]
    answers = set()
    for name in names:
        for tool, args in (("backtest", {"symbols": ["SBIN"], "strategy": name}), ("strategies_save", {"name": "Mine", "strategy": name})):
            got = tools.call(tool, args)
            assert got["ok"] is False and "private" in got["error"], (tool, name)
            answers.add(got["error"])
    assert len(answers) == 1  # present or not, the same words
    assert fake_world["built"] == 0 and not lists.exists()
    (tmp_path / "ok.json").write_text(json.dumps(SWING), encoding="utf-8")
    assert tools.call("backtest", {"symbols": ["SBIN"], "strategy": "ok.json"})["ok"] is True


def test_strategies_show_finds_a_saved_strategy(lists):
    put_doc(lists, {"name": "Agent swing", "form": {}, "tree": SWING, "description": "Buy when ...", "source": "agent"})
    got = tools.call("strategies_show", {"name": "agent SWING"})
    assert got["ok"] is True and got["data"]["kind"] == "saved" and got["data"]["spec"] == SWING and got["data"]["runnable"] is True
    assert tools.call("strategies_show", {"name": "golden_cross"})["data"]["kind"] == "preset"
    missing = tools.call("strategies_show", {"name": "nope"})
    assert missing["ok"] is False and "golden_cross" in missing["hint"] and "Agent swing" in missing["hint"]


def test_strategies_save_validates_with_the_engine_and_refuses_a_file_outside_the_root(lists, tmp_path, monkeypatch):
    assert not tools.REGISTRY["strategies_save"].read_only
    got = tools.call("strategies_save", {"name": "Mine", "strategy": json.dumps(SWING)})
    assert got["ok"] is True and got["data"]["name"] == "Mine" and got["data"]["runnable"] is True, got
    assert saved.saved_strategy("mine", lists).entry == parse_strategy(SWING).entry
    again = tools.call("strategies_save", {"name": "MINE", "strategy": json.dumps(SWING)})
    assert again["ok"] is False and "already" in again["error"]
    assert tools.call("strategies_save", {"name": "mine", "strategy": json.dumps(SWING), "replace": True})["ok"] is True
    before = lists.read_text(encoding="utf-8")
    for text in ('{"entry": ', json.dumps({**SWING, "stop_atr": 99}), json.dumps({**SWING, "extra": 1})):  # the engine's checks, in its words
        bad = tools.call("strategies_save", {"name": "Bad", "strategy": text})
        assert bad["ok"] is False and bad["error"], text
    monkeypatch.setattr(paths, "ROOT", tmp_path / "root")
    outside = tmp_path / "elsewhere.json"
    outside.write_text(json.dumps(SWING), encoding="utf-8")
    refused = tools.call("strategies_save", {"name": "Out", "strategy": str(outside)})
    assert refused["ok"] is False and "inside the Athena folder" in refused["error"]
    assert lists.read_text(encoding="utf-8") == before  # nothing was written by any refusal
    (tmp_path / "root").mkdir()
    (tmp_path / "root" / "mine.json").write_text(json.dumps(SWING), encoding="utf-8")
    (tmp_path / "root" / "bad.json").write_text(json.dumps({**SWING, "PRIVATE_WORD": 1}), encoding="utf-8")
    bad_file = tools.call("strategies_save", {"name": "Bad file", "strategy": "bad.json"})
    assert bad_file["ok"] is False and "PRIVATE_WORD" not in json.dumps(bad_file) and bad_file["error"]  # a file's content is not quoted back
    assert tools.call("strategies_save", {"name": "From file", "strategy": "mine.json"})["ok"] is True
    assert tools.call("strategies_save", {"name": "", "strategy": json.dumps(SWING)})["ok"] is False


def test_backtest_runs_a_saved_strategy_by_name(fake_world, lists):
    put_doc(lists, {"name": "Agent swing", "form": {}, "tree": SWING, "source": "agent"}, {"name": "Typed only", "form": {"entry": "close > 1"}})
    got = run_tool({"symbols": ["SBIN"], "saved": "agent swing"})
    assert got["ok"] is True, got
    assert got["data"]["request"]["saved"] == ["agent swing"] and [panel["rule"] for panel in got["data"]["symbols"][0]["panels"]] == ["swing"]
    typed = run_tool({"symbols": ["SBIN"], "saved": "Typed only"})
    assert typed["ok"] is False and "save it once" in typed["error"]
    assert run_tool({"symbols": ["SBIN"], "saved": "nope"})["ok"] is False


# ---- jobs --------------------------------------------------------------------------------------

def test_jobs_list_has_the_status_rows_and_the_switches(tmp_path, monkeypatch):
    rows = [{"name": "prices", "level": "ok", "line": "fine"}]
    monkeypatch.setattr(t_status, "_jobs", lambda now: rows)
    config = tmp_path / ".athena" / "jobs.json"
    config.parent.mkdir()
    config.write_text(json.dumps({"disabled": ["annual_reports"], "every_hours": {"derivs": 24}, "secret": "x"}), encoding="utf-8")
    got = t_jobs.jobs_list(tmp_path)
    assert got["ok"] is True
    data = got["data"]
    assert data["jobs"] == rows
    by_name = {task["name"]: task for task in data["supervisor"]}
    assert by_name["annual_reports"]["enabled"] is False
    assert by_name["prices"]["enabled"] is True
    assert by_name["derivs"]["every_hours"] == 24 and by_name["derivs"]["default_every_hours"] == 6
    assert data["switches"]["present"] is True
    assert data["switches"]["config"] == {"disabled": ["annual_reports"], "every_hours": {"derivs": 24}}


def test_jobs_list_without_a_config_file_or_with_a_bad_one(tmp_path, monkeypatch):
    monkeypatch.setattr(t_status, "_jobs", lambda now: [])
    data = t_jobs.jobs_list(tmp_path)["data"]
    assert data["switches"]["present"] is False and data["switches"]["config"] == {}
    assert all(task["enabled"] for task in data["supervisor"])
    (tmp_path / ".athena").mkdir()
    (tmp_path / ".athena" / "jobs.json").write_text('{"every_hours": "daily", "disabled": ["prices"]}', encoding="utf-8")
    data = t_jobs.jobs_list(tmp_path)["data"]
    prices = next(task for task in data["supervisor"] if task["name"] == "prices")
    assert prices["enabled"] is False and prices["every_hours"] == prices["default_every_hours"]


def test_jobs_list_tool_runs_through_the_registry(tmp_path, monkeypatch):
    monkeypatch.setattr(t_status, "_jobs", lambda now: [])
    monkeypatch.setattr(paths, "ROOT", tmp_path)  # not the real .athena/jobs.json
    got = tools.call("jobs_list", {})
    assert got["ok"] is True and got["data"]["switches"]["present"] is False


# ---- dashboard status and start ----------------------------------------------------------------

def test_dashboard_status_is_the_status_dashboard_part(dash):
    dash.up = True
    assert tools.call("dashboard_status", {"port": 8701})["data"] == {"up": True, "port": 8701}
    assert tools.call("dashboard_status", {})["data"] == {"up": True, "port": 8700}
    assert tools.call("dashboard_status", {"port": None})["data"]["port"] == 8700
    assert tools.call("dashboard_status", {"port": 0})["ok"] is False


def test_dashboard_start_when_running_starts_nothing(dash, tmp_path):
    dash.up = True
    _build(tmp_path)
    got = t_dashboard.dashboard_start(tmp_path, False, 8700)
    assert got["ok"] is True and got["data"]["already_running"] is True
    assert "url" not in got["data"] and "stop" in got["data"]["note"]  # the key of a running one is not kept anywhere
    assert FakePopen.started == []
    assert not (tmp_path / t_dashboard.PID_FILE).exists()


def test_dashboard_start_when_the_port_is_taken_by_something_else_starts_nothing(dash, tmp_path):
    dash.taken = True  # the probe does not see Athena, yet something accepts connections
    _build(tmp_path)
    got = t_dashboard.dashboard_start(tmp_path, False, 8700)
    assert got["ok"] is False and got["error"] == "port 8700 is in use"
    assert FakePopen.started == []
    assert not (tmp_path / t_dashboard.PID_FILE).exists()


def test_dashboard_start_reports_our_own_slow_terminal_before_the_port_check(dash, tmp_path):
    dash.taken = True  # our own terminal already holds the port but does not answer yet
    _build(tmp_path)
    _pid_file(tmp_path, pid=777)
    dash.images[777] = "athena-terminal.exe"
    got = t_dashboard.dashboard_start(tmp_path, False, 8700)
    assert got["ok"] is False and "started earlier" in got["error"] and "in use" not in got["error"]
    assert FakePopen.started == []


def test_a_server_that_is_not_athena_means_the_port_is_in_use(tmp_path, monkeypatch):
    """The real probe against a loopback server that answers 200 with JSON or HTML that is not Athena's."""
    state = Dash()
    FakePopen.started = []
    monkeypatch.setattr(t_dashboard.subprocess, "Popen", FakePopen)
    monkeypatch.setattr(t_dashboard, "_image_name", lambda pid: None)
    _build(tmp_path)
    for body in (b'{"hello": "world"}', b"<html><body>hi</body></html>", b"[1, 2]"):

        class Other(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                self.send_response(200)
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Other)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        port = server.server_address[1]
        try:
            assert t_status._probe_dashboard(port) is False
            got = t_dashboard.dashboard_start(tmp_path, False, port)  # real probe and real port check
        finally:
            server.shutdown()
            server.server_close()
        assert got["ok"] is False and got["error"] == f"port {port} is in use", body
    assert FakePopen.started == [] and state.killed == []


def test_dashboard_start_missing_binary_hint(dash, tmp_path):
    got = t_dashboard.dashboard_start(tmp_path, False, 8700)
    assert got["ok"] is False
    assert got["hint"] == "cargo build --release --manifest-path terminal/Cargo.toml"
    assert FakePopen.started == []


def test_dashboard_start_writes_pid_file(dash, tmp_path):
    binary = _build(tmp_path)
    got = t_dashboard.dashboard_start(tmp_path, True, 8712)
    assert got["ok"] is True
    assert set(got["data"]) == {"pid", "port", "started", "note"}
    assert got["data"]["pid"] == 4321 and got["data"]["port"] == 8712
    assert json.loads((tmp_path / ".athena" / "terminal.pid.json").read_text(encoding="utf-8")) == {k: v for k, v in got["data"].items() if k != "note"}
    (proc,) = FakePopen.started
    assert proc.command == [str(binary), "--port", "8712", "--web-dir", "terminal/web/dist", "--open", "--no-jobs", "--fake-feed"]
    assert proc.kwargs["cwd"] == tmp_path
    assert "shell" not in proc.kwargs
    if sys.platform == "win32":
        assert proc.kwargs["creationflags"] == 0x08 | 0x200 | 0x08000000 | 0x01000000  # breakaway from the caller's job object is tried first
    else:
        assert proc.kwargs["start_new_session"] is True
    logs = sorted(path.name for path in (tmp_path / "logs").iterdir())
    assert len(logs) == 2 and logs[0].startswith("terminal-agent-") and logs[0].endswith(".err") and logs[1].endswith(".out")


def test_dashboard_start_without_fake_has_no_fake_flag(dash, tmp_path):
    _build(tmp_path)
    assert t_dashboard.dashboard_start(tmp_path, False, 8700)["ok"]
    assert "--fake-feed" not in FakePopen.started[0].command


def test_dashboard_start_leaves_the_background_data_jobs_off_unless_asked(dash, tmp_path):
    """The terminal's supervisor of data jobs uses the network and some jobs call a model."""
    binary = _build(tmp_path)
    assert t_dashboard.dashboard_start(tmp_path, False, 8700)["ok"]
    assert FakePopen.started[0].command == [str(binary), "--port", "8700", "--web-dir", "terminal/web/dist", "--open", "--no-jobs"]
    dash.up = False
    assert t_dashboard.dashboard_start(tmp_path, False, 8700, jobs=True)["ok"]
    assert FakePopen.started[1].command == [str(binary), "--port", "8700", "--web-dir", "terminal/web/dist", "--open"]
    assert "--no-jobs" not in FakePopen.started[1].command


def test_the_dashboard_start_tool_and_command_take_jobs(dash, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(paths, "ROOT", tmp_path)
    _build(tmp_path)
    jobs = {p.name: p for p in tools.REGISTRY["dashboard_start"].params}["jobs"]
    assert jobs.kind is bool and not jobs.required
    assert "background data jobs" in tools.REGISTRY["dashboard_start"].summary and "call a model" in tools.REGISTRY["dashboard_start"].summary
    assert tools.call("dashboard_start", {"jobs": "yes"})["ok"] is False
    assert tools.call("dashboard_start", {"jobs": True})["ok"] is True
    assert "--no-jobs" not in FakePopen.started[0].command
    (tmp_path / t_dashboard.PID_FILE).unlink()
    assert cli.main(["dashboard", "start"]) == 0
    capsys.readouterr()
    assert "--no-jobs" in FakePopen.started[1].command


def test_dashboard_start_does_not_start_a_second_copy_beside_a_live_earlier_one(dash, tmp_path):
    _build(tmp_path)
    _pid_file(tmp_path, pid=777)
    dash.images[777] = "athena-terminal.exe"  # alive, but the probe does not see it yet
    got = t_dashboard.dashboard_start(tmp_path, False, 8700)
    assert got["ok"] is False and "777" in got["error"]
    assert FakePopen.started == []


def test_dashboard_start_replaces_a_stale_or_unreadable_pid_file(dash, tmp_path):
    _build(tmp_path)
    _pid_file(tmp_path, pid=777)
    dash.images[777] = "notepad.exe"  # the id was reused by something else
    assert t_dashboard.dashboard_start(tmp_path, False, 8700)["ok"] is True
    assert json.loads((tmp_path / t_dashboard.PID_FILE).read_text(encoding="utf-8"))["pid"] == 4321
    (tmp_path / t_dashboard.PID_FILE).write_text("not json", encoding="utf-8")
    assert t_dashboard.dashboard_start(tmp_path, False, 8700)["ok"] is True


def test_dashboard_start_checks_its_arguments(dash):
    assert tools.call("dashboard_start", {"fake": "yes"})["ok"] is False
    assert tools.call("dashboard_start", {"port": 70000})["ok"] is False
    assert FakePopen.started == []


def test_dashboard_start_tool_uses_the_repo_root(dash, tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "ROOT", tmp_path)
    _build(tmp_path)
    got = tools.call("dashboard_start", {"fake": None, "port": None})
    assert got["ok"] is True and got["data"]["port"] == 8700
    assert (tmp_path / t_dashboard.PID_FILE).exists()


def test_dashboard_start_hands_the_server_a_new_open_key_and_tells_the_caller_neither_it_nor_the_link(dash, tmp_path):
    _build(tmp_path)
    keys = []
    for _ in range(2):
        got = t_dashboard.dashboard_start(tmp_path, False, 8712)
        assert got["ok"] is True
        proc = FakePopen.started[-1]
        key = proc.kwargs["env"]["ATHENA_OPEN_KEY"]
        assert re.fullmatch(r"[0-9a-f]{64}", key)
        answer = envelope.dumps(got)
        assert key not in answer and "?k=" not in answer and "url" not in got["data"]  # an agent reads this answer
        assert "default browser" in got["data"]["note"] and "stop" in got["data"]["note"]
        assert "--open" in proc.command  # the terminal opens the page itself
        assert "PATH" in {name.upper() for name in proc.kwargs["env"]}  # the rest of the environment is kept
        assert key not in " ".join(proc.command)
        written = [path for path in tmp_path.rglob("*") if path.is_file() and key in path.read_text(encoding="utf-8", errors="replace")]
        assert written == []  # neither the pid file nor the logs
        keys.append(key)
    assert keys[0] != keys[1]


# ---- dashboard stop ----------------------------------------------------------------------------

def test_dashboard_stop_refuses_without_pid_file(dash, tmp_path):
    got = t_dashboard.dashboard_stop(tmp_path)
    assert got["ok"] is False
    assert got["error"] == "not started by athena; stop it where it was started"
    assert dash.killed == [] and dash.looked_up == []


def test_dashboard_stop_checks_image_name(dash, tmp_path):
    path = _pid_file(tmp_path, pid=777)
    dash.images[777] = "python.exe"
    got = t_dashboard.dashboard_stop(tmp_path)
    assert got["ok"] is False and "python.exe" in got["error"]
    assert dash.killed == []
    assert not path.exists()  # the id belongs to something else now, so the file is stale
    path = _pid_file(tmp_path, pid=777)
    dash.images[777] = "athena-terminal.exe"
    got = t_dashboard.dashboard_stop(tmp_path)
    assert got["ok"] is True and got["data"]["stopped"] is True
    assert dash.killed == [777]
    assert not path.exists()


def test_dashboard_stop_accepts_the_bare_image_name_used_off_windows(dash, tmp_path):
    _pid_file(tmp_path, pid=55)
    dash.images[55] = "athena-terminal"
    assert t_dashboard.dashboard_stop(tmp_path)["data"]["stopped"] is True
    assert dash.killed == [55]


def test_dashboard_stop_when_the_process_is_gone_only_removes_the_file(dash, tmp_path):
    path = _pid_file(tmp_path, pid=777)
    got = t_dashboard.dashboard_stop(tmp_path)  # no image: no such process
    assert got["ok"] is True and got["data"]["stopped"] is False
    assert dash.killed == [] and not path.exists()


def test_dashboard_stop_with_an_unreadable_pid_file_stops_nothing(dash, tmp_path):
    path = _pid_file(tmp_path)
    path.write_text('{"pid": "seven"}', encoding="utf-8")
    with pytest.raises(ValueError):
        t_dashboard.dashboard_stop(tmp_path)
    assert dash.killed == [] and path.exists()


def test_dashboard_stop_tool_reports_an_unreadable_pid_file_as_a_failure(dash, tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "ROOT", tmp_path)
    _pid_file(tmp_path).write_text("[]", encoding="utf-8")
    got = tools.call("dashboard_stop", {})
    assert got["ok"] is False and "terminal.pid.json" in got["error"]
    assert dash.killed == []


def test_dashboard_stop_does_not_hide_a_failed_kill(dash, tmp_path, monkeypatch):
    path = _pid_file(tmp_path, pid=777)
    dash.images[777] = "athena-terminal.exe"

    def refuse(pid: int) -> None:
        raise OSError("taskkill failed (exit code 128)")

    monkeypatch.setattr(t_dashboard, "_terminate", refuse)
    monkeypatch.setattr(paths, "ROOT", tmp_path)
    got = tools.call("dashboard_stop", {})
    assert got["ok"] is False and "taskkill" in got["error"]
    assert path.exists()  # still running, so the file stays


# ---- the process lookup itself -----------------------------------------------------------------

def test_parse_tasklist_reads_the_image_name_or_none():
    row = '"athena-terminal.exe","4321","Console","1","52,000 K"\r\n'
    assert t_dashboard._parse_tasklist(row, 4321) == "athena-terminal.exe"
    assert t_dashboard._parse_tasklist("INFO: No tasks are running which match the specified criteria.\r\n", 4321) is None
    assert t_dashboard._parse_tasklist("", 4321) is None
    assert t_dashboard._parse_tasklist(row, 432) is None  # a row for another process id is not the answer
    assert t_dashboard._parse_tasklist("not csv at all", 4321) is None


def test_image_name_asks_tasklist_without_a_shell_on_windows(monkeypatch):
    calls = []

    class Done:
        returncode = 0
        stdout = '"athena-terminal.exe","4321","Console","1","52,000 K"\r\n'

    monkeypatch.setattr(t_dashboard, "_WINDOWS", True)
    monkeypatch.setattr(t_dashboard.subprocess, "run", lambda command, **kw: calls.append((command, kw)) or Done())
    assert t_dashboard._image_name(4321) == "athena-terminal.exe"
    command, kw = calls[0]
    assert command == ["tasklist", "/FI", "PID eq 4321", "/FO", "CSV", "/NH"]
    assert not kw.get("shell")


def test_terminate_uses_taskkill_on_windows_and_a_signal_elsewhere(monkeypatch):
    runs, kills = [], []

    class Done:
        returncode = 0

    monkeypatch.setattr(t_dashboard.subprocess, "run", lambda command, **kw: runs.append((command, kw)) or Done())
    monkeypatch.setattr(t_dashboard.os, "kill", lambda pid, sig: kills.append((pid, sig)))
    monkeypatch.setattr(t_dashboard, "_WINDOWS", True)
    t_dashboard._terminate(4321)
    assert runs[0][0] == ["taskkill", "/PID", "4321", "/F"] and not runs[0][1].get("shell") and kills == []
    monkeypatch.setattr(t_dashboard, "_WINDOWS", False)
    t_dashboard._terminate(4321)
    assert kills == [(4321, t_dashboard.signal.SIGTERM)] and len(runs) == 1


# ---- the command line --------------------------------------------------------------------------

def test_the_athena_command_reaches_the_new_tools(dash, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(paths, "ROOT", tmp_path)
    assert cli.main(["dashboard", "stop"]) == 1
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is False and out["error"].startswith("not started by athena")
    assert cli.main(["strategies", "list"]) == 0
    assert json.loads(capsys.readouterr().out)["data"][0]["name"] == "breakout_52w"
    _build(tmp_path)
    assert cli.main(["dashboard", "start", "--fake", "--port", "8705"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["data"]["port"] == 8705
    assert "--fake-feed" in FakePopen.started[0].command


# ---- models status -----------------------------------------------------------------------------

ENV_SECRET = "sk-env-do-not-show-1234567890"
STORED_SECRET = "sk-stored-do-not-show-0987654321"


@pytest.fixture
def models(monkeypatch, tmp_path):
    """Model settings, key store, environment file and usage log in the temporary folder; only claude is installed."""
    for name in store.KEY_NAMES:
        monkeypatch.delenv(name, raising=False)

    class Paths:
        settings = tmp_path / ".athena" / "models.json"
        keys = tmp_path / ".athena" / "keys.json"
        usage = tmp_path / ".athena" / "llm_usage.jsonl"
        checks = tmp_path / ".athena" / "agent_checks.json"
        executable = str(tmp_path / "claude.exe")
        sent: list[str] = []
        agent_tools: list[str] = []

    Paths.sent, Paths.agent_tools = [], []
    Path(Paths.executable).write_bytes(b"")

    def found(name, path=None):
        return Paths.executable if name == "claude-code" else None

    def runner(argv, stdin, cwd, env, timeout):
        Paths.sent.append(argv[-1])
        if argv[-1] == "--version":
            return RunResult(0, b"9.9.9 (fake)\n", False)
        lines = (
            {"type": "system", "subtype": "init", "tools": Paths.agent_tools, "mcp_servers": []},
            {"type": "result", "is_error": False, "result": "NO TOOLS"},
        )
        return RunResult(0, "\n".join(map(json.dumps, lines)).encode(), False)

    monkeypatch.setattr(t_status, "CHECKS_PATH", Paths.checks)
    monkeypatch.setattr(t_status, "ACKS_PATH", tmp_path / ".athena" / "agent_acks.json")  # none accepted, and not the owner's
    monkeypatch.setattr(t_status, "AGENT_RUNNER", runner)

    monkeypatch.setattr(t_status, "SETTINGS_PATH", Paths.settings)
    monkeypatch.setattr(t_status, "KEYS_PATH", Paths.keys)
    monkeypatch.setattr(t_status, "USAGE_PATH", Paths.usage)
    monkeypatch.setattr(t_status, "ENV_FILE", tmp_path / "no-settings-file")
    monkeypatch.setattr(t_status, "find_agent", found)
    monkeypatch.setattr(routing, "find_agent", found)
    return Paths


def _models() -> dict:
    got = tools.call("models_status", {})
    assert got["ok"] is True, got
    return got["data"]


def test_models_status_is_a_read_only_command():
    tool = tools.REGISTRY["models_status"]
    assert tool.read_only and not tool.calls_model and tool.params == ()
    assert tool.cli_path == ["models", "status"]


def test_models_status_without_any_settings(models):
    data = _models()
    assert data["providers"] == [{"name": n, "key": "not set", "enabled": True} for n in ("openrouter", "nvidia", "openai")]
    assert data["order"] == ["openrouter", "nvidia", "openai"]
    assert data["order_saved"] is False
    agents = {row["name"]: row for row in data["agents"]}
    assert set(agents) == set(AGENTS)
    assert agents["claude-code"] == {"name": "claude-code", "found": True, "supported": True, "reason": "", "enabled": False, "chosen": False, "check": "not checked"}
    for name in ("codex", "gemini-cli"):  # supported but contained: the reason says what cannot be done, and none is installed here
        assert agents[name]["supported"] is True and agents[name]["found"] is False and "cannot be switched off" in agents[name]["reason"]
        assert agents[name]["enabled"] is False and agents[name]["check"] == "not checked"
    assert data["judge_other_family"] is False and data["judge_note"] is None
    assert data["last_answer"] is None and data["settings_problem"] is None
    assert not models.settings.parent.exists()  # reading creates nothing


def test_models_status_lists_a_saved_partial_order_first_then_the_rest_as_the_router_has_them(models):
    store.save_settings(ModelSettings({}, ("nvidia",), None, False), models.settings)
    assert _models()["order"] == ["nvidia", "openrouter", "openai"]
    store.save_settings(ModelSettings({}, ("openai", "nvidia"), None, False), models.settings)
    assert _models()["order"] == ["openai", "nvidia", "openrouter"]
    store.save_settings(ModelSettings({"openai": False}, (), None, False), models.settings)  # settings without an order
    data = _models()
    assert data["order"] == ["openrouter", "nvidia", "openai"] and data["order_saved"] is False


def test_models_status_shows_the_settings_and_no_key(models, monkeypatch):
    monkeypatch.setenv("NVIDIA_API_KEY", ENV_SECRET)
    store.set_key("OPENAI_API_KEY", STORED_SECRET, models.keys)
    store.save_settings(ModelSettings({"openrouter": False, "claude-code": True}, ("openai",), "claude-code", True), models.settings)

    data = _models()

    assert data["providers"] == [
        {"name": "openai", "key": "set", "enabled": True},
        {"name": "openrouter", "key": "not set", "enabled": False},
        {"name": "nvidia", "key": "set", "enabled": True},
    ]
    assert data["order"] == ["openai", "openrouter", "nvidia"]
    assert data["order_saved"] is True
    claude = next(row for row in data["agents"] if row["name"] == "claude-code")
    assert claude["enabled"] is True and claude["chosen"] is True
    assert data["judge_other_family"] is True
    text = json.dumps(tools.call("models_status", {}))
    assert ENV_SECRET not in text and STORED_SECRET not in text


@pytest.mark.parametrize(
    "keys,said",
    [(("NVIDIA_API_KEY",), True), (("NVIDIA_API_KEY", "OPENAI_API_KEY"), False), ((), True)],
    ids=["one-family", "another-family", "no-model"],
)
def test_models_status_says_when_no_judge_of_another_family_is_set_up(models, keys, said):
    for name in keys:
        store.set_key(name, STORED_SECRET, models.keys)
    store.save_settings(ModelSettings({}, (), None, True), models.settings)

    note = _models()["judge_note"]

    assert bool(note) is said


def test_models_status_says_when_only_the_judge_has_no_model(models, monkeypatch):
    monkeypatch.setattr(routing, "find_agent", lambda name, path=None: models.executable if name == "codex" else None)
    monkeypatch.setattr(routing, "check_passed", lambda name, exe, path=None, runner=None: True)
    settings = ModelSettings({"codex": True}, (), None, True, picks={"specialist": store.Pick("codex", "default", True)})
    store.save_settings(settings, models.settings)
    assert _models()["judge_note"] == "no model is set up, so there is no judge"  # the warning not accepted: no role has a model

    acks.record_ack("codex", acks.ACK_VERSIONS["codex"], t_status.ACKS_PATH)

    assert _models()["judge_note"] == "no model is set up for the judge: pick one under Judge, or connect another provider"
    assert models.sent == []  # no model was asked


def test_models_status_names_the_model_that_answered_last(models):
    models.usage.parent.mkdir()
    rows = [
        {"at": "2026-12-19T10:00:00+00:00", "tier": "mid", "model": "nvidia:old"},
        {"at": "2026-12-20T10:00:00+00:00", "tier": "judge", "model": "openai:gpt-5.4"},
        {"at": "2026-12-20T11:00:00+00:00", "tier": "mid", "failed": True, "error": "down"},
    ]
    models.usage.write_text("".join(json.dumps(row) + "\n" for row in rows) + "not json\n", encoding="utf-8")

    assert _models()["last_answer"] == {"model": "openai:gpt-5.4", "tier": "judge", "at": "2026-12-20T10:00:00+00:00"}


def test_models_status_with_an_unusable_settings_file_says_so_without_its_content(models):
    models.settings.parent.mkdir()
    models.settings.write_text("{" + STORED_SECRET, encoding="utf-8")

    got = tools.call("models_status", {})

    assert "models.json" in got["data"]["settings_problem"] and STORED_SECRET not in json.dumps(got)


WARNING = "Using a subscription this way may breach the vendor's terms and can get your account limited."


def test_models_status_warns_when_an_agent_can_be_selected(models, monkeypatch):
    assert _models()["warning"] == WARNING

    monkeypatch.setattr(t_status, "find_agent", lambda name, path=None: None)

    assert _models()["warning"] is None


def test_models_check_says_what_it_spends_and_is_not_read_only():
    tool = tools.REGISTRY["models_check"]
    assert tool.read_only is False and tool.calls_model is True and tool.cli_path == ["models", "check"]
    assert "one small prompt on your subscription" in tool.summary
    assert [(p.name, p.required) for p in tool.params] == [("agent", False), ("probe", False)]


def test_models_check_records_a_pass_and_status_shows_it(models):
    got = tools.call("models_check", {"agent": "claude-code"})

    assert got["ok"] is True, got
    assert got["data"]["agent"] == "claude-code" and got["data"]["version"] == "9.9.9 (fake)"
    assert models.sent[0] == "--version" and models.checks.is_file()
    rows = {row["name"]: row for row in _models()["agents"]}
    assert rows["claude-code"]["check"] == "checked" and rows["codex"]["check"] == "not checked"


def test_models_check_without_a_name_checks_the_chosen_agent(models):
    assert tools.call("models_check", {})["ok"] is False and models.sent == []

    store.save_settings(ModelSettings({"claude-code": True}, (), "claude-code", False), models.settings)

    assert tools.call("models_check", {})["data"]["agent"] == "claude-code"


def test_a_failed_models_check_is_an_error_and_is_not_recorded_as_checked(models):
    models.agent_tools.append("Bash")

    got = tools.call("models_check", {"agent": "claude-code"})

    assert got["ok"] is False and "tool" in got["error"]
    rows = {row["name"]: row for row in _models()["agents"]}
    assert rows["claude-code"]["check"] == "not checked"


@pytest.mark.parametrize(
    ("agent", "installed", "said"),
    [
        ("codex", False, "not found"),
        ("gemini-cli", False, "not found"),
        ("codex", True, "accept the warning for Codex"),  # installed, its warning not accepted
        ("gemini-cli", True, "accept the warning for Gemini CLI"),
        ("other", False, "unknown agent"),
    ],
)
def test_models_check_starts_nothing_for_an_agent_it_cannot_check(models, monkeypatch, agent, installed, said):
    if installed:
        monkeypatch.setattr(t_status, "find_agent", lambda name, path=None: models.executable)

    got = tools.call("models_check", {"agent": agent})

    assert got["ok"] is False and said in got["error"] and models.sent == []
    assert not models.checks.exists()


def test_dashboard_start_uses_the_shared_detached_spawn(dash, tmp_path, monkeypatch):
    from athena.ops import detach

    binary = _build(tmp_path)
    calls = []
    monkeypatch.setattr(detach, "spawn_detached", lambda argv, cwd, stdout=None, stderr=None, env=None: calls.append((list(argv), cwd, stdout, stderr)) or 777)
    got = t_dashboard.dashboard_start(tmp_path, False, 8715)
    assert got["ok"] is True and got["data"]["pid"] == 777 and FakePopen.started == []
    (argv, cwd, out, err), = calls
    assert argv[0] == str(binary) and cwd == tmp_path and out.name.endswith(".out") and err.name.endswith(".err")


@pytest.fixture(autouse=True)
def _no_operating_system_scheduler(monkeypatch):
    """`jobs_list` asks the operating system's scheduler; in these tests it is a fake that finds no task (the conftest guard fails a test that reaches the real one)."""
    from athena.ops import schedule as schedule_module

    monkeypatch.setattr(schedule_module, "status", lambda root, timeout=None: {"registered": False, "name": "n", "times": [], "command": "", "platform": "cron", "problem": ""})
    t_jobs.reset_schedule_cache()


# ---- the jobs tools: on, off, every, run and schedule --------------------------------------------

@pytest.fixture
def jobs_root(tmp_path, monkeypatch):
    from athena.ops import schedule as schedule_module

    monkeypatch.setattr(t_status, "_jobs", lambda now: [])
    monkeypatch.setattr(paths, "ROOT", tmp_path)
    monkeypatch.setattr(schedule_module, "status", lambda root, timeout=None: {"registered": False, "name": "n", "times": [], "command": "", "platform": "cron", "problem": ""})
    t_jobs.reset_schedule_cache()
    return tmp_path


def _prices(data):
    return next(row for row in data["supervisor"] if row["name"] == "prices")


def test_jobs_on_and_off_write_through_the_one_writer_and_jobs_list_shows_it(jobs_root):
    off = tools.call("jobs_off", {"name": "prices"})
    assert off["ok"] is True and off["data"]["job"]["name"] == "prices" and off["data"]["job"]["enabled"] is False
    assert json.loads((jobs_root / ".athena" / "jobs.json").read_text(encoding="utf-8"))["disabled"] == ["prices"]
    assert _prices(tools.call("jobs_list", {})["data"])["enabled"] is False
    on = tools.call("jobs_on", {"name": "prices"})
    assert on["ok"] is True and on["data"]["job"]["enabled"] is True
    assert _prices(tools.call("jobs_list", {})["data"])["enabled"] is True
    assert not list((jobs_root / ".athena").glob("*.lock")) and not list((jobs_root / ".athena").glob("*.tmp"))
    bad = tools.call("jobs_off", {"name": "nope"})
    assert bad["ok"] is False and "unknown job" in bad["error"] and "prices" in bad["hint"]


def test_a_jobs_file_that_cannot_be_used_is_refused_and_left_alone(jobs_root):
    path = jobs_root / ".athena" / "jobs.json"
    path.parent.mkdir()
    path.write_text("{bad", encoding="utf-8")
    got = tools.call("jobs_off", {"name": "prices"})
    assert got["ok"] is False and str(path) in got["error"] and "{bad" not in got["error"] and path.read_text(encoding="utf-8") == "{bad"
    assert tools.call("jobs_list", {})["data"]["switches"]["problem"]


def test_jobs_every_refuses_a_bad_value_with_a_hint(jobs_root):
    for hours in (0, 0.1, 745, -3):
        got = tools.call("jobs_every", {"name": "derivs", "hours": hours})
        assert got["ok"] is False and "0.25" in got["hint"] and "744" in got["hint"], hours
    assert not (jobs_root / ".athena" / "jobs.json").exists()
    got = tools.call("jobs_every", {"name": "derivs", "hours": 24.0})
    assert got["ok"] is True and got["data"]["job"]["every_hours"] == 24 and got["data"]["job"]["default_every_hours"] == 6
    assert tools.call("jobs_every", {"name": "derivs", "hours": 6.0})["data"]["job"]["every_hours"] == 6


def test_jobs_run_returns_started_or_the_refusal(jobs_root, monkeypatch):
    from athena.ops import run_now

    answers = iter([{"started": True, "job": "prices", "pid": 77}, {"started": False, "refused": "nse is held by pid 5 (derivs)", "lock": "nse", "holder_pid": 5, "holder_job": "derivs"}])
    seen = []
    real_start = run_now.start
    monkeypatch.setattr(run_now, "start", lambda name, root, **kw: seen.append((name, root)) or next(answers))
    started = tools.call("jobs_run", {"name": "prices"})
    assert started["ok"] is True and started["data"] == {"started": True, "job": "prices", "pid": 77} and seen == [("prices", jobs_root)]
    refused = tools.call("jobs_run", {"name": "prices"})
    assert refused["ok"] is True and refused["data"]["started"] is False and refused["data"]["refused"] == "nse is held by pid 5 (derivs)"
    monkeypatch.setattr(run_now, "start", real_start)  # not undo(): the fixture's folder stays
    assert tools.call("jobs_run", {"name": "nope"})["ok"] is False


def test_jobs_schedule_calls_the_schedule_module_for_each_action(jobs_root, monkeypatch):
    from athena.ops import schedule as schedule_module

    calls = []
    for action in ("enable", "disable", "status"):
        monkeypatch.setattr(schedule_module, action, lambda root, _a=action: calls.append((_a, root)) or {"registered": _a == "enable", "problem": ""})
    for action, expected in (("on", "enable"), ("off", "disable"), ("status", "status")):
        got = tools.call("jobs_schedule", {"action": action})
        assert got["ok"] is True and got["data"]["registered"] is (expected == "enable")
    assert calls == [("enable", jobs_root), ("disable", jobs_root), ("status", jobs_root)]
    assert tools.call("jobs_schedule", {"action": "maybe"})["ok"] is False


def test_jobs_list_rows_have_the_panel_fields_and_no_secret(jobs_root, monkeypatch):
    monkeypatch.setattr("athena.ops.jobs.pid_alive", lambda pid: pid in (4321, 99))
    monkeypatch.setattr("athena.ops.supervisor.pid_alive", lambda pid: pid in (4321, 99))
    state = jobs_root / ".athena" / "supervisor.json"
    state.parent.mkdir()
    state.write_text(json.dumps({"pid": 99, "heartbeat": "2026-12-22T10:00:00+00:00", "tasks": {"prices": {
        "last_start": "s", "last_end": "e", "last_ok": "o", "last_exit": 1, "last_reason": "timeout", "last_error": "failed: token=abcdefgh1234 more", "fail_streak": 2,
        "next_due": "2030-01-01T00:00:00+00:00", "running": {"pid": 4321, "since": "t", "by": "run now"}},
        "derivs": {"running": {"pid": 5, "since": "t", "by": "run now"}}}}), encoding="utf-8")
    (jobs_root / ".athena" / "checks.json").write_text(json.dumps({"at": "x", "verdict": "warn", "lines": []}), encoding="utf-8")
    data = tools.call("jobs_list", {})["data"]
    row = _prices(data)
    assert set(row) == {"name", "enabled", "every_hours", "default_every_hours", "running", "last_start", "last_end", "last_ok", "last_exit", "last_reason", "last_error", "fail_streak", "next_due", "due_now"}
    assert row["running"] == {"pid": 4321, "since": "t", "by": "run now"} and row["fail_streak"] == 2 and row["due_now"] is False and row["next_due"].startswith("2030")
    assert "abcdefgh1234" not in row["last_error"] and "<redacted>" in row["last_error"]
    assert next(r for r in data["supervisor"] if r["name"] == "derivs")["running"] is None  # a row of a process that is gone is not shown as running
    assert data["supervisor_process"] == {"running": True, "pid": 99, "heartbeat": "2026-12-22T10:00:00+00:00"}
    assert data["checks"]["verdict"] == "warn" and data["schedule"]["registered"] is False and data["switches"]["problem"] == ""
    assert "abcdefgh1234" not in json.dumps(data)


def test_the_schedule_is_asked_once_a_minute_and_a_failure_is_a_problem(jobs_root, monkeypatch):
    from athena.ops import schedule as schedule_module

    asked = []

    def broken(root, timeout=None):
        asked.append(1)
        raise RuntimeError("no scheduler here")

    monkeypatch.setattr(schedule_module, "status", broken)
    t_jobs.reset_schedule_cache()
    first = tools.call("jobs_list", {})["data"]["schedule"]
    assert first["registered"] is None and "no scheduler here" in first["problem"]
    tools.call("jobs_list", {})
    assert len(asked) == 1  # kept for a minute
    t_jobs.reset_schedule_cache()
    tools.call("jobs_list", {})
    assert len(asked) == 2


def test_the_new_jobs_tools_are_commands():
    from athena.agent import cli

    expected = {"jobs_on": ["jobs", "on"], "jobs_off": ["jobs", "off"], "jobs_every": ["jobs", "every"], "jobs_run": ["jobs", "run"], "jobs_schedule": ["jobs", "schedule"]}
    for name, path in expected.items():
        assert tools.REGISTRY[name].cli_path == path and tools.REGISTRY[name].read_only is False
    parsed = cli.build_parser().parse_args(["jobs", "every", "derivs", "24"])
    assert parsed.hours == 24.0 and isinstance(parsed.hours, float) and parsed.name == "derivs"
    assert cli.main(["jobs", "schedule", "maybe"]) == 2
    assert cli.main(["jobs", "on", "nope"]) == 2  # a name that is not a job is a usage error
