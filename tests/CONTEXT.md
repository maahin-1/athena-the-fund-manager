# tests - the Python test suite

Offline pytest tests built on fakes and fixtures. No test calls a model or a broker; tests that need real data sources are marked `live` and skipped unless run with `--live`.

## Read for

| Task | Open |
|---|---|
| Shared options and the `live` mark | `tests/conftest.py` |
| Fake model replies | `tests/llm_fakes.py` |
| Synthetic price bars | `tests/bar_factory.py` |
| Dashboard fakes | `tests/dash_fakes.py` |
| Filing fixtures | `tests/fund_fixtures.py`, `tests/fixtures/xbrl/`, `tests/fixtures/shp/` |
| Golden cases | `tests/golden/` |
| Model routing | `tests/test_llm_router.py` (skipped by the CI gate), `tests/test_llm_tiers.py` |
| Dashboard launch address | `tests/test_dashboard_launch.py` |
| Brokers and order safety | `tests/test_brokers.py`, `tests/test_brokers_live_gate.py` |
| Backtests | `tests/test_backtest_engine.py`, `tests/test_backtest_cli.py` |
| Data jobs | `tests/test_supervisor.py` |
| Agent entry files | `tests/test_agent_layout.py` |
| CI policy scripts | `tests/test_ci_repo_policy.py`, `tests/test_ci_checkout_identity.py` |

Tests are named `tests/test_<area>.py`; find the one for a module by that name.

## Do not load

- `tests/live/`: needs the network and `--live`; never run in CI.
- `tests/golden/` and `tests/fixtures/` bulk files; open a named case only.
- `.athena/` data and environment files (see `AGENTS.md`).

## Commands

From the repo root:

- `python -m pytest -q`
- `python -m pytest tests/test_supervisor.py -q`
- `python -m pytest -q -k backtest`
- `python scripts/check_all.py --fast` (Python tests plus the formula golden check)

Adding or removing a test changes the counts pinned in `ci/expected-counts.json`. The CI Python gate skips the modules listed in `docs/audit-2026-11-12/git-prep/verify/python-exclusions.json`; count only tests in modules not on that list, and put new tests in a module that is not on it.
