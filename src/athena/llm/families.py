"""Which company's model family answered, from the source string a client reports.

The family follows the model id, not the provider that serves it: ``nvidia:openai/gpt-oss-20b`` is ``openai``."""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Literal

UNKNOWN = "unknown"

_AGENTS = {"claude-code": "anthropic", "codex": "openai", "gemini-cli": "google"}
_AGENT_LINES = {"claude-code": "Claude", "codex": "Codex", "gemini-cli": "Gemini"}
_PROVIDERS = ("nvidia", "openrouter", "openai")  # the keys of `router.PROVIDERS`; not imported, because the router uses this module
_VENDORS = {
    "anthropic": "anthropic", "openai": "openai", "google": "google", "nvidia": "nvidia", "meta": "meta", "meta-llama": "meta",
    "mistralai": "mistral", "qwen": "qwen", "deepseek": "deepseek", "x-ai": "xai", "moonshotai": "moonshot",
    "z-ai": "zhipu", "thudm": "zhipu", "microsoft": "microsoft",
}
_MODEL_NAMES = (  # for a bare model id, or one under a vendor not listed above
    ("claude", "anthropic"),
    ("gpt-", "openai"),
    ("codex", "openai"),
    ("gemini", "google"),
    ("gemma", "google"),
    ("nemotron", "nvidia"),
    ("llama", "meta"),
    ("mistral", "mistral"), ("mixtral", "mistral"), ("ministral", "mistral"),
    ("codestral", "mistral"), ("magistral", "mistral"), ("devstral", "mistral"),
    ("qwen", "qwen"), ("qwq", "qwen"),
    ("deepseek", "deepseek"),
    ("grok", "xai"),
    ("kimi", "moonshot"),
    ("glm", "zhipu"),
    ("phi-", "microsoft"),
)
_LINES = (  # (model-name prefix, line); `gpt-oss` is checked before `gpt-`
    ("claude", "Claude"), ("gpt-oss", "GPT-OSS"), ("gpt-", "GPT"), ("codex", "Codex"), ("gemini", "Gemini"), ("gemma", "Gemma"),
    ("llama", "Llama"), ("nemotron", "Nemotron"),
    ("mistral", "Mistral"), ("mixtral", "Mistral"), ("ministral", "Mistral"), ("codestral", "Mistral"),
    ("magistral", "Mistral"), ("devstral", "Mistral"),
    ("qwen", "Qwen"), ("qwq", "Qwen"), ("deepseek", "DeepSeek"), ("grok", "Grok"), ("kimi", "Kimi"), ("glm", "GLM"), ("phi-", "Phi"),
)
_FAMILY_LINES = {  # a family with one line, for a model id whose name is not recognised
    "anthropic": "Claude", "meta": "Llama", "mistral": "Mistral", "qwen": "Qwen", "deepseek": "DeepSeek",
    "xai": "Grok", "moonshot": "Kimi", "zhipu": "GLM", "microsoft": "Phi",
}
FAMILY_NAMES = {
    "anthropic": "Anthropic", "openai": "OpenAI", "google": "Google", "nvidia": "NVIDIA", "meta": "Meta",
    "mistral": "Mistral AI", "qwen": "Alibaba", "deepseek": "DeepSeek", "xai": "xAI", "moonshot": "Moonshot AI",
    "zhipu": "Zhipu AI", "microsoft": "Microsoft", UNKNOWN: "Unknown",
}
_CACHED = re.compile(r"cache \((.*)\)")


@dataclass(frozen=True)
class ModelBadge:
    """What the page shows for a model: the line, its company and how it was reached."""

    source: str
    provider: str
    model: str
    family: str
    family_name: str
    line: str
    route: Literal["api", "agent", "unknown"]


def _parse(source: str) -> tuple[str, str, str]:
    """The ``(provider, model, vendor)`` of a source, lower-cased, with ``cache (...)`` unwrapped."""
    text = source.strip().lower()
    cached = _CACHED.fullmatch(text)
    if cached:
        text = cached.group(1).strip()
    head, colon, tail = text.partition(":")
    if head in _AGENTS:
        return head, tail if colon else "", ""
    provider = ""
    if colon and head == "custom" and ":" in tail:
        custom_id, _, text = tail.partition(":")
        provider = f"custom:{custom_id}"
    elif colon and head in _PROVIDERS:
        provider, text = head, tail
    vendor, slash, model = text.partition("/")
    if slash and vendor in _VENDORS:
        return provider, text, vendor
    return provider, text, ""


def _name_of(model: str) -> str:
    return model.partition("/")[2] if "/" in model else model


def family_of(source: str) -> str:
    """``anthropic``, ``openai``, ``google``, ``nvidia``, ``meta``, ``mistral``, ``qwen``, ``deepseek``, ``xai``,
    ``moonshot``, ``zhipu``, ``microsoft`` or ``unknown``.

    Args:
        source: ``provider:model``, a bare model id, an agent name (``claude-code``, ``codex``, ``gemini-cli``,
            alone or before ``:model``), or any of these inside ``cache (...)``.
    """
    provider, model, vendor = _parse(source)
    if provider in _AGENTS:
        return _AGENTS[provider]
    if vendor:
        return _VENDORS[vendor]
    return next((family for prefix, family in _MODEL_NAMES if _name_of(model).startswith(prefix)), UNKNOWN)


def line_of(source: str) -> str:
    """The model line: ``Claude``, ``GPT-OSS``, ``GPT``, ``Codex``, ``Gemini``, ``Gemma``, ``Llama``, ``Nemotron``, ``Mistral``,
    ``Qwen``, ``DeepSeek``, ``Grok``, ``Kimi``, ``GLM``, ``Phi`` or ``Unknown``."""
    provider, model, _ = _parse(source)
    if provider in _AGENT_LINES:
        return _AGENT_LINES[provider]
    name = _name_of(model)
    named = next((line for prefix, line in _LINES if name.startswith(prefix)), None)
    return named or _FAMILY_LINES.get(family_of(source), "Unknown")


def describe(source: str) -> ModelBadge:
    """The badge for a source string: provider, model, family, company, line and route (``agent`` for a coding agent)."""
    provider, model, _ = _parse(source)
    family = family_of(source)
    route: Literal["api", "agent", "unknown"] = "agent" if provider in _AGENTS else ("api" if provider else "unknown")
    return ModelBadge(source=source, provider=provider, model=model, family=family, family_name=FAMILY_NAMES[family],
                      line=line_of(source), route=route)


def badge_dict(badge: ModelBadge) -> dict[str, str]:
    """The badge as a plain dict of strings."""
    return {key: str(value) for key, value in asdict(badge).items()}
