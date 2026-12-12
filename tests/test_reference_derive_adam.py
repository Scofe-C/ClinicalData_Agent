"""Tests for datagen.reference_derive_adam on synthetic SDTM (no reference data; values asserted exactly, K67)."""

from __future__ import annotations

import datetime as dt

import polars as pl
import pytest

from datagen import reference_derive_adam as ra

S1, S2, S3, S4 = "01-701-1", "01-701-2", "01-701-3", "01-701-4"


def _dm() -> pl.DataFrame:
    base = {c: [None] * 4 for c in ra.DM_COPY}
    base.update(STUDYID=["X"] * 4, USUBJID=[S1, S2, S3, S4], SUBJID=["1", "2", "3", "4"], COUNTRY=["USA"] * 4,
                AGE=[70.0, 64.0, 17.0, None], RACE=["WHITE", "ASIAN", None, "WHITE"],
                ARM=["Xan_Hi", "Pbo", "Pbo", None], ACTARM=["Xan_Lo", "Pbo", "Pbo", None])
    return pl.DataFrame(base, schema={c: (pl.Float64 if c in ("AGE", "DMDY") else pl.String) for c in ra.DM_COPY})


def _sdtm() -> dict[str, pl.DataFrame]:
    ex = pl.DataFrame({
        "USUBJID": [S1, S1, S2, S3], "EXSEQ": [1.0, 2.0, 1.0, 1.0], "EXDOSE": [54.0, 81.0, 0.0, 0.0],
        "EXTRT": ["XANOMELINE", "XANOMELINE", "PLACEBO", "PLACEBO"],
        "EXSTDTC": ["2014-01-02", "2014-02-01", "2014-03-01", "2014-04"],          # S3: partial start -> no TRTSDT
        "EXENDTC": ["2014-01-31", None, "2014-03-20", "2014-04-30"],               # S1: last record has no end (C15)
        "EXDOSFRQ": ["QD"] * 4, "EXDOSU": ["mg"] * 4,
    })
    ds = pl.DataFrame({
        "USUBJID": [S1, S1, S2, S4, S2], "DSSEQ": [1.0, 2.0, 1.0, 1.0, 2.0],
        "DSCAT": ["PROTOCOL MILESTONE", "DISPOSITION EVENT", "DISPOSITION EVENT", "DISPOSITION EVENT", "OTHER EVENT"],
        "DSDECOD": ["RANDOMIZED", "ADVERSE EVENT", "COMPLETED", "SCREEN FAILURE", "FINAL RETRIEVAL VISIT"],
        "DSTERM": ["R", "A", "C", "S", "F"], "DSSTDTC": ["2014-01-01", "2014-02-10", "2014-03-21", "2013-12", "2014-04-01"],
    })
    ae = pl.DataFrame({"USUBJID": [S1, S1], "AESEQ": [2.0, 1.0], "AEOUT": ["FATAL", "FATAL"],
                       "AEDECOD": ["SECOND", "FIRST"]})
    return {"dm": _dm(), "ex": ex, "ds": ds, "ae": ae}


def _row(df: pl.DataFrame, s: str) -> dict:
    return df.filter(pl.col("USUBJID") == s).to_dicts()[0]


def test_treatment_dates_and_population() -> None:
    a = ra.derive_adsl(_sdtm())
    r1, r2, r3, r4 = (_row(a, s) for s in (S1, S2, S3, S4))
    assert r1["TRTSDTM"] == dt.datetime(2014, 1, 2) and r1["TRTSTMF"] == "H" and r1["TRTSDT"] == dt.date(2014, 1, 2)
    # C15: the last record's end date is missing -> the latest non-missing end, never imputed
    assert r1["TRTEDTM"] == dt.datetime(2014, 1, 31, 23, 59, 59) and r1["TRTETMF"] == "H" and r1["TRTDURD"] == 30.0
    assert (r1["TRT01P"], r1["TRT01A"]) == ("Xan_Hi", "Xan_Lo")                    # C06
    assert r2["SAFFL"] == "Y"                                                     # C16: placebo dose 0 counts
    assert r3["SAFFL"] == "Y" and r3["TRTSDT"] is None                            # partial start: dosed, no date
    assert r4["SAFFL"] == "N" and r4["TRTSDT"] is None


def test_disposition_groupings_and_death() -> None:
    a = ra.derive_adsl(_sdtm())
    r1, r2, r3, r4 = (_row(a, s) for s in (S1, S2, S3, S4))
    assert (r1["EOSSTT"], r2["EOSSTT"], r3["EOSSTT"], r4["EOSSTT"]) == ("DISCONTINUED", "COMPLETED", "ONGOING", None)
    assert r1["EOSDT"] == dt.date(2014, 2, 10) and r1["RANDDT"] == dt.date(2014, 1, 1)
    assert r4["SCRFDT"] is None                                                   # partial date: not imputed
    assert r2["FRVDT"] == dt.date(2014, 4, 1)
    assert (r1["AGEGR1"], r2["AGEGR1"], r3["AGEGR1"], r4["AGEGR1"]) == (">64", "18-64", "<18", "Missing")
    assert (r1["RACEGR1"], r2["RACEGR1"], r3["RACEGR1"]) == ("White", "Non-white", "Missing")
    assert r1["REGION1"] == "NA"
    # X03-style fatal AE without a death record: cause from the first fatal AE by AESEQ
    assert (r1["DTHCAUS"], r1["DTHDOM"], r1["DTHCGR1"]) == ("FIRST", "AE", "ADVERSE EVENT")
    assert r2["DTHCAUS"] is None and r2["DTHCGR1"] is None
    assert a.columns == ra.ADSL_ORDER


def test_partial_death_date_imputes_first_with_flag() -> None:
    s = _sdtm()
    s["dm"] = s["dm"].with_columns(DTHDTC=pl.Series([None, "2014-05", "2014", None]))
    a = ra.derive_adsl(s)
    r2, r3 = _row(a, S2), _row(a, S3)
    assert (r2["DTHDT"], r2["DTHDTF"]) == (dt.date(2014, 5, 1), "D")
    assert (r3["DTHDT"], r3["DTHDTF"]) == (dt.date(2014, 1, 1), "M")
    assert r2["DTHADY"] == 62.0 and r2["LDDTHELD"] == 42.0                       # 03-01 -> 05-01 (+1); 03-20 -> 05-01


def test_two_disposition_events_are_refused() -> None:
    s = _sdtm()
    s["ds"] = pl.concat([s["ds"], s["ds"].filter((pl.col("USUBJID") == S2) & (pl.col("DSDECOD") == "COMPLETED"))])
    with pytest.raises(ra.DeriveError, match="more than one record"):
        ra.derive_adsl(s)


def test_check_reports_differences_and_honours_scope() -> None:
    der = ra.derive_adsl(_sdtm())
    ref = der.with_columns(pl.when(pl.col("USUBJID") == S1).then(pl.lit("<= 30")).otherwise(pl.col("LDDTHGR1")).alias("LDDTHGR1"),
                           LSTALVDT=pl.lit(None, dtype=pl.Date))
    out = ra.check({"adsl": ref}, {"adsl": der}, {"ignore_columns": [{"dataset": "adsl", "column": "LSTALVDT"}]})
    assert not out["ok"] and out["datasets"]["adsl"]["differ"] == {"LDDTHGR1": 1}
    assert out["datasets"]["adsl"]["not_derived"] == []
    out = ra.check({"adsl": der.with_columns(LSTALVDT=pl.lit(None, dtype=pl.Date))}, {"adsl": der}, {})
    assert out["datasets"]["adsl"]["not_derived"] == ["LSTALVDT"] and not out["ok"]


# --------------------------------------------------------------------------- ADAE (P4b U7a)
def _ae(rows: list[dict]) -> pl.DataFrame:
    cols = [c for c in ra.ADAE_ORDER if c not in ra.ADSL_ORDER and c not in ra.ADAE_DERIVED] + ["USUBJID"]
    cols = ["STUDYID", *cols]
    full = [{"STUDYID": "X"} | {c: r.get(c) for c in cols if c != "STUDYID"} for r in rows]
    return pl.DataFrame(full, schema={c: (pl.Float64 if c in ("AESEQ", "AESTDY", "AEENDY") else pl.String) for c in cols})


def test_adae_dates_flags_and_teae_window() -> None:
    s = _sdtm()
    s["ae"] = _ae([
        {"USUBJID": S1, "AESEQ": 1.0, "AESTDTC": "2014-01", "AEENDTC": "2014-02", "AESEV": "MILD"},      # first-dose month
        {"USUBJID": S1, "AESEQ": 2.0, "AESTDTC": "2013-12", "AEENDTC": "2014-01-05", "AESEV": "SEVERE"},  # before
        {"USUBJID": S1, "AESEQ": 3.0, "AESTDTC": "2014", "AEENDTC": None, "AESEV": "SEVERE"},             # year only
        {"USUBJID": S1, "AESEQ": 4.0, "AESTDTC": "2014-03-05", "AEENDTC": "2014-03", "AESEV": "MODERATE"},
    ])
    adae = ra.derive_adae(s, ra.derive_adsl(s))
    r = {x["AESEQ"]: x for x in adae.to_dicts()}
    assert (r[1.0]["ASTDT"], r[1.0]["ASTDTF"], r[1.0]["ASTTMF"], r[1.0]["TRTEMFL"]) == (dt.date(2014, 1, 2), "D", "H", "Y")
    assert (r[2.0]["ASTDT"], r[2.0]["ASTDTF"], r[2.0]["TRTEMFL"]) == (dt.date(2013, 12, 1), "D", None)
    assert (r[3.0]["ASTDT"], r[3.0]["ASTDTF"], r[3.0]["TRTEMFL"]) == (dt.date(2014, 1, 2), "M", "Y")
    assert r[4.0]["TRTEMFL"] is None                                   # 2014-03-05 is after TRTEDT (01-31) + 30
    # end: last day of the month, capped at EOSDT (2014-02-10) only when EOSDT lies inside the collected month
    assert (r[1.0]["AENDT"], r[1.0]["AENDTF"], r[1.0]["AENDTM"]) == (dt.date(2014, 2, 10), "D", dt.datetime(2014, 2, 10, 23, 59, 59))
    assert (r[4.0]["AENDT"], r[4.0]["AENDTF"]) == (dt.date(2014, 3, 31), "D")
    assert (r[2.0]["ASTDY"], r[2.0]["AENDY"], r[2.0]["ADURN"], r[2.0]["ADURU"]) == (-32.0, 4.0, 36.0, "days")
    assert r[3.0]["ADURN"] is None and r[3.0]["ADURU"] is None
    # last dose and dose at onset
    assert (r[1.0]["LDOSEDTM"], r[1.0]["DOSEON"]) == (dt.datetime(2014, 1, 2), 54.0)
    assert (r[4.0]["LDOSEDTM"], r[4.0]["DOSEON"]) == (dt.datetime(2014, 1, 31), 81.0)   # open-ended record at onset
    assert (r[2.0]["LDOSEDTM"], r[2.0]["DOSEON"]) == (None, None)
    # first occurrence of the most severe treatment-emergent AE
    assert {k: v["AOCCIFL"] for k, v in r.items()} == {1.0: None, 2.0: None, 3.0: "Y", 4.0: None}
    assert (r[3.0]["ASEVN"], r[1.0]["ASEVN"]) == (3, 1)
    assert adae.columns == ra.ADAE_ORDER and r[1.0]["TRT01A"] == "Xan_Lo"


def test_adae_refuses_unknown_dosing_frequency() -> None:
    s = _sdtm()
    s["ex"] = s["ex"].with_columns(EXDOSFRQ=pl.lit("BID"))
    s["ae"] = _ae([{"USUBJID": S1, "AESEQ": 1.0, "AESTDTC": "2014-01-05"}])
    with pytest.raises(ra.DeriveError, match="QD"):
        ra.derive_adae(s, ra.derive_adsl(s))


# --------------------------------------------------------------------------- ADVS (P4b U7b)
VS_COLS = ["STUDYID", "DOMAIN", "USUBJID", "VSSEQ", "VSTESTCD", "VSTEST", "VSPOS", "VSORRES", "VSORRESU", "VSSTRESC",
           "VSSTRESN", "VSSTRESU", "VSSTAT", "VSLOC", "VSBLFL", "VISITNUM", "VISIT", "VISITDY", "VSDTC", "VSDY", "VSTPT",
           "VSTPTNUM", "VSELTM", "VSTPTREF"]
NUM = {"VSSEQ", "VSSTRESN", "VISITNUM", "VISITDY", "VSDY", "VSTPTNUM"}


def _vs(rows: list[tuple]) -> pl.DataFrame:
    keys = ["VSSEQ", "VSTESTCD", "VISIT", "VISITNUM", "VSDTC", "VSTPTNUM", "VSSTRESN"]
    out = [{c: None for c in VS_COLS} | {"STUDYID": "X", "DOMAIN": "VS", "USUBJID": S1} | dict(zip(keys, r)) for r in rows]
    for o in out:
        o["VSTPT"] = {815.0: "AFTER LYING DOWN FOR 5 MINUTES", 816.0: "AFTER STANDING FOR 1 MINUTE"}.get(o["VSTPTNUM"])
    return pl.DataFrame(out, schema={c: (pl.Float64 if c in NUM else pl.String) for c in VS_COLS})


def test_advs_summary_records_baselines_and_changes() -> None:
    s = _sdtm()                                                   # S1: TRTSDT 2014-01-02, TRTEDT 2014-01-31
    s["vs"] = _vs([
        (1.0, "SYSBP", "SCREENING 1", 1.0, "2013-12-20", 815.0, 120.0),
        (2.0, "SYSBP", "UNSCHEDULED 1.1", 1.1, "2013-12-20", 815.0, 124.0),   # same date, no analysis visit either
        (3.0, "SYSBP", "BASELINE", 3.0, "2014-01-02", 815.0, 130.0),
        (4.0, "SYSBP", "BASELINE", 3.0, "2014-01-02", 816.0, 128.0),
        (5.0, "SYSBP", "WEEK 2", 4.0, "2014-01-16", 815.0, 143.0),
        (6.0, "WEIGHT", "BASELINE", 3.0, "2014-01-02", None, 70.0),
        (7.0, "WEIGHT", "WEEK 2", 4.0, "2014-01-16", None, 72.0),
        (8.0, "HEIGHT", "SCREENING 1", 1.0, "2013-12-20", None, 101.0),
    ])
    a = ra.derive_advs(s, ra.derive_adsl(s))
    assert a.columns == ra.ADVS_ORDER
    obs = {r["VSSEQ"]: r for r in a.filter(pl.col("DTYPE").is_null()).to_dicts()}
    avg = {(r["PARAMCD"], r["AVISIT"], r["ADT"]): r for r in a.filter(pl.col("DTYPE") == "AVERAGE").to_dicts()}
    # C13 summary records: the two same-day records without an analysis visit form ONE group
    assert len(avg) == 6 and avg[("SYSBP", None, dt.date(2013, 12, 20))]["AVAL"] == 122.0
    assert avg[("SYSBP", "Baseline", dt.date(2014, 1, 2))]["AVAL"] == 129.0
    assert avg[("SYSBP", "Week 2", dt.date(2014, 1, 16))]["VSSEQ"] is None and avg[("SYSBP", "Week 2", dt.date(2014, 1, 16))]["ATPTN"] is None
    # BASETYPE by timepoint; baselines within subject, parameter and BASETYPE
    assert (obs[3.0]["BASETYPE"], obs[4.0]["BASETYPE"], obs[6.0]["BASETYPE"]) == (
        "LAST: AFTER LYING DOWN FOR 5 MINUTES", "LAST: AFTER STANDING FOR 1 MINUTE", "LAST")
    assert {k: v["ABLFL"] for k, v in obs.items()} == {1.0: None, 2.0: None, 3.0: "Y", 4.0: "Y", 5.0: None, 6.0: "Y",
                                                       7.0: None, 8.0: "Y"}
    assert (obs[5.0]["BASE"], obs[5.0]["CHG"], obs[5.0]["PCHG"]) == (130.0, 13.0, 10.0)
    assert (obs[7.0]["CHG"], obs[7.0]["PCHG"]) == (2.0, 2.0 / 70.0 * 100)
    assert (obs[3.0]["CHG"], obs[1.0]["BASE"], obs[1.0]["CHG"]) == (None, 130.0, None)   # baseline visit; no analysis visit
    w2 = avg[("SYSBP", "Week 2", dt.date(2014, 1, 16))]
    assert (w2["BASETYPE"], w2["BASE"], w2["CHG"]) == ("LAST", None, None)               # no observed LAST baseline for SYSBP
    # on-treatment and analysis flags
    assert (obs[3.0]["ONTRTFL"], obs[5.0]["ONTRTFL"], obs[1.0]["ONTRTFL"]) == (None, "Y", None)
    assert (obs[5.0]["ANL01FL"], w2["ANL01FL"], obs[3.0]["ANL01FL"]) == ("Y", "Y", None)
    assert (obs[8.0]["AVALCAT1"], obs[8.0]["AVALCA1N"], obs[6.0]["AVALCAT1"]) == (">100 cm", 1.0, None)
    assert (obs[5.0]["AVISITN"], obs[5.0]["ADY"], obs[1.0]["ADY"], obs[5.0]["PARAMN"]) == (2.0, 15.0, -13.0, 1.0)
    assert obs[5.0]["TRTA"] == "Xan_Lo" and obs[5.0]["PARAM"] == "Systolic Blood Pressure (mmHg)"
