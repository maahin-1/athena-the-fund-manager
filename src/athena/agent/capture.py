"""Run an existing CLI ``main`` and keep what it prints instead of showing it."""
from __future__ import annotations

import contextlib
import io
import json
from dataclasses import dataclass
from typing import Any, Callable, Sequence


@dataclass(frozen=True)
class Captured:
    code: int
    out: str
    err: str


def run_main(main: Callable[[Sequence[str]], int | None], argv: Sequence[str]) -> Captured:
    """Call ``main(argv)`` with stdout and stderr captured.

    ``SystemExit`` becomes its exit code (None means 0); any other exception
    propagates so the caller can report it.
    """
    out, err = io.StringIO(), io.StringIO()
    code = 0
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            result = main(list(argv))
        except SystemExit as exc:
            code = _exit_code(exc.code)
        else:
            code = _exit_code(result)
    return Captured(code, out.getvalue(), err.getvalue())


def _exit_code(value: Any) -> int:
    if value is None:
        return 0
    if isinstance(value, int):
        return value
    return 1  # SystemExit("message") is an error exit


def as_data(out: str) -> Any:
    """The parsed JSON if ``out`` is one JSON document, else ``{"text": ...}``."""
    try:
        return json.loads(out)
    except ValueError:
        return {"text": out.rstrip()}
