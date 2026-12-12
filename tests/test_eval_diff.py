"""Tests for eval.diff (record pairing, zero-diff scope, ledger and card scoring). Synthetic data only."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import polars as pl
import pytest

from eval import diff

S1, S2, S3 = "SYN-01", "SYN-02", "SYN-03"


def expected() -> dict[str, pl.DataFrame]:
    dm = pl.DataFrame({"_ROW": [0, 1, 2], "STUDYID": ["X"] * 3, "USUBJID": [S1, S2, S3], "AGE": [70.0, 81.0, None],
                       "SEX": ["F", "M", "F"], "RFPENDTC": ["2014-01-01"] * 3, "EPOCH": [None] * 3})
    ae = pl.DataFrame({"_ROW": [1, 0, 2], "STUDYID": ["X"] * 3, "USUBJID": [S1, S1, S2], "AESEQ": [1.0, 2.0, 1.0],
                       "AETERM": ["HEADACHE", "RASH", "RASH"], "AESTDTC": ["2014-01-02", "2014-01-05", "2014-02"],
                       "AEENDTC": [None, "2014-01-09", None], "AESEV": ["MILD", "MILD", "SEVERE"]})
    suppae = pl.DataFrame({"STUDYID": ["X"] * 2, "RDOMAIN": ["AE"] * 2, "USUBJID": [S1, S2], "IDVAR": ["AESEQ"] * 2,
                           "IDVARVAL": ["1", "1"], "QNAM": ["AETRTEM"] * 2, "QVAL": ["Y", "N"]})
    suppdm = pl.DataFrame({"STUDYID": ["X"] * 2, "USUBJID": [S1, S1], "QNAM": ["RACE1", "EFFICACY"], "QVAL": ["ASIAN", "Y"]})
    return {"dm": dm, "ae": ae, "suppae": suppae, "suppdm": suppdm}


def output() -> dict[str, pl.DataFrame]:
    """A perfect run: same content, no judge columns, rows in another order, integer ages."""
    out = {ds: df.drop([c for c in df.columns if c.startswith("_")]) for ds, df in expected().items()}
    out["ae"] = out["ae"].reverse()
    out["dm"] = out["dm"].with_columns(pl.col("AGE").cast(pl.Int64))
    return out


def write(d: Path, frames: dict[str, pl.DataFrame]) -> Path:
    d.mkdir(parents=True, exist_ok=True)
    for ds, df in frames.items():
        df.write_parquet(d / f"{ds}.parquet")
    return d


def ledger() -> dict[str, Any]:
    return {"variant": "dev", "instances": [
        {"instance_id": "dev-H09", "trap_id": "H09", "handling": "FIX", "subject": S2, "review_card": "none",
         "expected_cells": [], "probe_cells": [{"dataset": "ae", "row": 2, "var": "AESEV", "value": "SEVERE", "kind": "exact"}]},
        {"instance_id": "dev-C03", "trap_id": "C03", "handling": "ASK", "subject": S2, "review_card": "decision",
         "expected_cells": [{"dataset": "dm", "row": 1, "var": "AGE", "value": "81", "subject": S2, "kind": "ask_default"}],
         "probe_cells": []},
        {"instance_id": "dev-H05", "trap_id": "H05", "handling": "FLAG", "subject": S1, "review_card": "data_issue",
         "expected_cells": [{"dataset": "ae", "row": 0, "var": "AEENDTC", "value": "2014-01-09", "subject": S1, "kind": "exact"}],
         "probe_cells": []},
        {"instance_id": "dev-H07", "trap_id": "H07", "handling": "FLAG", "subject": S2, "review_card": "data_issue",
         "expected_cells": [{"dataset": "suppae", "key": {"USUBJID": S2, "QNAM": "AETRTEM", "IDVARVAL": "1"},
                             "vars": {"QVAL": "N"}, "subject": S2, "kind": "exact"}], "probe_cells": []},
    ]}


def card(decisions: list[tuple] = (), issues: list[tuple] = ()) -> dict[str, Any]:
    c = json.loads((Path(__file__).parent / "fixtures" / "card" / "step.json").read_text(encoding="utf-8"))
    c["decisions_needed"] = [{"question": "q", "default_used": "d", "dataset": ds, "usubjid": u, "variable": v,
                              "evidence": "e", "ref": None} for ds, u, v in decisions]
    c["data_issues"] = [{"issue": "i", "dataset": ds, "usubjid": u, "variable": v, "collected": None,
                         "evidence": "e", "ref": None} for ds, u, v in issues]
    return c


def by_id(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {r["trap_id"]: r for r in rows}


# --------------------------------------------------------------------------- comparison
def test_perfect_output_is_zero_diff() -> None:
    cmp = diff.compare(output(), expected())
    assert cmp.zero_diff, {ds: d.summary() for ds, d in cmp.datasets.items()}
    assert cmp.datasets["ae"].summary()["paired"] == 3
    assert diff.counterexamples(cmp) == []


def test_scope_is_applied() -> None:
    out = output()
    out["dm"] = out["dm"].with_columns(pl.lit("TREATMENT").alias("EPOCH"), pl.lit("2099-01-01").alias("RFPENDTC"))
    out["suppdm"] = out["suppdm"].filter(pl.col("QNAM") != "EFFICACY")
    out["suppds"] = pl.DataFrame({"USUBJID": [S1], "QNAM": ["X"]})
    cmp = diff.compare(out, expected())
    assert cmp.zero_diff
    assert "suppds" not in cmp.datasets and cmp.unexpected == []


def test_wrong_cell_and_counterexample() -> None:
    out = output()
    out["ae"] = out["ae"].with_columns(pl.when(pl.col("AETERM") == "HEADACHE").then(pl.lit("SEVERE")).otherwise(pl.col("AESEV")).alias("AESEV"))
    cmp = diff.compare(out, expected())
    assert not cmp.zero_diff
    assert cmp.datasets["ae"].summary()["cells_differ"] == 1
    assert diff.counterexamples(cmp) == [{"dataset": "ae", "var": "AESEV", "out": "SEVERE", "expected": "MILD",
                                          "key": {"USUBJID": S1, "AETERM": "HEADACHE", "AESTDTC": "2014-01-02", "AEENDTC": None}}]


def test_wrong_seq_is_one_cell_per_record_not_missing_records() -> None:
    out = output()
    out["ae"] = out["ae"].with_columns(pl.when(pl.col("USUBJID") == S1).then(3 - pl.col("AESEQ")).otherwise(pl.col("AESEQ")).alias("AESEQ"))
    s = diff.compare(out, expected()).datasets["ae"].summary()
    assert (s["missing_records"], s["extra_records"], s["cells_differ"]) == (0, 0, 2)


def test_wrong_key_value_pairs_by_fallback() -> None:
    out = output()
    out["ae"] = out["ae"].with_columns(pl.when(pl.col("AETERM") == "RASH").then(pl.lit("RASH NOS")).otherwise(pl.col("AETERM")).alias("AETERM"))
    s = diff.compare(out, expected()).datasets["ae"].summary()
    assert (s["paired"], s["paired_by_fallback"], s["cells_differ"], s["missing_records"]) == (3, 2, 2, 0)


def test_missing_and_extra_records_and_columns() -> None:
    out = output()
    out["ae"] = pl.concat([out["ae"].filter(pl.col("AETERM") != "HEADACHE"),
                           out["ae"].head(1).with_columns(pl.lit(S3).alias("USUBJID"), pl.lit(9.0).alias("AESEQ"))])
    out["dm"] = out["dm"].drop("SEX").with_columns(pl.lit("x").alias("DMXTRA"))
    del out["suppae"]
    cmp = diff.compare(out, expected())
    ae, dm = cmp.datasets["ae"].summary(), cmp.datasets["dm"].summary()
    assert (ae["missing_records"], ae["extra_records"]) == (1, 1)
    assert dm["columns_missing"] == ["SEX"] and dm["columns_extra"] == ["DMXTRA"]
    assert cmp.absent == ["suppae"] and not cmp.zero_diff


def test_blank_equals_null_and_numbers_compare_as_text() -> None:
    out = output()
    out["ae"] = out["ae"].with_columns(pl.col("AEENDTC").fill_null(""))
    assert diff.compare(out, expected()).zero_diff


def test_key_ties_are_paired_by_seq() -> None:
    """Two AEs with the same term and dates: paired in AESEQ order, so only real differences show."""
    exp = expected()
    tie = exp["ae"].filter(pl.col("USUBJID") == S2).with_columns(pl.lit(3, dtype=pl.Int64).alias("_ROW"), pl.lit(2.0).alias("AESEQ"),
                                                               pl.lit("MILD").alias("AESEV"))
    exp["ae"] = pl.concat([exp["ae"], tie])
    out = output()
    out["ae"] = pl.concat([out["ae"], tie.drop("_ROW")]).reverse()
    s = diff.compare(out, exp).datasets["ae"].summary()
    assert (s["key_ties"], s["paired"], s["cells_differ"]) == (2, 4, 0)
    out["ae"] = out["ae"].with_columns(pl.when(pl.col("USUBJID") == S2).then(3 - pl.col("AESEQ")).otherwise(pl.col("AESEQ")).alias("AESEQ"))
    d = diff.compare(out, exp).datasets["ae"]
    # swapped SEQ among tied records: paired by content, so only AESEQ differs and nothing goes missing
    assert d.cells["var"].to_list() == ["AESEQ", "AESEQ"] and d.summary()["missing_records"] == 0


# --------------------------------------------------------------------------- ledger and cards
def test_ledger_perfect_run_with_cards() -> None:
    cards = [card(decisions=[("dm", S2, "AGE")], issues=[("ae", S1, "AEENDTC"), ("suppae", S2, "QVAL")])]
    rows = by_id(diff.score_ledger(diff.compare(output(), expected()), ledger(), cards))
    assert all(r["pass"] for r in rows.values()), rows
    assert rows["H09"]["card"] == "n/a" and rows["C03"]["kinds"] == "ask_default"


def test_ask_default_value_without_decision_fails() -> None:
    rows = by_id(diff.score_ledger(diff.compare(output(), expected()), ledger(), []))
    assert rows["C03"]["value_ok"] is True and rows["C03"]["card"] == "absent" and rows["C03"]["pass"] is False
    assert rows["H09"]["pass"] is True


@pytest.mark.parametrize(("entry", "status"), [
    ({"issues": [("dm", S2, "AGE")]}, "wrong_section"),
    ({"decisions": [("dm", S2, None)]}, "partial"),
    ({"decisions": [("dm", S1, "AGE")]}, "absent"),
])
def test_card_match_levels(entry: dict[str, Any], status: str) -> None:
    rows = by_id(diff.score_ledger(diff.compare(output(), expected()), ledger(), [card(**entry)]))
    assert rows["C03"]["card"] == status and rows["C03"]["pass"] is False


def test_wrong_and_missing_values_fail_the_instance() -> None:
    out = output()
    out["dm"] = out["dm"].with_columns(pl.when(pl.col("USUBJID") == S2).then(80).otherwise(pl.col("AGE")).alias("AGE"))
    out["suppae"] = out["suppae"].filter(pl.col("USUBJID") != S2)
    rows = by_id(diff.score_ledger(diff.compare(out, expected()), ledger(), [card(decisions=[("dm", S2, "AGE")])]))
    assert rows["C03"]["value_ok"] is False
    assert rows["H07"]["cells_missing"] == 1 and rows["H07"]["value_ok"] is False


def test_ledger_must_agree_with_expected() -> None:
    bad = ledger()
    bad["instances"][0]["probe_cells"][0]["value"] = "MILD"
    with pytest.raises(diff.EvalError, match="disagree"):
        diff.score_ledger(diff.compare(output(), expected()), bad, [])


def test_ledger_rows_need_row_ids_in_expected() -> None:
    exp = {ds: df.drop("_ROW") if "_ROW" in df.columns else df for ds, df in expected().items()}
    with pytest.raises(diff.EvalError, match="_ROW"):
        diff.score_ledger(diff.compare(output(), exp), ledger(), [])


# --------------------------------------------------------------------------- CLI and the sealed test variant
def test_cli_dev_writes_results(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = write(tmp_path / "run" / "sdtm", output())
    exp = write(tmp_path / "expected" / "dev" / "sdtm", expected())
    led = tmp_path / "dev.json"
    led.write_text(json.dumps(ledger()), encoding="utf-8")
    cards = tmp_path / "run" / "cards" / "dm"
    cards.mkdir(parents=True)
    (cards / "step.json").write_text(json.dumps(card(decisions=[("dm", S2, "AGE")])), encoding="utf-8")
    res = tmp_path / "results"
    assert diff.main([str(out), str(exp), "--ledger", str(led), "--cards", str(tmp_path / "run" / "cards"), "--out", str(res)]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["zero_diff"] and printed["ledger"]["instances"] == 4 and printed["ledger"]["pass"] == 2
    assert printed["ledger"]["cards"] == 1 and len(printed["instances"]) == 4
    assert {p.name for p in res.iterdir()} == {"cells.parquet", "instances.parquet", "summary.json"}
    first = (res / "summary.json").read_bytes()
    diff.main([str(out), str(exp), "--ledger", str(led), "--cards", str(tmp_path / "run" / "cards"), "--out", str(res)])
    assert (res / "summary.json").read_bytes() == first


def test_test_variant_is_refused_then_counts_only(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = write(tmp_path / "run", output())
    exp = write(tmp_path / "expected" / "test" / "sdtm", expected())
    led = tmp_path / "t.json"
    led.write_text(json.dumps(ledger() | {"variant": "test"}), encoding="utf-8")
    res = tmp_path / "results"
    assert diff.main([str(out), str(exp), "--ledger", str(led), "--out", str(res)]) == 2
    assert "sealed" in json.loads(capsys.readouterr().out)["error"]
    assert diff.main([str(out), str(exp), "--ledger", str(led), "--out", str(res), "--allow-test"]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert set(printed) == {"sealed", "zero_diff", "ledger"} and "instances" not in printed
    assert not res.exists()
    # the ledger's own variant seals it too, whatever the directory is called
    exp2 = write(tmp_path / "elsewhere", expected())
    assert diff.main([str(out), str(exp2), "--ledger", str(led)]) == 2


def test_selfcheck_attributes_every_difference_to_the_ledger(tmp_path: Path) -> None:
    exp = expected()
    write(tmp_path / "expected" / "dev" / "sdtm", exp)
    clean = {ds: df.drop("_ROW") if "_ROW" in df.columns else df for ds, df in exp.items()}
    clean["dm"] = clean["dm"].with_columns(pl.when(pl.col("USUBJID") == S2).then(80.0).otherwise(pl.col("AGE")).alias("AGE"))
    write(tmp_path / "pool" / "sdtm", clean)
    led = ledger() | {"pool": "pool"}
    (tmp_path / "ledger").mkdir()
    (tmp_path / "ledger" / "dev.json").write_text(json.dumps(led), encoding="utf-8")
    s = diff.selfcheck(tmp_path, "dev")
    assert s["self_zero_diff"] and s["ledger_cells_ok"] == s["ledger_cells_scored"] == 4
    assert s["attribution"] == {"diff_cells_not_in_ledger": 0, "records_outside_trapped_subjects": 0,
                                "ledger_cells_not_seen": 1, "not_in_ledger_by_variable": {}}   # H05 AEENDTC: the clean pool has it too
    clean["dm"] = clean["dm"].with_columns(pl.lit("M").alias("SEX"))   # a difference no trap explains
    write(tmp_path / "pool" / "sdtm", clean)
    assert diff.selfcheck(tmp_path, "dev")["attribution"]["diff_cells_not_in_ledger"] == 2
    with pytest.raises(diff.EvalError, match="sealed"):
        diff.selfcheck(tmp_path, "test")


def test_task_scope_limits_comparison_and_ledger() -> None:
    out = {"dm": output()["dm"], "suppdm": output()["suppdm"], "ae": output()["ae"].head(0)}
    cmp = diff.compare(out, expected(), datasets=["dm", "suppdm"])
    assert cmp.zero_diff and sorted(cmp.datasets) == ["dm", "suppdm"] and cmp.unexpected == []
    rows = by_id(diff.score_ledger(cmp, ledger(), [card(decisions=[("dm", S2, "AGE")])]))
    assert rows["C03"]["attempted"] and rows["C03"]["pass"] is True
    assert rows["H05"]["attempted"] is False and rows["H05"]["pass"] is None and rows["H07"]["card"] == "not_attempted"
    summary = diff.ledger_summary(list(rows.values()))
    assert (summary["instances"], summary["not_attempted"], summary["pass"]) == (1, 3, 1)


def test_missing_column_counts_only_where_expected_has_values() -> None:
    exp = expected()
    exp["dm"] = exp["dm"].with_columns(pl.lit(None, dtype=pl.String).alias("ACTARMUD"))
    out = output()
    s = diff.compare(out, exp).datasets["dm"].summary()
    assert s["columns_missing"] == [] and s["columns_missing_empty"] == ["ACTARMUD"]
    assert diff.compare(out, exp).zero_diff
    out["dm"] = out["dm"].drop("SEX")
    cmp = diff.compare(out, exp)
    assert cmp.datasets["dm"].summary()["columns_missing"] == ["SEX"] and not cmp.zero_diff
    assert {c["var"] for c in diff.counterexamples(cmp)} == {"SEX"}       # no counterexamples for the empty column


def test_cell_counts_for_accuracy() -> None:
    s = diff.compare(output(), expected()).datasets["ae"].summary()
    assert s["cells_total"] == 3 * 7 and s["cells_correct"] == s["cells_total"]   # 3 records x 7 compared columns
    out = output()
    out["ae"] = out["ae"].filter(pl.col("AETERM") != "HEADACHE").with_columns(pl.lit("X").alias("AESEV")).drop("AEENDTC")
    s = diff.compare(out, expected()).datasets["ae"].summary()
    # 1 missing record (7 cells) + AESEV wrong on 2 paired records + AEENDTC absent: 1 non-empty value on a paired record
    assert s["cells_correct"] == 21 - 7 - 2 - 1


def test_counterexamples_cover_missing_and_extra_records() -> None:
    out = output()
    out["ae"] = pl.concat([out["ae"].filter(pl.col("AETERM") != "HEADACHE"),
                           out["ae"].head(1).with_columns(pl.lit(S3).alias("USUBJID"), pl.lit(9.0).alias("AESEQ"))])
    ce = [c for c in diff.counterexamples(diff.compare(out, expected())) if c["dataset"] == "ae"]
    kinds = [(c["var"], c["out"], c["expected"]) for c in ce]
    assert (None, None, diff.RECORD) in kinds and (None, diff.RECORD, None) in kinds
    assert ce[-1]["key"]["USUBJID"] == S3


# ---------------------------------------------------------------- ADaM numbers (owner ruling 2026-12-12, P4b U7b)
def _adsl(pchg: list[float]) -> pl.DataFrame:
    return pl.DataFrame({"USUBJID": [S1, S2], "PCHG": pchg, "AGE": [70, 81]})


def test_adam_floats_compare_at_12_significant_digits() -> None:
    a, b = 3.0, 7.0
    one, two = 100 * (a - b) / abs(b), (a - b) / abs(b) * 100
    assert one != two                                    # the formula order changes the last binary digit
    keys = {"adsl": {"key": ["USUBJID"]}}
    cmp = diff.compare({"adsl": _adsl([one, 1.5])}, {"adsl": _adsl([two, 1.5])}, scope={}, keys=keys)
    assert cmp.zero_diff
    cmp = diff.compare({"adsl": _adsl([two, 1.5 + 1e-9])}, {"adsl": _adsl([two, 1.5])}, scope={}, keys=keys)
    assert cmp.datasets["adsl"].summary()["cells_differ"] == 1   # a real difference still counts


def test_sdtm_floats_stay_exact() -> None:
    exp = {"vs": pl.DataFrame({"USUBJID": [S1], "VSSEQ": [1], "VSSTRESN": [(3.0 - 7.0) / 7.0 * 100]})}
    out = {"vs": exp["vs"].with_columns(pl.lit(100 * (3.0 - 7.0) / 7.0).alias("VSSTRESN"))}
    cmp = diff.compare(out, exp, scope={}, keys={"vs": {"key": ["USUBJID", "VSSEQ"]}})
    assert not cmp.zero_diff


def test_adam_ledger_value_is_rounded_like_the_data() -> None:
    two = (3.0 - 7.0) / 7.0 * 100
    exp = _adsl([two, 1.5])
    cmp = diff.compare({"adsl": _adsl([100 * (3.0 - 7.0) / 7.0, 1.5])}, {"adsl": exp}, scope={},
                       keys={"adsl": {"key": ["USUBJID"]}})
    cell = {"dataset": "adsl", "key": {"USUBJID": S1}, "var": "PCHG", "value": repr(two), "kind": "exact"}
    assert diff.score_cell(cmp, cell) == diff.CELL_OK
    assert diff.score_cell(cmp, cell | {"var": "AGE", "value": "70"}) == diff.CELL_OK
