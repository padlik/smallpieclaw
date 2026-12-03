"""Import isolation: models.dev association must not pull in the LLM client."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_association_does_not_import_llm_client_or_registry() -> None:
    """A fresh interpreter importing association loads neither llm_client nor model_registry."""
    code = (
        "import sys; import models_dev_association; "
        "bad = [m for m in ('llm_client', 'model_registry') if m in sys.modules]; "
        "sys.exit(1 if bad else 0)"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr


def test_llm_client_alias_matches_shared_endpoints() -> None:
    """The legacy alias is the same object as the shared leaf table."""
    import adapter_endpoints
    import llm_client

    assert llm_client._DEFAULT_ENDPOINTS is adapter_endpoints.DEFAULT_ENDPOINTS
