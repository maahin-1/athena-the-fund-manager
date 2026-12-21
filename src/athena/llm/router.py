from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from athena.agents.base import LLMClient
from athena.contracts import AthenaError
from athena.fallback import FallbackChain, HealthRegistry
from athena.llm.agent_client import AGENTS, AgentClient, Runner, find_agent, run_process
from athena.llm.budget import Meter, MeteredLLM
from athena.llm.cache import CachedLLM, ReplyCache
from athena.llm.client import OpenAICompatibleClient
from athena.llm.envfile import DEFAULT_ENV_FILE
from athena.llm.errors import ProviderError
from athena.llm.families import UNKNOWN, family_of
from athena.llm.store import (
    CHECKS_PATH,
    KEYS_PATH,
    SETTINGS_PATH,
    ModelSettings,
    check_passed,
    environment_key,
    load_settings,
    read_stored_keys,
)

_log = logging.getLogger(__name__)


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
# The tiers when the owner asks for a judge of another family (`judge_other_family`), and only then. 20 December 2026: the free Gemma (already in the cheap tier; a Google model) is put
# before the paid model, so that a judge of another family than NVIDIA analysts costs nothing.
DEFAULT_PROVIDER_ORDER: tuple[str, ...] = tuple(dict.fromkeys(provider for tier in TIERS.values() for provider, _ in tier))  # the built-in order: where each provider first appears in the tiers


def provider_order(saved: Sequence[str] = ()) -> list[str]:
    """The providers in the order ``build_router`` tries them: the saved names first, then the rest in the built-in order. No saved order is the built-in order."""
    return [name for name in dict.fromkeys((*saved, *DEFAULT_PROVIDER_ORDER)) if name in PROVIDERS]


OTHER_FAMILY_TIERS = {**TIERS, "judge": (*TIERS["judge"][:2], ("openrouter", "google/gemma-4-26b-a4b-it:free"), *TIERS["judge"][2:])}
ROLE_TIERS = {"resolver": "cheap", "specialist": "mid", "judge": "judge", "reader": "cheap", "reader_retry": "mid", "chat": "mid"}  # reader: a question about a few passages of a long document; its retry after a failed quote check
DEFAULT_TIER = "mid"
LEAD_ROLES = frozenset(("specialist", "judge", "chat"))  # interactive use: the roles a chosen coding agent leads. By role, not tier: `reader_retry` is mid too
# What a private call (broker data in the prompt) asks of OpenRouter: only endpoints that neither store nor train on the
# prompt, and only zero-data-retention ones. Field names `provider.data_collection` ("allow" or "deny") and `provider.zdr`
# (boolean), from openrouter.ai/docs/guides/routing/provider-selection and /guides/features/zdr, read 21 December 2026.
PRIVATE_PREFERENCES: dict[str, Any] = {"provider": {"data_collection": "deny", "zdr": True}}
FREE_SUFFIX = ":free"  # OpenRouter's free endpoints; a private call leaves them out unless the owner allows them
# NVIDIA's API catalogue is a free tier too: its terms (as the compliance review read them) allow NVIDIA to use prompts and say the catalogue is for evaluation. A private call leaves it out like the free OpenRouter models.
FREE_PROVIDERS = frozenset(("nvidia",))
TIMEOUTS_BEFORE_SKIP = 2  # calls in a row that time out before a model is skipped
SLOW_SKIP_SECONDS = 15 * 60


class ChatClient(Protocol):
    """One model that `FallbackLLM` can ask: an `OpenAICompatibleClient` or an `AgentClient`."""

    @property
    def name(self) -> str: ...

    def complete(self, system: str, user: str) -> str: ...


class FallbackLLM:
    """Tries each client in order. A model the account cannot use (401/403/404) is marked degraded and skipped
    for the rest of the session; rate limits, timeouts and empty replies just move on to the next one."""

    def __init__(self, clients: Sequence[ChatClient], health: HealthRegistry | None = None):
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

    def avoiding(self, family: str) -> FallbackLLM:
        """The same models with those of ``family`` last, the order within each group kept. What is known about a
        model's health and its timeouts is shared with this chain."""
        other = FallbackLLM(sorted(self.clients, key=lambda client: family_of(client.name) == family), self.health)  # a stable sort
        other._timeouts = self._timeouts
        return other

    def _guarded(self, client: ChatClient) -> Callable[[str, str], str]:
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

    def __init__(self, tiers: Mapping[str, FallbackLLM], role_tiers: Mapping[str, str] = ROLE_TIERS, meter: Meter | None = None, cache: ReplyCache | None = None, judge_other_family: bool = False,
                 cache_scopes: Mapping[str, str] | None = None, background: Mapping[str, FallbackLLM] | None = None, background_scopes: Mapping[str, str] | None = None):
        self._tiers = dict(tiers)
        self._background = dict(background or {})  # by tier: what a role outside `LEAD_ROLES` gets, where that differs from `tiers`
        self._background_scopes = dict(background_scopes or {})
        self._cache_scopes = dict(cache_scopes or {})  # by tier, only where the model settings changed its models: part of the cache key
        self._judge_other_family = judge_other_family
        self._cache = cache  # when given, an identical prompt to the same tier within a week is answered from disk, before the meter, so a hit costs and counts nothing
        self._role_tiers = dict(role_tiers)
        self._meter = meter  # when given, every client it hands out counts its calls and stops at the owner's ceiling (`athena.llm.budget`)

    def _tier(self, role: str) -> str:
        tier = self._role_tiers.get(role, DEFAULT_TIER)
        if tier not in self._tiers:
            raise AthenaError(f"no models configured for tier {tier!r}")
        return tier

    def _wrapped(self, chain: FallbackLLM, tier: str, avoid: str = "", scopes: Mapping[str, str] | None = None) -> FallbackLLM:
        client: Any = MeteredLLM(chain, tier, self._meter) if self._meter is not None else chain
        if self._cache is None:
            return client  # type: ignore[no-any-return]
        return CachedLLM(client, tier, self._cache, avoid, (self._cache_scopes if scopes is None else scopes).get(tier, ""))  # type: ignore[return-value]

    def client_for(self, role: str) -> FallbackLLM:
        tier = self._tier(role)
        if role not in LEAD_ROLES and tier in self._background:
            return self._wrapped(self._background[tier], tier, scopes=self._background_scopes)
        return self._wrapped(self._tiers[tier], tier)

    def judge_client(self, analyst_source: str) -> tuple[LLMClient, str]:
        """The judge for analysts answered by ``analyst_source``, with ``"off"`` (the owner did not ask for another
        family), ``"other"`` (models of another family lead) or ``"same"`` (none is configured, or the analysts'
        family is not known: the normal order). ``"other"`` says what is asked first, not who answers: a fallback may
        still reach the analysts' family."""
        if not self._judge_other_family:
            return self.client_for("judge"), "off"
        tier, family = self._tier("judge"), family_of(analyst_source)
        chain = self._tiers[tier]
        if family == UNKNOWN or all(family_of(name) in (family, UNKNOWN) for name in chain.names):
            return self.client_for("judge"), "same"
        return self._wrapped(chain.avoiding(family), tier, avoid=family), "other"


def _chosen_agent(settings: ModelSettings, checks_path: Path | None, runner: Runner) -> tuple[str, str] | None:
    """The name and executable of the agent the owner chose and switched on, if it is supported, found and has a passed
    check on record for that executable at its present version."""
    name = settings.agent
    if name is None or name not in AGENTS or settings.enabled.get(name) is not True:
        return None
    path = find_agent(name) if AGENTS[name].supported else None
    if path is None:
        why = "found" if AGENTS[name].supported else "supported"
        _log.warning("the chosen coding agent %s is not %s; it is not used", name, why)
        return None
    if checks_path is None or not check_passed(name, path, checks_path, runner):
        _log.warning("the chosen coding agent %s has no passed check for this program and version; it is not used. Run `athena models check`", name)
        return None
    return name, path


def build_router(
    env_file: Path | str = DEFAULT_ENV_FILE,
    environ: Mapping[str, str] | None = None,
    tiers: Mapping[str, Sequence[tuple[str, str]]] | None = None,
    meter: Meter | None = None,
    cache: ReplyCache | None = None,
    health_path: Path | str | None = HEALTH_PATH,
    settings_path: Path | str | None = SETTINGS_PATH,
    keys_path: Path | str | None = KEYS_PATH,
    agent_runner: Runner | None = None,
    checks_path: Path | str | None = CHECKS_PATH,
    private: bool = False,
    allow_free_private: bool = False,
    **client_options: object,
) -> StaticRouter:
    """Build every tier from the providers that have a key and the owner's model settings.

    A key in the environment settings wins over a stored one. A provider the settings switch off is left out and their
    ``order`` moves providers ahead within each tier. A chosen, switched-on coding agent with a passed check leads the
    roles in ``LEAD_ROLES``; the other roles keep the providers that have a key and get the agent only when none has one.
    Without ``tiers`` they are ``TIERS``, or ``OTHER_FAMILY_TIERS`` when the settings ask for a judge of another family.
    A tier whose models the settings change keeps its cached replies apart, under its list of models.
    ``None`` for ``settings_path`` or ``keys_path`` reads no such file, and ``None`` for ``checks_path`` means no agent
    counts as checked. ``client_options`` go to the providers; of them the agent gets ``timeout`` only.
    With ``private`` the prompts may hold broker data: OpenRouter is sent ``PRIVATE_PREFERENCES``, its free models and NVIDIA's free
    catalogue are left out unless ``allow_free_private``, and the list of unusable models is kept in a file of its own, since a model
    refused for the data policy is still usable for an ordinary call.

    Raises:
        AthenaError: There is neither a switched-on provider with a key nor a usable agent.
    """
    settings = load_settings(Path(settings_path)) if settings_path is not None else None
    if settings is None:
        settings = ModelSettings({}, (), None, False)
    elif settings.problem:
        _log.warning("%s", settings.problem)
    stored = read_stored_keys(Path(keys_path)) if keys_path is not None else {}
    found = {name: environment_key(spec.key_name, env_file, environ) or stored.get(spec.key_name, "") for name, spec in PROVIDERS.items()}
    keys = {name: key for name, key in found.items() if settings.enabled.get(name, True)}
    plain = TIERS if tiers is None else tiers  # with the keys found, the models there would be without any settings
    if tiers is None:
        tiers = OTHER_FAMILY_TIERS if settings.judge_other_family else TIERS
    runner = agent_runner or run_process
    agent = _chosen_agent(settings, None if checks_path is None else Path(checks_path), runner)
    if agent is None and not any(keys.values()):
        raise AthenaError(
            "no LLM provider key is set for a provider that is switched on (NVIDIA_API_KEY, OPENROUTER_API_KEY or "
            "OPENAI_API_KEY, in the environment settings or the dashboard) and no coding agent is chosen, switched on, "
            "installed and checked (`athena models check`)"
        )
    rank = {provider: position for position, provider in reversed(list(enumerate(settings.order)))}
    agent_options: dict[str, Any] = {"timeout": client_options["timeout"]} if "timeout" in client_options else {}
    if private and health_path is not None:
        health_path = Path(health_path).with_name(f"private_{Path(health_path).name}")
    health = HealthRegistry(health_path)  # one list for all tiers: a model is the same model whichever tier asks

    def providers(entries: Sequence[tuple[str, str]]) -> list[ChatClient]:
        clients: list[ChatClient] = []
        for provider, model in sorted(entries, key=lambda entry: rank.get(entry[0], len(rank))):  # a stable sort
            spec = PROVIDERS[provider]
            if not keys.get(provider) or (private and not allow_free_private and (model.endswith(FREE_SUFFIX) or provider in FREE_PROVIDERS)):
                continue
            options: dict[str, Any] = dict(client_options)
            if private and provider == "openrouter":
                options["extra_body"] = PRIVATE_PREFERENCES
            clients.append(
                OpenAICompatibleClient(
                    provider, model, spec.base_url, keys[provider],
                    token_param=spec.token_param, send_temperature=spec.send_temperature,
                    **options,
                )
            )
        return clients

    def scope(chain: FallbackLLM, tier: str) -> str:
        usual = [f"{provider}:{model}" for provider, model in plain[tier] if found.get(provider)]
        return "" if chain.names == usual else "\n".join(chain.names)

    built: dict[str, FallbackLLM] = {}
    scopes: dict[str, str] = {}
    background: dict[str, FallbackLLM] = {}
    background_scopes: dict[str, str] = {}
    for tier, entries in tiers.items():
        leading: list[ChatClient] = []
        if agent is not None:
            name, path = agent
            leading.append(AgentClient(name, path=path, runner=runner, **agent_options))
        clients = [*leading, *providers(entries)]
        if not clients:
            continue
        built[tier] = FallbackLLM(clients, health)
        scopes[tier] = scope(built[tier], tier)
        others = providers(entries) if leading and any(keys.values()) else []  # with no key at all the agent is the only route
        if others:
            background[tier] = FallbackLLM(others, health)
            background[tier]._timeouts = built[tier]._timeouts
            background_scopes[tier] = scope(background[tier], tier)
    return StaticRouter(built, meter=meter, cache=cache, judge_other_family=settings.judge_other_family, cache_scopes=scopes,
                        background=background, background_scopes=background_scopes)
