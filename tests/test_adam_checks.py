"""Tests for tools.adam_checks: a conforming synthetic study passes, and every rule fires on its own mutation."""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Callable
from pathlib import Path

import polars as pl
import pytest

from tools import adam_checks as ac

D1, D2 = dt.date(2014, 1, 2), dt.date(2014, 3, 1)


def _good() -> tuple[dict[str, pl.DataFrame], dict[str, pl.DataFrame]]:
    adsl = pl.DataFrame({
        "STUDYID": ["S", "S"], "USUBJID": ["A", "B"], "SUBJID": ["1", "2"], "SITEID": ["701", "701"],
        "AGE": [70.0, 60.0], "AGEU": ["YEARS", "YEARS"], "SEX": ["F", "M"], "RACE": ["WHITE", "ASIAN"],
        "ARM": ["Pbo", "Pbo"], "ACTARM": ["Pbo", "Pbo"], "TRT01P": ["Pbo", "Pbo"], "SAFFL": ["Y", "N"],
        "TRTSDT": [D1, None], "TRTEDT": [D2, None],
        "TRTSDTM": [dt.datetime(2014, 1, 2), None], "TRTEDTM": [dt.datetime(2014, 3, 1, 23, 59, 59), None],
        "TRTSTMF": ["H", None], "DTHDTF": [None, None], "DMDY": [1.0, -3.0],
    })
    adae = pl.DataFrame({
        "STUDYID": ["S"], "USUBJID": ["A"], "AESEQ": [1.0], "ASTDT": [D1], "AENDT": [D2],
        "ASTDTM": [dt.datetime(2014, 1, 2)], "AENDTM": [dt.datetime(2014, 3, 1)], "ASTDY": [1.0], "TRTEMFL": ["Y"],
        "AOCCIFL": [None], "ASTDTF": ["D"],
    }, schema_overrides={"AOCCIFL": pl.String})
    dm = pl.DataFrame({"USUBJID": ["A", "B"], "SUBJID": ["1", "2"], "SITEID": ["701", "701"], "AGE": [70.0, 60.0],
                       "AGEU": ["YEARS", "YEARS"], "SEX": ["F", "M"], "RACE": ["WHITE", "ASIAN"],
                       "ARM": ["Pbo", "Pbo"], "ACTARM": ["Pbo", "Pbo"]})
    return {"adsl": adsl, "adae": adae}, {"dm": dm, "ex": pl.DataFrame({"USUBJID": ["A"]})}


def _ids(adam: dict[str, pl.DataFrame], sdtm: dict[str, pl.DataFrame]) -> set[str]:
    return {i["core_id"] for i in ac.evaluate(adam, sdtm)["summary"]["issues"]}


def test_conforming_study_passes_every_rule() -> None:
    adam, sdtm = _good()
    s = ac.evaluate(adam, sdtm)["summary"]
    assert s["issues"] == [] and s["rule_status_counts"]["EXECUTION ERROR"] == 0
    assert s["rule_status_counts"]["SUCCESS"] + s["rule_status_counts"]["SKIPPED"] == len(ac.RULES)


def _set(ds: str, col: str, values: list) -> Callable:
    def f(adam: dict, sdtm: dict) -> None:
        adam[ds] = adam[ds].with_columns(pl.Series(col, values, dtype=adam[ds].schema.get(col)) if col in adam[ds].columns
                                         else pl.Series(col, values))
    return f


def _drop(ds: str, col: str) -> Callable:
    def f(adam: dict, sdtm: dict) -> None:
        adam[ds] = adam[ds].drop(col)
    return f


MUTATIONS: dict[str, Callable] = {
    "ADAM-001": lambda adam, sdtm: adam.pop("adsl"),
    "ADAM-054": lambda adam, sdtm: adam.__setitem__("adsl", pl.concat([adam["adsl"], adam["adsl"].head(1)])),
    **{f"ADAM-{i:03d}": _drop("adsl", v) for i, v in ac.ADSL_REQUIRED.items()},
    "ADAM-061": lambda adam, sdtm: adam.__setitem__("adsl", adam["adsl"].drop("TRTSDT", "TRTSDTM")),
    "ADAM-365": lambda adam, sdtm: adam.__setitem__("adsl", adam["adsl"].drop("TRTEDT", "TRTEDTM")),
    "ADAM-023": _set("adsl", "SAFFL", ["Y", None]),
    **{f"ADAM-{i:03d}": (lambda v: lambda adam, sdtm: sdtm.__setitem__("dm", sdtm["dm"].with_columns(
        (pl.col(v) * 2) if sdtm["dm"].schema[v].is_numeric() else (pl.col(v) + "X"))))(v) for i, v in ac.DM_EQUAL.items()},
    "ADAM-088": _drop("adae", "STUDYID"),
    "ADAM-089": _drop("adae", "USUBJID"),
    "ADAM-005": _set("adae", "TRTEMFL", ["y"]),
    "ADAM-013": lambda adam, sdtm: adam.__setitem__("adae", adam["adae"].rename({"AOCCIFL": "AOCCIFLAG"})),
    "ADAM-015": lambda adam, sdtm: adam.__setitem__("adae", adam["adae"].rename({"AOCCIFL": "AOCC-FL"})),
    "ADAM-017": _set("adsl", "RACE", ["W" * 201, "ASIAN"]),
    "ADAM-039": _set("adae", "ASTDTF", ["X"]),
    "ADAM-040": _set("adsl", "TRTSTMF", ["X", None]),
    "ADAM-058": lambda adam, sdtm: adam.__setitem__("adae", adam["adae"].with_columns(ASTDT=pl.lit("2014-01-02"))),
    "ADAM-060": lambda adam, sdtm: adam.__setitem__("adae", adam["adae"].with_columns(ASTDTM=pl.lit("2014-01-02T00:00"))),
    "ADAM-045": _set("adae", "ASTDT", [D2]),
    "ADAM-046": _set("adae", "ASTDY", [0.0]),
    "ADAM-121": _set("adsl", "TRTEDT", [dt.date(2014, 1, 1), None]),
    "ADAM-122": _set("adsl", "TRTEDTM", [dt.datetime(2014, 1, 1), None]),
    "ADAM-361": _set("adae", "AENDT", [dt.date(2014, 1, 1)]),
    "ADAM-362": _set("adae", "AENDTM", [dt.datetime(2014, 1, 1)]),
    "ADAM-053": lambda adam, sdtm: sdtm.__setitem__("dm", sdtm["dm"].filter(pl.col("USUBJID") == "B")),
    "ADAM-256": lambda adam, sdtm: adam.__setitem__("adae", adam["adae"].with_columns(USUBJID=pl.lit("Z"))),
}


def test_every_rule_has_a_mutation() -> None:
    assert set(MUTATIONS) == {r.core_id for r in ac.RULES}


@pytest.mark.parametrize("core_id", sorted(MUTATIONS))
def test_rule_fires_on_its_mutation(core_id: str) -> None:
    adam, sdtm = _good()
    MUTATIONS[core_id](adam, sdtm)
    assert core_id in _ids(adam, sdtm)


def test_summary_is_values_free_and_report_holds_keys(tmp_path: Path) -> None:
    adam, sdtm = _good()
    adam["adae"] = adam["adae"].with_columns(TRTEMFL=pl.lit("SECRET"))
    for name, df in adam.items():
        (tmp_path / "adam").mkdir(exist_ok=True)
        df.write_parquet(tmp_path / "adam" / f"{name}.parquet")
    (tmp_path / "sdtm").mkdir()
    sdtm["dm"].write_parquet(tmp_path / "sdtm" / "dm.parquet")
    s = ac.validate(tmp_path / "adam", tmp_path / "report.json", tmp_path / "sdtm")
    assert "SECRET" not in json.dumps(s) and "ADAM-005" in {i["core_id"] for i in s["issues"]}
    rep = json.loads((tmp_path / "report.json").read_text())
    assert any(d["core_id"] == "ADAM-005" and d["rows"][0]["USUBJID"] == "A" for d in rep["details"])
    # the cross-dataset rule that needs SDTM.EX is skipped without it, not failed
    assert "ADAM-061" not in {i["core_id"] for i in s["issues"]}
