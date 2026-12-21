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


@dataclass(frozen=True)
class Saved:
    name: str
    tree: dict | None
    description: str = ""
    source: str = ""
    form: dict = field(default_factory=dict)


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
        os.replace(temporary, path)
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
    for entry in raw.get("strategies", []):
        name = entry.get("name") if isinstance(entry, dict) else None
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= MAX_NAME:
            return None, f"a saved strategy has no usable name (1 to {MAX_NAME} characters)"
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
    if not 1 <= len(clean) <= MAX_NAME:
        raise ValueError(f"a strategy's name must be 1 to {MAX_NAME} characters")
    raw, problem = _document(path)
    if problem:
        raise ValueError(f"the saved strategies are not changed: {problem}")
    document: dict[str, Any] = raw if raw is not None else {"version": 1, "strategies": []}
    entries: list[Any] = list(document.get("strategies", []))
    at = next((i for i, entry in enumerate(entries) if entry["name"].strip().lower() == clean.lower()), None)
    if at is not None and not replace:
        raise ValueError(f"a strategy named {entries[at]['name']!r} is already saved; use replace to overwrite it")
    if at is None and len(entries) >= MAX_STRATEGIES:
        raise ValueError(f"at most {MAX_STRATEGIES} strategies can be saved")
    named = dataclasses.replace(strategy, name=clean)
    tree = to_dict(named)
    parse_strategy(tree)  # what is written is what the engine will read
    entry = {"name": clean, "form": {}, "tree": tree, "description": describe(named), "source": "agent"}
    if at is None:
        entries.append(entry)
    else:
        entries[at] = entry
    _write_text(path, json.dumps({**document, "strategies": entries}, indent=1))
    return _saved(entry)
