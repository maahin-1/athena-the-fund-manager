"""The MCP server built from the shared tool registry.

Every call goes through the SDK's own in-process client, so the real request handling, schema
listing and result framing are exercised. No tool here reaches a broker, a model or the network:
the status probes and the order desk are fakes.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
import threading
import time
import types
from pathlib import Path

import anyio
import pytest
from mcp import Client

from athena.agent import cli, envelope, mcp as mcp_server, paths, schema, t_backtest, t_status, t_trade, tools

tools.load_all()

# The hints, written out here on purpose: a change to who is asked for approval must change this list too.
DESTRUCTIVE = {"trade_cancel", "trade_kill", "dashboard_stop"}
OPEN_WORLD = {
    "trade_book", "trade_cancel", "trade_confirm", "trade_kill", "trade_orders", "trade_preview",
    "backtest", "analyse", "verdict", "dashboard_start", "brokers_portfolio", "models_check",
    "models_refresh",
}  # brokers_status is not here: it reads the limits file and calls nobody

LIVE = "live_delivery"
REAL_ORDERS_AT_CONSOLE = "real orders are confirmed by a person at a console"


def _session(work):
    """Open the server in-process, hand the connected client to ``work`` and return what it returns."""

    async def go():
        async with Client(mcp_server.build_server()) as client:
            return await work(client)

    return anyio.run(go)


def _envelope(result) -> dict:
    """The one JSON envelope in a tool result."""
    assert len(result.content) == 1
    assert result.content[0].type == "text"
    return json.loads(result.content[0].text)


def _fake(name, run, params=(), read_only=True, calls_model=False):
    return tools.Tool(name=name, summary="A fake", params=tuple(params), run=run, read_only=read_only, calls_model=calls_model)


@pytest.fixture
def quiet_status(monkeypatch):
    """``status`` with every probe faked: no port is opened, no job file or key is read."""
    asked: list[int] = []
    monkeypatch.setattr(t_status, "all_status", lambda: [])
    monkeypatch.setattr(t_status.gates, "all_gates", lambda now=None: [])
    monkeypatch.setattr(t_status, "_probe_dashboard", lambda port: asked.append(port) or False)
    monkeypatch.setattr(t_status, "read_setting", lambda name, *a, **k: "")
    return asked


# ---- the module -----------------------------------------------------------------------------------


def test_the_module_name_does_not_hide_the_sdk():
    assert mcp_server.Server.__module__.startswith("mcp.server")
    assert not (getattr(sys.modules["mcp"], "__file__", "") or "").replace("\\", "/").endswith("athena/agent/mcp.py")
    assert sys.modules["athena.agent.mcp"] is mcp_server


# ---- listing --------------------------------------------------------------------------------------


def test_list_tools_matches_registry():
    listed = _session(lambda client: client.list_tools()).tools
    by_name = {tool.name: tool for tool in listed}
    assert sorted(by_name) == sorted(tools.REGISTRY)
    for name, tool in by_name.items():
        source = tools.REGISTRY[name]
        assert tool.annotations.read_only_hint is source.read_only, name
        assert tool.annotations.destructive_hint is (name in DESTRUCTIVE), name
        assert tool.annotations.open_world_hint is (name in OPEN_WORLD), name
    for name in tools.REGISTRY:
        if tools.REGISTRY[name].read_only:
            assert by_name[name].annotations.read_only_hint is True
    assert by_name["trade_kill"].annotations.read_only_hint is False
    assert by_name["dashboard_start"].annotations.read_only_hint is False


def test_descriptions_say_when_a_tool_changes_state_or_spends_model_calls():
    by_name = {tool.name: tool for tool in _session(lambda client: client.list_tools()).tools}
    for name, source in tools.REGISTRY.items():
        text = by_name[name].description
        assert text.startswith(source.summary), name
        changes = " Changes local state; in live mode acts on real orders at the broker." if name == "trade_kill" else " Changes local state."
        assert (changes in text) is (not source.read_only), name
        assert (" Changes local state." in text) is (not source.read_only and name != "trade_kill"), name
        assert ("model call" in text.lower()) is source.calls_model, name
        assert text.lower().count("model call") <= 1, name  # said once, not twice
    assert by_name["status"].description == tools.REGISTRY["status"].summary  # nothing to add to a read-only tool
    kill = tools.REGISTRY["trade_kill"].summary
    assert not kill.endswith(".")  # a full stop first
    assert by_name["trade_kill"].description == kill + ". Changes local state; in live mode acts on real orders at the broker."
    assert by_name["trade_cancel"].description == tools.REGISTRY["trade_cancel"].summary + ". Changes local state."


def test_trade_cancel_description_says_paper_only_and_names_the_kill_switch():
    by_name = {tool.name: tool for tool in _session(lambda client: client.list_tools()).tools}
    text = by_name["trade_cancel"].description
    assert text.startswith("Cancel one open paper order")
    assert "trade_kill is always available" in text and "a person cancels at a console" in text
    assert "acts on real orders" not in text
    assert text == schema.describe(tools.REGISTRY["trade_cancel"])
    verdict = tools.REGISTRY["verdict"].summary
    assert by_name["verdict"].description == verdict + ". Changes local state."  # its summary already says it spends model calls


def test_a_summary_that_says_model_calls_is_not_given_the_note_twice():
    said = tools.Tool(name="demo_said", summary="Asks the models. Costs MODEL CALLS", params=(), run=lambda a: None, read_only=True, calls_model=True)
    silent = _fake("demo_silent", lambda a: None, read_only=True, calls_model=True)
    assert mcp_server.describe(said) == "Asks the models. Costs MODEL CALLS"
    assert mcp_server.describe(silent) == "A fake. Spends model calls."


def test_the_hint_sets_are_pinned():
    """Which tools a client treats as destructive or open-world is a decision, so it is written out twice."""
    assert set(mcp_server.DESTRUCTIVE_TOOLS) == DESTRUCTIVE
    listed = {name for name, tool in tools.REGISTRY.items() if mcp_server.is_open_world(tool)}
    assert listed == OPEN_WORLD
    assert {name for name in tools.REGISTRY if name.startswith("trade_")} <= OPEN_WORLD
    assert all(name in tools.REGISTRY for name in DESTRUCTIVE | OPEN_WORLD)  # a rename cannot silently drop a hint


def test_input_schemas_come_from_the_registry():
    by_name = {tool.name: tool.input_schema for tool in _session(lambda client: client.list_tools()).tools}
    for name, source in tools.REGISTRY.items():
        schema = by_name[name]
        assert schema["type"] == "object", name
        assert schema["additionalProperties"] is False, name
        assert list(schema.get("properties", {})) == [p.name for p in source.params], name
        assert schema.get("required", []) == [p.name for p in source.params if p.required], name
    preview = by_name["trade_preview"]["properties"]
    assert preview["side"] == {"type": "string", "description": preview["side"]["description"], "enum": ["BUY", "SELL"]}
    assert preview["quantity"]["type"] == "integer"
    assert preview["price"]["type"] == "number"
    assert preview["exchange"]["type"] == "string" and preview["exchange"]["default"] == "NSE"
    assert by_name["dashboard_start"]["properties"]["fake"]["type"] == "boolean"
    assert by_name["status"]["properties"]["port"] == {"type": "integer", "description": tools.REGISTRY["status"].params[0].help, "default": 8700}
    kinds = by_name["screen"]["properties"]["kinds"]
    assert kinds["type"] == "array" and kinds["items"] == {"type": "string"}
    assert by_name["backtest"]["properties"]["rule"]["enum"] == ["trend", "persona", "both"]
    assert "default" not in by_name["backtest"]["properties"]["rule"]


def test_mcp_backtest_schema_has_a_symbols_array_and_date_strings():
    schema = {tool.name: tool.input_schema for tool in _session(lambda client: client.list_tools()).tools}["backtest"]
    props = schema["properties"]
    assert list(props) == ["symbols", "from", "to", "rule", "preset", "strategy", "saved", "curves"]
    assert props["symbols"]["type"] == "array" and props["symbols"]["items"] == {"type": "string"}
    assert schema["required"] == ["symbols"]
    for name in ("from", "to"):
        assert props[name]["type"] == "string" and "2024-01-31" in props[name]["description"]
    assert props["curves"]["type"] == "boolean" and "years" not in props and "symbol" not in props


def test_mcp_quote_and_screen_schemas():
    by_name = {tool.name: tool.input_schema for tool in _session(lambda client: client.list_tools()).tools}
    quote = by_name["quote"]
    assert list(quote["properties"]) == ["symbols"] and quote["required"] == ["symbols"]
    assert quote["properties"]["symbols"]["type"] == "array"
    props = by_name["screen"]["properties"]
    assert list(props) == ["kinds", "symbols", "sort", "descending", "limit"] and "required" not in by_name["screen"]
    assert "ret_1y" in props["sort"]["enum"] and "name" not in props["sort"]["enum"]
    assert props["descending"]["type"] == "boolean" and props["descending"]["default"] is True
    assert props["limit"]["type"] == "integer"


def test_a_many_parameter_with_choices_keeps_them_on_the_items(monkeypatch):
    params = (tools.Param("picks", str, "some of these", many=True, choices=("a", "b")), tools.Param("limit", float, "how many", required=False))
    monkeypatch.setitem(tools.REGISTRY, "demo_many", _fake("demo_many", lambda a: envelope.ok(a), params))
    schema = {t.name: t.input_schema for t in _session(lambda client: client.list_tools()).tools}["demo_many"]
    assert schema["required"] == ["picks"]
    assert schema["properties"]["picks"]["type"] == "array"
    assert schema["properties"]["picks"]["items"] == {"type": "string", "enum": ["a", "b"]}
    assert schema["properties"]["limit"]["type"] == "number"


def test_a_tool_registered_after_the_server_was_built_is_listed_and_callable(monkeypatch):
    async def work(client):
        monkeypatch.setitem(tools.REGISTRY, "demo_late", _fake("demo_late", lambda a: envelope.ok({"late": True})))
        listed = [t.name for t in (await client.list_tools(cache_mode="refresh")).tools]
        return listed, await client.call_tool("demo_late", {})

    listed, got = _session(work)
    assert "demo_late" in listed
    assert _envelope(got)["data"] == {"late": True}


# ---- calling --------------------------------------------------------------------------------------


def test_call_status_returns_envelope(quiet_status):
    got = _session(lambda client: client.call_tool("status", {}))
    assert got.is_error is False
    result = _envelope(got)
    assert result["ok"] is True
    assert result["data"]["dashboard"] == {"up": False, "port": 8700}
    assert set(result["data"]) == {"dashboard", "jobs", "data", "keys"}
    assert result["as_of"]
    assert quiet_status == [8700]


def test_a_json_null_for_an_optional_parameter_reaches_the_tool_as_absent(monkeypatch):
    seen: list[dict] = []
    params = (tools.Param("a", str, "an option", required=False), tools.Param("b", int, "another", required=False, default=3))
    monkeypatch.setitem(tools.REGISTRY, "demo_null", _fake("demo_null", lambda args: seen.append(dict(args)) or envelope.ok(args), params))
    got = _session(lambda client: client.call_tool("demo_null", {"a": None, "b": 7}))
    assert _envelope(got)["ok"] is True
    assert seen == [{"b": 7}]


def test_a_null_port_means_the_default_port(quiet_status):
    got = _session(lambda client: client.call_tool("status", {"port": None}))
    assert _envelope(got)["ok"] is True
    assert quiet_status == [8700]


def test_a_call_without_arguments_is_an_empty_argument_dict(monkeypatch):
    seen: list[dict] = []
    monkeypatch.setitem(tools.REGISTRY, "demo_none", _fake("demo_none", lambda args: seen.append(dict(args)) or envelope.ok(1)))
    assert _envelope(_session(lambda client: client.call_tool("demo_none")))["ok"] is True
    assert seen == [{}]


def test_stray_print_does_not_corrupt_the_session(monkeypatch, quiet_status, capsys):
    def noisy(args):
        print("noise")
        sys.stdout.write("more noise\n")
        return envelope.ok({"spoke": True})

    monkeypatch.setitem(tools.REGISTRY, "demo_noisy", _fake("demo_noisy", noisy))

    async def work(client):
        first = await client.call_tool("demo_noisy", {})
        second = await client.call_tool("status", {})
        third = await client.call_tool("demo_noisy", {})
        return first, second, third

    first, second, third = _session(work)
    capsys.readouterr()
    assert _envelope(first) == {**_envelope(first), "ok": True, "data": {"spoke": True}}
    assert "noise" not in first.content[0].text
    assert _envelope(second)["ok"] is True  # the session is still usable
    assert _envelope(third)["data"] == {"spoke": True}


def test_stray_print_goes_to_stderr_not_stdout(monkeypatch, capsys):
    def noisy(args):
        print("noise on stdout")
        return envelope.ok(1)

    monkeypatch.setitem(tools.REGISTRY, "demo_noisy2", _fake("demo_noisy2", noisy))
    capsys.readouterr()
    _session(lambda client: client.call_tool("demo_noisy2", {}))
    captured = capsys.readouterr()
    assert "noise on stdout" not in captured.out
    assert "noise on stdout" in captured.err
    assert sys.stdout is not sys.stderr  # the redirect was undone


def test_failure_sets_is_error(monkeypatch):
    monkeypatch.setitem(tools.REGISTRY, "demo_bad", _fake("demo_bad", lambda a: envelope.fail("nope", "try later")))
    got = _session(lambda client: client.call_tool("demo_bad", {}))
    assert got.is_error is True
    assert _envelope(got) == {"ok": False, "error": "nope", "hint": "try later"}


def test_a_tool_that_raises_is_a_failure_not_a_dead_session(monkeypatch, quiet_status):
    def boom(args):
        raise RuntimeError("secret detail")

    monkeypatch.setitem(tools.REGISTRY, "demo_boom", _fake("demo_boom", boom))

    async def work(client):
        return await client.call_tool("demo_boom", {}), await client.call_tool("status", {})

    bad, good = _session(work)
    assert bad.is_error is True
    assert _envelope(bad)["ok"] is False and "secret detail" not in bad.content[0].text
    assert good.is_error is False


def test_an_unknown_tool_is_a_failure_envelope():
    got = _session(lambda client: client.call_tool("no_such_tool", {}))
    assert got.is_error is True
    assert _envelope(got)["ok"] is False and "unknown tool" in _envelope(got)["error"]


def test_bad_arguments_are_a_failure_with_the_tools_own_message(quiet_status):
    got = _session(lambda client: client.call_tool("status", {"port": "eighty"}))
    assert got.is_error is True
    assert "port must be a whole number" in _envelope(got)["error"]


def test_an_argument_the_tool_does_not_have_is_an_error_not_silently_dropped(monkeypatch):
    ran: list[dict] = []
    monkeypatch.setattr(t_backtest, "_backtest", lambda args: ran.append(dict(args)) or envelope.ok({"text": "x"}))
    for args in ({"symbol": "SBIN"}, {"symbols": ["SBIN"], "years": 5}, {"symbols": ["SBIN"], "yeras": 5}):
        got = _session(lambda client, args=args: client.call_tool("backtest", args))
        assert got.is_error is True, args
        result = _envelope(got)
        assert result["ok"] is False and "unknown argument" in result["error"]
        assert "symbols, from, to, rule, preset, strategy, saved, curves" in result["hint"]  # what it does take
    assert ran == []  # the backtest never started
    ok_call = _session(lambda client: client.call_tool("backtest", {"symbols": ["SBIN"], "from": None}))  # a known option left null is still fine
    assert ok_call.is_error is False and ran == [{"symbols": ["SBIN"]}]  # (the server drops a null before the tool sees it)


def test_the_text_is_strict_ascii_json_even_with_nan_and_non_ascii(monkeypatch):
    monkeypatch.setitem(tools.REGISTRY, "demo_odd", _fake("demo_odd", lambda a: envelope.ok({"n": float("nan"), "price": "\u20b9100"})))
    got = _session(lambda client: client.call_tool("demo_odd", {}))
    text = got.content[0].text
    assert text.isascii() and "NaN" not in text
    assert json.loads(text)["data"] == {"n": None, "price": "\u20b9100"}


def test_a_result_that_is_not_an_envelope_is_still_one_text_block(monkeypatch):
    monkeypatch.setitem(tools.REGISTRY, "demo_plain", _fake("demo_plain", lambda a: [1, 2]))
    got = _session(lambda client: client.call_tool("demo_plain", {}))
    assert got.is_error is True
    assert len(got.content) == 1


def test_calls_run_one_at_a_time(monkeypatch):
    """The stdout redirect is process-wide, so two tools must never run together."""
    state = {"now": 0, "most": 0}
    guard = threading.Lock()

    def slow(args):
        with guard:
            state["now"] += 1
            state["most"] = max(state["most"], state["now"])
        time.sleep(0.05)
        with guard:
            state["now"] -= 1
        return envelope.ok(1)

    monkeypatch.setitem(tools.REGISTRY, "demo_slow", _fake("demo_slow", slow))

    async def work(client):
        results = []

        async def one():
            results.append(await client.call_tool("demo_slow", {}))

        async with anyio.create_task_group() as group:
            for _ in range(4):
                group.start_soon(one)
        return results

    results = _session(work)
    assert len(results) == 4 and all(_envelope(r)["ok"] for r in results)
    assert state["most"] == 1


def test_queued_calls_wait_for_the_lock_in_one_thread_not_one_each(monkeypatch):
    """With four calls queued, only one worker thread is taken, so the thread pool is left for other work."""
    real = mcp_server._run_one
    state = {"now": 0, "most": 0}
    guard = threading.Lock()

    def counted(name, args):
        with guard:
            state["now"] += 1
            state["most"] = max(state["most"], state["now"])
        try:
            return real(name, args)
        finally:
            with guard:
                state["now"] -= 1

    monkeypatch.setattr(mcp_server, "_run_one", counted)
    monkeypatch.setitem(tools.REGISTRY, "demo_queue", _fake("demo_queue", lambda a: time.sleep(0.05) or envelope.ok(1)))

    async def work(client):
        async with anyio.create_task_group() as group:
            for _ in range(4):
                group.start_soon(client.call_tool, "demo_queue", {})

    _session(work)
    assert state["most"] == 1
    assert mcp_server._ONE_THREAD.total_tokens == 1


def test_a_slow_tool_does_not_block_the_event_loop(monkeypatch):
    """A listing request is answered while a tool is still running."""
    release = threading.Event()
    monkeypatch.setitem(tools.REGISTRY, "demo_wait", _fake("demo_wait", lambda a: release.wait(10) and envelope.ok(1)))

    async def work(client):
        order: list[str] = []

        async def slow():
            await client.call_tool("demo_wait", {})
            order.append("tool")

        async with anyio.create_task_group() as group:
            group.start_soon(slow)
            await anyio.sleep(0.1)
            await client.list_tools()
            order.append("list")
            release.set()
        return order

    assert _session(work) == ["list", "tool"]


# ---- orders ---------------------------------------------------------------------------------------


class _FakeLimits:
    def __init__(self, mode: str, broker: str = "") -> None:
        self.mode, self.broker = mode, broker


def test_no_tool_sends_a_real_order(monkeypatch):
    confirms = [name for name in tools.REGISTRY if "confirm" in name]
    assert confirms == ["trade_confirm"]
    for name in tools.REGISTRY:
        assert not any(word in name for word in ("resume", "pin", "resolve", "settle", "send")), name

    desks: list[str] = []
    monkeypatch.setattr(t_trade, "_limits", lambda: _FakeLimits(LIVE, "zerodha"))
    monkeypatch.setattr(t_trade, "_desk", lambda: desks.append("built") or pytest.fail("a desk was built in live mode"))

    got = _session(lambda client: client.call_tool("trade_confirm", {"token": "tok-AbCd1234EfGh"}))
    assert got.is_error is True
    result = _envelope(got)
    assert result["ok"] is False and result["error"] == REAL_ORDERS_AT_CONSOLE
    assert "tok-AbCd1234EfGh" not in got.content[0].text
    assert desks == []


def test_a_live_preview_over_mcp_returns_no_token(monkeypatch):
    class View:
        ok, token, mode = True, "tok-AbCd1234EfGh", LIVE

        def lines(self):
            return ["BUY 5 SBIN at Rs 940.50", "confirm with: python -m athena.brokers confirm tok-AbCd1234EfGh"]

    class Desk:
        def preview(self, request):
            return View()

    monkeypatch.setattr(t_trade, "_limits", lambda: _FakeLimits(LIVE, "zerodha"))
    monkeypatch.setattr(t_trade, "_desk", lambda: (Desk(), object()))
    monkeypatch.setattr(t_status, "_probe_dashboard", lambda port: True)  # the preview wants the dashboard's live price
    args = {"symbol": "sbin", "side": "BUY", "quantity": 5, "price": 940.5, "reason": "a small starter position"}
    got = _session(lambda client: client.call_tool("trade_preview", args))
    assert got.is_error is False
    assert "tok-AbCd1234EfGh" not in got.content[0].text
    assert _envelope(got)["data"]["token"] is None


# ---- the command ----------------------------------------------------------------------------------


def test_mcp_is_a_subcommand_but_not_a_registry_tool():
    assert "mcp" not in tools.REGISTRY
    ns = cli.build_parser().parse_args(["mcp"])
    assert ns.command == "mcp"


def test_athena_mcp_calls_the_servers_main(monkeypatch):
    monkeypatch.setattr(mcp_server, "main", lambda: 7)
    assert cli.main(["mcp"]) == 7


def test_athena_mcp_without_the_sdk_is_a_failure_envelope(monkeypatch, capsys):
    def no_sdk(name):
        raise ModuleNotFoundError("No module named 'mcp'", name="mcp")  # what the import says with the SDK absent

    monkeypatch.setattr(cli, "importlib", types.SimpleNamespace(import_module=no_sdk))
    assert cli.main(["mcp"]) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["ok"] is False and result["hint"] == f"pip install {cli.MCP_REQUIREMENT}" == "pip install mcp==2.4.0"


@pytest.mark.parametrize("missing", ["mcp.server", "mcp_types", "anyio", "pydantic", "starlette", "httpx2"])
def test_a_missing_sdk_module_is_reported_as_the_missing_package(monkeypatch, capsys, missing):
    def no_module(name):
        raise ModuleNotFoundError(f"No module named {missing!r}", name=missing)

    monkeypatch.setattr(cli, "importlib", types.SimpleNamespace(import_module=no_module))
    assert cli.main(["mcp"]) == 1
    assert json.loads(capsys.readouterr().out)["ok"] is False


@pytest.mark.parametrize("name", ["athena.agent.nothing_here", "yaml", None])
def test_an_import_failure_that_is_not_the_sdk_is_not_hidden(monkeypatch, name):
    """A bug in Athena's own imports must show its traceback, not tell a person to install the SDK."""

    def broken(module):
        raise ImportError("cannot import name 'x'", name=name)

    monkeypatch.setattr(cli, "importlib", types.SimpleNamespace(import_module=broken))
    with pytest.raises(ImportError):
        cli.main(["mcp"])


def test_main_serves_stdio_and_returns_zero(monkeypatch):
    calls: list[str] = []

    class FakeServer:
        def create_initialization_options(self):
            calls.append("options")
            return "opts"

        async def run(self, read, write, options):
            calls.append(f"run {read} {write} {options}")

    class FakeStdio:
        async def __aenter__(self):
            return "R", "W"

        async def __aexit__(self, *exc):
            return False

    monkeypatch.setattr(mcp_server, "build_server", lambda: FakeServer())
    monkeypatch.setattr(mcp_server, "stdio_server", lambda: FakeStdio())
    assert mcp_server.main() == 0
    assert calls == ["options", "run R W opts"]


def test_main_moves_to_the_repository_root_before_it_serves(monkeypatch, tmp_path):
    """Every store is a path relative to the working directory, whatever directory the client started the server in."""
    root, elsewhere = tmp_path / "root", tmp_path / "elsewhere"
    root.mkdir()
    elsewhere.mkdir()
    monkeypatch.setattr(paths, "ROOT", root)
    monkeypatch.chdir(elsewhere)
    seen: list[Path] = []

    class FakeServer:
        def create_initialization_options(self):
            return "opts"

        async def run(self, read, write, options):
            seen.append(Path.cwd())

    class FakeStdio:
        async def __aenter__(self):
            return "R", "W"

        async def __aexit__(self, *exc):
            return False

    monkeypatch.setattr(mcp_server, "build_server", lambda: seen.append(Path.cwd()) or FakeServer())
    monkeypatch.setattr(mcp_server, "stdio_server", lambda: FakeStdio())
    assert mcp_server.main() == 0
    assert seen == [root.resolve(), root.resolve()]  # the server is built and run from the root


# ---- the real process -----------------------------------------------------------------------------

_NOISY_SERVER = textwrap.dedent(
    """
    import os, sys
    from athena.agent import envelope, mcp, tools

    def noisy(args):
        print("noise on stdout")
        sys.stdout.write("more noise\\n")
        os.write(1, b"raw noise on the descriptor\\n")
        return envelope.ok({"spoke": True})

    tools.load_all()
    tools.register(tools.Tool(name="demo_noisy", summary="A fake", params=(), run=noisy, read_only=True))
    raise SystemExit(mcp.main())
    """
)


def _child_env() -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(p for p in sys.path if p)
    return env


def test_the_real_wire_stays_clean_and_the_session_stays_usable(tmp_path):
    """A child process over real stdio: stray output on stdout and on descriptor 1 never reaches the wire."""
    from mcp.client.stdio import StdioServerParameters

    script = tmp_path / "noisy_server.py"
    script.write_text(_NOISY_SERVER, encoding="utf-8")
    params = StdioServerParameters(command=sys.executable, args=[str(script)], env=_child_env())

    async def go():
        with anyio.fail_after(60):
            async with Client(params) as client:
                first = await client.call_tool("demo_noisy", {})
                listing = await client.list_tools()
                second = await client.call_tool("demo_noisy", {})
                return first, listing, second

    first, listing, second = anyio.run(go)
    assert "demo_noisy" in {t.name for t in listing.tools}
    for got in (first, second):
        assert got.is_error is False
        assert json.loads(got.content[0].text)["data"] == {"spoke": True}
        assert "noise" not in got.content[0].text


def test_the_server_exits_cleanly_when_standard_input_is_closed():
    done = subprocess.run(
        [sys.executable, "-m", "athena.agent.mcp"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        env=_child_env(),
        timeout=60,
    )
    assert done.returncode == 0, done.stderr.decode("utf-8", "replace")
    assert b"Traceback" not in done.stderr
    assert done.stdout == b""


def test_the_server_exits_cleanly_when_the_input_pipe_is_closed_at_once():
    child = subprocess.Popen(
        [sys.executable, "-m", "athena.agent.mcp"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=_child_env(),
    )
    child.stdin.close()
    out, err = child.communicate(timeout=60)
    assert child.returncode == 0, err.decode("utf-8", "replace")
    assert b"Traceback" not in err
    assert out == b""
