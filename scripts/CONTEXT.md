# scripts - launch, check and maintenance scripts

Standalone scripts run by hand from the repo root. Each opens with a docstring that shows its usage; read that and stop.

## Read for

| Task | Open |
|---|---|
| Start the terminal, real or fake feed (Windows PowerShell) | `scripts/terminal.ps1` |
| Run every local check before a push | `scripts/check_all.py` |
| Keep agents out of environment files | `scripts/block_env_access.py` |
| CI policy checks | `scripts/ci/check_repo_policy.py`, `scripts/ci/check_workflows.py` |
| Regenerate test fixtures | `scripts/formula_golden.py`, `scripts/make_indicator_vectors.py`, `scripts/make_xbrl_fixtures.py`, `scripts/make_shp_fixtures.py` |
| Seed stores for browser tests | `scripts/seed_fund_fixture.py`, `scripts/seed_derivs_store.py` |
| Audit stored data | `scripts/fund_audit.py`, `scripts/succession_audit.py` |
| Measure the live feed (market hours) | `scripts/terminal-market-check.py`, `scripts/derivs-market-check.py` |

## Do not load

- `scripts/kronos_forecast.py` and `scripts/fund_crosscheck.py`: research tools that need another environment or the network.
- `scripts/athena-valuation-snapshot-task.xml`: a Windows task definition, not code.
- `scripts/ci/safe_checkout.sh`: embedded verbatim in the workflows (the checker enforces equality); change both together.
- Environment files (see `AGENTS.md`).

## Commands

From the repo root:

- `scripts/terminal.ps1 -Fake` (Windows PowerShell; runs until stopped, so start it as a background process; builds first and opens a browser; add `-Port 8701` for another port)
- `python scripts/check_all.py` (add `--fast` to skip Rust and web)
- `python scripts/formula_golden.py --check`
- `python scripts/ci/check_repo_policy.py`
