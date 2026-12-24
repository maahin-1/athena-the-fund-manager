"""Model picks, other APIs (custom connections) and their keys in `athena.llm.store`. Every path is a temporary one."""
from __future__ import annotations

import json
import os
import stat

import pytest

from athena.llm import store
from athena.llm.custom import CustomConnection
from athena.llm.store import ModelSettings, Pick

SECRET = "sk-custom-do-not-show-1234567890"
OLLAMA = CustomConnection("ollama", "Ollama on this PC", "http://127.0.0.1:11434/v1", ("llama3.1:8b",))
FIXED = "models.json holds a model pick or other API that cannot be used; it is left out"


@pytest.fixture
def settings_path(tmp_path):
    return tmp_path / ".athena" / "models.json"


@pytest.fixture
def keys_path(tmp_path):
    return tmp_path / ".athena" / "keys.json"


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def test_old_settings_file_loads_with_no_picks(settings_path):
    _write(settings_path, {"enabled": {"openai": False}, "order": ["nvidia"], "agent": None, "judge_other_family": True})
    loaded = store.load_settings(settings_path)
    assert loaded == ModelSettings({"openai": False}, ("nvidia",), None, True)
    assert loaded.picks == {} and loaded.custom == () and loaded.problem == ""


def test_picks_and_custom_round_trip(settings_path):
    settings = ModelSettings(
        {"claude-code": True}, ("nvidia",), "claude-code", True,
        picks={
            "specialist": Pick("claude-code", "sonnet"),
            "judge": Pick("custom:ollama", "llama3.1:8b", fallback=False),
        },
        custom=(OLLAMA,),
    )
    store.save_settings(settings, settings_path)
    raw = json.loads(settings_path.read_text(encoding="utf-8"))
    assert raw["picks"]["specialist"] == {"route": "claude-code", "model": "sonnet", "fallback": True}
    assert raw["custom"] == [{"id": "ollama", "label": "Ollama on this PC", "base_url": "http://127.0.0.1:11434/v1",
                              "models": ["llama3.1:8b"]}]
    assert store.load_settings(settings_path) == settings


def test_malformed_picks_keep_the_rest(settings_path):
    leaked = "sk-leak-in-a-route-0000"
    _write(settings_path, {
        "enabled": {"openai": False}, "order": ["nvidia"], "agent": None, "judge_other_family": True,
        "picks": {"specialist": {"route": leaked, "model": "x"}, "judge": {"route": "openai", "model": "gpt-5.4"},
                  "chat": "not a dict"},
        "custom": [{"id": "Bad Id", "label": leaked, "base_url": "ftp://" + leaked, "models": [leaked]}],
    })
    loaded = store.load_settings(settings_path)
    assert loaded.enabled == {"openai": False} and loaded.order == ("nvidia",) and loaded.judge_other_family is True
    assert loaded.picks == {"judge": Pick("openai", "gpt-5.4")}
    assert loaded.custom == ()
    assert loaded.problem == FIXED
    assert leaked not in loaded.problem

    _write(settings_path, {"picks": ["a list"], "custom": {"a": "dict"}})
    loaded = store.load_settings(settings_path)
    assert loaded.picks == {} and loaded.custom == () and loaded.problem == FIXED


def test_pick_of_deleted_custom_is_dropped_on_load(settings_path):
    _write(settings_path, {
        "picks": {"judge": {"route": "custom:gone", "model": "m"}, "chat": {"route": "custom:ollama", "model": "llama3.1:8b"}},
        "custom": [{"id": "ollama", "label": "Ollama", "base_url": "http://127.0.0.1:11434/v1", "models": ["llama3.1:8b"]}],
    })
    loaded = store.load_settings(settings_path)
    assert set(loaded.picks) == {"chat"}
    assert loaded.problem == FIXED
    assert "gone" not in loaded.problem


def test_custom_key_set_and_delete_in_keys_store(keys_path):
    store.set_key("OPENAI_API_KEY", "sk-builtin-1", keys_path)
    before = store.key_status(env_file=keys_path.parent / "none", environ={}, path=keys_path)
    assert store.custom_key_set("my-llm", keys_path) is False
    store.set_custom_key("my-llm", f"  {SECRET} ", keys_path)
    assert json.loads(keys_path.read_text(encoding="utf-8"))["CUSTOM_MY_LLM_API_KEY"] == SECRET
    assert store.custom_key("my-llm", keys_path) == SECRET
    assert store.custom_key_set("my-llm", keys_path) is True
    assert store.custom_key_set("other", keys_path) is False
    assert store.key_status(env_file=keys_path.parent / "none", environ={}, path=keys_path) == before
    if os.name != "nt":
        assert stat.S_IMODE(keys_path.stat().st_mode) == 0o600
    store.delete_custom_key("my-llm", keys_path)
    assert store.custom_key_set("my-llm", keys_path) is False
    assert store.read_stored_key("OPENAI_API_KEY", keys_path) == "sk-builtin-1"
    store.delete_custom_key("my-llm", keys_path)  # nothing to delete is not an error


def test_custom_key_never_read_from_environment(keys_path, monkeypatch):
    monkeypatch.setenv("CUSTOM_X_API_KEY", SECRET)
    assert store.custom_key("x", keys_path) == ""
    assert store.custom_key_set("x", keys_path) is False


def test_custom_key_value_never_in_errors(keys_path, caplog):
    with pytest.raises(ValueError) as spaced:
        store.set_custom_key("my-llm", "two words " + SECRET, keys_path)
    with pytest.raises(ValueError) as empty:
        store.set_custom_key("my-llm", "   ", keys_path)
    with pytest.raises(ValueError) as bad_id:
        store.set_custom_key(SECRET, SECRET, keys_path)
    with pytest.raises(ValueError) as reserved:
        store.set_custom_key("openai", SECRET, keys_path)
    with pytest.raises(ValueError) as bad_name:
        store._check_name("CUSTOM_" + SECRET)
    for error in (spaced, empty, bad_id, reserved, bad_name):
        assert SECRET not in str(error.value)
    assert not keys_path.exists()
    # a keys file that cannot be read is not replaced, and says nothing of its content
    keys_path.parent.mkdir(parents=True, exist_ok=True)
    keys_path.write_text("[" + SECRET, encoding="utf-8")
    with pytest.raises(ValueError) as unreadable:
        store.set_custom_key("my-llm", SECRET, keys_path)
    assert SECRET not in str(unreadable.value)
    assert store.custom_key("my-llm", keys_path) == ""
    assert SECRET not in caplog.text
