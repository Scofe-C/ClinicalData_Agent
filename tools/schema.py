"""Look up one part of a file format instead of reading a whole JSON Schema (harness v2, P4a U6).

Reads the schemas in the run's `schemas/` directory: yamaa spec, project, function and codelists files,
and the review card.

Usage:
    uv run python -m tools.schema [TYPE]                 # the file type's top-level fields
    uv run python -m tools.schema TYPE NAME              # one definition (e.g. column_class, derivation)
    uv run python -m tools.schema TYPE --search WORD     # definitions whose name or text mentions WORD

TYPE: spec (default), project, function, codelists, card. Output: JSON. Exit status: 0 found, 2 not found.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

FILES = {"spec": "yamaa-spec.schema.json", "project": "yamaa-project.schema.json", "function": "yamaa-function.schema.json",
         "codelists": "yamaa-codelists.schema.json", "card": "review-card.schema.json"}
DESC = 240


def _ref(node: dict[str, Any]) -> str | None:
    r = node.get("$ref")
    return r.split("/")[-1] if isinstance(r, str) else None


def _type(node: dict[str, Any]) -> Any:
    if node.get("x-yamaa-type"):
        return node["x-yamaa-type"]
    if _ref(node):
        return _ref(node)
    for k in ("oneOf", "anyOf"):
        if k in node:
            return {k: [_type(a) for a in node[k]]}
    if node.get("type") == "array" and isinstance(node.get("items"), dict):
        return f"list[{_type(node['items'])}]"
    if "enum" in node:
        return {"enum": node["enum"]}
    if "const" in node:
        return {"const": node["const"]}
    return node.get("type")


def _desc(node: dict[str, Any]) -> str | None:
    d = node.get("description")
    return None if not d else (d if len(d) <= DESC else d[:DESC] + "…")


def compact(node: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if _desc(node):
        out["description"] = _desc(node)
    if "properties" in node:
        req = set(node.get("required", []))
        out["fields"] = {k: {"type": _type(v)} | ({"required": True} if k in req else {})
                         | ({"description": _desc(v)} if _desc(v) else {}) for k, v in node["properties"].items()}
    else:
        out["type"] = _type(node)
    for k in ("oneOf", "anyOf"):
        if k in node:
            out[k] = [compact(a) if not _ref(a) else {"see": _ref(a)} for a in node[k]]
    return out


def load(kind: str, root: Path) -> dict[str, Any]:
    p = root / "schemas" / FILES[kind]
    if not p.is_file():
        raise FileNotFoundError(f"schemas/{FILES[kind]} is not in this directory")
    return json.loads(p.read_text(encoding="utf-8"))


def lookup(kind: str, name: str | None, search: str | None, root: Path) -> dict[str, Any]:
    s = load(kind, root)
    defs = s.get("$defs", {})
    if search:
        w = search.lower()
        hits = sorted(n for n, d in defs.items() if w in n.lower() or w in json.dumps(d).lower())
        return {"type": kind, "search": search, "definitions": hits}
    if name:
        if name not in defs:
            raise KeyError(name)
        return {"type": kind, "definition": name} | compact(defs[name])
    top = defs.get(_ref(s) or "", s)
    return {"type": kind, "title": s.get("title"), "description": _desc(s)} | compact(top) | {"definitions": len(defs)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tools.schema", description=__doc__.splitlines()[0])
    parser.add_argument("kind", nargs="?", default="spec", choices=sorted(FILES))
    parser.add_argument("name", nargs="?")
    parser.add_argument("--search")
    args = parser.parse_args(argv)
    try:
        out = lookup(args.kind, args.name, args.search, Path.cwd())
    except (FileNotFoundError, KeyError) as exc:
        sys.stdout.write(json.dumps({"error": f"not found: {exc}"}) + "\n")
        return 2
    sys.stdout.write(json.dumps(out, indent=1, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
