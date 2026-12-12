"""Judge-side reference derivation of stage-2 ADaM (P4b U3): ADSL first.

Input is the EXPECTED stage-1 SDTM (ADR 0007: stage 2 starts from it, never from an agent's output):
- clean pools: `derive_pool`, the same steps as `reference_derive.run` (0 differences to the reference SDTM);
- trap variants (P4b U5): the expected SDTM written by `datagen.inject_traps`.

The rules are those of the program that built the reference ADaM: the admiral 1.5.0 templates
(pharmaverseadam 1.4.0 NEWS; findings in docs/experiment/sap-check.md and KNOWLEDGE P4b U2). Owner rulings
2026-12-12: LSTALVDT and RFPENDTC are outside the zero-diff scope (inputs outside the core set).

- Gate: on the clean pools ADSL equals the reference inside the zero-diff scope (`check`).

    uv run --env-file .env python -m datagen.reference_derive_adam [--pool pool80|test80]
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import tempfile
from pathlib import Path
from typing import Any

import polars as pl
import yaml

from datagen import build_odm as bo
from datagen import reference_derive as rd
from datagen.fetch_reference import FetchError, reference_dir

log = logging.getLogger("datagen.reference_derive_adam")

ADSL_ORDER = ["STUDYID", "USUBJID", "SUBJID", "SITEID", "COUNTRY", "RFSTDTC", "RFENDTC", "RFXSTDTC", "RFXENDTC",
              "SCRFDT", "FRVDT", "DTHDTC", "DTHADY", "DTHFL", "LDDTHELD", "LDDTHGR1", "DTH30FL", "DTHA30FL", "DTHDOM",
              "DTHB30FL", "REGION1", "DMDTC", "DMDY", "AGE", "AGEU", "AGEGR1", "SEX", "RACE", "RACEGR1", "ETHNIC",
              "SAFFL", "ARM", "ARMCD", "ACTARM", "ACTARMCD", "TRT01P", "TRT01A", "TRTSDT", "TRTSDTM", "TRTSTMF",
              "TRTEDT", "TRTEDTM", "TRTETMF", "EOSSTT", "EOSDT", "RFICDTC", "RANDDT", "TRTDURD", "DTHDT", "DTHDTF",
              "DTHCAUS", "DTHCGR1", "BRTHDTC", "ARMNRS", "ACTARMUD"]
DM_COPY = ["STUDYID", "USUBJID", "SUBJID", "SITEID", "COUNTRY", "RFSTDTC", "RFENDTC", "RFXSTDTC", "RFXENDTC", "DTHDTC",
           "DTHFL", "DMDTC", "DMDY", "AGE", "AGEU", "SEX", "RACE", "ETHNIC", "ARM", "ARMCD", "ACTARM", "ACTARMCD",
           "RFICDTC", "BRTHDTC", "ARMNRS", "ACTARMUD"]
DTM = pl.Datetime("us")
COVERAGE = Path(__file__).with_name("variable_coverage_adam.yaml")
DECISIONS = Path(__file__).resolve().parents[1] / "pipeline" / "decisions"
BASES = {"SDTM", "IG", "excluded"}


class DeriveError(RuntimeError):
    pass


# --------------------------------------------------------------------------- dates (admiral conventions)
def full_date(c: str) -> pl.Expr:
    """A complete ISO date (the date part of a datetime), else missing: admiral derive_vars_dt without imputation."""
    s = pl.col(c).str.slice(0, 10)
    return pl.when(s.str.len_chars() == 10).then(s.str.to_date("%Y-%m-%d", strict=False)).otherwise(None)


def dtm_imputed(c: str, last: bool) -> tuple[pl.Expr, pl.Expr]:
    """admiral derive_vars_dtm, highest_imputation = "h": a complete date with missing time parts gets them as
    first (00) or last (23:59:59); returns (datetime, time imputation flag H/M/S or missing)."""
    t = pl.col(c)
    n = t.str.len_chars()
    fill = "23:59:59" if last else "00:00:00"
    text = (pl.when(n == 10).then(t + "T" + fill)
            .when(n == 13).then(t + (":59:59" if last else ":00:00"))
            .when(n == 16).then(t + (":59" if last else ":00"))
            .when(n >= 19).then(t.str.slice(0, 19))
            .otherwise(None))
    flag = (pl.when(n == 10).then(pl.lit("H")).when(n == 13).then(pl.lit("M")).when(n == 16).then(pl.lit("S"))
            .otherwise(None))
    return text.str.to_datetime("%Y-%m-%dT%H:%M:%S", strict=False, time_unit="us"), flag


def date_first(c: str) -> tuple[pl.Expr, pl.Expr]:
    """admiral derive_vars_dt, highest_imputation = "M", date_imputation = "first": (date, flag D/M or missing)."""
    t = pl.col(c).str.slice(0, 10)
    n = t.str.len_chars()
    text = pl.when(n == 10).then(t).when(n == 7).then(t + "-01").when(n == 4).then(t + "-01-01").otherwise(None)
    flag = pl.when(n == 7).then(pl.lit("D")).when(n == 4).then(pl.lit("M")).otherwise(None)
    return text.str.to_date("%Y-%m-%d", strict=False), flag


def _dosed(ex: pl.DataFrame) -> pl.DataFrame:
    """Exposure that counts as a dose: EXDOSE > 0, or EXDOSE = 0 for placebo (ad_adsl.R filter_add)."""
    return ex.filter((pl.col("EXDOSE") > 0) | ((pl.col("EXDOSE") == 0) & pl.col("EXTRT").str.contains("PLACEBO")))


def _one(df: pl.DataFrame, what: str) -> pl.DataFrame:
    """derive_vars_merged without order: more than one record per subject is an error in admiral too."""
    if df.height != df["USUBJID"].n_unique():
        raise DeriveError(f"{what}: more than one record per subject")
    return df


# --------------------------------------------------------------------------- ADSL
def derive_adsl(sdtm: dict[str, pl.DataFrame]) -> pl.DataFrame:
    dm, ex, ds, ae = (sdtm[k] for k in ("dm", "ex", "ds", "ae"))
    missing = [c for c in DM_COPY if c not in dm.columns]
    if missing:
        raise DeriveError(f"dm lacks {missing}")
    adsl = dm.select(DM_COPY).with_columns(TRT01P=pl.col("ARM"), TRT01A=pl.col("ACTARM"))

    # treatment start/end (first/last dose with a usable datetime; no date imputation: C15 is not imputed)
    dosed = _dosed(ex)
    sdtm_, sflag = dtm_imputed("EXSTDTC", last=False)
    edtm_, eflag = dtm_imputed("EXENDTC", last=True)
    dosed = dosed.with_columns(EXSTDTM=sdtm_, EXSTTMF=sflag, EXENDTM=edtm_, EXENTMF=eflag)
    first = (dosed.filter(pl.col("EXSTDTM").is_not_null()).sort("EXSTDTM", "EXSEQ")
             .group_by("USUBJID", maintain_order=True).first().select("USUBJID", TRTSDTM="EXSTDTM", TRTSTMF="EXSTTMF"))
    last = (dosed.filter(pl.col("EXENDTM").is_not_null()).sort("EXENDTM", "EXSEQ")
            .group_by("USUBJID", maintain_order=True).last().select("USUBJID", TRTEDTM="EXENDTM", TRTETMF="EXENTMF"))
    adsl = adsl.join(first, on="USUBJID", how="left").join(last, on="USUBJID", how="left").with_columns(
        TRTSDT=pl.col("TRTSDTM").dt.date(), TRTEDT=pl.col("TRTEDTM").dt.date())
    adsl = adsl.with_columns(TRTDURD=((pl.col("TRTEDT") - pl.col("TRTSDT")).dt.total_days() + 1).cast(pl.Float64))

    # disposition dates and status
    dsx = ds.with_columns(DSSTDT=full_date("DSSTDTC"))
    disp = dsx.filter(pl.col("DSCAT") == "DISPOSITION EVENT")
    sf = _one(disp.filter(pl.col("DSDECOD") == "SCREEN FAILURE").select("USUBJID", SCRFDT="DSSTDT"), "SCRFDT")
    eos = _one(disp.filter(pl.col("DSDECOD") != "SCREEN FAILURE").select("USUBJID", EOSDT="DSSTDT"), "EOSDT")
    stt = _one(disp.select("USUBJID", DISPDEC="DSDECOD"), "EOSSTT")
    frv = _one(dsx.filter((pl.col("DSCAT") == "OTHER EVENT") & (pl.col("DSDECOD") == "FINAL RETRIEVAL VISIT"))
               .select("USUBJID", FRVDT="DSSTDT"), "FRVDT")
    rnd = _one(dsx.filter(pl.col("DSDECOD") == "RANDOMIZED").select("USUBJID", RANDDT="DSSTDT"), "RANDDT")
    for df in (sf, eos, stt, frv, rnd):
        adsl = adsl.join(df, on="USUBJID", how="left")
    adsl = adsl.with_columns(EOSSTT=pl.when(pl.col("DISPDEC").is_null()).then(pl.lit("ONGOING"))
                             .when(pl.col("DISPDEC") == "COMPLETED").then(pl.lit("COMPLETED"))
                             .when(pl.col("DISPDEC") == "SCREEN FAILURE").then(None)
                             .otherwise(pl.lit("DISCONTINUED"))).drop("DISPDEC")

    # death
    dthdt, dthf = date_first("DTHDTC")
    adsl = adsl.with_columns(DTHDT=dthdt, DTHDTF=dthf)
    adsl = adsl.with_columns(DTHADY=((pl.col("DTHDT") - pl.col("TRTSDT")).dt.total_days() + 1).cast(pl.Float64),
                             LDDTHELD=(pl.col("DTHDT") - pl.col("TRTEDT")).dt.total_days().cast(pl.Float64))
    fatal = (ae.filter(pl.col("AEOUT") == "FATAL").sort("AESEQ").group_by("USUBJID", maintain_order=True).first()
             .select("USUBJID", pl.col("AEDECOD").alias("C_AE")))
    dsdeath = (ds.filter((pl.col("DSDECOD") == "DEATH") & pl.col("DSTERM").str.contains("DEATH DUE TO"))
               .sort("DSSEQ").group_by("USUBJID", maintain_order=True).first().select("USUBJID", pl.col("DSTERM").alias("C_DS")))
    adsl = adsl.join(fatal, on="USUBJID", how="left").join(dsdeath, on="USUBJID", how="left").with_columns(
        DTHCAUS=pl.coalesce("C_AE", "C_DS"),
        DTHDOM=pl.when(pl.col("C_AE").is_not_null()).then(pl.lit("AE"))
        .when(pl.col("C_DS").is_not_null()).then(pl.lit("DS")).otherwise(None)).drop("C_AE", "C_DS")
    adsl = adsl.with_columns(DTHCGR1=pl.when(pl.col("DTHDOM").is_null()).then(None)
                             .when(pl.col("DTHDOM") == "AE").then(pl.lit("ADVERSE EVENT"))
                             .when(pl.col("DTHCAUS").str.contains("(PROGRESSIVE DISEASE|DISEASE RELAPSE)"))
                             .then(pl.lit("PROGRESSIVE DISEASE")).otherwise(pl.lit("OTHER")))

    # safety population and groupings
    safe = _dosed(ex).select("USUBJID").unique().with_columns(SAFFL=pl.lit("Y"))
    adsl = adsl.join(safe, on="USUBJID", how="left").with_columns(pl.col("SAFFL").fill_null("N"))
    adsl = adsl.with_columns(
        RACEGR1=pl.when(pl.col("RACE") == "WHITE").then(pl.lit("White"))
        .when(pl.col("RACE").is_not_null()).then(pl.lit("Non-white")).otherwise(pl.lit("Missing")),
        AGEGR1=pl.when(pl.col("AGE") < 18).then(pl.lit("<18")).when(pl.col("AGE").is_between(18, 64)).then(pl.lit("18-64"))
        .when(pl.col("AGE") > 64).then(pl.lit(">64")).otherwise(pl.lit("Missing")),
        REGION1=pl.when(pl.col("COUNTRY").is_in(["CAN", "USA"])).then(pl.lit("NA"))
        .when(pl.col("COUNTRY").is_not_null()).then(pl.lit("RoW")).otherwise(pl.lit("Missing")),
        LDDTHGR1=pl.when(pl.col("LDDTHELD") <= 30).then(pl.lit("<= 30")).when(pl.col("LDDTHELD") > 30).then(pl.lit("> 30"))
        .otherwise(None))
    adsl = adsl.with_columns(
        DTH30FL=pl.when(pl.col("LDDTHGR1") == "<= 30").then(pl.lit("Y")).otherwise(None),
        DTHA30FL=pl.when(pl.col("LDDTHGR1") == "> 30").then(pl.lit("Y")).otherwise(None),
        DTHB30FL=pl.when(pl.col("DTHDT") <= pl.col("TRTSDT") + pl.duration(days=30)).then(pl.lit("Y")).otherwise(None))
    return adsl.select(ADSL_ORDER)


# --------------------------------------------------------------------------- comparison
def check(ref_adam: dict[str, pl.DataFrame], derived: dict[str, pl.DataFrame], scope: dict[str, Any]) -> dict[str, Any]:
    """Cell-by-cell comparison with the reference ADaM inside the zero-diff scope, paired by key (values-free)."""
    ign = {(e.get("dataset"), e["column"]) for e in scope.get("ignore_columns", [])}
    keys = {"adsl": ["USUBJID"]}
    res: dict[str, Any] = {}
    for ds, der in sorted(derived.items()):
        ref = ref_adam[ds]
        cols = [c for c in ref.columns if (ds, c) not in ign and (None, c) not in ign]
        a = ref.select([rd._norm(ref[c]).alias(c) for c in cols])
        b = der.select([rd._norm(der[c]).alias(c) if c in der.columns else pl.lit(None, dtype=pl.String).alias(c) for c in cols])
        k = keys[ds]
        j = a.join(b, on=k, how="full", nulls_equal=True, suffix="_d", coalesce=True, validate="1:1")
        both = j.filter(pl.col(f"{k[0]}").is_not_null())
        differ = {c: both.filter(~((pl.col(c) == pl.col(f"{c}_d")).fill_null(False) | (pl.col(c).is_null() & pl.col(f"{c}_d").is_null()))).height
                  for c in cols if c not in k}
        res[ds] = {"rows": ref.height, "derived_rows": der.height, "columns": len(cols),
                   "not_derived": [c for c in cols if c not in der.columns],
                   "unpaired": j.height - min(ref.height, der.height), "differ": {c: n for c, n in differ.items() if n}}
    ok = all(v["rows"] == v["derived_rows"] and not v["unpaired"] and not v["differ"] and not v["not_derived"]
             for v in res.values())
    return {"ok": ok, "datasets": res}


def coverage_gaps(ref_adam: dict[str, pl.DataFrame], sdtm: dict[str, pl.DataFrame], scope: dict[str, Any],
                  cov: dict[str, Any] | None = None) -> list[str]:
    """Every reference ADaM column has a basis (K57, stage 2); returns the problems (empty = gate passes)."""
    cov = cov if cov is not None else yaml.safe_load(COVERAGE.read_text(encoding="utf-8"))
    rulings = {p.stem for p in DECISIONS.glob("D-*.yaml")}
    excluded = {(e.get("dataset"), e["column"]) for e in scope.get("ignore_columns", [])}
    gaps = []
    for ds, cols in cov["datasets"].items():
        if ds not in ref_adam:
            continue
        for c in ref_adam[ds].columns:
            b = cols.get(c)
            if b is None:
                gaps.append(f"{ds}.{c}: no basis")
            elif b == "SDTM" and c not in sdtm["dm"].columns:
                gaps.append(f"{ds}.{c}: SDTM basis but not in DM")
            elif b == "excluded" and (ds, c) not in excluded:
                gaps.append(f"{ds}.{c}: excluded but not in zero_diff_scope.yaml")
            elif b not in BASES and b not in rulings:
                gaps.append(f"{ds}.{c}: cites {b}, which does not exist")
        gaps += [f"{ds}.{c}: not a reference column" for c in cols if c not in ref_adam[ds].columns]
    return gaps


def derive(sdtm: dict[str, pl.DataFrame]) -> dict[str, pl.DataFrame]:
    return {"adsl": derive_adsl(sdtm)}


def derive_pool(ref: Path, pool: str) -> dict[str, pl.DataFrame]:
    """The expected stage-1 SDTM of a clean pool: the steps of `reference_derive.run` before its check.
    (Kept here, not refactored there: reference_derive.py is sealed by source hash in test-ledger.lock.)"""
    design = yaml.safe_load(bo.DESIGN.read_text(encoding="utf-8"))
    design_dir = bo.variant_dir(ref) / "design"
    meta = ref / "odm" / "metadata-study.json"
    if not design_dir.is_dir() or not meta.is_file():
        raise DeriveError("inputs/clean/design or odm/metadata-study.json missing (run datagen.build_odm and build_inputs)")
    tables = {p.stem: pl.read_parquet(p) for p in sorted(design_dir.glob("*.parquet"))}
    codelists = json.loads(meta.read_text(encoding="utf-8"))["codelists"]
    st = bo.study(ref, design)
    if pool not in st.plans:
        raise DeriveError(f"{pool} is not part of the study build")
    with tempfile.TemporaryDirectory() as tmp:
        xml = Path(tmp) / "snapshot.xml"
        xml.write_bytes(bo.render(st.plans[pool], design, st.metadata))
        if pool == "pool80" and xml.read_bytes() != (bo.variant_dir(ref) / "odm" / "snapshot.xml").read_bytes():
            raise DeriveError("inputs/clean/odm/snapshot.xml is stale (run datagen.build_odm)")
        view = rd.odm_view(xml, st.plans[pool], st.pools[pool], tables, design, st.metadata)
    return rd.derive(view, tables, codelists, design, rd.empty_columns())


def run(ref: Path, pool: str) -> dict[str, Any]:
    sdtm = derive_pool(ref, pool)
    ref_adam = {p.stem: pl.read_parquet(p) for p in sorted((ref / pool / "adam").glob("*.parquet"))}
    scope = yaml.safe_load(rd.ZERO_DIFF.read_text(encoding="utf-8"))
    gaps = coverage_gaps(ref_adam, sdtm, scope)
    if gaps:
        raise DeriveError(f"variable coverage: {gaps}")
    return {"pool": pool, **check(ref_adam, derive(sdtm), scope)}


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s", stream=sys.stderr)
    ap = argparse.ArgumentParser(prog="datagen.reference_derive_adam", description=__doc__.splitlines()[0])
    ap.add_argument("--pool", default="pool80", choices=list(bo.POOLS))
    a = ap.parse_args(argv)
    try:
        out = run(reference_dir(), a.pool)
    except (FetchError, bo.BuildError, rd.DeriveError, DeriveError) as e:
        log.error("%s", e)
        return 1
    print(json.dumps(out, indent=1))
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
