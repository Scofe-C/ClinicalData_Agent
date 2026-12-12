"""Judge-side reference derivation of stage-2 ADaM (P4b U3): ADSL first.

Input is the EXPECTED stage-1 SDTM (ADR 0007: stage 2 starts from it, never from an agent's output):
- clean pools: `derive_pool`, the same steps as `reference_derive.run` (0 differences to the reference SDTM);
- trap variants (P4b U5): the expected SDTM written by `datagen.inject_traps`.

The rules are those of the program that built the reference ADaM: the admiral 1.5.0 templates
(pharmaverseadam 1.4.0 NEWS; findings in docs/experiment/sap-check.md and KNOWLEDGE P4b U2). Owner rulings
2026-12-12: LSTALVDT and RFPENDTC are outside the zero-diff scope (inputs outside the core set).

- Gate: on the clean pools ADSL equals the reference inside the zero-diff scope (`check`).
- Conventions (P4b follow-up): the recurring derivation conventions (imputation, study day, duration, treatment-emergent
  window, baseline, change) are read from pipeline/conventions/study-conventions.yaml through `datagen.conventions`;
  each place that uses one names its id (CV-nn).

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
from datagen import conventions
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
BASES = {"SDTM", "ADSL", "SAP", "IG", "unruled", "excluded"}
SDTM_SOURCE = {"adsl": "dm", "adae": "ae", "advs": "vs"}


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


Conventions = dict[str, dict[str, Any]]


def _cv(cv: Conventions | None) -> Conventions:
    return cv if cv is not None else conventions.load()


def _dosed(ex: pl.DataFrame, cv: Conventions | None = None) -> pl.DataFrame:
    """Exposure that counts as a dose (CV-01): EXDOSE > 0, or EXDOSE = 0 for placebo (ad_adsl.R filter_add)."""
    dose = pl.col("EXDOSE") > 0
    if _cv(cv)["CV-01"]["placebo_zero_dose"]:
        dose = dose | ((pl.col("EXDOSE") == 0) & pl.col("EXTRT").str.contains("PLACEBO"))
    return ex.filter(dose)


def _one(df: pl.DataFrame, what: str) -> pl.DataFrame:
    """derive_vars_merged without order: more than one record per subject is an error in admiral too."""
    if df.height != df["USUBJID"].n_unique():
        raise DeriveError(f"{what}: more than one record per subject")
    return df


# --------------------------------------------------------------------------- ADSL
def derive_adsl(sdtm: dict[str, pl.DataFrame], cv: Conventions | None = None) -> pl.DataFrame:
    cv = _cv(cv)
    dm, ex, ds, ae = (sdtm[k] for k in ("dm", "ex", "ds", "ae"))
    missing = [c for c in DM_COPY if c not in dm.columns]
    if missing:
        raise DeriveError(f"dm lacks {missing}")
    adsl = dm.select(DM_COPY).with_columns(TRT01P=pl.col("ARM"), TRT01A=pl.col("ACTARM"))

    # treatment start/end (first/last dose with a usable datetime; no date imputation: C15 is not imputed)
    # CV-02 start time, CV-03 end time; CV-03 missing last end: the latest available end (C15 unruled)
    dosed = _dosed(ex, cv)
    sdtm_, sflag = dtm_imputed("EXSTDTC", last=cv["CV-02"]["time"] == "last")
    edtm_, eflag = dtm_imputed("EXENDTC", last=cv["CV-03"]["time"] == "last")
    dosed = dosed.with_columns(EXSTDTM=sdtm_, EXSTTMF=sflag, EXENDTM=edtm_, EXENTMF=eflag)
    first = (dosed.filter(pl.col("EXSTDTM").is_not_null()).sort("EXSTDTM", "EXSEQ")
             .group_by("USUBJID", maintain_order=True).first().select("USUBJID", TRTSDTM="EXSTDTM", TRTSTMF="EXSTTMF"))
    last = (dosed.filter(pl.col("EXENDTM").is_not_null()).sort("EXENDTM", "EXSEQ")
            .group_by("USUBJID", maintain_order=True).last().select("USUBJID", TRTEDTM="EXENDTM", TRTETMF="EXENTMF"))
    adsl = adsl.join(first, on="USUBJID", how="left").join(last, on="USUBJID", how="left").with_columns(
        TRTSDT=pl.col("TRTSDTM").dt.date(), TRTEDT=pl.col("TRTEDTM").dt.date())
    add_one = 1 if cv["CV-04"]["add_one"] else 0    # CV-04
    adsl = adsl.with_columns(TRTDURD=((pl.col("TRTEDT") - pl.col("TRTSDT")).dt.total_days() + add_one).cast(pl.Float64))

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

    # death (CV-08: day first, month January; the only completion implemented)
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
    safe = _dosed(ex, cv).select("USUBJID").unique().with_columns(SAFFL=pl.lit("Y"))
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


# --------------------------------------------------------------------------- ADAE
ADAE_ORDER = ["STUDYID", "USUBJID", "SUBJID", "SITEID", "COUNTRY", "DOMAIN", "RFSTDTC", "RFENDTC", "RFXSTDTC", "RFXENDTC",
              "SCRFDT", "FRVDT", "DTHDTC", "DTHADY", "DTHFL", "LDDTHELD", "LDDTHGR1", "DTH30FL", "DTHA30FL", "DTHDOM",
              "DTHB30FL", "REGION1", "DMDTC", "DMDY", "AGE", "AGEU", "AGEGR1", "SEX", "RACE", "RACEGR1", "ETHNIC", "SAFFL",
              "ARM", "ARMCD", "ACTARM", "ACTARMCD", "TRT01P", "TRT01A", "TRTSDT", "TRTSDTM", "TRTSTMF", "TRTEDT", "TRTEDTM",
              "TRTETMF", "EOSSTT", "EOSDT", "RFICDTC", "RANDDT", "TRTDURD", "DTHDT", "DTHDTF", "DTHCAUS", "DTHCGR1",
              "AESEQ", "AETERM", "AEDECOD", "AEBODSYS", "AEBDSYCD", "AELLT", "AELLTCD", "AEPTCD", "AEHLT", "AEHLTCD",
              "AEHLGT", "AEHLGTCD", "AESOC", "AESOCCD", "AESTDTC", "ASTDT", "ASTDTM", "ASTDTF", "ASTTMF", "AEENDTC",
              "AENDT", "AENDTM", "AENDTF", "AENTMF", "ASTDY", "AESTDY", "AENDY", "AEENDY", "ADURN", "ADURU", "TRTEMFL",
              "AOCCIFL", "AESER", "AESDTH", "AESLIFE", "AESHOSP", "AESDISAB", "AESCONG", "AESEV", "ASEV", "ASEVN", "AEREL",
              "AREL", "AEACN", "AESPID", "AEOUT", "AESCAN", "AESOD", "AEDTC", "LDOSEDTM", "DOSEON", "DOSEU"]
ADAE_DERIVED = {"ASTDT", "ASTDTM", "ASTDTF", "ASTTMF", "AENDT", "AENDTM", "AENDTF", "AENTMF", "ASTDY", "AENDY", "ADURN",
                "ADURU", "TRTEMFL", "AOCCIFL", "ASEV", "ASEVN", "AREL", "LDOSEDTM", "DOSEON", "DOSEU"}
ASEVN = {"MILD": 1, "MODERATE": 2, "SEVERE": 3, "DEATH THREATENING": 4}


def _parts(c: str) -> tuple[pl.Expr, pl.Expr, pl.Expr]:
    """Year, month, day of collected ISO date text (missing parts null)."""
    t = pl.col(c)
    n = t.str.len_chars()
    return (pl.when(n >= 4).then(t.str.slice(0, 4).cast(pl.Int32, strict=False)),
            pl.when(n >= 7).then(t.str.slice(5, 2).cast(pl.Int32, strict=False)),
            pl.when(n >= 10).then(t.str.slice(8, 2).cast(pl.Int32, strict=False)))


def dtm_impute(c: str, last: bool, bound: str | None, bound_is_max: bool) -> tuple[pl.Expr, pl.Expr, pl.Expr]:
    """admiral derive_vars_dtm, highest_imputation = "M": a missing day (and month) becomes the first (or last) one,
    missing time parts 00 (or 23:59:59). BOUND (a date): admiral min_dates / max_dates - the imputed value moves to it
    only when the bound lies inside the interval the collected parts allow. Returns (datetime, DTF, TMF)."""
    y, m, d = _parts(c)
    n = pl.col(c).str.len_chars()
    mm = pl.when(m.is_not_null()).then(m).otherwise(pl.lit(12 if last else 1))
    first_day = pl.date(y, mm, 1)
    dd = pl.when(d.is_not_null()).then(pl.date(y, mm, d)).otherwise(first_day.dt.month_end() if last else first_day)
    date = pl.when(y.is_not_null()).then(dd)
    lo = pl.when(m.is_null()).then(pl.date(y, 1, 1)).when(d.is_null()).then(pl.date(y, m, 1)).otherwise(date)
    hi = pl.when(m.is_null()).then(pl.date(y, 12, 31)).when(d.is_null()).then(pl.date(y, m, 1).dt.month_end()).otherwise(date)
    if bound is not None:
        b = pl.col(bound)
        inside = b.is_not_null() & (b >= lo) & (b <= hi) & (d.is_null())
        moved = (b < date) if bound_is_max else (b > date)
        date = pl.when(inside & moved).then(b).otherwise(date)
    clock = pl.when(n >= 19).then(pl.col(c).str.slice(11, 8)).when(n >= 16).then(pl.col(c).str.slice(11, 5) + (":59" if last else ":00")) \
        .when(n >= 13).then(pl.col(c).str.slice(11, 2) + (":59:59" if last else ":00:00")).otherwise(pl.lit("23:59:59" if last else "00:00:00"))
    dtm = (date.cast(pl.String) + "T" + clock).str.to_datetime("%Y-%m-%dT%H:%M:%S", strict=False, time_unit="us")
    dtf = pl.when(y.is_null()).then(None).when(m.is_null()).then(pl.lit("M")).when(d.is_null()).then(pl.lit("D")).otherwise(None)
    tmf = pl.when(y.is_null()).then(None).when(n < 13).then(pl.lit("H")).when(n < 16).then(pl.lit("M")) \
        .when(n < 19).then(pl.lit("S")).otherwise(None)
    return dtm, dtf, tmf


def _study_day(c: str, ref: str, day_zero: bool = False) -> pl.Expr:
    """CV-05: study day relative to REF; without a day 0 the reference date is day 1."""
    diff = (pl.col(c) - pl.col(ref)).dt.total_days()
    return (diff if day_zero else pl.when(diff >= 0).then(diff + 1).otherwise(diff)).cast(pl.Float64)


def _bound(cols: list[str], highest: bool) -> pl.Expr:
    return pl.col(cols[0]) if len(cols) == 1 else (pl.max_horizontal(cols) if highest else pl.min_horizontal(cols))


def derive_adae(sdtm: dict[str, pl.DataFrame], adsl: pl.DataFrame, cv: Conventions | None = None) -> pl.DataFrame:
    cv = _cv(cv)
    ae, ex = sdtm["ae"], sdtm["ex"]
    bad = sorted(set(ex["EXDOSFRQ"].drop_nulls().unique()) - {"QD"})
    if bad:
        raise DeriveError(f"single-dose expansion knows QD only, found {bad}")
    base = ae.select([c for c in ae.columns if not c.startswith("_") and c not in ("RFSTDTC", "RFXSTDTC")]).join(
        adsl.select([c for c in adsl.columns if c in ADAE_ORDER and c != "STUDYID"]), on="USUBJID", how="left")
    # CV-06 start: first day, January, 00:00:00, not before TRTSDT; CV-07 end: last day, December, 23:59:59,
    # not after the earliest of DTHDT and EOSDT; a bound counts only inside the collected interval
    sdt, sdtf, stmf = dtm_impute("AESTDTC", last=False, bound="STARTBOUND", bound_is_max=False)
    edt, edtf, etmf = dtm_impute("AEENDTC", last=True, bound="ENDBOUND", bound_is_max=True)
    a = base.with_columns(STARTBOUND=_bound(cv["CV-06"]["not_before"], highest=True),
                          ENDBOUND=_bound(cv["CV-07"]["not_after"], highest=False)).with_columns(
        ASTDTM=sdt, ASTDTF=sdtf, ASTTMF=stmf, AENDTM=edt, AENDTF=edtf, AENTMF=etmf)
    a = a.with_columns(ASTDT=pl.col("ASTDTM").dt.date(), AENDT=pl.col("AENDTM").dt.date())
    day_zero = cv["CV-05"]["day_zero"]
    a = a.with_columns(ASTDY=_study_day("ASTDT", "TRTSDT", day_zero), AENDY=_study_day("AENDT", "TRTSDT", day_zero))
    dur = (pl.col("AENDT") - pl.col("ASTDT")).dt.total_days()
    plus = pl.when(dur >= 0).then(dur + 1).otherwise(dur) if cv["CV-10"]["add_one"] == "when_non_negative" else dur  # CV-10
    a = a.with_columns(ADURN=plus.cast(pl.Float64))
    a = a.with_columns(ADURU=pl.when(pl.col("ADURN").is_not_null()).then(pl.lit("days")).otherwise(None),
                       ASEV=pl.col("AESEV"), AREL=pl.col("AEREL"),
                       ASEVN=pl.col("AESEV").replace_strict(ASEVN, default=None, return_dtype=pl.Int64))
    # CV-11: treatment emergent from TRTSDT to TRTEDT + the window (days)
    a = a.with_columns(TRTEMFL=pl.when((pl.col("ASTDT") >= pl.col("TRTSDT"))
                                       & (pl.col("ASTDT") <= pl.col("TRTEDT") + pl.duration(days=cv["CV-11"]["window_days"])))
                       .then(pl.lit("Y")).otherwise(None))
    # last dose on or before the AE start (single doses, QD) and the dose of the record running at onset
    dosed = _dosed(ex, cv).with_columns(EXSTDT=full_date("EXSTDTC"), EXENDT=full_date("EXENDTC")).filter(pl.col("EXSTDT").is_not_null())
    a = a.with_row_index("_K")
    j = a.select("_K", "USUBJID", "ASTDT").join(dosed.select("USUBJID", "EXSTDT", "EXENDT", "EXDOSE", "EXDOSU"), on="USUBJID")
    j = j.filter(pl.col("EXSTDT") <= pl.col("ASTDT"))
    last = (j.filter(pl.col("EXENDT").is_not_null())
            .with_columns(LD=pl.min_horizontal("EXENDT", "ASTDT")).group_by("_K").agg(pl.col("LD").max()))
    onset = (j.filter(pl.col("EXENDT").is_null() | (pl.col("ASTDT") <= pl.col("EXENDT"))).sort("EXSTDT")
             .group_by("_K", maintain_order=True).last().select("_K", DOSEON="EXDOSE", DOSEU="EXDOSU"))
    a = a.join(last, on="_K", how="left").join(onset, on="_K", how="left").with_columns(
        LDOSEDTM=pl.col("LD").cast(pl.Datetime("us")))
    # first occurrence of the most severe treatment-emergent AE
    te = a.filter(pl.col("TRTEMFL") == "Y").sort(["USUBJID", "ASEVN", "ASTDTM", "AESEQ"], descending=[False, True, False, False],
                                               nulls_last=True)
    first = te.group_by("USUBJID", maintain_order=True).first().select("_K").with_columns(AOCCIFL=pl.lit("Y"))
    a = a.join(first, on="_K", how="left").sort("_K")
    return a.select([c for c in ADAE_ORDER])


# --------------------------------------------------------------------------- ADVS
ADVS_ORDER = ["STUDYID", "USUBJID", "SUBJID", "SITEID", "COUNTRY", "DOMAIN", "RFSTDTC", "RFENDTC", "RFXSTDTC", "RFXENDTC",
              "SCRFDT", "FRVDT", "DTHDTC", "DTHADY", "DTHFL", "LDDTHELD", "LDDTHGR1", "DTH30FL", "DTHA30FL", "DTHDOM",
              "DTHB30FL", "REGION1", "DMDTC", "DMDY", "AGE", "AGEU", "AGEGR1", "SEX", "RACE", "RACEGR1", "ETHNIC", "SAFFL",
              "ARM", "ARMCD", "ACTARM", "ACTARMCD", "TRTP", "TRTA", "TRT01P", "TRT01A", "TRTSDT", "TRTSDTM", "TRTSTMF",
              "TRTEDT", "TRTEDTM", "TRTETMF", "EOSSTT", "EOSDT", "RFICDTC", "RANDDT", "TRTDURD", "DTHDT", "DTHDTF",
              "DTHCAUS", "DTHCGR1", "ADT", "ADY", "AVISIT", "AVISITN", "ATPT", "ATPTN", "PARAM", "PARAMCD", "PARAMN",
              "AVAL", "AVALCAT1", "AVALCA1N", "BASE", "BASETYPE", "CHG", "PCHG", "DTYPE", "ABLFL", "ANL01FL", "ONTRTFL",
              "VSSEQ", "VSTESTCD", "VSTEST", "VSPOS", "VSORRES", "VSORRESU", "VSSTRESC", "VSSTRESN", "VSSTRESU", "VSSTAT",
              "VSLOC", "VSBLFL", "VISITNUM", "VISIT", "VISITDY", "VSDTC", "VSDY", "VSTPT", "VSTPTNUM", "VSELTM", "VSTPTREF"]
PARAMS = {"SYSBP": ("Systolic Blood Pressure (mmHg)", 1.0), "DIABP": ("Diastolic Blood Pressure (mmHg)", 2.0),
          "PULSE": ("Pulse Rate (beats/min)", 3.0), "WEIGHT": ("Weight (kg)", 4.0), "HEIGHT": ("Height (cm)", 5.0),
          "TEMP": ("Temperature (C)", 6.0)}
ADVS_KEY = ["USUBJID", "PARAMCD", "DTYPE", "VSSEQ", "ADT", "AVISITN"]
SUMMARY_BY = ["USUBJID", "PARAMCD", "AVISITN", "AVISIT", "ADT", "ADY"]


def derive_advs(sdtm: dict[str, pl.DataFrame], adsl: pl.DataFrame, cv: Conventions | None = None) -> pl.DataFrame:
    cv = _cv(cv)
    vs = sdtm["vs"]
    vs = vs.select([c for c in vs.columns if not c.startswith("_") and c not in ("RFSTDTC", "RFXSTDTC")])
    trt = adsl.select("USUBJID", "TRTSDT", "TRTEDT")
    obs = vs.join(trt, on="USUBJID", how="left").with_columns(ADT=full_date("VSDTC"))
    obs = obs.with_columns(ADY=_study_day("ADT", "TRTSDT", cv["CV-05"]["day_zero"]),
                           PARAMCD=pl.when(pl.col("VSTESTCD").is_in(list(PARAMS))).then(pl.col("VSTESTCD")),
                           AVAL=pl.col("VSSTRESN"), ATPTN=pl.col("VSTPTNUM"), ATPT=pl.col("VSTPT"),
                           AVISIT=pl.when(pl.col("VISIT").str.contains(cv["CV-13"]["no_visit_pattern"])).then(None)  # CV-13
                           .otherwise(pl.col("VISIT").str.to_titlecase()),
                           AVISITN=pl.when(pl.col("VISIT") == "BASELINE").then(pl.lit(0.0))
                           .when(pl.col("VISIT").str.contains("WEEK"))
                           .then(pl.col("VISIT").str.replace("WEEK", "").str.strip_chars().cast(pl.Float64, strict=False))
                           .otherwise(None))
    # CV-14 (C13, sponsor study rule): one summary record per subject, parameter, analysis visit and date
    avg = (obs.filter(pl.col("AVAL").is_not_null()).group_by(["TRTSDT", "TRTEDT", *SUMMARY_BY], maintain_order=True)
           .agg(pl.col("AVAL").mean()).with_columns(DTYPE=pl.lit(cv["CV-14"]["dtype"])))
    a = pl.concat([obs.with_columns(DTYPE=pl.lit(None, dtype=pl.String)), avg], how="diagonal_relaxed")
    a = a.with_row_index("_K")
    on_trt = (pl.col("ADT") >= pl.col("TRTSDT")) & (pl.col("ADT") <= pl.col("TRTEDT"))
    if cv["CV-12"]["exclude_baseline_visit_on_start"]:   # CV-12
        on_trt = on_trt & ~((pl.col("ADT") == pl.col("TRTSDT")) & (pl.col("AVISIT") == "Baseline")).fill_null(False)
    basetypes = {float(k): v for k, v in cv["CV-15"]["by_timepoint"].items()}   # CV-15
    a = a.with_columns(ONTRTFL=pl.when(on_trt).then(pl.lit("Y")).otherwise(None),
                       BASETYPE=pl.when(pl.col("ATPTN").is_null()).then(pl.lit(cv["CV-15"]["no_timepoint"]))
                       .otherwise(pl.col("ATPTN").replace_strict(basetypes, default=None, return_dtype=pl.String)))
    # baseline per subject, basetype and parameter: CV-16 candidates (by date), CV-17 the first-dose day (C10),
    # CV-18 order and pick; CV-19 no candidate -> no BASE
    before = (pl.col("ADT") <= pl.col("TRTSDT")) if cv["CV-17"]["inclusive"] else (pl.col("ADT") < pl.col("TRTSDT"))
    cand = pl.col("AVAL").is_not_null() & before & pl.col("BASETYPE").is_not_null()
    if cv["CV-16"]["collected_only"]:
        cand = cand & pl.col("DTYPE").is_null()
    grouped = (a.filter(cand).sort(cv["CV-18"]["order_by"], nulls_last=False)
               .group_by(["USUBJID", "BASETYPE", "PARAMCD"], maintain_order=True))
    bl = (grouped.last() if cv["CV-18"]["pick"] == "last" else grouped.first()).select(
        "_K", "USUBJID", "BASETYPE", "PARAMCD", BASE="AVAL")
    a = a.join(bl.select("_K").with_columns(ABLFL=pl.lit("Y")), on="_K", how="left")
    a = a.join(bl.drop("_K"), on=["USUBJID", "BASETYPE", "PARAMCD"], how="left", nulls_equal=True)
    post = pl.col("AVISITN") > 0
    if cv["CV-21"]["at_baseline_visit"] == "computed":   # CV-21 (C14): collected records at the Baseline visit too
        post = post | ((pl.col("AVISITN") == 0) & pl.col("DTYPE").is_null())
    a = a.with_columns(CHG=pl.when(post).then(pl.col("AVAL") - pl.col("BASE")),
                       PCHG=pl.when(post & (pl.col("BASE") != 0)).then((pl.col("AVAL") - pl.col("BASE")) / pl.col("BASE").abs() * 100))
    # ANL01FL: the last record (by date, then value) per subject, parameter, visit, timepoint and type, on treatment
    analysis = (a.filter(pl.col("AVISITN").is_not_null() & (pl.col("ONTRTFL") == "Y")).sort(cv["CV-23"]["order_by"], nulls_last=False)
                .group_by(["USUBJID", "PARAMCD", "AVISIT", "ATPT", "DTYPE"], maintain_order=True))   # CV-23
    anl = ((analysis.last() if cv["CV-23"]["pick"] == "last" else analysis.first())
           .select("_K").with_columns(ANL01FL=pl.lit("Y")))
    a = a.join(anl, on="_K", how="left")
    a = a.with_columns(PARAM=pl.col("PARAMCD").replace_strict({k: v[0] for k, v in PARAMS.items()}, default=None),
                       PARAMN=pl.col("PARAMCD").replace_strict({k: v[1] for k, v in PARAMS.items()}, default=None,
                                                               return_dtype=pl.Float64),
                       AVALCAT1=pl.when(pl.col("PARAMCD") == "HEIGHT").then(
                           pl.when(pl.col("AVAL") > 100).then(pl.lit(">100 cm")).when(pl.col("AVAL") <= 100).then(pl.lit("<=100 cm"))),
                       AVALCA1N=pl.when(pl.col("PARAMCD") == "HEIGHT").then(
                           pl.when(pl.col("AVAL") > 100).then(pl.lit(1.0)).when(pl.col("AVAL") <= 100).then(pl.lit(2.0))))
    keep = [c for c in adsl.columns if c in ADVS_ORDER and c not in ("USUBJID", "TRTSDT", "TRTEDT")]
    a = a.drop([c for c in keep if c in a.columns]).join(adsl.select(["USUBJID", *keep]), on="USUBJID", how="left")
    a = a.with_columns(TRTP=pl.col("TRT01P"), TRTA=pl.col("TRT01A"), STUDYID=pl.coalesce("STUDYID", pl.col("STUDYID")))
    return a.sort("_K").select(ADVS_ORDER)


# --------------------------------------------------------------------------- comparison
def check(ref_adam: dict[str, pl.DataFrame], derived: dict[str, pl.DataFrame], scope: dict[str, Any]) -> dict[str, Any]:
    """Cell-by-cell comparison with the reference ADaM inside the zero-diff scope, paired by key (values-free)."""
    ign = {(e.get("dataset"), e["column"]) for e in scope.get("ignore_columns", [])}
    keys = {"adsl": ["USUBJID"], "adae": ["USUBJID", "AESEQ"], "advs": ADVS_KEY}
    res: dict[str, Any] = {}
    for ds, der in sorted(derived.items()):
        ref = ref_adam[ds]
        for e in scope.get("ignore_records", []):
            if e["dataset"] == ds:
                ref = ref.filter(~pl.all_horizontal([(pl.col(k) == v).fill_null(False) for k, v in e["where"].items()]))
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
            elif b == "SDTM" and c not in sdtm[SDTM_SOURCE[ds]].columns:
                gaps.append(f"{ds}.{c}: SDTM basis but not in {SDTM_SOURCE[ds].upper()}")
            elif b == "ADSL" and c not in ref_adam["adsl"].columns:
                gaps.append(f"{ds}.{c}: ADSL basis but not in ADSL")
            elif b == "excluded" and (ds, c) not in excluded:
                gaps.append(f"{ds}.{c}: excluded but not in zero_diff_scope.yaml")
            elif b not in BASES and b not in rulings:
                gaps.append(f"{ds}.{c}: cites {b}, which does not exist")
        gaps += [f"{ds}.{c}: not a reference column" for c in cols if c not in ref_adam[ds].columns]
    return gaps


def derive(sdtm: dict[str, pl.DataFrame], cv: Conventions | None = None) -> dict[str, pl.DataFrame]:
    cv = _cv(cv)
    adsl = derive_adsl(sdtm, cv)
    return {"adsl": adsl, "adae": derive_adae(sdtm, adsl, cv), "advs": derive_advs(sdtm, adsl, cv)}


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
