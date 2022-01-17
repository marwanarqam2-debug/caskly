"""Human-readable rendering of the dicts handlers return.

Handlers always return plain dicts (the ``--json`` payload). The text
renderer walks the same structure: a list of dicts becomes a table, a
dict becomes key/value lines, nested structures indent. Domain code
may pre-format values (money, scaled quantities) into strings; the
renderer never guesses at units.
"""

from __future__ import annotations

from typing import Any


def render(data: Any) -> str:
    lines: list[str] = []
    _render(data, 0, lines)
    return "\n".join(lines) if lines else "(nothing)"


def _render(data: Any, indent: int, lines: list[str]) -> None:
    pad = "  " * indent
    if isinstance(data, dict):
        for key, value in data.items():
            label = key.replace("_", " ")
            if isinstance(value, dict | list) and value:
                lines.append(f"{pad}{label}:")
                _render(value, indent + 1, lines)
            elif isinstance(value, list):
                lines.append(f"{pad}{label}: (none)")
            else:
                lines.append(f"{pad}{label}: {_scalar(value)}")
    elif isinstance(data, list):
        if data and all(isinstance(item, dict) for item in data):
            lines.extend(_table(data, pad))
        else:
            for item in data:
                if isinstance(item, dict | list):
                    _render(item, indent, lines)
                else:
                    lines.append(f"{pad}- {_scalar(item)}")
    else:
        lines.append(f"{pad}{_scalar(data)}")


def _scalar(value: Any) -> str:
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "yes" if value else "no"
    return str(value)


def _table(rows: list[dict[str, Any]], pad: str) -> list[str]:
    keys: list[str] = []
    for row in rows:
        for key in row:
            if key not in keys and not isinstance(row[key], dict | list):
                keys.append(key)
    if not keys:
        return [f"{pad}(none)"]
    widths = {
        key: max(len(key), *(len(_scalar(row.get(key))) for row in rows))
        for key in keys
    }
    header = pad + "  ".join(key.ljust(widths[key]) for key in keys).rstrip()
    body = [
        pad
        + "  ".join(_scalar(row.get(key)).ljust(widths[key]) for key in keys).rstrip()
        for row in rows
    ]
    return [header, *body]
