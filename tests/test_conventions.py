"""Tests for datagen.conventions and the conventions the judge-side ADaM derivation reads (synthetic data)."""

from __future__ import annotations

import copy
import datetime as dt

import polars as pl
import pytest
import yaml

from datagen import conventions
from datagen import reference_derive_adam as ra
from test_reference_derive_adam import S1, _ae, _sdtm, _vs

DOC = yaml.safe_load(conventions.FILE.read_text(encoding="utf-8"))


def _with(cid: str, **params: object) -> dict:
    cv = copy.deepcopy(conventions.load())
    cv[cid] = cv[cid] | params
    return cv


def test_the_file_loads_and_every_supported_convention_has_params() -> None:
    cv = conventions.load()
    assert set(cv) == set(conventions.SUPPORTED)
    unruled = {e["id"]: e["traps"] for e in DOC["conventions"] if e["status"] == "unruled_trap"}
    assert unruled == {"CV-03": ["C15"], "CV-17": ["C10"], "CV-21": ["C14"]}


@pytest.mark.parametrize("mutate,message", [
    (lambda d: d["conventions"][0]["params"].update(extra=1), "CV-01.extra: unknown parameter"),
    (lambda d: d["conventions"][0]["params"].pop("placebo_zero_dose"), "CV-01.placebo_zero_dose: missing"),
    (lambda d: next(e for e in d["conventions"] if e["id"] == "CV-16")["params"].update(selection="by_visit"),
     "CV-16.selection: 'by_visit' is not implemented"),
    (lambda d: next(e for e in d["conventions"] if e["id"] == "CV-09").update(params={"x": 1}), "CV-09: has params"),
    (lambda d: d["conventions"].pop(), "CV-23: missing from the file"),
    (lambda d: d["conventions"][1].update(status="maybe"), "CV-02: status 'maybe'"),
    (lambda d: d["conventions"].append(copy.deepcopy(d["conventions"][0])), "CV-01: listed twice"),
])
def test_a_convention_the_derivation_does_not_implement_is_refused(mutate, message: str) -> None:
    doc = copy.deepcopy(DOC)
    mutate(doc)
    with pytest.raises(conventions.ConventionError, match=message.replace("(", r"\(").replace(".", r"\.")):
        conventions.check(doc)


VS = [(3.0, "SYSBP", "SCREENING 1", 1.0, "2013-12-20", 815.0, 120.0),
      (4.0, "SYSBP", "BASELINE", 3.0, "2014-01-02", 815.0, 130.0),      # on the first-dose day (TRTSDT)
      (5.0, "SYSBP", "WEEK 2", 4.0, "2014-01-16", 815.0, 143.0)]


def _advs(cv: dict) -> dict[float, dict]:
    s = _sdtm()
    s["vs"] = _vs(VS)
    a = ra.derive_advs(s, ra.derive_adsl(s, cv), cv)
    return {r["VSSEQ"]: r for r in a.filter(pl.col("DTYPE").is_null()).to_dicts()}


def test_cv17_decides_whether_the_first_dose_day_is_baseline() -> None:
    on = _advs(conventions.load())
    assert (on[4.0]["ABLFL"], on[5.0]["BASE"], on[5.0]["CHG"]) == ("Y", 130.0, 13.0)
    off = _advs(_with("CV-17", inclusive=False))                      # strictly before the first dose
    assert (off[3.0]["ABLFL"], off[4.0]["ABLFL"], off[5.0]["BASE"], off[5.0]["CHG"]) == ("Y", None, 120.0, 23.0)


def test_cv21_change_at_the_baseline_visit() -> None:
    assert _advs(conventions.load())[4.0]["CHG"] is None
    computed = _advs(_with("CV-21", at_baseline_visit="computed"))
    assert (computed[4.0]["CHG"], computed[4.0]["PCHG"], computed[3.0]["CHG"]) == (0.0, 0.0, None)


def test_cv18_pick_first_takes_the_earliest_candidate() -> None:
    assert _advs(_with("CV-18", pick="first"))[5.0]["BASE"] == 120.0


def _adae(cv: dict, rows: list[dict]) -> dict[float, dict]:
    s = _sdtm()
    s["ae"] = _ae(rows)
    return {r["AESEQ"]: r for r in ra.derive_adae(s, ra.derive_adsl(s, cv), cv).to_dicts()}


def test_cv10_cv11_and_cv05_change_adae_as_stated() -> None:
    rows = [{"USUBJID": S1, "AESEQ": 1.0, "AESTDTC": "2014-01-16", "AEENDTC": "2014-01-13"},   # end before start
            {"USUBJID": S1, "AESEQ": 2.0, "AESTDTC": "2014-02-20", "AEENDTC": None}]           # TRTEDT 2014-01-31 + 20
    base = _adae(conventions.load(), rows)
    assert (base[1.0]["ADURN"], base[2.0]["TRTEMFL"], base[1.0]["ASTDY"]) == (-3.0, "Y", 15.0)
    assert _adae(_with("CV-11", window_days=10), rows)[2.0]["TRTEMFL"] is None
    assert _adae(_with("CV-05", day_zero=True), rows)[1.0]["ASTDY"] == 14.0
    s = _sdtm()
    s["ae"] = _ae([{"USUBJID": S1, "AESEQ": 1.0, "AESTDTC": "2014-01-16", "AEENDTC": "2014-01-20"}])
    never = ra.derive_adae(s, ra.derive_adsl(s), _with("CV-10", add_one="never"))
    assert never["ADURN"][0] == 4.0


def test_cv01_placebo_zero_dose_decides_safety_and_treatment_start() -> None:
    s = _sdtm()
    adsl = {r["USUBJID"]: r for r in ra.derive_adsl(s, _with("CV-01", placebo_zero_dose=False)).to_dicts()}
    assert adsl["01-701-2"]["SAFFL"] == "N" and adsl["01-701-2"]["TRTSDT"] is None
    assert {r["USUBJID"]: r for r in ra.derive_adsl(s).to_dicts()}["01-701-2"]["TRTSDT"] == dt.date(2014, 3, 1)
