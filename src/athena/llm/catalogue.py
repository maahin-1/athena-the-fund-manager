"""A short curated list of models per route, for the model picker.

Every model of ``router.TIERS`` is listed. The ids that are not in ``TIERS`` were copied from the vendors' own pages:

- Claude Code pinned ids ``claude-opus-5-5``, ``claude-sonnet-5``, ``claude-haiku-4-5``, and the aliases ``default``,
  ``opus``, ``sonnet``, ``haiku``: https://code.claude.com/docs/en/model-config, read 24 December 2026.
- OpenRouter ``anthropic/claude-opus-5.5``, ``anthropic/claude-sonnet-5.5``, ``anthropic/claude-haiku-5.5``,
  ``openai/gpt-6.2-sol``, ``openai/gpt-6.1-sol``, ``openai/gpt-6-luna``: https://openrouter.ai/models, read 24 December 2026.

Codex and Gemini CLI have no entries: they choose their own model. The family and line of an entry are never typed
here; ``entry_view`` takes them from ``families.describe``."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from athena.llm.families import describe

Cost = Literal["free", "paid", "subscription", "local", "unknown"]


@dataclass(frozen=True)
class CatalogueEntry:
    model: str
    label: str
    cost: Cost


CATALOGUE: dict[str, tuple[CatalogueEntry, ...]] = {
    "openrouter": (
        CatalogueEntry("google/gemma-4-26b-a4b-it:free", "Gemma 4 26B (free)", "free"),
        CatalogueEntry("nvidia/nemotron-3-super-120b-a12b:free", "Nemotron 3 Super 120B (free)", "free"),
        CatalogueEntry("nvidia/nemotron-3-ultra-550b-a55b:free", "Nemotron 3 Ultra 550B (free)", "free"),
        CatalogueEntry("anthropic/claude-opus-5.5", "Claude Opus 5.5", "paid"),
        CatalogueEntry("anthropic/claude-sonnet-5.5", "Claude Sonnet 5.5", "paid"),
        CatalogueEntry("anthropic/claude-haiku-5.5", "Claude Haiku 5.5", "paid"),
        CatalogueEntry("openai/gpt-6.2-sol", "GPT 6.2 Sol", "paid"),
        CatalogueEntry("openai/gpt-6.1-sol", "GPT 6.1 Sol", "paid"),
        CatalogueEntry("openai/gpt-6-luna", "GPT 6 Luna", "paid"),
    ),
    "nvidia": (
        CatalogueEntry("openai/gpt-oss-20b", "GPT-OSS 20B", "free"),
        CatalogueEntry("nvidia/nemotron-3-super-120b-a12b", "Nemotron 3 Super 120B", "free"),
        CatalogueEntry("nvidia/nemotron-3-ultra-550b-a55b", "Nemotron 3 Ultra 550B", "free"),
    ),
    "openai": (
        CatalogueEntry("gpt-5.4-nano", "GPT-5.4 nano", "paid"),
        CatalogueEntry("gpt-5.4-mini", "GPT-5.4 mini", "paid"),
        CatalogueEntry("gpt-5.4", "GPT-5.4", "paid"),
    ),
    "claude-code": (
        CatalogueEntry("default", "Default (the account's choice)", "subscription"),
        CatalogueEntry("opus", "Opus", "subscription"),
        CatalogueEntry("sonnet", "Sonnet", "subscription"),
        CatalogueEntry("haiku", "Haiku", "subscription"),
        CatalogueEntry("claude-opus-5-5", "Claude Opus 5.5 (pinned)", "subscription"),
        CatalogueEntry("claude-sonnet-5", "Claude Sonnet 5 (pinned)", "subscription"),
        CatalogueEntry("claude-haiku-4-5", "Claude Haiku 4.5 (pinned)", "subscription"),
    ),
}


def entries_for(route: str) -> tuple[CatalogueEntry, ...]:
    """The listed models of a route; empty for an unknown route or one that picks its own model (codex, gemini-cli)."""
    return CATALOGUE.get(route, ())


def entry_view(route: str, entry: CatalogueEntry) -> dict[str, str]:
    """An entry as plain strings, with the family, company and line taken from ``describe``."""
    badge = describe(f"{route}:{entry.model}")
    return {"model": entry.model, "label": entry.label, "cost": entry.cost,
            "family": badge.family, "family_name": badge.family_name, "line": badge.line}


def cost_of(route: str, model: str) -> Cost:
    """``free`` for a ``:free`` id or NVIDIA, ``subscription`` for Claude Code, else the listed cost, else ``unknown``."""
    if model.endswith(":free") or route == "nvidia":
        return "free"
    if route == "claude-code":
        return "subscription"
    return next((e.cost for e in entries_for(route) if e.model == model), "unknown")
