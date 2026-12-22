"""Bring the market database up to date. Run it each evening after the close:

    python -m athena.warehouse.build              # prices since two years back (only what is missing), actions, indices, universe, packets
    python -m athena.warehouse.build --status     # what the database holds, without fetching anything

Each run writes `.athena/build_status.json` and a report under `.athena/reports/`, which `python -m athena.warehouse.monitor` reads.
"""
from __future__ import annotations

import argparse
import contextlib
import time
from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from athena.clock import utc_now
from athena.ops import filelock
from athena.warehouse.actions import ingest_actions
from athena.warehouse.events import refresh_events
from athena.warehouse.members import refresh_members
from athena.warehouse.renames import refresh_renames
from athena.warehouse.indices import ingest_indices
from athena.warehouse.ingest import ingest_prices, ingest_universe, ready_through
from athena.fundamentals.packet_source import packet_filings
from athena.valuation.industry import packet_lookup
from athena.valuation.ledger import latest_snapshots
from athena.warehouse.packets import build_packets
from athena.warehouse.statements import GAP_SECONDS, STATEMENT_FETCH_SECONDS, TIME_BUDGET, refresh_statements
from athena.warehouse.warehouse import DEFAULT_PATH, Warehouse

BACKFILL_DAYS = 730
STATEMENTS_MAX_MINUTES = 45  # the Yahoo queue is the one step with no natural end: it never uses more than this, whatever is left of the budget
# A step after the price step is not started when less than this is left of the budget (minutes); it resumes on the next run.
STEP_FLOOR_MINUTES = {"actions": 2, "renames": 1, "members": 1, "events": 1, "indices": 3, "universe": 1, "statements": 10, "packets": 10}
BUILD_STATUS_PATH = Path(".athena") / "build_status.json"
REPORT_DIR = Path(".athena") / "reports"


def masters() -> tuple[dict[str, dict[str, str]], dict[str, dict[str, str]]]:
    """The exchange's current equity and ETF lists, by symbol."""
    from athena.loaders.nse_masters import ETF_DATASET, EQUITY_DATASET, NseMasterLoader
    from athena.store import DataStore

    scratch = DataStore()
    loader = NseMasterLoader(scratch)
    loader.refresh(EQUITY_DATASET)
    loader.refresh(ETF_DATASET)
    return (
        {r.key: r.payload for r in scratch.latest_records(EQUITY_DATASET)},
        {r.key: r.payload for r in scratch.latest_records(ETF_DATASET)},
    )


def format_status(status: dict, first: date) -> str:
    days = status["days"]
    gaps = status.get("gaps", [])
    lines = [
        f"prices: {status['bar_rows']:,} rows, {status['bars_from']} to {status['bars_to']}; last loaded day {status['last_loaded_day']} "
        f"({status['symbols_on_last_day']:,} symbols that day)",
        f"days: {days.get('loaded', 0)} loaded, {days.get('no_session', 0)} with no session, {days.get('pending', 0)} pending",
        "universe: " + (", ".join(f"{count:,} {kind}" for kind, count in sorted(status["universe"].items())) or "empty"),
        "packets: " + (", ".join(f"{count:,} {kind}" for kind, count in sorted(status["packets"].items())) or "none built yet"),
        f"index files: {status['index_days']} days (benchmark and index P/E)",
        "statements: " + (", ".join(f"{count:,} {name}" for name, count in sorted(status["statements"].items())) or "none fetched yet"),
        f"actions: {status['actions']['rows']:,} corporate actions for {status['actions']['symbols']:,} symbols, "
        f"ex-dates {status['actions']['first_ex']} to {status['actions']['last_ex']}",
        f"gaps since {first}: " + (f"{len(gaps)} weekdays not settled, e.g. {', '.join(d.isoformat() for d in gaps[:5])}" if gaps else "none"),
    ]
    return "\n".join(lines)


def run_build(
    warehouse: Warehouse,
    now: datetime,
    first: date,
    get: Callable[[str], bytes | None],
    price_store: Any,
    lists: Callable[[], tuple[dict, dict]],
    statements_fetch: Callable[[str], dict[str, Any]] | None,
    statements_budget: int,
    on_progress: Callable[[str], None] = lambda text: None,
    full_actions: bool = False,
    renames_fetch: Callable[[], Any] | None = None,
    members_get: Callable[[str], bytes | None] | None = None,
    events_get: Callable[[str], bytes | None] | None = None,
    clock: Callable[[], float] = time.monotonic,
    on_step: Callable[[dict[str, Any]], None] | None = None,
    deadline: float | None = None,
) -> dict[str, Any]:
    """Run every step of the nightly build, one failing never stopping the next, and say what each did. The price step is the one the
    others lean on: if it stopped early the build is not ok even when the later steps ran.

    Each step says `<name>: started` before it begins and how long it took (`seconds`, from `clock`) when it ends. `on_step` is given the run so far (`finished: False` and the step in
    progress) before and after every step, so a run that is killed still leaves a record of how far it got.

    `deadline` (a value of `clock`) is the time budget. The price step is never cut by it: every ready day is loaded. Each later step is skipped, as ok with the detail
    `skipped: time budget`, when less than its `STEP_FLOOR_MINUTES` is left, and the statement queue and the packet step stop at it; whatever was skipped or stopped is picked up by the
    next run, so a budget is never a failure. The statement queue also has its own cap, `STATEMENTS_MAX_MINUTES`."""
    steps: list[dict[str, Any]] = []

    record_failed: list[bool] = []

    def partial(running: str | None) -> None:
        """Hand the run so far to `on_step`. The record is a convenience for the monitor: a failure to write it (a full disk, a file another program holds) is said once and never stops the build."""
        if on_step is None:
            return
        try:
            on_step({"ok": all(s["ok"] for s in steps), "steps": list(steps), "last_loaded_day": str(warehouse.last_loaded_day()), "finished": False, "in_progress": running})
        except Exception as exc:  # noqa: BLE001
            if not record_failed:
                record_failed.append(True)
                on_progress(f"progress record not written ({type(exc).__name__}: {str(exc)[:100]}); the build goes on")

    def spent() -> bool:
        return deadline is not None and clock() >= deadline

    def step(name: str, work: Callable[[], Any], is_ok: Callable[[Any], bool] = lambda result: True) -> Any:
        if deadline is not None and name in STEP_FLOOR_MINUTES and deadline - clock() < STEP_FLOOR_MINUTES[name] * 60:
            steps.append({"name": name, "ok": True, "detail": f"skipped: {TIME_BUDGET}", "seconds": 0.0})
            on_progress(f"{name}: skipped, {TIME_BUDGET} spent; the next run picks it up")
            partial(None)
            return None
        on_progress(f"{name}: started")
        partial(name)
        began = clock()
        try:
            result = work()
        except Exception as exc:  # a step's failure is recorded; the data it did not refresh keeps its last good value
            seconds = round(clock() - began, 1)
            steps.append({"name": name, "ok": False, "detail": f"{type(exc).__name__}: {str(exc)[:160]}", "seconds": seconds})
            on_progress(f"{name}: FAILED ({type(exc).__name__}: {str(exc)[:100]}) after {seconds:g} s")
            partial(None)
            return None
        seconds = round(clock() - began, 1)
        steps.append({"name": name, "ok": bool(is_ok(result)), "detail": result, "seconds": seconds})
        on_progress(f"{name}: {result} (took {seconds:g} s)")
        partial(None)
        return result

    step("prices", lambda: ingest_prices(warehouse, price_store, first, now), lambda r: not r["stopped"] and not r["failed"])
    step("actions", lambda: ingest_actions(warehouse, get, ready_through(now), now, since=first, full=full_actions))
    if renames_fetch is not None:  # after prices and actions: the checks read both
        step("renames", lambda: refresh_renames(warehouse, renames_fetch, now))
    if members_get is not None:  # which index each stock is in, and its industry, for peers and screens
        step("members", lambda: refresh_members(warehouse, members_get, now))
    if events_get is not None:  # the next weeks' board meetings (results, dividends, fund raising) for the calendar
        step("events", lambda: refresh_events(warehouse, events_get, now))
    step("indices", lambda: ingest_indices(warehouse, get, first, now), lambda r: not r["stopped"] and not r["failed"])
    step("universe", lambda: ingest_universe(warehouse, *lists(), now))
    if statements_budget and statements_fetch is not None:
        def statements() -> dict[str, Any]:
            cap = clock() + STATEMENTS_MAX_MINUTES * 60
            keep = STEP_FLOOR_MINUTES["packets"] * 60 + STATEMENT_FETCH_SECONDS + GAP_SECONDS  # the packets read the prices just loaded: the queue leaves them their time, a last fetch included
            return refresh_statements(warehouse, statements_fetch, now, statements_budget, on_progress=on_progress, clock=clock,
                                      should_stop=lambda: (deadline is not None and clock() >= deadline - keep) or clock() >= cap)

        step("statements", statements, lambda r: not r["stopped"] or r.get("reason") == TIME_BUDGET)

    def packets() -> dict[str, Any]:
        holder = packet_filings()  # one read of the fundamentals store for the whole step, or none when there is no store
        with holder if holder is not None else contextlib.nullcontext(None) as filings:
            result = build_packets(warehouse, now, on_progress=on_progress, industry=packet_lookup(), filings=filings, valuations=latest_snapshots(), clock=clock, should_stop=spent)
        if holder is not None and holder.note:
            on_progress(f"packets: {holder.note}")
            result["note"] = holder.note
        return result

    step("packets", packets, lambda r: not r["failed"])
    return {"ok": all(s["ok"] for s in steps), "steps": steps, "last_loaded_day": str(warehouse.last_loaded_day()), "finished": True}


def write_build_status(status: dict[str, Any], started: datetime, finished: datetime | None, path: Path = BUILD_STATUS_PATH, report_dir: Path = REPORT_DIR) -> Path:
    """Save the run as JSON for the monitor and as a short report for people."""
    done = status.get("finished", True) and finished is not None  # a partial record (`finished: False`) has no end time, so the monitor does not read it as a finished build
    record = {**status, "started_at": started.isoformat(), "finished_at": finished.isoformat() if done else None}
    filelock.write_json_atomic(path, record, default=str)  # a monitor reading while this runs sees the last record or the new one, never half of one
    lines = [
        f"# Nightly build, {started:%Y-%m-%d %H:%M} UTC",
        "",
        (f"- Result: **{'ok' if status['ok'] else 'problems'}**; took {(finished - started).total_seconds() / 60:.1f} minutes; prices to {status['last_loaded_day']}."
         if done else f"- Result: **not finished**; in step {status.get('in_progress') or 'between steps'}; prices to {status['last_loaded_day']}."),
        "",
    ] + [f"- {'ok' if s['ok'] else 'FAILED'} {s['name']}: {s['detail']}" + (f" ({s['seconds'] / 60:.1f} min)" if "seconds" in s else "") for s in status["steps"]]
    report_dir.mkdir(parents=True, exist_ok=True)
    report = report_dir / f"build_{started:%Y%m%d_%H%M}.md"
    report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    (report_dir / "build_latest.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return report


def positive_minutes(text: str) -> float:
    value = float(text)
    if not value > 0:
        raise argparse.ArgumentTypeError("the budget must be more than 0 minutes (leave the option out for no budget)")
    return value


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m athena.warehouse.build", description=__doc__.split("\n")[0])
    parser.add_argument("--since", help="first day to load, YYYY-MM-DD (default: two years back); an earlier day than the history held extends it backwards, actions included")
    parser.add_argument("--db", default=str(DEFAULT_PATH))
    parser.add_argument("--status", action="store_true", help="only report what the database holds")
    parser.add_argument("--statements", type=int, default=300, help="how many stocks' statements to fetch this run (0: none)")
    parser.add_argument("--budget-minutes", type=positive_minutes, default=None, help="stop starting later steps after this many minutes (the price step is never cut); what is left is picked up by the next run")
    args = parser.parse_args(argv)
    started = utc_now()
    deadline = time.monotonic() + args.budget_minutes * 60 if args.budget_minutes else None
    first = date.fromisoformat(args.since) if args.since else ready_through(started) - timedelta(days=BACKFILL_DAYS)
    warehouse = Warehouse(Path(args.db), wait_seconds=300)  # a long fill may hold the file for a moment
    ok = True
    try:
        if not args.status:
            from athena.loaders.fundamentals import default_fetch
            from athena.symbol_changes import fetch_symbol_changes
            from athena.pit.bhavcopy import ArchiveClient, BhavcopyStore

            client = ArchiveClient()
            outcome = run_build(warehouse, started, first, client.get, BhavcopyStore(client), masters, default_fetch, args.statements, on_progress=print, full_actions=bool(args.since), renames_fetch=fetch_symbol_changes, members_get=client.get, events_get=client.get, on_step=lambda partial: write_build_status(partial, started, None), deadline=deadline)
            ok = outcome["ok"]
            print("report:", write_build_status(outcome, started, utc_now()))
        print(format_status(warehouse.status(first, ready_through(started)), first))
    finally:
        warehouse.close()
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
