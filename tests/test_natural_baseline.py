"""Tests for datagen.natural_baseline on synthetic frames (never the real reference)."""

from __future__ import annotations

import json

import polars as pl

from datagen import natural_baseline as nb


def _frames() -> dict[str, pl.DataFrame]:
    return {
        "dm": pl.DataFrame({"USUBJID": ["A", "B", "S"], "ARMCD": ["Pbo", "Xan_Hi", None],
                            "ACTARMCD": ["Pbo", "Xan_Lo", None], "ARMNRS": [None, None, "SCREEN FAILURE"],
                            "RFXSTDTC": ["2014-01-02", "2014-02-01", None], "DTHDTC": [None, None, None],
                            "SEX": ["F", "M ", "F"], "RACE": ["WHITE"] * 3, "ETHNIC": ["X"] * 3}),
        "ae": pl.DataFrame({"USUBJID": ["A", "A", "B"], "AESEQ": [1, 2, 1], "AESPID": ["1", "2", "1"],
                            "AEDECOD": ["Headache", "Headache", "Nausea"],
                            "AESTDTC": ["2014-01-05", "2014-01-05", "2014-02"], "AEENDTC": ["2014-01-03", "2014-01-03", None],
                            "AESEV": ["MILD", "MILD", "mild"], "AESER": ["N"] * 3, "AEREL": ["NONE"] * 3, "AEOUT": ["RECOVERED"] * 3}),
        "ex": pl.DataFrame({"USUBJID": ["A", "A", "B"], "EXSTDTC": ["2014-01-02", "2014-01-02", "2014-02-01"],
                            "EXENDTC": ["2014-01-10", "2014-01-20", None]}),
        "ds": pl.DataFrame({"USUBJID": ["A"], "DSSTDTC": ["2014-03-01"], "DSDECOD": ["COMPLETED"], "DSCAT": ["X"],
                            "DSSPID": [" 1"]}),
        "sv": pl.DataFrame({"USUBJID": ["A", "A"], "VISITNUM": [3.0, 3.1], "VISIT": ["BASELINE", "UNSCHEDULED 3.1"],
                            "SVSTDTC": ["2014-01-02", "2014-01-09"]}),
        "vs": pl.DataFrame({"USUBJID": ["A"] * 3, "VISITNUM": [3.0] * 3, "VSTPTNUM": [1.0, 1.0, None],
                            "VSTESTCD": ["SYSBP", "DIABP", "HEIGHT"], "VSSTRESN": [70.0, 80.0, 68.0],
                            "VSORRES": ["70", "80", "68"], "VSORRESU": ["mmHg", "mmHg", "cm"],
                            "VSDTC": ["2014-01-02", "2014-01-02", "2014-01-03"]}).with_columns(
            pl.lit(None, dtype=pl.String).alias("VSPOS"), pl.lit(None, dtype=pl.String).alias("VSLOC")),
    }


def test_counts() -> None:
    b = nb.baseline(_frames())
    assert b["C06"]["randomized subjects with ARMCD != ACTARMCD"] == 1
    assert b["C05"]["screen failures (ruled by D-005)"] == 1
    assert b["C17"]["EX tie groups on subject+start (no tie-break rule)"] == 1
    assert b["C17"]["AE tie groups on subject+term+start (ruled by D-007)"] == 1
    assert b["C15"]["last EX record without EXENDTC"] == 1
    assert b["H05"]["AE end before start"] == 2
    assert b["H06"]["SYSBP < DIABP"] == 1
    assert b["H01"]["HEIGHT in cm below 100"] == 1
    assert b["H07"]["AE lines repeated on every collected field"] == 2
    assert b["H09"]["CT values with spaces or lower case"] == 2  # "mild", "M "; mmHg is CT as written
    assert b["H09"]["free-text values with spaces (PASS, kept as collected)"] == 1  # DSSPID
    assert b["C11"]["partial AESTDTC in the first-dose month"] == 1
    assert b["S04"]["unscheduled visits (ruled by D-008)"] == 1
    assert b["X02"]["VS form date != visit date"] == 1


def test_output_is_values_free() -> None:
    text = json.dumps(nb.baseline(_frames()))
    assert not any(v in text for v in ("Headache", "2014-", "mild", "Xan_Lo"))
