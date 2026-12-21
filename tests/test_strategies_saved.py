"""The saved strategies document the panel and the agents share (`.athena/terminal/lists/strategies.json`)."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from athena.strategies import saved
from athena.strategies.parse import parse_strategy, to_dict
from athena.strategies.presets import PRESETS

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
    path = doc(tmp_path / "strategies.json", *({"name": f"S{n}", "form": {}, "source": "agent"} for n in range(saved.MAX_STRATEGIES)))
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
    for entry in loaded:
        if entry.tree is not None:
            parse_strategy(entry.tree)  # every fixture tree is one the engine reads


def test_tests_never_touch_the_owners_lists_folder():
    assert saved.SAVED_PATH.parts[-4:] == (".athena", "terminal", "lists", "strategies.json")
    assert saved.load_saved() == ([], "")  # the owner's file reads as absent, whatever is on the disk
    with pytest.raises(AssertionError, match="owner"):
        saved.save_saved("Never written", PRESETS["golden_cross"])


# ---- what Python writes is what the panel and the terminal accept ----

NAMES = json.loads((FIXTURE.parent / "strategy-names.json").read_text(encoding="utf-8"))  # the same table the web and Rust tests read


def units(text):
    return len(text.encode("utf-16-le")) // 2


def big_strategy():
    """Eight crossings in each of the entry and the exit: its description is just over the panel's 2000 characters."""
    def crossing(i):
        return {"op": "crosses_above", "left": {"ind": "bbands", "params": {"length": 20 + i, "width": 2.0}, "line": "lower"},
                "right": {"ind": "bbands", "params": {"length": 30 + i, "width": 2.5}, "line": "upper"}}

    return parse_strategy({"name": "big", "entry": {"all": [crossing(i) for i in range(8)]}, "exit": {"all": [crossing(i + 10) for i in range(8)]}})


def test_one_name_rule_for_python_the_panel_and_the_terminal():
    for name in NAMES["ok"]:
        assert saved.name_ok(name), name
    for name in NAMES["bad"]:
        assert not saved.name_ok(name), repr(name)
    assert not saved.name_ok("a" + "\U0001f4c8" * 30)  # 31 characters but 61 UTF-16 units: the panel counts units


def test_a_name_the_panel_or_the_route_would_refuse_is_refused_here(tmp_path):
    path = tmp_path / "strategies.json"
    for name in NAMES["bad"]:
        with pytest.raises(ValueError, match="name"):
            saved.save_saved(name, PRESETS["golden_cross"], path=path)
    assert not path.exists()


def test_a_long_description_is_cut_to_the_panels_limit_and_the_document_validates(tmp_path):
    from athena.strategies.describe import describe

    assert units(describe(big_strategy())) > 2000  # the case the review found
    path = tmp_path / "strategies.json"
    made = saved.save_saved("Big one", big_strategy(), path=path)
    assert units(made.description) <= 2000 and made.description.endswith("\u2026")
    assert units(json.loads(path.read_text(encoding="utf-8"))["strategies"][0]["description"]) <= 2000


def test_a_tree_or_a_document_larger_than_the_panel_can_keep_is_refused(tmp_path, monkeypatch):
    path = tmp_path / "strategies.json"
    monkeypatch.setattr(saved, "MAX_TREE_BYTES", 300)
    with pytest.raises(ValueError, match="larger"):
        saved.save_saved("Big", big_strategy(), path=path)
    monkeypatch.setattr(saved, "MAX_TREE_BYTES", 20_000)
    saved.save_saved("First", PRESETS["golden_cross"], path=path)
    before = path.read_text(encoding="utf-8")
    monkeypatch.setattr(saved, "MAX_DOCUMENT_BYTES", len(before) + 100)
    with pytest.raises(ValueError, match="larger"):
        saved.save_saved("Second", PRESETS["rsi_reversion"], path=path)
    assert path.read_text(encoding="utf-8") == before


def test_names_that_differ_only_in_case_make_a_damaged_document(tmp_path):
    path = doc(tmp_path / "strategies.json", {"name": "A", "form": {}}, {"name": "a", "form": {}})
    entries, problem = saved.load_saved(path)
    assert entries == [] and "twice" in problem


def test_an_agent_cannot_replace_a_strategy_typed_in_the_panel(tmp_path):
    path = doc(tmp_path / "strategies.json", {"name": "Typed", "form": {"entry": "close > 1", "exit": "close < 1"}, "source": "panel"},
               {"name": "Old", "form": {"entry": "close > 1", "exit": "close < 1"}})
    for name in ("typed", "Old"):
        with pytest.raises(ValueError, match="new name"):
            saved.save_saved(name, PRESETS["golden_cross"], replace=True, path=path)
    saved.save_saved("Mine", PRESETS["golden_cross"], path=path)
    saved.save_saved("mine", PRESETS["rsi_reversion"], replace=True, path=path)  # an agent's own entry can be replaced
    assert [entry.name for entry in saved.load_saved(path)[0]] == ["Typed", "Old", "mine"]


def test_a_write_that_fails_does_not_name_the_path(tmp_path, monkeypatch):
    def broken(path, text):
        raise PermissionError(13, "denied", str(path))

    monkeypatch.setattr(saved, "_write_text", broken)
    with pytest.raises(ValueError) as caught:
        saved.save_saved("Mine", PRESETS["golden_cross"], path=tmp_path / "secret-folder" / "strategies.json")
    assert "secret-folder" not in str(caught.value)


def test_the_document_python_writes_is_the_one_the_web_tests_validate(tmp_path):
    path = tmp_path / "strategies.json"
    saved.save_saved("Golden cross agent", PRESETS["golden_cross"], path=path)
    saved.save_saved("Big one", big_strategy(), path=path)
    saved.save_saved("RSI dip", PRESETS["rsi_reversion"], path=path)
    written = json.loads(path.read_text(encoding="utf-8"))
    target = FIXTURE.parent / "strategies-doc-python.json"
    if os.environ.get("ATHENA_UPDATE_FIXTURES") == "1":
        target.write_text(json.dumps(written, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    assert json.loads(target.read_text(encoding="utf-8")) == written, "run with ATHENA_UPDATE_FIXTURES=1 to rewrite the fixture"
    for entry in written["strategies"]:
        assert parse_strategy(entry["tree"]).name == entry["name"]
