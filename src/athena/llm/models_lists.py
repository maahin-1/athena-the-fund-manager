"""Detected model lists: parsing a provider's answer, grouping the ids, and the cache file ``.athena/model_lists.json``.

An answer is untrusted. Every id must fullmatch ``agent_client.MODEL_ID`` or it is dropped; no id, body or key reaches an
error text, a log line or the cache; an answer of a shape not known parses to an empty list. Nothing here fetches: the
refresh lives elsewhere and goes through its own seams. The cache holds no key, only ids, groups, times and fixed texts."""
from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from athena.llm.agent_client import MODEL_ID
from athena.llm.envfile import PROJECT_ROOT
from athena.llm.store import write_private

LISTS_PATH = PROJECT_ROOT / ".athena" / "model_lists.json"
LIST_BODY_MAX = 2_097_152  # 2 MiB of an HTTP answer
CODEX_LIST_MAX = 4_194_304  # 4 MiB of `codex debug models`
LIST_TIMEOUT = 15.0
CODEX_LIST_TIMEOUT = 30.0
LIST_IDS_MAX = 500
STALE_SECONDS = 86_400

NOT_A_LIST = "the answer was not a model list"  # the fixed reason for a body of a shape not known
SOURCES = ("detected", "bundled", "failed")
GROUPS = ("chat", "other")

_OPENAI_OTHER = ("embedding", "tts", "whisper", "transcribe", "audio", "realtime", "image", "dall-e", "moderation",
                 "search", "davinci", "babbage", "computer-use")
_NVIDIA_OTHER = ("embed", "rerank", "retriever", "clip", "parse", "guard", "safety")
_ERROR_MAX = 120


def group_of(route: str, model: str, entry: Mapping[str, Any]) -> str:
    """``chat`` or ``other`` for a model id, by the rules of its route. Heuristics: a wrong group is still selectable."""
    name = model.lower()
    if route == "openrouter":
        architecture = entry.get("architecture")
        modalities = architecture.get("output_modalities") if isinstance(architecture, Mapping) else None
        if isinstance(modalities, list) and "text" not in modalities:
            return "other"
        return "chat"
    if route == "openai":
        return "other" if any(word in name for word in _OPENAI_OTHER) else "chat"
    if route == "nvidia":
        return "other" if any(word in name for word in _NVIDIA_OTHER) else "chat"
    return "chat"


def _keep(candidates: list[tuple[object, str]]) -> tuple[list[dict[str, str]], int]:
    """The valid, de-duplicated ``(id, group)`` pairs, capped at ``LIST_IDS_MAX``, and how many valid ids there were."""
    seen: set[str] = set()
    models: list[dict[str, str]] = []
    for model, group in candidates:
        if not isinstance(model, str) or not MODEL_ID.fullmatch(model) or model in seen:
            continue
        seen.add(model)
        if len(models) < LIST_IDS_MAX:
            models.append({"id": model, "group": group})
    return models, len(seen)


def _json(body: bytes, limit: int) -> object:
    if not isinstance(body, (bytes, bytearray)) or len(body) > limit:
        return None
    try:
        return json.loads(bytes(body).decode("utf-8-sig"))
    except (ValueError, RecursionError):  # includes UnicodeDecodeError; nothing of the body is kept
        return None


def parse_openai_style(body: bytes, route: str) -> tuple[list[dict[str, str]], int]:
    """``(models, total)`` of ``{"data": [{"id": ...}, ...]}``: each ``{"id", "group"}``, the ids valid and distinct, at most
    ``LIST_IDS_MAX`` of them; ``total`` is how many valid distinct ids the answer held. A body too large or of another shape
    gives ``([], 0)`` (the reason is ``NOT_A_LIST``)."""
    data = _json(body, LIST_BODY_MAX)
    items = data.get("data") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return [], 0
    return _keep([(item.get("id"), group_of(route, str(item.get("id")), item)) for item in items if isinstance(item, dict)])


def parse_codex_catalogue(stdout: bytes) -> tuple[list[dict[str, str]], int]:
    """``(models, total)`` of the ``slug`` of each entry of ``{"models": [...]}`` whose ``visibility`` is ``list``. The
    other fields (``base_instructions`` and so on) are never read. Another shape gives ``([], 0)``."""
    data = _json(stdout, CODEX_LIST_MAX)
    items = data.get("models") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return [], 0
    return _keep([(item.get("slug"), "chat") for item in items if isinstance(item, dict) and item.get("visibility") == "list"])


def scope_of(base_url: str) -> str:
    """The cache scope of an other API: the first 16 hex digits of the SHA-256 of its base URL."""
    return hashlib.sha256(base_url.encode("utf-8")).hexdigest()[:16]


def _clean_models(value: object) -> list[dict[str, str]]:
    if not isinstance(value, list):
        return []
    pairs = [(m.get("id"), m.get("group")) for m in value if isinstance(m, dict)]
    return _keep([(model, group if group in GROUPS else "chat") for model, group in pairs if group in GROUPS])[0]


def _clean_record(value: object) -> dict[str, Any] | None:
    """The record as the cache keeps it (only these fields), or None when it is not one."""
    if not isinstance(value, Mapping):
        return None
    at, source, scope, error = value.get("at"), value.get("source"), value.get("scope", ""), value.get("error")
    if not (isinstance(at, str) and source in SOURCES and isinstance(scope, str) and (error is None or isinstance(error, str))):
        return None
    return {"at": at, "source": source, "scope": scope, "error": None if error is None else error[:_ERROR_MAX],
            "models": _clean_models(value.get("models", []))}


def _known_route(route: object) -> bool:
    from athena.llm import custom
    from athena.llm.agent_client import AGENTS
    from athena.llm.store import PROVIDER_NAMES

    if not isinstance(route, str):
        return False
    if route.startswith("custom:"):
        try:
            custom.check_id(route[len("custom:"):])
        except ValueError:
            return False
        return True
    return route in PROVIDER_NAMES or route in AGENTS


def load_lists(path: Path = LISTS_PATH) -> dict[str, dict[str, Any]]:
    """The cached lists by route. A file missing or that cannot be used gives ``{}``; a record or id of the wrong shape is
    left out. Never raises, never echoes the file."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, RecursionError):
        return {}
    if not isinstance(data, dict):
        return {}
    lists: dict[str, dict[str, Any]] = {}
    for route, value in data.items():
        record = _clean_record(value)
        if record is not None and _known_route(route):
            lists[route] = record
    return lists


def save_list(route: str, record: Mapping[str, Any], path: Path = LISTS_PATH) -> None:
    """Store the list of one route, owner-only and in one step; the other routes stay. Only the known fields are written,
    so a key can never reach the file. A ``failed`` record keeps the models (and source) of the older one and takes its
    time and error. Raises ``ValueError`` for a route or record that cannot be one."""
    if not _known_route(route):
        raise ValueError("unknown route")
    new = _clean_record(record)
    if new is None:
        raise ValueError("not a list record")
    lists = load_lists(path)
    old = lists.get(route)
    if new["source"] == "failed" and old is not None and old["models"]:
        new = {**old, "at": new["at"], "error": new["error"]}
    lists[route] = new
    write_private(Path(path), lists)


def usable(lists: Mapping[str, Mapping[str, Any]], route: str, scope: str = "") -> Mapping[str, Any] | None:
    """The cached record of a route, or None when there is none or its scope is not ``scope`` (an other API whose base URL
    changed must not show the old server's models)."""
    record = lists.get(route)
    if record is None or record.get("scope", "") != scope:
        return None
    return record


def stale(record: Mapping[str, Any] | None, now: float) -> bool:
    """True when there is no record, its time cannot be read, or it is more than ``STALE_SECONDS`` before ``now``."""
    if record is None:
        return True
    at = record.get("at")
    try:
        stamp = datetime.fromisoformat(at) if isinstance(at, str) else None
    except ValueError:
        stamp = None
    if stamp is None:
        return True
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return now - stamp.timestamp() > STALE_SECONDS


def now_iso(now: float | None = None) -> str:
    """The time as the cache writes it: ISO 8601, UTC."""
    return datetime.fromtimestamp(time.time() if now is None else now, timezone.utc).isoformat(timespec="seconds")
