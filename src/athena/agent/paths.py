"""Where Athena's files are.

Every store Athena keeps (``.athena/...``, ``logs/``) is a path relative to the working directory,
so the tools only agree on what they read when they all run from the same place: the repository
root. The ``athena`` command and the MCP server move there when they start; the tools that need
the root as a value read it from here.
"""
from __future__ import annotations

import contextlib
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def enter_root() -> None:
    """Make the repository root the working directory. Does nothing if it cannot be entered."""
    with contextlib.suppress(OSError):
        os.chdir(ROOT)
