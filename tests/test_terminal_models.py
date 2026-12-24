"""The helper's model operations: status, store a key, delete a key. No reply and no error holds a key value."""
from __future__ import annotations

import json
import subprocess
import sys

import pytest

from athena import terminal_helper, terminal_models
from athena.agent import t_status, tools
from athena.llm import router as routing
from athena.llm import store

KEY = "sk-test-1234567890abcdef"
NAME = "OPENAI_API_KEY"


@pytest.fixture
def keys(monkeypatch, tmp_path):
    """A key store and settings in a temporary folder; the environment holds no provider key."""
    path = tmp_path / ".athena" / "keys.json"
    monkeypatch.setattr(terminal_models, "KEYS_PATH", path)
    monkeypatch.setattr(terminal_models, "ENV_FILE", tmp_path / "no-settings-file")
    monkeypatch.setattr(tools, "KEYS_PATH", path)
    for name in store.KEY_NAMES:
        monkeypatch.delenv(name, raising=False)
    return path


@pytest.fixture(autouse=True)
def no_real_openrouter_call(monkeypatch):
    """No test here can reach OpenRouter: the real poster fails the test when it is called."""
    from athena.llm import oauth

    def unfaked(*args, **kwargs):
        pytest.fail("unfaked OpenRouter call")

    monkeypatch.setattr(oauth, "_post", unfaked)


def run(capsys, op, *args):
    """The envelope an operation prints, and everything it wrote."""
    assert op(list(args)) == 0
    captured = capsys.readouterr()
    return json.loads(captured.out), captured.out + captured.err


def test_the_provider_keys_are_the_routers():
    assert terminal_models.PROVIDER_KEYS == {name: routing.PROVIDERS[name].key_name for name in ("openrouter", "nvidia", "openai")}


def test_key_set_stores_the_key_and_answers_without_it(keys, capsys):
    reply, written = run(capsys, terminal_models.key_set, "openai", KEY)
    assert reply["ok"] is True and reply["data"] == {"provider": "openai", "key": "set"}
    assert KEY not in written
    assert store.read_stored_key(NAME, keys) == KEY


def test_key_set_has_the_new_key_hidden_at_once(keys, capsys):
    assert tools.redact(KEY) == KEY
    run(capsys, terminal_models.key_set, "openai", KEY)
    assert tools.redact(f"refused: {KEY}") == "refused: <redacted>"


@pytest.mark.parametrize("value", ["sk-bad 1234567890", "sk-bad-\u20b9-1234567890", "", "   "], ids=["space", "not-ascii", "empty", "blank"])
def test_key_set_refuses_a_bad_value_without_quoting_it(keys, capsys, value):
    reply, written = run(capsys, terminal_models.key_set, "openai", value)
    assert reply["ok"] is False and reply["error"] and reply["hint"]
    assert "fault" not in reply  # the caller's mistake, not the store's
    assert "sk-bad" not in written and "\u20b9" not in written
    assert not keys.exists()


@pytest.mark.parametrize(
    "args",
    [(KEY, "openai"), ("azure", KEY), (), ("openai",), ("openai", KEY, KEY)],
    ids=["swapped", "unknown", "none", "one", "three"],
)
def test_key_set_refuses_an_unknown_provider_and_a_wrong_argument_count(keys, capsys, args):
    reply, written = run(capsys, terminal_models.key_set, *args)
    assert reply["ok"] is False
    assert KEY not in written
    assert not keys.exists()


def test_key_set_does_not_replace_a_store_it_cannot_read(keys, capsys):
    keys.parent.mkdir(parents=True)
    keys.write_text("not json " + KEY, encoding="utf-8")
    reply, written = run(capsys, terminal_models.key_set, "openai", "sk-new-1234567890")
    assert reply["ok"] is False and reply["fault"] == "store" and "sk-new" not in written and KEY not in written
    assert keys.read_text(encoding="utf-8") == "not json " + KEY


def test_key_set_reports_a_store_that_cannot_be_written_without_the_value(keys, capsys, monkeypatch):
    def locked(name, value, path):
        raise PermissionError(f"locked while writing {value}")

    monkeypatch.setattr(store, "set_key", locked)
    reply, written = run(capsys, terminal_models.key_set, "openai", KEY)
    assert reply["ok"] is False and reply["fault"] == "store" and KEY not in written


def test_key_delete_forgets_the_key_and_says_when_the_environment_still_sets_it(keys, capsys, monkeypatch):
    store.set_key(NAME, KEY, keys)
    reply, written = run(capsys, terminal_models.key_delete, "openai")
    assert reply["data"] == {"provider": "openai", "key": "not set", "still_set_in_environment": False}
    assert KEY not in written and store.read_stored_key(NAME, keys) == ""

    monkeypatch.setenv(NAME, KEY)
    reply, written = run(capsys, terminal_models.key_delete, "openai")  # nothing stored: not an error
    assert reply["data"] == {"provider": "openai", "key": "not set", "still_set_in_environment": True}
    assert KEY not in written


def test_key_delete_reports_a_store_it_cannot_read_as_the_stores_fault(keys, capsys):
    keys.parent.mkdir(parents=True)
    keys.write_text("not json " + KEY, encoding="utf-8")
    reply, written = run(capsys, terminal_models.key_delete, "openai")
    assert reply["ok"] is False and reply["fault"] == "store" and KEY not in written


def test_key_delete_stays_a_success_when_the_environment_settings_cannot_be_read(keys, capsys, monkeypatch):
    store.set_key(NAME, KEY, keys)

    def locked(name, env_file):
        raise PermissionError("locked")

    monkeypatch.setattr(store, "environment_key", locked)
    reply, _ = run(capsys, terminal_models.key_delete, "openai")
    assert reply["ok"] is True
    assert reply["data"] == {"provider": "openai", "key": "not set", "still_set_in_environment": None}
    assert store.read_stored_key(NAME, keys) == ""


@pytest.mark.parametrize("args", [("azure",), (), ("openai", "nvidia")], ids=["unknown", "none", "two"])
def test_key_delete_refuses_an_unknown_provider_and_a_wrong_argument_count(keys, capsys, args):
    reply, _ = run(capsys, terminal_models.key_delete, *args)
    assert reply["ok"] is False


def test_models_status_op_prints_one_envelope_with_no_key_value(keys, capsys, monkeypatch, tmp_path):
    for attribute, value in (
        ("KEYS_PATH", keys),
        ("SETTINGS_PATH", tmp_path / ".athena" / "models.json"),
        ("CHECKS_PATH", tmp_path / ".athena" / "agent_checks.json"),
        ("USAGE_PATH", tmp_path / "usage.jsonl"),
        ("ENV_FILE", tmp_path / "no-settings-file"),
    ):
        monkeypatch.setattr(t_status, attribute, value)
    monkeypatch.setattr(t_status, "find_agent", lambda name, path=None: None)
    store.set_key(NAME, KEY, keys)
    real_call = tools.call

    def noisy_call(name, args):
        print("library noise on stdout")  # must not reach the reply
        return real_call(name, args)

    monkeypatch.setattr(tools, "call", noisy_call)
    reply, written = run(capsys, terminal_models.models_status)
    assert reply["ok"] is True, reply
    assert {row["name"]: row["key"] for row in reply["data"]["providers"]} == {"openrouter": "not set", "nvidia": "not set", "openai": "set"}
    assert KEY not in written


@pytest.mark.parametrize(
    ("saved", "expected"),
    [(None, ["openrouter", "nvidia", "openai"]), ((), ["openrouter", "nvidia", "openai"]), (("openai",), ["openai", "openrouter", "nvidia"]), (("nvidia",), ["nvidia", "openrouter", "openai"])],
    ids=["no-file", "empty-order", "openai-first", "nvidia-first"],
)
def test_the_route_operation_lists_providers_in_the_routers_order(keys, capsys, monkeypatch, tmp_path, saved, expected):
    """What `GET /api/models/status` runs: the helper's `models_status` operation, looked up as the helper does."""
    settings = tmp_path / ".athena" / "models.json"
    for attribute, value in (("KEYS_PATH", keys), ("SETTINGS_PATH", settings), ("CHECKS_PATH", tmp_path / "checks.json"), ("USAGE_PATH", tmp_path / "usage.jsonl"), ("ENV_FILE", tmp_path / "no-settings-file")):
        monkeypatch.setattr(t_status, attribute, value)
    monkeypatch.setattr(t_status, "find_agent", lambda name, path=None: None)
    if saved is not None:
        store.save_settings(store.ModelSettings({}, saved, None, False), settings)
    reply, _ = run(capsys, terminal_helper.operations()["models_status"])
    assert reply["data"]["order"] == expected
    assert [row["name"] for row in reply["data"]["providers"]] == expected
    assert reply["data"]["order_saved"] is bool(saved)


@pytest.mark.parametrize(
    ("op", "function"),
    [("models_status", "models_status"), ("models_key_set", "key_set"), ("models_key_delete", "key_delete")],
)
def test_the_helper_runs_the_three_operations(monkeypatch, op, function):
    seen = []
    monkeypatch.setattr(terminal_models, function, lambda argv: seen.append(list(argv)) or 0)
    assert terminal_helper.operations()[op](["a", "b"]) == 0
    assert seen == [["a", "b"]]


def test_listing_the_operations_does_not_load_the_model_settings_module():
    """Every warm process lists the operations; only one that is asked about models pays for the module."""
    code = "import sys; from athena import terminal_helper; terminal_helper.operations(); print('athena.terminal_models' in sys.modules)"
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120, check=True)
    assert done.stdout.strip().splitlines()[-1] == "False"


def test_oauth_operations_never_echo_their_arguments(keys, capsys, monkeypatch, tmp_path):
    from athena.llm import oauth

    monkeypatch.setattr(oauth, "PENDING_PATH", tmp_path / "pending.json")
    reply, written = run(capsys, terminal_models.oauth_start, "http://evil.test:1")
    assert reply["ok"] is False and "evil" not in written
    reply, written = run(capsys, terminal_models.oauth_start)
    assert reply["ok"] is False
    reply, written = run(capsys, terminal_models.oauth_finish, "STATE-SECRET", "CODE-SECRET")
    assert reply["ok"] is False and "SECRET" not in written
    reply, written = run(capsys, terminal_models.oauth_finish, "only-one")
    assert reply["ok"] is False and "only-one" not in written
    assert not keys.exists()


def test_the_oauth_hints_name_both_loopback_hosts(keys, capsys, monkeypatch, tmp_path):
    from athena.llm import oauth

    monkeypatch.setattr(oauth, "PENDING_PATH", tmp_path / "pending.json")
    for argv in (["http://evil.test:1"], []):
        reply, _ = run(capsys, terminal_models.oauth_start, *argv)
        assert reply["ok"] is False and "http://127.0.0.1:<port>" in reply["hint"] and "http://localhost:<port>" in reply["hint"]


def test_a_test_that_forgets_to_fake_the_exchange_fails_instead_of_calling_openrouter(keys, capsys, monkeypatch, tmp_path):
    from athena.llm import oauth

    monkeypatch.setattr(oauth, "PENDING_PATH", tmp_path / "pending.json")
    with pytest.raises(pytest.fail.Exception, match="unfaked OpenRouter call"):
        oauth._post(oauth.EXCHANGE_URL, b"{}", 1)


def test_a_failing_key_operation_reaches_the_server_only_as_its_class_name():
    def boom(argv):
        raise ValueError(f"bad value {argv[1]}")

    reply = terminal_helper.handle({"models_key_set": boom}, {"id": 3, "op": "models_key_set", "args": ["openai", KEY]})
    assert reply == {"id": 3, "ok": False, "error": "ValueError"}
