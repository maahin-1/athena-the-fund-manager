"""The chat's history, pending cards and settings, under ``.athena/chat/``. Only Python writes them.

One file of JSON lines per India day, ``pending.json`` for the cards that wait for a click, and ``settings.json``. Every
text is redacted before it is written, and each file is replaced in one step, readable by its owner only where the OS
has that. A file that cannot be used is reported by its name, never its content.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, fields, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal

from athena.agent.tools import redact
from athena.brokers.lock import exclusive
from athena.llm.envfile import PROJECT_ROOT

CHAT_DIR = PROJECT_ROOT / ".athena" / "chat"
PENDING_PATH = CHAT_DIR / "pending.json"
SETTINGS_PATH = CHAT_DIR / "settings.json"
TOOL_CACHE_FILE = "tool-cache.json"  # the tool cache (``athena.chat.toolcache``) is kept in this folder; ``clear`` deletes it
PENDING_TTL_SECONDS = 900
INDIA = timezone(timedelta(hours=5, minutes=30))  # Asia/Kolkata has no summer time, and Windows has no zone database
ROLES = ("user", "assistant", "tool", "card", "note")
KINDS = ("tool", "paper_order")
_DAY_FILE = re.compile(r"\d{4}-\d{2}-\d{2}\.(jsonl|[0-9a-f]+\.corrupt)")
_ACTION_ID = re.compile(r"[0-9a-f]{16}")
_NEVER_WRITTEN = frozenset(("token", "secret"))  # names whose values stay out of the day files
# A model key pasted before it is set up is not among the configured values ``redact`` hides, so the providers' own
# shapes are hidden too.
_KEY_SHAPE = re.compile(r"(?<![A-Za-z0-9_-])(?:sk-|nvapi-)[A-Za-z0-9_-]{20,}")
PAGE_TEXT_CHARS = 8000  # the longest text the page is given for one entry or reply, here and in the job's live answer
CUT_MARKER = "\n[cut: the rest is not shown]"


@dataclass(frozen=True)
class Entry:
    at: str  # ISO time with its offset
    role: Literal["user", "assistant", "tool", "card", "note"]
    text: str
    tool: str | None = None
    args: dict | None = None
    ok: bool | None = None
    card: dict | None = None
    disclaimer: bool = False
    private: bool = False  # it holds, or may repeat, what a broker tool returned: not sent once broker tools are off
    refused: bool = False  # a tool entry the chat refused to run (not offered, unknown arguments): its text stays, it is no passing failure


@dataclass(frozen=True)
class Pending:
    """A call that waits for a click. ``secret`` is a paper order token and is kept nowhere else."""

    id: str
    kind: Literal["tool", "paper_order"]
    tool: str
    args: dict
    steps_left: int
    created_at: str
    secret: str | None = None


@dataclass(frozen=True)
class ChatSettings:
    broker_tools: bool = False
    allow_free_private: bool = False
    always_use_model: bool = False  # off: a plain price question is answered from one quote call with no model


# --- the files. Everything that touches the disk goes through these, so the tests can fence off the owner's folder ---


def _read_text(path: Path) -> str | None:
    """The file's text, None when there is none. Raises ``ValueError``, without the content, when it cannot be read."""
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError):
        pass  # raised below, outside the handler: a decode error keeps the bytes it failed on
    raise ValueError(f"{path.name} cannot be read")


def _write_text(path: Path, text: str) -> None:
    """Replace ``path`` in one step, as ``athena.llm.store`` writes its files."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=f"{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)  # already gone when the replace succeeded


def _files(root: Path) -> list[Path]:
    return sorted(root.iterdir()) if root.is_dir() else []


def _remove(path: Path) -> None:
    path.unlink(missing_ok=True)


def _set_aside(path: Path) -> None:
    os.replace(path, path.with_name(f"{path.stem}.{os.urandom(4).hex()}.corrupt"))


@contextmanager
def _locked(root: Path) -> Iterator[None]:
    """One process at a time reads and rewrites a file of ``root``."""
    with exclusive(root / "chat.lock"):
        yield


# --- the day files ---


def _when(text: str) -> datetime:
    moment = datetime.fromisoformat(text)
    if moment.tzinfo is None:
        raise ValueError("a time needs its offset")
    return moment


def _day_path(root: Path, moment: datetime) -> Path:
    return root / f"{moment.astimezone(INDIA):%Y-%m-%d}.jsonl"


def _entry(line: str) -> Entry:
    data = json.loads(line)
    if not isinstance(data, dict) or not set(data) <= {field.name for field in fields(Entry)}:
        raise ValueError("not an entry")
    entry = Entry(**data)
    if not (
        isinstance(entry.at, str) and isinstance(entry.text, str) and entry.role in ROLES
        and isinstance(entry.tool, str | None) and isinstance(entry.args, dict | None)
        and isinstance(entry.ok, bool | None) and isinstance(entry.card, dict | None) and isinstance(entry.disclaimer, bool)
        and isinstance(entry.private, bool) and isinstance(entry.refused, bool)
    ):
        raise ValueError("not an entry")
    return entry


def _day(path: Path) -> list[Entry]:
    """The entries of a day file. Raises ``ValueError``, without the content, for one that cannot be used."""
    text = _read_text(path)
    try:
        return [] if text is None else [_entry(line) for line in text.split("\n") if line.strip()]
    except (ValueError, TypeError, RecursionError):
        pass
    raise ValueError(f"{path.name} cannot be read")


def _clean(value: Any) -> Any:
    """``value`` with every text redacted and no token or secret."""
    if isinstance(value, str):
        return _KEY_SHAPE.sub("<redacted>", redact(value))
    if isinstance(value, dict):
        return {redact(str(k)): _clean(v) for k, v in value.items() if str(k).lower() not in _NEVER_WRITTEN}
    if isinstance(value, list | tuple):
        return [_clean(item) for item in value]
    return value


def cleaned_value(value: Any) -> Any:
    """``value`` as the history keeps it (redacted, no key shape, no token or secret): the live answer is cleaned the same way."""
    return _clean(value)


def cut(text: str, chars: int = PAGE_TEXT_CHARS, escaped: int | None = None) -> str:
    """``text`` cut to ``chars`` characters and, when ``escaped`` is given, to that many bytes as ASCII JSON text (a character
    outside the basic plane takes 12). A cut text ends with ``CUT_MARKER``, so the page can say so."""
    used, end = 0, 0
    for end, char in enumerate(text[:chars]):
        used += len(json.dumps(char)) - 2
        if escaped is not None and used > escaped:
            break
    else:
        end = min(len(text), chars)
        if end == len(text):
            return text
    return text[:end] + CUT_MARKER


def cleaned(entry: Entry) -> Entry:
    """``entry`` as it may be kept and shown: every text redacted, no token or secret."""
    return replace(entry, **{name: _clean(getattr(entry, name)) for name in ("text", "tool", "args", "card")})


def append(entry: Entry, root: Path = CHAT_DIR) -> None:
    """Add ``entry`` to the file of its India day. A file that cannot be used is renamed aside and a new one started."""
    path = _day_path(root, _when(entry.at))
    line = json.dumps(asdict(cleaned(entry)), default=str)
    with _locked(root):
        try:
            _day(path)
        except ValueError:
            _set_aside(path)
        _write_text(path, (_read_text(path) or "") + line + "\n")


def today(root: Path = CHAT_DIR, now: datetime | None = None) -> tuple[list[Entry], str]:
    """Today's entries and, when the file cannot be used, what is wrong (and no entry)."""
    path = _day_path(root, now or datetime.now(timezone.utc))
    try:
        return _day(path), ""
    except ValueError:
        return [], f"today's chat file {path.name} cannot be read, so the chat starts empty"


def clear(root: Path = CHAT_DIR) -> int:
    """Delete the day files, the pending cards and the tool cache; how many files that was. The settings stay."""
    with _locked(root):
        found = [path for path in _files(root)
                 if path.name in (PENDING_PATH.name, TOOL_CACHE_FILE) or _DAY_FILE.fullmatch(path.name)]
        for path in found:
            _remove(path)
    return len(found)


# --- the cards that wait ---


def _object(path: Path) -> dict[str, Any]:
    """The JSON object in ``path``; empty when there is no file. Raises ``ValueError``, without the content."""
    text = _read_text(path)
    if text is None:
        return {}
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        data = None
    if not isinstance(data, dict):
        raise ValueError(f"{path.name} cannot be read as a JSON object")
    return data


def _cards(path: Path) -> dict[str, Pending]:
    """The pending cards that can be used; a damaged file or record holds none."""
    try:
        data = _object(path)
    except ValueError:
        return {}
    found = {}
    for key, record in data.items():
        try:
            card = Pending(**record)
            _when(card.created_at)
        except (ValueError, TypeError):
            continue
        if (card.id == key and card.kind in KINDS and isinstance(card.tool, str) and isinstance(card.args, dict)
                and type(card.steps_left) is int and isinstance(card.secret, str | None)):
            found[key] = card
    return found


def _expired(card: Pending, now: datetime) -> bool:
    return abs((now - _when(card.created_at)).total_seconds()) > PENDING_TTL_SECONDS  # a time far ahead was not written by us


def _write_cards(path: Path, cards: dict[str, Pending]) -> None:
    _write_text(path, json.dumps({key: asdict(card) for key, card in cards.items()}))


def open_cards(root: Path = CHAT_DIR, now: datetime | None = None) -> set[str]:
    """The ids of the cards that still wait for a click: in ``pending.json`` and not expired."""
    when = now or datetime.now(timezone.utc)
    with _locked(root):
        return {key for key, card in _cards(root / PENDING_PATH.name).items() if not _expired(card, when)}


def save_pending(p: Pending, root: Path = CHAT_DIR) -> None:
    """Keep ``p`` until it is taken or expires. Its arguments are kept as they are, since they are what a click runs."""
    if not _ACTION_ID.fullmatch(p.id):
        raise ValueError("a card id is 16 lowercase hex characters")
    path = root / PENDING_PATH.name
    with _locked(root):
        kept = {key: card for key, card in _cards(path).items() if not _expired(card, _when(p.created_at))}
        _write_cards(path, {**kept, p.id: p})


def take_pending(action_id: str, root: Path = CHAT_DIR, now: datetime | None = None) -> Pending | None:
    """The card ``action_id``, removed so that it runs once; None when there is none or it has expired."""
    if not _ACTION_ID.fullmatch(action_id):
        return None
    path = root / PENDING_PATH.name
    with _locked(root):
        cards = _cards(path)
        card = cards.pop(action_id, None)
        if card is None:
            return None
        _write_cards(path, cards)  # before it is returned: when this fails, nothing is run
    return None if _expired(card, now or datetime.now(timezone.utc)) else card


# --- the settings ---


def load_chat_settings(path: Path = SETTINGS_PATH) -> tuple[ChatSettings, str]:
    """The saved settings and, when the file cannot be used, what is wrong (and the defaults, broker tools off)."""
    try:
        data = _object(path)
    except ValueError as error:
        return ChatSettings(), f"{error}; using the defaults"
    values = [data.get(field.name, False) for field in fields(ChatSettings)]
    if not all(isinstance(value, bool) for value in values):
        return ChatSettings(), f"{path.name} holds a setting of the wrong type; using the defaults"
    return ChatSettings(*values), ""


def save_chat_settings(s: ChatSettings, path: Path = SETTINGS_PATH) -> None:
    _write_text(path, json.dumps(asdict(s), indent=2))
