import json
import math
import multiprocessing
from datetime import datetime, timezone
from pathlib import Path

import pytest

from athena.ops import supervisor
from athena.ops import switches as sw

NOW = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)


def task(name):
    return next(t for t in supervisor.TASKS if t.name == name)


def test_switching_off_and_on_round_trips_and_the_supervisor_obeys(tmp_path):
    path = tmp_path / "jobs.json"
    result = sw.set_enabled("annual_reports", False, path)
    assert result.disabled == ("annual_reports",) and result.present
    assert supervisor.is_due(task("annual_reports"), {}, supervisor.load_config(path), NOW) is False
    assert sw.read_switches(path).disabled == ("annual_reports",)
    sw.set_enabled("annual_reports", True, path)
    assert supervisor.is_due(task("annual_reports"), {}, supervisor.load_config(path), NOW) is True
    assert not list(tmp_path.glob("*.lock")) and not list(tmp_path.glob("*.tmp"))


def test_every_sets_the_supervisors_gap_and_the_default_removes_the_override(tmp_path):
    path = tmp_path / "jobs.json"
    result = sw.set_every("derivs", 24, path)
    assert result.every_hours == {"derivs": 24.0}
    assert supervisor.gap_hours(task("derivs"), supervisor.load_config(path)) == 24
    sw.set_every("derivs", 6, path)  # the default of derivs
    assert "derivs" not in json.loads(path.read_text(encoding="utf-8"))["every_hours"]
    assert supervisor.gap_hours(task("derivs"), supervisor.load_config(path)) == 6
    sw.set_every("derivs", 0.25, path)
    assert supervisor.gap_hours(task("derivs"), supervisor.load_config(path)) == 0.25


GOOD = b'{"note": "keep", "disabled": ["ipo"], "every_hours": {"derivs": 12}}'


def test_unknown_jobs_and_bad_values_are_refused_and_the_file_is_untouched(tmp_path):
    path = tmp_path / "jobs.json"
    path.write_bytes(GOOD)
    for name in ("", "nope", "PRICES", None, 3):
        with pytest.raises(ValueError, match="unknown job"):
            sw.set_enabled(name, False, path)
        with pytest.raises(ValueError, match="unknown job"):
            sw.set_every(name, 6, path)
    assert "prices" in str(pytest.raises(ValueError, sw.set_enabled, "nope", True, path).value)
    for hours in (0, -1, 0.1, 745, math.nan, math.inf, -math.inf, True, "6", None):
        with pytest.raises(ValueError):
            sw.set_every("prices", hours, path)
    for enabled in ("yes", 1, 0, None):
        with pytest.raises(ValueError):
            sw.set_enabled("prices", enabled, path)
    assert path.read_bytes() == GOOD
    assert not list(tmp_path.glob("*.lock")) and not list(tmp_path.glob("*.tmp"))
    missing = tmp_path / "none.json"
    with pytest.raises(ValueError):
        sw.set_every("prices", 745, missing)
    assert not missing.exists()


def test_a_corrupt_or_wrongly_shaped_file_is_refused_not_overwritten(tmp_path):
    for i, raw in enumerate((b"{bad", b"[]", b'{"disabled": "prices"}', b'{"every_hours": [1]}', b"", b"secret-looking-content: {")):
        path = tmp_path / f"jobs{i}.json"
        path.write_bytes(raw)
        for call in (lambda: sw.set_enabled("prices", False, path), lambda: sw.set_every("prices", 24, path)):
            with pytest.raises(sw.SwitchesUnusable) as err:
                call()
            text = str(err.value)
            assert str(path) in text and "fix it or delete it" in text
            assert raw.decode() not in text or raw == b""
        assert path.read_bytes() == raw
        view = sw.read_switches(path)
        assert view.problem and str(path) in view.problem and view.disabled == () and view.every_hours == {} and view.present
        assert not list(tmp_path.glob("*.lock")) and not list(tmp_path.glob("*.tmp"))


def test_a_byte_order_mark_is_read_and_not_written_back(tmp_path):
    path = tmp_path / "jobs.json"
    path.write_bytes(b"\xef\xbb\xbf" + json.dumps({"disabled": ["ipo"]}).encode())
    assert sw.read_switches(path).disabled == ("ipo",)
    sw.set_enabled("prices", False, path)
    raw = path.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf")
    assert json.loads(raw.decode("utf-8"))["disabled"] == ["ipo", "prices"]


def test_other_keys_and_unknown_names_are_kept(tmp_path):
    path = tmp_path / "jobs.json"
    path.write_text(json.dumps({"note": "x", "disabled": ["old_job"], "every_hours": {"gone": 3}}), encoding="utf-8")
    sw.set_enabled("prices", False, path)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data == {"note": "x", "disabled": ["old_job", "prices"], "every_hours": {"gone": 3}}
    sw.set_every("ipo", 5, path)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["note"] == "x" and data["every_hours"] == {"gone": 3, "ipo": 5} and data["disabled"] == ["old_job", "prices"]
    sw.set_enabled("prices", True, path)
    assert json.loads(path.read_text(encoding="utf-8"))["disabled"] == ["old_job"]


def test_disabled_is_written_sorted(tmp_path):
    path = tmp_path / "jobs.json"
    for name in ("prices", "checks", "ipo"):
        sw.set_enabled(name, False, path)
    assert json.loads(path.read_text(encoding="utf-8"))["disabled"] == ["checks", "ipo", "prices"]


def test_no_file_means_every_job_on_and_the_first_write_creates_it(tmp_path):
    path = tmp_path / "not" / "yet" / "jobs.json"
    view = sw.read_switches(path)
    assert view == sw.Switches(False, (), {}, "") and not path.parent.exists()
    result = sw.set_enabled("events", False, path)
    assert result.present and result.disabled == ("events",)
    assert json.loads(path.read_text(encoding="utf-8")) == {"disabled": ["events"]}


def _flip(path: str, name: str) -> None:
    for i in range(20):
        sw.set_enabled(name, i % 2 == 0, path=Path(path))  # ends off


def test_two_processes_switching_different_jobs_both_land(tmp_path):
    path = tmp_path / "jobs.json"
    ctx = multiprocessing.get_context("spawn")
    workers = [ctx.Process(target=_flip, args=(str(path), name)) for name in ("prices", "ipo")]
    for w in workers:
        w.start()
    for w in workers:
        w.join(120)
        assert w.exitcode == 0
    assert json.loads(path.read_text(encoding="utf-8"))["disabled"] == ["ipo", "prices"]
    assert not list(tmp_path.glob("*.lock")) and not list(tmp_path.glob("*.tmp"))


def test_job_names_are_the_supervisors():
    assert sw.JOB_NAMES == tuple(t.name for t in supervisor.TASKS) and len(sw.JOB_NAMES) == 14
    assert sw.MIN_HOURS == 0.25 and sw.MAX_HOURS == 744


def test_the_supervisor_and_the_switches_read_every_shape_the_same_and_never_crash():
    from athena.agent import t_jobs
    from athena.ops import supervisor as sup_mod

    shapes = [
        b'{"disabled": "prices"}', b'{"disabled": 5}', b'{"disabled": "evidence_nse"}', b'{"every_hours": [1]}', b'{"every_hours": {"prices": Infinity}}',
        b'{"every_hours": {"prices": 1e999}}', b'{"every_hours": {"prices": true, "ipo": "6", "derivs": 12}}', b'{"disabled": ["prices", 3, null]}', b"[]", b"{bad",
        b'\xef\xbb\xbf{"disabled": ["ipo"], "every_hours": {"derivs": 12}}', b"{}",
    ]
    import tempfile

    for raw in shapes:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "jobs.json"
            path.write_bytes(raw)
            config = supervisor.load_config(path)
            view = sw.read_switches(path)
            off = {t.name for t in supervisor.TASKS if not supervisor.is_due(t, {}, config, NOW)}
            assert off == set(view.disabled) & set(sw.JOB_NAMES), raw
            for t in supervisor.TASKS:
                row = supervisor.after_run(t, {}, 0, NOW, config)  # neither raises
                assert supervisor.gap_hours(t, config) == pytest.approx(view.every_hours.get(t.name, t.every_hours)), raw
                assert row["next_due"]
            assert {r["name"]: r["enabled"] for r in t_jobs._tasks(config)} == {t.name: t.name not in off for t in supervisor.TASKS}, raw
    assert sup_mod.disabled_names({"disabled": "prices"}) == set()
