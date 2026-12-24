"""The chat job entry: JSON lines on standard output, one final line, and nothing else. A fake model; no real call."""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys

import pytest

from athena.agent import tools
from athena.chat import history, job, loop

tools.load_all()


class Fake:
    name = "fake"

    def __init__(self, *replies):
        self.replies = list(replies)

    def complete(self, system, user):
        item = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(item, Exception):
            raise item
        return item


def lines_of(text):
    return [json.loads(line) for line in text.splitlines()]


@pytest.fixture
def turn(tmp_path, monkeypatch):
    root = tmp_path / "chat"

    def go(request, llm, call=None):
        monkeypatch.setattr(loop, "chat_llm", lambda _settings: llm)
        if call is not None:
            monkeypatch.setattr(tools, "call", call)
        out = io.StringIO()
        raw = request if isinstance(request, str) else json.dumps(request)
        code = job.main(stdin=io.StringIO(raw), stdout=out, root=root, settings_path=tmp_path / "settings.json")
        return code, out.getvalue(), root

    return go


def fine(name, args):
    return {"ok": True, "data": {}, "as_of": "x"}


def test_job_prints_steps_then_one_done_line(turn):
    llm = Fake(json.dumps({"tool": "status", "args": {}, "say": "looking"}), json.dumps({"reply": "All is well."}))
    code, out, _root = turn({"kind": "message", "text": "how are things?"}, llm, call=fine)
    events = lines_of(out)
    assert code == 0
    assert [e["event"] for e in events] == ["step", "step", "done"]
    assert events[0]["tool"] == "status" and events[0]["say"] == "looking"
    assert events[-1] == {"event": "done", "reply": "All is well.", "card": None, "disclaimer": False, "steps": 2, "route": "model", "model": None}


def test_job_with_a_bad_request_prints_one_failed_line(turn):
    bad = ["not json", "[]", json.dumps({"kind": "message"}), json.dumps({"kind": "message", "text": "  "}),
           json.dumps({"kind": "message", "text": "a\x00b"}), json.dumps({"kind": "message", "text": "x" * 4001}),
           json.dumps({"kind": "confirm", "action": "nothex", "decision": "run"}),
           json.dumps({"kind": "confirm", "action": "0123456789abcdef", "decision": "maybe"}),
           json.dumps({"kind": "other", "text": "x"}), json.dumps({"kind": "message", "text": "x", "extra": 1})]
    for request in bad:
        code, out, _root = turn(request, Fake(json.dumps({"reply": "never"})))
        assert code == 0
        assert lines_of(out) == [{"event": "failed", "error": job.BAD_REQUEST}], request


def test_a_history_that_cannot_be_written_is_a_failed_line_without_the_error_text(turn, monkeypatch):
    def broken(*args, **kwargs):
        raise OSError("the disk says sk-secret-value-1234567890abcdef")

    monkeypatch.setattr(history, "append", broken)
    code, out, _root = turn({"kind": "message", "text": "hello"}, Fake(json.dumps({"reply": "hi"})))
    assert code == 0 and lines_of(out) == [{"event": "failed", "error": job.NOT_KEPT}]
    assert "secret" not in out


def test_job_stdout_has_only_protocol_lines(turn):
    def noisy(name, args):
        print("a library says hello")  # a tool that prints
        return fine(name, args)

    llm = Fake(json.dumps({"tool": "status", "args": {}, "say": ""}), json.dumps({"reply": "done"}))
    # as the program runs it: standard output is replaced by standard error before the turn starts
    real = sys.stdout
    sys.stdout = sys.stderr
    try:
        _code, out, _root = turn({"kind": "message", "text": "go"}, llm, call=noisy)
    finally:
        sys.stdout = real
    assert all(e["event"] in ("step", "done", "failed") for e in lines_of(out))
    assert "hello" not in out


def test_the_protocol_stream_takes_over_descriptor_one():
    code = (f"import sys\nsys.path[:0] = {sys.path!r}\nimport os\nfrom athena.chat import job\nstream = job.protocol_stream()\n"
            "print('stray print')\nos.write(1, b'stray fd write\\n')\n"
            "stream.write('{\"event\": \"done\"}\\n')\nstream.flush()\n")
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, timeout=60, check=False)
    assert done.stdout.decode().splitlines() == ['{"event": "done"}']
    assert b"stray" in done.stderr


NOISY = r'''
import importlib.abc, importlib.machinery, os, runpy, subprocess, sys
sys.path[:0] = {path!r}


class Noisy(importlib.abc.MetaPathFinder):
    """The first module the job imports prints, writes to descriptor 1 and starts a program that prints."""

    def find_spec(self, name, path, target=None):
        if name != "athena.agent.paths":
            return None
        spec = importlib.machinery.PathFinder.find_spec(name, path)
        real = spec.loader.exec_module

        def noisy(module):
            print("IMPORT NOISE")
            os.write(1, b"FD NOISE\n")
            subprocess.run([sys.executable, "-c", "print('GRANDCHILD NOISE')"], check=False)
            real(module)

        spec.loader.exec_module = noisy
        return spec


sys.meta_path.insert(0, Noisy())
runpy.run_module("athena.chat.job", run_name="__main__")
'''


def test_nothing_but_protocol_lines_reaches_stdout_whatever_is_imported_or_started(tmp_path):
    """Descriptor 1 is taken over before any athena module is imported, so an import that prints, a write to the descriptor and a
    program the job starts all land on standard error."""
    env = {**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONPATH": os.pathsep.join(sys.path)}
    done = subprocess.run([sys.executable, "-c", NOISY.format(path=sys.path)], input=b'{"kind": "other"}', capture_output=True, env=env, timeout=120, check=False)
    assert [json.loads(line) for line in done.stdout.decode().splitlines()] == [{"event": "failed", "error": job.BAD_REQUEST}], done.stdout
    for noise in (b"IMPORT NOISE", b"FD NOISE", b"GRANDCHILD NOISE"):
        assert noise in done.stderr, noise


def test_the_live_answer_is_cleaned_like_the_history(turn):
    key = "sk-" + "A1b2C3d4" * 4
    llm = Fake(json.dumps({"tool": "analyse", "args": {"symbol": key}, "say": f"using {key}"}))
    _code, out, _root = turn({"kind": "message", "text": "go"}, llm)
    assert key not in out and "A1b2C3d4" not in out
    llm = Fake(json.dumps({"reply": f"your key {key} is set"}))
    _code, out, _root = turn({"kind": "message", "text": "go"}, llm)
    assert key not in out and lines_of(out)[-1]["reply"] == "your key <redacted> is set"


def test_a_reply_is_cut_by_its_encoded_length_and_says_so(turn):
    emoji = "\U0001F600"  # twelve bytes as ASCII JSON
    _code, out, _root = turn({"kind": "message", "text": "hi"}, Fake(json.dumps({"reply": emoji * 20000})))
    final = lines_of(out)[-1]
    assert len(out.encode()) < 64 * 1024 and final["reply"].endswith(history.CUT_MARKER)
    assert set(final["reply"][: -len(history.CUT_MARKER)]) == {emoji}
    _code, out, _root = turn({"kind": "message", "text": "hi"}, Fake(json.dumps({"reply": "short"})))
    assert lines_of(out)[-1]["reply"] == "short"


def test_the_live_cut_and_the_history_cut_are_the_same_limit_and_marker():
    assert job.REPLY_CHARS == history.PAGE_TEXT_CHARS
    cut = history.cut("x" * 9000)
    assert cut == "x" * history.PAGE_TEXT_CHARS + history.CUT_MARKER
    assert history.cut("x" * 8000) == "x" * 8000


def test_a_card_carries_at_most_twenty_lines():
    card = loop.Card("0123456789abcdef", "tool", "backtest", "Run a backtest?", [f"line {n}" for n in range(30)])
    assert job.page_card(card)["lines"] == [f"line {n}" for n in range(20)]


def test_a_card_reaches_the_page_without_its_tool_or_arguments(turn):
    llm = Fake(json.dumps({"tool": "analyse", "args": {"symbol": "TCS"}, "say": "asking"}))
    _code, out, root = turn({"kind": "message", "text": "analyse TCS"}, llm)
    final = lines_of(out)[-1]
    assert final["event"] == "done" and final["reply"] is None
    assert set(final["card"]) == {"id", "kind", "title", "lines"}
    assert history.take_pending(final["card"]["id"], root) is not None  # the click has something to run


def test_a_key_in_the_reply_is_hidden_and_a_long_reply_is_cut(turn):
    text = "see https://x.test/a?key=SECRETVALUE1234 " + "\u20b9" * 20000
    _code, out, _root = turn({"kind": "message", "text": "hi"}, Fake(json.dumps({"reply": text})))
    assert "SECRETVALUE1234" not in out
    final = lines_of(out)[-1]
    assert len(final["reply"]) <= job.REPLY_CHARS and len(out) < 64 * 1024


def test_a_dismissed_card_prints_a_done_line_and_calls_no_model(turn):
    llm = Fake(json.dumps({"tool": "analyse", "args": {"symbol": "TCS"}}))
    _code, out, _root = turn({"kind": "message", "text": "analyse TCS"}, llm)
    card = lines_of(out)[-1]["card"]
    llm.replies = [RuntimeError("must not be called")]
    _code, out, _root = turn({"kind": "confirm", "action": card["id"], "decision": "dismiss"}, llm)
    assert lines_of(out)[-1]["event"] == "done"


def test_done_carries_route_and_model_badge(turn):
    llm = Fake(json.dumps({"reply": "hi"}))
    llm.last_source = "openrouter:qwen/qwen3-235b-a22b"
    _code, out, _root = turn({"kind": "message", "text": "hello"}, llm)

    final = lines_of(out)[-1]
    assert final["route"] == "model" and final["model"]["line"] == "Qwen" and final["model"]["provider"] == "openrouter"


QUOTE = {"ok": True, "data": {"rows": [{"symbol": "TCS", "name": "Tata Consultancy Services Limited", "close": 4000.0, "data_as_of": "2026-12-23"}]},
         "as_of": "x"}


def test_a_fast_answer_reports_route_fast_and_no_model(turn, monkeypatch):
    from athena.agent import t_research

    monkeypatch.setattr(t_research, "resolve_symbol", lambda name: "TCS")
    llm = Fake(RuntimeError("must not be called"))
    llm.last_source = "openrouter:qwen/qwen3-235b-a22b"
    made = []

    def call(name, args):
        made.append((name, args))
        return QUOTE

    _code, out, _root = turn({"kind": "message", "text": "price of tcs"}, llm, call=call)

    events = lines_of(out)
    assert made == [("quote", {"symbols": ["TCS"]})]
    assert [e["event"] for e in events] == ["step", "done"]
    assert events[-1]["route"] == "fast" and events[-1]["model"] is None and events[-1]["steps"] == 0 and "4,000.00" in events[-1]["reply"]


def test_always_use_model_turns_the_fast_path_off(turn, monkeypatch, tmp_path):
    from athena.agent import t_research

    monkeypatch.setattr(t_research, "resolve_symbol", lambda name: "TCS")
    history.save_chat_settings(history.ChatSettings(always_use_model=True), tmp_path / "settings.json")
    llm = Fake(json.dumps({"reply": "the model answered"}))
    llm.last_source = "nvidia:meta/llama-3.1-70b-instruct"
    made = []

    _code, out, _root = turn({"kind": "message", "text": "price of tcs"}, llm, call=lambda name, args: made.append(name) or QUOTE)

    final = lines_of(out)[-1]
    assert made == [] and final["route"] == "model" and final["reply"] == "the model answered" and final["model"]["line"] == "Llama"
