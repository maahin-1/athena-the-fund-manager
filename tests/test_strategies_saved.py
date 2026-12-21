"""The saved strategies document the panel and the agents share (`.athena/terminal/lists/strategies.json`)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from athena.strategies import saved
from athena.strategies.parse import parse_strategy, to_dict
from athena.strategies.presets import PRESET_DATA, PRESETS

FIXTURE = Path(__file__).resolve().parents[1] / "terminal" / "web" / "test" / "fixtures" / "strategies-doc.json"


def doc(path, *entries, **top):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"version": 1, "strategies": list(entries), **top}), encoding="utf-8")
    return path


def test_a_saved_strategy_round_trips_and_other_entries_are_kept(tmp_path):
    path = doc(
        tmp_path / "lists" / "strategies.json",
        {"name": "Panel one", "form": {"entry": "close > 1"}, "tree": to_dict(PRESETS["golden_cross"]), "source": "panel", "extra": [1, 2]},
        {"name": "Typed only", "form": {"entry": "rsi(14) < 30", "exit": "rsi(14) > 55"}},
        note="keep me",
    )
    mine = PRESETS["rsi_reversion"]
    made = saved.save_saved("My RSI", mine, path=path)
    assert (made.name, made.source) == ("My RSI", "agent") and made.tree is not None and made.description.startswith("Buy when")
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["note"] == "keep me"  # the document's other fields stay
    assert [entry["name"] for entry in raw["strategies"]] == ["Panel one", "Typed only", "My RSI"]
    assert raw["strategies"][0]["extra"] == [1, 2] and raw["strategies"][0]["form"] == {"entry": "close > 1"}  # as read
    assert raw["strategies"][2]["form"] == {} and raw["strategies"][2]["source"] == "agent"
    loaded, problem = saved.load_saved(path)
    assert problem == "" and [entry.name for entry in loaded] == ["Panel one", "Typed only", "My RSI"]
    again = saved.saved_strategy("my rsi", path)  # any case
    assert again == parse_strategy({**to_dict(mine), "name": "My RSI"})
    assert not list(path.parent.glob("*.tmp")) and not list(path.parent.glob("*.part"))  # the temporary file is gone


def test_a_corrupt_document_reads_as_empty_with_a_problem_and_no_content(tmp_path):
    path = tmp_path / "strategies.json"
    path.write_text('{"version": 1, "strategies": [PRIVATE-WORD', encoding="utf-8")
    loaded, problem = saved.load_saved(path)
    assert loaded == [] and problem and "PRIVATE-WORD" not in problem
    with pytest.raises(ValueError) as caught:
        saved.saved_strategy("x", path)
    assert "PRIVATE-WORD" not in str(caught.value)
    with pytest.raises(ValueError):  # a damaged file is never overwritten by a save
        saved.save_saved("x", PRESETS["golden_cross"], path=path)
    assert "PRIVATE-WORD" in path.read_text(encoding="utf-8")
    other = doc(tmp_path / "b.json")
    other.write_text(json.dumps({"version": 7, "strategies": []}), encoding="utf-8")
    assert saved.load_saved(other)[1]
    assert saved.load_saved(tmp_path / "missing.json") == ([], "")


def test_a_taken_name_is_refused_unless_replace(tmp_path):
    path = tmp_path / "strategies.json"
    saved.save_saved("Mine", PRESETS["golden_cross"], path=path)
    with pytest.raises(ValueError, match="already"):
        saved.save_saved("mine", PRESETS["rsi_reversion"], path=path)
    saved.save_saved("MINE", PRESETS["rsi_reversion"], replace=True, path=path)
    loaded, _ = saved.load_saved(path)
    assert [entry.name for entry in loaded] == ["MINE"] and loaded[0].tree is not None and loaded[0].tree["entry"]["op"] == "lt"
    for bad in ("", "   ", "x" * (saved.MAX_NAME + 1)):
        with pytest.raises(ValueError, match="name"):
            saved.save_saved(bad, PRESETS["golden_cross"], path=path)


def test_fifty_is_the_limit_as_in_the_panel(tmp_path):
    assert (saved.MAX_STRATEGIES, saved.MAX_NAME) == (50, 60)
    path = doc(tmp_path / "strategies.json", *({"name": f"S{n}", "form": {}} for n in range(saved.MAX_STRATEGIES)))
    with pytest.raises(ValueError, match="at most 50"):
        saved.save_saved("One more", PRESETS["golden_cross"], path=path)
    saved.save_saved("S3", PRESETS["golden_cross"], replace=True, path=path)  # replacing needs no room
    assert len(saved.load_saved(path)[0]) == 50


def test_a_panel_entry_without_a_tree_cannot_run_and_says_why(tmp_path):
    path = doc(tmp_path / "strategies.json", {"name": "Typed", "form": {"entry": "close > 1", "exit": "close < 1"}})
    with pytest.raises(ValueError, match="open it in the panel and save it once"):
        saved.saved_strategy("typed", path)
    with pytest.raises(ValueError, match="no saved strategy"):
        saved.saved_strategy("nothing", path)
    path.write_text(json.dumps({"version": 1, "strategies": [{"name": "Bad", "form": {}, "tree": {"entry": 1}}]}), encoding="utf-8")
    with pytest.raises(ValueError):  # a tree the engine refuses is refused in the engine's words
        saved.saved_strategy("bad", path)


def test_the_cross_language_fixture_loads():
    loaded, problem = saved.load_saved(FIXTURE)
    assert problem == "" and [entry.name for entry in loaded] == ["Panel cross", "Old panel entry", "Agent rsi"]
    assert saved.saved_strategy("panel cross", FIXTURE).stop_atr == 2.0
    assert saved.saved_strategy("Agent rsi", FIXTURE).entry is not None
    assert [entry.source for entry in loaded] == ["panel", "", "agent"]
    with pytest.raises(ValueError, match="save it once"):
        saved.saved_strategy("Old panel entry", FIXTURE)
    assert PRESET_DATA  # the fixture trees are in the engine's own format


def test_tests_never_touch_the_owners_lists_folder():
    assert saved.SAVED_PATH.parts[-4:] == (".athena", "terminal", "lists", "strategies.json")
    assert saved.load_saved() == ([], "")  # the owner's file reads as absent, whatever is on the disk
    with pytest.raises(AssertionError, match="owner"):
        saved.save_saved("Never written", PRESETS["golden_cross"])
