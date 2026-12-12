"""Reverse-engineer derivation rules for derived reference variables (judge-side, P2 U2).

For each derived SDTM variable, candidate rules are computed from collected values (what the
clean ODM carries) plus design information, and compared with the pool80 reference.
Prints match shares only: no subject ids, no values.

A candidate matching 100% can become a sponsor rule (pipeline/decisions, owner approval);
variables with no 100% candidate are excluded from the zero-diff target (owner ruling, P2 plan).

    uv run --env-file .env python -m datagen.derivation_check
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import logging
import sys
from pathlib import Path
from typing import Any, Callable

import polars as pl

from datagen.fetch_reference import FetchError, reference_dir

log = logging.getLogger("datagen.derivation_check")

Frames = dict[str, pl.DataFrame]
Candidate = Callable[[Frames], pl.DataFrame]  # returns the target frame's key columns + "pred"

D10 = pl.col  # alias for brevity in expressions


# --------------------------------------------------------------------------- helpers
def _date(c: str) -> pl.Expr:
    """Full calendar date of an ISO text (first 10 chars), else null."""
    return pl.when(pl.col(c).str.len_chars() >= 10).then(
        pl.col(c).str.slice(0, 10).str.to_date("%Y-%m-%d", strict=False)).otherwise(None)


def study_day(dtc: str, ref: str) -> pl.Expr:
    """SDTMIG --DY: on/after reference = diff + 1, before = diff; partial date -> null."""
    diff = (_date(dtc) - _date(ref)).dt.total_days()
    return pl.when(diff >= 0).then(diff + 1).otherwise(diff).cast(pl.Float64)


def _num(v: Any) -> str | None:
    if v is None:
        return None
    return str(int(v)) if float(v).is_integer() else repr(float(v))


def compare(target: pl.DataFrame, keys: list[str], var: str, pred: pl.DataFrame) -> dict[str, Any]:
    j = target.select([*keys, var]).join(pred.select([*keys, "pred"]), on=keys, how="left", nulls_equal=True)
    if j.height != target.height:
        return {"share": None, "note": "prediction keys are not unique"}
    a, b = j[var], j["pred"]
    if a.dtype.is_numeric() and b.dtype.is_numeric():
        same = (a.cast(pl.Float64) == b.cast(pl.Float64)) | (a.is_null() & b.is_null())
    else:
        same = (a.cast(pl.String) == b.cast(pl.String)) | (a.is_null() & b.is_null())
    same = same.fill_null(False)
    return {"share": round(float(same.mean()), 4), "mismatch": int((~same).sum())}


# --------------------------------------------------------------------------- candidates
def _subject_pred(f: Frames, expr_frame: pl.DataFrame) -> pl.DataFrame:
    return f["dm"].select("USUBJID").join(expr_frame, on="USUBJID", how="left")


def ex_agg(f: Frames, col: str, how: str) -> pl.DataFrame:
    e = f["ex"].filter(pl.col(col).is_not_null())
    agg = pl.col(col).min() if how == "min" else pl.col(col).max()
    return _subject_pred(f, e.group_by("USUBJID").agg(agg.alias("pred")))


def max_dates(f: Frames, sources: list[tuple[str, str]]) -> pl.DataFrame:
    parts = [f[ds].select("USUBJID", pl.col(c).alias("d")) for ds, c in sources if ds in f]
    allv = pl.concat(parts).filter(pl.col("d").is_not_null())
    return _subject_pred(f, allv.group_by("USUBJID").agg(pl.col("d").max().alias("pred")))


def ds_date(f: Frames, decods: list[str], col: str = "DSSTDTC") -> pl.DataFrame:
    d = f["ds"].filter(pl.col("DSDECOD").is_in(decods))
    return _subject_pred(f, d.group_by("USUBJID").agg(pl.col(col).max().alias("pred")))


def dy(f: Frames, ds: str, keys: list[str], dtc: str, ref_col: str = "RFSTDTC") -> pl.DataFrame:
    t = f[ds].join(f["dm"].select("USUBJID", pl.col(ref_col).alias("_REF")), on="USUBJID", how="left")
    return t.select(*keys, study_day(dtc, "_REF").alias("pred"))


def seq_by(f: Frames, ds: str, seq: str, order: list[str]) -> pl.DataFrame:
    t = f[ds].with_row_index("_r").sort([*order, "_r"], nulls_last=False)
    t = t.with_columns(pl.int_range(1, pl.len() + 1).over("USUBJID").cast(pl.Float64).alias("pred"))
    return t.select("USUBJID", "_r", "pred")


def unscheduled_visitnum(f: Frames, step: float, integer_base: bool = False) -> pl.DataFrame:
    """Unscheduled VISITNUM = last scheduled VISITNUM on/before its date + step * k (k-th since)."""
    sv = f["sv"].with_row_index("_r")
    out = []
    for (usubjid,), g in sv.group_by(["USUBJID"]):
        last, k = None, 0
        for r in g.sort("SVSTDTC", "_r").to_dicts():
            if r["VISIT"].startswith("UNSCHEDULED"):
                k += 1
                pred = None if last is None else round(last + step * k, 4)
            else:
                pred = r["VISITNUM"]
                if not integer_base or float(r["VISITNUM"]).is_integer():
                    last, k = r["VISITNUM"], 0
            out.append({"USUBJID": usubjid, "_r": r["_r"], "pred": pred})
    return pl.DataFrame(out, schema={"USUBJID": pl.String, "_r": pl.UInt32, "pred": pl.Float64})


def vs_conv(f: Frames, factors: dict[tuple[str, str], Callable[[float], float]], digits: int | None) -> pl.DataFrame:
    v = f["vs"].with_row_index("_r")
    preds = []
    for r in v.select("_r", "VSTESTCD", "VSORRES", "VSORRESU").to_dicts():
        try:
            x = float(r["VSORRES"]) if r["VSORRES"] is not None else None
        except ValueError:
            x = None
        if x is not None:
            fn = factors.get((r["VSTESTCD"], r["VSORRESU"]))
            x = fn(x) if fn else x
            if digits is not None:
                x = round(x, digits)
        preds.append(x)
    return v.select("_r").with_columns(pl.Series("pred", preds, dtype=pl.Float64))


def vsblfl(f: Frames, by: list[str], inclusive: bool, ref: str = "RFXSTDTC") -> pl.DataFrame:
    v = f["vs"].with_row_index("_r").join(f["dm"].select("USUBJID", pl.col(ref).alias("_REF")), on="USUBJID")
    d, r = _date("VSDTC"), _date("_REF")
    ok = (d <= r) if inclusive else (d < r)
    cand = v.filter(ok & pl.col("VSORRES").is_not_null())
    last = cand.sort("VSDTC", "VISITNUM", "_r").group_by(by).agg(pl.col("_r").last().alias("_last"))
    v = v.join(last, on=by, how="left", nulls_equal=True)
    return v.select("_r", pl.when(pl.col("_r") == pl.col("_last")).then(pl.lit("Y")).otherwise(None).alias("pred"))


def _randomized_only(f: Frames, pred: pl.DataFrame) -> pl.DataFrame:
    rnd = f["dm"].select("USUBJID", pl.col("ARMCD").is_not_null().alias("_rnd"))
    return pred.join(rnd, on="USUBJID").select("USUBJID", pl.when(pl.col("_rnd")).then(pl.col("pred")).otherwise(None).alias("pred"))


def vsblfl_visit(f: Frames, vmax: float, ignore_date: bool) -> pl.DataFrame:
    v = f["vs"].with_row_index("_r").join(f["dm"].select("USUBJID", pl.col("RFXSTDTC").alias("_REF")), on="USUBJID")
    ok = (pl.col("VISITNUM") <= vmax) & pl.col("VSORRES").is_not_null()
    if not ignore_date:
        ok = ok & (_date("VSDTC") <= _date("_REF"))
    by = ["USUBJID", "VSTESTCD", "VSTPTNUM"]
    last = v.filter(ok).sort("VISITNUM", "VSDTC", "_r").group_by(by).agg(pl.col("_r").last().alias("_last"))
    v = v.join(last, on=by, how="left", nulls_equal=True)
    return v.select("_r", pl.when(pl.col("_r") == pl.col("_last")).then(pl.lit("Y")).otherwise(None).alias("pred"))


def supp_flag(f: Frames, supp: str, qnam: str, flag_frame: pl.DataFrame, keys: list[str]) -> tuple[pl.DataFrame, list[str]]:
    s = f[supp].filter(pl.col("QNAM") == qnam)
    return s.select(*keys, "QVAL"), keys


# --------------------------------------------------------------------------- registry
def checks(f: Frames) -> list[dict[str, Any]]:
    """Each check: target dataset/var, key columns, and named candidates."""
    with_r = {n: df.with_row_index("_r") for n, df in f.items()}
    out: list[dict[str, Any]] = []

    def add(ds: str, var: str, keys: list[str], cands: dict[str, Callable[[], pl.DataFrame]]) -> None:
        if ds in f and var in f[ds].columns:
            out.append({"ds": ds, "var": var, "keys": keys, "cands": cands})

    # ---- DM reference dates and flags
    add("dm", "RFXSTDTC", ["USUBJID"], {"min EXSTDTC": lambda: ex_agg(f, "EXSTDTC", "min")})
    add("dm", "RFXENDTC", ["USUBJID"], {"max EXENDTC": lambda: ex_agg(f, "EXENDTC", "max"),
                                        "max EXSTDTC": lambda: ex_agg(f, "EXSTDTC", "max")})
    add("dm", "RFSTDTC", ["USUBJID"], {"min EXSTDTC": lambda: ex_agg(f, "EXSTDTC", "min"),
                                       "DS RANDOMIZED date": lambda: ds_date(f, ["RANDOMIZED"])})
    add("dm", "RFENDTC", ["USUBJID"], {
        "max EXENDTC": lambda: ex_agg(f, "EXENDTC", "max"),
        "max SVSTDTC": lambda: max_dates(f, [("sv", "SVSTDTC")]),
        "DS disposition-event date": lambda: _subject_pred(f, f["ds"].filter(pl.col("DSCAT") == "DISPOSITION EVENT")
                                                           .group_by("USUBJID").agg(pl.col("DSSTDTC").max().alias("pred"))),
        "DS disposition-event date, randomized only": lambda: _randomized_only(f, _subject_pred(
            f, f["ds"].filter(pl.col("DSCAT") == "DISPOSITION EVENT").group_by("USUBJID")
            .agg(pl.col("DSSTDTC").max().alias("pred")))),
    })
    add("dm", "RFPENDTC", ["USUBJID"], {
        "max DSDTC": lambda: max_dates(f, [("ds", "DSDTC")]),
        "max of SV/DS/AE/EX/VS dates": lambda: max_dates(f, [("sv", "SVSTDTC"), ("ds", "DSDTC"), ("ds", "DSSTDTC"),
                                                             ("ae", "AEENDTC"), ("ex", "EXENDTC"), ("vs", "VSDTC")]),
        "max of SV/DS dates": lambda: max_dates(f, [("sv", "SVSTDTC"), ("ds", "DSDTC"), ("ds", "DSSTDTC")]),
        "max of DSDTC/SVSTDTC": lambda: max_dates(f, [("sv", "SVSTDTC"), ("ds", "DSDTC")]),
        "DSDTC of the disposition event": lambda: _subject_pred(f, f["ds"].filter(pl.col("DSCAT") == "DISPOSITION EVENT")
                                                                .group_by("USUBJID").agg(pl.col("DSDTC").max().alias("pred"))),
        "max DSDTC over all DS records": lambda: max_dates(f, [("ds", "DSDTC")]),
    })
    add("dm", "DTHFL", ["USUBJID"], {"Y if DTHDTC": lambda: f["dm"].select(
        "USUBJID", pl.when(pl.col("DTHDTC").is_not_null()).then(pl.lit("Y")).otherwise(None).alias("pred"))})
    add("dm", "ARMNRS", ["USUBJID"], {"SCREEN FAILURE if no ARMCD": lambda: f["dm"].select(
        "USUBJID", pl.when(pl.col("ARMCD").is_null()).then(pl.lit("SCREEN FAILURE")).otherwise(None).alias("pred"))})
    add("dm", "ACTARMCD", ["USUBJID"], {
        "max EXDOSE 0/54/81 -> Pbo/Xan_Lo/Xan_Hi": lambda: _subject_pred(f, f["ex"].group_by("USUBJID").agg(
            pl.col("EXDOSE").max().replace_strict({0.0: "Pbo", 54.0: "Xan_Lo", 81.0: "Xan_Hi"}, default=None)
            .alias("pred"))),
        "= ARMCD": lambda: f["dm"].select("USUBJID", pl.col("ARMCD").alias("pred")),
    })
    add("dm", "DMDY", ["USUBJID"], {"study day of DMDTC": lambda: dy(f, "dm", ["USUBJID"], "DMDTC")})
    for c, v in (("STUDYID", "CDISCPILOT01"), ("DOMAIN", "DM"), ("AGEU", "YEARS")):
        add("dm", c, ["USUBJID"], {f"constant {v}": (lambda v=v: f["dm"].select("USUBJID", pl.lit(v).alias("pred")))})
    if "dm" in f:  # USUBJID is its own key: compare row-wise
        out.append({"ds": "dm", "var": "USUBJID", "keys": ["_r"], "rowwise": True, "cands": {
            "01-SITEID-SUBJID": lambda: with_r["dm"].select(
                "_r", pl.concat_str([pl.lit("01-"), pl.col("SITEID"), pl.lit("-"), pl.col("SUBJID")]).alias("pred"))}})

    # ---- study days
    for ds, keys, var, dtc in (("ae", ["USUBJID", "AESEQ"], "AESTDY", "AESTDTC"), ("ae", ["USUBJID", "AESEQ"], "AEENDY", "AEENDTC"),
                               ("ex", ["USUBJID", "EXSEQ"], "EXSTDY", "EXSTDTC"), ("ex", ["USUBJID", "EXSEQ"], "EXENDY", "EXENDTC"),
                               ("ds", ["USUBJID", "DSSEQ"], "DSSTDY", "DSSTDTC"), ("vs", ["USUBJID", "VSSEQ"], "VSDY", "VSDTC")):
        add(ds, var, keys, {f"--DY of {dtc} vs RFSTDTC": (lambda ds=ds, keys=keys, dtc=dtc: dy(f, ds, keys, dtc))})

    # ---- sequences (row-aligned via _r)
    for ds, seq, orders in (("ex", "EXSEQ", [["EXSTDTC"]]), ("ds", "DSSEQ", [["DSSTDTC"], ["DSSTDTC", "VISITNUM"]]),
                            ("vs", "VSSEQ", [["VSTESTCD", "VISITNUM", "VSTPTNUM"]])):
        if ds in f:
            out.append({"ds": ds, "var": seq, "keys": ["USUBJID", "_r"], "rowwise": True,
                        "cands": {"+".join(o): (lambda ds=ds, seq=seq, o=o: seq_by(f, ds, seq, o)) for o in orders}})

    # ---- EX
    add("ex", "EXTRT", ["USUBJID", "EXSEQ"], {"PLACEBO if EXDOSE 0 else XANOMELINE": lambda: f["ex"].select(
        "USUBJID", "EXSEQ", pl.when(pl.col("EXDOSE") == 0).then(pl.lit("PLACEBO")).otherwise(pl.lit("XANOMELINE")).alias("pred"))})
    for c in ("EXDOSU", "EXDOSFRM", "EXDOSFRQ", "EXROUTE"):
        if "ex" in f and c in f["ex"].columns:
            vals = f["ex"][c].drop_nulls().unique().to_list()
            if len(vals) == 1:
                add("ex", c, ["USUBJID", "EXSEQ"], {"constant": (lambda c=c, v=vals[0]: f["ex"].select("USUBJID", "EXSEQ", pl.lit(v).alias("pred")))})

    # ---- SV
    add("sv", "SVENDTC", ["USUBJID", "VISITNUM"], {"= SVSTDTC": lambda: f["sv"].select("USUBJID", "VISITNUM", pl.col("SVSTDTC").alias("pred"))})
    if "sv" in f:
        for step in (0.1, 0.01):
            for integer_base in (False, True):
                name = f"unscheduled = last {'integer ' if integer_base else ''}scheduled + {step}*k"
                out.append({"ds": "sv", "var": "VISITNUM", "keys": ["USUBJID", "_r"], "rowwise": True,
                            "cands": {name: (lambda step=step, ib=integer_base: unscheduled_visitnum(f, step, ib))}})
        out.append({"ds": "sv", "var": "VISIT", "keys": ["USUBJID", "_r"], "rowwise": True, "cands": {
            "unscheduled: 'UNSCHEDULED ' + VISITNUM": lambda: with_r["sv"].select(
                "USUBJID", "_r", pl.when(pl.col("VISIT").str.starts_with("UNSCHEDULED"))
                .then(pl.concat_str([pl.lit("UNSCHEDULED "), pl.col("VISITNUM").map_elements(_num, return_dtype=pl.String)]))
                .otherwise(pl.col("VISIT")).alias("pred"))}})

    # ---- VS standardization and baseline
    if "vs" in f:
        lb = 0.45359237
        conv = {("HEIGHT", "IN"): lambda x: x * 2.54, ("WEIGHT", "LB"): lambda x: x * lb,
                ("TEMP", "F"): lambda x: (x - 32) * 5 / 9}
        conv_b = {**conv, ("WEIGHT", "LB"): lambda x: x * 0.4536}
        out.append({"ds": "vs", "var": "VSSTRESN", "keys": ["_r"], "rowwise": True, "cands": {
            "exact conversions": lambda: vs_conv(f, conv, None),
            "exact conversions, round 2": lambda: vs_conv(f, conv, 2),
            "exact conversions, round 1": lambda: vs_conv(f, conv, 1),
            "lb*0.4536, round 2": lambda: vs_conv(f, conv_b, 2),
        }})
        out.append({"ds": "vs", "var": "VSSTRESC", "keys": ["_r"], "rowwise": True, "cands": {
            "shortest text of VSSTRESN": lambda: with_r["vs"].select(
                "_r", pl.col("VSSTRESN").map_elements(_num, return_dtype=pl.String).alias("pred")),
            "VSSTRESN with 2 decimals when not integral": lambda: with_r["vs"].select(
                "_r", pl.col("VSSTRESN").map_elements(lambda v: None if v is None else (str(int(v)) if float(v).is_integer() else f"{v:.2f}"), return_dtype=pl.String).alias("pred")),
        }})
        for vmax in (3.0,):
            out.append({"ds": "vs", "var": "VSBLFL", "keys": ["_r"], "rowwise": True, "cands": {
                f"last non-missing at VISITNUM <= {vmax} by VSTESTCD+VSTPTNUM": (lambda vmax=vmax: vsblfl_visit(f, vmax, True)),
                f"last non-missing at VISITNUM <= {vmax} and on/before RFXSTDTC": (lambda vmax=vmax: vsblfl_visit(f, vmax, False)),
                "record at VISIT 'BASELINE'": lambda: with_r["vs"].select(
                    "_r", pl.when((pl.col("VISIT") == "BASELINE") & pl.col("VSORRES").is_not_null()).then(pl.lit("Y")).otherwise(None).alias("pred")),
            }})
        for by, incl, ref in ((["USUBJID", "VSTESTCD", "VSTPTNUM"], True, "RFXSTDTC"), (["USUBJID", "VSTESTCD"], True, "RFXSTDTC"),
                              (["USUBJID", "VSTESTCD", "VSTPTNUM"], False, "RFXSTDTC"), (["USUBJID", "VSTESTCD", "VSTPTNUM"], True, "RFSTDTC")):
            name = f"last non-missing {'on/before' if incl else 'before'} {ref} by {'+'.join(by[1:])}"
            out.append({"ds": "vs", "var": "VSBLFL", "keys": ["_r"], "rowwise": True,
                        "cands": {name: (lambda by=by, incl=incl, ref=ref: vsblfl(f, by, incl, ref))}})
    return out


def functional(f: Frames) -> dict[str, Any]:
    """Variables that are a pure lookup of another (design code lists): 1:1 or n:1 checks."""
    res = {}
    for ds, src, dst in (("vs", "VSTESTCD", "VSTEST"), ("vs", "VSTPT", "VSTPTNUM"), ("vs", "VSTPT", "VSELTM"),
                         ("vs", "VSTPT", "VSTPTREF"), ("vs", "VSTESTCD", "VSSTRESU"), ("dm", "ARMCD", "ARM"),
                         ("dm", "ACTARMCD", "ACTARM"), ("sv", "VISIT", "VISITNUM"),
                         ("suppdm", "QNAM", "QLABEL"), ("suppdm", "QNAM", "QORIG"), ("suppae", "QNAM", "QLABEL"),
                         ("suppae", "QNAM", "QORIG"), ("suppae", "QNAM", "QEVAL")):
        if ds in f and {src, dst} <= set(f[ds].columns):
            n = f[ds].group_by(src).agg(pl.col(dst).n_unique().alias("n")).filter(pl.col("n") > 1).height
            res[f"{ds}.{dst} <- {src}"] = "function" if n == 0 else f"not a function ({n} source values map to >1)"
    return res


def supp_checks(f: Frames) -> dict[str, Any]:
    """SUPP flag rules (QVAL) with candidate derivations, values-free."""
    res: dict[str, Any] = {}
    if "suppae" in f and "ae" in f:
        s = f["suppae"].filter(pl.col("QNAM") == "AETRTEM").with_columns(pl.col("IDVARVAL").cast(pl.Float64).alias("AESEQ"))
        ae = f["ae"].join(f["dm"].select("USUBJID", "RFXSTDTC", "RFXENDTC"), on="USUBJID", how="left")
        cands = {
            "Y if AESTDTC date >= RFXSTDTC": pl.when(_date("AESTDTC") >= _date("RFXSTDTC")).then(pl.lit("Y")).otherwise(pl.lit("N")),
            "Y if AESTDTC (text) >= RFXSTDTC (text)": pl.when(pl.col("AESTDTC") >= pl.col("RFXSTDTC")).then(pl.lit("Y")).otherwise(pl.lit("N")),
        }
        for name, expr in cands.items():
            pred = ae.select("USUBJID", "AESEQ", expr.alias("pred"))
            res[f"suppae.AETRTEM: {name}"] = compare(s, ["USUBJID", "AESEQ"], "QVAL", pred)
        res["suppae.AETRTEM values"] = sorted(s["QVAL"].unique().to_list())
    if "suppdm" in f:
        sd = f["suppdm"]
        res["suppdm.qnam_rows"] = {q: int(n) for q, n in sd.group_by("QNAM").len().sort("QNAM").iter_rows()}
        res["suppdm.qval_by_qnam"] = {q: sorted(map(str, g["QVAL"].unique().to_list()))
                                      for (q,), g in sd.group_by(["QNAM"])}
        sv = f["sv"]
        for q, wk in (("COMPLT8", 8), ("COMPLT16", 16), ("COMPLT24", 24)):
            target = sd.filter(pl.col("QNAM") == q).select("USUBJID", "QVAL")
            for label, visit in ((f"has visit 'WEEK {wk}'", f"WEEK {wk}"),):
                has = sv.filter(pl.col("VISIT") == visit).select("USUBJID").unique().with_columns(pl.lit("Y").alias("pred"))
                pred = target.select("USUBJID").join(has, on="USUBJID", how="left").with_columns(pl.col("pred").fill_null("N"))
                res[f"suppdm.{q}: Y if {label} else N"] = compare(target, ["USUBJID"], "QVAL", pred)
            res[f"suppdm.{q} rows / dm subjects"] = f"{target.height}/{f['dm'].height}"
            has_set = set(sv.filter(pl.col("VISIT") == f"WEEK {wk}")["USUBJID"].to_list())
            got_set = set(target["USUBJID"].to_list())
            res[f"suppdm.{q}: record exists iff visit WEEK {wk}"] = {"extra": len(got_set - has_set), "missing": len(has_set - got_set)}
        eff = set(sd.filter(pl.col("QNAM") == "EFFICACY")["USUBJID"].to_list())
        rnd = set(f["dm"].filter(pl.col("ARMCD").is_not_null())["USUBJID"].to_list())
        post = set(sv.filter(pl.col("VISITNUM") > 3)["USUBJID"].to_list())
        for label, cand in (("randomized", rnd), ("randomized and any visit after BASELINE", rnd & post),
                            ("has visit WEEK 2", set(sv.filter(pl.col("VISIT") == "WEEK 2")["USUBJID"].to_list()))):
            res[f"suppdm.EFFICACY: record exists iff {label}"] = {"extra": len(eff - cand), "missing": len(cand - eff)}
    return res


# --------------------------------------------------------------------------- run
def run(pool_sdtm: Path) -> dict[str, Any]:
    f = {p.stem: pl.read_parquet(p) for p in sorted(pool_sdtm.glob("*.parquet"))}
    if "dm" not in f:
        raise FetchError("pool80 is missing (run datagen.adapt_reference)")
    results: dict[str, Any] = {}
    for c in checks(f):
        target = f[c["ds"]].with_row_index("_r") if c.get("rowwise") else f[c["ds"]]
        keyname = f"{c['ds']}.{c['var']}"
        for name, make in c["cands"].items():
            try:
                pred = make()
                if "_r" in pred.columns and "_r" in c["keys"] and pred["_r"].dtype != target["_r"].dtype:
                    pred = pred.with_columns(pl.col("_r").cast(target["_r"].dtype))
                r = compare(target, c["keys"], c["var"], pred)
            except Exception as e:  # noqa: BLE001 - a failing candidate is reported, not fatal
                r = {"share": None, "error": type(e).__name__}
            results.setdefault(keyname, {})[name] = r
    return {"derivations": results, "functional": functional(f), "supp": supp_checks(f)}


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s", stream=sys.stderr)
    argparse.ArgumentParser(prog="datagen.derivation_check", description=__doc__.splitlines()[0]).parse_args(argv)
    try:
        out = run(reference_dir() / "pool80" / "sdtm")
    except FetchError as e:
        log.error("%s", e)
        return 1
    print(json.dumps(out, indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
