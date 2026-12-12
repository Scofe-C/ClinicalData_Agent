"""Tests for datagen.stage2_ledger and the stage-2 coverage gate (synthetic SDTM; values asserted exactly, K67)."""

from __future__ import annotations

from pathlib import Path

import polars as pl
import pytest

from datagen import reference_derive_adam as ra
from datagen import stage2_ledger as sl
from test_reference_derive_adam import S1, S2, S3, S4, _ae, _sdtm, _vs

ADSL = ("adsl",)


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
    adsl, led = sl.build("dev", clean, _variant(), _ledger1(), {}, datasets=ADSL)
    carried = {r["trap_id"]: r for r in led["carried"]}
    assert set(carried) == {"C15", "X03", "C03"}
    assert {(c["var"], c["value"], c["kind"]) for c in carried["X03"]["cells"]} == {
        ("DTHCAUS", "X03 AE", "exact"), ("DTHDOM", "AE", "exact"), ("DTHCGR1", "ADVERSE EVENT", "exact")}
    assert {(c["var"], c["value"], c["kind"]) for c in carried["C03"]["cells"]} == {
        ("AGE", "18", "ask_default"), ("AGEGR1", "18-64", "ask_default")}


def test_stage2_probe_owns_its_cells_and_c15_default_is_exact() -> None:
    clean = _sdtm()
    clean["ex"] = clean["ex"].with_columns(pl.col("EXENDTC").fill_null("2014-02-28"))   # clean S1 has an end date
    adsl, led = sl.build("dev", clean, _sdtm(), _ledger1(), {}, datasets=ADSL)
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
        sl.build("dev", clean, _variant(), led1, {}, datasets=ADSL)


def test_ignored_columns_never_enter_the_footprint() -> None:
    clean = _sdtm()
    clean["ae"] = clean["ae"].head(0)
    _, led = sl.build("dev", clean, _variant(), _ledger1(), {"adsl": {"DTHCAUS", "DTHDOM", "DTHCGR1"}}, datasets=ADSL)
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
    adsl, led = sl.build("dev", _sdtm(), _sdtm(), _ledger1(), {}, datasets=ADSL)
    assert led["carried"] == [] and S4 in {c["key"]["USUBJID"] for i in led["instances"] for c in i["probe_cells"]}


# ---------------------------------------------------------------- ADAE and ADVS (P4b U7c)
def _ledger1_c11() -> dict:
    return {"instances": [{"trap_id": "C11", "instance_id": "dev-C11", "subject": S1, "handling": "FIX"}],
            "natural": {"C06": {"subjects": []}, "C15": {"subjects": []}}}


VS_ROWS = [
    (1.0, "SYSBP", "SCREENING 1", 1.0, "2013-12-20", 815.0, 120.0),
    (2.0, "SYSBP", "UNSCHEDULED 1.1", 1.1, "2013-12-20", 815.0, 124.0),
    (3.0, "SYSBP", "BASELINE", 3.0, "2014-01-02", 815.0, 130.0),
    (4.0, "SYSBP", "BASELINE", 3.0, "2014-01-02", 816.0, 128.0),
    (5.0, "SYSBP", "WEEK 2", 4.0, "2014-01-16", 815.0, 143.0),
    (6.0, "WEIGHT", "BASELINE", 3.0, "2014-01-02", None, 70.0),
    (7.0, "WEIGHT", "WEEK 2", 4.0, "2014-01-16", None, 72.0),
    (8.0, "HEIGHT", "SCREENING 1", 1.0, "2013-12-20", None, 101.0),
]


def _full(vs_rows: list[tuple] = VS_ROWS) -> dict[str, pl.DataFrame]:
    s = _sdtm()
    s["ae"] = _ae([{"USUBJID": S1, "AESEQ": 1.0, "AESTDTC": "2014-01", "AEENDTC": "2014-02"},       # injected C11
                   {"USUBJID": S1, "AESEQ": 2.0, "AESTDTC": "2014-01-20", "AEENDTC": None},
                   {"USUBJID": S2, "AESEQ": 1.0, "AESTDTC": "2014-02", "AEENDTC": None}])           # natural partial
    s["vs"] = _vs(vs_rows)
    return s


def _by(led: dict, trap: str, origin: str = "natural") -> list[dict]:
    return next(i for i in led["instances"] if i["trap_id"] == trap and i["origin"] == origin)["probe_cells"]


def test_adae_and_advs_instances_probe_exact_values() -> None:
    adam, led = sl.build("dev", _full(), _full(), _ledger1_c11(), {})
    assert led["datasets"] == ["adsl", "adae", "advs"] and led["carried"] == []
    k = lambda s, q: {"USUBJID": s, "AESEQ": q}                                  # noqa: E731
    assert [(c["key"], c["var"], c["value"]) for c in _by(led, "C11", "injected")] == [
        (k(S1, "1"), "ASTDT", "2014-01-02"), (k(S1, "1"), "ASTDTF", "D"), (k(S1, "1"), "TRTEMFL", "Y")]
    assert [(c["key"], c["var"], c["value"], c["kind"]) for c in _by(led, "C11")] == [
        (k(S2, "1"), "ASTDT", "2014-02-01", "exact"), (k(S2, "1"), "ASTDTF", "D", "exact"),
        (k(S2, "1"), "TRTEMFL", None, "exact")]                                  # S2 starts treatment 2014-03-01
    # C10: the baselines on the first-dose day (SYSBP 815 and 816, WEIGHT); HEIGHT's screening baseline is not one
    c10 = _by(led, "C10")
    assert sorted((c["key"]["VSSEQ"], c["var"], c["value"]) for c in c10) == [
        ("3", "ABLFL", "Y"), ("3", "BASE", "130"), ("4", "ABLFL", "Y"), ("4", "BASE", "128"),
        ("6", "ABLFL", "Y"), ("6", "BASE", "70")]
    assert {c["kind"] for c in c10} == {"ask_default"}
    c14 = _by(led, "C14")
    assert sorted((c["key"]["VSSEQ"], c["var"]) for c in c14) == [(q, v) for q in ("3", "4", "6") for v in ("CHG", "PCHG")]
    assert {c["value"] for c in c14} == {None} and {c["kind"] for c in c14} == {"ask_default"}
    assert sorted((c["key"]["VSSEQ"], c["value"]) for c in _by(led, "C12")) == [("1", None), ("2", None), ("8", None)]
    assert sorted(float(c["value"]) for c in _by(led, "C13")) == [70.0, 72.0, 101.0, 122.0, 129.0, 143.0]
    assert {i["subject"] for i in led["instances"] if i["trap_id"] in ("C10", "C12", "C13", "C14")} == {"*"}


def test_moved_record_is_carried_with_its_key_parts_and_adsl_columns_are_skipped() -> None:
    rows = [r if r[0] != 5.0 else (5.0, "SYSBP", "WEEK 2", 4.0, "2014-01-17", 815.0, 143.0) for r in VS_ROWS]
    merged = sl.adsl_merged()
    assert "TRT01A" in merged["advs"] and "TRTSDT" in merged["adae"]
    _, led = sl.build("dev", _full(), _full(rows), _ledger1_c11(), {}, merged)
    cells = [c for r in led["carried"] for c in r["cells"] if c["dataset"] == "advs"]
    assert {r["from_instance"] for r in led["carried"]} == {"dev-C11"}
    assert ("ADT", "2014-01-17") in {(c["var"], c["value"]) for c in cells if c["key"]["VSSEQ"] == "5"}
    assert not {c["var"] for c in cells} & set(merged["advs"])


def test_lost_record_on_an_untrapped_subject_fails() -> None:
    led1 = _ledger1_c11()
    led1["instances"] = []
    with pytest.raises(sl.LedgerError, match="lacks|no stage-1 instance"):
        sl.build("dev", _full(), _full(VS_ROWS[:-1]), led1, {})


def _write_ref(tmp: Path, clean: dict, variant: dict, led: dict) -> Path:
    import json
    for d, frames in ((tmp / "pool80" / "adam", clean), (tmp / "expected" / "dev" / "adam", variant)):
        d.mkdir(parents=True, exist_ok=True)
        for ds, df in frames.items():
            df.write_parquet(d / f"{ds}.parquet")
    (tmp / "ledger").mkdir()
    (tmp / "ledger" / "dev-stage2.json").write_text(json.dumps(led, default=str), encoding="utf-8")
    return tmp


def test_stage2_selfcheck_resolves_and_attributes_everything(tmp_path: Path) -> None:
    from eval import diff
    rows = [r if r[0] != 5.0 else (5.0, "SYSBP", "WEEK 2", 4.0, "2014-01-17", 815.0, 143.0) for r in VS_ROWS]
    adam, led = sl.build("dev", _full(), _full(rows), _ledger1_c11(), {}, sl.adsl_merged())
    clean = sl.derive(_full())
    out = diff.selfcheck_stage2(_write_ref(tmp_path, clean, adam, led), "dev")
    assert out["self_zero_diff"] and set(out["ledger_cells_by_status"]) == {"ok"}
    assert out["attribution"]["diff_cells_not_in_ledger"] == 0
    assert out["clean_vs_variant"]["advs"]["cells_differ"] > 0


def test_stage2_selfcheck_reports_an_unledgered_change(tmp_path: Path) -> None:
    from eval import diff
    adam, led = sl.build("dev", _full(), _full(), _ledger1_c11(), {}, sl.adsl_merged())
    adam["advs"] = adam["advs"].with_columns(pl.when(pl.col("VSSEQ") == 7.0).then(99.0).otherwise(pl.col("AVAL")).alias("AVAL"))
    out = diff.selfcheck_stage2(_write_ref(tmp_path, sl.derive(_full()), adam, led), "dev")
    assert out["attribution"]["not_in_ledger_by_variable"] == {"advs.AVAL": 1}
    with pytest.raises(diff.EvalError, match="sealed"):
        diff.selfcheck_stage2(tmp_path, "test")
