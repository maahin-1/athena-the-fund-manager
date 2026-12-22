import json
from datetime import date, datetime, timedelta, timezone

from athena.pit.bhavcopy import Row
from athena.warehouse.build import run_build, write_build_status
from athena.warehouse.monitor import BAD, NONE, OK, WARN, assess_build, read_build
from athena.warehouse.warehouse import Warehouse

IST = timezone(timedelta(hours=5, minutes=30))
NOW = datetime(2026, 10, 12, 20, 30, tzinfo=IST)
FIRST = date(2026, 10, 8)
ROW = Row("TCS", "EQ", 100.0, 101.0, 99.0, 100.0, 1000.0)
GOOD = {"annual": {"income": {"Net Income": {"2025-03-31": 1.0}}}}


class Store:
    def __init__(self, files=None, fail=()):
        self.files, self.fail = files or {}, set(fail)

    def day(self, day, remember_missing=True):
        if day in self.fail:
            from athena.contracts import AthenaError

            raise AthenaError("HTTP 403")
        return self.files.get(day)


def lists():
    return {"TCS": {"name": "Tata Consultancy", "isin": "INE467B01029"}}, {}


INDEX_FILE = (
    b"Index Name,Index Date,Open Index Value,High Index Value,Low Index Value,Closing Index Value,Points Change,Change(%),Volume,Turnover (Rs. Cr.),P/E,P/B,Div Yield\n"
    b"Nifty 50,09-10-2026,1,2,1,2,1,1,1,1,19.27,2.77,1.52\n"
)


def archive(url):
    return INDEX_FILE if "ind_close_all" in url else b"[]"


def build(warehouse, store, get=archive, budget=0, fetch=lambda s: GOOD, master=lists):
    return run_build(warehouse, NOW, FIRST, get, store, master, fetch, budget)


def names(outcome, ok):
    return [s["name"] for s in outcome["steps"] if s["ok"] is ok]


def test_a_clean_build_runs_every_step_and_is_ok():
    w = Warehouse(":memory:")
    outcome = build(w, Store({date(2026, 10, 8): {"TCS": ROW}, date(2026, 10, 9): {"TCS": ROW}}), budget=5)
    assert outcome["ok"] is True and [s["name"] for s in outcome["steps"]] == ["prices", "actions", "indices", "universe", "statements", "packets"]
    assert outcome["last_loaded_day"] == "2026-10-09"
    assert [u["symbol"] for u in w.universe("stock")] == ["TCS"]


def test_statements_are_skipped_when_the_budget_is_zero():
    outcome = build(Warehouse(":memory:"), Store({date(2026, 10, 9): {"TCS": ROW}}), budget=0)
    assert "statements" not in [s["name"] for s in outcome["steps"]]


def test_one_failing_step_is_recorded_and_the_rest_still_run():
    def broken_get(url):
        raise RuntimeError("archive host down")

    def broken_lists():
        raise RuntimeError("lists unavailable")

    outcome = build(Warehouse(":memory:"), Store({date(2026, 10, 9): {"TCS": ROW}}), get=broken_get, master=broken_lists)
    assert outcome["ok"] is False and set(names(outcome, False)) == {"actions", "indices", "universe"}  # both fetch from the archive host
    assert set(names(outcome, True)) == {"prices", "packets"}
    assert "archive host down" in next(s["detail"] for s in outcome["steps"] if s["name"] == "actions")


def test_a_price_run_that_had_failed_days_is_not_ok_even_if_the_rest_ran():
    outcome = build(Warehouse(":memory:"), Store({date(2026, 10, 8): {"TCS": ROW}}, fail=[date(2026, 10, 9)]))
    assert names(outcome, False) == ["prices"] and outcome["ok"] is False


def test_the_status_and_a_report_are_written_for_the_monitor_and_for_people(tmp_path):
    outcome = build(Warehouse(":memory:"), Store({date(2026, 10, 9): {"TCS": ROW}}))
    report = write_build_status(outcome, NOW, NOW + timedelta(minutes=3), tmp_path / "status.json", tmp_path / "reports")
    saved = json.loads((tmp_path / "status.json").read_text(encoding="utf-8"))
    assert saved["ok"] is True and saved["finished_at"] == (NOW + timedelta(minutes=3)).isoformat()
    text = report.read_text(encoding="utf-8")
    assert "**ok**" in text and "took 3.0 minutes" in text and "prices:" in text
    assert (tmp_path / "reports" / "build_latest.md").read_text(encoding="utf-8") == text
    assert read_build(tmp_path / "status.json")["last_loaded_day"] == "2026-10-09"


def status(**kw):
    base = {"ok": True, "finished_at": NOW.isoformat(), "last_loaded_day": "2026-10-09", "steps": [{"name": "prices", "ok": True, "detail": {}}]}
    return {**base, **kw}


def test_a_recent_clean_build_is_ok_and_a_missing_one_is_none():
    level, line = assess_build(status(), NOW + timedelta(hours=2))
    assert level == OK and "2.0 h ago" in line and "2026-10-09" in line
    assert assess_build(None, NOW)[0] == NONE


def test_a_build_with_a_failed_step_is_a_warning_naming_the_step():
    level, line = assess_build(status(steps=[{"name": "indices", "ok": False, "detail": "x"}, {"name": "prices", "ok": True, "detail": {}}]), NOW + timedelta(hours=1))
    assert level == WARN and "indices" in line and "build_latest.md" in line


def test_a_build_older_than_a_day_and_a_half_is_stale():
    level, line = assess_build(status(), NOW + timedelta(hours=40))
    assert level == BAD and "stale" in line and "40 hours" in line


# ---- the build says which step it is in and how long each took
class Ticker:
    """A clock the steps advance by hand."""

    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def test_each_step_says_when_it_starts_and_how_long_it_took(monkeypatch):
    ticks = Ticker()
    monkeypatch.setattr("athena.warehouse.build.ingest_actions", lambda *a, **k: ticks.__setattr__("now", ticks.now + 90.0) or {"rows": 0})
    lines = []
    outcome = run_build(Warehouse(":memory:"), NOW, FIRST, archive, Store({date(2026, 10, 9): {"TCS": ROW}}), lists, lambda s: GOOD, 0, on_progress=lines.append, clock=ticks)
    assert lines.index("prices: started") < lines.index("actions: started") < lines.index("indices: started")
    assert any(line.startswith("actions: ") and "(took 90 s)" in line for line in lines)
    by_name = {s["name"]: s for s in outcome["steps"]}
    assert by_name["actions"]["seconds"] == 90.0 and by_name["prices"]["seconds"] == 0.0
    assert outcome["finished"] is True


def test_a_partial_status_is_written_after_each_step(tmp_path, monkeypatch):
    path, reports = tmp_path / "status.json", tmp_path / "reports"
    seen = []

    def on_step(partial):
        write_build_status(partial, NOW, None, path, reports)
        seen.append(json.loads(path.read_text(encoding="utf-8")))

    def third(*a, **k):
        raise KeyboardInterrupt

    monkeypatch.setattr("athena.warehouse.build.ingest_indices", third)  # prices, actions, then indices: the third step
    try:
        run_build(Warehouse(":memory:"), NOW, FIRST, archive, Store({date(2026, 10, 9): {"TCS": ROW}}), lists, lambda s: GOOD, 0, on_step=on_step)
    except KeyboardInterrupt:
        pass
    last = json.loads(path.read_text(encoding="utf-8"))
    assert last["finished"] is False and last["finished_at"] is None and last["in_progress"] == "indices"
    assert [s["name"] for s in last["steps"]] == ["prices", "actions"]
    assert "not finished" in (reports / "build_latest.md").read_text(encoding="utf-8") and "in step indices" in (reports / "build_latest.md").read_text(encoding="utf-8")
    assert len(seen) == 5  # before and after each of two steps, and before the third


def test_the_monitor_reads_a_partial_status_as_a_build_that_has_not_finished(tmp_path):
    from athena.warehouse.monitor import assess_build

    partial = {"ok": True, "steps": [], "last_loaded_day": "2026-10-09", "finished": False, "in_progress": "statements", "started_at": NOW.isoformat(), "finished_at": None}
    level, line = assess_build(partial, NOW + timedelta(hours=2))
    assert level == WARN and "in statements" in line
    assert assess_build(partial, NOW + timedelta(days=5))[0] == BAD


def test_long_loops_report_every_hundred_items():
    from athena.warehouse.packets import build_packets
    from athena.warehouse.statements import refresh_statements

    w = Warehouse(":memory:")
    w.upsert_day(date(2026, 10, 9), {"S0": ROW}, NOW)
    w.set_universe([(f"S{i}", "stock", f"Stock {i}", "") for i in range(250)], NOW)
    ticks, lines = Ticker(), []

    def fetch(symbol):
        ticks.now += 60.0
        return GOOD

    refresh_statements(w, fetch, NOW, 250, sleep=lambda s: None, on_progress=lines.append, clock=ticks)
    progress = [line for line in lines if line.startswith("statements: ")]
    assert progress == ["statements: 100 of 250 tried, 100.0 min so far", "statements: 200 of 250 tried, 200.0 min so far"]
    packet_lines = []
    build_packets(w, NOW, on_progress=packet_lines.append, clock=ticks)
    assert [line.split(" min")[0] for line in packet_lines if line.startswith("packets: ")][:2] == ["packets: 100 of 250 looked at, 0.0", "packets: 200 of 250 looked at, 0.0"]


# ---- the time budget
def two_days():
    return Store({date(2026, 10, 8): {"TCS": ROW}, date(2026, 10, 9): {"TCS": ROW}})


def test_the_build_stops_starting_steps_when_the_budget_is_spent_and_still_exits_zero(monkeypatch, tmp_path):
    ticks = Ticker()
    monkeypatch.setattr("athena.warehouse.build.ingest_prices", lambda *a, **k: ticks.__setattr__("now", ticks.now + 1000.0) or {"stopped": False, "failed": []})
    lines = []
    outcome = run_build(Warehouse(":memory:"), NOW, FIRST, archive, two_days(), lists, lambda s: GOOD, 5, on_progress=lines.append, clock=ticks, deadline=900.0)
    skipped = [s["name"] for s in outcome["steps"] if s["detail"] == "skipped: time budget"]
    assert skipped == ["actions", "indices", "universe", "statements", "packets"] and all(s["ok"] for s in outcome["steps"]) and outcome["ok"] is True
    assert "actions: started" not in lines and any("skipped" in line for line in lines)
    # and the command exits 0 for it
    import athena.warehouse.build as build_module

    monkeypatch.setattr(build_module, "run_build", lambda *a, **k: outcome)
    monkeypatch.setattr(build_module, "write_build_status", lambda *a, **k: tmp_path / "r.md")
    assert build_module.main(["--db", str(tmp_path / "w.duckdb"), "--budget-minutes", "150"]) == 0


def test_the_price_step_is_never_cut_by_the_budget():
    w = Warehouse(":memory:")
    outcome = run_build(w, NOW, FIRST, archive, two_days(), lists, lambda s: GOOD, 5, clock=Ticker(), deadline=-1.0)  # the budget was spent before the build began
    by_name = {s["name"]: s for s in outcome["steps"]}
    assert by_name["prices"]["ok"] is True and w.last_loaded_day() == date(2026, 10, 9) and w.bars("TCS") and len(w.bars("TCS")) == 2  # every ready day is loaded
    assert [n for n, s in by_name.items() if s["detail"] == "skipped: time budget"] == ["actions", "indices", "universe", "statements", "packets"]
    assert outcome["ok"] is True


def test_a_real_failure_still_fails_the_run(monkeypatch, tmp_path):
    outcome = run_build(Warehouse(":memory:"), NOW, FIRST, archive, Store({}, fail=[date(2026, 10, 8), date(2026, 10, 9)]), lists, lambda s: GOOD, 0, clock=Ticker(), deadline=10_000.0)
    assert outcome["ok"] is False and [s["name"] for s in outcome["steps"] if not s["ok"]] == ["prices"]
    import athena.warehouse.build as build_module

    monkeypatch.setattr(build_module, "run_build", lambda *a, **k: outcome)
    monkeypatch.setattr(build_module, "write_build_status", lambda *a, **k: tmp_path / "r.md")
    assert build_module.main(["--db", str(tmp_path / "w.duckdb"), "--budget-minutes", "150"]) == 1


def test_the_statement_queue_has_its_own_cap_whatever_is_left_of_the_budget(monkeypatch):
    from athena.warehouse import build as build_module

    w = Warehouse(":memory:")
    w.upsert_day(date(2026, 10, 9), {"S0": ROW}, NOW)
    w.set_universe([(f"S{i}", "stock", f"Stock {i}", "") for i in range(200)], NOW)
    ticks = Ticker()
    real = build_module.refresh_statements
    monkeypatch.setattr(build_module, "refresh_statements", lambda *a, **k: real(*a, sleep=lambda s: None, **k))

    def fetch(symbol):
        ticks.now += 60.0  # a minute a stock
        return GOOD

    many = lambda: ({f"S{i}": {"name": f"Stock {i}", "isin": f"INE{i:09d}"} for i in range(200)}, {})  # noqa: E731
    outcome = run_build(w, NOW, FIRST, archive, Store({date(2026, 10, 9): {"TCS": ROW}}), many, fetch, 200, clock=ticks, deadline=ticks.now + 100 * 3600.0)
    step = next(s for s in outcome["steps"] if s["name"] == "statements")
    assert step["detail"]["stopped"] is True and step["detail"]["reason"] == "time budget" and step["detail"]["ok"] == build_module.STATEMENTS_MAX_MINUTES and step["ok"] is True


def test_a_progress_record_that_cannot_be_written_never_fails_the_build():
    calls, lines = [], []

    def on_step(partial):
        calls.append(partial)
        raise OSError(28, "No space left on device")

    outcome = run_build(Warehouse(":memory:"), NOW, FIRST, archive, two_days(), lists, lambda s: GOOD, 5, on_progress=lines.append, on_step=on_step)
    assert outcome["finished"] is True and [s["name"] for s in outcome["steps"]] == ["prices", "actions", "indices", "universe", "statements", "packets"]
    assert len(calls) == 12 and len([line for line in lines if "progress record not written" in line]) == 1  # said once, not at every step


def test_the_build_status_is_written_atomically(tmp_path, monkeypatch):
    from athena.ops import filelock

    seen = []
    real = filelock.write_json_atomic
    monkeypatch.setattr(filelock, "write_json_atomic", lambda path, data, *a, **k: seen.append(path) or real(path, data, *a, **k))
    path = tmp_path / "status.json"
    write_build_status({"ok": True, "steps": [{"name": "x", "ok": True, "detail": {"day": date(2026, 10, 9)}}], "last_loaded_day": "2026-10-09"}, NOW, NOW, path, tmp_path / "r")
    assert seen == [path] and json.loads(path.read_text(encoding="utf-8"))["steps"][0]["detail"]["day"] == "2026-10-09"
    monkeypatch.setattr("os.replace", lambda *a: (_ for _ in ()).throw(PermissionError(13, "in use")))
    try:
        write_build_status({"ok": False, "steps": [], "last_loaded_day": "x"}, NOW, NOW, path, tmp_path / "r")
    except PermissionError:
        pass
    assert json.loads(path.read_text(encoding="utf-8"))["steps"][0]["name"] == "x" and not list(tmp_path.glob("*.tmp"))  # the old record survives a failed write


def test_the_budget_option_reaches_the_build_as_a_deadline_and_must_be_positive(monkeypatch, tmp_path):
    import time

    import athena.warehouse.build as build_module

    captured = {}

    def fake(*a, **k):
        captured.update(k)
        return {"ok": True, "steps": [], "last_loaded_day": "x", "finished": True}

    monkeypatch.setattr(build_module, "run_build", fake)
    monkeypatch.setattr(build_module, "write_build_status", lambda *a, **k: tmp_path / "r.md")
    before = time.monotonic()
    assert build_module.main(["--db", str(tmp_path / "w.duckdb"), "--budget-minutes", "150"]) == 0
    assert before + 9000 <= captured["deadline"] <= time.monotonic() + 9000
    for bad in ("0", "-5", "x"):
        try:
            build_module.main(["--db", str(tmp_path / "w.duckdb"), "--budget-minutes", bad])
        except SystemExit as exc:
            assert exc.code == 2
        else:
            raise AssertionError(bad)
