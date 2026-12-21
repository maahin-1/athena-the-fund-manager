"""The model settings file and the local key store (`athena.llm.store`). Every path is a temporary one."""
from __future__ import annotations

import json
import os
import stat

import pytest

from athena.llm import store
from athena.llm.envfile import PROJECT_ROOT
from athena.llm.router import PROVIDERS
from athena.llm.store import ModelSettings

SECRET = "sk-test-do-not-show-1234567890"
SETTINGS = ModelSettings(
    enabled={"openai": False, "codex": True}, order=("nvidia", "openrouter"), agent="codex", judge_other_family=True
)


@pytest.fixture
def keys_path(tmp_path):
    return tmp_path / ".athena" / "keys.json"


@pytest.fixture
def settings_path(tmp_path):
    return tmp_path / ".athena" / "models.json"


def test_the_default_paths_are_under_the_project_athena_folder():
    assert store.SETTINGS_PATH == PROJECT_ROOT / ".athena" / "models.json"
    assert store.KEYS_PATH == PROJECT_ROOT / ".athena" / "keys.json"


def test_the_key_names_are_those_of_the_providers():
    assert set(store.KEY_NAMES) == {spec.key_name for spec in PROVIDERS.values()}


def test_settings_round_trip(settings_path):
    store.save_settings(SETTINGS, settings_path)
    assert store.load_settings(settings_path) == SETTINGS
    assert [p.name for p in settings_path.parent.iterdir()] == ["models.json"]


def test_no_settings_file_gives_none(settings_path):
    assert store.load_settings(settings_path) is None


def test_a_setting_left_out_of_the_file_takes_its_default(settings_path):
    settings_path.parent.mkdir()
    settings_path.write_text('{"judge_other_family": true}', encoding="utf-8")
    assert store.load_settings(settings_path) == ModelSettings({}, (), None, True)


@pytest.mark.parametrize(
    "content",
    [
        "",
        "{not json " + SECRET,
        json.dumps([SECRET]),
        json.dumps({"enabled": {"openai": SECRET}}),
        json.dumps({"order": SECRET}),
        json.dumps({"agent": [SECRET]}),
        json.dumps({"judge_other_family": SECRET}),
        "[" * 100_000,
        b"\xff\xfe\x00" + SECRET.encode(),
    ],
    ids=["empty", "not-json", "a-list", "enabled", "order", "agent", "judge", "too-deep", "not-utf8"],
)
def test_a_corrupt_settings_file_gives_the_defaults_and_says_so_without_its_content(settings_path, content):
    settings_path.parent.mkdir()
    settings_path.write_bytes(content if isinstance(content, bytes) else content.encode())

    loaded = store.load_settings(settings_path)

    assert loaded == ModelSettings({}, (), None, False, problem=loaded.problem)
    assert "models.json" in loaded.problem
    assert SECRET not in repr(loaded)


def test_a_failed_write_keeps_the_old_file_and_leaves_nothing_behind(settings_path, monkeypatch):
    store.save_settings(SETTINGS, settings_path)

    def refuse(source, target):
        raise PermissionError("in use")

    monkeypatch.setattr(os, "replace", refuse)
    with pytest.raises(PermissionError):
        store.save_settings(ModelSettings({}, (), None, False), settings_path)

    assert store.load_settings(settings_path) == SETTINGS
    assert [p.name for p in settings_path.parent.iterdir()] == ["models.json"]


def test_a_key_is_stored_read_and_deleted(keys_path):
    assert store.read_stored_key("OPENAI_API_KEY", keys_path) == ""
    store.set_key("OPENAI_API_KEY", f"  {SECRET}\n", keys_path)
    store.set_key("NVIDIA_API_KEY", "other", keys_path)
    assert store.read_stored_key("OPENAI_API_KEY", keys_path) == SECRET

    store.delete_key("OPENAI_API_KEY", keys_path)
    store.delete_key("OPENAI_API_KEY", keys_path)  # nothing to delete is not an error

    assert store.read_stored_key("OPENAI_API_KEY", keys_path) == ""
    assert store.read_stored_key("NVIDIA_API_KEY", keys_path) == "other"


def test_the_key_file_is_owner_only_where_the_os_allows(keys_path):
    store.set_key("OPENAI_API_KEY", SECRET, keys_path)
    # Windows has no owner-only mode bits (the file inherits the folder's access list); not a skip, so the gate's counts match on every OS
    expected = 0o666 if os.name == "nt" else 0o600
    assert stat.S_IMODE(keys_path.stat().st_mode) == expected


@pytest.mark.parametrize(
    "call",
    [
        lambda path: store.read_stored_key("PATH", path),
        lambda path: store.set_key("PATH", SECRET, path),
        lambda path: store.delete_key("PATH", path),
    ],
)
def test_an_unknown_key_name_is_refused(keys_path, call):
    with pytest.raises(ValueError, match="unknown key name") as refused:
        call(keys_path)
    assert SECRET not in str(refused.value)
    assert not keys_path.exists()


def test_an_empty_key_is_refused(keys_path):
    with pytest.raises(ValueError, match="empty"):
        store.set_key("OPENAI_API_KEY", "  ", keys_path)
    assert not keys_path.exists()


@pytest.mark.parametrize(
    "content",
    ["", "{not json " + SECRET, json.dumps([SECRET]), json.dumps({"OPENAI_API_KEY": [SECRET]})],
)
def test_a_corrupt_key_file_reads_as_no_key_and_is_not_overwritten(keys_path, content, caplog):
    keys_path.parent.mkdir()
    keys_path.write_text(content, encoding="utf-8")

    assert store.read_stored_key("OPENAI_API_KEY", keys_path) == ""
    for write in (
        lambda: store.set_key("OPENAI_API_KEY", "new", keys_path),
        lambda: store.delete_key("OPENAI_API_KEY", keys_path),
    ):
        with pytest.raises(ValueError, match="keys.json") as refused:
            write()
        assert SECRET not in str(refused.value)
        assert refused.value.__context__ is None  # a parse error carries the text it failed on

    assert keys_path.read_text(encoding="utf-8") == content
    assert "keys.json" in caplog.text
    assert SECRET not in caplog.text


def test_key_status_says_which_keys_are_set_and_holds_no_value(keys_path, tmp_path):
    store.set_key("OPENAI_API_KEY", SECRET, keys_path)

    status = store.key_status(tmp_path / "no-settings-file", {"NVIDIA_API_KEY": SECRET}, keys_path)

    assert status == {"NVIDIA_API_KEY": True, "OPENROUTER_API_KEY": False, "OPENAI_API_KEY": True}
    assert SECRET not in repr(status)


@pytest.mark.parametrize("stored,read", [(f"  {SECRET}\n", SECRET), (" \t\n", ""), ("", "")])
def test_a_stored_key_is_stripped_and_a_blank_one_is_unset(keys_path, tmp_path, stored, read):
    keys_path.parent.mkdir()
    keys_path.write_text(json.dumps({"OPENAI_API_KEY": stored}), encoding="utf-8")

    assert store.read_stored_key("OPENAI_API_KEY", keys_path) == read
    assert store.key_status(tmp_path / "no-settings-file", {}, keys_path)["OPENAI_API_KEY"] is bool(read)


@pytest.mark.parametrize("bad", [" ", "\n", "\t", "\x00", "\x1b", "\x7f", "\u200b"])
def test_a_key_with_white_space_or_a_control_character_is_refused_without_its_value(keys_path, bad):
    with pytest.raises(ValueError, match="OPENAI_API_KEY") as refused:
        store.set_key("OPENAI_API_KEY", f"{SECRET}{bad}tail", keys_path)

    assert SECRET not in str(refused.value)
    assert not keys_path.exists()


@pytest.mark.parametrize(
    "content",
    [{"enabled": {SECRET: True}}, {"order": [SECRET]}, {"order": ["codex"]}, {"agent": SECRET}, {"agent": "openai"}],
    ids=["enabled", "order", "agent-in-order", "agent", "provider-as-agent"],
)
def test_an_unknown_name_in_the_settings_is_a_problem_that_does_not_repeat_it(settings_path, content):
    settings_path.parent.mkdir()
    settings_path.write_text(json.dumps({**content, "judge_other_family": True}), encoding="utf-8")

    loaded = store.load_settings(settings_path)

    assert "models.json" in loaded.problem and "unknown" in loaded.problem
    assert SECRET not in loaded.problem
    assert loaded.judge_other_family is True  # the rest of the file is still used


def test_the_provider_names_are_those_of_the_router():
    assert set(store.PROVIDER_NAMES) == set(PROVIDERS)


@pytest.mark.parametrize("bad", [" ", "\n", "\t", "\x00", "\x1b", "\u200b"])
def test_a_stored_key_with_inner_white_space_or_a_control_character_is_unset(keys_path, tmp_path, caplog, bad):
    keys_path.parent.mkdir()
    keys_path.write_text(json.dumps({"OPENAI_API_KEY": f"{SECRET}{bad}tail"}), encoding="utf-8")

    assert store.read_stored_key("OPENAI_API_KEY", keys_path) == ""
    assert store.key_status(tmp_path / "no-settings-file", {}, keys_path)["OPENAI_API_KEY"] is False
    assert SECRET not in caplog.text


@pytest.mark.parametrize("bad", ["\u00e9", "\u2019", "\uff21"])
def test_a_key_that_is_not_ascii_is_refused_without_its_value_and_reads_as_unset(keys_path, bad):
    with pytest.raises(ValueError, match="OPENAI_API_KEY") as refused:
        store.set_key("OPENAI_API_KEY", f"{SECRET}{bad}tail", keys_path)
    assert SECRET not in str(refused.value) and not keys_path.exists()

    keys_path.parent.mkdir()
    keys_path.write_text(json.dumps({"OPENAI_API_KEY": f"{SECRET}{bad}tail"}), encoding="utf-8")
    assert store.read_stored_key("OPENAI_API_KEY", keys_path) == ""


def test_key_status_reads_the_key_file_once(keys_path, tmp_path, monkeypatch):
    store.set_key("OPENAI_API_KEY", SECRET, keys_path)
    read, seen = store._read_object, []
    monkeypatch.setattr(store, "_read_object", lambda path: seen.append(path) or read(path))

    store.key_status(tmp_path / "no-settings-file", {}, keys_path)

    assert seen == [keys_path]
