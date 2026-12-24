"""The ``athena`` console command and the ``status`` tool."""
from __future__ import annotations

import io
import json
import os
import socket
import sys
import threading
import types
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from athena.llm import store
from athena.agent import cli, envelope, paths, t_backtest, t_status, t_trade, tools
from athena.brokers.desk import KillReport
from athena.ops import gates


_REAL_PROBE = t_status._probe_dashboard  # kept before any test replaces it


def _sample_args(tool: tools.Tool) -> list[str]:
    """A command line that satisfies every required parameter of ``tool``."""
    argv = list(tool.cli_path)
    for param in tool.params:
        if not param.required:
            continue
        if param.choices:
            value = param.choices[0]
        elif param.kind is int:
            value = "1"
        elif param.kind is float:
            value = "1.5"
        else:
            value = "SBIN"
        argv += [value, value] if param.many else [value]
    return argv


def _fake(name, run, params=()):
    return tools.Tool(name=name, summary="a fake", params=tuple(params), run=run, read_only=True)


def _only_line(capsys) -> dict:
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert len(lines) == 1, out
    return json.loads(lines[0])


def test_load_all_returns_the_registry_with_status():
    loaded = tools.load_all()
    assert loaded is tools.REGISTRY
    assert "status" in loaded


def test_parser_has_a_subcommand_per_tool():
    parser = cli.build_parser()
    assert tools.REGISTRY
    for tool in tools.REGISTRY.values():
        ns = parser.parse_args(_sample_args(tool))
        assert ns.as_text is False
        assert ns._tool == tool.name


def test_parser_nests_grouped_tools_and_maps_params(monkeypatch):
    seen = {}

    def run(args):
        seen.update(args)
        return envelope.ok(args)

    params = (
        tools.Param("symbol", str, "a symbol"),
        tools.Param("qty", int, "how many", required=False, default=1),
        tools.Param("max_loss", float, "a limit", required=False),
        tools.Param("tags", str, "tags", required=False, many=True),
        tools.Param("dry_run", bool, "do not act", required=False, default=False),
        tools.Param("side", str, "buy or sell", required=False, choices=("buy", "sell")),
    )
    monkeypatch.setitem(tools.REGISTRY, "trade_fake_demo", _fake("trade_fake_demo", run, params))
    code = cli.main(["trade", "fake_demo", "sbin", "--qty", "3", "--max-loss", "2.5", "--tags", "a", "b", "--dry-run", "--side", "buy"])
    assert code == 0
    assert seen == {"symbol": "sbin", "qty": 3, "max_loss": 2.5, "tags": ["a", "b"], "dry_run": True, "side": "buy"}


def test_defaults_are_filled_and_unset_options_are_left_out(monkeypatch):
    seen = {}
    params = (
        tools.Param("symbol", str, "a symbol"),
        tools.Param("qty", int, "how many", required=False, default=7),
        tools.Param("note", str, "a note", required=False),
    )
    monkeypatch.setitem(tools.REGISTRY, "demo_defaults", _fake("demo_defaults", lambda a: seen.update(a) or envelope.ok(a), params))
    assert cli.main(["demo_defaults", "X"]) == 0
    assert seen == {"symbol": "X", "qty": 7}


def test_main_prints_one_json_object_and_exit_code(monkeypatch, capsys):
    monkeypatch.setitem(tools.REGISTRY, "demo_good", _fake("demo_good", lambda a: envelope.ok({"n": float("nan"), "v": 1})))
    assert cli.main(["demo_good"]) == 0
    res = _only_line(capsys)
    assert res["ok"] is True
    assert res["data"] == {"n": None, "v": 1}

    monkeypatch.setitem(tools.REGISTRY, "demo_bad", _fake("demo_bad", lambda a: envelope.fail("nope", "try later")))
    assert cli.main(["demo_bad"]) == 1
    assert _only_line(capsys) == {"ok": False, "error": "nope", "hint": "try later"}


def test_main_turns_a_crashing_tool_into_a_failure(monkeypatch, capsys):
    def boom(args):
        raise RuntimeError("x")

    monkeypatch.setitem(tools.REGISTRY, "demo_boom", _fake("demo_boom", boom))
    assert cli.main(["demo_boom"]) == 1
    res = _only_line(capsys)
    assert res["ok"] is False
    assert res["error"].startswith("internal error")


def test_a_tool_that_writes_to_standard_output_cannot_add_a_line(monkeypatch, capfd):
    """``print``, ``sys.stdout`` and a raw write to descriptor 1 all go to standard error; standard output is the one JSON line."""

    def noisy(args):
        print("noise")
        sys.stdout.write("more noise\n")
        os.write(1, b"raw noise on the descriptor\n")
        return envelope.ok({"spoke": True})

    monkeypatch.setitem(tools.REGISTRY, "demo_noisy", _fake("demo_noisy", noisy))
    assert cli.main(["demo_noisy"]) == 0
    shown = capfd.readouterr()
    lines = shown.out.splitlines()
    assert len(lines) == 1 and json.loads(lines[0])["data"] == {"spoke": True}
    for noise in ("noise\n", "more noise", "raw noise on the descriptor"):
        assert noise in shown.err
    print("after")  # the standard output is back to what it was
    assert capfd.readouterr().out == "after\n"


def test_the_command_runs_from_the_repository_root(monkeypatch, tmp_path):
    """Every store is a path relative to the working directory, so the command moves to the root before any tool runs."""
    root, elsewhere = tmp_path / "root", tmp_path / "elsewhere"
    root.mkdir()
    elsewhere.mkdir()
    monkeypatch.setattr(paths, "ROOT", root)
    monkeypatch.chdir(elsewhere)
    seen: list[Path] = []

    class Desk:
        limits = types.SimpleNamespace(mode="paper")  # `trade_kill` cancels only with a desk and a broker that say paper

        def kill(self):
            seen.append(Path.cwd())
            return KillReport(["ath-1"])

    monkeypatch.setattr(t_trade, "_desk", lambda: (Desk(), types.SimpleNamespace(live=False)))
    assert cli.main(["trade", "kill"]) == 0
    assert seen == [root.resolve()]
    assert Path.cwd() == root.resolve()


def test_a_relative_strategy_path_means_the_directory_the_command_was_typed_in(monkeypatch, tmp_path):
    root = tmp_path / "root"
    elsewhere = root / "sub"  # a strategy file must be inside the root; the command is typed in a folder of it
    elsewhere.mkdir(parents=True)
    tree = {"name": "swing", "entry": {"op": "gt", "left": {"price": "close"}, "right": {"const": 1}}, "exit": {"op": "lt", "left": {"price": "close"}, "right": {"const": 1}}}
    (elsewhere / "mine.json").write_text(json.dumps(tree), encoding="utf-8")
    monkeypatch.setattr(paths, "ROOT", root)
    monkeypatch.chdir(elsewhere)
    seen: list[dict] = []
    monkeypatch.setattr(t_backtest, "_backtest", lambda args: seen.append(dict(args)) or envelope.ok({"text": "x"}))
    assert cli.main(["backtest", "SBIN", "--strategy", "mine.json"]) == 0
    assert seen[0]["strategy"].endswith("mine.json") and "sub" in seen[0]["strategy"]
    assert os.path.isabs(seen[0]["strategy"])  # the command moves to the root next: the path must not stay relative
    seen.clear()
    assert cli.main(["backtest", "SBIN", "--strategy", '{"name": "x"}']) == 0  # JSON text is not a path
    assert seen[0]["strategy"] == '{"name": "x"}'


def test_cli_backtest_takes_positional_symbols_and_from_to_flags(monkeypatch):
    seen: list[dict] = []
    monkeypatch.setattr(t_backtest, "_backtest", lambda args: seen.append(dict(args)) or envelope.ok({"text": "x"}))
    assert cli.main(["backtest", "SBIN", "TCS", "--from", "2019-01-01", "--to", "2023-12-31"]) == 0
    assert seen == [{"symbols": ["SBIN", "TCS"], "from": "2019-01-01", "to": "2023-12-31"}]
    seen.clear()
    assert cli.main(["backtest", "SBIN", "--rule", "trend", "--curves", "--saved", "My cross"]) == 0
    assert seen == [{"symbols": ["SBIN"], "rule": "trend", "curves": True, "saved": "My cross"}]
    assert cli.main(["backtest", "SBIN", "--years", "5"]) == 2  # the old option is a usage mistake


def test_a_usage_mistake_is_one_json_failure_and_exit_2(capsys):
    assert cli.main(["no-such-tool"]) == 2
    res = _only_line(capsys)
    assert res["ok"] is False
    assert "usage" in res["error"]
    assert cli.main([]) == 2
    assert _only_line(capsys)["ok"] is False


def test_help_exits_zero(capsys):
    assert cli.main(["--help"]) == 0
    assert "status" in capsys.readouterr().out


def test_text_flag_renders_text(monkeypatch, capsys):
    monkeypatch.setitem(tools.REGISTRY, "demo_text", _fake("demo_text", lambda a: envelope.ok({"text": "hello there"})))
    monkeypatch.setitem(tools.REGISTRY, "demo_data", _fake("demo_data", lambda a: envelope.ok({"a": [1, 2]})))
    monkeypatch.setitem(tools.REGISTRY, "demo_err", _fake("demo_err", lambda a: envelope.fail("it broke", "do this")))
    monkeypatch.setitem(tools.REGISTRY, "demo_err2", _fake("demo_err2", lambda a: envelope.fail("it broke")))

    assert cli.main(["--text", "demo_text"]) == 0
    assert capsys.readouterr().out == "hello there\n"
    assert cli.main(["demo_text", "--text"]) == 0  # the flag works after the command too
    assert capsys.readouterr().out == "hello there\n"

    assert cli.main(["--text", "demo_data"]) == 0
    assert json.loads(capsys.readouterr().out) == {"a": [1, 2]}

    assert cli.main(["--text", "demo_err"]) == 1
    assert capsys.readouterr().out == "error: it broke\nhint: do this\n"
    assert cli.main(["--text", "demo_err2"]) == 1
    assert capsys.readouterr().out == "error: it broke\n"


def test_render_text_is_indented_json_without_text_field():
    out = cli.render_text(envelope.ok({"a": {"b": 1}}))
    assert out == json.dumps({"a": {"b": 1}}, indent=2)
    assert cli.render_text(envelope.ok({"text": "t", "other": 1})) == "t"
    assert cli.render_text(envelope.ok([1, float("nan")])) == json.dumps([1, None], indent=2)


def test_text_output_survives_a_narrow_console(monkeypatch, capsys):
    monkeypatch.setitem(tools.REGISTRY, "demo_rupee", _fake("demo_rupee", lambda a: envelope.ok({"text": "price \u20b9100"})))
    raw = io.BytesIO()
    narrow = io.TextIOWrapper(raw, encoding="ascii", errors="strict", newline="\n", write_through=True)
    monkeypatch.setattr(sys, "stdout", narrow)
    with pytest.raises(UnicodeEncodeError):
        print("\u20b9")  # the console really cannot show this
    assert cli.main(["--text", "demo_rupee"]) == 0
    assert raw.getvalue() == b"price ?100\n"


# --- status -----------------------------------------------------------------


@pytest.fixture
def quiet_status(monkeypatch):
    """status with the jobs, the data gates and the dashboard probe all faked."""
    monkeypatch.setattr(t_status, "all_status", lambda: [])
    monkeypatch.setattr(t_status.gates, "all_gates", lambda now=None: [])
    monkeypatch.setattr(t_status, "_probe_dashboard", lambda port: False)
    monkeypatch.setattr(t_status, "read_setting", lambda name, *a, **k: "")


def test_status_is_a_read_only_tool_with_an_optional_port():
    tool = tools.REGISTRY["status"]
    assert tool.read_only is True
    assert tool.calls_model is False
    assert [(p.name, p.kind, p.required, p.default) for p in tool.params] == [("port", int, False, 8700)]


def test_status_never_prints_key_values(monkeypatch, quiet_status, capsys):
    monkeypatch.setattr(t_status, "read_setting", lambda name, *a, **k: "sk-secret")
    assert cli.main(["status"]) == 0
    out = capsys.readouterr().out
    assert "sk-secret" not in out
    res = json.loads(out)
    assert _states(res["data"]["keys"]) == {"OPENROUTER_API_KEY": "set", "NVIDIA_API_KEY": "set", "OPENAI_API_KEY": "set"}

    assert cli.main(["--text", "status"]) == 0
    assert "sk-secret" not in capsys.readouterr().out


def _states(keys: dict) -> dict[str, str]:
    return {name: entry["state"] for name, entry in keys.items()}


def test_status_reports_keys_that_are_not_set_and_what_each_one_switches_off(quiet_status):
    res = tools.call("status", {})
    keys = res["data"]["keys"]
    assert _states(keys) == {"OPENROUTER_API_KEY": "not set", "NVIDIA_API_KEY": "not set", "OPENAI_API_KEY": "not set"}
    assert all(set(entry) == {"state", "without"} and entry["without"] for entry in keys.values())
    assert keys["OPENROUTER_API_KEY"]["without"] == (
        "model calls use NVIDIA or OpenAI if set, or a coding agent that is switched on and checked; "
        "with none of these analyse and verdict --fresh fail"
    )
    assert "OpenRouter" not in keys["OPENROUTER_API_KEY"]["without"]  # it names the others, not itself


def test_status_data_shape(monkeypatch, quiet_status):
    monkeypatch.setattr(t_status, "all_status", lambda: [{"name": "nightly", "state": "done"}, {"name": "old", "state": "failed", "last_error": "boom"}])
    monkeypatch.setattr(
        t_status.gates,
        "all_gates",
        lambda now=None: [gates.Gate("prices_fresh", gates.OK, "up to date"), gates.Gate("prices_breadth", gates.WARN, "thin")],
    )
    res = tools.call("status", {})
    assert res["ok"] is True
    data = res["data"]
    assert set(data) == {"dashboard", "jobs", "data", "keys"}
    assert data["dashboard"] == {"up": False, "port": 8700}
    assert data["jobs"] == [
        {"name": "nightly", "level": "ok", "line": "nightly: finished"},
        {"name": "old", "level": "bad", "line": "old: FAILED: boom"},
    ]
    assert data["data"] == [
        {"level": "ok", "line": "prices_fresh: up to date"},
        {"level": "warn", "line": "prices_breadth: thin"},
    ]


def test_status_survives_a_broken_job_list_or_gate_list(monkeypatch, quiet_status):
    def boom(*a, **k):
        raise RuntimeError("x")

    monkeypatch.setattr(t_status, "all_status", boom)
    monkeypatch.setattr(t_status.gates, "all_gates", boom)
    res = tools.call("status", {})
    assert res["ok"] is True
    assert res["data"]["jobs"][0]["level"] == "warn"
    assert res["data"]["data"][0]["level"] == "warn"


def test_status_passes_the_port_to_the_probe(monkeypatch, quiet_status):
    asked = []
    monkeypatch.setattr(t_status, "_probe_dashboard", lambda port: asked.append(port) or True)
    res = tools.call("status", {"port": 9123})
    assert asked == [9123]
    assert res["data"]["dashboard"] == {"up": True, "port": 9123}


def test_status_refuses_a_bad_port(quiet_status):
    for bad in (0, 70000, "8700", True, -1):
        res = tools.call("status", {"port": bad})
        assert res["ok"] is False, bad


def _closed_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def test_status_dashboard_down_is_not_an_error(quiet_status, monkeypatch):
    monkeypatch.setattr(t_status, "_probe_dashboard", _REAL_PROBE)  # the real probe, on a port nobody listens on
    port = _closed_port()
    res = tools.call("status", {"port": port})
    assert res["ok"] is True
    assert res["data"]["dashboard"] == {"up": False, "port": port}


class _Handler(BaseHTTPRequestHandler):
    seen_paths: list[str] = []

    def do_GET(self):  # noqa: N802
        type(self).seen_paths.append(self.path)
        code = 200 if self.path == "/api/status" else 404
        self.send_response(code)
        self.end_headers()
        self.wfile.write(b'{"clients": 1, "feed": "on", "live": true}')  # the shape Athena's /api/status has

    def log_message(self, *args):
        pass


def test_probe_dashboard_talks_to_localhost_only():
    _Handler.seen_paths = []
    server = HTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        assert t_status._probe_dashboard(server.server_address[1]) is True
        assert _Handler.seen_paths == ["/api/status"]
    finally:
        server.shutdown()
        server.server_close()


def test_probe_dashboard_treats_an_error_status_as_down(monkeypatch):
    class Wrong(_Handler):
        def do_GET(self):  # noqa: N802
            self.send_response(503)
            self.end_headers()

    server = HTTPServer(("127.0.0.1", 0), Wrong)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        assert t_status._probe_dashboard(server.server_address[1]) is False
    finally:
        server.shutdown()
        server.server_close()


def test_probe_dashboard_does_not_follow_redirects():
    elsewhere = HTTPServer(("127.0.0.1", 0), _Handler)
    _Handler.seen_paths = []

    class Redirect(_Handler):
        def do_GET(self):  # noqa: N802
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{elsewhere.server_address[1]}/api/status")
            self.end_headers()

    server = HTTPServer(("127.0.0.1", 0), Redirect)
    for each in (server, elsewhere):
        threading.Thread(target=each.serve_forever, daemon=True).start()
    try:
        assert t_status._probe_dashboard(server.server_address[1]) is False
        assert _Handler.seen_paths == []  # the target of the redirect was never asked
    finally:
        for each in (server, elsewhere):
            each.shutdown()
            each.server_close()


def test_status_shows_a_key_it_cannot_read_as_unknown(monkeypatch, quiet_status):
    def broken(name, *a, **k):
        if name == "NVIDIA_API_KEY":
            raise PermissionError("settings file locked")
        return "sk-secret"

    monkeypatch.setattr(t_status, "read_setting", broken)
    res = tools.call("status", {})
    assert res["ok"] is True
    assert _states(res["data"]["keys"]) == {"OPENROUTER_API_KEY": "set", "NVIDIA_API_KEY": "unknown", "OPENAI_API_KEY": "set"}


def test_status_hides_query_strings_in_job_and_gate_text(monkeypatch, quiet_status, capsys):
    row = {
        "name": "fetch",
        "state": "failed",
        "last_error": "GET https://x/quote?apikey=SECRET failed; Max retries exceeded with url: /quote?apikey=SECRET (Caused by Y)",
    }
    monkeypatch.setattr(t_status, "all_status", lambda: [row])
    monkeypatch.setattr(
        t_status.gates,
        "all_gates",
        lambda now=None: [gates.Gate("prices_fresh", gates.WARN, "could not check: https://x/quote?apikey=SECRET")],
    )
    assert cli.main(["status"]) == 0
    out = capsys.readouterr().out
    assert "SECRET" not in out
    data = json.loads(out)["data"]
    assert "https://x/quote?<redacted>" in data["jobs"][0]["line"]
    assert "with url: /quote?<redacted>" in data["jobs"][0]["line"]
    assert data["data"][0]["line"] == "prices_fresh: could not check: https://x/quote?<redacted>"

    assert cli.main(["--text", "status"]) == 0
    assert "SECRET" not in capsys.readouterr().out


def test_status_redacts_every_secret_shape_in_job_and_gate_text(monkeypatch, quiet_status, capsys):
    monkeypatch.setattr(tools, "read_setting", lambda name, *a, **k: "sk-test-1234567890" if name == "OPENAI_API_KEY" else "")
    monkeypatch.setattr(tools, "_secret_cache", None)
    row = {"name": "fetch", "state": "failed", "last_error": "401 with Bearer TOK12345 and password=hunter22 using sk-test-1234567890"}
    monkeypatch.setattr(t_status, "all_status", lambda: [row])
    monkeypatch.setattr(
        t_status.gates,
        "all_gates",
        lambda now=None: [gates.Gate("prices_fresh", gates.WARN, "could not check: https://u:p@h.io/x api_key=ZZTOP999")],
    )
    assert cli.main(["status"]) == 0
    out = capsys.readouterr().out
    for leaked in ("TOK12345", "hunter22", "sk-test-1234567890", "u:p@", "ZZTOP999"):
        assert leaked not in out, leaked
    data = json.loads(out)["data"]
    assert "Bearer <redacted>" in data["jobs"][0]["line"]
    assert data["data"][0]["line"] == "prices_fresh: could not check: https://<redacted>@h.io/x api_key=<redacted>"


def test_dunder_main_calls_cli_main(monkeypatch):
    import runpy

    calls = []
    monkeypatch.setattr(cli, "main", lambda argv=None: calls.append(argv) or 0)
    with pytest.raises(SystemExit) as stop:
        runpy.run_module("athena.agent", run_name="__main__")
    assert stop.value.code == 0
    assert len(calls) == 1


def test_status_says_a_key_stored_from_the_dashboard_is_set_and_shows_no_value(quiet_status, monkeypatch, tmp_path):
    keys = tmp_path / ".athena" / "keys.json"
    monkeypatch.setattr(t_status, "KEYS_PATH", keys)
    store.set_key("OPENAI_API_KEY", "stored-value-1234567890", keys)

    res = tools.call("status", {})

    assert _states(res["data"]["keys"]) == {"OPENROUTER_API_KEY": "not set", "NVIDIA_API_KEY": "not set", "OPENAI_API_KEY": "set"}
    assert "stored-value" not in json.dumps(res)


def test_models_refresh_is_a_tool_that_writes_and_asks_no_model():
    tool = tools.REGISTRY["models_refresh"]
    assert tool.cli_path == ["models", "refresh"]
    assert tool.read_only is False and tool.calls_model is False
    assert "model call" not in tool.summary.lower()
    (param,) = tool.params
    assert (param.name, param.required, param.many, param.kind) == ("route", False, True, str)


def test_models_refresh_command_passes_every_route_and_prints_the_result(monkeypatch, capsys):
    seen = []

    def fake_refresh(routes=None, *, now=None):
        seen.append(routes)
        return {"openrouter": {"source": "detected", "shown": 2, "total": 2, "error": None}}

    monkeypatch.setattr(t_status.models_lists, "refresh", fake_refresh)
    assert cli.main(["models", "refresh"]) == 0
    res = _only_line(capsys)
    assert res["ok"] is True and res["data"] == {"routes": {"openrouter": {"source": "detected", "shown": 2, "total": 2, "error": None}}}
    assert cli.main(["models", "refresh", "--route", "openrouter", "--route", "custom:ollama", "--route", "openai", "codex"]) == 0
    _only_line(capsys)
    assert seen == [None, ["openrouter", "custom:ollama", "openai", "codex"]]  # repeated flags add up, none is dropped


def test_models_refresh_unknown_route_is_a_failure_that_does_not_repeat_it(monkeypatch, capsys):
    called = []
    monkeypatch.setattr(t_status.models_lists, "GET", lambda *a, **k: called.append(a) or None)
    assert cli.main(["models", "refresh", "--route", "sk-looks-like-a-key"]) == 1
    res = _only_line(capsys)
    assert res["ok"] is False and "sk-looks-like-a-key" not in json.dumps(res) and called == []
    assert tools.call("models_refresh", {"route": "openai"})["ok"] is False  # a string is not a list of routes
    assert tools.call("models_refresh", {"route": [3]})["ok"] is False
