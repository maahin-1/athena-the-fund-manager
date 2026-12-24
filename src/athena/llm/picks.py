"""Rules for the models the owner picks (design sections 3.1, 3.2, 3.9 and 6) and the summary of which models answered.

Every refusal text is fixed and holds nothing of the value it refused. Whether a route is usable is decided by the caller
(it knows the keys and the agent checks) and passed in; nothing here reads a file, a key or the environment, and no model
is asked."""
from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import replace
from typing import Any

from athena.llm.agent_client import AGENTS, MODEL_ID
from athena.llm.custom import _MSG_MODEL
from athena.llm.families import FAMILY_NAMES, UNKNOWN, badge_dict, describe, family_of
from athena.llm.store import PROVIDER_NAMES, ModelSettings, Pick

ROLES = ("specialist", "judge", "chat")
ROUTE_LABELS = {"openrouter": "OpenRouter", "nvidia": "NVIDIA", "openai": "OpenAI", "claude-code": "Claude Code", "codex": "Codex",
                "gemini-cli": "Gemini CLI"}

_MSG_ROLE = "That role cannot be picked."
_MSG_ROUTE = "That route is not one this program knows."
_MSG_CONFLICT = (
    'While "Judge from another family" is on, the judge must come from another family than the analysts: '
    "both are {family}. Pick a judge of another family, or switch that setting off."
)
_MSG_NOT_CONNECTED = "{label} is not connected: {reason}. Connect it in the Connections tab or pick another."


def route_ok(route: str, custom_ids: Collection[str]) -> bool:
    """A provider, a coding agent or ``custom:<id>`` of an other API that exists."""
    if not isinstance(route, str):
        return False
    if route.startswith("custom:"):
        conn_id = route[len("custom:"):]
        return bool(conn_id) and conn_id in custom_ids
    return route in PROVIDER_NAMES or route in AGENTS


def _source(pick: Pick) -> str:
    return f"{pick.route}:{pick.model}"


def _family_name(family: str) -> str:
    return FAMILY_NAMES.get(family, FAMILY_NAMES[UNKNOWN])


def family_conflict(analyst_family: str, judge_pick: Pick | None, rule_on: bool) -> str | None:
    """The refusal text when the rule is on and the judge is of the analysts' family; None otherwise. A family that is
    not known never conflicts."""
    if not rule_on or judge_pick is None or analyst_family == UNKNOWN:
        return None
    if family_of(_source(judge_pick)) != analyst_family:
        return None
    return _MSG_CONFLICT.format(family=_family_name(analyst_family))


def conflict_note(analyst_family: str, judge_pick: Pick | None) -> str | None:
    """With the rule off, what to note about the judge: both of one family, or that a family is not known."""
    if judge_pick is None:
        return None
    judge = family_of(_source(judge_pick))
    if judge == UNKNOWN or analyst_family == UNKNOWN:
        return "family not known"
    if judge == analyst_family:
        return f"judge and analysts are both {_family_name(judge)}"
    return None


def analyst_family(settings: ModelSettings, specialist_chain_first: str | None) -> str:
    """The family of the specialist pick, else of the first model of the specialist chain, else ``unknown``."""
    pick = settings.picks.get("specialist")
    if pick is not None:
        return family_of(_source(pick))
    if specialist_chain_first:
        return family_of(specialist_chain_first)
    return UNKNOWN


def _route_label(route: str, settings: ModelSettings) -> str:
    if route.startswith("custom:"):
        conn = next((c for c in settings.custom if c.id == route[len("custom:"):]), None)
        return conn.label if conn is not None else "That connection"
    return ROUTE_LABELS.get(route, "That route")


def validate(
    picks: Mapping[str, Pick | None],
    settings: ModelSettings,
    usable: Mapping[str, tuple[bool, str]],
    specialist_chain_first: str | None,
) -> str | None:
    """The first refusal text for ``picks`` (a role mapped to a pick, or to None to clear it), or None when all can be
    saved. The family rule is checked on the picks as they would stand: the saved ones, changed by ``picks``."""
    custom_ids = {c.id for c in settings.custom}
    for role, pick in picks.items():
        if role not in ROLES:
            return _MSG_ROLE
        if pick is None:
            continue
        if not route_ok(pick.route, custom_ids):
            return _MSG_ROUTE
        if not isinstance(pick.model, str) or not MODEL_ID.fullmatch(pick.model):
            return _MSG_MODEL
        ok, reason = usable.get(pick.route, (False, "it is not available"))
        if not ok:
            return _MSG_NOT_CONNECTED.format(label=_route_label(pick.route, settings), reason=reason)
    merged = {role: p for role, p in {**settings.picks, **picks}.items() if p is not None}
    family = analyst_family(replace(settings, picks=merged), specialist_chain_first)
    return family_conflict(family, merged.get("judge"), settings.judge_other_family)


def _unwrap(source: str) -> str:
    text = source.strip()
    if text.lower().startswith("cache (") and text.endswith(")"):
        return text[len("cache ("):-1].strip()
    return text


def _by_contained_agent(source: str) -> bool:
    """Whether ``source`` (``route:model``) is a coding agent whose tools cannot be switched off."""
    spec = AGENTS.get(source.partition(":")[0].strip().lower())
    return spec is not None and spec.contained


def models_used(calls: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """One row per role from the run envelope's calls (design 3.9): the specialist, judge and chat first, then any other
    role in the order first seen. A call with no role is not a row. ``fallback`` is true when an answering source,
    with ``cache (...)`` unwrapped, differs from the one asked. A row also holds ``contained: True`` (and otherwise no
    such key) when a contained agent gave any of its answers."""
    by_role: dict[str, dict[str, Any]] = {}
    for call in calls:
        role = str(call.get("role") or "")
        if not role:
            continue
        row = by_role.setdefault(role, {"role": role, "asked": "", "answered": [], "from_cache": 0})
        if not row["asked"]:
            row["asked"] = str(call.get("asked") or "")
        if call.get("origin") == "cache" or str(call.get("responding_model", "")).lower().startswith("cache ("):
            row["from_cache"] += 1
        if call.get("outcome") == "answered":
            answered = _unwrap(str(call.get("responding_model") or ""))
            if answered and answered not in row["answered"]:
                row["answered"].append(answered)
    order = {role: index for index, role in enumerate(ROLES)}
    rows = sorted(by_role.values(), key=lambda r: order.get(r["role"], len(order)))  # stable: others keep first-seen order
    for row in rows:
        asked = row["asked"].strip().lower()
        row["fallback"] = bool(asked) and any(a.strip().lower() != asked for a in row["answered"])
        row["badge"] = badge_dict(describe(row["asked"]))
        row["answered_badges"] = [badge_dict(describe(a)) for a in row["answered"]]
    return [
        {
            **{key: row[key] for key in ("role", "asked", "answered", "fallback", "from_cache", "badge", "answered_badges")},
            **({"contained": True} if any(map(_by_contained_agent, row["answered"])) else {}),
        }
        for row in rows
    ]
