"""Importing model_effort must not load model_settings or model_registry."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent


def test_model_effort_import_is_isolated() -> None:
    """A fresh interpreter importing model_effort loads neither module."""
    code = (
        "import sys, model_effort\n"
        "bad = [m for m in ('model_settings', 'model_registry') if m in sys.modules]\n"
        "assert not bad, bad\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
