from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from athena.agents.base import LLMClient
from athena.contracts import AthenaError
from athena.fallback import FallbackChain, HealthRegistry
from athena.llm.budget import Meter, MeteredLLM
from athena.llm.cache import CachedLLM, ReplyCache
from athena.llm.client import OpenAICompatibleClient
from athena.llm.envfile import DEFAULT_ENV_FILE, read_setting
from athena.llm.errors import ProviderError


@dataclass(frozen=True)
class ProviderSpec:
    name: str
    base_url: str
    key_name: str
    token_param: str = "max_tokens"
    send_temperature: bool = True


PROVIDERS: dict[str, ProviderSpec] = {
    "nvidia": ProviderSpec("nvidia", "https://integrate.api.nvidia.com/v1", "NVIDIA_API_KEY"),
    "openrouter": ProviderSpec(
        "openrouter", "https://openrouter.ai/api/v1", "OPENROUTER_API_KEY"
    ),
    "openai": ProviderSpec(
        "openai", "https://api.openai.com/v1", "OPENAI_API_KEY",
        token_param="max_completion_tokens", send_temperature=False,
    ),
}

# Tier -> models in fallback order. OpenRouter is the primary provider (owner, 18 Dec 2026), so it comes first in every tier;
# NVIDIA NIM and OpenAI are the fallbacks behind it. Checked on 5 Oct 2026; NVIDIA lists more models than an account
# can call, so the chain falls through on 404 and timeouts.
HEALTH_PATH = Path(".athena") / "llm_health.json"  # models found unusable, shared by every process, each entry expiring after six hours

TIERS: dict[str, tuple[tuple[str, str], ...]] = {
    "cheap": (
        ("openrouter", "google/gemma-4-26b-a4b-it:free"),
        ("nvidia", "openai/gpt-oss-20b"),
        ("openai", "gpt-5.4-nano"),
    ),
    "mid": (
        ("openrouter", "nvidia/nemotron-3-super-120b-a12b:free"),
        # added Oct 27, 2026: the super model answered 404 on NVIDIA and OpenRouter and the OpenAI account has no credits, so the tier had no model left; a 404 marks a model degraded and it is skipped
        ("openrouter", "nvidia/nemotron-3-ultra-550b-a55b:free"),
        ("nvidia", "nvidia/nemotron-3-super-120b-a12b"),
        ("nvidia", "nvidia/nemotron-3-ultra-550b-a55b"),
        ("openai", "gpt-5.4-mini"),
    ),
    "strong": (
        ("openrouter", "nvidia/nemotron-3-ultra-550b-a55b:free"),
        ("nvidia", "nvidia/nemotron-3-ultra-550b-a55b"),
        ("openai", "gpt-5.4-mini"),
    ),
}
# The judge reads one evidence sheet and a debate and writes a decision. It now starts on OpenRouter (18 Dec 2026), with NVIDIA NIM next and the paid OpenAI model (23 Oct 2026: gpt-5.4 is below the pro models)
# last, so it is only paid for if the others refuse. Its calls are counted and capped by `athena.llm.budget`.
TIERS["judge"] = (("openrouter", "nvidia/nemotron-3-ultra-550b-a55b:free"), ("nvidia", "nvidia/nemotron-3-ultra-550b-a55b"), ("openai", "gpt-5.4"))
ROLE_TIERS = {"resolver": "cheap", "specialist": "mid", "judge": "judge", "reader": "cheap", "reader_retry": "mid"}  # reader: a question about a few passages of a long document; its retry after a failed quote check
DEFAULT_TIER = "mid"
TIMEOUTS_BEFORE_SKIP = 2  # calls in a row that time out before a model is skipped
SLOW_SKIP_SECONDS = 15 * 60


class FallbackLLM:
    """Tries each client in order. A model the account cannot use (401/403/404) is marked degraded and skipped
    for the rest of the session; rate limits, timeouts and empty replies just move on to the next one."""

    def __init__(self, clients: Sequence[OpenAICompatibleClient], health: HealthRegistry | None = None):
        self.clients = list(clients)
        self.health = health or HealthRegistry()
        self.last_source = ""
        self.last_failures: tuple[tuple[str, str], ...] = ()
        self.last_attempts: list[dict[str, Any]] | None = None  # every provider request the last `complete` made, over all the models it tried ([] when none was made: every model was skipped)
        self._timeouts: dict[str, int] = {}
        self._chain = FallbackChain([(client.name, self._guarded(client)) for client in self.clients])

    @property
    def names(self) -> list[str]:
        return [client.name for client in self.clients]

    def _guarded(self, client: OpenAICompatibleClient) -> Callable[[str, str], str]:
        def call(system: str, user: str) -> str:
            try:
                try:
                    reply = client.complete(system, user)
                finally:  # on success and on failure alike: what this model was asked is part of what the call did
                    if self.last_attempts is not None:
                        reported = [dict(a) for a in getattr(client, "last_attempts", ()) or ()]
                        # a client that was called and reports no request cannot be taken to have sent none: an empty history is only true of a model that was skipped without being called
                        self.last_attempts.extend(reported or [{"n": 0, "model": client.name, "outcome": "unreported", "status": None, "retry": False, "detail": "the client was called and reported no request"}])
            except ProviderError as exc:
                if not exc.retryable:
                    self.health.mark_degraded(client.name, str(exc))
                elif exc.timed_out:
                    # a model that hangs costs the full timeout on every try (about three minutes with retries); after two calls in a row, leave it alone for a while
                    self._timeouts[client.name] = self._timeouts.get(client.name, 0) + 1
                    if self._timeouts[client.name] >= TIMEOUTS_BEFORE_SKIP:
                        self.health.mark_degraded(client.name, f"timed out on {self._timeouts[client.name]} calls in a row", ttl_seconds=SLOW_SKIP_SECONDS)
                        self._timeouts[client.name] = 0
                raise
            self._timeouts[client.name] = 0
            return reply

        return call

    @property
    def last_usage(self) -> dict[str, int]:
        """Tokens used by the reply that answered last (empty when the provider did not say)."""
        answered = next((c for c in self.clients if c.name == self.last_source), None)
        return dict(getattr(answered, "last_usage", {}) or {})

    def complete(self, system: str, user: str) -> str:
        self.last_attempts = []
        result = self._chain.run(system, user, health=self.health)
        self.last_source, self.last_failures = result.source, result.failures
        return result.value


class Router(Protocol):
    def client_for(self, role: str) -> LLMClient: ...


class StaticRouter:
    """Role -> tier -> fallback chain, from static config (TRD section 5). A decision-model router can replace it."""

    def __init__(self, tiers: Mapping[str, FallbackLLM], role_tiers: Mapping[str, str] = ROLE_TIERS, meter: Meter | None = None, cache: ReplyCache | None = None):
        self._tiers = dict(tiers)
        self._cache = cache  # when given, an identical prompt to the same tier within a week is answered from disk, before the meter, so a hit costs and counts nothing
        self._role_tiers = dict(role_tiers)
        self._meter = meter  # when given, every client it hands out counts its calls and stops at the owner's ceiling (`athena.llm.budget`)

    def client_for(self, role: str) -> FallbackLLM:
        tier = self._role_tiers.get(role, DEFAULT_TIER)
        if tier not in self._tiers:
            raise AthenaError(f"no models configured for tier {tier!r}")
        client: Any = MeteredLLM(self._tiers[tier], tier, self._meter) if self._meter is not None else self._tiers[tier]
        return CachedLLM(client, tier, self._cache) if self._cache is not None else client  # type: ignore[no-any-return]


def build_router(
    env_file: Path | str = DEFAULT_ENV_FILE,
    environ: Mapping[str, str] | None = None,
    tiers: Mapping[str, Sequence[tuple[str, str]]] = TIERS,
    meter: Meter | None = None,
    cache: ReplyCache | None = None,
    health_path: Path | str | None = HEALTH_PATH,
    **client_options: object,
) -> StaticRouter:
    """Build every tier from the providers whose keys are set. Raises if no key is set at all."""
    keys = {name: read_setting(spec.key_name, env_file, environ) for name, spec in PROVIDERS.items()}
    if not any(keys.values()):
        raise AthenaError("no LLM provider key is set (NVIDIA_API_KEY, OPENROUTER_API_KEY or OPENAI_API_KEY)")
    built: dict[str, FallbackLLM] = {}
    health = HealthRegistry(health_path)  # one list for all tiers: a model is the same model whichever tier asks
    for tier, entries in tiers.items():
        clients = []
        for provider, model in entries:
            spec = PROVIDERS[provider]
            if not keys[provider]:
                continue
            clients.append(
                OpenAICompatibleClient(
                    provider, model, spec.base_url, keys[provider],
                    token_param=spec.token_param, send_temperature=spec.send_temperature,
                    **client_options,  # type: ignore[arg-type]
                )
            )
        if clients:
            built[tier] = FallbackLLM(clients, health)
    return StaticRouter(built, meter=meter, cache=cache)
