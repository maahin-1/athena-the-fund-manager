"""One chat turn as a program: ``python -m athena.chat.job``.

It reads one JSON object from standard input, ``{"kind": "message", "text": ...}`` or ``{"kind": "confirm", "action": ...,
"decision": "run" | "dismiss"}``, and writes JSON lines to standard output: a ``step`` event for each model call, then exactly
one ``done`` or ``failed`` line. It exits 0 either way. Whatever a library prints goes to standard error (the terminal
discards it), and a failure is reported in fixed words, never with the text of an exception, which may hold a key.

Only the standard library is imported at the top: descriptor 1 is taken over (``protocol_stream``) before any athena module,
and so any library, is imported, so that nothing one of them prints at import can reach the protocol.
"""
from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import IO, TYPE_CHECKING, Any

if TYPE_CHECKING:
    from athena.chat import loop

MAX_REQUEST_BYTES = 64 * 1024
MESSAGE_CHARS = 4000  # as ``protocol.MESSAGE_CHARS``, which is not imported here
REPLY_CHARS = 8000  # as ``history.PAGE_TEXT_CHARS`` (a test keeps them equal): the page's limit for a reply, live or from the history
REPLY_ESCAPED = 40_000  # and a reply is cut to this many bytes of ASCII JSON, so the done line stays under the 64 KiB the terminal reads
CARD_LINES = 20
LINE_CHARS = 500
LINE_ESCAPED = 2000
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
        if isinstance(text, str) and text.strip() and "\x00" not in text and len(text.strip()) <= MESSAGE_CHARS:
            return "message", {"text": text}
    elif data.keys() == {"kind", "action", "decision"} and data["kind"] == "confirm":
        action, decision = data["action"], data["decision"]
        if isinstance(action, str) and _ACTION.fullmatch(action) and decision in ("run", "dismiss"):
            return "confirm", {"action": action, "decision": decision}
    return None


def page_card(card: loop.Card | None) -> dict | None:
    """What the page needs of a card: never the tool or its arguments; at most 20 lines, each cut by its encoded length."""
    from athena.chat import history

    if card is None:
        return None
    lines = [history.cut(line, LINE_CHARS, LINE_ESCAPED) for line in card.lines[:CARD_LINES]]
    return {"id": card.id, "kind": card.kind, "title": history.cut(card.title, LINE_CHARS, LINE_ESCAPED), "lines": lines}


def run(raw: str, emit: Emit, root: Path | None = None, settings_path: Path | None = None) -> None:
    """Run the request in ``raw``; every outcome is one ``done`` or ``failed`` event."""
    request = request_of(raw)
    if request is None:
        emit({"event": "failed", "error": BAD_REQUEST})
        return
    kind, fields = request
    try:
        from athena.agent import t_research, tools
        from athena.chat import history, loop
        from athena.chat.toolcache import FILE_NAME, ToolCache
        from athena.llm import families

        root, settings_path = root or history.CHAT_DIR, settings_path or history.SETTINGS_PATH
        settings, _problem = history.load_chat_settings(settings_path)  # a file that cannot be used reads as the defaults
        options: dict[str, Any] = {"llm": loop.chat_llm(settings), "call": tools.call, "settings": settings, "root": root,
                                   "emit": lambda event: emit({"event": "step", **event}), "now": lambda: datetime.now(timezone.utc),
                                   "cache": ToolCache(root / FILE_NAME)}
        if kind == "message":  # looked up at the call, so a test (or a changed resolver) is seen
            result = loop.run_message(fields["text"], **options, fast_path=not settings.always_use_model,
                                      resolve=lambda name: t_research.resolve_symbol(name))
        else:
            result = loop.run_confirmed(fields["action"], fields["decision"], **options)
    except Exception as error:  # noqa: BLE001 - the turn's outcome is a line, never a traceback with a key in it
        print(f"chat job: {type(error).__name__}", file=sys.stderr)
        known = isinstance(error, OSError) or type(error).__name__ == "LockTimeout"
        emit({"event": "failed", "error": NOT_KEPT if known else FAILED})
        return
    reply = None if result.reply is None else history.cut(history.cleaned_value(_text(tools.redact(result.reply))), REPLY_CHARS, REPLY_ESCAPED)
    model = families.badge_dict(families.describe(result.source)) if result.source else None
    emit({"event": "done", "reply": reply, "card": page_card(result.card), "disclaimer": result.disclaimer, "steps": result.steps,
          "route": result.route, "model": model})


def protocol_stream() -> IO[str]:
    """The real standard output, kept for the protocol; descriptor 1 then points at standard error, so that a library, a
    tool or a program it starts cannot write into the protocol."""
    stream = os.fdopen(os.dup(1), "w", encoding="ascii", newline="\n")
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    return stream


def main(argv: list[str] | None = None, *, stdin: IO[str] | None = None, stdout: IO[str] | None = None,
         root: Path | None = None, settings_path: Path | None = None) -> int:
    if stdout is None:
        stdout = protocol_stream()
    if stdin is None:
        raw = sys.stdin.buffer.read(MAX_REQUEST_BYTES + 1).decode("utf-8", "replace")
    else:
        raw = stdin.read(MAX_REQUEST_BYTES + 1)
    from athena.agent import paths
    from athena.chat import history

    paths.enter_root()
    finished = False

    def emit(event: dict) -> None:
        nonlocal finished
        if finished:
            return
        finished = event.get("event") in ("done", "failed")
        stdout.write(json.dumps(_sound(history.cleaned_value(event)), default=str) + "\n")  # ASCII only: json.dumps escapes the rest
        stdout.flush()

    if len(raw) > MAX_REQUEST_BYTES:
        emit({"event": "failed", "error": BAD_REQUEST})
        return 0
    run(raw, emit, root, settings_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(stdout=protocol_stream()))  # the first thing: before anything else is imported
