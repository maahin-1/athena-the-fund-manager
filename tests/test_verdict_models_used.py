"""Which models answered each role is recorded in the verdict payload and shown in the chat's analyse result. Every model and the warehouse are fakes."""
from __future__ import annotations

import contextlib
import json
from datetime import timedelta

from athena.agent import tools
from athena.agent import t_research
from athena.agent.envelope import dumps
from athena.llm import envelope
from athena.verdicts.calibration import Calibration
from athena.verdicts.runner import VerdictRunner
from test_verdicts_runner import NOW, analysts, database

tools.load_all()


def _note(role: str, asked: str, answered: str, origin: str = "live") -> None:
    envelope.note_call(role=role, asked=asked, responding_model=answered, origin=origin, outcome="answered", attempts=[], usage="unknown")


class Noting:
    """An analyst that, like the metered client under it, notes the request it made in the active run."""

    def __init__(self, inner, calls):
        self._inner, self._calls = inner, calls
        self.packets = inner.packets

    def analyze(self, packet):
        for call in self._calls:
            _note(*call)
        return self._inner.analyze(packet)


def test_verdict_payload_carries_models_used(tmp_path):
    people = analysts()
    calls = [("specialist", "openrouter:a", "nvidia:b"), ("judge", "openai:gpt-5.4", "openai:gpt-5.4")]
    people = {name: Noting(analyst, calls if name == "quant_technical" else []) for name, analyst in people.items()}
    stored = VerdictRunner(database(tmp_path), people, Calibration(), lambda: NOW + timedelta(minutes=0), model="fake").make("TCS")
    rows = stored["payload"]["models_used"]
    assert [row["role"] for row in rows] == ["specialist", "judge"]
    specialist, judge = rows
    assert specialist["asked"] == "openrouter:a" and specialist["answered"] == ["nvidia:b"] and specialist["fallback"] is True
    assert judge["asked"] == "openai:gpt-5.4" and judge["fallback"] is False
    text = json.dumps(rows).lower()
    assert "http" not in text and "api_key" not in text and "authorization" not in text  # names of models only


def test_models_used_absent_calls_gives_empty_list(tmp_path):
    stored = VerdictRunner(database(tmp_path), analysts(), Calibration(), lambda: NOW, model="fake").make("TCS")
    assert stored["payload"]["models_used"] == []


def test_a_verdict_stored_before_models_used_existed_is_still_read(tmp_path):
    runner = VerdictRunner(database(tmp_path), analysts(), Calibration(), lambda: NOW, model="fake")
    runner.make("TCS")
    stored = runner.latest("TCS")
    assert "verdict" in stored["payload"]
    old = {key: value for key, value in stored["payload"].items() if key != "models_used"}
    assert t_research._verdict_view({**stored, "payload": old})["payload"] == old  # no key is invented for an old verdict
    assert "models_used" not in t_research._verdict_view({**stored, "payload": old})


def test_chat_verdict_result_lifts_models_used_from_the_payload():
    rows = [{"role": "specialist", "asked": "a:b", "answered": ["a:b"], "fallback": False, "from_cache": 0}]
    view = t_research._verdict_view({"symbol": "X", "made_at": None, "data_as_of": None, "payload": {"models_used": rows}})
    assert view["models_used"] == rows


def test_models_used_is_first_and_whole_before_the_cut_of_a_long_report(monkeypatch):
    from athena.chat import history

    @contextlib.contextmanager
    def fake_warehouse():
        class Fake:
            def universe(self, kind=None):
                return [{"symbol": "SBIN", "kind": "stock", "name": "State Bank of India", "isin": "INE062A01020"}]

        yield Fake()

    def main(argv):
        _note("specialist", "claude-code:sonnet", "claude-code:sonnet")
        print("long report " * 2000)
        return 0

    monkeypatch.setattr(t_research, "_warehouse", fake_warehouse)
    monkeypatch.setattr("athena.cli.main", main)
    got = tools.call("analyse", {"symbol": "SBIN"})
    text = dumps(got)
    assert len(text) > history.PAGE_TEXT_CHARS
    assert list(got["data"])[0] == "models_used"
    start = text.index('"models_used": ')
    decoder = json.JSONDecoder()
    parsed, end = decoder.raw_decode(text[start + len('"models_used": '):])
    assert start + len('"models_used": ') + end < history.PAGE_TEXT_CHARS and parsed[0]["role"] == "specialist"
    row = {"symbol": "X", "made_at": None, "data_as_of": None, "payload": {"models_used": parsed}}
    assert list(t_research._verdict_view(row))[0] == "models_used"


def test_chat_analyse_result_carries_models_used(monkeypatch):
    @contextlib.contextmanager
    def fake_warehouse():
        class Fake:
            def universe(self, kind=None):
                return [{"symbol": "SBIN", "kind": "stock", "name": "State Bank of India", "isin": "INE062A01020"}]

        yield Fake()

    def main(argv):
        _note("specialist", "claude-code:sonnet", "claude-code:sonnet")
        _note("specialist", "claude-code:sonnet", "nvidia:b")
        print("SBIN: a fresh analysis")
        return 0

    monkeypatch.setattr(t_research, "_warehouse", fake_warehouse)
    monkeypatch.setattr("athena.cli.main", main)
    got = tools.call("analyse", {"symbol": "SBIN"})
    assert got["ok"] is True and got["data"]["text"] == "SBIN: a fresh analysis"
    [row] = got["data"]["models_used"]
    assert row["role"] == "specialist" and row["asked"] == "claude-code:sonnet" and row["fallback"] is True
