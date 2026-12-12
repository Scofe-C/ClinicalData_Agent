"""Pre-check: a fixed data review of the collected ODM before any agent sees it (no AI, deterministic).

It never changes a value. It writes a data review listing (one row per finding: check, subject, event, form, item,
value, message) that a data manager would review and that can be given to the mapping agent. Normalizations the rules
allow (controlled-term spacing and case, text dates) are only suggested, in the `suggestion` column.

Generic checks (no study configuration):
  CL01 value not in its codelist; CL02 the same after trimming and case-folding (normalizable)
  DT01 date item not ISO 8601 (complete or partial); DT02 end date before start date in one record;
  DT03 date after the snapshot was created; DT04 birth date after another date of the subject;
  DT05 scheduled visit dates out of visit order
  VS01 vital sign outside a physiological range for its unit; VS02 systolic not above diastolic
  DU01 a record repeated with identical values; DU02 records tie on subject, term and start date
  MV01 a dosing record without an end date; MV02 a missing required demographic (age)
  MU01 more than one box ticked in a tick-box group
  OT01 a coded "other" whose collected term equals another category
  LN01 a value longer than the Length its ItemDef declares
  MD01 metadata and data disagree on what exists: a form or item with data but no definition, a form a visit
       references with no data, an item defined but never filled (study level, subject "*")
Study checks (pipeline/precheck/study-checks.yaml): same_value, first_of, event_date, implies (cross-form).

    uv run python -m tools.precheck inputs/<variant>/odm/snapshot.xml --out listing.parquet [--md listing.md]
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import Any

import polars as pl
import yaml
import yamaa
from lxml import etree

VERSION = "precheck 1"
STUDY_CHECKS = Path(__file__).resolve().parents[1] / "pipeline" / "precheck" / "study-checks.yaml"
ISO = re.compile(r"^\d{4}(-\d{2}(-\d{2}(T\d{2}(:\d{2}(:\d{2}(\.\d+)?)?)?)?)?)?$")
# physiological plausibility by test and unit (adult; generic clinical ranges, not study-specific)
RANGES = {("HEIGHT", "cm"): (120, 220), ("HEIGHT", "in"): (47, 87), ("WEIGHT", "kg"): (30, 250), ("WEIGHT", "lb"): (66, 550),
          ("SYSBP", "mmHg"): (60, 260), ("DIABP", "mmHg"): (30, 160), ("PULSE", "beats/min"): (30, 200),
          ("TEMP", "C"): (34, 42), ("TEMP", "F"): (93, 108)}
COLUMNS = ["check", "subject", "event", "form", "item", "value", "message", "suggestion"]


def metadata(odm: Path) -> dict[str, Any]:
    """Item data types and codelists from the ODM metadata, and the snapshot creation time."""
    root = etree.parse(str(odm), etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=True)).getroot()
    loc = lambda e: etree.QName(e).localname if isinstance(e.tag, str) else ""   # noqa: E731
    items, codelists, forms, form_refs = {}, {}, set(), set()
    for el in root.iter():
        if loc(el) == "ItemDef":
            ref = next((c for c in el if loc(c) == "CodeListRef"), None)
            length = el.get("Length")
            items[el.get("OID")] = {"type": el.get("DataType"), "codelist": ref.get("CodeListOID") if ref is not None else None,
                                    "length": int(length) if length and length.isdigit() else None}
        elif loc(el) == "CodeList":
            codelists[el.get("OID")] = [c.get("CodedValue") for c in el if c.get("CodedValue") is not None]
        elif loc(el) == "FormDef":
            forms.add(el.get("OID"))
        elif loc(el) == "FormRef":
            form_refs.add(el.get("FormOID"))
    return {"items": items, "codelists": codelists, "forms": forms, "form_refs": form_refs,
            "created": (root.get("CreationDateTime") or "")[:10]}


def _study_rows(form: str | None, item: str | None, check: str, message: str) -> pl.DataFrame:
    """A study-level finding (no subject)."""
    return pl.DataFrame({"check": [check], "subject": ["*"], "event": [None], "form": [form], "item": [item], "value": [None],
                         "message": [message], "suggestion": [None]}, schema={c: pl.String for c in COLUMNS})


def _rows(df: pl.DataFrame, check: str, message: str, suggestion: Any = None) -> pl.DataFrame:
    if df.height == 0:
        return pl.DataFrame(schema={c: pl.String for c in COLUMNS})
    return df.select(pl.lit(check).alias("check"), pl.col("SubjectKey").alias("subject"), pl.col("StudyEventOID").alias("event"),
                     pl.col("FormOID").alias("form"), pl.col("ItemOID").alias("item"), pl.col("Value").cast(pl.String).alias("value"),
                     (message if isinstance(message, pl.Expr) else pl.lit(message)).alias("message"),
                     (suggestion if isinstance(suggestion, pl.Expr) else pl.lit(suggestion, dtype=pl.String)).alias("suggestion"))


def _wide(d: pl.DataFrame, form: str) -> pl.DataFrame:
    """One row per record (subject, event, form repeat, item group repeat) with one column per item OID."""
    keys = ["SubjectKey", "StudyEventOID", "StudyEventRepeatKey", "FormOID", "FormRepeatKey", "ItemGroupRepeatKey"]
    f = d.filter(pl.col("FormOID") == form)
    if f.height == 0:
        return pl.DataFrame()
    return f.pivot(on="ItemOID", index=keys, values="Value", aggregate_function="first")


def generic(d: pl.DataFrame, meta: dict[str, Any]) -> list[pl.DataFrame]:
    out = []
    items = meta["items"]
    # CL: codelist conformance (exact), and whether trimming/case-folding would match
    for oid, info in items.items():
        cl = meta["codelists"].get(info["codelist"] or "")
        if not cl:
            continue
        bad = d.filter((pl.col("ItemOID") == oid) & pl.col("Value").is_not_null() & ~pl.col("Value").is_in(cl))
        if bad.height:
            norm = {c.strip().upper(): c for c in cl}
            fix = pl.col("Value").str.strip_chars().str.to_uppercase().replace_strict(norm, default=None)
            out.append(_rows(bad.filter(fix.is_not_null()), "CL02", "Value differs from its codelist term only in spacing or case", fix))
            out.append(_rows(bad.filter(fix.is_null()), "CL01", "Value is not in its codelist"))
    # DT01: date items that are not ISO 8601
    dates = [o for o, i in items.items() if (i["type"] or "").lower() in ("date", "datetime", "partialdate", "partialdatetime")]
    dd = d.filter(pl.col("ItemOID").is_in(dates) & pl.col("Value").is_not_null())
    out.append(_rows(dd.filter(~pl.col("Value").str.contains(ISO.pattern)), "DT01", "Date is not ISO 8601"))
    # DT03: after the snapshot was created
    if meta["created"]:
        out.append(_rows(dd.filter(pl.col("Value").str.contains(ISO.pattern) & (pl.col("Value").str.slice(0, 10) > meta["created"])
                                   & (pl.col("Value").str.len_chars() >= 4)), "DT03", "Date is after the snapshot was created"))
    # DT02: end before start within one record (start/end item pairs by name)
    for form in d["FormOID"].unique().to_list():
        w = _wide(d, form)
        for s in [c for c in w.columns if re.search(r"\.[A-Z]{2}STDTC$", c)]:
            e = s.replace("STDTC", "ENDTC")
            if e in w.columns:
                bad = w.filter(pl.col(s).str.contains(ISO.pattern) & pl.col(e).str.contains(ISO.pattern)
                               & (pl.col(e).str.len_chars() >= 10) & (pl.col(s).str.len_chars() >= 10)
                               & (pl.col(e).str.slice(0, 10) < pl.col(s).str.slice(0, 10)))
                out.append(_rows(bad.with_columns(ItemOID=pl.lit(e), Value=pl.col(e)), "DT02", f"End date is before the start date ({s})"))
            if form == "F.EX" and e in w.columns:   # MV01: dosing period without an end date
                out.append(_rows(w.filter(pl.col(e).is_null()).with_columns(ItemOID=pl.lit(e), Value=pl.lit(None, dtype=pl.String)),
                                 "MV01", "Dosing record has no end date"))
    # DT04: birth date after another date of the subject
    birth = d.filter(pl.col("ItemOID").str.ends_with("BRTHDTC") & pl.col("Value").str.contains(ISO.pattern)).select("SubjectKey", B="Value")
    later = (dd.filter(pl.col("Value").str.contains(ISO.pattern) & ~pl.col("ItemOID").str.ends_with("BRTHDTC"))
             .group_by("SubjectKey").agg(pl.col("Value").str.slice(0, 10).min().alias("FIRST")))
    bb = birth.join(later, on="SubjectKey").filter(pl.col("B").str.slice(0, 10) > pl.col("FIRST"))
    out.append(_rows(d.filter(pl.col("ItemOID").str.ends_with("BRTHDTC")).join(bb.select("SubjectKey"), on="SubjectKey"),
                     "DT04", "Birth date is after another date of the subject"))
    # MV02: a demographic age missing
    dm_subj = d.filter(pl.col("FormOID") == "F.DM").select("SubjectKey", "StudyEventOID", "FormOID").unique()
    has_age = d.filter(pl.col("ItemOID").str.ends_with(".AGE") & pl.col("Value").is_not_null()).select("SubjectKey").unique()
    out.append(_rows(dm_subj.join(has_age, on="SubjectKey", how="anti").with_columns(ItemOID=pl.lit("IT.DM.AGE"), Value=pl.lit(None, dtype=pl.String)),
                     "MV02", "Age is missing"))
    # DT05: scheduled visit dates out of visit order
    v = d.filter((pl.col("FormOID") == "F.VISIT") & pl.col("ItemOID").str.ends_with("SVSTDTC") & ~pl.col("StudyEventOID").str.contains("UNSCHED")
                 & pl.col("Value").str.contains(r"^\d{4}-\d{2}-\d{2}"))
    v = v.with_columns(N=pl.col("StudyEventOID").str.extract(r"SE\.V(\d+(?:_\d+)?)").str.replace("_", ".").cast(pl.Float64, strict=False))
    v = v.sort("SubjectKey", "N").with_columns(PREV=pl.col("Value").shift(1).over("SubjectKey"), NEXT=pl.col("Value").shift(-1).over("SubjectKey"))
    out.append(_rows(v.filter((pl.col("Value") < pl.col("PREV")) | (pl.col("Value") > pl.col("NEXT"))), "DT05",
                     "Visit date is out of order with the neighbouring scheduled visits"))
    # VS: physiological ranges and systolic vs diastolic
    w = _wide(d, "F.VS")
    if w.height:
        for (test, unit), (lo, hi) in RANGES.items():
            r, u = f"IT.VS.{test}.ORRES", f"IT.VS.{test}.ORRESU"
            if r in w.columns and u in w.columns:
                x = pl.col(r).cast(pl.Float64, strict=False)
                bad = w.filter((pl.col(u) == unit) & x.is_not_null() & ((x < lo) | (x > hi)))
                out.append(_rows(bad.with_columns(ItemOID=pl.lit(r), Value=pl.col(r)), "VS01",
                                 f"{test} outside {lo}-{hi} {unit}; check the value and its unit"))
        if {"IT.VS.SYSBP.ORRES", "IT.VS.DIABP.ORRES"} <= set(w.columns):
            sb, db = (pl.col(c).cast(pl.Float64, strict=False) for c in ("IT.VS.SYSBP.ORRES", "IT.VS.DIABP.ORRES"))
            out.append(_rows(w.filter(sb <= db).with_columns(ItemOID=pl.lit("IT.VS.SYSBP.ORRES"), Value=pl.col("IT.VS.SYSBP.ORRES")),
                             "VS02", "Systolic pressure is not above diastolic"))
    # DU01: a whole record repeated (same subject and form, identical item values, different repeat or event)
    for form in d["FormOID"].unique().to_list():
        w = _wide(d, form)
        if not w.height or form in ("F.VISIT",):
            continue
        vals = [c for c in w.columns if c.startswith("IT.") and not c.endswith(("DATE", "SPID"))]
        if not vals:
            continue
        dup = w.filter(pl.len().over(["SubjectKey", "FormOID", *vals]) > 1)
        out.append(_rows(dup.with_columns(ItemOID=pl.lit(vals[0]), Value=pl.col(vals[0])), "DU01",
                         "Record repeats another record of the subject with identical values"))
        # DU02: tie on subject, term and start date (events)
        term = next((c for c in vals if c.endswith("TERM")), None)
        start = next((c for c in vals if c.endswith("STDTC")), None)
        if term and start:
            tie = w.filter((pl.len().over(["SubjectKey", term, start]) > 1) & ~(pl.len().over(["SubjectKey", "FormOID", *vals]) > 1))
            out.append(_rows(tie.with_columns(ItemOID=pl.lit(term), Value=pl.col(term)), "DU02",
                             "Records tie on subject, term and start date"))
    # MU01: more than one tick in a tick-box group (items sharing a prefix, value Y)
    ticks = d.filter(pl.col("ItemOID").str.contains(r"_[A-Z]+$") & (pl.col("Value") == "Y"))
    ticks = ticks.with_columns(G=pl.col("ItemOID").str.replace(r"_[A-Z]+$", ""))
    multi = ticks.filter(pl.len().over(["SubjectKey", "G"]) > 1)
    out.append(_rows(multi, "MU01", "More than one box is ticked in a tick-box group"))
    # OT01: a coded "other" whose collected term equals another category (TERM / DECOD pairs)
    for form in d["FormOID"].unique().to_list():
        w = _wide(d, form)
        for t in [c for c in w.columns if c.endswith("TERM")]:
            dec = t.replace("TERM", "DECOD")
            cl = meta["codelists"].get((items.get(dec) or {}).get("codelist") or "")
            if dec in w.columns and cl:
                cats = [c.upper() for c in cl if c.upper() != "OTHER"]
                bad = w.filter((pl.col(dec).str.to_uppercase() == "OTHER") & pl.col(t).str.strip_chars().str.to_uppercase().is_in(cats))
                out.append(_rows(bad.with_columns(ItemOID=pl.lit(t), Value=pl.col(t)), "OT01",
                                 "Coded as OTHER, but the collected term equals another category"))
    # LN01: a value longer than the Length its ItemDef declares
    for oid, info in items.items():
        if info.get("length") and (info["type"] or "").lower() in ("text", "string", "integer", "float"):
            bad = d.filter((pl.col("ItemOID") == oid) & (pl.col("Value").str.len_chars() > info["length"]))
            out.append(_rows(bad, "LN01", f"Value is longer than the declared length {info['length']}"))
    # MD01: metadata and data disagree on what exists (study level; only when the metadata was read)
    if "forms" not in meta:
        return out
    seen_items = set(d["ItemOID"].unique().to_list())
    seen_forms = set(d["FormOID"].unique().to_list())
    for f in sorted(seen_forms - meta.get("forms", set())):
        out.append(_study_rows(f, None, "MD01", "Form has data but no FormDef in the metadata"))
    for f in sorted(meta.get("form_refs", set()) - seen_forms):
        out.append(_study_rows(f, None, "MD01", "Form is referenced by a visit in the metadata but has no data"))
    for o in sorted(seen_items - set(items)):
        out.append(_study_rows(None, o, "MD01", "Item has data but no ItemDef in the metadata"))
    for o in sorted(set(items) - seen_items):
        out.append(_study_rows(None, o, "MD01", "Item is defined but has no value for any subject"))
    return out


def study(d: pl.DataFrame, spec: dict[str, Any]) -> list[pl.DataFrame]:
    out = []
    val = lambda oid: d.filter((pl.col("ItemOID") == oid) & pl.col("Value").is_not_null())   # noqa: E731
    for c in spec.get("same_value", []):
        a, b = (val(o).group_by("SubjectKey").agg(pl.col("Value").first().alias(o)) for o in c["items"])
        bad = a.join(b, on="SubjectKey").filter(pl.col(c["items"][0]) != pl.col(c["items"][1])).select("SubjectKey")
        out.append(_rows(val(c["items"][1]).join(bad, on="SubjectKey"), c["id"], c["message"]))
    for c in spec.get("first_of", []):
        first = val(c["earliest_of"]).filter(pl.col("Value").str.len_chars() >= 10).group_by("SubjectKey").agg(
            pl.col("Value").str.slice(0, 10).min().alias("E"))
        bad = val(c["item"]).join(first, on="SubjectKey").filter(pl.col("Value").str.slice(0, 10) != pl.col("E"))
        out.append(_rows(bad, c["id"], c["message"]))
    for c in spec.get("event_date", []):
        vd = val(c["visit_date"]).select("SubjectKey", "StudyEventOID", "StudyEventRepeatKey", V="Value")
        bad = val(c["item"]).join(vd, on=["SubjectKey", "StudyEventOID", "StudyEventRepeatKey"], nulls_equal=True).filter(
            pl.col("Value") != pl.col("V")).unique(["SubjectKey", "StudyEventOID", "StudyEventRepeatKey", "FormRepeatKey"])
        out.append(_rows(bad, c["id"], c["message"]))
    for c in spec.get("implies", []):
        hit = val(c["when"]["item"]).filter(pl.col("Value") == c["when"]["equals"])
        ok = set()
        for r in c["requires_any"]:
            x = val(r["item"])
            if "equals" in r:
                x = x.filter(pl.col("Value") == r["equals"])
            ok |= set(x["SubjectKey"].to_list())
        out.append(_rows(hit.filter(~pl.col("SubjectKey").is_in(sorted(ok))), c["id"], c["message"]))
    return out


def run(odm: Path, spec_path: Path = STUDY_CHECKS) -> pl.DataFrame:
    d = yamaa.read_odm(str(odm)).to_polars().select("SubjectKey", "StudyEventOID", "StudyEventRepeatKey", "FormOID", "FormRepeatKey",
                                                    "ItemGroupRepeatKey", "ItemOID", "Value")
    d = d.with_columns(pl.col(c).cast(pl.String) for c in d.columns)
    meta = metadata(odm)
    spec = yaml.safe_load(spec_path.read_text(encoding="utf-8")) if spec_path.is_file() else {}
    parts = [p.cast({c: pl.String for c in COLUMNS}) for p in generic(d, meta) + study(d, spec) if p.height]
    listing = pl.concat(parts) if parts else pl.DataFrame(schema={c: pl.String for c in COLUMNS})
    return listing.unique().sort("check", "subject", "event", "form", "item")


def markdown(listing: pl.DataFrame) -> str:
    lines = ["# Data review listing (pre-check)", "", f"{VERSION}. Findings to review; no value was changed.", "",
             "| check | subject | event | form | item | value | message | suggestion |", "|---|---|---|---|---|---|---|---|"]
    for r in listing.iter_rows(named=True):
        lines.append("| " + " | ".join("" if r[c] is None else str(r[c]).replace("|", "/") for c in COLUMNS) + " |")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="tools.precheck", description=__doc__.splitlines()[0])
    ap.add_argument("odm", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--md", type=Path)
    ap.add_argument("--checks", type=Path, default=STUDY_CHECKS)
    a = ap.parse_args(argv)
    listing = run(a.odm, a.checks)
    a.out.parent.mkdir(parents=True, exist_ok=True)
    listing.write_parquet(a.out)
    if a.md:
        a.md.write_text(markdown(listing), encoding="utf-8")
    sys.stdout.write(f"{listing.height} findings: " + str(dict(listing.group_by("check").len().sort("check").rows())) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
