"""The dashboard's model settings operations, run by the terminal helper: how models are reached, store a provider key,
delete one. A key arrives as an argument of one request on the helper's stdin, is written to the key store and is never
printed, logged or put in a message."""
from __future__ import annotations

import contextlib
import sys
import tempfile
from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from athena import connections
from athena.agent import tools
from athena.agent.envelope import dumps, fail, ok
from athena.contracts import AthenaError
from athena.fallback import HealthRegistry
from athena.llm import acks, catalogue, custom, models_lists, picks, store
from athena.llm.agent_client import AGENTS
from athena.llm.envfile import DEFAULT_ENV_FILE as ENV_FILE
from athena.llm.families import badge_dict, describe
from athena.llm.router import HEALTH_PATH as _ROUTER_HEALTH_PATH
from athena.llm.router import PROVIDERS, build_router
from athena.llm.store import ModelSettings, Pick

PROVIDER_KEYS: dict[str, str] = {name: PROVIDERS[name].key_name for name in ("openrouter", "nvidia", "openai")}
KEYS_PATH = store.KEYS_PATH  # a seam the tests replace
MODELS_PATH = store.SETTINGS_PATH  # seams for the picker: the settings, the agent checks and the list of models found unusable
CHECKS_PATH = store.CHECKS_PATH
HEALTH_PATH = _ROUTER_HEALTH_PATH
LISTS_PATH = models_lists.LISTS_PATH  # the detected model lists: the view only reads this file
_EXPECTED = f"one of {', '.join(PROVIDER_KEYS)}"


def _print(result: dict) -> int:
    print(dumps(result))
    return 0  # a refusal is an answer: the server shows its message


def _store_fault(error: str, hint: str) -> int:
    """A failure that is the key store's, not the caller's: the server answers it as its own error."""
    return _print({**fail(error, hint), "fault": "store"})


def models_status(argv: Sequence[str]) -> int:
    """The ``models_status`` tool's envelope. Whatever a library prints goes to stderr, not into the reply."""
    with contextlib.redirect_stdout(sys.stderr):
        tools.load_all()
        result = tools.call("models_status", {})
    return _print(result)


def key_set(argv: Sequence[str]) -> int:
    """``[provider, value]``: store the key. No answer repeats an argument, which may be the key in the wrong place."""
    if len(argv) != 2 or argv[0] not in PROVIDER_KEYS:
        return _print(fail("expected a provider and a key", _EXPECTED))
    provider, value = argv
    try:
        store.key_value(PROVIDER_KEYS[provider], value)
    except ValueError as error:  # the store's messages never hold the value
        return _print(fail(str(error), "paste the key as one word, without spaces or line breaks"))
    try:
        store.set_key(PROVIDER_KEYS[provider], value, KEYS_PATH)
    except ValueError as error:  # the value passed, so this is the store
        return _store_fault(str(error), "fix or delete the key store")
    except OSError as error:
        return _store_fault(f"the key store could not be written: {type(error).__name__}", "check that .athena can be written")
    tools.reset_secret_cache()
    return _print(ok({"provider": provider, "key": "set"}))


def oauth_start(argv: Sequence[str]) -> int:
    """``[callback base]``: begin the OpenRouter sign-in and answer with the URL to open. The argument is never echoed."""
    from athena.llm import oauth

    if len(argv) != 1:
        return _print(fail("expected the callback base", oauth.BASE_RULE))
    try:
        url = oauth.start(argv[0], path=oauth.PENDING_PATH)
    except ValueError:  # its message names the rule, not the value
        return _print(fail("the callback base is not accepted", oauth.BASE_RULE))
    except OSError as error:
        return _store_fault(f"the sign-in could not be saved: {type(error).__name__}", "check that .athena can be written")
    return _print(ok({"url": url}))


def oauth_finish(argv: Sequence[str]) -> int:
    """``[state, code]``: finish the sign-in and store the key. No answer repeats an argument or the key."""
    from athena.llm import oauth

    if len(argv) != 2:
        return _print(fail("expected the state and the code", "start the sign-in again"))
    try:
        oauth.finish(argv[0], argv[1], path=oauth.PENDING_PATH, keys_path=KEYS_PATH)
    except oauth.OAuthError as error:  # fixed text
        return _print(fail(str(error), "start the sign-in again"))
    tools.reset_secret_cache()
    return _print(ok({"provider": "openrouter", "key": "set"}))


def key_delete(argv: Sequence[str]) -> int:
    """``[provider]``: forget the stored key, and say whether the environment settings still set one."""
    if len(argv) != 1 or argv[0] not in PROVIDER_KEYS:
        return _print(fail("expected a provider", _EXPECTED))
    provider = argv[0]
    name = PROVIDER_KEYS[provider]
    try:
        store.delete_key(name, KEYS_PATH)
    except ValueError as error:
        return _store_fault(str(error), "fix or delete the key store")
    except OSError as error:
        return _store_fault(f"the key store could not be written: {type(error).__name__}", "check that .athena can be written")
    tools.reset_secret_cache()
    try:
        still = bool(store.environment_key(name, ENV_FILE))
    except OSError:  # the key is deleted; only what the environment settings say is unknown
        still = None
    return _print(ok({"provider": provider, "key": "not set", "still_set_in_environment": still}))


# ---- the model picker (design sections 3.1 to 3.10, 5.3 and 5.4) -------------------------------------------------------------------------
# Every refusal is fixed text from `llm.picks`, `llm.custom` or this block; none holds a value it refused. A key arrives only in `custom_key_set`.

_HINT_FIELD = "fix the field and save again"
_MSG_PICK_WORDS = "expected specialist, judge and chat, each with .route, .model and .fallback"
_HINT_PICK_WORDS = "<role>.route=<route or none>, <role>.model=<id>, <role>.fallback=<true or false>"
_MSG_CUSTOM_WORDS = "expected id=, label=, base_url= and one to eight model= words"
_HINT_CUSTOM_WORDS = "id=<name>, label=<text>, base_url=<url>, model=<id> for each model"
_MSG_CUSTOM_COUNT = f"At most {custom.CONNECTIONS_MAX} other APIs can be added."
_MSG_NO_CUSTOM = "There is no other API with that name."
_MSG_FALLBACK_WORD = "fallback is true or false"
_STATE_REASONS = {
    "needs_key": "no key is set",
    "needs_ack": "its warning has not been accepted",
    "off": "it is switched off",
    "not_detected": "its command was not found on this computer",
    "needs_check": "it has not passed its check",
    "ready": "it is not chosen and switched on in Settings",
}
_CONTAINED_OFF = "it is switched off"  # "ready" for a contained agent: it is never chosen, only switched on
_ISSUE_REASON_MAX = 160


def _pairs(argv: Sequence[str], names: Sequence[str], repeatable: Sequence[str] = ()) -> dict[str, list[str]] | None:
    """The ``name=value`` words, each name from ``names`` and given once unless it is in ``repeatable``; None otherwise."""
    found: dict[str, list[str]] = {}
    for word in argv:
        name, mark, value = word.partition("=")
        if not mark or name not in names or (name in found and name not in repeatable):
            return None
        found.setdefault(name, []).append(value)
    return found


def _settings() -> ModelSettings:
    return store.load_settings(MODELS_PATH) or ModelSettings({}, (), None, False)


def specialist_first(settings: ModelSettings) -> str | None:
    """The first model the analysts would be asked with no pick for them (the family rule's reference when that role is
    Automatic), or None when none is set up. The router is built from a copy of the settings without picks; no model is asked."""
    with tempfile.TemporaryDirectory() as folder:
        copy = Path(folder) / "models.json"
        store.save_settings(replace(settings, picks={}, problem=""), copy)
        try:
            router = build_router(env_file=connections.ENV_FILE, environ=connections.ENVIRON, settings_path=copy, keys_path=KEYS_PATH,
                                  health_path=None, checks_path=CHECKS_PATH, agent_runner=connections.display_runner())
            names = router.client_for("specialist").names
        except (AthenaError, ValueError, OSError):
            return None
    return names[0] if names else None


def _custom_cost(conn: custom.CustomConnection) -> str:
    return "local" if custom.is_local(conn.base_url) else "unknown"


def _listed(route: str, lists: dict[str, dict[str, Any]], usable: bool) -> tuple[list[dict[str, str]], dict[str, Any]]:
    """The models of a built-in or agent route and their ``list`` block (more-agents design 9.6). A route that cannot be used
    shows none and is never stale: there is nothing to refresh for it."""
    if not usable:
        return [], {"source": "built-in", "at": None, "stale": False, "error": None, "shown": 0, "total": 0}
    return catalogue.models_for(route, models_lists.usable(lists, route))


def _custom_listed(conn: custom.CustomConnection, lists: dict[str, dict[str, Any]]) -> tuple[list[dict[str, str]], dict[str, Any]]:
    """The models of an other API: those listed by its present address, else the ids the person typed. Every one costs what
    this API costs."""
    route = f"custom:{conn.id}"
    models, block = catalogue.models_for(route, models_lists.usable(lists, route, models_lists.scope_of(conn.base_url)))
    cost = _custom_cost(conn)
    if block["source"] == "built-in":  # nothing listed, and the catalogue has none for an other API
        models = [{**catalogue.entry_view(route, catalogue.CatalogueEntry(model, model, cost)), "source": "built-in", "group": "chat"}
                  for model in conn.models]
        block = {**block, "shown": len(models), "total": len(models)}
    return [{**model, "cost": cost} for model in models], block


def _route_rows(settings: ModelSettings) -> list[dict[str, Any]]:
    """Every route the picker knows with its state, why it cannot be used, and its models when it can. The detected lists are
    read from their cache file, never fetched. No sign-in state is asked (``codex login status`` is never started). The
    only start is the ``--version`` that ``store.check_passed`` makes for an agent with a passed check on record, through
    ``connections.display_runner`` (a short time limit, and the answer is kept for a little while)."""
    keys, keys_problem = connections._key_states()
    lists = models_lists.load_lists(LISTS_PATH)
    rows: list[dict[str, Any]] = []
    for row in connections._providers(settings, {} if keys_problem else keys):
        usable = row["state"] == "connected"
        models, block = _listed(row["name"], lists, usable)
        rows.append({"route": row["name"], "label": row["label"], "kind": "api", "usable": usable, "state": row["state"],
                     "reason": "" if usable else _STATE_REASONS.get(row["state"], ""), "models": models, "list": block})
    runner = connections.display_runner()
    for name in AGENTS:
        row = connections._agent_row(name, settings, runner, details=False)
        usable = row["state"] == "connected"
        reason = "" if usable else (row["reason"] if row["state"] == "not_supported" else _STATE_REASONS.get(row["state"], ""))
        if row["contained"] and row["state"] == "ready":
            reason = _CONTAINED_OFF
        models, block = _listed(name, lists, usable)
        rows.append({"route": name, "label": row["label"], "kind": "agent", "usable": usable, "state": row["state"], "reason": reason,
                     "models": models, "list": block})
    for conn in settings.custom:
        models, block = _custom_listed(conn, lists)
        rows.append({"route": f"custom:{conn.id}", "label": conn.label, "kind": "custom", "usable": True, "state": "connected", "reason": "",
                     "base_url": conn.base_url, "key": "set" if store.custom_key_set(conn.id, KEYS_PATH) else "not set",
                     "private_ok": custom.is_local(conn.base_url), "models": models, "list": block,
                     "typed_ids": list(conn.models)})  # the ids as typed: `models` holds the detected list once there is one
    return rows


def _not_listed(pick: Pick, row: dict[str, Any], label: str) -> str | None:
    """What to say when a fresh, whole, detected list does not hold the picked model. A list that is bundled, old, kept
    after a failed refresh or capped says nothing about that, so it gives None."""
    block = row["list"]
    if block["source"] != "detected" or block["stale"] or block["error"] is not None or block["total"] > block["shown"]:
        return None
    if any(model["model"] == pick.model for model in row["models"]):
        return None
    checked = datetime.fromisoformat(block["at"])
    if checked.tzinfo is None:  # the cache writes UTC; `models_lists.stale` reads a bare time the same way
        checked = checked.replace(tzinfo=timezone.utc)
    return (f"{label} no longer lists {pick.model} (checked {checked.astimezone():%H:%M}). "
            "Pick another model, or keep it if you know it still works.")


def _issue(pick: Pick, rows: dict[str, dict[str, Any]], degraded: dict[str, str], until: dict[str, float], ttl: float | None) -> str | None:
    row = rows.get(pick.route)
    label = row["label"] if row else "That route"
    if row is None or not row["usable"]:
        return picks._MSG_NOT_CONNECTED.format(label=label, reason=(row or {}).get("reason") or "it is not available")
    name = f"{pick.route}:{pick.model}"
    if name not in degraded:  # what a provider refused says more than what it lists, so that comes first
        return _not_listed(pick, row, label)
    reason = tools.redact(degraded[name]).replace("\n", " ")[:_ISSUE_REASON_MAX]
    at = ""
    if name in until and ttl is not None:
        at = " at " + datetime.fromtimestamp(until[name] - ttl).strftime("%H:%M")
    return f"{label} refused {pick.model} ({reason}){at}; it may have been removed. Pick another model."


def _picks_view(settings: ModelSettings, rows: list[dict[str, Any]]) -> dict[str, dict[str, Any] | None]:
    by_route = {row["route"]: row for row in rows}
    health = HealthRegistry(HEALTH_PATH)
    degraded = health.degraded()
    out: dict[str, dict[str, Any] | None] = {}
    for role in picks.ROLES:
        pick = settings.picks.get(role)
        if pick is None:
            out[role] = None
            continue
        conn = next((c for c in settings.custom if f"custom:{c.id}" == pick.route), None)
        source = f"custom:{conn.id}:{pick.model}" if conn is not None else f"{pick.route}:{pick.model}"
        out[role] = {"route": pick.route, "model": pick.model, "fallback": pick.fallback, "badge": badge_dict(describe(source)),
                     "cost": _custom_cost(conn) if conn is not None else catalogue.cost_of(pick.route, pick.model),
                     "issue": _issue(pick, by_route, degraded, health._until, health._ttl)}
    return out


def picker_view() -> dict[str, Any]:
    """The picker's data (design 5.4). Nothing here asks a model or the network, and nothing in it is a key."""
    settings = _settings()
    rows = _route_rows(settings)
    first = None if "specialist" in settings.picks else specialist_first(settings)
    family = picks.analyst_family(settings, first)
    keys_problem = connections._key_states()[1]
    return {
        "roles": list(picks.ROLES), "routes": rows, "picks": _picks_view(settings, rows),
        "judge_other_family": settings.judge_other_family, "analyst_family": family,
        "conflict": picks.family_conflict(family, settings.picks.get("judge"), settings.judge_other_family),
        "custom_tools_note": connections.CUSTOM_TOOLS_NOTE, "problem": settings.problem or keys_problem or None,
    }


def models_picker(argv: Sequence[str]) -> int:
    with contextlib.redirect_stdout(sys.stderr):  # loading prints too: nothing may reach stdout but the reply
        view = picker_view()
    return _print(ok(view))


def _usable(rows: list[dict[str, Any]]) -> dict[str, tuple[bool, str]]:
    return {row["route"]: (row["usable"], row["reason"]) for row in rows}


def _parse_picks_words(argv: Sequence[str]) -> dict[str, Pick | None] | str:
    """The picks the nine words name (a role with route ``none`` is None), or the refusal text."""
    names = [f"{role}.{field}" for role in picks.ROLES for field in ("route", "model", "fallback")]
    found = _pairs(argv, names)
    if found is None or len(found) != len(names):
        return _MSG_PICK_WORDS
    chosen: dict[str, Pick | None] = {}
    for role in picks.ROLES:
        route, model, fallback = (found[f"{role}.{field}"][0] for field in ("route", "model", "fallback"))
        if route == "none":
            chosen[role] = None  # its model and fallback words are not read
            continue
        if fallback not in ("true", "false"):
            return _MSG_FALLBACK_WORD
        spec = AGENTS.get(route)
        if spec is not None and not spec.supported:
            return f"{connections.AGENT_LABELS.get(route, route)} is not supported: {spec.reason}"
        chosen[role] = Pick(route, model, fallback == "true")
    return chosen


def picks_save(argv: Sequence[str]) -> int:
    """The nine words ``<role>.route``, ``.model`` and ``.fallback`` for specialist, judge and chat; a route of ``none`` is Automatic.
    The picks replace all three roles. Refused with fixed text when a route is not usable or the family rule is on and conflicts."""
    parsed = _parse_picks_words(argv)
    if isinstance(parsed, str):
        return _print(fail(parsed, _HINT_PICK_WORDS))
    with contextlib.redirect_stdout(sys.stderr):
        settings = _settings()
        rows = _route_rows(settings)
        needs_reference = settings.judge_other_family and parsed.get("judge") is not None and parsed.get("specialist") is None
        first = specialist_first(settings) if needs_reference else None
    message = picks.validate(parsed, settings, _usable(rows), first)
    if message is not None:
        return _print(fail(message, "pick another model or route"))
    saved = replace(settings, picks={role: pick for role, pick in parsed.items() if pick is not None}, problem="")
    try:
        store.save_settings(saved, MODELS_PATH)
    except OSError as error:
        return _store_fault(f"the model settings could not be written: {type(error).__name__}", "check that .athena can be written")
    return _print(ok({"picks": _picks_view(saved, rows)}))


def _custom_from_words(argv: Sequence[str]) -> custom.CustomConnection | str:
    found = _pairs(argv, ("id", "label", "base_url", "model"), ("model",))
    if found is None or not all(name in found for name in ("id", "label", "base_url")):
        return _MSG_CUSTOM_WORDS
    try:
        return custom.CustomConnection(custom.check_id(found["id"][0]), custom.check_label(found["label"][0]),
                                       custom.check_base_url(found["base_url"][0]), custom.check_models(found.get("model", [])))
    except ValueError as error:  # the texts of `llm.custom` are fixed
        return str(error)


def custom_save(argv: Sequence[str]) -> int:
    """``id=``, ``label=``, ``base_url=`` and one ``model=`` for each of 1 to 8 models: add the other API, or replace the one with that id."""
    conn = _custom_from_words(argv)
    if isinstance(conn, str):
        return _print(fail(conn, _HINT_CUSTOM_WORDS if conn == _MSG_CUSTOM_WORDS else _HINT_FIELD))
    settings = _settings()
    others = [c for c in settings.custom if c.id != conn.id]
    if len(others) >= custom.CONNECTIONS_MAX:
        return _print(fail(_MSG_CUSTOM_COUNT, "delete one first"))
    before = next((c for c in settings.custom if c.id == conn.id), None)
    # A key belongs to the origin it was typed for: a new id starts with none (a leftover is an orphan) and a changed origin loses it.
    # `delete_custom_key` does nothing when no key exists and raises when the store cannot be read, so this fails closed.
    # It is deleted BEFORE the new address is saved, and the save is abandoned when it cannot be.
    if before is None or _origin(before.base_url) != _origin(conn.base_url):  # always: no lenient pre-check, an unreadable store raises
        try:
            store.delete_custom_key(conn.id, KEYS_PATH)
        except ValueError as error:
            return _store_fault(str(error), "fix or delete the key store")
        except OSError as error:
            return _store_fault(f"the old key could not be removed, so nothing was saved: {type(error).__name__}", "check that .athena can be written")
        tools.reset_secret_cache()
    kept = tuple(conn if c.id == conn.id else c for c in settings.custom) if before is not None else (*settings.custom, conn)
    try:
        store.save_settings(replace(settings, custom=kept, problem=""), MODELS_PATH)
    except OSError as error:
        return _store_fault(f"the model settings could not be written: {type(error).__name__}", "check that .athena can be written")
    return _print(ok({"id": conn.id, "label": conn.label, "base_url": conn.base_url, "models": list(conn.models),
                      "key": "set" if store.custom_key_set(conn.id, KEYS_PATH) else "not set"}))


def _origin(base_url: str) -> tuple[str, str, int]:
    """(scheme, host, port) with the default port made explicit, for comparing where a key would be sent."""
    parts = urlsplit(base_url)
    scheme = parts.scheme.lower()
    return scheme, (parts.hostname or "").lower(), parts.port or (443 if scheme == "https" else 80)


def _id_word(word: str) -> str | None:
    """The valid id of an ``id=<id>`` word, or None."""
    name, mark, value = word.partition("=")
    if name != "id" or not mark:
        return None
    try:
        return custom.check_id(value)
    except ValueError:
        return None


def custom_delete(argv: Sequence[str]) -> int:
    """``[id=<id>]``: forget the other API, its key and the picks that name it. Deleting one that is not there is still an answer."""
    conn_id = _id_word(argv[0]) if len(argv) == 1 else None
    if conn_id is None:
        return _print(fail(custom._MSG_ID, "id=<name>"))
    settings = _settings()
    route = f"custom:{conn_id}"
    cleared = [role for role in picks.ROLES if settings.picks.get(role) is not None and settings.picks[role].route == route]
    try:  # the key first: with it gone nothing can pick it up again, and a failure here changes nothing
        store.delete_custom_key(conn_id, KEYS_PATH)
    except ValueError as error:
        return _store_fault(str(error), "fix or delete the key store")
    except OSError as error:
        return _store_fault(f"the key could not be removed, so nothing was changed: {type(error).__name__}", "check that .athena can be written")
    tools.reset_secret_cache()
    try:
        if any(c.id == conn_id for c in settings.custom) or cleared:
            remaining = {role: pick for role, pick in settings.picks.items() if pick.route != route}
            store.save_settings(replace(settings, custom=tuple(c for c in settings.custom if c.id != conn_id), picks=remaining, problem=""), MODELS_PATH)
    except OSError as error:
        return _store_fault(f"the other API could not be removed: {type(error).__name__}", "check that .athena can be written")
    tools.reset_secret_cache()
    return _print(ok({"id": conn_id, "deleted": True, "picks_cleared": cleared}))


def custom_key_set(argv: Sequence[str]) -> int:
    """``[id=<id>, value]``: store the key of an existing other API. No answer repeats an argument, which may be the key in the wrong place."""
    conn_id = _id_word(argv[0]) if len(argv) == 2 else None
    if conn_id is None:
        return _print(fail("expected id=<name> and a key", "id=<name>, then the key as one word"))
    if not any(c.id == conn_id for c in _settings().custom):
        return _print(fail(_MSG_NO_CUSTOM, "add the other API first"))
    try:
        store.key_value(custom.key_name(conn_id), argv[1])
    except ValueError as error:  # the store's messages never hold the value
        return _print(fail(str(error), "paste the key as one word, without spaces or line breaks"))
    try:
        store.set_custom_key(conn_id, argv[1], KEYS_PATH)
    except ValueError as error:
        return _store_fault(str(error), "fix or delete the key store")
    except OSError as error:
        return _store_fault(f"the key store could not be written: {type(error).__name__}", "check that .athena can be written")
    tools.reset_secret_cache()
    return _print(ok({"id": conn_id, "key": "set"}))


def custom_key_delete(argv: Sequence[str]) -> int:
    """``[id=<id>]``: forget the key of an other API."""
    conn_id = _id_word(argv[0]) if len(argv) == 1 else None
    if conn_id is None:
        return _print(fail(custom._MSG_ID, "id=<name>"))
    try:
        store.delete_custom_key(conn_id, KEYS_PATH)
    except ValueError as error:
        return _store_fault(str(error), "fix or delete the key store")
    except OSError as error:
        return _store_fault(f"the key store could not be written: {type(error).__name__}", "check that .athena can be written")
    tools.reset_secret_cache()
    return _print(ok({"id": conn_id, "key": "not set"}))


# ---- the acknowledgement of a contained coding agent (more-agents design 3.4) ------------------------------------------------------------


def _contained(name: str) -> bool:
    spec = AGENTS.get(name)
    return spec is not None and spec.contained


def agent_ack_set(argv: Sequence[str]) -> int:
    """``[name, version]``: store that the person accepted this version of a contained agent's warning. No answer repeats a refused word."""
    if len(argv) != 2 or not _contained(argv[0]) or acks.ACK_VERSIONS.get(argv[0]) != argv[1]:
        return _print(fail(acks.MSG_UNKNOWN, "reload the page and read the warning again"))
    name, version = argv
    try:
        acks.record_ack(name, version, connections.ACKS_PATH)
    except OSError as error:
        return _store_fault(f"the acknowledgement could not be written: {type(error).__name__}", "check that .athena can be written")
    return _print(ok({"agent": name, "acknowledged": True, "version": version}))


def agent_ack_delete(argv: Sequence[str]) -> int:
    """``[name]``: withdraw the acknowledgement, then switch the agent off, forget its check and clear the picks naming it. The
    acknowledgement goes first, so a later failure leaves the agent unusable; every step is tried and any failure is reported."""
    if len(argv) != 1 or not _contained(argv[0]):
        return _print(fail("expected a coding agent that has a warning to withdraw", "codex or gemini-cli"))
    name = argv[0]
    failed: list[str] = []
    try:
        acks.forget_ack(name, connections.ACKS_PATH)
    except (ValueError, OSError):
        failed.append("the acknowledgement")
    settings = _settings()
    cleared = [role for role in picks.ROLES if role in settings.picks and settings.picks[role].route == name]
    if settings.enabled.get(name) is True or settings.agent == name or cleared:  # otherwise there is nothing to write
        off = replace(settings, enabled={**settings.enabled, name: False}, agent=None if settings.agent == name else settings.agent,
                      picks={role: pick for role, pick in settings.picks.items() if pick.route != name}, problem="")
        try:
            store.save_settings(off, MODELS_PATH)
        except OSError:
            failed.append("the model settings")
            cleared = []
    try:
        store.forget_check(name, CHECKS_PATH)
    except OSError:
        failed.append("the check record")
    if failed:
        return _store_fault(f"the agent was not fully withdrawn; could not change: {', '.join(failed)}", "check .athena and withdraw again")
    return _print(ok({"agent": name, "acknowledged": False, "picks_cleared": cleared}))
