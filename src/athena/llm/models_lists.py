"""Detected model lists: fetching them (``refresh``), parsing a provider's answer, grouping the ids, and the cache file
``.athena/model_lists.json``.

An answer is untrusted. Every id must fullmatch ``agent_client.MODEL_ID`` or it is dropped; no id, body or key reaches an
error text, a log line or the cache; an answer of a shape not known parses to an empty list. The cache holds no key, only
ids, groups, times and fixed texts.

``refresh`` is the only code here that reaches out, and it does so through four seams the tests replace: ``GET`` (the
HTTP lists, only when replaced), ``RESOLVER`` (the host lookup; every HTTP list is fetched through
``custom.guarded_get``), ``RUNNER`` (``codex debug models``) and ``find_agent``. A key goes to its own route's fixed URL
and nowhere else; the OpenRouter list is public and is fetched with no key. A provider that is switched off is not sent
its key, and ``codex debug models`` (which refreshes over the network under the person's login) runs only while Codex is
switched on and its warning is acknowledged; otherwise only the offline ``--bundled`` list is read. No agent's own folder
(``~/.codex``, ``~/.claude``, ``~/.gemini``) is ever opened: the Codex list is Codex's own standard output."""
from __future__ import annotations

import hashlib
import json
import tempfile
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

from athena.llm import acks, custom
from athena.llm.agent_client import MODEL_ID, find_agent, launch_argv, reduced_environment, run_process
from athena.llm.envfile import DEFAULT_ENV_FILE as SETTINGS_FILE
from athena.llm.envfile import PROJECT_ROOT
from athena.llm.store import (
    KEYS_PATH,
    SETTINGS_PATH,
    environment_key,
    load_settings,
    read_stored_keys,
    write_private,
)

LISTS_PATH = PROJECT_ROOT / ".athena" / "model_lists.json"
LIST_BODY_MAX = 2_097_152  # 2 MiB of an HTTP answer
CODEX_LIST_MAX = 4_194_304  # 4 MiB of `codex debug models`
LIST_TIMEOUT = 15.0
CODEX_LIST_TIMEOUT = 30.0
LIST_IDS_MAX = 500
STALE_SECONDS = 86_400
ERROR_STALE_SECONDS = 3_600  # a list whose last fetch failed is asked for again sooner

NOT_A_LIST = "the answer was not a model list"  # the fixed reason for a body of a shape not known
SOURCES = ("detected", "bundled", "failed")
GROUPS = ("chat", "other")
_SAVE_LOCK = threading.Lock()  # the routes are refreshed side by side and share one cache file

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
    record = {"at": at, "source": source, "scope": scope, "error": None if error is None else error[:_ERROR_MAX],
              "models": _clean_models(value.get("models", []))}
    total = value.get("total")  # kept only for a capped list: "showing 500 of N"
    if type(total) is int and total > len(record["models"]):
        record["total"] = total
    return record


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
    with _SAVE_LOCK:  # one change at a time, or a route saved in between is lost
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
    """True when there is no record, its time cannot be read, or it is more than ``STALE_SECONDS`` before ``now``
    (``ERROR_STALE_SECONDS`` for a record whose last fetch failed)."""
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
    return now - stamp.timestamp() > (ERROR_STALE_SECONDS if record.get("error") else STALE_SECONDS)


def now_iso(now: float | None = None) -> str:
    """The time as the cache writes it: ISO 8601, UTC."""
    return datetime.fromtimestamp(time.time() if now is None else now, timezone.utc).isoformat(timespec="seconds")


# ---- refresh -------------------------------------------------------------------------------------------------------

GET: Callable[..., Any] = requests.get  # left as is, the guard's pinned session does the request; tests replace it
RUNNER = run_process  # starts ``codex debug models``; tests replace it
RESOLVER = custom.default_resolver  # the host lookup before any list is fetched; tests replace it
ACKS_PATH = acks.ACKS_PATH  # the stored acknowledgements of the contained agents; tests replace it
ENVIRON: Mapping[str, str] | None = None  # the process environment a provider key is looked up in; None is os.environ
_REAL_GET = requests.get  # an injected GET is used unpinned, so only a replaced one is passed on to the guard

FIXED_URLS: dict[str, str] = {
    "openrouter": "https://openrouter.ai/api/v1/models",
    "openai": "https://api.openai.com/v1/models",
    "nvidia": "https://integrate.api.nvidia.com/v1/models",
}
_KEY_NAMES = {"openai": "OPENAI_API_KEY", "nvidia": "NVIDIA_API_KEY"}  # openrouter has none: its list is public

# Every text a refresh can record or return. Nothing else ever does: not a body, not a vendor's message, not a key, not a URL.
ERR_UNREACHED = "could not be reached"
ERR_TIMED_OUT = "timed out"
ERR_TOO_LARGE = "the list was too large"
ERR_REDIRECT = "answered with a redirect; nothing more was sent"
ERR_NOT_SAVED = "the list could not be saved"
ERR_PRIVATE = custom._MSG_PRIVATE_NOW
ERR_UNRESOLVED = custom._MSG_UNRESOLVED
ERR_OTHER_HOST = "the address is not this route's own; nothing was sent"
SKIP_NO_KEY = "no key is set"
SKIP_NOT_SET_UP = "this connection is not set up"
SKIP_OFF = "it is switched off"
SKIP_NOT_FOUND = "the codex command was not found"
SKIP_UNDETECTABLE = "this agent has no command that lists its models"


class _ListError(Exception):
    """A refresh that failed; its text is one of the fixed ones above and is the only thing that is kept."""


def _http_status_text(status: object, keyed: bool) -> str:
    """The fixed text for an answer that is not a 2xx one. The body is never part of it."""
    if not isinstance(status, int) or isinstance(status, bool):
        return ERR_UNREACHED
    if 300 <= status < 400:
        return ERR_REDIRECT
    if keyed and status in (401, 403):
        return f"the key was refused (HTTP {status})"
    return f"answered HTTP {status}"


def _guarded_fetch(base_url: str, url: str, key: str) -> bytes:
    """The body of ``GET url`` for every HTTP list, built-in or other API, through ``custom.guarded_get``: the host is
    resolved and checked, only the checked addresses are dialled, no proxy or ``.netrc`` is read, no redirect is followed,
    the body is streamed and capped, and a watchdog holds headers and body together to ``LIST_TIMEOUT`` seconds. ``url``
    must be on ``base_url``'s own origin. ``key`` is sent when there is one. Every failure is a ``_ListError`` with a fixed
    text."""
    headers = {"Accept": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    guarded = custom.guarded_get(base_url, RESOLVER, get=None if GET is _REAL_GET else GET, label="",
                                 deadline=LIST_TIMEOUT, read_timeout=LIST_TIMEOUT)
    try:
        reply = guarded(url, headers=headers, timeout=LIST_TIMEOUT)
    except Exception as exc:  # noqa: BLE001 - only the guard's own fixed texts are passed on, and as ours
        status = getattr(exc, "status", None)
        text = str(exc) if status is None else ""
        if isinstance(status, int) and 300 <= status < 400:
            raise _ListError(ERR_REDIRECT) from None
        if getattr(exc, "timed_out", False):
            raise _ListError(ERR_TIMED_OUT) from None
        if text == custom._MSG_TOO_LARGE:
            raise _ListError(ERR_TOO_LARGE) from None
        if text in (ERR_PRIVATE, ERR_UNRESOLVED):
            raise _ListError(text) from None
        raise _ListError(ERR_UNREACHED) from None
    if not 200 <= reply.status_code < 300:
        raise _ListError(_http_status_text(reply.status_code, bool(key)))
    return reply.body


def _fetch_http(route: str, url: str, key: str) -> bytes:
    """The model list of a built-in provider. ``url`` must be that route's own fixed one, so a key can go nowhere else;
    ``openrouter`` is sent none (its list is public). See ``_guarded_fetch`` for the limits."""
    if FIXED_URLS.get(route) != url:
        raise _ListError(ERR_OTHER_HOST)
    return _guarded_fetch(url, url, "" if route == "openrouter" else key)


def _fetch_custom(conn: custom.CustomConnection) -> bytes:
    """The body of ``<base_url>/models`` of an other API. The key sent is that connection's own stored one; the
    environment is not read."""
    from athena.llm.store import custom_key

    return _guarded_fetch(conn.base_url, conn.base_url + "/models", custom_key(conn.id, KEYS_PATH))


class _Stdout(bytes):
    """What ``_fetch_codex`` returns: the bytes, and whether they came from ``--bundled``."""

    bundled: bool = False


def _codex_run(path: str, extra: tuple[str, ...], scratch: str, env: dict[str, str]) -> bytes:
    try:
        argv = [*launch_argv(path), "debug", "models", *extra]
        result = RUNNER(argv, b"", scratch, env, CODEX_LIST_TIMEOUT)
    except (OSError, ValueError):
        raise _ListError(ERR_UNREACHED) from None
    if result.timed_out:
        raise _ListError(ERR_TIMED_OUT)
    if result.returncode != 0:
        raise _ListError(ERR_UNREACHED)
    out = bytes(result.stdout)
    if len(out) > CODEX_LIST_MAX:
        raise _ListError(ERR_TOO_LARGE)
    if not parse_codex_catalogue(out)[0]:
        raise _ListError(NOT_A_LIST)
    return out


def _fetch_codex(path: str, online: bool) -> bytes:
    """With ``online``, the standard output of ``codex debug models``, else of ``codex debug models --bundled``; without
    it only the latter, which is offline (its ``bundled`` attribute is then True). Fixed argv, no prompt, the reduced
    environment (no API key; ``CODEX_HOME`` is passed on so Codex finds its own login) and an empty scratch directory.
    Codex's own folder is never opened. Raises ``_ListError`` with the fixed text of the first failure when none works."""
    env = reduced_environment()
    first: _ListError | None = None
    with tempfile.TemporaryDirectory(prefix="athena-agent-", ignore_cleanup_errors=True) as scratch:
        for extra in ((), ("--bundled",)) if online else (("--bundled",),):
            try:
                out = _Stdout(_codex_run(path, extra, scratch, env))
            except _ListError as error:
                first = first or error
                continue
            out.bundled = bool(extra)
            return out
    assert first is not None
    raise first


def _provider_key(route: str) -> str:
    """The key of a built-in provider: the process environment or the settings file first, then the dashboard's store
    (the router's order). Never printed or logged."""
    name = _KEY_NAMES[route]
    return environment_key(name, SETTINGS_FILE, ENVIRON) or read_stored_keys(KEYS_PATH).get(name, "")


def _skipped(why: str) -> dict[str, Any]:
    return {"source": "skipped", "shown": 0, "total": 0, "error": why}


def _detect(route: str, connections: Mapping[str, custom.CustomConnection],
            enabled: Mapping[str, bool]) -> tuple[str, str, list[dict[str, str]], int] | dict[str, Any]:
    """``(source, scope, models, total)`` of one route, or a skip result when it cannot be tried. Raises ``_ListError``.
    ``enabled`` is the settings' switches: a provider it does not name is on, a coding agent only when it is True."""
    if route in FIXED_URLS:
        key = ""
        if route != "openrouter":
            if not enabled.get(route, True):
                return _skipped(SKIP_OFF)
            key = _provider_key(route)
            if not key:
                return _skipped(SKIP_NO_KEY)
        models, total = parse_openai_style(_fetch_http(route, FIXED_URLS[route], key), route)
        return "detected", "", models, total
    if route.startswith("custom:"):
        conn = connections.get(route[len("custom:"):])
        if conn is None:
            return _skipped(SKIP_NOT_SET_UP)
        models, total = parse_openai_style(_fetch_custom(conn), route)
        return "detected", scope_of(conn.base_url), models, total
    if route == "codex":
        path = find_agent("codex")
        if path is None:
            return _skipped(SKIP_NOT_FOUND)
        out = _fetch_codex(path, enabled.get("codex") is True and acks.ack_ok("codex", ACKS_PATH))
        models, total = parse_codex_catalogue(out)
        return ("bundled" if getattr(out, "bundled", False) else "detected"), "", models, total
    return _skipped(SKIP_UNDETECTABLE)


def _refresh_route(route: str, at: str, connections: Mapping[str, custom.CustomConnection],
                   enabled: Mapping[str, bool]) -> dict[str, Any]:
    scope = ""
    try:
        found = _detect(route, connections, enabled)
        if isinstance(found, dict):
            return found
        source, scope, models, total = found
        if not models:
            raise _ListError(NOT_A_LIST)
        error: str | None = None
    except _ListError as exc:
        source, models, total, error = "failed", [], 0, str(exc)
    except Exception:  # noqa: BLE001 - nothing that went wrong is repeated
        source, models, total, error = "failed", [], 0, ERR_UNREACHED
    if route.startswith("custom:"):
        conn = connections.get(route[len("custom:"):])
        scope = scope_of(conn.base_url) if conn is not None else scope
    try:
        save_list(route, {"at": at, "source": source, "scope": scope, "error": error, "models": models, "total": total}, LISTS_PATH)
    except (OSError, ValueError):
        return {"source": "failed", "shown": 0, "total": 0, "error": ERR_NOT_SAVED}
    if source == "failed":  # the older list stays; say how many of it are shown
        with _SAVE_LOCK:  # on Windows a file open for reading cannot be replaced by another route's save
            kept = usable(load_lists(LISTS_PATH), route, scope)
        shown = len(kept["models"]) if kept is not None else 0
        return {"source": source, "shown": shown, "total": shown, "error": error}
    return {"source": source, "shown": len(models), "total": total, "error": error}


def refresh(routes: Sequence[str] | None = None, *, now: float | None = None) -> dict[str, dict[str, Any]]:
    """Fetch and cache the model list of each route: ``{route: {source, shown, total, error}}``, in the order asked.
    The routes are fetched side by side, so the whole refresh takes about as long as the slowest one.

    ``routes`` is every route that can be listed when None (``openrouter``, ``openai``, ``nvidia``, each saved other API,
    ``codex``). ``source`` is ``detected``, ``bundled``, ``failed`` or ``skipped`` (nothing was tried: no key, the agent is
    not installed, the connection is gone, or the agent has no listing command; nothing is cached then). A failure keeps
    the route's older list and records only a fixed text; ``shown`` and ``total`` then count that older list. Never raises
    for a fetch; raises ``ValueError`` (no route echoed) for a route that cannot be one."""
    if isinstance(routes, (str, bytes)):
        raise ValueError("routes must be a list of route names")
    wanted: list[str] = []
    if routes is not None:
        try:
            wanted = list(dict.fromkeys(routes))
        except TypeError:
            raise ValueError("unknown route") from None
        if not all(_known_route(route) for route in wanted):
            raise ValueError("unknown route")
    settings = load_settings(SETTINGS_PATH)
    connections = {conn.id: conn for conn in (settings.custom if settings is not None else ())}
    if routes is None:
        wanted = ["openrouter", "openai", "nvidia", *(f"custom:{conn_id}" for conn_id in connections), "codex"]
    at = now_iso(now)
    enabled = settings.enabled if settings is not None else {}
    with ThreadPoolExecutor(max_workers=8) as pool:  # every built-in, other API and agent that fetches, at once
        results = pool.map(lambda route: _refresh_route(route, at, connections, enabled), wanted)
        return dict(zip(wanted, results, strict=True))
