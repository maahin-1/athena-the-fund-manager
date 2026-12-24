"""Compiled Python must never be tracked: it carries absolute local paths."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _tracked() -> list[str]:
    # Skip only when git or a git checkout is unavailable (for example a source
    # archive); in a real checkout the check always runs.
    if shutil.which("git") is None:
        pytest.skip("git is not installed")
    try:
        out = subprocess.run(
            ["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True
        ).stdout
    except (subprocess.CalledProcessError, OSError):
        pytest.skip("not inside a git repository")
    return out.splitlines()


def test_no_pycache_folder_is_tracked() -> None:
    bad = [p for p in _tracked() if "/__pycache__/" in f"/{p}"]
    assert bad == [], f"tracked __pycache__ files: {bad[:5]}"


def test_no_pyc_file_is_tracked() -> None:
    bad = [p for p in _tracked() if p.endswith(".pyc")]
    assert bad == [], f"tracked .pyc files: {bad[:5]}"
