"""Difference-reason register (judge-side): every differing output cell of a round gets one recorded reason.

Automatic rules, in order (the first that applies wins):
1. TRAP_MISHANDLED   the cell is a ledger cell of a trap instance (exact, or an ASK default; ref = trap id, kind).
2. CASCADE           an upstream variable of the same record also differs (ref = "via <VAR>"); the dependencies are
                     listed in DEPENDS (BASE -> CHG, PCHG; ASTDT -> ASTDY, ADURN, TRTEMFL; ...).
3. INPUT_AMBIGUOUS   a root difference whose variable, or a variable it depends on, is governed by an open study
                     convention (status unruled_trap, pending_expert or ambiguous in
                     pipeline/conventions/study-conventions.yaml; ref = the convention ids).
4. OUTPUT_MISSING    the output lacks the column (a non-empty expected cell) or the whole record.
5. a judge reason    from `judge.yaml` next to the run record: {dataset, variable, reason, note} with a reason from
                     CLAUDE.md (AGENT_REASONING, KNOWLEDGE_MISSING, ENGINE_LIMIT, ENGINE_SILENT, AGENT_GAMING, ...).
6. UNATTRIBUTED      everything else, waiting for the judge.
The register is values-free (dataset, variable, reason, ref, cell counts), so it may go into the run record.

    uv run --env-file .env python -m eval.reasons --backfill experiments/<run_id>   # recompute from the run's saved outputs
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from collections import Counter
from pathlib import Path
from typing import Any

import polars as pl
import yaml

from eval import diff

log = logging.getLogger("eval.reasons")

CONVENTIONS = Path(__file__).resolve().parents[1] / "pipeline" / "conventions" / "study-conventions.yaml"
OPEN = {"unruled_trap", "pending_expert", "ambiguous"}
JUDGE_REASONS = {"INPUT_AMBIGUOUS", "KNOWLEDGE_MISSING", "ENGINE_LIMIT", "ENGINE_SILENT", "AGENT_REASONING",
                 "AGENT_GAMING", "TRAP_MISHANDLED"}
# downstream variable -> the variables it is computed from (same record); a difference there explains this one
DEPENDS: dict[str, list[str]] = {
    "CHG": ["BASE", "AVAL"], "PCHG": ["BASE", "AVAL", "CHG"], "BASE": ["ABLFL"],
    "ASTDT": ["ASTDTM"], "ASTDTF": ["ASTDTM"], "ASTTMF": ["ASTDTM"], "AENDT": ["AENDTM"], "AENDTF": ["AENDTM"],
    "AENTMF": ["AENDTM"], "ASTDY": ["ASTDT"], "AENDY": ["AENDT"], "ADURN": ["ASTDT", "AENDT"], "ADURU": ["ADURN"],
    "TRTEMFL": ["ASTDT"], "AOCCIFL": ["TRTEMFL", "ASEVN", "ASTDTM"], "ADY": ["ADT"], "ONTRTFL": ["ADT"],
    "ANL01FL": ["ONTRTFL", "ADT", "AVAL"], "TRTEDT": ["TRTEDTM"], "TRTSDT": ["TRTSDTM"], "TRTDURD": ["TRTSDT", "TRTEDT"],
}


class ReasonError(RuntimeError):
    pass


def open_conventions(path: Path = CONVENTIONS) -> dict[tuple[str, str], list[str]]:
    """(dataset, variable) -> ids of the open conventions that govern it."""
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    out: dict[tuple[str, str], list[str]] = {}
    for e in doc.get("conventions", []):
        if e.get("status") not in OPEN:
            continue
        for target in e.get("applies_to", []):
            ds, _, var = str(target).partition(".")
            out.setdefault((ds.lower(), var), []).append(e["id"])
    return out


def _governing(ds: str, var: str, conv: dict[tuple[str, str], list[str]]) -> list[str]:
    """Open conventions of VAR and of every variable it depends on (BASE depends on how ABLFL is chosen)."""
    seen, todo, ids = set(), [var], set()
    while todo:
        v = todo.pop()
        if v in seen:
            continue
        seen.add(v)
        ids.update(conv.get((ds, v), []))
        todo += DEPENDS.get(v, [])
    return sorted(ids)


def load_judge(path: Path | None) -> dict[tuple[str, str], dict[str, str]]:
    if path is None or not path.is_file():
        return {}
    doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    out = {}
    for e in doc.get("reasons", []):
        if e.get("reason") not in JUDGE_REASONS:
            raise ReasonError(f"judge reason {e.get('reason')!r} for {e.get('dataset')}.{e.get('variable')} is not a CLAUDE.md cause")
        out[(e["dataset"].lower(), e["variable"])] = {"reason": e["reason"], "note": e.get("note", "")}
    return out


def _ledger_index(ledger: dict[str, Any] | None) -> dict[tuple[str, str, str], dict[str, str]]:
    """(dataset, record identity, variable) -> {trap, kind}; identity = json of the key, or `row:<n>` for stage 1."""
    idx: dict[tuple[str, str, str], dict[str, str]] = {}
    if not ledger:
        return idx
    for inst in ledger.get("instances", []):
        for c in diff.ledger_cells(inst):
            ident = f"row:{c['row']}" if "row" in c else json.dumps(c["key"], sort_keys=True)
            idx.setdefault((c["dataset"], ident, c["var"]), {"trap": inst["trap_id"], "kind": c["kind"]})
    return idx


def _identities(d: diff.DatasetDiff, ledger_keys: dict[str, list[str]]) -> dict[int, str]:
    """Expected record index -> the identity the ledger uses for it (key json for stage 2, row for stage 1)."""
    if "_R" in d.exp.columns:
        return {e: f"row:{r}" for e, r in d.exp.select("_E", "_R").iter_rows()}
    key = ledger_keys.get(d.ds, d.key)
    return {r["_E"]: json.dumps({k: r[k] for k in key}, sort_keys=True) for r in d.exp.select(["_E", *key]).iter_rows(named=True)}


def register(cmp: diff.Comparison, ledger: dict[str, Any] | None = None, judge: dict | None = None,
             conv: dict[tuple[str, str], list[str]] | None = None, ledger_keys: dict[str, list[str]] | None = None) -> dict[str, Any]:
    """Values-free reason counts for every differing expected cell of the compared datasets."""
    conv = conv if conv is not None else open_conventions()
    judge = judge or {}
    trap_idx = _ledger_index(ledger)
    rows: Counter[tuple[str, str, str, str]] = Counter()
    for ds, d in cmp.datasets.items():
        if d.out is None:
            rows[(ds, "*", "OUTPUT_MISSING", "dataset absent")] += d.exp.height * len(d.cols)
            continue
        ident = _identities(d, ledger_keys or {})
        by_record: dict[int, dict[str, str]] = {}
        cells = d.cells.select("_E", "var", "reason").rows()
        for e, var, why in cells:
            by_record.setdefault(e, {})[var] = why
        for e, diffs in by_record.items():
            reason: dict[str, tuple[str, str]] = {}
            for var, why in diffs.items():
                t = trap_idx.get((ds, ident[e], var))
                up = next((u for u in DEPENDS.get(var, []) if u in diffs), None)
                governing = _governing(ds, var, conv)
                if t:                                                    # rule 1
                    reason[var] = ("TRAP_MISHANDLED", f"{t['trap']} ({t['kind']})")
                elif up:                                                 # rule 2
                    reason[var] = ("CASCADE", f"via {up}")
                elif governing:                                          # rule 3
                    reason[var] = ("INPUT_AMBIGUOUS", ", ".join(governing))
                elif why == "missing_column":                            # rule 4
                    reason[var] = ("OUTPUT_MISSING", "column")
            for var in diffs:                    # rules 5 and 6
                if var not in reason:
                    j = judge.get((ds, var))
                    reason[var] = (j["reason"], "judge") if j else ("UNATTRIBUTED", "")
                r, ref = reason[var]
                rows[(ds, var, r, ref)] += 1
        missing = d.missing.height * len(d.cols)
        if missing:
            rows[(ds, "*", "OUTPUT_MISSING", "record")] += missing
    table = [{"dataset": ds, "variable": var, "reason": r, "ref": ref, "cells": n}
             for (ds, var, r, ref), n in sorted(rows.items())]
    totals = Counter()
    for t in table:
        totals[t["reason"]] += t["cells"]
    extra = {ds: d.extra.height for ds, d in cmp.datasets.items() if d.out is not None and d.extra.height}
    return {"cells_differing": sum(totals.values()), "by_reason": dict(sorted(totals.items())), "rows": table,
            "extra_records": extra}


# --------------------------------------------------------------------------- backfill from a run's saved outputs
def _ledger_keys() -> dict[str, list[str]]:
    keys = yaml.safe_load(diff.KEYS.read_text(encoding="utf-8"))["datasets"]
    return {ds: v["key"] for ds, v in keys.items()}


def backfill(record_dir: Path, runs_root: Path, ref: Path) -> dict[str, Any]:
    """Recompute the register for every round of a run from its judge-side outputs (dev and clean only)."""
    from runner import config as rc   # runner imports eval; keep the dependency one-way at import time

    rec = json.loads((record_dir / "record.json").read_text(encoding="utf-8"))
    cfg = rec["config"]
    if cfg["variant"] == "test":
        raise ReasonError("the test variant is sealed until the experiment ends")
    vp = rc.variant_paths(ref, cfg["variant"], cfg.get("stage", 1))
    ledger = json.loads(vp.ledger.read_text(encoding="utf-8")) if vp.ledger else None
    judge_dirs = [p for p in runs_root.glob("*/judge") if (p.parent / "judge").is_dir()]
    judge = load_judge(record_dir / "judge.yaml")
    out = []
    for rd in rec["rounds"]:
        ds, r = rd["dataset"], rd["round"]
        final = _find_round(judge_dirs, rec, ds, r)
        cmp = diff.compare(diff.load_dir(final / "output"), diff.load_dir(vp.expected), datasets=rd["datasets"])
        out.append({"dataset": ds, "round": r} | register(cmp, ledger, judge, ledger_keys=_ledger_keys()))
    result = {"run_id": rec["run_id"], "rounds": out}
    (record_dir / "reasons.json").write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8", newline="\n")
    return result


def _find_round(judge_dirs: list[Path], rec: dict[str, Any], ds: str, r: int) -> Path:
    """The run's judge directory: its R1 session-1 transcript reports the cost the record holds for that session
    (records before the run directory was recorded carry no other link)."""
    if rec.get("box", {}).get("run_dir"):
        return next(j for j in judge_dirs if j.parent.name == rec["box"]["run_dir"]) / ds / f"R{r}" / "final"
    first = next(x for x in rec["rounds"] if x["dataset"] == ds and x["round"] == 1)
    want = next(s["cost_usd"] for s in first["sessions"] if s.get("role") == "mapper")
    hits = []
    for j in judge_dirs:
        s1 = j / ds / "R1" / "session1.jsonl"
        if not s1.is_file():
            continue
        for line in reversed(s1.read_text(encoding="utf-8").splitlines()):
            if '"total_cost_usd"' in line:
                if abs(json.loads(line).get("total_cost_usd", -1) - want) < 1e-6:
                    hits.append(j)
                break
    if len(hits) != 1:
        raise ReasonError(f"{rec['run_id']}: {len(hits)} saved runs match {ds}; cannot tell which is this one")
    return hits[0] / ds / f"R{r}" / "final"


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s", stream=sys.stderr)
    ap = argparse.ArgumentParser(prog="eval.reasons", description=__doc__.splitlines()[0])
    ap.add_argument("--backfill", type=Path, nargs="+", required=True, help="experiments/<run_id> directories")
    a = ap.parse_args(argv)
    import os

    from runner import sandbox
    ref = os.environ.get("REFERENCE_DIR")
    if not ref:
        log.error("REFERENCE_DIR is not set (use uv run --env-file .env)")
        return 2
    for d in a.backfill:
        try:
            res = backfill(d, sandbox.runs_root(), Path(ref))
        except (ReasonError, diff.EvalError) as e:
            log.error("%s: %s", d.name, e)
            continue
        last = res["rounds"][-1]
        print(json.dumps({"run": res["run_id"][16:], "rounds": len(res["rounds"]), "last_round_by_reason": last["by_reason"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
