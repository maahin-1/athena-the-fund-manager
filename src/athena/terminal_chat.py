"""The chat's operations for the terminal helper: today's history, clearing it, the chat settings, the model settings and
the set-up status. Each prints one envelope. Arguments are short ``name=value`` words (the helper allows 16 of 300
characters). The model settings and the chat settings are written here and by no registry tool, so neither the chat's
model nor an MCP agent can change them (decision D12). No answer holds a key, a token or a file's content."""
from __future__ import annotations

import contextlib
import sys
from collections.abc import Sequence
from dataclasses import asdict, replace
from datetime import datetime, timezone

from athena.agent import tools
from athena.agent.envelope import dumps, fail, ok
from athena.agent.t_status import SUBSCRIPTION_WARNING
from athena.chat import history
from athena.llm import acks, picks, store
from athena.llm.agent_client import AGENTS
from athena.llm.store import PROVIDER_NAMES, ModelSettings

CHAT_DIR = history.CHAT_DIR  # seams the tests replace
SETTINGS_PATH = history.SETTINGS_PATH
MODELS_PATH = store.SETTINGS_PATH
ACKS_PATH = acks.ACKS_PATH
CONTAINED_NEEDS_ACK = "Accept this coding agent's warning in Connections before switching it on."
CONTAINED_NOT_LEADING = "Codex and Gemini CLI can be picked for a role in Models for the analysis; they do not lead every role."
_BOOLS = {"true": True, "false": False}
_STORE = "the chat's files could not be read or written; check that .athena can be written"


def _print(result: dict) -> int:
    print(dumps(result))
    return 0


def _fault(error: str, hint: str) -> int:
    return _print({**fail(error, hint), "fault": "store"})


def _pairs(argv: Sequence[str], names: Sequence[str], repeatable: Sequence[str] = ()) -> dict[str, list[str]] | None:
    """The ``name=value`` words, each name from ``names`` and given once unless it is in ``repeatable``; None otherwise."""
    found: dict[str, list[str]] = {}
    for word in argv:
        name, mark, value = word.partition("=")
        if not mark or name not in names or (name in found and name not in repeatable):
            return None
        found.setdefault(name, []).append(value)
    return found


def _flag(values: list[str] | None) -> bool | None:
    return _BOOLS.get(values[0]) if values else None


def _page_entry(entry: history.Entry, open_ids: frozenset[str] | set[str] = frozenset()) -> dict:
    cleaned = history.cleaned(entry)  # a hand-edited day file is cleaned again
    out: dict = {"at": cleaned.at, "role": cleaned.role, "text": history.cut(cleaned.text), "disclaimer": cleaned.disclaimer}
    if cleaned.tool:
        out["tool"], out["ok"] = cleaned.tool, cleaned.ok
    card = cleaned.card
    if cleaned.role == "card" and isinstance(card, dict):
        lines = card.get("lines")
        out["card"] = {"id": str(card.get("id", "")), "kind": str(card.get("kind", "")), "title": str(card.get("title", "")),
                       "lines": [str(line) for line in lines] if isinstance(lines, list) else [],
                       "open": str(card.get("id", "")) in open_ids}  # still waiting for a click: in pending.json and not expired
    return out


def chat_history(argv: Sequence[str]) -> int:
    now = datetime.now(timezone.utc)
    entries, problem = history.today(CHAT_DIR, now)
    try:
        waiting = history.open_cards(CHAT_DIR, now)
    except Exception:  # noqa: BLE001 - a lock timeout or an unreadable folder: no card is shown as open
        waiting = set()
    return _print(ok({"entries": [_page_entry(entry, waiting) for entry in entries], "problem": problem}))


def chat_clear(argv: Sequence[str]) -> int:
    try:
        deleted = history.clear(CHAT_DIR)
    except Exception as error:  # noqa: BLE001 - a lock timeout too; the text of an error is not repeated
        return _fault(f"{_STORE} ({type(error).__name__})", "close other copies of the chat and try again")
    return _print(ok({"deleted": deleted}))


def chat_settings_get(argv: Sequence[str]) -> int:
    settings, problem = history.load_chat_settings(SETTINGS_PATH)
    return _print(ok({**asdict(settings), "problem": problem}))


def chat_settings_set(argv: Sequence[str]) -> int:
    """Any of ``broker_tools``, ``allow_free_private`` and ``always_use_model`` as ``=true`` or ``=false``, at least one; what is
    not named stays as it was, and a value that is named must be true or false."""
    found = _pairs(argv, ("broker_tools", "allow_free_private", "always_use_model"))
    given = {name: _flag((found or {}).get(name)) for name in ("broker_tools", "allow_free_private", "always_use_model")}
    broker, free, always = given.values()
    if not found or any(name in found and value is None for name, value in given.items()):
        return _print(fail("expected at least one of broker_tools, allow_free_private and always_use_model, each as true or false", ""))
    current, _problem = history.load_chat_settings(SETTINGS_PATH)
    saved = history.ChatSettings(current.broker_tools if broker is None else broker,
                                 current.allow_free_private if free is None else free,
                                 current.always_use_model if always is None else always)
    try:
        history.save_chat_settings(saved, SETTINGS_PATH)
    except OSError as error:
        return _fault(f"the chat settings could not be written: {type(error).__name__}", "check that .athena can be written")
    return _print(ok(asdict(saved)))


def _family_conflict(settings: ModelSettings) -> str | None:
    """The refusal text when ``settings`` as they stand would have a judge pick of the analysts' family, with the rule taken as on."""
    from athena import terminal_models

    judge = settings.picks.get("judge")
    if judge is None:
        return None
    first = None if "specialist" in settings.picks else terminal_models.specialist_first(settings)
    return picks.family_conflict(picks.analyst_family(settings, first), judge, True)


def models_settings_save(argv: Sequence[str]) -> int:
    """``enable=<name>`` and ``disable=<name>`` (any number), ``order=<a,b,c>``, ``agent=<name|none>``,
    ``judge_other_family=true|false``, ``acknowledged=true``. What is not named stays as it was. Switching Claude Code
    on when it was off needs ``acknowledged=true``; switching a contained agent on needs its stored acknowledgement, and
    ``acknowledged`` does not count for it. A contained agent is never ``agent``. All checked here, not only by the page."""
    found = _pairs(argv, ("enable", "disable", "order", "agent", "judge_other_family", "acknowledged"), ("enable", "disable"))
    names = {*PROVIDER_NAMES, *AGENTS}
    expected = "enable=<name>, disable=<name>, order=<a,b,c>, agent=<name or none>, judge_other_family=<true or false>, acknowledged=true"
    if found is None:
        return _print(fail("expected name=value words", expected))
    on, off = found.get("enable", []), found.get("disable", [])
    order = [name for name in found["order"][0].split(",") if name] if "order" in found else None
    agent = found.get("agent", [None])[0]
    judge, acknowledged = _flag(found.get("judge_other_family")), _flag(found.get("acknowledged"))
    if (not set(on) | set(off) <= names or set(on) & set(off) or (order is not None and (not set(order) <= set(PROVIDER_NAMES) or len(set(order)) != len(order)))
            or (agent is not None and agent != "none" and agent not in AGENTS)
            or ("judge_other_family" in found and judge is None) or ("acknowledged" in found and acknowledged is not True)):
        return _print(fail("a name or value is not one this program knows", expected))
    if agent in AGENTS and AGENTS[agent].contained:
        return _print(fail(CONTAINED_NOT_LEADING, "pick it for a role in Models for the analysis"))
    if any(name in AGENTS and AGENTS[name].contained and not acks.ack_ok(name, ACKS_PATH) for name in on):
        return _print(fail(CONTAINED_NEEDS_ACK, "read the warning in Connections and tick the box"))
    current = store.load_settings(MODELS_PATH) or ModelSettings({}, (), None, False)
    enabled = {**current.enabled, **dict.fromkeys(on, True), **dict.fromkeys(off, False)}
    if any(name in AGENTS and not AGENTS[name].contained and enabled.get(name) is True and current.enabled.get(name) is not True for name in on) and acknowledged is not True:
        return _print(fail(SUBSCRIPTION_WARNING, "show this warning, and send acknowledged=true once it is accepted"))
    saved = replace(current, enabled=enabled, order=tuple(order) if order is not None else current.order,
                    agent=current.agent if agent is None else (None if agent == "none" else agent),
                    judge_other_family=current.judge_other_family if judge is None else judge, problem="")
    # The family rule (design 3.2) is judged on the settings as they would stand after this save, not on the ones before it. A save is
    # refused when it leaves the rule on over a conflict that it makes or that the rule being switched on brings in. A conflict that was
    # already there with the rule already on is not made worse by an unrelated save (the page sends the rule with every save), and a save that resolves it passes.
    if saved.judge_other_family and saved.picks.get("judge") is not None:
        conflict = _family_conflict(saved)
        if conflict is not None and (not current.judge_other_family or _family_conflict(current) is None):
            return _print(fail(conflict, "pick a judge of another family in the model picker, or switch the setting off" if current.judge_other_family else "pick a judge of another family in the model picker, or leave the setting off"))
    try:
        store.save_settings(saved, MODELS_PATH)
    except OSError as error:
        return _fault(f"the model settings could not be written: {type(error).__name__}", "check that .athena can be written")
    return _print(ok({"enabled": saved.enabled, "order": list(saved.order), "agent": saved.agent, "judge_other_family": saved.judge_other_family}))


def _tool(name: str) -> dict:
    with contextlib.redirect_stdout(sys.stderr):  # loading the tools prints too: nothing may reach stdout but the reply
        tools.load_all()
        return tools.call(name, {})


def _picked_contained(agents: Sequence[dict]) -> bool:
    """Whether a contained agent that is picked for a role can be used: switched on, its warning accepted and its check
    passed. ``agents`` are the rows of ``models_status``; a contained agent is never "chosen", only picked."""
    settings = store.load_settings(MODELS_PATH)
    picked = {pick.route for pick in settings.picks.values()} if settings is not None else set()
    return any(
        a.get("name") in picked and a["name"] in AGENTS and AGENTS[a["name"]].contained and a.get("enabled")
        and a.get("check") == "checked" and acks.ack_ok(a["name"], ACKS_PATH)
        for a in agents
    )


def setup_status(argv: Sequence[str]) -> int:
    """Whether a model is ready, which broker is configured and the trading mode. No broker login is made."""
    models = _tool("models_status")
    if not models.get("ok") or not isinstance(models.get("data"), dict):
        return _print(fail("the model status could not be read", "run athena models status"))
    data = models["data"]
    keyed = any(p.get("key") == "set" and p.get("enabled") is not False for p in data.get("providers", []))
    agent = any(a.get("chosen") and a.get("enabled") and a.get("check") == "checked" for a in data.get("agents", []))
    broker, mode = None, "unknown"
    brokers = _tool("brokers_status")
    if brokers.get("ok") and isinstance(brokers.get("data"), dict):
        configured = brokers["data"].get("configured_broker")
        broker = configured if isinstance(configured, str) and configured else None
        mode = str(brokers["data"].get("mode", "unknown"))
    ready = keyed or agent or _picked_contained(data.get("agents", []))
    return _print(ok({"model_ready": ready, "broker": broker, "mode": mode}))
