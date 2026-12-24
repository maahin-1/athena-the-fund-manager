"""The chat's tool-result cache: tmp stores, a fake clock and a fake tool runner. No model, broker or network is used."""
from __future__ import annotations

import json
import os

import pytest

from athena.agent import tools
from athena.chat import policy, toolcache
from athena.chat.toolcache import MAX_AGE_SECONDS, MAX_ENTRIES, ToolCache, cacheable, cached_call, source_stamp

tools.load_all()


class Clock:
    def __init__(self):
        self.t = 1_000_000.0

    def __call__(self):
        return self.t


class Call:
    def __init__(self, result=None):
        self.made = []
        self.result = result

    def __call__(self, name, args):
        self.made.append((name, args))
        if self.result is not None:
            return self.result
        return {"ok": True, "data": {"n": len(self.made)}, "as_of": "2026-12-24"}


@pytest.fixture(autouse=True)
def stores(tmp_path, monkeypatch):
    found = {}
    for name in ("warehouse", "fundamentals", "reference"):
        path = tmp_path / f"{name}.db"
        path.write_text("data", encoding="utf-8")
        found[name] = path
        monkeypatch.setitem(toolcache.SOURCES, name, lambda path=path: path)
    return found


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def cache(tmp_path, clock):
    return ToolCache(tmp_path / "chat" / toolcache.FILE_NAME, now=clock)


def test_the_same_call_twice_runs_the_tool_once(cache):
    call = Call()

    first, hit1 = cached_call(cache, call, "quote", {"symbols": ["SBIN"]})
    second, hit2 = cached_call(cache, call, "quote", {"symbols": ["SBIN"]})

    assert len(call.made) == 1 and (hit1, hit2) == (False, True)
    assert second["cached"] is True and "cached" not in first and second["as_of"] == first["as_of"]


def test_argument_order_does_not_change_the_key(cache):
    call = Call()

    cached_call(cache, call, "screen", {"sort": "ret_1y", "limit": 5})
    _, hit = cached_call(cache, call, "screen", {"limit": 5, "sort": "ret_1y"})

    assert hit is True and len(call.made) == 1


def test_a_changed_source_file_is_a_miss(cache, stores):
    call = Call()
    cached_call(cache, call, "quote", {"symbols": ["SBIN"]})

    stores["warehouse"].write_text("new data, longer", encoding="utf-8")
    _, hit = cached_call(cache, call, "quote", {"symbols": ["SBIN"]})

    assert hit is False and len(call.made) == 2


def test_a_missing_source_is_never_cached(cache, stores):
    stores["warehouse"].unlink()
    call = Call()

    assert source_stamp(["warehouse"]) is None
    cached_call(cache, call, "quote", {"symbols": ["SBIN"]})
    _, hit = cached_call(cache, call, "quote", {"symbols": ["SBIN"]})

    assert hit is False and len(call.made) == 2 and not cache.path.exists()


def test_a_failed_result_is_never_cached(cache):
    call = Call({"ok": False, "error": "no data yet"})

    cached_call(cache, call, "quote", {"symbols": ["SBIN"]})
    _, hit = cached_call(cache, call, "quote", {"symbols": ["SBIN"]})

    assert hit is False and len(call.made) == 2 and not cache.path.exists()


@pytest.mark.parametrize("name", ["brokers_portfolio", "trade_book", "analyse", "verdict", "backtest", "jobs_run"])
def test_broker_model_and_confirm_tools_are_never_cacheable(name, cache):
    assert cacheable(name) is False
    call = Call()
    cached_call(cache, call, name, {})
    _, hit = cached_call(cache, call, name, {})
    assert hit is False and len(call.made) == 2


def test_every_cacheable_tool_is_read_only_run_and_not_broker():
    found = [name for name in tools.REGISTRY if cacheable(name)]

    assert {"quote", "screen", "search", "fundamentals", "valuation", "research"} <= set(found)
    for name in found:
        tool, rule = tools.REGISTRY[name], policy.RULES[name]
        assert tool.read_only and not tool.calls_model and tool.cache_sources
        assert rule.policy is policy.Policy.RUN and not rule.broker


def test_the_sources_are_declared_as_the_plan_says():
    declared = {name: tools.REGISTRY[name].cache_sources for name in ("quote", "screen", "search", "fundamentals", "valuation", "research")}

    assert declared == {
        "quote": ("warehouse",), "screen": ("warehouse",), "search": ("warehouse",),
        "fundamentals": ("fundamentals", "warehouse"),
        "valuation": ("fundamentals", "reference", "warehouse"), "research": ("fundamentals", "reference", "warehouse"),
    }


def test_an_entry_expires_after_six_hours(cache, clock):
    call = Call()
    cached_call(cache, call, "quote", {"symbols": ["SBIN"]})

    clock.t += MAX_AGE_SECONDS - 1
    assert cached_call(cache, call, "quote", {"symbols": ["SBIN"]})[1] is True
    clock.t += MAX_AGE_SECONDS  # six hours after the last write; a hit does not extend an entry's life
    _, hit = cached_call(cache, call, "quote", {"symbols": ["SBIN"]})

    assert hit is False and len(call.made) == 2


def test_the_least_recently_used_entry_goes_first_past_64(cache):
    call = Call()
    for n in range(MAX_ENTRIES):
        cached_call(cache, call, "search", {"text": f"q{n}"})
    cached_call(cache, call, "search", {"text": "q0"})  # q0 is used again, so q1 is now the oldest
    cached_call(cache, call, "search", {"text": "new"})

    kept = [entry["key"] for entry in json.loads(cache.path.read_text(encoding="utf-8"))["entries"]]
    assert len(kept) == MAX_ENTRIES
    assert cache.get("search", {"text": "q0"}) is not None
    assert cache.get("search", {"text": "q1"}) is None
    assert cache.get("search", {"text": "new"}) is not None


def test_an_oversized_result_is_not_kept(cache):
    call = Call({"ok": True, "data": {"text": "x" * (toolcache.MAX_ENTRY_CHARS + 1)}, "as_of": "x"})

    cached_call(cache, call, "screen", {})
    _, hit = cached_call(cache, call, "screen", {})

    assert hit is False and len(call.made) == 2 and not cache.path.exists()


def test_an_unreadable_cache_file_reads_as_empty_and_is_replaced(cache):
    cache.path.parent.mkdir(parents=True)
    cache.path.write_bytes(b"\xff{not json")
    call = Call()

    assert cache.get("quote", {"symbols": ["SBIN"]}) is None
    cached_call(cache, call, "quote", {"symbols": ["SBIN"]})

    assert json.loads(cache.path.read_text(encoding="utf-8"))["entries"][0]["tool"] == "quote"
    assert cached_call(cache, call, "quote", {"symbols": ["SBIN"]})[1] is True


def test_a_write_failure_never_fails_the_call(cache, monkeypatch):
    def broken(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(toolcache, "write_json_atomic", broken)
    call = Call()

    result, hit = cached_call(cache, call, "quote", {"symbols": ["SBIN"]})

    assert result["ok"] is True and hit is False and not cache.path.exists()


def test_the_stamp_is_taken_before_the_call(cache, stores):
    class Changing(Call):
        def __call__(self, name, args):
            stores["warehouse"].write_text("changed while the tool ran", encoding="utf-8")
            return super().__call__(name, args)

    call = Changing()
    cached_call(cache, call, "quote", {"symbols": ["SBIN"]})
    _, hit = cached_call(cache, call, "quote", {"symbols": ["SBIN"]})

    assert hit is False  # what was stored carries the older stamp, so it is not served for the changed data


def test_a_research_answer_with_a_failed_part_is_not_kept(cache):
    broken = {"ok": True, "data": {"fundamentals": {"x": 1}, "valuation": {"error": "store busy"}, "verdict": {"y": 2}}, "as_of": "x"}
    call = Call(broken)

    cached_call(cache, call, "research", {"symbol": "SBIN"})
    _, hit = cached_call(cache, call, "research", {"symbol": "SBIN"})

    assert hit is False and len(call.made) == 2 and not cache.path.exists()


def test_a_research_answer_with_every_part_is_kept(cache):
    whole = {"ok": True, "data": {"fundamentals": {"x": 1}, "valuation": {"z": 3}, "verdict": {"y": 2}}, "as_of": "x"}
    call = Call(whole)

    cached_call(cache, call, "research", {"symbol": "SBIN"})
    _, hit = cached_call(cache, call, "research", {"symbol": "SBIN"})

    assert hit is True and len(call.made) == 1


def test_a_result_with_nan_is_kept_with_none_in_its_place(cache):
    row = {"symbol": "SBIN", "pe": float("nan"), "pb": float("inf"), "close": 1.5}
    call = Call({"ok": True, "data": [row], "as_of": "x"})

    cached_call(cache, call, "screen", {})
    second, hit = cached_call(cache, call, "screen", {})

    assert hit is True and len(call.made) == 1
    assert second["data"] == [{"symbol": "SBIN", "pe": None, "pb": None, "close": 1.5}]


def test_a_change_in_the_wal_sidecar_is_a_miss(cache, stores):
    call = Call()
    cached_call(cache, call, "quote", {"symbols": ["SBIN"]})
    assert cached_call(cache, call, "quote", {"symbols": ["SBIN"]})[1] is True

    stores["warehouse"].with_name("warehouse.db.wal").write_text("a write not yet in the file", encoding="utf-8")
    _, hit = cached_call(cache, call, "quote", {"symbols": ["SBIN"]})

    assert hit is False and len(call.made) == 2
    assert source_stamp(["warehouse"])[0][3] is not None


def test_history_no_longer_imports_the_tool_cache():
    from athena.chat import history

    assert history.TOOL_CACHE_FILE == toolcache.FILE_NAME == "tool-cache.json"
    assert not hasattr(history, "toolcache")


def test_the_cache_file_is_json_in_the_chat_folder(cache):
    cached_call(cache, Call(), "quote", {"symbols": ["SBIN"]})

    assert os.path.basename(cache.path) == "tool-cache.json"
    assert set(json.loads(cache.path.read_text(encoding="utf-8"))) == {"entries"}
