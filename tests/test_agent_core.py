"""The agent envelope, captured runs and the shared tool registry."""
from __future__ import annotations

import json
import os
from datetime import datetime

import pytest

from athena.llm import store
from athena.agent import capture, envelope, tools


def test_ok_and_fail_shapes():
    res = envelope.ok({"a": 1})
    assert set(res) == {"ok", "data", "as_of"}
    assert res["ok"] is True
    assert res["data"] == {"a": 1}
    datetime.fromisoformat(res["as_of"])
    assert envelope.fail("x", "y") == {"ok": False, "error": "x", "hint": "y"}
    assert envelope.fail("x") == {"ok": False, "error": "x", "hint": ""}


def test_dumps_is_ascii_and_nan_safe():
    text = envelope.dumps(envelope.ok({"n": float("nan"), "i": float("inf"), "s": "₹", "l": [float("-inf")]}))
    assert all(ord(ch) < 128 for ch in text)
    back = json.loads(text)
    assert back["data"]["n"] is None
    assert back["data"]["i"] is None
    assert back["data"]["l"] == [None]
    assert back["data"]["s"] == "₹"


def test_run_main_captures_stdout_and_exit():
    def good(argv):
        print('{"x": 1}')
        return 0

    got = capture.run_main(good, [])
    assert got == capture.Captured(0, '{"x": 1}\n', "")

    def exits(argv):
        raise SystemExit(2)

    assert capture.run_main(exits, []).code == 2

    def exits_none(argv):
        raise SystemExit(None)

    assert capture.run_main(exits_none, []).code == 0

    def noisy(argv):
        import sys

        print("out")
        print("err", file=sys.stderr)

    got = capture.run_main(noisy, ["a"])
    assert (got.code, got.out, got.err) == (0, "out\n", "err\n")


def test_run_main_passes_argv_and_propagates_errors():
    seen = []

    def main(argv):
        seen.append(list(argv))
        return 3

    assert capture.run_main(main, ("a", "b")).code == 3
    assert seen == [["a", "b"]]

    def boom(argv):
        raise RuntimeError("x")

    with pytest.raises(RuntimeError):
        capture.run_main(boom, [])


def test_as_data_json_or_text():
    assert capture.as_data('{"a": [1, 2]}\n') == {"a": [1, 2]}
    assert capture.as_data("[1]") == [1]
    assert capture.as_data("hello\nworld\n\n") == {"text": "hello\nworld"}
    assert capture.as_data("") == {"text": ""}


def test_the_configured_secret_values_are_read_again_after_five_minutes(monkeypatch):
    """A long-running server must start hiding a key that was added after it started."""
    now = [1000.0]
    settings = {"OPENAI_API_KEY": ""}
    reads: list[str] = []
    monkeypatch.setattr(tools, "_now", lambda: now[0])
    monkeypatch.setattr(tools, "read_setting", lambda name, *a, **k: reads.append(name) or settings.get(name, ""))
    monkeypatch.setattr(tools, "_secret_cache", None)
    text = "refused for sk-late-1234567890"
    assert tools.redact(text) == text  # no key is set yet
    first_reads = len(reads)
    assert first_reads == len(tools.SECRET_SETTINGS)

    settings["OPENAI_API_KEY"] = "sk-late-1234567890"
    now[0] += tools.SECRET_CACHE_SECONDS - 1
    assert tools.redact(text) == text  # still the earlier read: the settings file is not opened on every error
    assert len(reads) == first_reads

    now[0] += 1
    assert tools.redact(text) == "refused for <redacted>"
    assert len(reads) == 2 * first_reads
    assert tools.redact(text) == "refused for <redacted>" and len(reads) == 2 * first_reads  # and cached again


def test_clean_symbol():
    assert tools.clean_symbol(" sbin ") == "SBIN"
    assert tools.clean_symbol("M&M") == "M&M"
    assert tools.clean_symbol("BAJAJ-AUTO") == "BAJAJ-AUTO"
    for bad in ("SBIN;rm", "", "A" * 21, "-X", "AB\nC"):
        with pytest.raises(ValueError):
            tools.clean_symbol(bad)


def test_clean_symbol_refuses_anything_that_is_not_text():
    for bad in (None, 5, 1.5, b"SBIN", ["SBIN"], {"s": "SBIN"}):
        with pytest.raises(ValueError, match="not a symbol"):
            tools.clean_symbol(bad)  # type: ignore[arg-type]


@pytest.fixture
def clean_registry(monkeypatch):
    monkeypatch.setattr(tools, "REGISTRY", {})
    return tools.REGISTRY


def _tool(name="demo", run=None):
    return tools.Tool(
        name=name,
        summary="s",
        params=(tools.Param("symbol", str, "a symbol"),),
        run=run or (lambda args: envelope.ok(args)),
        read_only=True,
    )


def test_call_never_raises(clean_registry):
    def boom(args):
        raise KeyError("k")

    tools.register(_tool("boom", boom))
    res = tools.call("boom", {})
    assert res["ok"] is False
    assert res["error"].startswith("internal error")
    assert "KeyError" in res["error"]
    assert "--text" not in res["hint"]
    assert "python -m" in res["hint"]


def test_call_turns_known_errors_into_failures(clean_registry):
    from athena.contracts import AthenaError

    for exc in (AthenaError("a"), ValueError("b"), OSError("c")):
        def run(args, exc=exc):
            raise exc

        tools.register(_tool(f"t_{type(exc).__name__}", run))
        res = tools.call(f"t_{type(exc).__name__}", {})
        assert res["ok"] is False
        assert res["error"] == str(exc)


def test_call_catches_system_exit(clean_registry):
    for code in (2, 0, None, "bye"):
        def run(args, code=code):
            raise SystemExit(code)

        tools.register(_tool(f"exit_{code}", run))
        res = tools.call(f"exit_{code}", {})
        assert res["ok"] is False
        if code in (0, None):
            assert res["error"] == "the tool stopped without a result"
        else:
            assert res["error"] == f"the tool exited: {code}"
        assert res["hint"]


def test_call_hides_url_query_strings_in_errors(clean_registry):
    from athena.contracts import AthenaError

    cases = [
        (OSError("GET https://api.example.com/v1/x?apikey=SECRET&b=2 failed"),
         "GET https://api.example.com/v1/x?<redacted> failed"),
        (ValueError("bad 'http://host/p?token=abc' here"), "bad 'http://host/p?<redacted>' here"),
        (AthenaError("see https://h.io/a/b?x=1#frag then https://h.io/c?y=2"),
         "see https://h.io/a/b?<redacted> then https://h.io/c?<redacted>"),
        (OSError("Max retries exceeded with url: /quote?key=SECRET (Caused by X)"),
         "Max retries exceeded with url: /quote?<redacted> (Caused by X)"),
        (ValueError("no query https://host/path stays, and what? stays"), "no query https://host/path stays, and what? stays"),
    ]
    for i, (exc, expected) in enumerate(cases):
        def run(args, exc=exc):
            raise exc

        tools.register(_tool(f"leak_{i}", run))
        res = tools.call(f"leak_{i}", {})
        assert res["error"] == expected
        assert "SECRET" not in res["error"]


def test_hide_queries_is_public_and_leaves_plain_text_alone():
    assert tools.hide_queries("https://h/x?apikey=SECRET") == "https://h/x?<redacted>"
    assert tools.hide_queries("with url: /quote?apikey=SECRET (x)") == "with url: /quote?<redacted> (x)"
    assert tools.hide_queries("nothing to hide") == "nothing to hide"


def test_call_hides_a_query_string_in_a_system_exit_message(clean_registry):
    def run(args):
        raise SystemExit("https://h.io/x?key=SECRET")

    tools.register(_tool("exit_url", run))
    assert tools.call("exit_url", {})["error"] == "the tool exited: https://h.io/x?<redacted>"


def test_call_runs_the_tool_and_unknown_name_fails(clean_registry):
    tools.register(_tool("echo"))
    assert tools.call("echo", {"symbol": "X"})["data"] == {"symbol": "X"}
    res = tools.call("nope", {})
    assert res["ok"] is False


def test_register_refuses_duplicates(clean_registry):
    first = tools.register(_tool("dup"))
    assert first is clean_registry["dup"]
    with pytest.raises(ValueError):
        tools.register(_tool("dup"))


def test_cli_path():
    assert _tool("trade_preview").cli_path == ["trade", "preview"]
    assert _tool("jobs_status").cli_path == ["jobs", "status"]
    assert _tool("status").cli_path == ["status"]
    assert _tool("research_stock").cli_path == ["research_stock"]


# ---- redaction ---------------------------------------------------------------------------------

FAKE_KEY = "sk-test-1234567890"


@pytest.fixture
def configured_key(monkeypatch):
    """A fake settings lookup that holds one key value, and the names it was asked for."""
    asked: list[str] = []

    def fake(name, *args, **kwargs):
        asked.append(name)
        return FAKE_KEY if name == "NVIDIA_API_KEY" else ""

    monkeypatch.setattr(tools, "read_setting", fake)
    monkeypatch.setattr(tools, "_secret_cache", None)
    return asked


def test_redact_hides_url_query_strings():
    assert tools.redact("GET https://h/x?apikey=SECRET failed") == "GET https://h/x?<redacted> failed"
    assert tools.redact("with url: /quote?key=SECRET (x)") == "with url: /quote?<redacted> (x)"
    assert tools.redact("nothing to hide") == "nothing to hide"
    assert tools.hide_queries("https://h/x?apikey=SECRET") == "https://h/x?<redacted>"


def test_redact_hides_url_userinfo():
    assert tools.redact("GET https://user:pass@host.io/p failed") == "GET https://<redacted>@host.io/p failed"
    assert tools.redact("http://onlytoken@host.io") == "http://<redacted>@host.io"
    assert tools.redact("https://u:p@h.io/a?k=1") == "https://<redacted>@h.io/a?<redacted>"
    assert tools.redact("https://host.io/@name stays, and mail me@host.io stays") == "https://host.io/@name stays, and mail me@host.io stays"
    assert tools.redact("https://u:p@ss@host.io/x") == "https://<redacted>@host.io/x"


def test_redact_hides_bearer_tokens():
    assert tools.redact("sent Authorization: Bearer abc.DEF-123_x= and failed") == "sent Authorization: <redacted> and failed"
    assert tools.redact("sent Bearer abc.DEF-123_x= and failed") == "sent Bearer <redacted> and failed"
    assert tools.redact("header bearer  xyz789 end") == "header bearer <redacted> end"
    assert tools.redact("Bearer <redacted>") == "Bearer <redacted>"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("api_key=abc123", "api_key=<redacted>"),
        ("apikey: abc123 next", "apikey: <redacted> next"),
        ("KEY = abc", "KEY = <redacted>"),
        ("token=abc&x=1", "token=<redacted>&x=1"),
        ("Secret: s3cr3t, then", "Secret: <redacted>, then"),
        ("password='hunter 2' end", "password=<redacted> end"),
        ('access_token="a b"', "access_token=<redacted>"),
        ("OPENROUTER_API_KEY=sk-live-xyz", "OPENROUTER_API_KEY=<redacted>"),
        ("{'api-key': 'abc'}", "{'api-key': <redacted>}"),
        ("the key was not found", "the key was not found"),
        ("keyboard: 6 and tokens: 7", "keyboard: 6 and tokens: 7"),
        ("monkey: 5", "monkey: <redacted>"),  # over-redaction is accepted: a name that ends in key is hidden
        ("key=<redacted>", "key=<redacted>"),
        ("note: key=abc", "note: key=<redacted>"),  # a name that is not secret does not swallow the value after it
    ],
)
def test_redact_hides_key_value_pairs(text, expected):
    assert tools.redact(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ('{"jwtToken": "abc12345", "refreshToken": "def67890"}', '{"jwtToken": <redacted>, "refreshToken": <redacted>}'),
        ("X-PrivateKey: pk123456", "X-PrivateKey: <redacted>"),
        ("X-SessionToken: st123", "X-SessionToken: <redacted>"),
        ("X-AppKey: ak1", "X-AppKey: <redacted>"),
        ("clientSecret=cs999&next=1", "clientSecret=<redacted>&next=1"),
        ("ANGEL_PIN=1234 and totp: 123456", "ANGEL_PIN=<redacted> and totp: <redacted>"),
        ("Authorization: token kiteKEY:kiteTOK", "Authorization: <redacted>"),
        ("Authorization: Basic dXNlcjpwYXNz failed", "Authorization: <redacted> failed"),
        ('{"Authorization": "Bearer abc"}', '{"Authorization": <redacted>}'),
        ("authorization=Bearer abc.def", "authorization=<redacted>"),
        ("Proxy-Authorization: Basic abc", "Proxy-Authorization: <redacted>"),
        ("sent Bearer abc.def to the broker", "sent Bearer <redacted> to the broker"),
    ],
)
def test_redact_hides_broker_credential_and_header_shapes(text, expected):
    assert tools.redact(text) == expected


def test_redact_is_linear_on_long_hostile_text():
    import time

    for text in ("a_a_" * 13000, "key=" * 13000, "a-" * 25000, 'token="' * 7000, "Authorization: " * 3500):
        started = time.perf_counter()
        out = tools.redact(text)
        assert time.perf_counter() - started < 0.5, text[:12]
        assert len(out) <= 2 * tools.REDACT_MAX_CHARS  # a replacement can be longer than what it hides


def test_redact_truncates_long_text_with_a_note():
    out = tools.redact("x " * 30000)
    assert out.endswith("[truncated]")
    assert len(out) < tools.REDACT_MAX_CHARS + 50


def test_redact_hides_a_configured_value_that_sits_across_the_cut(monkeypatch):
    value = "sk-test-1234567890"
    monkeypatch.setattr(tools, "read_setting", lambda name, *a, **k: value if name == "OPENAI_API_KEY" else "")
    monkeypatch.setattr(tools, "_secret_cache", None)
    text = "x" * (tools.REDACT_MAX_CHARS - 5) + value
    out = tools.redact(text)
    assert "sk-t" not in out and "sk-" not in out


def test_redact_hides_the_configured_key_values_and_only_replaces_them(configured_key):
    assert tools.redact(f"401 for {FAKE_KEY} on x, again {FAKE_KEY}") == "401 for <redacted> on x, again <redacted>"
    assert set(configured_key) == set(tools.SECRET_SETTINGS)


def test_the_settings_whose_values_are_hidden_include_every_broker_credential():
    expected = {
        "OPENROUTER_API_KEY", "NVIDIA_API_KEY", "OPENAI_API_KEY",
        "KITE_API_KEY", "KITE_ACCESS_TOKEN", "KITE_API_SECRET", "ANGEL_API_KEY", "ANGEL_TOTP_SECRET", "ANGEL_PIN",
        "GROWW_ACCESS_TOKEN", "ICICI_APP_KEY", "ICICI_SECRET_KEY", "ICICI_SESSION_TOKEN",
        "UPSTOX_ACCESS_TOKEN", "UPSTOX_API_KEY", "UPSTOX_API_SECRET",
    }
    assert set(tools.SECRET_SETTINGS) == expected


def test_redact_hides_a_broker_credential_value_wherever_it_appears(monkeypatch):
    monkeypatch.setattr(tools, "read_setting", lambda name, *a, **k: "kite-access-98765" if name == "KITE_ACCESS_TOKEN" else "1234")
    monkeypatch.setattr(tools, "_secret_cache", None)
    assert tools.redact("failed for kite-access-98765 (pin 1234)") == "failed for <redacted> (pin 1234)"  # 1234 is under 8 characters: kept


def test_redact_reads_the_settings_once_per_process(configured_key):
    tools.redact("a")
    tools.redact("b")
    assert len(configured_key) == len(tools.SECRET_SETTINGS)


def test_redact_skips_values_shorter_than_eight_characters(monkeypatch):
    monkeypatch.setattr(tools, "read_setting", lambda name, *a, **k: "short")
    monkeypatch.setattr(tools, "_secret_cache", None)
    assert tools.redact("a short value stays") == "a short value stays"


def test_redact_survives_an_unreadable_settings_file(monkeypatch):
    def broken(name, *a, **k):
        raise PermissionError("locked")

    monkeypatch.setattr(tools, "read_setting", broken)
    monkeypatch.setattr(tools, "_secret_cache", None)
    assert tools.redact("token=abc") == "token=<redacted>"


def test_call_redacts_every_kind_in_error_text(clean_registry, configured_key):
    from athena.contracts import AthenaError

    text = f"bad {FAKE_KEY} via https://u:p@h.io/x?a=SECRET with Bearer TOK12345 and password=hunter22"
    for i, exc in enumerate((AthenaError(text), ValueError(text), OSError(text), SystemExit(text))):
        def run(args, exc=exc):
            raise exc

        tools.register(_tool(f"redact_{i}", run))
        res = tools.call(f"redact_{i}", {})
        assert res["ok"] is False
        for leaked in (FAKE_KEY, "u:p", "SECRET", "TOK12345", "hunter22"):
            assert leaked not in res["error"], (i, leaked)


def test_tools_lists_every_registered_tool_sorted():
    tools.load_all()
    result = tools.call("tools", {})
    assert result["ok"] is True
    rows = result["data"]
    assert [row["name"] for row in rows] == sorted(tools.REGISTRY)
    for row in rows:
        source = tools.REGISTRY[row["name"]]
        assert row == {"name": source.name, "summary": source.summary, "read_only": source.read_only, "calls_model": source.calls_model}
    assert {"tools", "agents_setup", "status", "trade_kill"} <= {row["name"] for row in rows}


def test_tools_is_read_only_and_takes_no_arguments():
    tools.load_all()
    tool = tools.REGISTRY["tools"]
    assert tool.read_only is True and tool.calls_model is False and tool.params == ()
    assert tool.cli_path == ["tools"]


def test_the_unknown_tool_hint_points_at_a_command_that_exists(capsys):
    from athena.agent import cli

    tools.load_all()
    assert "athena tools" in tools.call("no_such_tool", {})["hint"]
    assert cli.main(["tools"]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["ok"] is True and [row["name"] for row in printed["data"]] == sorted(tools.REGISTRY)


def test_redact_hides_a_key_stored_from_the_dashboard_and_reads_it_again(monkeypatch, tmp_path):
    now = [1000.0]
    keys = tmp_path / ".athena" / "keys.json"
    monkeypatch.setattr(tools, "_now", lambda: now[0])
    monkeypatch.setattr(tools, "KEYS_PATH", keys)
    monkeypatch.setattr(tools, "_secret_cache", None)
    text = "refused for stored-value-1234567890 and short12"
    assert tools.redact(text) == text  # nothing is stored yet

    store.set_key("OPENAI_API_KEY", "stored-value-1234567890", keys)
    store.set_key("NVIDIA_API_KEY", "short12", keys)
    now[0] += tools.SECRET_CACHE_SECONDS

    assert tools.redact(text) == "refused for <redacted> and short12"  # under 8 characters: kept


def test_a_key_stored_while_running_is_redacted_at_once(monkeypatch, tmp_path):
    """The dashboard stores a key in one process; every other warm process must hide it before the next cache read is due."""
    keys = tmp_path / ".athena" / "keys.json"
    monkeypatch.setattr(tools, "_now", lambda: 1000.0)
    monkeypatch.setattr(tools, "KEYS_PATH", keys)
    monkeypatch.setattr(tools, "_secret_cache", None)
    text = "refused for stored-value-1234567890 and other-value-1234567890"
    assert tools.redact(text) == text  # no key file yet

    store.set_key("OPENAI_API_KEY", "stored-value-1234567890", keys)
    assert tools.redact(text) == "refused for <redacted> and other-value-1234567890"
    store.set_key("NVIDIA_API_KEY", "other-value-1234567890", keys)
    assert tools.redact(text) == "refused for <redacted> and <redacted>"


def test_reset_secret_cache_reads_the_keys_again(monkeypatch, tmp_path):
    monkeypatch.setattr(tools, "KEYS_PATH", tmp_path / ".athena" / "keys.json")
    settings = {"OPENAI_API_KEY": ""}
    monkeypatch.setattr(tools, "_now", lambda: 1000.0)
    monkeypatch.setattr(tools, "read_setting", lambda name, *a, **k: settings.get(name, ""))
    monkeypatch.setattr(tools, "_secret_cache", None)
    text = "refused for sk-late-1234567890"
    assert tools.redact(text) == text
    settings["OPENAI_API_KEY"] = "sk-late-1234567890"
    assert tools.redact(text) == text  # cached
    tools.reset_secret_cache()
    assert tools.redact(text) == "refused for <redacted>"


@pytest.fixture
def stored_keys(monkeypatch, tmp_path):
    """A key store in a temporary folder, a clock that stands still and no key in the settings."""
    keys = tmp_path / ".athena" / "keys.json"
    monkeypatch.setattr(tools, "_now", lambda: 1000.0)
    monkeypatch.setattr(tools, "KEYS_PATH", keys)
    monkeypatch.setattr(tools, "read_setting", lambda name, *a, **k: "")
    monkeypatch.setattr(tools, "_secret_cache", None)
    return keys


def test_a_key_store_that_cannot_be_read_keeps_the_values_already_hidden(stored_keys):
    store.set_key("OPENAI_API_KEY", "stored-value-1234567890", stored_keys)
    text = "refused for stored-value-1234567890"
    assert tools.redact(text) == "refused for <redacted>"

    stored_keys.write_text("not json", encoding="utf-8")
    assert tools.redact(text) == "refused for <redacted>"
    tools.reset_secret_cache()  # asking for a fresh read does not drop them either
    assert tools.redact(text) == "refused for <redacted>"


def test_a_failed_key_read_is_tried_again_at_the_next_use(stored_keys, monkeypatch):
    store.set_key("OPENAI_API_KEY", "stored-value-1234567890", stored_keys)
    real = tools.load_stored_keys
    failures = [OSError("locked for a moment")]

    def locked_once(path):
        if failures:
            raise failures.pop()
        return real(path)

    monkeypatch.setattr(tools, "load_stored_keys", locked_once)
    text = "refused for stored-value-1234567890"
    assert tools.redact(text) == text  # nothing known yet, and the read failed
    assert tools.redact(text) == "refused for <redacted>"  # the file is unchanged and the clock stands: still read again


def test_a_key_store_replaced_with_one_of_the_same_size_and_time_is_read_again(stored_keys):
    store.set_key("OPENAI_API_KEY", "first-value-1234567890", stored_keys)
    text = "refused for first-value-1234567890 and other-value-1234567890"
    assert tools.redact(text) == "refused for <redacted> and other-value-1234567890"
    before = stored_keys.stat()

    store.set_key("OPENAI_API_KEY", "other-value-1234567890", stored_keys)  # written as a new file and moved into place
    os.utime(stored_keys, ns=(before.st_atime_ns, before.st_mtime_ns))
    after = stored_keys.stat()
    assert (after.st_size, after.st_mtime_ns) == (before.st_size, before.st_mtime_ns)

    assert "other-value-1234567890" not in tools.redact(text)


def test_schema_module_needs_no_mcp_sdk(monkeypatch):
    """The chat describes its tools with this module, and must work where the MCP SDK is not installed."""
    import importlib
    import sys

    tools.load_all()
    from athena.agent import mcp as mcp_server

    expected = mcp_server.input_schema(tools.REGISTRY["backtest"])
    monkeypatch.setitem(sys.modules, "mcp", None)  # None in sys.modules makes the import raise
    monkeypatch.setitem(sys.modules, "mcp_types", None)
    monkeypatch.delitem(sys.modules, "athena.agent.schema", raising=False)
    schema = importlib.import_module("athena.agent.schema")
    assert schema.input_schema(tools.REGISTRY["backtest"]) == expected
