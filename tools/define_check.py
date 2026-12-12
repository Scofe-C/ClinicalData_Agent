"""Define-vs-data consistency (stage 2): does a define.xml describe the datasets it accompanies?

The checks follow the categories R Consortium Pilot 7 reports for submitted define/data pairs (mandatory, keys,
length, codelist) plus structure and type. The engine enforces most of them when a spec declares metadata in
validated mode; this check reads only the two artifacts, so it also catches a define and data from different runs
and anything the engine leaves unchecked. Output has the shape of the conformance summaries (tools.core,
tools.adam_checks), so the runner can feed it back in the round.

    uv run python -m tools.define_check <define.xml> <data_dir> [--datasets adsl,adae] --out <report.json>

Rules (core_id):
  DEFINE-DD01 a dataset in the data has no ItemGroupDef          DEFINE-DD06 a text value is longer than its Length
  DEFINE-DD02 a column has no ItemRef in its dataset             DEFINE-DD07 a value lies outside its codelist
  DEFINE-DD03 an ItemRef names a column the data lacks           DEFINE-DD08 the data type does not fit DataType
  DEFINE-DD04 a Mandatory = Yes column has missing values         DEFINE-DD09 a derived column (MethodOID) ... has none
  DEFINE-DD05 the KeySequence columns do not identify records     DEFINE-DD10 no define.xml for the datasets
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import polars as pl
from lxml import etree

VERSION = "define_check 2"
STATUSES = ["SUCCESS", "ISSUE REPORTED", "SKIPPED", "EXECUTION ERROR"]
RULES = {
    "DD01": "Dataset has no ItemGroupDef in define.xml",
    "DD02": "Column has no ItemRef in its dataset's ItemGroupDef",
    "DD03": "ItemRef names a column the dataset does not have",
    "DD04": "Mandatory = Yes column has missing values",
    "DD05": "KeySequence columns do not uniquely identify records",
    "DD06": "Text value is longer than the declared Length",
    "DD07": "Value is outside the column's codelist",
    "DD08": "Column data type does not fit the declared DataType",
    "DD09": "Column declares no origin, or a derived origin without a method",
    "DD10": "No define.xml for the datasets",
}
# ADaM analysis dates are numeric with a date display format, so a Date or Datetime column may be declared integer or
# float (the pilot ADaM define declares all 12 of its *DT variables integer); found in the first live define run
TYPES = {"text": {pl.String}, "integer": {pl.Int8, pl.Int16, pl.Int32, pl.Int64, pl.UInt8, pl.UInt16, pl.UInt32, pl.UInt64,
                                          pl.Float32, pl.Float64, pl.Date, pl.Datetime},
         "float": {pl.Float32, pl.Float64, pl.Int8, pl.Int16, pl.Int32, pl.Int64, pl.Date, pl.Datetime}, "date": {pl.Date, pl.String},
         "datetime": {pl.Datetime, pl.String}, "time": {pl.Time, pl.String}}


class DefineError(RuntimeError):
    pass


def _local(tag: Any) -> str:
    return etree.QName(tag).localname if isinstance(tag, str) else ""


def read_define(path: Path) -> dict[str, Any]:
    """{datasets: {name: {items: [...], keys: [...]}}, codelists: {oid: [values]}} from a Define-XML 2.x file."""
    parser = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False)
    root = etree.parse(str(path), parser).getroot()
    items, codelists, datasets = {}, {}, {}
    for el in root.iter():
        name = _local(el.tag)
        if name == "ItemDef":
            cl = next((c for c in el if _local(c.tag) == "CodeListRef"), None)
            origin = next((c for c in el if _local(c.tag) == "Origin"), None)
            items[el.get("OID")] = {"name": el.get("Name"), "data_type": el.get("DataType"),
                                    "length": int(el.get("Length")) if el.get("Length") else None,
                                    "codelist": cl.get("CodeListOID") if cl is not None else None,
                                    "origin": origin.get("Type") if origin is not None else None}
        elif name == "CodeList":
            codelists[el.get("OID")] = [c.get("CodedValue") for c in el.iter() if c.get("CodedValue") is not None]
    for el in root.iter():
        if _local(el.tag) != "ItemGroupDef":
            continue
        refs = [r for r in el if _local(r.tag) == "ItemRef"]
        cols = []
        for r in refs:
            it = items.get(r.get("ItemOID"))
            if it is None:
                continue
            cols.append(it | {"mandatory": r.get("Mandatory") == "Yes", "key": int(r.get("KeySequence")) if r.get("KeySequence") else None,
                              "method": r.get("MethodOID")})
        datasets[(el.get("Name") or "").lower()] = {"items": cols,
                                                    "keys": [c["name"] for c in sorted((c for c in cols if c["key"]), key=lambda c: c["key"])]}
    return {"datasets": datasets, "codelists": codelists}


def _rows(df: pl.DataFrame, mask: pl.Expr) -> int:
    return int(df.select(mask.fill_null(False).sum()).item())


def evaluate(define: dict[str, Any] | None, data: dict[str, pl.DataFrame]) -> dict[str, Any]:
    issues: list[dict[str, Any]] = []
    ran: dict[str, int] = {k: 0 for k in RULES}
    failed: dict[str, int] = {k: 0 for k in RULES}
    coverage: dict[str, dict[str, int]] = {}

    def add(rule: str, ds: str, n: int, variable: str | None = None) -> None:
        ran[rule] += 1
        if n:
            failed[rule] += 1
            issues.append({"dataset": ds.upper(), "core_id": f"DEFINE-{rule}", "cdisc_rule_id": rule,
                           "message": RULES[rule] + (f": {variable}" if variable else ""), "issues": n})

    if define is None:
        for ds in data:
            add("DD10", ds, 1)
    else:
        for ds, df in sorted(data.items()):
            meta = define["datasets"].get(ds)
            add("DD01", ds, int(meta is None))
            if meta is None:
                continue
            by_name = {c["name"]: c for c in meta["items"]}
            cols = [c for c in df.columns if not c.startswith("_")]
            for c in cols:
                add("DD02", ds, int(c not in by_name), c if c not in by_name else None)
            for name, c in by_name.items():
                if name not in df.columns:
                    add("DD03", ds, 1, name)
                    continue
                s = df[name]
                if c["mandatory"]:
                    add("DD04", ds, s.null_count(), name)
                if c["data_type"] in TYPES:
                    ok = any(s.dtype == t or (isinstance(t, type) and isinstance(s.dtype, t)) for t in TYPES[c["data_type"]])
                    add("DD08", ds, int(not ok and s.dtype != pl.Null), name)
                if c["length"] is not None and s.dtype == pl.String:
                    add("DD06", ds, _rows(df, pl.col(name).str.len_chars() > c["length"]), name)
                if c["codelist"]:
                    allowed = define["codelists"].get(c["codelist"], [])
                    add("DD07", ds, _rows(df, pl.col(name).is_not_null() & ~pl.col(name).cast(pl.String).is_in(allowed)), name)
                add("DD09", ds, int(c["origin"] is None or (c["origin"] == "Derived" and not c["method"])), name)
            keys = [k for k in meta["keys"] if k in df.columns]
            if keys:
                add("DD05", ds, df.height - df.select(keys).unique().height)
            coverage[ds.upper()] = {
                "columns": len(cols), "described": sum(c in by_name for c in cols),
                "with_length": sum(by_name[c]["length"] is not None for c in cols if c in by_name),
                "with_codelist": sum(bool(by_name[c]["codelist"]) for c in cols if c in by_name),
                "derived_with_method": sum(bool(by_name[c]["method"]) for c in cols if c in by_name),
                "mandatory": sum(by_name[c]["mandatory"] for c in cols if c in by_name), "keys": len(meta["keys"])}
    status = {"SUCCESS": sum(1 for k in RULES if ran[k] and not failed[k]), "ISSUE REPORTED": sum(1 for k in RULES if failed[k]),
              "SKIPPED": sum(1 for k in RULES if not ran[k]), "EXECUTION ERROR": 0}
    return {"engine": VERSION, "datasets": {d.upper(): df.height for d, df in sorted(data.items())},
            "rule_status_counts": status, "issues": sorted(issues, key=lambda i: (i["core_id"], i["dataset"], i["message"])),
            "coverage": coverage, "execution_errors": []}


def validate(define_path: Path | None, data_dir: Path, out: Path, datasets: list[str] | None = None) -> dict[str, Any]:
    data = {p.stem.lower(): pl.read_parquet(p) for p in sorted(data_dir.glob("*.parquet"))}
    if datasets is not None:
        data = {k: v for k, v in data.items() if k in datasets}
    define = read_define(define_path) if define_path is not None and define_path.is_file() else None
    res = evaluate(define, data)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(res, indent=1) + "\n", encoding="utf-8")
    return res


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="tools.define_check", description=__doc__.splitlines()[0])
    ap.add_argument("define", type=Path)
    ap.add_argument("data", type=Path)
    ap.add_argument("--datasets", help="comma-separated dataset names (default: every parquet file)")
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args(argv)
    res = validate(a.define, a.data, a.out, [d.strip().lower() for d in a.datasets.split(",")] if a.datasets else None)
    sys.stdout.write(json.dumps({k: res[k] for k in ("engine", "datasets", "rule_status_counts", "issues")}, indent=1) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
