"""``python -m athena.agent`` runs the same command as ``athena``."""
from __future__ import annotations

from athena.agent import cli

if __name__ == "__main__":
    raise SystemExit(cli.main())
