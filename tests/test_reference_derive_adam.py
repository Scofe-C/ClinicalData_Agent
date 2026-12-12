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
