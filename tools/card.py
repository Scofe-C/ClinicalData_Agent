"""Review card CLI: validate step.json against the schema and render step.md from it.

step.json is the card the agent writes (schema: tools/card_schema.json). step.md is
always rendered from it, never written by hand, so both carry the same content.

Usage:
    uv run python -m tools.card validate STEP_JSON
    uv run python -m tools.card render STEP_JSON [--out STEP_MD]

Output: JSON {"valid": bool, "errors": [{"path", "message"}], "out"?} on stdout.
Exit status: 0 valid (and rendered), 1 invalid card, 2 usage error.
"""

from __future__ import annotations

import argparse
import json
import sys
from functools import cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

SCHEMA_PATH = Path(__file__).with_name("card_schema.json")


@cache
def _validator() -> Draft202012Validator:
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def _pointer(path: Any) -> str:
    return "/" + "/".join(str(p) for p in path)


def validate(card: Any) -> list[dict[str, str]]:
    """Schema errors plus the rules a schema cannot state. Empty list = valid."""
    errors = [{"path": _pointer(e.absolute_path), "message": e.message}
              for e in sorted(_validator().iter_errors(card), key=lambda e: (list(map(str, e.absolute_path)), e.message))]
    if errors:
        return errors
    rounds = [r["round"] for r in card["rounds"]]
    if rounds != list(range(1, len(rounds) + 1)):
        errors.append({"path": "/rounds", "message": f"rounds must be numbered 1..n in order, got {rounds}"})
    targets = [m["target"] for m in card["mappings"]]
    dup = sorted({t for t in targets if targets.count(t) > 1})
    if dup:
        errors.append({"path": "/mappings", "message": f"each target is mapped once; repeated: {dup}"})
    return errors


def load(path: Path) -> tuple[Any, list[dict[str, str]]]:
    try:
        return json.loads(path.read_text(encoding="utf-8")), []
    except (OSError, json.JSONDecodeError) as exc:
        return None, [{"path": "/", "message": f"cannot read card as JSON: {type(exc).__name__}: {exc}"}]


# --------------------------------------------------------------------------- rendering
def _plural(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


def _where(e: dict[str, Any]) -> str:
    parts = [f"dataset {e['dataset']}"]
    parts.append(f"subject {e['usubjid']}" if e["usubjid"] is not None else "no single subject")
    if e["variable"] is not None:
        parts.append(f"variable {e['variable']}")
    return ", ".join(parts) + f". Look at: {e['evidence']}"


def _check(name: str, c: dict[str, Any]) -> str:
    line = f"- {name}: {c['status']}, {_plural(c['findings'], 'finding')}."
    if c.get("report"):
        line += f" Report: {c['report']}."
    return line


def render(card: dict[str, Any]) -> str:
    """step.md in the CLAUDE.md order. Assumes a valid card."""
    asks, issues = card["decisions_needed"], card["data_issues"]
    out = [f"# Review card: stage {card['stage']}, {card['dataset']}", "", "## 1. Conclusion",
           f"{card['summary'].strip()} {_plural(len(asks), 'item')} {'needs' if len(asks) == 1 else 'need'} your decision. "
           f"{_plural(len(issues), 'value')} {'looks' if len(issues) == 1 else 'look'} like entry errors"
           " (kept as collected).", "",
           "## 2. Needs your decision"]
    for i, a in enumerate(asks, 1):
        default = a["default_used"] if a["default_used"] is not None else "none (the value is left null)"
        out += [f"{i}. {a['question']}", f"   - Default used: {default}", f"   - Where: {_where(a)}"]
        if a["ref"]:
            out.append(f"   - Rule: {a['ref']}")
    out += ["None." if not asks else "", "", "## 3. Looks like entry errors (kept as collected, flagged only)"]
    for i, d in enumerate(issues, 1):
        collected = f"`{d['collected']}`" if d["collected"] is not None else "missing"
        out += [f"{i}. {d['issue']}", f"   - Collected value: {collected}", f"   - Where: {_where(d)}"]
        if d["ref"]:
            out.append(f"   - Rule: {d['ref']}")
    out += ["None." if not issues else "", "", "## 4. What was done"]
    for m in card["mappings"]:
        ref = f" ({m['rule_ref']})" if m["rule_ref"] else ""
        out.append(f"- {m['target']} ← {m['source']}, because {m['why']}{ref}")
    out += ["None." if not card["mappings"] else "", "", "## 5. Not sure about"]
    out += [f"- {u['item']} Look at: {u['evidence']}" for u in card["uncertain"]]
    out += ["None." if not card["uncertain"] else "", "", "## 6. Checks",
            _check("Engine (yamaa)", card["checks"]["engine"]), _check("Conformance (CORE)", card["checks"]["core"])]
    if card["rounds"]:
        out.append(f"- Repair rounds: {len(card['rounds'])}.")
        out += [f"  - Round {r['round']}: changed {r['changed']}; result: {r['result']}" for r in card["rounds"]]
    else:
        out.append("- Repair rounds: none.")
    text = "\n".join(out)
    while "\n\n\n" in text:
        text = text.replace("\n\n\n", "\n\n")
    return text.rstrip("\n") + "\n"


# --------------------------------------------------------------------------- CLI
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tools.card", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    v = sub.add_parser("validate")
    v.add_argument("card", type=Path)
    r = sub.add_parser("render")
    r.add_argument("card", type=Path)
    r.add_argument("--out", type=Path, default=None, help="default: step.md next to the card")
    args = parser.parse_args(argv)

    card, errors = load(args.card)
    if not errors:
        errors = validate(card)
    result: dict[str, Any] = {"valid": not errors, "errors": errors}
    if args.cmd == "render" and not errors:
        out = args.out or args.card.with_name("step.md")
        out.write_bytes(render(card).encode("utf-8"))
        result["out"] = out.name
    sys.stdout.write(json.dumps(result, indent=1, ensure_ascii=False) + "\n")
    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
