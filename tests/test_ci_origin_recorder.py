"""The import-origin recorder of the gates (docs/audit-2026-11-12/git-prep/verify/origin_guard/sitecustomize.py) and its reader (origin_report.py).

The Rust gate failed on CI, on main and on the chat branch alike, because the recorder's log had a line that was not JSON: on Windows, append mode is "seek to the end, then write", so two
Python processes started at once by parallel cargo tests wrote at the same offset and the shorter record overwrote the head of the longer one, leaving its tail as a line of its own (and
losing records outright). These tests run the real recorder in many processes at once and require every record, whole, and they pin that the reader names a torn line instead of skipping it.
No network, no model call; the children write only to a log under tmp_path.
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
VERIFY = ROOT / "docs" / "audit-2026-11-12" / "git-prep" / "verify"
GUARD = VERIFY / "origin_guard"

PROCS = 12
RECORDS = 200
_CHILD = (
    "import os, sitecustomize as s\n"
    f"for i in range({RECORDS}):\n"
    "    s._write({'event': 'exit', 'proc': 'stress', 'pid': os.getpid(), 'i': i, 'pad': 'y' * (i % 97)})\n"
)


def _child_env(log: Path, root: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "ATHENA_ORIGIN_LOG", "ATHENA_EXPECT_ROOT")}
    env.update(PYTHONPATH=str(GUARD), ATHENA_ORIGIN_LOG=str(log), ATHENA_EXPECT_ROOT=str(root), PYTHONDONTWRITEBYTECODE="1")
    return env


def _origin_report():
    spec = importlib.util.spec_from_file_location("origin_report_under_test", VERIFY / "origin_report.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_concurrent_processes_append_every_record_whole(tmp_path: Path) -> None:
    log = tmp_path / "origin.jsonl"
    env = _child_env(log, tmp_path)
    procs = [subprocess.Popen([sys.executable, "-c", _CHILD], env=env) for _ in range(PROCS)]
    assert all(p.wait(timeout=120) == 0 for p in procs)
    lines = [ln for ln in log.read_bytes().split(b"\n") if ln.strip()]
    torn = [ln[:80] for ln in lines if not _is_json(ln)]
    assert not torn, f"{len(torn)} torn record(s), e.g. {torn[:3]}"
    # every child writes its own start and exit record too
    assert len(lines) == PROCS * (RECORDS + 2), "records were lost: two writers took the same end of the log"
    rows = [json.loads(ln) for ln in lines]
    for p in {r["pid"] for r in rows if r.get("proc") == "stress"}:
        assert sorted(r["i"] for r in rows if r.get("proc") == "stress" and r["pid"] == p) == list(range(RECORDS))


def test_a_started_process_is_recorded_with_its_start_and_exit(tmp_path: Path) -> None:
    log = tmp_path / "origin.jsonl"
    subprocess.run([sys.executable, "-c", "pass"], env=_child_env(log, tmp_path), check=True, timeout=60)
    report = _origin_report().summarise(_origin_report().read_rows(log), min_athena=0, min_processes=1, executable=sys.executable)
    assert report["processes_observed"] == 1 and report["processes_ended_normally"] == 1 and report["ok"], report


def test_the_reader_names_a_torn_line_instead_of_skipping_it(tmp_path: Path) -> None:
    log = tmp_path / "origin.jsonl"
    good = json.dumps({"event": "start", "proc": "a", "pid": 1, "argv": ["-c"], "executable": "python.exe"})
    log.write_text(good + "\n" + 'er\\\\.venv\\\\Scripts\\\\python.exe"}' + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match=r"line 2 is not a JSON record"):
        _origin_report().read_rows(log)


def _is_json(line: bytes) -> bool:
    try:
        json.loads(line)
        return True
    except ValueError:
        return False
