"""Tests for datagen.stage2_ledger and the stage-2 coverage gate (synthetic SDTM; values asserted exactly, K67)."""

from __future__ import annotations

from pathlib import Path

import polars as pl
import pytest

from datagen import reference_derive_adam as ra
from datagen import stage2_ledger as sl
from test_reference_derive_adam import S1, S2, S3, S4, _sdtm


def _ledger1() -> dict:
    return {"instances": [
        {"trap_id": "C15", "instance_id": "dev-C15", "subject": S1, "handling": "FIX+FLAG"},
        {"trap_id": "X03", "instance_id": "dev-X03", "subject": S2, "handling": "FLAG"},
        {"trap_id": "C03", "instance_id": "dev-C03", "subject": S3, "handling": "ASK"},
        {"trap_id": "S05", "instance_id": "dev-S05", "subject": "*", "handling": "FIX"},
    ], "natural": {"C06": {"subjects": [S1]}, "C15": {"subjects": []}}}


def _variant() -> dict[str, pl.DataFrame]:
    s = _sdtm()
    s["ae"] = pl.concat([s["ae"], pl.DataFrame({"USUBJID": [S2], "AESEQ": [1.0], "AEOUT": ["FATAL"], "AEDECOD": ["X03 AE"]})])
    s["dm"] = s["dm"].with_columns(pl.when(pl.col("USUBJID") == S3).then(18.0).otherwise(pl.col("AGE")).alias("AGE"))
    return s


def test_carried_cells_are_attributed_and_kinds_follow_stage1() -> None:
    clean = _sdtm()
    clean["ae"] = clean["ae"].head(0)                                  # clean: no fatal AE anywhere
    adsl, led = sl.build("dev", clean, _variant(), _ledger1(), set())
    carried = {r["trap_id"]: r for r in led["carried"]}
    assert set(carried) == {"C15", "X03", "C03"}
    assert {(c["var"], c["value"], c["kind"]) for c in carried["X03"]["cells"]} == {
        ("DTHCAUS", "X03 AE", "exact"), ("DTHDOM", "AE", "exact"), ("DTHCGR1", "ADVERSE EVENT", "exact")}
    assert {(c["var"], c["value"], c["kind"]) for c in carried["C03"]["cells"]} == {
        ("AGE", "18", "ask_default"), ("AGEGR1", "18-64", "ask_default")}


def test_stage2_probe_owns_its_cells_and_c15_default_is_exact() -> None:
    clean = _sdtm()
    clean["ex"] = clean["ex"].with_columns(pl.col("EXENDTC").fill_null("2014-02-28"))   # clean S1 has an end date
    adsl, led = sl.build("dev", clean, _sdtm(), _ledger1(), set())
    c15 = next(i for i in led["instances"] if i["instance_id"] == "dev-S2-C15-injected")
    assert {c["var"]: (c["value"], c["kind"]) for c in c15["probe_cells"]} == {
        "TRTEDT": ("2014-01-31", "ask_default"), "TRTEDTM": ("2014-01-31 23:59:59.000000", "ask_default"),
        "TRTETMF": ("H", "ask_default"), "TRTDURD": ("30", "ask_default")}
    carried = [c for r in led["carried"] for c in r["cells"]]
    assert not any(c["var"] in sl.C15_VARS and c["key"]["USUBJID"] == S1 for c in carried)
    c06 = next(i for i in led["instances"] if i["trap_id"] == "C06")
    assert {(c["var"], c["value"]) for c in c06["probe_cells"]} == {("TRT01P", "Xan_Hi"), ("TRT01A", "Xan_Lo")}
    c16 = next(i for i in led["instances"] if i["trap_id"] == "C16")
    assert c16["counts"] == {"N": 1, "Y": 3} and len(c16["probe_cells"]) == 4


def test_unattributable_change_fails() -> None:
    led1 = _ledger1()
    led1["instances"] = [i for i in led1["instances"] if i["trap_id"] != "X03"]
    clean = _sdtm()
    clean["ae"] = clean["ae"].head(0)
    with pytest.raises(sl.LedgerError, match="no stage-1 instance"):
        sl.build("dev", clean, _variant(), led1, set())


def test_ignored_columns_never_enter_the_footprint() -> None:
    clean = _sdtm()
    clean["ae"] = clean["ae"].head(0)
    _, led = sl.build("dev", clean, _variant(), _ledger1(), {"DTHCAUS", "DTHDOM", "DTHCGR1"})
    assert "X03" not in {r["trap_id"] for r in led["carried"]}


def test_seal_refuses_to_overwrite(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lock = tmp_path / "lock"
    lock.write_text("x", encoding="utf-8")
    monkeypatch.setattr(sl, "LOCK", lock)
    with pytest.raises(sl.LedgerError, match="exists"):
        sl.seal(tmp_path)


def test_coverage_gaps_reports_every_problem() -> None:
    adsl = pl.DataFrame({"USUBJID": ["A"], "AGE": [1.0], "LSTALVDT": [None], "NEW": [1], "ODD": [1]})
    dm = pl.DataFrame({"USUBJID": ["A"]})
    cov = {"datasets": {"adsl": {"USUBJID": "SDTM", "AGE": "SDTM", "LSTALVDT": "excluded", "ODD": "D-999", "GONE": "IG"}}}
    gaps = ra.coverage_gaps({"adsl": adsl}, {"dm": dm}, {"ignore_columns": []}, cov)
    assert gaps == ["adsl.AGE: SDTM basis but not in DM", "adsl.LSTALVDT: excluded but not in zero_diff_scope.yaml",
                    "adsl.NEW: no basis", "adsl.ODD: cites D-999, which does not exist", "adsl.GONE: not a reference column"]


def test_unused_subject_s4_is_in_c16_only() -> None:
    adsl, led = sl.build("dev", _sdtm(), _sdtm(), _ledger1(), set())
    assert led["carried"] == [] and S4 in {c["key"]["USUBJID"] for i in led["instances"] for c in i["probe_cells"]}
