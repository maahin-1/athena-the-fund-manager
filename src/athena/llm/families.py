"""Which company's model family answered, from the source string a client reports.

The family follows the model id, not the provider that serves it: ``nvidia:openai/gpt-oss-20b`` is ``openai``."""
from __future__ import annotations

import re

UNKNOWN = "unknown"

_AGENTS = {"claude-code": "anthropic", "codex": "openai", "gemini-cli": "google"}
_PROVIDERS = ("nvidia", "openrouter", "openai")  # the keys of `router.PROVIDERS`; not imported, because the router uses this module
_VENDORS = {"anthropic": "anthropic", "openai": "openai", "google": "google", "nvidia": "nvidia", "meta": "meta", "meta-llama": "meta"}
_MODEL_NAMES = (  # for a bare model id, or one under a vendor not listed above
    ("claude", "anthropic"),
    ("gpt-", "openai"),
    ("codex", "openai"),
    ("gemini", "google"),
    ("gemma", "google"),
    ("nemotron", "nvidia"),
    ("llama", "meta"),
)
_CACHED = re.compile(r"cache \((.*)\)")


def family_of(source: str) -> str:
    """``anthropic``, ``openai``, ``google``, ``nvidia``, ``meta`` or ``unknown``.

    Args:
        source: ``provider:model``, a bare model id, an agent name (``claude-code``, ``codex``, ``gemini-cli``,
            alone or before ``:model``), or any of these inside ``cache (...)``.
    """
    text = source.strip().lower()
    cached = _CACHED.fullmatch(text)
    if cached:
        text = cached.group(1).strip()
    head, colon, tail = text.partition(":")
    if head in _AGENTS:
        return _AGENTS[head]
    if colon and head in _PROVIDERS:
        text = tail
    vendor, slash, model = text.partition("/")
    if slash and vendor in _VENDORS:
        return _VENDORS[vendor]
    model = model if slash else text
    return next((family for prefix, family in _MODEL_NAMES if model.startswith(prefix)), UNKNOWN)
