"""A cache of tool results, kept until the data a tool read changes.

Only a read-only tool that the chat runs without a click, that spends no model call and that touches no broker is
cached, and only when it answered ``ok``. A result is served only while every store it was read from still has the
size and modification time it had then, so it is never shown across changed data. At most ``MAX_ENTRIES`` results
are kept, each for at most ``MAX_AGE_SECONDS``; the file is replaced in one step. Nothing here ever raises into a call:
a cache that cannot be read or written is a miss.
"""
from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable, Sequence
from pathlib import Path

from athena.agent import tools
from athena.chat import policy
from athena.ops.filelock import locked, write_json_atomic

FILE_NAME = "tool-cache.json"
MAX_ENTRIES = 64
MAX_AGE_SECONDS = 6 * 3600
MAX_ENTRY_CHARS = 200_000
MAX_FILE_CHARS = 2_000_000


def _warehouse() -> Path:
    from athena.warehouse import warehouse

    return Path(warehouse.DEFAULT_PATH)


def _fundamentals() -> Path:
    from athena.fundamentals import store

    return Path(store.DEFAULT_PATH)


def _reference() -> Path:
    from athena.reference import store

    return Path(store.DEFAULT_PATH)


# resolved at call time, so a test (or a changed default) is seen
SOURCES: dict[str, Callable[[], Path]] = {"warehouse": _warehouse, "fundamentals": _fundamentals, "reference": _reference}


def source_stamp(names: Sequence[str]) -> list[list] | None:
    """``[[name, mtime_ns, size], ...]`` for the named stores; None when any is unknown or missing."""
    stamp: list[list] = []
    for name in names:
        where = SOURCES.get(name)
        if where is None:
            return None
        try:
            info = where().stat()
        except OSError:
            return None
        stamp.append([name, info.st_mtime_ns, info.st_size])
    return stamp


def cacheable(name: str) -> bool:
    """Whether a call of this tool may be kept: it names its sources, is read-only, runs without a click, calls no model and is no broker tool."""
    tool = tools.load_all().get(name)
    rule = policy.RULES.get(name)
    return (
        tool is not None and rule is not None and bool(tool.cache_sources) and tool.read_only and not tool.calls_model
        and rule.policy is policy.Policy.RUN and not rule.broker and rule.confirm_if is None
    )


def _key(name: str, args: dict) -> str:
    text = json.dumps([name, args], sort_keys=True, default=str, ensure_ascii=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class ToolCache:
    def __init__(self, path: Path, *, now: Callable[[], float] = time.time) -> None:
        self.path = Path(path)
        self.now = now

    def _load(self) -> list[dict]:
        """The kept entries, oldest use first; empty when the file is missing or cannot be used."""
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            return []
        entries = data.get("entries") if isinstance(data, dict) else None
        if not isinstance(entries, list):
            return []
        return [e for e in entries if isinstance(e, dict) and isinstance(e.get("key"), str) and isinstance(e.get("result"), dict)
                and isinstance(e.get("stamp"), list) and isinstance(e.get("at"), int | float)]

    def _save(self, entries: list[dict]) -> None:
        entries = entries[-MAX_ENTRIES:]
        while entries and len(json.dumps({"entries": entries}, default=str)) > MAX_FILE_CHARS:
            entries = entries[1:]
        write_json_atomic(self.path, {"entries": entries}, default=str)

    def get(self, name: str, args: dict) -> dict | None:
        try:
            if not cacheable(name):
                return None
            stamp = source_stamp(tools.REGISTRY[name].cache_sources)
            if stamp is None:
                return None
            key, moment = _key(name, args), self.now()
            with locked(self.path):
                entries = self._load()
                found = next((e for e in entries if e["key"] == key), None)
                if found is None:
                    return None
                if found["stamp"] != stamp or moment - found["at"] >= MAX_AGE_SECONDS or moment < found["at"]:
                    self._save([e for e in entries if e["key"] != key])  # it will never be served again
                    return None
                self._save([*(e for e in entries if e["key"] != key), found])  # now the most recently used
            return {**found["result"], "cached": True}
        except Exception:  # noqa: BLE001 - a cache that fails is a miss
            return None

    def put(self, name: str, args: dict, result: dict, stamp: list[list]) -> None:
        try:
            if not cacheable(name) or result.get("ok") is not True:
                return
            if len(json.dumps(result, default=str, allow_nan=False)) > MAX_ENTRY_CHARS:
                return
            key = _key(name, args)
            record = {"key": key, "tool": name, "stamp": stamp, "at": self.now(), "result": json.loads(json.dumps(result, default=str, allow_nan=False))}
            with locked(self.path):
                entries = [e for e in self._load() if e["key"] != key]
                self._save([*entries, record])
        except Exception:  # noqa: BLE001 - never fails the call
            return


def cached_call(cache: ToolCache | None, call: Callable[[str, dict], dict], name: str, args: dict) -> tuple[dict, bool]:
    """Run ``call`` unless a kept result is still good. The stores are stamped before the call, so a change during it is never
    stored under the newer stamp. Only an ``ok`` answer is kept. Returns ``(result, hit)``."""
    if cache is None or not cacheable(name):
        return call(name, args), False
    hit = cache.get(name, args)
    if hit is not None:
        return hit, True
    stamp = source_stamp(tools.REGISTRY[name].cache_sources)
    result = call(name, args)
    if stamp is not None and result.get("ok") is True:
        cache.put(name, args, result, stamp)
    return result, False
