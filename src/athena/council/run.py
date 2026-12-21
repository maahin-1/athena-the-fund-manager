"""Convening the council on one stock: the evidence sheet, the debate when there is a conflict, then the judge.

The council runs beside the blend, never in place of it: its answer is stored with the verdict (`payload["council"]`) and the blend's rating stays the verdict, so the two can be
scored against each other on the same stocks and the council promoted only if it wins. It costs model calls, so it runs only when asked for (`mode="always"`) or when the analysts conflict or
the decision is REVIEW (`mode="conflicts"`)."""
from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from athena.council import debate, judge
from athena.llm.families import UNKNOWN, family_of

ALWAYS, CONFLICTS = "always", "conflicts"


@dataclass(frozen=True)
class Council:
    debate_llm: Any  # something with .complete(system, user): the specialist tier
    judge_llm: Any  # the strongest tier the owner has named
    judge_name: str = ""
    mode: str = CONFLICTS
    judge_for: Callable[[str], tuple[Any, str]] | None = None  # `StaticRouter.judge_client`: picks the judge once the analysts' models are known, instead of `judge_llm`


def wanted(council: Council, sheet: Mapping[str, Any]) -> bool:
    if council.mode == ALWAYS:
        return True
    return bool(sheet.get("conflict")) or (sheet.get("decision") or {}).get("type") == "REVIEW"


def _served_by(source: str) -> tuple[str, str]:
    """``(provider, model)`` of a source string, also when it is ``cache (...)``."""
    if source.startswith("cache (") and source.endswith(")"):
        source = source[len("cache ("):-1]
    provider, colon, model = source.partition(":")
    return (provider, model) if colon else ("", source)


def answering(calls: Sequence[Mapping[str, Any]]) -> list[str]:
    """The source of each recorded request that a model answered. A request nobody answered says nothing about which
    families the analysts were; an answered cache hit of unknown origin stays, as a family that cannot be told."""
    return [str(call.get("responding_model", "")) for call in calls if call.get("outcome", "answered") == "answered"]


def convene(council: Council, sheet: Mapping[str, Any], analyst_sources: Sequence[str] = ()) -> dict[str, Any] | None:
    """The council's record for the sheet, or None when it was not called for. `analyst_sources` are the models that served the analysts, one per request; without any, the last model of
    `debate_llm` (the analysts' client) stands for them."""
    if not wanted(council, sheet):
        return None
    sources = [s for s in analyst_sources if family_of(s) != UNKNOWN] or [str(getattr(council.debate_llm, "last_source", ""))]  # read before the debate uses that client
    families = Counter(family_of(s) for s in sources)
    untold = any(family_of(s) == UNKNOWN for s in analyst_sources)  # one of them may be of the judge's family
    most = families.most_common(1)[0][0]
    judge_llm, choice, judge_name = council.judge_llm, "off", council.judge_name
    if council.judge_for is not None:
        judge_llm, choice = council.judge_for(next(s for s in sources if family_of(s) == most))
        judge_name = ", ".join(getattr(judge_llm, "names", [])) or judge_name
    held = debate.hold(sheet, council.debate_llm)
    facts = {f["id"]: {k: f.get(k) for k in ("name", "value", "unit", "window")} for f in sheet["facts"]}  # what each cited id stands for, so a reader need not know the sheet
    decided = judge.decide(sheet, held, judge_llm)
    failed = "failed" in decided
    provider, model = _served_by("" if failed else str(getattr(judge_llm, "last_source", "")))  # a failed judge's client may still name an earlier call
    family = family_of(f"{provider}:{model}" if provider else model)
    differs = family != UNKNOWN and not untold and UNKNOWN not in families and family not in families
    if choice != "off" and not failed:
        choice = "other" if differs else "same"  # by who answered, not who was asked first
    decided.update(provider=provider, model=model, family=family, family_differs=differs, family_check=choice)
    return {"mode": council.mode, "judge_model": judge_name, "debate": held, "judge": decided, "facts": facts}
