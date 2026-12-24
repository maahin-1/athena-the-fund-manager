"""The curated model catalogue (`athena.llm.catalogue`). No model or network call."""
from __future__ import annotations

import pytest

from athena.llm import models_lists
from athena.llm.agent_client import MODEL_ID
from athena.llm.catalogue import CATALOGUE, entries_for, entry_view, cost_of, models_for
from athena.llm.families import describe
from athena.llm.router import TIERS

ALL = [(route, entry) for route, entries in CATALOGUE.items() for entry in entries]


@pytest.mark.parametrize(("route", "entry"), ALL, ids=[f"{r}:{e.model}" for r, e in ALL])
def test_every_entry_has_a_valid_model_id(route, entry):
    assert MODEL_ID.fullmatch(entry.model)
    assert entry.label
    assert entry.cost in ("free", "paid", "subscription", "local", "unknown")


def test_families_come_from_describe_not_typed():
    for route, entry in ALL:
        view = entry_view(route, entry)
        badge = describe(f"{route}:{entry.model}")
        assert view["family"] == badge.family
        assert view["family_name"] == badge.family_name
        assert view["line"] == badge.line
        assert view["model"] == entry.model and view["cost"] == entry.cost


def test_claude_code_aliases_present():
    assert {"default", "opus", "sonnet", "haiku"} <= {e.model for e in entries_for("claude-code")}


def test_tier_models_are_in_the_catalogue():
    for tier in TIERS.values():
        for provider, model in tier:
            assert model in {e.model for e in entries_for(provider)}, (provider, model)


CODEX_IDS = ["default", "gpt-6.3-astra", "gpt-6.2-sol", "gpt-6.2-astra", "gpt-6.1-terra", "gpt-6.1-sol",
             "gpt-6-astra", "gpt-6-sol", "gpt-6-luna", "gpt-5.6-sol", "gpt-5.6-terra", "gpt-5.6-luna", "gpt-5.5"]
GEMINI_IDS = ["default", "auto", "pro", "flash", "flash-lite"]


def test_codex_and_gemini_entries_are_sourced():
    assert [e.model for e in entries_for("codex")] == CODEX_IDS
    assert [e.model for e in entries_for("gemini-cli")] == GEMINI_IDS
    for route in ("codex", "gemini-cli"):
        assert {e.cost for e in entries_for(route)} == {"subscription"}
    assert entries_for("nope") == ()


def test_cost_of_agent_routes_is_subscription():
    from athena.llm.agent_client import AGENTS
    for route in AGENTS:
        assert cost_of(route, "anything") == "subscription"
    assert cost_of("codex", "gpt-6.2-sol") == "subscription"
    assert cost_of("gemini-cli", "unlisted") == "subscription"


def test_cost_of_free_suffix_and_nvidia():
    assert cost_of("openrouter", "anything/x:free") == "free"
    assert cost_of("nvidia", "whatever/model") == "free"
    assert cost_of("claude-code", "opus") == "subscription"
    assert cost_of("openrouter", "unlisted/model") == "unknown"
    assert cost_of("openai", "gpt-5.4") == "paid"


# ---- the merge of a detected list with the catalogue (spec 9.6) -----------------------------------------------------


def _record(models, source="detected", at=None, error=None):
    """A cache record as ``models_lists.load_lists`` gives it; a model is an id, or ``(id, group)``."""
    pairs = [(m, "chat") if isinstance(m, str) else m for m in models]
    return {"at": at or models_lists.now_iso(), "source": source, "scope": "", "error": error,
            "models": [{"id": i, "group": g} for i, g in pairs]}


def test_detected_wins_and_keeps_catalogue_labels():
    record = _record(["gpt-5.4", "gpt-9-new", ("text-embedding-3-small", "other")])
    rows, block = models_for("openai", record)
    assert [r["model"] for r in rows] == ["gpt-5.4", "gpt-9-new", "text-embedding-3-small"]  # no other catalogue id
    assert [r["label"] for r in rows] == ["GPT-5.4", "gpt-9-new", "text-embedding-3-small"]
    assert [r["group"] for r in rows] == ["chat", "chat", "other"]
    assert [r["cost"] for r in rows] == ["paid", "unknown", "unknown"]
    assert {r["source"] for r in rows} == {"detected"}
    badge = describe("openai:gpt-9-new")
    assert (rows[1]["family"], rows[1]["family_name"], rows[1]["line"]) == (badge.family, badge.family_name, badge.line)
    assert block == {"source": "detected", "at": record["at"], "stale": False, "error": None, "shown": 3, "total": 3}


def test_built_in_when_not_detectable():
    for route in ("claude-code", "gemini-cli"):
        for detected in (None, _record(["smuggled-model"])):  # these agents cannot list; a record changes nothing
            rows, block = models_for(route, detected)
            assert rows == [{**entry_view(route, e), "source": "built-in", "group": "chat"} for e in entries_for(route)]
            assert block == {"source": "built-in", "at": None, "stale": False, "error": None,
                             "shown": len(rows), "total": len(rows)}


def test_built_in_and_stale_when_nothing_is_cached_yet():
    rows, block = models_for("openai", None)
    assert [r["model"] for r in rows] == [e.model for e in entries_for("openai")]
    assert block["source"] == "built-in" and block["stale"] is True and block["at"] is None
    rows, block = models_for("custom:ollama", None)  # no catalogue: the picker falls back to the typed ids
    assert rows == []
    assert block == {"source": "built-in", "at": None, "stale": True, "error": None, "shown": 0, "total": 0}


def test_bundled_label():
    record = _record(["gpt-6.2-sol", "gpt-6-luna"], source="bundled")
    rows, block = models_for("codex", record)
    assert [r["model"] for r in rows] == ["default", "gpt-6.2-sol", "gpt-6-luna"]
    assert [r["label"] for r in rows] == ["Default (Codex's choice)", "GPT 6.2 Sol", "GPT 6 Luna"]
    assert [r["source"] for r in rows] == ["built-in", "bundled", "bundled"]
    assert {r["cost"] for r in rows} == {"subscription"}
    assert block == {"source": "bundled", "at": record["at"], "stale": False, "error": None, "shown": 2, "total": 2}


def test_detected_codex_list_keeps_the_default_entry_once():
    rows, block = models_for("codex", _record(["default", "gpt-6-sol"]))
    assert [r["model"] for r in rows] == ["default", "gpt-6-sol"]
    assert block["shown"] == 2


@pytest.mark.parametrize("source", ["detected", "bundled", "failed"])
def test_empty_detected_list_falls_back_to_the_catalogue(source):
    error = "timed out" if source == "failed" else None
    record = _record([], source=source, error=error)
    rows, block = models_for("codex", record)
    assert [r["model"] for r in rows] == CODEX_IDS
    assert {r["source"] for r in rows} == {"built-in"}
    assert block == {"source": "built-in", "at": record["at"], "stale": False, "error": error,
                     "shown": len(CODEX_IDS), "total": len(CODEX_IDS)}


def test_failed_refresh_record_keeps_the_old_models(tmp_path):
    path = tmp_path / "model_lists.json"
    models_lists.save_list("openai", _record(["gpt-9-new"], at="2026-01-01T00:00:00+00:00"), path)
    models_lists.save_list("openai", _record([], source="failed", error="timed out"), path)
    rows, block = models_for("openai", models_lists.load_lists(path)["openai"])
    assert [r["model"] for r in rows] == ["gpt-9-new"]
    assert rows[0]["source"] == "detected"
    assert block["source"] == "detected" and block["error"] == "timed out" and block["stale"] is False
    assert (block["shown"], block["total"]) == (1, 1)


def test_old_list_is_stale():
    block = models_for("openai", _record(["gpt-5.4"], at="2026-01-01T00:00:00+00:00"))[1]
    assert block["stale"] is True and block["source"] == "detected"


def test_capped_list_keeps_its_total(tmp_path, monkeypatch):
    path = tmp_path / "model_lists.json"
    monkeypatch.setattr(models_lists, "LISTS_PATH", path)
    monkeypatch.setattr(models_lists, "SETTINGS_PATH", tmp_path / "models.json")
    kept = [{"id": f"vendor/m{i}", "group": "chat"} for i in range(models_lists.LIST_IDS_MAX)]
    monkeypatch.setattr(models_lists, "_detect", lambda route, connections: ("detected", "", kept, 612))
    models_lists.refresh(["openrouter"])
    rows, block = models_for("openrouter", models_lists.load_lists(path)["openrouter"])
    assert (len(rows), block["shown"], block["total"]) == (500, 500, 612)

    monkeypatch.setattr(models_lists, "_detect", lambda route, connections: ("failed", "", [], 0))
    models_lists.refresh(["openrouter"])  # an empty answer is a failure: the old list and its total stay
    block = models_for("openrouter", models_lists.load_lists(path)["openrouter"])[1]
    assert (block["shown"], block["total"]) == (500, 612) and block["error"] == models_lists.NOT_A_LIST
