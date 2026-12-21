"""The council's judge can be taken from another model family than the analysts (`judge_other_family`). Offline."""
from __future__ import annotations

from datetime import timedelta

import pytest
from test_council_debate_judge import Script
from test_council_run import JUDGE, case, people
from test_verdicts_runner import NOW, database

from athena.council.run import ALWAYS, Council
from athena.llm import envelope
from athena.llm.cache import CachedLLM, ReplyCache
from athena.llm.families import family_of
from athena.llm.router import OTHER_FAMILY_TIERS, TIERS, FallbackLLM, StaticRouter, build_router
from athena.llm.store import ModelSettings, save_settings
from athena.verdicts.calibration import Calibration
from athena.verdicts.cli import describe, live_runner
from athena.verdicts.runner import VerdictRunner

NVIDIA_A = "nvidia:nvidia/nemotron-a"
NVIDIA_B = "openrouter:nvidia/nemotron-b:free"
GOOGLE = "openrouter:google/gemma-x:free"
OPENAI = "openai:gpt-x"


class Model:
    def __init__(self, name, *replies, error=None):
        self.name, self.replies, self.error, self.calls = name, list(replies), error, 0

    def complete(self, system, user):
        self.calls += 1
        if self.error:
            raise self.error
        return self.replies[0] if self.replies else f"from {self.name}"


def chain(*names, **kw):
    return FallbackLLM([Model(n, **kw) for n in names])


def router(judge, on=True, cache=None):
    return StaticRouter({"judge": judge}, cache=cache, judge_other_family=on)


def test_avoiding_puts_other_families_first_keeping_order_and_sharing_health():
    llm = chain(NVIDIA_A, GOOGLE, NVIDIA_B, OPENAI)
    other = llm.avoiding("nvidia")
    assert other.names == [GOOGLE, OPENAI, NVIDIA_A, NVIDIA_B]
    assert other.health is llm.health and llm.names == [NVIDIA_A, GOOGLE, NVIDIA_B, OPENAI]


def test_off_leaves_the_order_and_the_client_unchanged():
    judge = chain(NVIDIA_A, GOOGLE)
    client, choice = router(judge, on=False).judge_client(NVIDIA_A)
    assert client is judge and choice == "off"


def test_on_puts_a_judge_of_another_family_first():
    client, choice = router(chain(NVIDIA_A, GOOGLE)).judge_client(NVIDIA_B)
    assert choice == "other" and client.complete("s", "u") == f"from {GOOGLE}"


def test_a_cached_analyst_source_still_yields_its_family():
    client, choice = router(chain(NVIDIA_A, GOOGLE)).judge_client(f"cache ({NVIDIA_B})")
    assert choice == "other" and client.names[0] == GOOGLE


def test_with_no_other_family_the_normal_order_is_used_and_recorded_as_same():
    judge = chain(NVIDIA_A, NVIDIA_B)
    client, choice = router(judge).judge_client(NVIDIA_A)
    assert client is judge and choice == "same"


def test_an_unknown_analyst_family_is_not_called_another_family():
    judge = chain(NVIDIA_A, GOOGLE)
    client, choice = router(judge).judge_client("")
    assert client is judge and choice == "same"


def test_a_reordered_judge_is_not_served_a_cached_reply_from_the_avoided_family(tmp_path):
    cache = ReplyCache(tmp_path / "c.sqlite")
    assert router(chain(NVIDIA_A, GOOGLE), on=False, cache=cache).judge_client("")[0].complete("s", "u") == f"from {NVIDIA_A}"
    client, _ = router(chain(NVIDIA_A, GOOGLE), cache=cache).judge_client(NVIDIA_A)
    assert client.complete("s", "u") == f"from {GOOGLE}" and client.last_source == GOOGLE
    assert client.complete("s", "u") == f"from {GOOGLE}" and client.last_source == f"cache ({GOOGLE})"  # its own family's reply is reused


def test_a_fallback_reply_from_the_avoided_family_is_not_reused_from_the_cache(tmp_path):
    from athena.llm.errors import ProviderError

    down = Model(GOOGLE, error=ProviderError("down", retryable=True))
    nvidia = Model(NVIDIA_A)
    client, _ = router(FallbackLLM([nvidia, down]), cache=ReplyCache(tmp_path / "c.sqlite")).judge_client(NVIDIA_A)
    client.complete("s", "u")
    client.complete("s", "u")
    assert nvidia.calls == 2 and down.calls == 2  # the other family is tried again, not skipped for a cached same-family reply


def test_a_cache_with_nothing_to_avoid_is_as_before(tmp_path):
    llm = CachedLLM(Model(NVIDIA_A), "judge", ReplyCache(tmp_path / "c.sqlite"))
    llm.complete("s", "u")
    llm.complete("s", "u")
    assert llm.last_source.startswith("cache (")


def test_with_the_choice_on_the_judge_tier_holds_a_free_model_that_is_not_nvidia():
    assert any(p == "openrouter" and m.endswith(":free") and family_of(m) not in ("nvidia", "unknown") for p, m in OTHER_FAMILY_TIERS["judge"])
    assert all(family_of(m) == "nvidia" for _, m in TIERS["judge"] if m.endswith(":free"))


def test_build_router_takes_the_choice_from_the_settings(tmp_path):
    settings = tmp_path / "models.json"
    save_settings(ModelSettings({}, (), None, True), settings)
    environ = {"OPENROUTER_API_KEY": "k"}
    on = build_router(env_file=tmp_path / "none.env", environ=environ, settings_path=settings, health_path=None)
    assert on.judge_client(NVIDIA_A)[1] == "other"
    off = build_router(env_file=tmp_path / "none.env", environ=environ, settings_path=None, health_path=None)
    assert off.judge_client(NVIDIA_A)[1] == "off"


class Analyst:
    """An analyst that notes its model call in the run record, as the metered client does."""

    def __init__(self, signal, source):
        self.signal, self.source = signal, source

    def analyze(self, packet):
        envelope.note_call(origin="live", responding_model=self.source)
        return {"signal": self.signal, "confidence": 80, "reasoning": "r", "data_coverage": "full", "missing": []}


def judged(tmp_path, judge_router, analyst_source=NVIDIA_B):
    specialists = {name: Analyst(a.signal, analyst_source) for name, a in people().items()}
    council = Council(Script(case("Up from 100 (T1)."), case("Dear at 100 (T1).")), None, "", ALWAYS, judge_for=judge_router.judge_client)
    runner = VerdictRunner(database(tmp_path), specialists, Calibration(), lambda: NOW + timedelta(minutes=1), model="fake", council=council)
    return runner.make("TCS")


def test_the_record_names_the_judge_and_says_its_family_differs(tmp_path):
    stored = judged(tmp_path, router(FallbackLLM([Model(NVIDIA_A, JUDGE), Model(GOOGLE, JUDGE)])))
    council = stored["payload"]["council"]
    entry = council["judge"]
    assert (entry["provider"], entry["model"], entry["family"]) == ("openrouter", "google/gemma-x:free", "google")
    assert entry["family_differs"] is True and entry["family_check"] == "other" and council["judge_model"].startswith(GOOGLE)
    assert "judge family same as analysts" not in describe(stored)


def test_the_printed_verdict_says_when_the_judge_family_is_the_analysts(tmp_path):
    stored = judged(tmp_path, router(FallbackLLM([Model(NVIDIA_A, JUDGE)])))
    entry = stored["payload"]["council"]["judge"]
    assert entry["family"] == "nvidia" and entry["family_differs"] is False and entry["family_check"] == "same"
    assert "judge family same as analysts" in describe(stored)


def test_a_judge_that_fell_back_to_the_analysts_family_is_recorded_as_same(tmp_path):
    from athena.llm.errors import ProviderError

    down = Model(GOOGLE, error=ProviderError("down", retryable=True))
    stored = judged(tmp_path, router(FallbackLLM([Model(NVIDIA_A, JUDGE), down])))
    assert stored["payload"]["council"]["judge"]["family_check"] == "same"
    assert "judge family same as analysts" in describe(stored)


def test_off_records_the_judge_without_printing_a_warning(tmp_path):
    stored = judged(tmp_path, router(FallbackLLM([Model(NVIDIA_A, JUDGE)]), on=False))
    entry = stored["payload"]["council"]["judge"]
    assert entry["family_check"] == "off" and entry["family_differs"] is False
    assert "judge family same as analysts" not in describe(stored)


@pytest.mark.parametrize("untold", ["unknown", ""])
def test_an_analyst_of_unknown_family_means_the_judge_is_not_said_to_be_of_another(tmp_path, untold):
    sources = iter([NVIDIA_B, untold])
    specialists = {name: Analyst(a.signal, next(sources, NVIDIA_B)) for name, a in people().items()}
    judge_router = router(FallbackLLM([Model(NVIDIA_A, JUDGE), Model(GOOGLE, JUDGE)]))
    council = Council(Script(case("Up from 100 (T1)."), case("Dear at 100 (T1).")), None, "", ALWAYS, judge_for=judge_router.judge_client)
    runner = VerdictRunner(database(tmp_path), specialists, Calibration(), lambda: NOW + timedelta(minutes=1), model="fake", council=council)

    entry = runner.make("TCS")["payload"]["council"]["judge"]

    assert entry["family"] == "google"  # the known analysts' family is still the one avoided
    assert entry["family_differs"] is False and entry["family_check"] == "same"


def test_a_reordered_judges_cached_reply_is_not_served_with_the_choice_off(tmp_path):
    cache = ReplyCache(tmp_path / "c.sqlite")
    client, choice = router(chain(NVIDIA_A, OPENAI), cache=cache).judge_client(NVIDIA_A)
    assert choice == "other" and client.complete("s", "u") == f"from {OPENAI}"

    off, _ = router(chain(NVIDIA_A, OPENAI), on=False, cache=cache).judge_client(NVIDIA_A)

    assert off.complete("s", "u") == f"from {NVIDIA_A}"


def test_the_live_runner_chooses_the_judge_when_the_council_is_convened(tmp_path):
    judge_router = router(chain(NVIDIA_A, GOOGLE))
    judge_router._tiers["mid"] = chain(NVIDIA_B)
    runner = live_runner(tmp_path / "w.duckdb", env_file=tmp_path / "none.env", calibration=Calibration(), router=judge_router, council_mode="always")
    assert runner._council.judge_for == judge_router.judge_client


@pytest.mark.parametrize(("call", "counted"), [
    ({"origin": "live", "responding_model": "unknown", "outcome": "unknown_outcome"}, False),
    ({"origin": "live", "responding_model": "unknown", "outcome": "refused"}, False),
    ({"origin": "cache", "responding_model": "cache (unknown)", "outcome": "answered"}, True),
])
def test_only_an_answered_request_of_unknown_origin_is_an_unknown_analyst_family(tmp_path, call, counted):
    class Noting(Analyst):
        def analyze(self, packet):
            envelope.note_call(**call)
            return super().analyze(packet)

    specialists = {name: (Noting if i == 0 else Analyst)(a.signal, NVIDIA_B) for i, (name, a) in enumerate(people().items())}
    judge_router = router(FallbackLLM([Model(NVIDIA_A, JUDGE), Model(GOOGLE, JUDGE)]))
    council = Council(Script(case("Up from 100 (T1)."), case("Dear at 100 (T1).")), None, "", ALWAYS, judge_for=judge_router.judge_client)
    runner = VerdictRunner(database(tmp_path), specialists, Calibration(), lambda: NOW + timedelta(minutes=1), model="fake", council=council)

    entry = runner.make("TCS")["payload"]["council"]["judge"]

    assert entry["family"] == "google"
    assert entry["family_differs"] is (not counted) and entry["family_check"] == ("same" if counted else "other")
