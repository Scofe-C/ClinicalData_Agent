"""Plain helpers for engine probes (imported by the probe test modules)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yamaa

PROBES = Path(__file__).parent
REPO = PROBES.parents[1]


def run(spec: str, **kwargs: Any) -> Any:
    return yamaa.spec(spec).run(**kwargs)


def rows(table: Any) -> list[dict[str, Any]]:
    return table.to_pylist()


def col(table: Any, name: str) -> list[Any]:
    return [r[name] for r in table.to_pylist()]


def by(table: Any, key: str) -> dict[Any, dict[str, Any]]:
    return {r[key]: r for r in table.to_pylist()}


def codes(issues: Any) -> set[tuple[str, str]]:
    """(condition, rule) pairs — asserted instead of message text, which may change."""
    return {(i["condition"], i["rule"]) for i in issues.to_pylist()}


def error_codes(err: yamaa.Error) -> set[tuple[str, str]]:
    return codes(err.issues)


def write(path: str | Path, text: str) -> Path:
    p = Path(path)
    p.write_text(text, encoding="utf-8", newline="\n")
    return p
