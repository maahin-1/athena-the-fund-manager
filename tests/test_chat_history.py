"""The chat's history, pending cards and settings. Temporary folders only."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from athena.agent import tools
from athena.chat import history
from athena.chat.history import ChatSettings, Entry, Pending

IST = timezone(timedelta(hours=5, minutes=30))
NOW = datetime(2026, 12, 21, 10, 0, tzinfo=IST)


@pytest.fixture
def root(tmp_path):
    return tmp_path / "chat"


def entry(text="hello", role="user", at=NOW, **fields):
    return Entry(at=at.isoformat(), role=role, text=text, **fields)


def card(action="0123456789abcdef", at=NOW, **fields):
    return Pending(**{"id": action, "kind": "tool", "tool": "analyse", "args": {"symbol": "SBIN"}, "steps_left": 5,
                      "created_at": at.isoformat(), **fields})


def written(root):
    return "".join(path.read_text(encoding="utf-8") for path in root.glob("*.jsonl"))


def test_entries_round_trip_by_india_day(root):
    late = datetime(2026, 12, 20, 23, 30, tzinfo=timezone.utc)  # 05:00 the next morning in India
    first = entry("first", at=late, args={"symbol": "SBIN"}, tool="research", ok=True, disclaimer=True, refused=True)
    second = entry("second", role="card", at=late, card={"id": "a", "lines": ["x"]})
    history.append(first, root)
    history.append(second, root)

    assert (root / "2026-12-21.jsonl").is_file() and not (root / "2026-12-20.jsonl").exists()
    assert history.today(root, datetime(2026, 12, 21, 1, 0, tzinfo=timezone.utc)) == ([first, second], "")
    assert history.today(root, datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)) == ([], "")


@pytest.mark.parametrize(
    "content",
    [b"{not json SENSITIVE\n", b'["SENSITIVE"]\n', b'{"at": 1, "role": "user", "text": "SENSITIVE"}\n',
     b'{"at": "x", "role": "system", "text": "SENSITIVE"}\n', b"\xff\xfeSENSITIVE"],
)
def test_a_corrupt_day_file_reads_as_empty_with_a_problem_and_no_content(root, content):
    root.mkdir()
    (root / "2026-12-21.jsonl").write_bytes(content)

    entries, problem = history.today(root, NOW)

    assert entries == [] and "2026-12-21.jsonl" in problem and "SENSITIVE" not in problem


def test_a_message_after_a_corrupt_file_starts_a_new_one(root):
    root.mkdir()
    (root / "2026-12-21.jsonl").write_text("{broken", encoding="utf-8")

    history.append(entry("after"), root)

    assert history.today(root, NOW) == ([entry("after")], "")
    assert [path.read_text(encoding="utf-8") for path in root.glob("*.corrupt")] == ["{broken"]
    assert history.clear(root) == 2 and list(root.glob("2026-*")) == []


def test_clear_removes_the_day_files_and_pending(root):
    history.append(entry(), root)
    history.append(entry(at=NOW - timedelta(days=1)), root)
    history.save_pending(card(), root)
    history.save_chat_settings(ChatSettings(broker_tools=True), root / "settings.json")

    assert history.clear(root) == 3
    assert sorted(path.name for path in root.iterdir()) == ["settings.json"]
    assert history.clear(root) == 0
    assert history.clear(root / "never-made") == 0


def test_clear_removes_the_tool_cache(root):
    from athena.chat import toolcache

    history.append(entry(), root)
    (root / toolcache.FILE_NAME).write_text('{"entries": []}', encoding="utf-8")

    assert history.clear(root) == 2
    assert not (root / toolcache.FILE_NAME).exists()


def test_a_pending_card_is_taken_once_and_expires(root):
    history.save_pending(card(), root)
    history.save_pending(card("aaaaaaaaaaaaaaaa", kind="paper_order", secret="token-1"), root)

    assert history.take_pending("0123456789abcdef", root, NOW) == card()
    assert history.take_pending("0123456789abcdef", root, NOW) is None
    later = NOW + timedelta(seconds=history.PENDING_TTL_SECONDS + 1)
    assert history.take_pending("aaaaaaaaaaaaaaaa", root, later) is None
    assert "token-1" not in (root / "pending.json").read_text(encoding="utf-8")  # an expired one is removed, not kept
    for bad in ("", "nope", "0123456789ABCDEF", "../../x"):
        assert history.take_pending(bad, root, NOW) is None
    with pytest.raises(ValueError):
        history.save_pending(card("not-an-id"), root)


def test_an_expired_card_is_dropped_when_another_is_saved(root):
    history.save_pending(card(kind="paper_order", secret="token-old"), root)
    history.save_pending(card("aaaaaaaaaaaaaaaa", at=NOW + timedelta(hours=1)), root)

    assert "token-old" not in (root / "pending.json").read_text(encoding="utf-8")


def test_a_corrupt_pending_file_holds_no_card(root):
    root.mkdir()
    (root / "pending.json").write_text("{broken", encoding="utf-8")

    assert history.take_pending("0123456789abcdef", root, NOW) is None
    history.save_pending(card(), root)
    assert history.take_pending("0123456789abcdef", root, NOW) == card()


def test_a_secret_is_never_written_to_the_day_file(root):
    history.append(
        entry(role="tool", tool="trade_preview", args={"token": "PAPERTOKEN123", "symbol": "SBIN", "more": [{"Secret": "PAPERTOKEN456"}]},
              card={"id": "a", "secret": "PAPERTOKEN789"}),
        root,
    )

    assert "PAPERTOKEN" not in written(root)
    assert history.today(root, NOW)[0][0].args == {"symbol": "SBIN", "more": [{}]}


def test_written_text_is_redacted(root, monkeypatch):
    monkeypatch.setattr(tools, "read_setting", lambda name, *args, **kwargs: "configured-key-value-1234" if name == "NVIDIA_API_KEY" else "")
    tools.reset_secret_cache()
    history.append(
        entry("my key is configured-key-value-1234 and api_key=abcdefgh99", args={"reason": ["configured-key-value-1234"]},
              card={"lines": ["Bearer zzzzzzzzzzzz"]}),
        root,
    )

    text = written(root)
    assert "configured-key-value" not in text and "abcdefgh99" not in text and "zzzzzzzzzzzz" not in text
    assert "<redacted>" in text


def test_chat_settings_default_to_broker_tools_off(root):
    path = root / "settings.json"
    assert history.load_chat_settings(path) == (ChatSettings(False, False), "")
    history.save_chat_settings(ChatSettings(broker_tools=True), path)
    assert history.load_chat_settings(path) == (ChatSettings(True, False), "")
    assert list(root.glob("*.tmp")) == []
    for bad in ("{broken", json.dumps({"broker_tools": "yes"}), "[]"):
        path.write_text(bad, encoding="utf-8")
        settings, problem = history.load_chat_settings(path)
        assert settings == ChatSettings() and "settings.json" in problem and bad not in problem


def test_always_use_model_defaults_off_and_round_trips(root):
    path = root / "settings.json"
    assert ChatSettings().always_use_model is False and history.load_chat_settings(path)[0].always_use_model is False
    history.save_chat_settings(ChatSettings(always_use_model=True), path)
    assert history.load_chat_settings(path) == (ChatSettings(False, False, True), "")
    path.write_text(json.dumps({"broker_tools": True}), encoding="utf-8")  # a file from before the setting existed
    assert history.load_chat_settings(path) == (ChatSettings(True, False, False), "")
    path.write_text(json.dumps({"always_use_model": "yes"}), encoding="utf-8")
    assert history.load_chat_settings(path)[0] == ChatSettings() and "wrong type" in history.load_chat_settings(path)[1]


def test_tests_cannot_write_the_owners_chat_folder():
    assert history.today(now=NOW) == ([], "")
    assert history.load_chat_settings() == (ChatSettings(), "")
    for write in (
        lambda: history.append(entry()),
        lambda: history.save_pending(card()),
        lambda: history.take_pending("0123456789abcdef"),
        lambda: history.save_chat_settings(ChatSettings(broker_tools=True)),
        history.clear,
    ):
        with pytest.raises(AssertionError, match="owner's chat"):
            write()
