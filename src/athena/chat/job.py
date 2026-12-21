"""One chat turn as a program: ``python -m athena.chat.job``.

It reads one JSON object from standard input, ``{"kind": "message", "text": ...}`` or ``{"kind": "confirm", "action": ...,
"decision": "run" | "dismiss"}``, and writes JSON lines to standard output: a ``step`` event for each model call, then exactly
one ``done`` or ``failed`` line. It exits 0 either way. Whatever a library prints goes to standard error (the terminal
discards it), and a failure is reported in fixed words, never with the text of an exception, which may hold a key.
"""
from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import IO, Any

from athena.agent import paths, tools
from athena.chat import history, loop, protocol
from athena.chat.history import CHAT_DIR, SETTINGS_PATH

MAX_REQUEST_BYTES = 64 * 1024
REPLY_CHARS = 8000  # keeps the done line (plain ASCII, up to 6 bytes a character) under the 64 KiB the terminal reads
BAD_REQUEST = "the chat could not read the request"
NOT_KEPT = "the chat could not read or write its history; check that .athena can be written"
FAILED = "the chat turn failed"
_ACTION = re.compile(r"[0-9a-f]{16}")
Emit = Callable[[dict], None]


def _text(value: str) -> str:
    """``value`` as text that is always valid UTF-8 (a lone surrogate from a model's escape is not)."""
    return value.encode("utf-8", "replace").decode("utf-8")


def _sound(value: Any) -> Any:
    if isinstance(value, str):
        return _text(value)
    if isinstance(value, dict):
        return {key: _sound(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_sound(item) for item in value]
    return value


def request_of(raw: str) -> tuple[str, dict] | None:
    """The request in ``raw`` as ``(kind, fields)``; None when it is not one."""
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, dict):
        return None
    if data.keys() == {"kind", "text"} and data["kind"] == "message":
        text = data["text"]
        if isinstance(text, str) and text.strip() and "\x00" not in text and len(text.strip()) <= protocol.MESSAGE_CHARS:
            return "message", {"text": text}
    elif data.keys() == {"kind", "action", "decision"} and data["kind"] == "confirm":
        action, decision = data["action"], data["decision"]
        if isinstance(action, str) and _ACTION.fullmatch(action) and decision in ("run", "dismiss"):
            return "confirm", {"action": action, "decision": decision}
    return None


def page_card(card: loop.Card | None) -> dict | None:
    """What the page needs of a card: never the tool or its arguments."""
    return None if card is None else {"id": card.id, "kind": card.kind, "title": card.title, "lines": list(card.lines)}


def run(raw: str, emit: Emit, root: Path = CHAT_DIR, settings_path: Path = SETTINGS_PATH) -> None:
    """Run the request in ``raw``; every outcome is one ``done`` or ``failed`` event."""
    request = request_of(raw)
    if request is None:
        emit({"event": "failed", "error": BAD_REQUEST})
        return
    kind, fields = request
    try:
        settings, _problem = history.load_chat_settings(settings_path)  # a file that cannot be used reads as the defaults
        options: dict[str, Any] = {"llm": loop.chat_llm(settings), "call": tools.call, "settings": settings, "root": root,
                                   "emit": lambda event: emit({"event": "step", **event}), "now": lambda: datetime.now(timezone.utc)}
        if kind == "message":
            result = loop.run_message(fields["text"], **options)
        else:
            result = loop.run_confirmed(fields["action"], fields["decision"], **options)
    except Exception as error:  # noqa: BLE001 - the turn's outcome is a line, never a traceback with a key in it
        print(f"chat job: {type(error).__name__}", file=sys.stderr)
        known = isinstance(error, OSError) or type(error).__name__ == "LockTimeout"
        emit({"event": "failed", "error": NOT_KEPT if known else FAILED})
        return
    reply = None if result.reply is None else _text(tools.redact(result.reply))[:REPLY_CHARS]
    emit({"event": "done", "reply": reply, "card": page_card(result.card), "disclaimer": result.disclaimer, "steps": result.steps})


def protocol_stream() -> IO[str]:
    """The real standard output, kept for the protocol; descriptor 1 then points at standard error, so that a library, a
    tool or a program it starts cannot write into the protocol."""
    stream = os.fdopen(os.dup(1), "w", encoding="ascii", newline="\n")
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    return stream


def main(argv: list[str] | None = None, *, stdin: IO[str] | None = None, stdout: IO[str] | None = None,
         root: Path = CHAT_DIR, settings_path: Path = SETTINGS_PATH) -> int:
    if stdout is None:
        stdout = protocol_stream()
    if stdin is None:
        raw = sys.stdin.buffer.read(MAX_REQUEST_BYTES + 1).decode("utf-8", "replace")
    else:
        raw = stdin.read(MAX_REQUEST_BYTES + 1)
    paths.enter_root()
    finished = False

    def emit(event: dict) -> None:
        nonlocal finished
        if finished:
            return
        finished = event.get("event") in ("done", "failed")
        stdout.write(json.dumps(_sound(event), default=str) + "\n")  # ASCII only: json.dumps escapes the rest
        stdout.flush()

    if len(raw) > MAX_REQUEST_BYTES:
        emit({"event": "failed", "error": BAD_REQUEST})
        return 0
    run(raw, emit, root, settings_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
