"""The one JSON shape every agent tool answers with."""
from __future__ import annotations

import json
import math
from typing import Any

from athena.clock import utc_now
from athena.disclaimer import ENVELOPE_NOTICE


def ok(data: Any) -> dict:
    """A successful answer, stamped with the time it was made."""
    return {"ok": True, "data": data, "as_of": utc_now().isoformat()}


def fail(error: str, hint: str = "") -> dict:
    """A failed answer: what went wrong and, when known, what to do next."""
    return {"ok": False, "error": error, "hint": hint}


def rated(result: dict) -> dict:
    """An answer that carries a rating says what the rating is not. A failed answer carries none."""
    return {**result, "disclaimer": ENVELOPE_NOTICE} if result.get("ok") else result


def _clean(value: Any) -> Any:
    """Replace NaN and infinity with None, since JSON has no such numbers."""
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {k: _clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(v) for v in value]
    return value


def dumps(result: dict) -> str:
    """Strict, ASCII-only JSON: safe on any console and for any parser."""
    return json.dumps(_clean(result), ensure_ascii=True, allow_nan=False, default=str)
