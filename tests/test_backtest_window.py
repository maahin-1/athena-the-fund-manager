"""The pin of today's default-window numbers. Nothing in this module may be edited to make a change pass: if a test here fails,
the change to the engine, the request or the world is wrong, not the pin (tests/golden/backtest_default.json)."""
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "backtest_golden.py"
GOLDEN = ROOT / "tests" / "golden" / "backtest_default.json"


def load_script():
    spec = importlib.util.spec_from_file_location("backtest_golden", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_recorded_default_runs_are_what_the_engine_gives_now():
    done = subprocess.run(
        [sys.executable, str(SCRIPT), "--check"], capture_output=True, text=True, env={**os.environ, "PYTHONIOENCODING": "utf-8"}, timeout=900
    )
    assert done.returncode == 0, done.stdout + done.stderr


def test_the_recorded_text_is_the_report_python_m_athena_backtest_prints(capsys):
    from athena.backtest.cli import main

    golden = load_script()
    recorded = json.loads(GOLDEN.read_text(encoding="utf-8"))
    world, _ = golden.fake_world()
    for symbol, pinned in recorded["symbols"].items():
        assert main([symbol, "--rule", "both", "--preset", "golden_cross"], factory=lambda years: world) == 0
        assert capsys.readouterr().out == pinned["text"] + "\n"


def test_the_pin_holds_no_market_data():
    from athena.loaders.nse_masters import EQUITY_DATASET

    golden = load_script()
    recorded = json.loads(GOLDEN.read_text(encoding="utf-8"))
    assert set(recorded["symbols"]) == set(golden.SYMBOLS) and all(name.startswith("ZZTEST") for name in recorded["symbols"])
    assert {pinned["source"] for pinned in recorded["symbols"].values()} == {"synthetic"}
    world, sources = golden.fake_world()
    assert {bar.source for symbol in golden.SYMBOLS for bar in world.fetch_bars(symbol)} == {"synthetic"} and set(sources.values()) == {"synthetic"}
    assert EQUITY_DATASET  # the made-up master records are the only instruments the world knows
    assert all(world.resolver.resolve(name).identifier == name for name in golden.SYMBOLS)
