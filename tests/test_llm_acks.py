"""Acknowledgements of the contained coding agents (``.athena/agent_acks.json``). No model call, no network; every
file is in a temporary folder."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from athena.llm import acks, store
from athena.llm.agent_client import profile_digest


@pytest.fixture
def path(tmp_path: Path) -> Path:
    return tmp_path / ".athena" / "agent_acks.json"


def test_versions_and_texts_are_pinned() -> None:
    assert acks.ACK_VERSIONS == {"codex": "codex-2026-12-24", "gemini-cli": "gemini-cli-2026-12-24"}
    assert set(acks.ACK_TEXTS) == set(acks.ACK_VERSIONS)
    assert acks.ACKS_PATH.name == "agent_acks.json" and acks.ACKS_PATH.parent.name == ".athena"


def test_texts_keep_the_vendor_terms_verbatim() -> None:
    codex, gemini = acks.ACK_TEXTS["codex"], acks.ACK_TEXTS["gemini-cli"]
    assert codex.startswith("Codex is OpenAI's coding agent.")
    assert 'forbid "automatically or programmatically extract[ing] data or Output"' in codex
    assert "the read-only sandbox stops writes, not reads" in codex
    assert "Your funds, holdings and orders are never sent to Codex." in codex
    assert gemini.startswith("Gemini CLI is Google's coding agent.")
    assert '"a violation of applicable terms and policies"' in gemini
    assert '"may be grounds for suspension or termination of your account"' in gemini
    assert "has not been able to test this on a real installation" in gemini
    assert "Your funds, holdings and orders are never sent to it." in gemini


def test_ack_round_trip_owner_only(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[Path] = []
    real = store.write_private
    monkeypatch.setattr(store, "write_private", lambda p, data: (calls.append(Path(p)), real(p, data))[1])
    assert acks.ack_ok("codex", path) is False
    acks.record_ack("codex", acks.ACK_VERSIONS["codex"], path)
    assert calls == [path]  # written through the owner-only writer
    assert acks.ack_ok("codex", path) is True
    assert acks.ack_ok("gemini-cli", path) is False  # one agent's ack never covers the other
    data = json.loads(path.read_text(encoding="utf-8"))
    assert set(data) == {"codex"} and set(data["codex"]) == {"version", "at"}
    assert data["codex"]["version"] == "codex-2026-12-24"
    assert [p.name for p in path.parent.iterdir()] == [path.name]  # no temporary file left
    if os.name == "posix":
        assert path.stat().st_mode & 0o077 == 0


def test_second_ack_keeps_the_first(path: Path) -> None:
    acks.record_ack("codex", acks.ACK_VERSIONS["codex"], path)
    acks.record_ack("gemini-cli", acks.ACK_VERSIONS["gemini-cli"], path)
    assert acks.ack_ok("codex", path) and acks.ack_ok("gemini-cli", path)


def test_old_version_is_not_ok(path: Path) -> None:
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"codex": {"version": "codex-2026-01-01", "at": "x"}}), encoding="utf-8")
    assert acks.ack_ok("codex", path) is False


@pytest.mark.parametrize("content", ["{not json", "[]", '"text"', "null", "\x00\x01"])
def test_unreadable_ack_file_is_not_ok(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True)
    path.write_text(content, encoding="utf-8")
    assert acks.ack_ok("codex", path) is False


@pytest.mark.parametrize("entry", [None, "codex-2026-12-24", ["codex-2026-12-24"], {}, {"version": 5}, {"version": None}])
def test_malformed_entry_is_not_ok(path: Path, entry: object) -> None:
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"codex": entry}), encoding="utf-8")
    assert acks.ack_ok("codex", path) is False


def test_ack_ok_for_unknown_agent_is_false(path: Path) -> None:
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"claude-code": {"version": "x", "at": "y"}}), encoding="utf-8")
    assert acks.ack_ok("claude-code", path) is False
    assert acks.ack_ok("nonsense", path) is False


@pytest.mark.parametrize(
    ("name", "version"),
    [("claude-code", "x"), ("nonsense", "codex-2026-12-24"), ("codex", "codex-2026-01-01"), ("codex", "gemini-cli-2026-12-24"),
     ("codex", ""), ("codex", None), (None, "codex-2026-12-24")],
)
def test_record_refuses_unknown_agent_or_version_without_writing(path: Path, name: object, version: object) -> None:
    with pytest.raises(ValueError) as error:
        acks.record_ack(name, version, path)  # type: ignore[arg-type]
    assert str(error.value) == acks.MSG_UNKNOWN
    assert not path.exists()


def test_error_text_never_echoes_the_input(path: Path) -> None:
    with pytest.raises(ValueError) as error:
        acks.record_ack("SECRET-sk-123", "VERSION-sk-456", path)
    assert "sk-123" not in str(error.value) and "sk-456" not in str(error.value)


def test_forget_removes_only_that_agent(path: Path) -> None:
    acks.record_ack("codex", acks.ACK_VERSIONS["codex"], path)
    acks.record_ack("gemini-cli", acks.ACK_VERSIONS["gemini-cli"], path)
    acks.forget_ack("codex", path)
    assert not acks.ack_ok("codex", path) and acks.ack_ok("gemini-cli", path)


def test_forget_with_no_file_or_no_entry_is_not_an_error(path: Path) -> None:
    acks.forget_ack("codex", path)
    assert not path.exists()
    acks.record_ack("gemini-cli", acks.ACK_VERSIONS["gemini-cli"], path)
    acks.forget_ack("codex", path)
    assert acks.ack_ok("gemini-cli", path)


@pytest.mark.parametrize("content", ["{not json", "[]", "null"])
def test_forget_fails_closed_on_unreadable_file(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True)
    path.write_text(content, encoding="utf-8")
    with pytest.raises(ValueError):
        acks.forget_ack("codex", path)
    assert path.read_text(encoding="utf-8") == content  # left as it was


def test_record_over_unreadable_file_replaces_it_and_loses_only_acks(path: Path) -> None:
    path.parent.mkdir(parents=True)
    path.write_text("{broken", encoding="utf-8")
    acks.record_ack("codex", acks.ACK_VERSIONS["codex"], path)
    assert acks.ack_ok("codex", path) and not acks.ack_ok("gemini-cli", path)


def test_nothing_touches_the_owner_folder(path: Path) -> None:
    assert acks.ACKS_PATH not in (path,)
    acks.record_ack("codex", acks.ACK_VERSIONS["codex"], path)
    assert path.is_relative_to(path.parents[1])


# ---- the helper operations: set and revoke --------------------------------------------------------------------------------------------


@pytest.fixture
def ops(tmp_path, monkeypatch):
    """The operations' files in a temporary folder."""
    from athena import connections, terminal_models

    files = {"acks": tmp_path / "agent_acks.json", "models": tmp_path / "models.json", "checks": tmp_path / "checks.json"}
    monkeypatch.setattr(connections, "ACKS_PATH", files["acks"])
    monkeypatch.setattr(terminal_models, "MODELS_PATH", files["models"])
    monkeypatch.setattr(terminal_models, "CHECKS_PATH", files["checks"])
    return files


def _op(capsys, name, *argv):
    from athena import terminal_models

    assert getattr(terminal_models, name)(list(argv)) == 0
    return json.loads(capsys.readouterr().out)


@pytest.mark.parametrize("argv", [
    [], ["codex"], ["codex", "codex-2000-01-01"], ["codex", "gemini-cli-2026-12-24"], ["claude-code", "codex-2026-12-24"],
    ["SECRETWORD", "codex-2026-12-24"], ["codex", "SECRETWORD"], ["codex", "codex-2026-12-24", "more"],
])
def test_ack_set_refuses_with_fixed_text(ops, capsys, argv):
    reply = _op(capsys, "agent_ack_set", *argv)
    assert reply["ok"] is False and reply["error"] == acks.MSG_UNKNOWN and "fault" not in reply
    assert "SECRETWORD" not in json.dumps(reply) and not ops["acks"].exists()


def test_ack_set_records_the_version_in_code(ops, capsys):
    assert _op(capsys, "agent_ack_set", "codex", acks.ACK_VERSIONS["codex"])["ok"] is True
    assert acks.ack_ok("codex", ops["acks"]) is True


def test_ack_set_that_cannot_be_written_is_a_store_fault(ops, capsys, monkeypatch):
    def broken(*args):
        raise OSError("disk full SECRETWORD")

    monkeypatch.setattr(store, "write_private", broken)
    reply = _op(capsys, "agent_ack_set", "codex", acks.ACK_VERSIONS["codex"])
    assert reply["ok"] is False and reply["fault"] == "store" and "SECRETWORD" not in json.dumps(reply)


@pytest.mark.parametrize("argv", [[], ["claude-code"], ["SECRETWORD"], ["codex", "more"]])
def test_ack_delete_refuses_with_fixed_text(ops, capsys, argv):
    reply = _op(capsys, "agent_ack_delete", *argv)
    assert reply["ok"] is False and reply["error"] and "SECRETWORD" not in json.dumps(reply)
    assert not ops["models"].exists()


def _everything_on(ops):
    """Both contained agents acknowledged, checked, switched on and picked."""
    for name in ("codex", "gemini-cli"):
        acks.record_ack(name, acks.ACK_VERSIONS[name], ops["acks"])
        store.record_check(name, f"C:/bin/{name}.exe", "1.0.0", ops["checks"], profile=profile_digest(name))
    picks = {"specialist": store.Pick("codex", "default", True), "judge": store.Pick("gemini-cli", "default", True),
             "chat": store.Pick("codex", "default", False)}
    store.save_settings(store.ModelSettings({"codex": True, "gemini-cli": True, "openai": False}, ("openai",), "codex", True, picks=picks), ops["models"])


def _checked(ops):
    return set(json.loads(ops["checks"].read_text(encoding="utf-8")))


def test_revoke_disables_forgets_check_clears_picks_ack_first(ops, capsys, monkeypatch):
    _everything_on(ops)
    order: list[str] = []

    def spy(module, name, label):
        real = getattr(module, name)
        monkeypatch.setattr(module, name, lambda *a, **k: (order.append(label), real(*a, **k))[1])

    spy(acks, "forget_ack", "ack")
    spy(store, "save_settings", "settings")
    spy(store, "forget_check", "check")
    reply = _op(capsys, "agent_ack_delete", "codex")
    assert reply["ok"] is True and reply["data"] == {"agent": "codex", "acknowledged": False, "picks_cleared": ["specialist", "chat"]}
    assert order == ["ack", "settings", "check"]
    assert not acks.ack_ok("codex", ops["acks"]) and acks.ack_ok("gemini-cli", ops["acks"])
    assert _checked(ops) == {"gemini-cli"}
    settings = store.load_settings(ops["models"])
    assert settings.enabled == {"codex": False, "gemini-cli": True, "openai": False} and settings.agent is None
    assert settings.picks == {"judge": store.Pick("gemini-cli", "default", True)}
    assert settings.order == ("openai",) and settings.judge_other_family is True


def test_revoke_keeps_the_ack_gone_when_the_settings_write_fails(ops, capsys, monkeypatch):
    _everything_on(ops)

    def broken(*args, **kwargs):
        raise OSError("disk full SECRETWORD")

    monkeypatch.setattr(store, "save_settings", broken)
    reply = _op(capsys, "agent_ack_delete", "codex")
    assert reply["ok"] is False and reply["fault"] == "store" and "SECRETWORD" not in json.dumps(reply)
    assert not acks.ack_ok("codex", ops["acks"])
    assert _checked(ops) == {"gemini-cli"}  # the later step still ran


@pytest.mark.parametrize("how", ["unreadable", "unwritable"])
def test_revoke_still_disables_when_the_ack_cannot_be_forgotten(ops, capsys, monkeypatch, how):
    _everything_on(ops)
    if how == "unreadable":
        ops["acks"].write_text("not json", encoding="utf-8")
    else:
        def broken(*args, **kwargs):
            raise OSError("disk full")

        monkeypatch.setattr(acks, "forget_ack", broken)
    reply = _op(capsys, "agent_ack_delete", "codex")
    assert reply["ok"] is False and reply["fault"] == "store"
    assert store.load_settings(ops["models"]).enabled["codex"] is False
    assert _checked(ops) == {"gemini-cli"}
    assert "specialist" not in store.load_settings(ops["models"]).picks


def test_revoke_with_nothing_to_undo_writes_no_settings(ops, capsys):
    assert _op(capsys, "agent_ack_delete", "codex")["ok"] is True
    assert not ops["models"].exists() and not ops["checks"].exists() and not ops["acks"].exists()
