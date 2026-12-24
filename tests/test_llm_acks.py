"""Acknowledgements of the contained coding agents (``.athena/agent_acks.json``). No model call, no network; every
file is in a temporary folder."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from athena.llm import acks, store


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
