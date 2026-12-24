from __future__ import annotations

import hashlib
import logging
import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from athena.agents.base import LLMClient
from athena.contracts import AthenaError
from athena.fallback import FallbackChain, HealthRegistry
from athena.llm.acks import ACKS_PATH, ack_ok
from athena.llm.agent_client import AGENTS, AgentClient, AgentRefused, Runner, RunResult, find_agent, run_process
from athena.llm import custom
from athena.llm.budget import Meter, MeteredLLM
from athena.llm.cache import CachedLLM, ReplyCache
from athena.llm.client import OpenAICompatibleClient
from athena.llm.envfile import DEFAULT_ENV_FILE
from athena.llm.errors import ProviderError
from athena.llm.families import UNKNOWN, family_of
from athena.llm.picks import ROUTE_LABELS
from athena.llm.store import (
    CHECKS_PATH,
    KEYS_PATH,
    SETTINGS_PATH,
    ModelSettings,
    Pick,
    check_passed,
    custom_key,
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


class PickUnusable(AthenaError):
    """The owner picked a model for a role, turned fallback off, and the pick cannot be used. The text is fixed and holds no key."""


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
            refused = False
            try:
                try:
                    reply = client.complete(system, user)
                except AgentRefused:
                    refused = True
                    raise
                finally:  # on success and on failure alike: what this model was asked is part of what the call did
                    if self.last_attempts is not None:
                        reported = [dict(a) for a in getattr(client, "last_attempts", ()) or ()]
                        # a client that was called and reports no request cannot be taken to have sent none: an empty history is only true of a model that was skipped without being called, or of an agent refused at its gate
                        if not refused:
                            self.last_attempts.extend(reported or [{"n": 0, "model": client.name, "outcome": "unreported", "status": None, "retry": False, "detail": "the client was called and reported no request"}])
            except AgentRefused:
                raise  # nothing was sent, and it may be allowed again at any moment: it is not marked unusable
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
    """Role -> tier -> fallback chain, from static config (TRD section 5). A decision-model router can replace it.

    A role the owner picked a model for has a chain of its own (``role_chains``) with the pick first. It is metered under the role's tier, so the monthly ceiling still applies, and cached under its own list of
    models (``role_scopes``), so a reply another model made is not served for it. A pick with fallback off that could not be built is in ``unusable``, by role, with why."""

    def __init__(self, tiers: Mapping[str, FallbackLLM], role_tiers: Mapping[str, str] = ROLE_TIERS, meter: Meter | None = None, cache: ReplyCache | None = None, judge_other_family: bool = False,
                 cache_scopes: Mapping[str, str] | None = None, background: Mapping[str, FallbackLLM] | None = None, background_scopes: Mapping[str, str] | None = None,
                 role_chains: Mapping[str, FallbackLLM] | None = None, role_scopes: Mapping[str, str] | None = None, unusable: Mapping[str, str] | None = None,
                 role_servers: Mapping[str, str] | None = None):
        self._tiers = dict(tiers)
        self._background = dict(background or {})  # by tier: what a role outside `LEAD_ROLES` gets, where that differs from `tiers`
        self._background_scopes = dict(background_scopes or {})
        self._cache_scopes = dict(cache_scopes or {})  # by tier, only where the model settings changed its models: part of the cache key
        self._judge_other_family = judge_other_family
        self._cache = cache  # when given, an identical prompt to the same tier within a week is answered from disk, before the meter, so a hit costs and counts nothing
        self._role_tiers = dict(role_tiers)
        self._meter = meter  # when given, every client it hands out counts its calls and stops at the owner's ceiling (`athena.llm.budget`)
        self._role_chains = dict(role_chains or {})
        self._role_scopes = dict(role_scopes or {})
        self._unusable = dict(unusable or {})
        self._role_servers = dict(role_servers or {})  # by role: "\x03" and a digest of the base URL, only for a pick on another API

    def _tier(self, role: str) -> str:
        tier = self._role_tiers.get(role, DEFAULT_TIER)
        if tier not in self._tiers:
            raise AthenaError(f"no models configured for tier {tier!r}")
        return tier

    def _wrapped(self, chain: FallbackLLM, tier: str, avoid: str = "", scope: str = "", role: str = "", picked: bool = False) -> FallbackLLM:
        client: Any = MeteredLLM(chain, tier, self._meter, role) if self._meter is not None else chain
        if self._cache is None:
            return client  # type: ignore[no-any-return]
        return CachedLLM(client, tier, self._cache, avoid, scope, role, only_asked=picked)  # type: ignore[return-value]

    def _picked(self, role: str) -> FallbackLLM | None:
        """The role's chain with the owner's pick first, or None when the role has no usable pick. Raises ``PickUnusable`` for a pick that cannot be used and has no fallback."""
        if role in self._unusable:
            raise PickUnusable(f"Your {role} pick is not usable: {self._unusable[role]}. Pick another model or turn fallback on.")
        chain = self._role_chains.get(role)
        if chain is None:
            return None
        return self._wrapped(chain, self._role_tiers.get(role, DEFAULT_TIER), scope=self._pick_scope(role, self._role_scopes.get(role, "")), role=role, picked=True)

    def _pick_scope(self, role: str, names_scope: str) -> str:
        """The cache scope of a pick: the models asked, then (for a pick on another API) the digest of that connection's base URL, so another server saved under the same id never shares a key."""
        return names_scope + self._role_servers.get(role, "")

    def client_for(self, role: str) -> FallbackLLM:
        picked = self._picked(role)
        if picked is not None:
            return picked
        tier = self._tier(role)
        if role not in LEAD_ROLES and tier in self._background:
            return self._wrapped(self._background[tier], tier, scope=self._background_scopes.get(tier, ""), role=role)
        return self._wrapped(self._tiers[tier], tier, scope=self._cache_scopes.get(tier, ""), role=role)

    def judge_client(self, analyst_source: str) -> tuple[LLMClient, str]:
        """The judge for analysts answered by ``analyst_source``, with ``"off"`` (the owner did not ask for another
        family), ``"other"`` (models of another family lead) or ``"same"`` (none is configured, or the analysts'
        family is not known: the normal order). ``"other"`` says what is asked first, not who answers: a fallback may
        still reach the analysts' family.

        With a judge pick the pick leads either way; with the rule on, what follows it is put in the order of another
        family first, and the choice is read from the pick's own family."""
        if not self._judge_other_family:
            return self.client_for("judge"), "off"
        picked = self._role_chains.get("judge")
        if picked is not None:
            return self._picked_judge(picked, analyst_source)
        self._picked("judge")  # raises for a judge pick that cannot be used and has no fallback
        tier, family = self._tier("judge"), family_of(analyst_source)
        chain = self._tiers[tier]
        if family == UNKNOWN or all(family_of(name) in (family, UNKNOWN) for name in chain.names):
            return self.client_for("judge"), "same"
        return self._wrapped(chain.avoiding(family), tier, avoid=family, scope=self._cache_scopes.get(tier, ""), role="judge"), "other"

    def _picked_judge(self, chain: FallbackLLM, analyst_source: str) -> tuple[LLMClient, str]:
        family, leading = family_of(analyst_source), family_of(chain.names[0])
        if family == UNKNOWN or leading in (family, UNKNOWN):
            return self.client_for("judge"), "same"
        behind = sorted(chain.clients[1:], key=lambda client: family_of(client.name) == family)  # a stable sort: the analysts' family last
        ordered = FallbackLLM([chain.clients[0], *behind], chain.health)
        ordered._timeouts = chain._timeouts
        return self._wrapped(ordered, self._role_tiers.get("judge", DEFAULT_TIER), avoid=family, scope=self._pick_scope("judge", "\n".join(ordered.names)), role="judge", picked=True), "other"


def _chosen_agent(settings: ModelSettings, checks_path: Path | None, runner: Runner) -> tuple[str, str] | None:
    """The name and executable of the agent the owner chose and switched on, if it is supported, found and has a passed
    check on record for that executable at its present version. A contained agent never leads every role, so one named
    here (a hand-edited file) is ignored: it is used only where it is picked (``_contained_agent``)."""
    name = settings.agent
    if name is None or name not in AGENTS or settings.enabled.get(name) is not True:
        return None
    if AGENTS[name].contained:
        _log.warning("the chosen coding agent %s can only be picked for a role; it does not lead every role and is not used as the chosen agent", name)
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


def _contained_agent(route: str, settings: ModelSettings, checks_path: Path | None, acks_path: Path | None, runner: Runner) -> tuple[str | None, str]:
    """The executable of the contained agent ``route``, or ``(None, why)`` when it may not be sent anything. The reason is
    fixed text.

    All of these are needed: it is switched on, its warning is acknowledged at the version in code, it is found, and a
    passed check is on record for this program, its version now and the profile in code. A file that cannot be read, or
    ``None`` for its path, counts as not acknowledged or not checked. The check is judged last: it alone starts a process
    (``--version``, which sends no prompt)."""
    label = ROUTE_LABELS.get(route, route)
    if settings.enabled.get(route) is not True:
        return None, f"{label} is switched off"
    if acks_path is None or not ack_ok(route, acks_path):
        return None, f"{label}'s warning has not been accepted in Connections"
    path = find_agent(route)
    if path is None:
        return None, f"{label} was not found on this computer"
    if checks_path is None or not check_passed(route, path, checks_path, runner):
        return None, f"{label} has not passed its check for this program, version and settings (`athena models check`)"
    return path, ""


def _remember_versions(runner: Runner) -> Runner:
    """``runner``, with the answer to ``--version`` kept while none of the files that were started for it has changed."""
    known: dict[tuple[tuple[object, ...], ...], RunResult] = {}

    def stamp(part: str) -> tuple[object, ...]:
        try:
            found = os.stat(part)
        except OSError:
            return (part,)
        # not the time written alone: an installer may set it from the package it unpacks
        return (part, found.st_mtime_ns, found.st_ctime_ns, found.st_size, found.st_ino)

    def run(argv: list[str], stdin: bytes, cwd: str, env: dict[str, str], timeout: float) -> RunResult:
        if argv[-1:] != ["--version"]:
            return runner(argv, stdin, cwd, env, timeout)
        key = tuple(stamp(part) for part in argv[:-1])
        result = known.get(key)
        if result is None:
            result = runner(argv, stdin, cwd, env, timeout)
            if result.returncode == 0 and not result.timed_out:
                known[key] = result
        return result

    return run


def _gate(route: str, executable: str, settings_path: Path | None, checks_path: Path | None, acks_path: Path | None, runner: Runner) -> Callable[[], str]:
    """What a contained agent's client asks just before each prompt: why it may not be sent now, or "". A router can live for days, so the settings, the acknowledgement and the check record are read
    again, and the program's version is asked again when its files have changed. Anything that cannot be judged refuses."""
    asked = _remember_versions(runner)

    def why() -> str:
        label = ROUTE_LABELS.get(route, route)
        try:
            settings = load_settings(settings_path) if settings_path is not None else None
            found, reason = _contained_agent(route, settings or ModelSettings({}, (), None, False), checks_path, acks_path, asked)
            if found is None:
                return reason
            return "" if os.path.realpath(found) == os.path.realpath(executable) else f"{label} is now another program than the one checked"
        except Exception:  # noqa: BLE001 - fail closed, and nothing of the error is repeated
            return f"{label} could not be checked just now"

    return why


def _pick_client(pick: Pick, settings: ModelSettings, keys: Mapping[str, str], agent: tuple[str, str] | None, private: bool, allow_free_private: bool,
                 runner: Runner, keys_path: Path | None, resolver: custom.Resolver, client_options: Mapping[str, object],
                 checks_path: Path | None, acks_path: Path | None, settings_path: Path | None) -> tuple[ChatClient | None, str]:
    """The client for the model the owner picked, or ``(None, why)`` when it cannot be used. The reason is fixed text that holds no key and no value the owner typed.

    A provider is asked with its own key only (``keys`` holds the keys of the providers that are switched on). An other API gets its own stored key and nothing else, never one from ``keys``, and every call it
    makes goes through ``custom.guarded_post``. With ``private`` (broker data in the prompt) a remote other API is not used,
    and nor is a contained agent, whose tools cannot be switched off; that refusal comes first, so nothing is started."""
    route = pick.route
    if route in PROVIDERS:
        spec = PROVIDERS[route]
        label = ROUTE_LABELS.get(route, route)
        if not keys.get(route):
            return None, f"{label} has no key, or is switched off"
        if private and not allow_free_private and (pick.model.endswith(FREE_SUFFIX) or route in FREE_PROVIDERS):
            return None, f"{label} would send broker data to a free endpoint, and this chat does not use those"
        options: dict[str, Any] = dict(client_options)
        if private and route == "openrouter":
            options["extra_body"] = PRIVATE_PREFERENCES
        return OpenAICompatibleClient(route, pick.model, spec.base_url, keys[route], token_param=spec.token_param, send_temperature=spec.send_temperature, **options), ""
    if route in AGENTS:
        gate = None
        if AGENTS[route].contained:
            if private:
                return None, f"{ROUTE_LABELS.get(route, route)} can use tools Athena cannot switch off, so broker data is not sent to it"
            executable, why = _contained_agent(route, settings, checks_path, acks_path, runner)
            if executable is None:
                return None, why
            gate = _gate(route, executable, settings_path, checks_path, acks_path, runner)
        elif agent is None or agent[0] != route:
            return None, f"{ROUTE_LABELS.get(route, route)} is not chosen, switched on, installed and checked (`athena models check`)"
        else:
            executable = agent[1]
        agent_options: dict[str, Any] = {"timeout": client_options["timeout"]} if "timeout" in client_options else {}
        try:
            return AgentClient(route, model=pick.model, path=executable, runner=runner, gate=gate, **agent_options), ""
        except ValueError:
            return None, f"{ROUTE_LABELS.get(route, route)} cannot take that model id"
    if route.startswith("custom:"):
        conn = next((c for c in settings.custom if c.id == route[len("custom:"):]), None)
        if conn is None:
            return None, "that other API was deleted"
        if private and not custom.is_local(conn.base_url):
            return None, f"{conn.label} is not on this computer, and broker data is not sent to it"
        key = custom_key(conn.id, keys_path) if keys_path is not None else ""
        options = {k: v for k, v in client_options.items() if k not in ("post", "extra_body")}  # the underlying post is the guarded one; a provider's extra fields are not for another API
        underlying = client_options.get("post")
        guarded = custom.guarded_post(conn.base_url, resolver, post=underlying if callable(underlying) else None, label=conn.label)
        return OpenAICompatibleClient(route, pick.model, conn.base_url, key, post=guarded, **options), ""
    return None, "that route is not one this program knows"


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
    resolver: custom.Resolver = custom.default_resolver,
    acks_path: Path | str | None = ACKS_PATH,
    **client_options: object,
) -> StaticRouter:
    """Build every tier from the providers that have a key and the owner's model settings.

    A key in the environment settings wins over a stored one. A provider the settings switch off is left out and their
    ``order`` moves providers ahead within each tier. A chosen, switched-on coding agent with a passed check leads the
    roles in ``LEAD_ROLES``; the other roles keep the providers that have a key and get the agent only when none has one.
    A contained agent (``AgentSpec.contained``) is never that agent: it is used only where it is picked, and only when it is
    switched on, acknowledged (``acks_path``; ``None`` means none is), found and checked, and never with ``private``. All of
    that is judged again just before each prompt (``_gate``).
    Without ``tiers`` they are ``TIERS``, or ``OTHER_FAMILY_TIERS`` when the settings ask for a judge of another family.
    A tier whose models the settings change keeps its cached replies apart, under its list of models.
    ``None`` for ``settings_path`` or ``keys_path`` reads no such file, and ``None`` for ``checks_path`` means no agent
    counts as checked. ``client_options`` go to the providers; of them the agent gets ``timeout`` only.
    With ``private`` the prompts may hold broker data: OpenRouter is sent ``PRIVATE_PREFERENCES``, its free models and NVIDIA's free
    catalogue are left out unless ``allow_free_private``, and the list of unusable models is kept in a file of its own, since a model
    refused for the data policy is still usable for an ordinary call.
    A model the owner picked for ``specialist``, ``judge`` or ``chat`` (``settings.picks``) leads that role: the pick, then the role's usual
    chain, or the pick alone when its fallback is off. A pick that cannot be used is left out with fallback on; with fallback off the role
    raises ``PickUnusable`` when it is asked for. ``resolver`` looks up the host of an other API when a call is made (tests inject one).

    Raises:
        AthenaError: There is neither a switched-on provider with a key, a usable agent nor a usable pick.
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
    role_chains: dict[str, FallbackLLM] = {}
    role_scopes: dict[str, str] = {}
    role_servers: dict[str, str] = {}
    unusable: dict[str, str] = {}
    for role, pick in settings.picks.items():
        if role not in LEAD_ROLES:
            continue
        client, why = _pick_client(pick, settings, keys, agent, private, allow_free_private, runner, None if keys_path is None else Path(keys_path), resolver, client_options,
                                   None if checks_path is None else Path(checks_path), None if acks_path is None else Path(acks_path),
                                   None if settings_path is None else Path(settings_path))
        if client is None:
            _log.warning("the %s pick is not used: %s", role, why)
            if not pick.fallback:
                unusable[role] = why
            continue
        tier = ROLE_TIERS[role]
        usual = built[tier].clients if pick.fallback and tier in built else []
        chain = FallbackLLM([client, *(other for other in usual if other.name != client.name)], health)
        if tier in built:
            chain._timeouts = built[tier]._timeouts
        role_chains[role] = chain
        role_scopes[role] = "\n".join(chain.names)  # a pick never shares a cache key with the models of the tier it is asked under
        if pick.route.startswith("custom:"):  # nor with another server saved under the same id: the base URL (no credential in it) is part of the scope
            conn = next((c for c in settings.custom if c.id == pick.route[len("custom:"):]), None)
            if conn is not None:
                role_servers[role] = "\x03" + hashlib.sha256(conn.base_url.encode()).hexdigest()[:16]
    if agent is None and not any(keys.values()) and not role_chains:
        raise AthenaError(
            "no LLM provider key is set for a provider that is switched on (NVIDIA_API_KEY, OPENROUTER_API_KEY or "
            "OPENAI_API_KEY, in the environment settings or the dashboard) and no coding agent is chosen, switched on, "
            "installed and checked (`athena models check`)"
        )
    return StaticRouter(built, meter=meter, cache=cache, judge_other_family=settings.judge_other_family, cache_scopes=scopes,
                        background=background, background_scopes=background_scopes, role_chains=role_chains, role_scopes=role_scopes, unusable=unusable, role_servers=role_servers)
