"""A short curated list of models per route, for the model picker.

Every model of ``router.TIERS`` is listed. The ids that are not in ``TIERS`` were copied from the vendors' own pages:

- Claude Code pinned ids ``claude-opus-5-5``, ``claude-sonnet-5``, ``claude-haiku-4-5``, and the aliases ``default``,
  ``opus``, ``sonnet``, ``haiku``: https://code.claude.com/docs/en/model-config, read 24 December 2026.
- OpenRouter ``anthropic/claude-opus-5.5``, ``anthropic/claude-sonnet-5.5``, ``anthropic/claude-haiku-5.5``,
  ``openai/gpt-6.2-sol``, ``openai/gpt-6.1-sol``, ``openai/gpt-6-luna``: https://openrouter.ai/models, read 24 December 2026.

- Codex: ``default`` plus the 12 listed slugs of ``codex debug models --bundled`` of 0.179.0, read 24 December 2026.
- Gemini CLI: ``default`` (sends no ``-m``) plus the aliases ``auto``, ``pro``, ``flash``, ``flash-lite``:
  github.com/google-gemini/gemini-cli ``docs/cli/cli-reference.md`` "Model aliases", read 24 December 2026.

Which codex slugs a given ChatGPT plan allows is not known; detection and the error mapping cover that. The family and line of an entry are never typed
here; ``entry_view`` takes them from ``families.describe``."""
from __future__ import annotations

import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

from athena.llm import models_lists
from athena.llm.agent_client import AGENTS
from athena.llm.families import describe

Cost =Literal["free", "paid", "subscription", "local", "unknown"]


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
    "codex": (
        CatalogueEntry("default", "Default (Codex's choice)", "subscription"),
        CatalogueEntry("gpt-6.3-astra", "GPT 6.3 Astra", "subscription"),
        CatalogueEntry("gpt-6.2-sol", "GPT 6.2 Sol", "subscription"),
        CatalogueEntry("gpt-6.2-astra", "GPT 6.2 Astra", "subscription"),
        CatalogueEntry("gpt-6.1-terra", "GPT 6.1 Terra", "subscription"),
        CatalogueEntry("gpt-6.1-sol", "GPT 6.1 Sol", "subscription"),
        CatalogueEntry("gpt-6-astra", "GPT 6 Astra", "subscription"),
        CatalogueEntry("gpt-6-sol", "GPT 6 Sol", "subscription"),
        CatalogueEntry("gpt-6-luna", "GPT 6 Luna", "subscription"),
        CatalogueEntry("gpt-5.6-sol", "GPT 5.6 Sol", "subscription"),
        CatalogueEntry("gpt-5.6-terra", "GPT 5.6 Terra", "subscription"),
        CatalogueEntry("gpt-5.6-luna", "GPT 5.6 Luna", "subscription"),
        CatalogueEntry("gpt-5.5", "GPT 5.5", "subscription"),
    ),
    "gemini-cli": (
        CatalogueEntry("default", "Default (Gemini CLI's choice)", "subscription"),
        CatalogueEntry("auto", "Auto", "subscription"),
        CatalogueEntry("pro", "Pro", "subscription"),
        CatalogueEntry("flash", "Flash", "subscription"),
        CatalogueEntry("flash-lite", "Flash-Lite", "subscription"),
    ),
}


def entries_for(route: str) -> tuple[CatalogueEntry, ...]:
    """The listed models of a route; empty for an unknown route."""
    return CATALOGUE.get(route, ())


def entry_view(route: str, entry: CatalogueEntry) -> dict[str, str]:
    """An entry as plain strings, with the family, company and line taken from ``describe``."""
    badge = describe(f"{route}:{entry.model}")
    return {"model": entry.model, "label": entry.label, "cost": entry.cost,
            "family": badge.family, "family_name": badge.family_name, "line": badge.line}


def cost_of(route: str, model: str) -> Cost:
    """``free`` for a ``:free`` id or NVIDIA, ``subscription`` for any agent route, else the listed cost, else ``unknown``."""
    if model.endswith(":free") or route == "nvidia":
        return "free"
    if route in AGENTS:
        return "subscription"
    return next((e.cost for e in entries_for(route) if e.model == model), "unknown")


def _detectable(route: str) -> bool:
    """Whether the route can list its models without a model call (design 9.1)."""
    return route in models_lists.FIXED_URLS or route == "codex" or route.startswith("custom:")


def models_for(route: str, detected: Mapping[str, Any] | None) -> tuple[list[dict[str, str]], dict[str, Any]]:
    """The model rows of a route and its ``list`` block (design 9.6).

    ``detected`` is the route's cache record (``models_lists.usable``), or None. Its models replace the catalogue's when
    it has any; a matching id keeps the catalogue label, another id is its own label. A detected list never holds the
    catalogue's ``default`` (no model named), so that row stays, first. Otherwise the rows are the catalogue's: none for
    an other API, whose typed ids the caller shows. ``shown`` and ``total`` count the listed models, not that ``default``.
    """
    record = detected if _detectable(route) else None
    listed = record["models"] if record is not None else []
    labels = {e.model: e.label for e in entries_for(route)}

    def row(model: str, source: str, group: str) -> dict[str, str]:
        entry = CatalogueEntry(model, labels.get(model, model), cost_of(route, model))
        return {**entry_view(route, entry), "source": source, "group": group}

    if listed:
        source = "bundled" if record["source"] == "bundled" else "detected"
        rows = [row(m["id"], source, m["group"]) for m in listed]
        if "default" in labels and all(m["id"] != "default" for m in listed):
            rows.insert(0, row("default", "built-in", "chat"))
        shown, total = len(listed), record.get("total", len(listed))
    else:
        source = "built-in"
        rows = [row(model, source, "chat") for model in labels]
        shown = total = len(rows)
    block = {"source": source, "at": None if record is None else record["at"],
             "stale": _detectable(route) and models_lists.stale(record, time.time()),
             "error": None if record is None else record["error"], "shown": shown, "total": total}
    return rows, block
