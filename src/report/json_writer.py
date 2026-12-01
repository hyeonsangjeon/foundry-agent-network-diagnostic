"""Write or format the machine-readable JSON report."""

from __future__ import annotations

import json
from typing import Any


def format_json(report: dict[str, Any], *, indent: int = 2) -> str:
    """Serialize the full report dict as pretty UTF-8 JSON with a trailing newline."""
    return json.dumps(report, indent=indent, ensure_ascii=False) + "\n"


def write_json(report: dict[str, Any], path: str) -> str:
    """Write the full report dict as pretty JSON. Returns the path."""
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(format_json(report))
    return path
