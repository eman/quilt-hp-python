"""What the CLI commands print with: the console, JSON output and number formats."""

from __future__ import annotations

import json
import math
import sys
from enum import StrEnum
from typing import Annotated, Any

import typer
from rich.console import Console

console = Console()


class OutputMode(StrEnum):
    """Script output format."""

    SUMMARY = "summary"
    JSON = "json"


OutputOption = Annotated[
    OutputMode, typer.Option("--output", "-o", help="Output mode: summary or json")
]


def _finite(value: Any) -> Any:
    """``value`` with every non-finite float (NaN, ±Infinity) replaced by None."""
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {k: _finite(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_finite(v) for v in value]
    return value


def print_json(payload: Any, **kwargs: Any) -> None:
    """Write JSON straight to stdout.

    Never route machine-readable output through ``console.print``: Rich would
    parse ``[...]`` in values as markup and soft-wrap long lines, corrupting
    the JSON.
    """
    # NaN/Infinity aren't JSON; a missing reading is written as null.
    text = json.dumps(_finite(payload), indent=2, sort_keys=True, allow_nan=False, **kwargs)
    sys.stdout.write(text + "\n")
    sys.stdout.flush()


def plain(text: str) -> None:
    """Print a line that contains device/room data and no Rich markup."""
    console.print(text, markup=False)


def fmt_c(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.1f}°C"


def fmt_hz(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.1f}Hz"


def fmt_pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.0f}%"


def fmt_w(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.2f}W"


def fmt_lx(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.0f}lx"


def fmt_frac(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.0%}"
