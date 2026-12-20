"""The chat's history, pending cards and settings, under ``.athena/chat/``."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

ROLES = ("user", "assistant", "tool", "card", "note")


@dataclass(frozen=True)
class Entry:
    at: str  # ISO time with its offset
    role: Literal["user", "assistant", "tool", "card", "note"]
    text: str
    tool: str | None = None
    args: dict | None = None
    ok: bool | None = None
    card: dict | None = None
    disclaimer: bool = False
