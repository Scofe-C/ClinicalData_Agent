"""Data profile for agents: distributions, missing values, outliers, date shapes and sample rows.

Agents see data through profiles by default, not full datasets (CLAUDE.md). The profile reads only
files inside the current working directory (the run's sandbox) and refuses any other path.

Inputs:
    an ODM snapshot (.xml): profiled per form, item group and item, with the codelists, data
        types and lengths its metadata declares;
    a dataset (.parquet): profiled per column (for example, the agent's own SDTM output).

--ties lists records of a repeating group (or of one subject in a dataset) that share a date
value, which a sequence number would order arbitrarily. It belongs to the knowledge layer and
is available only when the runner enables it for the run.

Usage:
    uv run python -m tools.profile PATH [--sample N] [--top K] [--ties] [--out FILE]

Output: JSON on stdout (or FILE). Exit status: 0 profiled, 2 refused or unreadable input.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
from pathlib import Path
from typing import Any

import polars as pl
import yamaa
from lxml import etree

TIES_ENV = "CLINICAL_AGENT_TIES"      # set to "1" by the runner where the knowledge layer is on
EXAMPLES = 3
ODM_NS = {"o": "http://www.cdisc.org/ns/odm/v1.3"}
REC_KEYS = ["SubjectKey", "StudyEventOID", "StudyEventRepeatKey", "ItemGroupRepeatKey"]
SHAPES = [                               # date and time shapes, most specific first
    ("YYYY-MM-DDThh:mm:ss", r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}"),
    ("YYYY-MM-DDThh:mm", r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}"),
    ("YYYY-MM-DD", r"\d{4}-\d{2}-\d{2}"),
    ("YYYY-MM", r"\d{4}-\d{2}"),
    ("YYYY", r"\d{4}"),
    ("DD-MON-YYYY", r"\d{1,2}-[A-Za-z]{3}-\d{4}"),
    ("DDMONYYYY", r"\d{1,2}[A-Za-z]{3}\d{4}"),
    ("MM/DD/YYYY", r"\d{1,2}/\d{1,2}/\d{4}"),
]
DATE_TYPES = {"date", "datetime", "partialDate", "partialDatetime", "incompleteDatetime"}
NUM_TYPES = {"integer", "float", "double", "decimal"}


class ProfileError(RuntimeError):
    pass


# --------------------------------------------------------------------------- inputs
def inside_run(path: Path, root: Path | None = None) -> Path:
    """Resolve PATH and refuse anything outside the run's working directory (links resolved)."""
    root = (root or Path.cwd()).resolve()
    p = (root / path).resolve() if not path.is_absolute() else path.resolve()
    if p != root and root not in p.parents:
        raise ProfileError("refused: the profile reads only files inside the run's working directory")
    if not p.is_file():
        raise ProfileError(f"not a file: {path.name}")
    return p


def odm_metadata(xml: Path) -> dict[str, dict[str, Any]]:
    """ItemDef OID -> name, data type, length and codelist values (from the snapshot's own metadata)."""
    parser = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False)
    root = etree.parse(str(xml), parser).getroot()
    codelists = {cl.get("OID"): sorted(i.get("CodedValue") for i in cl.findall("o:CodeListItem", ODM_NS))
                 + sorted(e.get("CodedValue") for e in cl.findall("o:EnumeratedItem", ODM_NS))
                 for cl in root.iter("{%s}CodeList" % ODM_NS["o"])}
    meta = {}
    for it in root.iter("{%s}ItemDef" % ODM_NS["o"]):
        ref = it.find("o:CodeListRef", ODM_NS)
        cl = ref.get("CodeListOID") if ref is not None else None
        meta[it.get("OID")] = {"name": it.get("Name"), "datatype": it.get("DataType"),
                               "length": int(it.get("Length")) if it.get("Length") else None,
                               "codelist": cl, "codelist_values": codelists.get(cl)}
    return meta


# --------------------------------------------------------------------------- column profile
def shape(v: str) -> str:
    for name, rx in SHAPES:
        if re.fullmatch(rx, v):
            return name
    return "other"


def _num(v: str) -> float | None:
    try:
        f = float(v)
    except ValueError:
        return None
    return f if math.isfinite(f) else None


def _quantile(xs: list[float], q: float) -> float:
    pos = (len(xs) - 1) * q
    lo, hi = math.floor(pos), math.ceil(pos)
    return xs[lo] + (xs[hi] - xs[lo]) * (pos - lo)


def _fmt(x: float) -> float | int:
    return int(x) if float(x).is_integer() else round(x, 4)


def column(values: list[str | None], keys: list[str], top: int, meta: dict[str, Any] | None = None,
           null_flagged: int = 0) -> dict[str, Any]:
    """Profile one item or column. values are text; keys say where each value is (for examples)."""
    meta = meta or {}
    present = [(v, k) for v, k in zip(values, keys) if v not in (None, "")]
    counts: dict[str, int] = {}
    for v, _ in present:
        counts[v] = counts.get(v, 0) + 1
    out: dict[str, Any] = {"records": len(values), "present": len(present), "missing": len(values) - len(present),
                           "distinct": len(counts)}
    if null_flagged:
        out["missing_flagged_isnull"] = null_flagged
    if meta:
        out.update({k: meta[k] for k in ("name", "datatype", "length", "codelist") if meta.get(k) is not None})
    out["top"] = [[v, n] for v, n in sorted(counts.items(), key=lambda x: (-x[1], x[0]))[:top]]
    if present:
        out["max_length"] = max(len(v) for v, _ in present)
        if meta.get("length") and out["max_length"] > meta["length"]:
            out["over_length"] = [k for v, k in present if len(v) > meta["length"]][:EXAMPLES]
    nums = [(_num(v), v, k) for v, k in present]
    numeric = meta.get("datatype") in NUM_TYPES or (present and all(n is not None for n, _, _ in nums))
    if numeric and present:
        xs = sorted(n for n, _, _ in nums if n is not None)
        bad = [(v, k) for n, v, k in nums if n is None]
        if bad:
            out["not_numeric"] = {"count": len(bad), "examples": [[v, k] for v, k in bad[:EXAMPLES]]}
        if xs:
            q1, q3 = _quantile(xs, 0.25), _quantile(xs, 0.75)
            lo, hi = q1 - 3 * (q3 - q1), q3 + 3 * (q3 - q1)
            out["numeric"] = {"min": _fmt(xs[0]), "p25": _fmt(q1), "median": _fmt(_quantile(xs, 0.5)), "p75": _fmt(q3),
                              "max": _fmt(xs[-1])}
            far = sorted(((n, v, k) for n, v, k in nums if n is not None and (n < lo or n > hi)), key=lambda x: (x[0], x[2]))
            if far:
                out["outliers"] = {"rule": "outside quartiles +/- 3 IQR", "count": len(far),
                                   "examples": [[v, k] for _, v, k in (far[:2] + far[-1:] if len(far) > EXAMPLES else far)]}
    dated = meta.get("datatype") in DATE_TYPES or bool(meta.get("name") and str(meta["name"]).upper().endswith(("DTC", "DAT", "DATE")))
    if present and (dated or all(shape(v) != "other" for v, _ in present)) and not numeric:
        shapes: dict[str, list[str]] = {}
        for v, k in present:
            shapes.setdefault(shape(v), []).append(k)
        out["date_shapes"] = {s: len(ks) for s, ks in sorted(shapes.items())}
        odd = {s: ks[:EXAMPLES] for s, ks in shapes.items() if s not in ("YYYY-MM-DD", "YYYY-MM-DDThh:mm", "YYYY-MM-DDThh:mm:ss")}
        if odd:
            out["date_shape_examples"] = dict(sorted(odd.items()))
    cl = meta.get("codelist_values")
    if cl is not None:
        outside = [(v, k) for v, k in present if v not in cl]
        out["codelist_size"] = len(cl)
        if outside:
            out["outside_codelist"] = {"count": len(outside), "examples": [[v, k] for v, k in outside[:EXAMPLES]]}
    return out


# --------------------------------------------------------------------------- ties
def ties(df: pl.DataFrame, group: list[str], date_cols: list[str], record: str) -> dict[str, Any]:
    """Records within one group (subject or subject+form) sharing a date value."""
    res = {}
    for c in date_cols:
        d = df.filter(pl.col(c).is_not_null() & (pl.col(c) != ""))
        g = d.group_by([*group, c]).agg(pl.col(record).sort().alias("records")).filter(pl.col("records").list.len() > 1)
        if g.height:
            g = g.sort([*group, c])
            res[c] = {"tie_groups": g.height, "records_in_ties": int(g["records"].list.len().sum()),
                      "examples": [{**{k: r[k] for k in group}, "value": r[c], "records": r["records"]}
                                   for r in g.head(EXAMPLES).to_dicts()]}
    return res


def ties_enabled() -> bool:
    return os.environ.get(TIES_ENV) == "1"


# --------------------------------------------------------------------------- ODM
def _key(r: dict[str, Any]) -> str:
    parts = [r["SubjectKey"], r["StudyEventOID"]]
    if r.get("StudyEventRepeatKey"):
        parts.append(f"event#{r['StudyEventRepeatKey']}")
    if r.get("ItemGroupRepeatKey"):
        parts.append(f"#{r['ItemGroupRepeatKey']}")
    return "/".join(str(p) for p in parts)


def profile_odm(xml: Path, sample: int, top: int, with_ties: bool) -> dict[str, Any]:
    try:
        rows = pl.DataFrame(yamaa.read_odm(str(xml)).to_arrow())
    except yamaa.Error as exc:
        raise ProfileError(f"the engine could not read the ODM: {exc}") from None
    meta = odm_metadata(xml)
    rows = rows.with_columns([pl.col(c).cast(pl.String).fill_null("") for c in REC_KEYS if c in rows.columns])
    rows = rows.with_columns(pl.struct(REC_KEYS).map_elements(_key, return_dtype=pl.String).alias("_KEY"))
    out: dict[str, Any] = {"kind": "odm", "subjects": rows["SubjectKey"].n_unique(), "item_values": rows.height, "groups": []}
    for (form, ig), g in sorted(rows.group_by(["FormOID", "ItemGroupOID"]), key=lambda x: (str(x[0][0]), str(x[0][1]))):
        g = g.sort([*REC_KEYS, "SourceOrdinal"])
        recs = g.select([*REC_KEYS, "_KEY"]).unique(maintain_order=True)
        repeating = bool(recs.filter(pl.col("ItemGroupRepeatKey") != "").height)
        entry: dict[str, Any] = {"form": form, "item_group": ig, "repeating": repeating, "subjects": g["SubjectKey"].n_unique(),
                                 "records": recs.height, "items": {}}
        for item, gi in sorted(g.group_by("ItemOID"), key=lambda x: str(x[0][0])):
            vals = [None if v is None else str(v) for v in gi["Value"].to_list()]
            nulls = int(gi["IsNull"].fill_null("").str.to_lowercase().is_in(["yes", "true", "1"]).sum()) if "IsNull" in gi.columns else 0
            entry["items"][item[0]] = column(vals, gi["_KEY"].to_list(), top, meta.get(item[0]), nulls)
        wide = (g.select(["_KEY", "ItemOID", pl.col("Value").cast(pl.String)])
                .pivot(on="ItemOID", index="_KEY", values="Value", aggregate_function="first"))
        wide = recs.select("_KEY").join(wide, on="_KEY", how="left", maintain_order="left")
        entry["sample_rows"] = wide.head(sample).to_dicts()
        if with_ties and repeating:
            wide_all = recs.join(wide, on="_KEY", how="left", maintain_order="left")
            dcols = [c for c in wide.columns if c != "_KEY" and (meta.get(c, {}).get("datatype") in DATE_TYPES
                                                                  or str(meta.get(c, {}).get("name", "")).upper().endswith(("DTC", "DAT", "DATE")))]
            t = ties(wide_all, ["SubjectKey", "StudyEventOID"], dcols, "_KEY")
            if t:
                entry["ties"] = t
        out["groups"].append(entry)
    return out


# --------------------------------------------------------------------------- datasets
def profile_table(path: Path, sample: int, top: int, with_ties: bool) -> dict[str, Any]:
    df = pl.read_parquet(path)
    text = df.select([pl.col(c).cast(pl.String) for c in df.columns])
    keys = [f"row {i}" for i in range(df.height)]
    if "USUBJID" in df.columns:
        keys = [f"{u}/row {i}" for i, u in enumerate(text["USUBJID"].to_list())]
    out: dict[str, Any] = {"kind": "dataset", "dataset": path.stem.lower(), "records": df.height,
                           "columns": {c: column(text[c].to_list(), keys, top, {"name": c, "datatype":
                                       "float" if df[c].dtype.is_numeric() else None}) for c in df.columns}}
    out["sample_rows"] = text.head(sample).to_dicts()
    if with_ties and "USUBJID" in df.columns:
        t = ties(text.with_row_index("_ROWNO").with_columns(pl.col("_ROWNO").cast(pl.String)), ["USUBJID"],
                 [c for c in df.columns if c.endswith("DTC")], "_ROWNO")
        if t:
            out["ties"] = t
    return out


def profile(path: Path, sample: int = 5, top: int = 10, with_ties: bool = False, root: Path | None = None) -> dict[str, Any]:
    if with_ties and not ties_enabled():
        raise ProfileError("--ties is not available in this run")
    p = inside_run(path, root)
    if p.suffix.lower() == ".xml":
        return profile_odm(p, sample, top, with_ties)
    if p.suffix.lower() == ".parquet":
        return profile_table(p, sample, top, with_ties)
    raise ProfileError("unsupported file type (use an ODM .xml or a .parquet dataset)")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tools.profile", description=__doc__.splitlines()[0])
    parser.add_argument("path", type=Path)
    parser.add_argument("--sample", type=int, default=5, help="sample rows per item group or dataset (max 20)")
    parser.add_argument("--top", type=int, default=10, help="most frequent values per item (max 50)")
    parser.add_argument("--ties", action="store_true", help="records sharing a date value (knowledge layer only)")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    try:
        result = profile(args.path, max(0, min(args.sample, 20)), max(1, min(args.top, 50)), args.ties)
        text = json.dumps(result, indent=1, ensure_ascii=False, default=str) + "\n"
        if args.out:
            out = inside_out(args.out)
            out.write_bytes(text.encode("utf-8"))
            text = json.dumps({"out": out.name}) + "\n"
    except ProfileError as exc:
        sys.stdout.write(json.dumps({"error": str(exc)}) + "\n")
        return 2
    sys.stdout.write(text)
    return 0


def inside_out(path: Path) -> Path:
    """The output file must also stay inside the run's working directory."""
    root = Path.cwd().resolve()
    p = (root / path).resolve()
    if root not in p.parents:
        raise ProfileError("refused: write only inside the run's working directory")
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


if __name__ == "__main__":
    raise SystemExit(main())
