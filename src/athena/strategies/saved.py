"""The saved strategies, one document shared by the dashboard's strategy builder and the agents.

The document is the one the terminal's lists store keeps (``/api/strategies``): ``{"version": 1, "strategies": [...]}``, each entry a
``name``, the ``form`` as it was typed in the panel, and (since agents save too) the ``tree`` the engine reads, a ``description`` and
the ``source`` (``panel`` or ``agent``). An entry saved by an old panel has no tree: it cannot run until it is opened and saved once
there. This module keeps every other entry and every field it does not know exactly as it read them, writes through a temporary file
and a rename, and never puts the content of a damaged file into a message.
"""
from __future__ import annotations

import contextlib
import json
import os
import time
import dataclasses
from dataclasses import dataclass, field
from collections.abc import Callable
from pathlib import Path
from typing import Any

from athena.agent import paths
from athena.strategies.describe import describe
from athena.strategies.model import Strategy
from athena.strategies.parse import parse_strategy, to_dict

SAVED_PATH = paths.ROOT / ".athena" / "terminal" / "lists" / "strategies.json"  # the Rust lists store's default
MAX_STRATEGIES = 50
MAX_NAME = 60
MAX_BYTES = 2_000_000  # a document larger than this is not read
MAX_DESCRIPTION = 2000  # UTF-16 units, as the panel counts
MAX_TREE_BYTES = 20_000  # the backtest route's limit for one tree (UTF-8 bytes of its compact JSON)
MAX_DOCUMENT_BYTES = 200 * 1024  # the terminal's lists store refuses a larger document, so the panel could never save again


@dataclass(frozen=True)
class Saved:
    name: str
    tree: dict | None
    description: str = ""
    source: str = ""
    form: dict = field(default_factory=dict)


def _units(text: str) -> int:
    """The length the panel (JavaScript) sees: UTF-16 code units."""
    return len(text.encode("utf-16-le")) // 2


def name_ok(name: str) -> bool:
    """The one rule for a saved strategy's name, the same in the panel and in the terminal's route: 1 to 60 letters, digits, spaces, ``_`` and ``-``
    (60 UTF-16 units, no leading or trailing space). The table in ``terminal/web/test/fixtures/strategy-names.json`` is tested in all three places."""
    return (
        isinstance(name, str) and name == name.strip() and 1 <= len(name) <= MAX_NAME and _units(name) <= MAX_NAME
        and all(char.isalnum() or char in " _-" for char in name)
    )


def _cut_description(text: str) -> str:
    if _units(text) <= MAX_DESCRIPTION:
        return text
    kept = text
    while _units(kept) > MAX_DESCRIPTION - 1:
        kept = kept[: max(0, len(kept) - max(1, _units(kept) - (MAX_DESCRIPTION - 1)))]
    return kept.rstrip() + "\u2026"


def _compact(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def _read_text(path: Path) -> str | None:
    """The file's text; None when there is no file."""
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read(MAX_BYTES + 1)
    except FileNotFoundError:
        return None


def _write_text(path: Path, text: str) -> None:
    """Write through a temporary file in the same folder and a rename, so a reader never sees half a document."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + f".{os.getpid()}.tmp")
    try:
        with open(temporary, "w", encoding="utf-8") as handle:
            handle.write(text)
        for attempt in range(5):  # on Windows a scanner or the terminal reading the file can hold it for a moment
            try:
                os.replace(temporary, path)
                break
            except PermissionError:
                if attempt == 4:
                    raise
                time.sleep(0.05 * (attempt + 1))
    finally:
        with contextlib.suppress(OSError):
            temporary.unlink()


def _document(path: Path) -> tuple[dict | None, str]:
    """The document as read (``None`` for no file) and a problem sentence, empty when it reads well. The sentence never quotes the file."""
    try:
        text = _read_text(path)
    except (OSError, ValueError):
        return None, "the saved strategies file could not be read"
    if text is None:
        return None, ""
    if len(text) > MAX_BYTES:
        return None, "the saved strategies file is too large to read"
    try:
        raw = json.loads(text)
    except (ValueError, RecursionError):
        return None, "the saved strategies file is not valid JSON"
    if not isinstance(raw, dict) or raw.get("version") != 1 or not isinstance(raw.get("strategies", []), list):
        return None, "the saved strategies file is not a version 1 strategies document"
    seen: set[str] = set()
    for entry in raw.get("strategies", []):
        name = entry.get("name") if isinstance(entry, dict) else None
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= MAX_NAME:
            return None, f"a saved strategy has no usable name (1 to {MAX_NAME} characters)"
        if name.strip().lower() in seen:  # the panel refuses such a document and would start empty
            return None, "the saved strategies file uses a name twice"
        seen.add(name.strip().lower())
    return raw, ""


def _saved(entry: dict) -> Saved:
    tree, form = entry.get("tree"), entry.get("form")
    description, source = entry.get("description"), entry.get("source")
    return Saved(
        entry["name"].strip(),
        tree if isinstance(tree, dict) else None,
        description if isinstance(description, str) else "",
        source if isinstance(source, str) else "",
        form if isinstance(form, dict) else {},
    )


def load_saved(path: Path = SAVED_PATH) -> tuple[list[Saved], str]:
    """The saved strategies and a problem sentence (empty when fine). A damaged file reads as no strategies with a problem and never its content."""
    raw, problem = _document(path)
    if raw is None:
        return [], problem
    return [_saved(entry) for entry in raw.get("strategies", [])], ""


def _find(entries: list[Saved], name: str) -> Saved | None:
    wanted = name.strip().lower()
    return next((entry for entry in entries if entry.name.lower() == wanted), None)


def saved_strategy(name: str, path: Path = SAVED_PATH) -> Strategy:
    """The strategy saved under this name (any case), or a ValueError that says why it cannot run."""
    entries, problem = load_saved(path)
    if problem:
        raise ValueError(f"saved strategies are not available: {problem}")
    entry = _find(entries, name) if isinstance(name, str) else None
    if entry is None:
        known = ", ".join(item.name for item in entries[:20]) or "none saved yet"
        raise ValueError(f"no saved strategy is named {str(name)[:MAX_NAME]!r} (saved: {known})")
    if entry.tree is None:
        raise ValueError(f"the saved strategy {entry.name!r} was saved without a strategy tree: open it in the panel and save it once, then it can run here")
    return parse_strategy(entry.tree)


def lookup() -> Callable[[str], Strategy]:
    """What a backtest request uses to turn a saved name into its strategy (the shared document, read when asked)."""
    return lambda name: saved_strategy(name, SAVED_PATH)


def save_saved(name: str, strategy: Strategy, replace: bool = False, path: Path = SAVED_PATH) -> Saved:
    """Save a strategy under a name; the entries and fields already in the document stay as they were.

    A taken name (any case) is refused unless ``replace``; so are a bad name, more than ``MAX_STRATEGIES`` and a document that cannot be read
    (it is never overwritten).
    """
    clean = name.strip() if isinstance(name, str) else ""
    if not name_ok(clean):
        raise ValueError(f"a strategy's name must be 1 to {MAX_NAME} letters, digits, spaces, _ or - (the dashboard and the terminal take no other)")
    raw, problem = _document(path)
    if problem:
        raise ValueError(f"the saved strategies are not changed: {problem}")
    document: dict[str, Any] = raw if raw is not None else {"version": 1, "strategies": []}
    entries: list[Any] = list(document.get("strategies", []))
    at = next((i for i, entry in enumerate(entries) if entry["name"].strip().lower() == clean.lower()), None)
    if at is not None and not replace:
        raise ValueError(f"a strategy named {entries[at]['name']!r} is already saved; use replace to overwrite it")
    if at is not None and (entries[at].get("source") != "agent"):
        raise ValueError(f"{entries[at]['name']!r} was saved in the dashboard panel and replacing it would erase the formulas typed there: save this one under a new name")
    if at is None and len(entries) >= MAX_STRATEGIES:
        raise ValueError(f"at most {MAX_STRATEGIES} strategies can be saved")
    named = dataclasses.replace(strategy, name=clean)
    tree = to_dict(named)
    parse_strategy(tree)  # what is written is what the engine will read
    if len(_compact(tree).encode("utf-8")) > MAX_TREE_BYTES:
        raise ValueError(f"the strategy is larger than the dashboard can keep ({MAX_TREE_BYTES} bytes)")
    entry = {"name": clean, "form": {}, "tree": tree, "description": _cut_description(describe(named)), "source": "agent"}
    if at is None:
        entries.append(entry)
    else:
        entries[at] = entry
    document = {**document, "strategies": entries}
    if len(_compact(document).encode("utf-8")) > MAX_DOCUMENT_BYTES:  # the terminal would refuse the panel's next save
        raise ValueError(f"the saved strategies would be larger than the dashboard can keep ({MAX_DOCUMENT_BYTES // 1024} KiB): delete one first")
    try:
        _write_text(path, json.dumps(document, indent=1))
    except OSError:  # its text names the folder
        raise ValueError("the saved strategies could not be written") from None
    return _saved(entry)
