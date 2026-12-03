"""Pure value helpers shared by the catalog presentation surfaces (task 5.3).

`/models` (Telegram HTML) and the prompt/tool plain-text catalog render the
same effective `ModelMetadata` with their own markup; these helpers keep the
logical values identical across them: honest count caps and advisory token
budget bounds that never invent a number.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TypeVar

_T = TypeVar("_T")


def capped(values: Sequence[_T], limit: int) -> tuple[tuple[_T, ...], int]:
    """Return the first ``limit`` values and how many were left out (never silent)."""
    shown = tuple(values[:limit])
    return shown, len(values) - len(shown)


def budget_bound_text(value: int | float | None, *, grouped: bool, unknown: str) -> str:
    """Render one advisory reasoning-token budget bound.

    ``None`` (an absent bound) renders as ``unknown`` — no number is ever
    inferred. Integers may be comma-grouped; floats render as ``str()``.
    """
    if value is None:
        return unknown
    if grouped and isinstance(value, int):
        return f"{value:,}"
    return str(value)


def quote_name(value: str) -> str:
    """Wrap one already-bounded advertised name as a literal ``'...'`` token.

    Backslash is escaped first, then the single quote, so quoted names never
    collide with the unquoted structural markers (``none``, ``toggle``,
    ``budget:``, ``?``, ``+``) and quoting stays unambiguous.
    """
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"
