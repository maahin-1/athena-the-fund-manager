"""The agent envelope, captured runs and the shared tool registry."""
from __future__ import annotations

import json
from datetime import datetime

import pytest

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
