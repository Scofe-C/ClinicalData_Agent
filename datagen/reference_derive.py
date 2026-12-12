"""Judge-side reference derivation of stage-1 SDTM (P3 U3).

Applies the sponsor rulings (pipeline/decisions), the SDTMIG study-day formula and the ASK defaults to the
COLLECTED view of a pool, and rebuilds every SDTM variable in the zero-diff scope.

- Gate: on the clean pools it must reproduce the reference with 0 differences (`check`).
- Use: on trap variants (P3 U4) it produces the expected SDTM, because traps change collected values only.

The collected view is what the ODM carries:
- the design's items;
- the structural keys an agent also has: subject (SITEID, SUBJID), the visit event (VISITNUM), the VS test
  code, and the CRF line order (`_LINE`) of the AE and DS logs.

Design tables are read from `$REFERENCE_DIR/inputs/clean/design/`, the files agents get. Codelists come from the
frozen study build. Every derived value is computed, never copied from the reference.

    uv run --env-file .env python -m datagen.reference_derive [--pool pool80|test80]
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path
from typing import Any

import polars as pl
import yaml

from datagen import build_odm as bo
from datagen.fetch_reference import FetchError, reference_dir

log = logging.getLogger("datagen.reference_derive")
STUDYID = "CDISCPILOT01"                                   # D-001
SITE_PREFIX = "01-"                                        # D-001: USUBJID = "01-" || SITEID || "-" || SUBJID
DOSE_ARM = {0.0: "Pbo", 54.0: "Xan_Lo", 81.0: "Xan_Hi"}    # D-005
LB_KG, IN_CM = 0.4536, 2.54                                # D-009 (sponsor factor, not 0.45359237)
COMPLETERS = (8, 16, 24)                                   # D-012
UNSCHEDULED = "UNSCHEDULED"
ZERO_DIFF = Path(__file__).with_name("zero_diff_scope.yaml")
COVERAGE = Path(__file__).with_name("variable_coverage.yaml")
STRUCTURAL = {"dm": ["USUBJID", "SUBJID"], "ae": ["USUBJID"], "ds": ["USUBJID", "VISITNUM"],
              "ex": ["USUBJID", "VISITNUM"], "sv": ["USUBJID"], "vs": ["USUBJID", "VISITNUM", "VSTESTCD"]}
# USUBJID stands in for the ODM SubjectKey (a join key); the derived USUBJID is rebuilt from SITEID/SUBJID.


class DeriveError(RuntimeError):
    pass


# --------------------------------------------------------------------------- collected view
def collected_view(pool: dict[str, pl.DataFrame], design: dict[str, Any]) -> dict[str, pl.DataFrame]:
    """Only what the ODM carries, plus _ROW (to align with the reference) and _LINE (CRF line order).
    `pool` must already carry the CRF-only fields (build_odm.crf_sources)."""
    designed: dict[str, set[str]] = {}
    for f in design["forms"]:
        specs = f.get("items", []) + f.get("group_items", []) + f.get("test_items", [])
        designed.setdefault(f["domain"], set()).update(v for i in specs for v in (i["var"], i.get("decode_var")) if v)
    out = {}
    for ds, keys in STRUCTURAL.items():
        if ds not in pool:
            continue
        df = pool[ds].with_row_index("_ROW")
        if ds == "ae":    # log line order = the order the generator writes (AESEQ, D-007 by construction)
            df = df.with_columns(pl.col("AESEQ").rank("ordinal").over("USUBJID").alias("_LINE"))
        if ds == "ds":    # repeat key within the visit event
            df = df.with_columns(pl.col("DSSEQ").rank("ordinal").over("USUBJID", "VISITNUM").alias("_LINE"))
        cols = ["_ROW"] + [c for c in ("_LINE",) if c in df.columns] + keys + \
               sorted(c for c in designed.get(ds, set()) if c in df.columns and c not in keys)
        out[ds] = df.select(cols)
    return out


MONTHS = {m: i for i, m in enumerate(("JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"), 1)}


def text_date(v: str) -> str | None:
    """S07 FIX: 'DD-MON-YYYY' / 'UN-MON-YYYY' / 'UN-UNK-YYYY' / 'UNK' -> ISO 8601 at the collected precision."""
    import re
    if v.strip().upper() == "UNK":
        return None
    m = re.fullmatch(r"(\d{2}|UN)-([A-Z]{3})-(\d{4})", v.strip().upper())
    if not m:
        return v
    day, mon, year = m.groups()
    if mon == "UNK" or mon not in MONTHS:
        return year
    return f"{year}-{MONTHS[mon]:02d}" + ("" if day == "UN" else f"-{int(day):02d}")


def read_fix(value: str | None, codelist: dict[str, str] | None, var: str, text_typed: bool) -> str | None:
    """FIXes an agent applies while reading (no effect on clean data):
    S05 coded value -> its decode; H09 CT value trimmed/upper-cased; S07 text date -> ISO 8601."""
    if value is None:
        return None
    if codelist:
        if value in codelist and codelist[value] != value:
            return codelist[value]                                   # S05
        norm = value.strip().upper()
        if value not in codelist and norm in codelist:
            return norm                                              # H09
    if text_typed and var.endswith("DTC"):
        return text_date(value)                                      # S07
    return value


def odm_view(xml: Path, plan: bo.Plan, pool: dict[str, pl.DataFrame], tables: dict[str, pl.DataFrame],
             design: dict[str, Any], metadata: dict[str, Any] | None = None) -> dict[str, pl.DataFrame]:
    """The collected view as the ODM really carries it (P3 U4a): every cell is the value yamaa reads back.

    - Rows: one per reference row, aligned by the generator's provenance (judge-side), so derived output can be
      compared cell by cell.
    - Visit: from the study event. A scheduled event maps through the visit schedule; an unscheduled event
      uses its EDC visit number item.
    - Line order: the item-group repeat key.
    - VS test code: from the item OID.
    A cell the ODM does not carry, or carries as IsNull, is missing, exactly as the agent sees it.
    `pool` must carry the CRF-only fields (build_odm.crf_sources)."""
    import yamaa

    back = {(r["SubjectKey"], r["StudyEventOID"], r["StudyEventRepeatKey"], r["FormOID"], r["ItemGroupOID"],
             r["ItemGroupRepeatKey"], r["ItemOID"]): (r["Value"] if r["ValuePresent"] else None)
            for r in yamaa.read_odm(str(xml)).to_pylist()}
    sched = dict(zip(tables["visit_schedule"]["STUDYEVENTOID"].to_list(), tables["visit_schedule"]["VISITNUM"].to_list()))
    unsched = design["events"]["unscheduled"]["oid"]
    unsvis = next((i["oid"] for f in design["forms"] for i in f.get("items", []) if i.get("only_event") == "unscheduled"), None)
    vis_form = next((f for f in design["forms"] if any(i.get("only_event") for i in f.get("items", []))), None)
    subject_of = {}
    cells: dict[tuple[str, int], dict[str, Any]] = {}
    for inst in plan.instances:
        if inst.event == unsched and vis_form is not None:
            raw = back.get((inst.subject, inst.event, inst.event_repeat, vis_form["oid"], vis_form["group"]["oid"], None, unsvis))
            visitnum = float(raw) if raw is not None else None
        else:
            visitnum = sched.get(inst.event)
        for oid, _val, ds, row, var in inst.items:
            real = oid.removeprefix(bo.ALIAS)
            c = cells.setdefault((ds, row), {"_LINE": int(inst.group_repeat) if inst.group_repeat else None})
            raw = back.get((inst.subject, inst.event, inst.event_repeat, inst.form, inst.group, inst.group_repeat, real))
            spec = plan.items.get(real)
            # an item whose decode is itself a variable (ARMCD -> ARM) keeps its code; only plain coded items decode
            cl = (metadata or {}).get("codelists", {}).get(spec.codelist) if spec and spec.codelist and not spec.decode_var else None
            text_typed = bool(metadata) and metadata["items"].get(real, {}).get("DataType") == "text"
            c[var] = read_fix(raw, cl, var, text_typed)
            c["_EVENT"] = f"{inst.event}#{inst.event_repeat or ''}"
            c["VISITNUM"] = visitnum
            if real.startswith("IT.VS.") and real.count(".") == 3:
                c["VSTESTCD"] = real.split(".")[2]
            subject_of[(ds, row)] = inst.subject
    designed: dict[str, set[str]] = {}
    for f in design["forms"]:
        specs = f.get("items", []) + f.get("group_items", []) + f.get("test_items", [])
        designed.setdefault(f["domain"], set()).update(v for i in specs for v in (i["var"], i.get("decode_var")) if v)
    key_of = {"-".join(str(r[k]) for k in design["subject_key"]): r["USUBJID"] for r in pool["dm"].to_dicts()}
    out = {}
    for ds, keys in STRUCTURAL.items():
        if ds not in pool:
            continue
        ref = pool[ds]
        cols = sorted(c for c in designed.get(ds, set()) if c in ref.columns and c not in keys)
        rows = []
        for i in range(ref.height):
            c = cells.get((ds, i))
            if c is None:
                raise DeriveError(f"{ds}: a reference row has nothing in the ODM")
            r = {"_ROW": i, "USUBJID": key_of[subject_of[(ds, i)]], **{k: c.get(k) for k in cols}}
            if ds == "dm":
                r["SUBJID"] = subject_of[(ds, i)].split("-", 1)[1]
            if "VISITNUM" in keys:
                r["VISITNUM"] = c.get("VISITNUM")
            r["_EVENT"] = c.get("_EVENT")   # the study event (+ repeat) of the record: links the records of a visit
            if ds == "vs":
                r["VSTESTCD"] = c.get("VSTESTCD")
            if ds in ("ae", "ds"):
                r["_LINE"] = c.get("_LINE")
            rows.append(r)
        schema = {"_ROW": pl.UInt32, "USUBJID": pl.String, "SUBJID": pl.String, "VISITNUM": pl.Float64,
                  "VSTESTCD": pl.String, "_LINE": pl.Int64}
        df = pl.DataFrame(rows, schema={k: schema.get(k, pl.String) for k in rows[0]} if rows else None, orient="row") if rows else None
        if df is None:
            continue
        df = df.with_columns([pl.col(c).cast(ref.schema[c], strict=False) for c in cols if ref.schema[c] != pl.String])
        out[ds] = df
    return out


# --------------------------------------------------------------------------- helpers
def _date(c: str) -> pl.Expr:
    return pl.when(pl.col(c).str.len_chars() >= 10).then(
        pl.col(c).str.slice(0, 10).str.to_date("%Y-%m-%d", strict=False)).otherwise(None)


def study_day(dtc: str, ref: str) -> pl.Expr:
    """SDTMIG: on/after the reference = difference + 1; before = difference; partial date -> null."""
    diff = (_date(dtc) - _date(ref)).dt.total_days()
    return pl.when(diff >= 0).then(diff + 1).otherwise(diff).cast(pl.Float64)


def _num_text(v: float | None) -> str | None:
    return None if v is None else bo.fmt(v)


def _seq(df: pl.DataFrame, order: list[str]) -> pl.Expr:
    return pl.int_range(1, pl.len() + 1).over("USUBJID", order_by=order).cast(pl.Float64)


# --------------------------------------------------------------------------- derivation
def race(boxes: dict[str, str]) -> pl.Expr:
    """SDTMIG DM: the ticked race; MULTIPLE when more than one box is ticked (others go to SUPPDM)."""
    ticked = pl.sum_horizontal(*[(pl.col(c) == "Y").fill_null(False).cast(pl.Int32) for c in boxes])
    one = pl.coalesce([pl.when(pl.col(c) == "Y").then(pl.lit(v)) for c, v in boxes.items()])
    return pl.when(ticked > 1).then(pl.lit("MULTIPLE")).when(ticked == 1).then(one).otherwise(None)


def derive(view: dict[str, pl.DataFrame], tables: dict[str, pl.DataFrame], codelists: dict[str, dict[str, str]],
           design: dict[str, Any], empty: dict[str, list[str]]) -> dict[str, pl.DataFrame]:
    """`empty`: columns submitted as all missing (variable_coverage basis `empty`)."""
    dm, ex, ds, sv, ae, vs = (view.get(k) for k in ("dm", "ex", "ds", "sv", "ae", "vs"))
    boxes = next((s["columns"] for s in design.get("crf_sources", []) if s.get("checkboxes") == "RACE"), {})
    out: dict[str, pl.DataFrame] = {}
    sched = tables["visit_schedule"]
    visit_name = dict(zip(sched["VISITNUM"].to_list(), sched["VISIT"].to_list()))
    visit_day = dict(zip(sched["VISITNUM"].to_list(), sched["VISITDY"].to_list()))
    if sv is not None and "_EVENT" in sv.columns and sv["VISITNUM"].null_count():
        # S04 ASK default (catalog): an unscheduled visit without a number gets the preceding scheduled
        # VISITNUM + 0.01 x k (k-th such visit since it), by visit date. Applied to every record of that visit.
        fill = {}
        for (usubjid,), g in sv.group_by(["USUBJID"], maintain_order=True):
            last, k = None, 0
            for r in g.sort("SVSTDTC", "_ROW").to_dicts():
                if r["VISITNUM"] is not None and r["VISITNUM"] in visit_name:
                    last, k = r["VISITNUM"], 0
                elif r["VISITNUM"] is None:
                    k += 1
                    fill[(usubjid, r["_EVENT"])] = None if last is None else round(last + 0.01 * k, 4)
        def fill_visit(df: pl.DataFrame | None) -> pl.DataFrame | None:
            if df is None or "_EVENT" not in df.columns:
                return df
            keys = pl.DataFrame([{"USUBJID": u, "_EVENT": e, "_FILL": v} for (u, e), v in fill.items()],
                                schema={"USUBJID": pl.String, "_EVENT": pl.String, "_FILL": pl.Float64})
            return df.join(keys, on=["USUBJID", "_EVENT"], how="left").with_columns(
                pl.coalesce(["VISITNUM", "_FILL"]).alias("VISITNUM")).drop("_FILL")
        sv, ex, ds, vs = (fill_visit(x) for x in (sv, ex, ds, vs))

    def visit_cols(df: pl.DataFrame) -> pl.DataFrame:  # D-008
        sch = pl.col("VISITNUM").is_in(list(visit_name))
        return df.with_columns(
            pl.when(sch).then(pl.col("VISITNUM").replace_strict(visit_name, default=None))
            .otherwise(pl.concat_str([pl.lit(UNSCHEDULED + " "), pl.col("VISITNUM").map_elements(_num_text, return_dtype=pl.String)]))
            .alias("VISIT"),
            pl.when(sch).then(pl.col("VISITNUM").replace_strict(visit_day, default=None, return_dtype=pl.Float64))
            .otherwise(None).alias("VISITDY"))

    # ---- DM (D-001..D-005, C02 default: RFSTDTC = first dose)
    exs = ex.group_by("USUBJID").agg(pl.col("EXSTDTC").drop_nulls().min().alias("RFXSTDTC"),
                                     pl.col("EXENDTC").drop_nulls().max().alias("RFXENDTC"),
                                     pl.col("EXDOSE").max().alias("_MAXDOSE")) if ex is not None else None
    disp = ds.filter(pl.col("DSCAT") == "DISPOSITION EVENT").group_by("USUBJID").agg(pl.col("DSSTDTC").max().alias("_DISP"))
    arm = codelists.get("CL.ARM", {})
    d = dm.join(exs, on="USUBJID", how="left").join(disp, on="USUBJID", how="left")
    if "AGE" in d.columns:   # C03 ASK default: a missing collected AGE is derived at RFSTDTC (= first dose)
        born, at = _date("BRTHDTC"), _date("RFXSTDTC")
        years = (at.dt.year() - born.dt.year() - ((at.dt.month() * 100 + at.dt.day()) < (born.dt.month() * 100 + born.dt.day())).cast(pl.Int32))
        d = d.with_columns(pl.coalesce([pl.col("AGE"), years.cast(d.schema["AGE"])]).alias("AGE"))
    d = d.with_columns(
        pl.lit(STUDYID).alias("STUDYID"), pl.lit("DM").alias("DOMAIN"), pl.lit("YEARS").alias("AGEU"),
        pl.concat_str([pl.lit(SITE_PREFIX), pl.col("SITEID"), pl.lit("-"), pl.col("SUBJID")]).alias("_USUBJID"),
        pl.col("RFXSTDTC").alias("RFSTDTC"),                                            # C02 default (unruled)
        pl.when(pl.col("ARMCD").is_not_null()).then(pl.col("_DISP")).otherwise(None).alias("RFENDTC"),   # D-003
        pl.when(pl.col("DTHDTC").is_not_null()).then(pl.lit("Y")).otherwise(None).alias("DTHFL"),        # D-004
        pl.when(pl.col("ARMCD").is_null()).then(pl.lit("SCREEN FAILURE")).otherwise(None).alias("ARMNRS"),
        pl.when(pl.col("ARMCD").is_not_null()).then(pl.col("_MAXDOSE").replace_strict(DOSE_ARM, default=None))
        .otherwise(None).alias("ACTARMCD"))
    d = d.with_columns(pl.col("ACTARMCD").replace_strict(arm, default=None).alias("ACTARM"), race(boxes).alias("RACE"),
                       pl.col("ARMCD").replace_strict(arm, default=None).alias("ARM"),   # D-005: decode in CL.ARM
                       study_day("DMDTC", "RFSTDTC").alias("DMDY"))
    out["dm"] = d
    ref = d.select("USUBJID", "_USUBJID", "RFSTDTC", "RFXSTDTC")

    def base(df: pl.DataFrame, domain: str) -> pl.DataFrame:
        return df.join(ref, on="USUBJID", how="left").with_columns(pl.lit(STUDYID).alias("STUDYID"), pl.lit(domain).alias("DOMAIN"))

    # ---- AE (D-007 line order; --DY)
    a = base(ae, "AE").with_columns(_seq(ae, ["_LINE"]).alias("AESEQ"), study_day("AESTDTC", "RFSTDTC").alias("AESTDY"),
                                    study_day("AEENDTC", "RFSTDTC").alias("AEENDY"))
    out["ae"] = a
    # ---- EX (D-006, D-007, D-008)
    consts = dict(zip(tables["study_constants"]["VARIABLE"].to_list(), tables["study_constants"]["VALUE"].to_list()))
    e = visit_cols(base(ex, "EX")).with_columns(
        _seq(ex, ["EXSTDTC", "VISITNUM"]).alias("EXSEQ"),
        pl.when(pl.col("EXDOSE") == 0).then(pl.lit("PLACEBO")).otherwise(pl.lit("XANOMELINE")).alias("EXTRT"),
        *[pl.lit(v).alias(k) for k, v in consts.items()],
        study_day("EXSTDTC", "RFSTDTC").alias("EXSTDY"), study_day("EXENDTC", "RFSTDTC").alias("EXENDY"))
    out["ex"] = e
    # ---- DS (D-007: DSSTDTC, ties by CRF line order within the visit)
    out["ds"] = visit_cols(base(ds, "DS")).with_columns(_seq(ds, ["DSSTDTC", "VISITNUM", "_LINE"]).alias("DSSEQ"),
                                                        study_day("DSSTDTC", "RFSTDTC").alias("DSSTDY"))
    # ---- SV (D-008)
    out["sv"] = visit_cols(base(sv, "SV")).with_columns(pl.col("SVSTDTC").alias("SVENDTC"))
    # ---- VS (D-007, D-009, D-010, D-013)
    tests = tables["vs_tests"]
    tpts = tables["vs_timepoints"]
    v = visit_cols(base(vs, "VS")).join(tests, on="VSTESTCD", how="left").join(tpts, on="VSTPT", how="left")
    x = pl.col("VSORRES").cast(pl.Float64, strict=False)
    conv = (pl.when((pl.col("VSTESTCD") == "HEIGHT") & (pl.col("VSORRESU") == "IN")).then(x * IN_CM)
            .when((pl.col("VSTESTCD") == "WEIGHT") & (pl.col("VSORRESU") == "LB")).then(x * LB_KG)
            .when((pl.col("VSTESTCD") == "TEMP") & (pl.col("VSORRESU") == "F")).then((x - 32) * 5 / 9)
            .otherwise(x)).round(2)
    v = v.with_columns(conv.alias("VSSTRESN"))
    v = v.with_columns(
        pl.col("VSSTRESN").map_elements(_num_text, return_dtype=pl.String).alias("VSSTRESC"),
        pl.when(pl.col("VSORRES").is_null()).then(None).otherwise(pl.col("VSSTRESU")).alias("VSSTRESU"),
        pl.when((pl.col("VISIT") == "BASELINE") & pl.col("VSORRES").is_not_null()).then(pl.lit("Y")).otherwise(None).alias("VSBLFL"),
        _seq(vs, ["VSTESTCD", "VISITNUM", "VSTPTNUM"]).alias("VSSEQ"),
        study_day("VSDTC", "RFSTDTC").alias("VSDY"))
    out["vs"] = v
    # ---- SUPPAE (D-011): ISO-text comparison, missing start -> N
    q = tables["supp_qualifiers"]
    qmeta = {(r["RDOMAIN"], r["QNAM"]): r for r in q.to_dicts()}
    m = qmeta[("AE", "AETRTEM")]
    out["suppae"] = a.select(
        pl.lit(STUDYID).alias("STUDYID"), pl.lit("AE").alias("RDOMAIN"), "USUBJID", pl.lit(m["IDVAR"]).alias("IDVAR"),
        pl.col("AESEQ").map_elements(_num_text, return_dtype=pl.String).alias("IDVARVAL"), pl.lit("AETRTEM").alias("QNAM"),
        pl.lit(m["QLABEL"]).alias("QLABEL"),
        pl.when(pl.col("AESTDTC").is_not_null() & pl.col("RFXSTDTC").is_not_null() & (pl.col("AESTDTC") >= pl.col("RFXSTDTC")))
        .then(pl.lit("Y")).otherwise(pl.lit("N")).alias("QVAL"),
        pl.lit(m["QORIG"]).alias("QORIG"), pl.lit(m["QEVAL"]).alias("QEVAL"))
    # ---- SUPPDM (D-012): COMPLTn exists iff the subject has visit WEEK n
    sv_named = out["sv"].select("USUBJID", "VISIT")
    rows = []
    for n in COMPLETERS:
        if ("DM", f"COMPLT{n}") not in qmeta:
            continue
        m = qmeta[("DM", f"COMPLT{n}")]
        who = sv_named.filter(pl.col("VISIT") == f"WEEK {n}").select("USUBJID").unique()
        rows.append(who.select(
            pl.lit(STUDYID).alias("STUDYID"), pl.lit("DM").alias("RDOMAIN"), "USUBJID",
            pl.lit(m["IDVAR"], dtype=pl.String).alias("IDVAR"), pl.lit(None, dtype=pl.String).alias("IDVARVAL"),
            pl.lit(f"COMPLT{n}").alias("QNAM"), pl.lit(m["QLABEL"]).alias("QLABEL"), pl.lit("Y").alias("QVAL"),
            pl.lit(m["QORIG"]).alias("QORIG"), pl.lit(m["QEVAL"], dtype=pl.String).alias("QEVAL")))
    multi = d.filter(pl.col("RACE") == "MULTIPLE") if boxes else d.head(0)
    for r in multi.to_dicts():   # C04 FIX (SDTMIG DM): each ticked race in SUPPDM, QNAM RACEn in CRF order
        for n, value in enumerate([v for c, v in boxes.items() if r.get(c) == "Y"], start=1):
            m = qmeta.get(("DM", f"RACE{n}"))
            if m is None:
                raise DeriveError(f"supp_qualifiers has no RACE{n}")
            rows.append(pl.DataFrame([{"STUDYID": STUDYID, "RDOMAIN": "DM", "USUBJID": r["USUBJID"], "IDVAR": m["IDVAR"],
                                       "IDVARVAL": None, "QNAM": f"RACE{n}", "QLABEL": m["QLABEL"], "QVAL": value,
                                       "QORIG": m["QORIG"], "QEVAL": m["QEVAL"]}], schema={c: pl.String for c in (
                "STUDYID", "RDOMAIN", "USUBJID", "IDVAR", "IDVARVAL", "QNAM", "QLABEL", "QVAL", "QORIG", "QEVAL")}))
    supp_cols = {c: pl.String for c in ("STUDYID", "RDOMAIN", "USUBJID", "IDVAR", "IDVARVAL", "QNAM", "QLABEL", "QVAL", "QORIG", "QEVAL")}
    out["suppdm"] = pl.concat(rows) if rows else pl.DataFrame(schema=supp_cols)
    # the derived USUBJID replaces the join key everywhere
    for k in out:
        if k in ("suppae", "suppdm"):
            out[k] = out[k].join(ref.select("USUBJID", "_USUBJID"), on="USUBJID", how="left") \
                .with_columns(pl.col("_USUBJID").alias("USUBJID")).drop("_USUBJID")
        elif k != "dm":
            out[k] = out[k].with_columns(pl.col("_USUBJID").alias("USUBJID"))
    out["dm"] = out["dm"].with_columns(pl.col("_USUBJID").alias("USUBJID"))
    for k, cols in empty.items():
        if k in out:
            out[k] = out[k].with_columns([pl.lit(None, dtype=pl.String).alias(c) for c in cols])
    return out


def empty_columns() -> dict[str, list[str]]:
    cov = yaml.safe_load(COVERAGE.read_text(encoding="utf-8"))
    return {ds: [c for c, b in cols.items() if b == "empty"] for ds, cols in cov.get("datasets", {}).items()}


# --------------------------------------------------------------------------- comparison
def _norm(s: pl.Series) -> pl.Series:
    if s.dtype.is_numeric():
        return s.map_elements(_num_text, return_dtype=pl.String)
    return s.cast(pl.String)


def check(pool: dict[str, pl.DataFrame], derived: dict[str, pl.DataFrame], scope: dict[str, Any]) -> dict[str, Any]:
    """Cell-by-cell comparison with the reference inside the zero-diff scope (values-free)."""
    ign_cols = {(e.get("dataset"), e["column"]) for e in scope.get("ignore_columns", [])}
    ign_ds = {e["dataset"] for e in scope.get("ignore_datasets", [])}
    res: dict[str, Any] = {}
    for ds, ref in sorted(pool.items()):
        if ds in ign_ds:
            continue
        der = derived.get(ds)
        if der is None:
            res[ds] = {"missing_dataset": True}
            continue
        cols = [c for c in ref.columns if (ds, c) not in ign_cols and (None, c) not in ign_cols]
        if ds.startswith("supp"):
            for e in scope.get("ignore_records", []):
                if e["dataset"] == ds:
                    ref = ref.filter(~pl.all_horizontal(pl.col(k) == v for k, v in e["where"].items()))
            key = ["USUBJID", "QNAM", "IDVARVAL"]
            a = ref.select([_norm(ref[c]).alias(c) for c in cols])
            b = der.select([_norm(der[c]).alias(c) if c in der.columns else pl.lit(None, dtype=pl.String).alias(c) for c in cols])
            j = a.join(b, on=key, how="full", nulls_equal=True, suffix="_d", coalesce=True)
            extra = j.filter(pl.col("STUDYID").is_null()).height
            missing = j.filter(pl.col("STUDYID_d").is_null()).height
            both = j.filter(pl.col("STUDYID").is_not_null() & pl.col("STUDYID_d").is_not_null())
            cells = {c: both.filter(~((pl.col(c) == pl.col(f"{c}_d")).fill_null(False) | (pl.col(c).is_null() & pl.col(f"{c}_d").is_null()))).height
                     for c in cols if c not in key}
            res[ds] = {"records": ref.height, "extra": extra, "missing": missing, "differ": {c: n for c, n in cells.items() if n}}
            continue
        der = der.sort("_ROW")
        if der.height != ref.height:
            res[ds] = {"rows": ref.height, "derived_rows": der.height}
            continue
        differ = {}
        for c in cols:
            if c not in der.columns:
                differ[c] = "not derived"
                continue
            a, b = _norm(ref[c]), _norm(der[c])
            n = int((~((a == b).fill_null(False) | (a.is_null() & b.is_null()))).sum())
            if n:
                differ[c] = n
        res[ds] = {"rows": ref.height, "columns": len(cols), "differ": differ}
    ok = all(not v.get("differ") and not v.get("missing_dataset") and not v.get("extra") and not v.get("missing")
             and "derived_rows" not in v for v in res.values())
    return {"ok": ok, "datasets": res}


def run(ref: Path, pool: str) -> dict[str, Any]:
    design = yaml.safe_load(bo.DESIGN.read_text(encoding="utf-8"))
    frames = bo.load_pool(ref / pool / "sdtm")
    design_dir = bo.variant_dir(ref) / "design"
    meta = ref / "odm" / "metadata-study.json"
    if not design_dir.is_dir() or not meta.is_file():
        raise DeriveError("inputs/clean/design or odm/metadata-study.json missing (run datagen.build_odm and build_inputs)")
    tables = {p.stem: pl.read_parquet(p) for p in sorted(design_dir.glob("*.parquet"))}
    codelists = json.loads(meta.read_text(encoding="utf-8"))["codelists"]
    import tempfile

    st = bo.study(ref, design)
    if pool not in st.plans:
        raise DeriveError(f"{pool} is not part of the study build")
    with tempfile.TemporaryDirectory() as tmp:
        xml = Path(tmp) / "snapshot.xml"
        xml.write_bytes(bo.render(st.plans[pool], design, st.metadata))
        if pool == "pool80" and xml.read_bytes() != (bo.variant_dir(ref) / "odm" / "snapshot.xml").read_bytes():
            raise DeriveError("inputs/clean/odm/snapshot.xml is stale (run datagen.build_odm)")
        view = odm_view(xml, st.plans[pool], st.pools[pool], tables, design, st.metadata)
    derived = derive(view, tables, codelists, design, empty_columns())
    scope = yaml.safe_load(ZERO_DIFF.read_text(encoding="utf-8"))
    return {"pool": pool, **check(frames, derived, scope)}


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s", stream=sys.stderr)
    ap = argparse.ArgumentParser(prog="datagen.reference_derive", description=__doc__.splitlines()[0])
    ap.add_argument("--pool", default="pool80", choices=list(bo.POOLS))
    a = ap.parse_args(argv)
    try:
        out = run(reference_dir(), a.pool)
    except (FetchError, bo.BuildError, DeriveError) as e:
        log.error("%s", e)
        return 1
    print(json.dumps(out, indent=1))
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
