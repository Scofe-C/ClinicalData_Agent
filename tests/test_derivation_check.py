"""Tests for datagen.derivation_check helpers (synthetic data only)."""

from __future__ import annotations

import polars as pl

from datagen import derivation_check as dc


def test_study_day_has_no_day_zero_and_nulls_partials() -> None:
    df = pl.DataFrame({"D": ["2014-01-10", "2014-01-09", "2014-01-15T08:00", "2014-01", None],
                       "R": ["2014-01-10"] * 5})
    got = df.select(dc.study_day("D", "R").alias("dy"))["dy"].to_list()
    assert got == [1.0, -1.0, 6.0, None, None]


def test_compare_counts_null_equal_and_mismatch() -> None:
    target = pl.DataFrame({"K": ["a", "b", "c"], "V": ["x", None, "y"]})
    pred = pl.DataFrame({"K": ["a", "b", "c"], "pred": ["x", None, "z"]})
    assert dc.compare(target, ["K"], "V", pred) == {"share": 0.6667, "mismatch": 1}


def test_compare_rejects_non_unique_prediction_keys() -> None:
    target = pl.DataFrame({"K": ["a"], "V": ["x"]})
    pred = pl.DataFrame({"K": ["a", "a"], "pred": ["x", "x"]})
    assert dc.compare(target, ["K"], "V", pred)["share"] is None


def test_seq_by_orders_within_subject_with_nulls_first() -> None:
    f = {"ex": pl.DataFrame({"USUBJID": ["S1", "S1", "S2"], "EXSTDTC": ["2014-02-01", None, "2014-01-01"]})}
    got = dc.seq_by(f, "ex", "EXSEQ", ["EXSTDTC"]).sort("_r")["pred"].to_list()
    assert got == [2.0, 1.0, 1.0]


def test_unscheduled_visitnum_counts_since_last_scheduled() -> None:
    sv = pl.DataFrame({"USUBJID": ["S1"] * 4, "VISITNUM": [1.0, 1.1, 1.2, 2.0],
                       "VISIT": ["SCREENING 1", "UNSCHEDULED 1.1", "UNSCHEDULED 1.2", "SCREENING 2"],
                       "SVSTDTC": ["2014-01-01", "2014-01-03", "2014-01-05", "2014-01-10"]})
    got = dc.unscheduled_visitnum({"sv": sv}, 0.1).sort("_r")["pred"].to_list()
    assert got == [1.0, 1.1, 1.2, 2.0]


def test_vs_conversion_and_rounding() -> None:
    vs = pl.DataFrame({"VSTESTCD": ["WEIGHT", "TEMP", "SYSBP", "HEIGHT"], "VSORRES": ["150", "98.6", "120", "x"],
                       "VSORRESU": ["LB", "F", "mmHg", "IN"]})
    conv = {("WEIGHT", "LB"): lambda x: x * 0.4536, ("TEMP", "F"): lambda x: (x - 32) * 5 / 9}
    got = dc.vs_conv({"vs": vs}, conv, 2).sort("_r")["pred"].to_list()
    assert got == [68.04, 37.0, 120.0, None]  # non-numeric result -> no standard value


def test_num_formats_shortest() -> None:
    assert dc._num(3.0) == "3" and dc._num(68.04) == "68.04" and dc._num(None) is None
