"""How a registry tool is described to a model: its argument schema and its description.

The MCP server and the dashboard chat both read it from here, so the two describe a tool the same way. Nothing here
imports the MCP SDK: the chat works where the SDK is not installed.
"""
from __future__ import annotations

from typing import Any

from athena.agent import tools
from athena.agent.envelope import fail

CHANGES_STATE = " Changes local state."
# Cancel and kill act on the broker's own orders when the mode is live, which is more than a local change.
CHANGES_STATE_AND_BROKER = " Changes local state; in live mode acts on real orders at the broker."
ACTS_ON_BROKER_TOOLS = frozenset({"trade_cancel", "trade_kill"})
SPENDS_MODEL_CALLS = " Spends model calls."

_JSON_TYPES = {str: "string", int: "integer", float: "number", bool: "boolean"}


def _json_type(param: tools.Param) -> str:
    try:
        return _JSON_TYPES[param.kind]
    except KeyError:
        raise TypeError(f"parameter {param.name!r} has a type with no JSON form: {param.kind!r}") from None


def input_schema(tool: tools.Tool) -> dict[str, Any]:
    """The JSON schema of a tool's arguments, from its ``Param`` list."""
    properties: dict[str, Any] = {}
    for param in tool.params:
        item: dict[str, Any] = {"type": _json_type(param)}
        if param.choices:
            item["enum"] = list(param.choices)
        prop = {"type": "array", "items": item} if param.many else item
        prop["description"] = param.help
        if param.default is not None:
            prop["default"] = param.default
        properties[param.name] = prop
    schema: dict[str, Any] = {"type": "object", "properties": properties, "additionalProperties": False}
    required = [param.name for param in tool.params if param.required]
    if required:
        schema["required"] = required
    return schema


def describe(tool: tools.Tool) -> str:
    """The tool's summary, then what a caller should know before using it."""
    says_model_calls = "model call" in tool.summary.lower()  # do not say it twice
    changes = CHANGES_STATE_AND_BROKER if tool.name in ACTS_ON_BROKER_TOOLS else CHANGES_STATE
    notes = ("" if tool.read_only else changes) + (SPENDS_MODEL_CALLS if tool.calls_model and not says_model_calls else "")
    if not notes:
        return tool.summary
    # a summary with no full stop would run into the note
    return (tool.summary if tool.summary.endswith((".", "!", "?")) else tool.summary + ".") + notes


def unknown_arguments(name: str, given: Any) -> dict | None:
    """A failure naming the arguments the tool does not have, or None when there are none (or the tool is not known).

    The tools read the keys they know and would drop the rest without a word, so a misspelt option (``from`` for ``years``)
    would run the call as if it had not been given. Better to say so.
    """
    tool = tools.REGISTRY.get(name)
    if tool is None or not isinstance(given, dict):
        return None
    known = [param.name for param in tool.params]
    extra = sorted(str(key)[:40] for key in given if key not in known)
    if not extra:
        return None
    return fail(
        f"unknown argument(s) for {name}: {', '.join(extra)}",
        f"the arguments of {name} are: {', '.join(known) or 'none'}",
    )
