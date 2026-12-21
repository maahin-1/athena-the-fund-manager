"""A long-running worker for the terminal: builds the live dashboard service once (about 15 seconds of loading market series), then answers
one JSON request per line on stdin with one JSON line on stdout.

    python -m athena.dashboard.worker

    in:   {"id": 1, "op": "view", "query": "TCS", "relatives": false}
          {"id": 2, "op": "backtest", "symbols": ["TCS", "SBIN"], "from": "2019-01-01", "to": "2023-12-31", "deadline_unix_ms": 1767225600000}
                (up to 10 symbols; `symbol` names one; the built-in rules unless `rule`, `preset`, `strategy` (a tree) or `saved` choose;
                no dates is today's eight-year run; the reply is `athena.backtest.request.report_json` with curves)
    out:  {"ready": true}                                         (once, when the service is built)
          {"id": 1, "ok": true, "result": {...the DashboardView...}}
          {"id": 1, "ok": false, "error": "..."}   (only the project's own messages; any other failure says "the analysis failed (ClassName)")

`relatives` lists related instruments for a typed ticker (the dashboard does this for a typed box and not for a chosen row). Anything the
libraries print goes to stderr, so stdout carries only protocol lines. The terminal starts this on the first analysis or backtest and keeps it."""
from __future__ import annotations

import dataclasses
import json
import sys
import time
from collections.abc import Iterable
from typing import Any, TextIO

from athena.contracts import AthenaError

MAX_QUERY = 60
MAX_DEADLINE_SECONDS = 3600


def _saved_lookup() -> Any:
    """How a saved strategy's name becomes its strategy: the shared document the panel and the agents keep."""
    from athena.strategies.saved import lookup

    return lookup()


def _deadline(request: dict[str, Any]) -> float | None:
    """The `time.monotonic()` instant after which no new symbol is started; None when the request gives none.

    `deadline_unix_ms` is an absolute time (milliseconds since the epoch) set by the terminal when it accepted the request, so the time the job waited
    in the queue and for this process to start is already counted; one that has passed starts nothing. `deadline_seconds` is a duration from now."""
    absolute, seconds = request.get("deadline_unix_ms"), request.get("deadline_seconds")
    if absolute is not None:
        if isinstance(absolute, bool) or not isinstance(absolute, (int, float)) or not absolute > 0:
            raise ValueError("deadline_unix_ms must be a time in milliseconds since the epoch")
        ahead = absolute / 1000 - time.time()
        if ahead > MAX_DEADLINE_SECONDS:
            raise ValueError(f"deadline_unix_ms is more than {MAX_DEADLINE_SECONDS} seconds ahead")
        return time.monotonic() + ahead
    if seconds is None:
        return None
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not 1 <= seconds <= MAX_DEADLINE_SECONDS:
        raise ValueError(f"deadline_seconds must be a number from 1 to {MAX_DEADLINE_SECONDS}")
    return time.monotonic() + float(seconds)


def _failures(report: Any) -> list[dict[str, str]]:
    """Each symbol that did not run and why, one entry apiece (so a length limit on one reason cannot hide another)."""
    rows = [{"symbol": symbol.symbol, "error": symbol.error} for symbol in report.symbols if symbol.error]
    return rows + [{"symbol": name, "error": "not run, the time limit came first"} for name in report.not_run]


def handle(service: Any, request: dict[str, Any]) -> dict[str, Any]:
    """The reply to one request. Never raises: a failure is a reply with `ok` false and the exception's class and message."""
    reply: dict[str, Any] = {"id": request.get("id")}
    try:
        op = request.get("op")
        if op == "view":
            query = str(request.get("query", "")).strip()
            if not query or len(query) > MAX_QUERY:
                raise ValueError(f"the query must be 1 to {MAX_QUERY} characters")
            view = service.view(query, None, bool(request.get("relatives")))
            reply.update(ok=True, result=dataclasses.asdict(view))
        elif op == "backtest":
            from athena.backtest.request import parse_request, report_json

            # the symbols, dates, rules and strategy trees are validated here, whatever the page or the terminal checked
            parsed = parse_request(request, _saved_lookup())
            report = service.backtest(parsed, _deadline(request))
            if not report.ok:
                rows = _failures(report)
                reply.update(ok=False, error=f"no symbol could be backtested ({len(rows)}); each reason is under symbols", symbols=rows)
                return reply
            reply.update(ok=True, result=report_json(report, curves=True))
        else:
            raise ValueError(f"unknown operation {op!r}")
    except (AthenaError, ValueError) as exc:  # the project's own messages are written to be shown
        reply.update(ok=False, error=str(exc))
    except Exception as exc:  # the worker must outlive any one bad request; a library's message is not forwarded (it may carry a URL or a key)
        reply.update(ok=False, error=f"the analysis failed ({type(exc).__name__})")
    return reply


def serve(service: Any, lines: Iterable[str], out: TextIO) -> None:
    """Answer each line of `lines` in order, writing replies to `out`. A line that is not a JSON object is answered with an error."""
    for line in lines:
        text = line.strip()
        if not text:
            continue
        try:
            request = json.loads(text)
            if not isinstance(request, dict):
                raise ValueError("a request is a JSON object")
            reply = handle(service, request)
        except ValueError as exc:
            reply = {"id": None, "ok": False, "error": f"ValueError: {exc}"}
        out.write(json.dumps(reply, default=str) + "\n")
        out.flush()


def main() -> int:
    protocol = sys.stdout
    sys.stdout = sys.stderr  # nothing a library prints may reach the protocol
    from athena.dashboard.service import live_service

    service = live_service()
    protocol.write(json.dumps({"ready": True}) + "\n")
    protocol.flush()
    serve(service, sys.stdin, protocol)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
