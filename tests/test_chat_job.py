"""The chat job entry: JSON lines on standard output, one final line, and nothing else. A fake model; no real call."""
from __future__ import annotations

import io
import json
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
    assert events[-1] == {"event": "done", "reply": "All is well.", "card": None, "disclaimer": False, "steps": 2}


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
