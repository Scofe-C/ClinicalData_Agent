"""Cross-platform parity: same engine, same results.

`collect` records, on one platform:
  - sanitized engine info (tools.engine) and selftest status;
  - for every yamaa spec/project under the probe roots: run status, issue signature,
    and a SHA-256 of the output (Arrow schema + rows in output order, type-tagged values).
`compare` diffs two collections. Engine fields compared are tools.engine.PARITY_KEYS;
host/platform fields are recorded only.

Usage:
    uv run python -m tools.parity collect --label windows --out build/parity-windows.json
    uv run python -m tools.parity compare build/parity-windows.json build/parity-linux.json
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import logging
import sys
from pathlib import Path
from typing import Any

import yaml
import yamaa

from tools import engine

log = logging.getLogger("tools.parity")

DEFAULT_ROOTS = (Path("tests/engine_probes"), Path("tests/fixtures/engine_tool"))
# Issue fields that describe *what* went wrong. Messages/paths/spans are excluded:
# they are presentation and may legitimately embed platform path separators.
ISSUE_SIGNATURE_FIELDS = ("severity", "phase", "condition", "rule", "spec_paths")
PARITY_SKIP = "# parity: skip"


# --------------------------------------------------------------------------- canonical form
def _tag(v: Any) -> Any:
    """Type-tag a value so int 1, float 1.0 and str '1' never hash the same."""
    if v is None:
        return None
    if isinstance(v, bool):
        return ["bool", v]
    if isinstance(v, int):
        return ["int", v]
    if isinstance(v, float):
        return ["float", repr(v)]  # shortest round-trip repr: exact and platform-independent
    if isinstance(v, (dt.datetime, dt.date, dt.time)):
        return [type(v).__name__, v.isoformat()]
    if isinstance(v, str):
        return ["str", v]
    return [type(v).__name__, repr(v)]


def table_digest(table: Any) -> dict[str, Any]:
    schema = str(table.to_arrow().schema)
    rows = [[_tag(r[c]) for c in table.column_names] for r in table.to_pylist()]
    payload = json.dumps({"schema": schema, "rows": rows}, separators=(",", ":"), ensure_ascii=False)
    return {
        "rows": table.num_rows,
        "columns": list(table.column_names),
        "sha256": hashlib.sha256(payload.encode("utf-8")).hexdigest(),
    }


def issue_signature(issues: Any) -> list[dict[str, Any]]:
    sig = [{k: row.get(k) for k in ISSUE_SIGNATURE_FIELDS} for row in issues.to_pylist()]
    return sorted(sig, key=lambda d: json.dumps(d, sort_keys=True, default=str))


# --------------------------------------------------------------------------- discovery / run
def yamaa_type(path: Path) -> str | None:
    try:
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (yaml.YAMLError, UnicodeDecodeError):
        return None
    if isinstance(doc, dict) and "yamaa" in doc:
        return doc.get("type")
    return None


def skip_reason(path: Path) -> str | None:
    """A file opts out of parity with a '# parity: skip <reason>' line in its header.

    Use only for files that cannot run standalone (e.g. need their project or a
    test-controlled environment); the reason is logged and must say where it is covered.
    """
    for line in path.read_text(encoding="utf-8").splitlines()[:5]:
        if line.startswith(PARITY_SKIP):
            return line[len(PARITY_SKIP):].strip() or "no reason given"
    return None


def discover(roots: list[Path]) -> list[tuple[Path, str]]:
    found: list[tuple[Path, str]] = []
    for root in roots:
        if not root.is_dir():
            log.info("probe root absent, skipped: %s", root.as_posix())
            continue
        for p in sorted(root.rglob("*.yaml")):
            kind = yamaa_type(p)
            if kind not in ("spec", "project"):
                continue
            reason = skip_reason(p)
            if reason:
                log.info("parity skip %s: %s", p.as_posix(), reason)
                continue
            found.append((p, kind))
    return found


def run_one(path: Path, kind: str) -> dict[str, Any]:
    rel = path.as_posix()
    rec: dict[str, Any] = {"type": kind}
    try:
        if kind == "spec":
            run = yamaa.spec(rel).run()
            rec["status"] = run.status
            rec["issues"] = issue_signature(run.issues)
            if run.status == "succeeded":
                rec["output"] = table_digest(run.output)
        else:
            prun = yamaa.project(rel).run()
            rec["status"] = prun.status
            rec["issues"] = issue_signature(prun.issues)
            members = {}
            for name in prun.names:  # run order, which is itself part of the parity contract
                m = prun[name]
                members[name] = {"status": m.status, "issues": issue_signature(m.issues)}
                if m.status == "succeeded":
                    members[name]["output"] = table_digest(m.output)
            rec["members"] = members
    except yamaa.Error as e:
        rec["status"] = "error"
        rec["issues"] = issue_signature(e.issues)
    return rec


def collect(label: str, roots: list[Path]) -> dict[str, Any]:
    st = engine.cmd_selftest()
    results = {p.as_posix(): run_one(p, k) for p, k in discover(roots)}
    return engine.scrub({
        "schema_version": 1,
        "label": label,
        "engine": st["engine"],
        "selftest": {"status": st["status"], "cases": st["cases"]},
        "results": results,
    })


# --------------------------------------------------------------------------- compare
def compare(a: dict[str, Any], b: dict[str, Any]) -> list[str]:
    diffs: list[str] = []
    for k in engine.PARITY_KEYS:
        if a["engine"].get(k) != b["engine"].get(k):
            diffs.append(f"engine.{k}: {a['engine'].get(k)!r} != {b['engine'].get(k)!r}")
    if a["selftest"] != b["selftest"]:
        diffs.append("selftest differs")
    for side, mine, other in (("only in A", a, b), ("only in B", b, a)):
        for key in sorted(set(mine["results"]) - set(other["results"])):
            diffs.append(f"{side}: {key}")
    for key in sorted(set(a["results"]) & set(b["results"])):
        ra, rb = a["results"][key], b["results"][key]
        if ra != rb:
            fields = sorted(f for f in set(ra) | set(rb) if ra.get(f) != rb.get(f))
            diffs.append(f"{key}: differs in {fields}")
    return diffs


# --------------------------------------------------------------------------- CLI
def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s",
                        stream=sys.stderr)
    parser = argparse.ArgumentParser(prog="tools.parity", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p_col = sub.add_parser("collect")
    p_col.add_argument("--label", required=True, help="platform label, e.g. windows / linux")
    p_col.add_argument("--out", type=Path, required=True)
    p_col.add_argument("--root", type=Path, action="append", help="probe root (repeatable)")
    p_cmp = sub.add_parser("compare")
    p_cmp.add_argument("a", type=Path)
    p_cmp.add_argument("b", type=Path)
    args = parser.parse_args(argv)

    if args.command == "collect":
        data = collect(args.label, args.root or list(DEFAULT_ROOTS))
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(data, indent=2, ensure_ascii=False, default=str) + "\n",
                            encoding="utf-8", newline="\n")
        log.info("collected %d results -> %s", len(data["results"]), args.out.as_posix())
        return 0 if data["selftest"]["status"] == "succeeded" else 1

    a = json.loads(args.a.read_text(encoding="utf-8"))
    b = json.loads(args.b.read_text(encoding="utf-8"))
    diffs = compare(a, b)
    for d in diffs:
        print(d)
    log.info("%s vs %s: %d results compared, %d differences",
             a.get("label"), b.get("label"), len(set(a["results"]) & set(b["results"])), len(diffs))
    return 1 if diffs else 0


if __name__ == "__main__":
    sys.exit(main())
