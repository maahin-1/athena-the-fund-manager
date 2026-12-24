"""A disk cache for model replies: the same prompt to the same tier within a week is answered from disk, costing no call.

The analysts and the judge run at temperature 0 on packets built in code, so an identical prompt (same system text, same user text, same tier) means identical evidence; a reply kept from the last
time is as good as a new one and costs nothing. The key includes the tier and the full text of both prompts, so any change in the evidence, the persona or the instructions is a different key.
Kept in `.athena/llm_cache.sqlite` (standard library). A reply older than `TTL_DAYS` is not used. A cache that cannot be read or written never fails a call: the model is simply asked."""
from __future__ import annotations

import hashlib
import sqlite3
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from athena.llm import envelope
from athena.llm.families import UNKNOWN, family_of

CACHE_PATH = Path(".athena") / "llm_cache.sqlite"
TTL_DAYS = 7
PICK_MARK = "pick\x02"  # begins the scope of a model the owner picked; a scope made of model names never holds \x02


def key(tier: str, system: str, user: str, scope: str = "") -> str:
    """``scope`` is the list of models asked, given only where the owner's model settings changed it; without one the key
    is the same as ever."""
    if scope:
        tier = f"{tier}\x01{scope}"
    return hashlib.sha256(f"{tier}\x00{system}\x00{user}".encode()).hexdigest()


class ReplyCache:
    def __init__(self, path: Path = CACHE_PATH, ttl_days: float = TTL_DAYS, clock: Callable[[], float] = time.time):
        self._path, self._ttl, self._clock = Path(path), ttl_days * 86400, clock
        self.hits = 0

    def _connect(self) -> sqlite3.Connection:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(self._path, timeout=5)
        con.execute("CREATE TABLE IF NOT EXISTS replies (key TEXT PRIMARY KEY, made REAL, source TEXT, reply TEXT)")
        return con

    def get(self, k: str) -> tuple[str, str] | None:
        """`(reply, the model that first made it)`, or None."""
        try:
            con = self._connect()
            try:
                row = con.execute("SELECT made, source, reply FROM replies WHERE key = ?", [k]).fetchone()
            finally:
                con.close()
        except (sqlite3.Error, OSError):
            return None
        if row is None or self._clock() - row[0] > self._ttl:
            return None
        self.hits += 1
        return row[2], row[1]

    def forget(self, k: str) -> None:
        try:
            con = self._connect()
            try:
                with con:
                    con.execute("DELETE FROM replies WHERE key = ?", [k])
            finally:
                con.close()
        except (sqlite3.Error, OSError):
            pass

    def put(self, k: str, source: str, reply: str) -> None:
        try:
            con = self._connect()
            try:
                with con:
                    con.execute("INSERT OR REPLACE INTO replies VALUES (?, ?, ?, ?)", [k, self._clock(), source, reply])
            finally:
                con.close()
        except (sqlite3.Error, OSError):
            pass


class CachedLLM:
    """Answers from the cache when it can, else asks the client and keeps the reply. Passes `names`, `last_source` and `last_usage` through; after a hit `last_source` is
    "cache (<model>)" and `last_usage` is empty, so a hit adds nothing to the metered usage. With `avoid` (a model family), the replies are kept under a key of their own (`<tier>-other`), so that the
    plain client of the tier never gets them, and one first made by that family, or by one that cannot be told, is not used: a fallback may have made it."""

    def __init__(self, inner: Any, tier: str, cache: ReplyCache, avoid: str = "", scope: str = "", role: str = "", only_asked: bool = False):
        """``only_asked``: for a model the owner picked. A reply is kept only when the model asked first answered it, so a fallback's reply is never stored under the pick's key and the pick is asked again next time."""
        self._inner, self._tier, self._cache, self._avoid, self._scope, self._role, self._only_asked = inner, tier, cache, avoid, scope, role, only_asked
        self._key_tier = f"{tier}-other" if avoid else tier  # a client that avoids a family keeps its replies to itself
        self._source, self._usage = "", {}
        self._last_key = ""

    @property
    def names(self) -> list[str]:
        return list(getattr(self._inner, "names", []))

    @property
    def last_source(self) -> str:
        return self._source or str(getattr(self._inner, "last_source", ""))

    @property
    def last_usage(self) -> dict[str, int]:
        return dict(self._usage)

    def _asked(self) -> str:
        """The model this client asks first: the owner's pick when there is one."""
        return (getattr(self._inner, "names", None) or [""])[0]  # type: ignore[no-any-return]

    def complete(self, system: str, user: str) -> str:
        scope = f"{PICK_MARK}{self._scope}" if self._only_asked else self._scope  # no tier chain can produce a key that begins with the mark
        k = self._last_key = key(self._key_tier, system, user, scope)
        hit = self._cache.get(k)
        if hit is not None and self._avoid and family_of(hit[1]) in (self._avoid, UNKNOWN):
            hit = None
        if hit is not None and self._only_asked and hit[1] != self._asked():
            hit = None  # a pick is served only what the model asked made, whatever key the entry sits under
        if hit is not None:
            self._source, self._usage = f"cache ({hit[1]})", {}
            envelope.note_call(tier=self._tier, role=self._role, asked=self._asked(), origin="cache", cache_key=k[:16], cache_origin_model=hit[1] or envelope.UNKNOWN, responding_model=f"cache ({hit[1] or envelope.UNKNOWN})", attempts=[],
                               usage="none: served from the cache", prompt_sha256=envelope.digest(system), input_sha256=envelope.digest(user), chars_in=len(system) + len(user), chars_out=len(hit[0]), outcome="answered")
            return hit[0]
        recorder = envelope.current()
        before = len(recorder.calls) if recorder is not None else 0
        reply = self._inner.complete(system, user)
        self._source, self._usage = "", dict(getattr(self._inner, "last_usage", {}) or {})
        answered = str(getattr(self._inner, "last_source", ""))
        if self._only_asked and answered != self._asked():
            self._last_key = ""  # nothing was kept: `forget_last` has nothing to drop
        else:
            self._cache.put(k, answered, reply)
        if recorder is not None:
            if len(recorder.calls) > before:
                recorder.calls[-1]["cache"] = "miss"  # the metered client below recorded the request; the cache adds that it was asked
            else:  # an inner client that does not record (no meter): the request is still part of the run
                envelope.note_call(tier=self._tier, role=self._role, asked=self._asked(), origin="live", cache="miss", metered=False, responding_model=str(getattr(self._inner, "last_source", "") or envelope.UNKNOWN), attempts=envelope.UNKNOWN,
                                   usage=self._usage or envelope.UNKNOWN, prompt_sha256=envelope.digest(system), input_sha256=envelope.digest(user), chars_in=len(system) + len(user), chars_out=len(reply), outcome="answered")
        return reply

    def forget_last(self) -> None:
        """The caller found the last reply unusable (it was not the JSON asked for, or failed a check): drop it, so the same prompt is asked again and a bad reply does not stick for a week."""
        if self._last_key:
            self._cache.forget(self._last_key)
