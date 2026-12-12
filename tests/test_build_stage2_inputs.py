"""Tests for datagen.build_stage2_inputs (synthetic data)."""

from __future__ import annotations

import json
from pathlib import Path

import polars as pl
import pytest

from datagen import build_stage2_inputs as b2
from test_build_inputs import FORBIDDEN


def test_sdtm_view_keeps_only_reference_columns_in_order() -> None:
    sdtm = {"dm": pl.DataFrame({"_ROW": [0], "CRF_RACE_WHITE": ["Y"], "SEX": ["F"], "USUBJID": ["A"]}),
            "ex": pl.DataFrame({"USUBJID": ["A"], "RFSTDTC": ["2014"], "EXSEQ": [1.0]})}
    ref = {"dm": pl.DataFrame({"USUBJID": ["x"], "SEX": ["x"], "RFPENDTC": ["x"]}),
           "ex": pl.DataFrame({"USUBJID": ["x"], "EXSEQ": [1.0]})}
    v = b2.sdtm_view(sdtm, ref)
    assert v["dm"].columns == ["USUBJID", "SEX"] and v["ex"].columns == ["USUBJID", "EXSEQ"]
    with pytest.raises(b2.Stage2InputsError, match="not a reference"):
        b2.sdtm_view({"lb": pl.DataFrame({"USUBJID": ["A"]})}, ref)


def test_variables_skip_out_of_scope_columns_and_carry_labels(tmp_path: Path) -> None:
    (tmp_path / "MANIFEST.json").write_text(json.dumps({"datasets": [{"id": "adam/adsl", "columns": [
        {"name": "USUBJID", "label": "Unique Subject Identifier"}, {"name": "AGEGR1", "label": "Pooled Age Group 1"},
        {"name": "LSTALVDT", "label": "Date Last Known Alive"}]}]}), encoding="utf-8")
    adsl = pl.DataFrame({"USUBJID": ["A"], "AGEGR1": [">64"], "LSTALVDT": [None], "TRTSDTM": [None]},
                        schema={"USUBJID": pl.String, "AGEGR1": pl.String, "LSTALVDT": pl.Date, "TRTSDTM": pl.Datetime("us")})
    v = b2.variables(tmp_path, {"ignore_columns": [{"dataset": "adsl", "column": "LSTALVDT"}]}, {"adsl": adsl})
    assert v.to_dicts() == [
        {"dataset": "adsl", "variable": "USUBJID", "label": "Unique Subject Identifier", "type": "str"},
        {"dataset": "adsl", "variable": "AGEGR1", "label": "Pooled Age Group 1", "type": "str"},
        {"dataset": "adsl", "variable": "TRTSDTM", "label": None, "type": "datetime"}]


def test_bundle_manifest_and_neutral_text(tmp_path: Path) -> None:
    v = pl.DataFrame({"dataset": ["adsl"], "variable": ["AGEGR1"], "label": ["Pooled Age Group 1"], "type": ["str"]})
    m = b2.write_bundle(tmp_path, {"dm": pl.DataFrame({"USUBJID": ["A"]})}, v)
    assert sorted(f["path"] for f in m["files"]) == ["design/adam_variables.md", "design/adam_variables.parquet",
                                                    "design/conventions.md", "sap/extract.md", "sdtm/dm.parquet"]
    assert all(f["arms"] == ["A", "B"] for f in m["files"])
    for f in m["files"]:
        if f["path"].endswith(".md"):
            text = (tmp_path / f["path"]).read_text(encoding="utf-8").replace("Pooled", "")   # CDISC label wording
            assert not FORBIDDEN.search(text), f["path"]


def test_expected_adsl_is_an_input_withheld_from_adsl_runs(tmp_path: Path) -> None:
    v = pl.DataFrame({"dataset": ["adae"], "variable": ["AESEQ"], "label": ["Sequence Number"], "type": ["float"]})
    adsl = pl.DataFrame({"USUBJID": ["A"], "TRTSDT": [None]})
    m = b2.write_bundle(tmp_path, {"dm": pl.DataFrame({"USUBJID": ["A"]})}, v, adsl)
    f = next(f for f in m["files"] if f["path"] == "adam/adsl.parquet")
    assert f["withheld_for"] == ["adsl"] and pl.read_parquet(tmp_path / f["path"]).equals(adsl)
    assert all("withheld_for" not in g for g in m["files"] if g is not f)


def test_conventions_table_lists_only_settled_entries_without_trap_or_engine_detail() -> None:
    import yaml
    doc = yaml.safe_load(b2.CONVENTIONS.read_text(encoding="utf-8"))
    md = b2.conventions_md(doc)
    ruled = {e["id"] for e in doc["conventions"] if e["status"] == "ruled"}
    open_ = {e["id"] for e in doc["conventions"] if e["status"] != "ruled"}
    rows = {ln.split(" | ")[0].lstrip("| ") for ln in md.splitlines() if ln.startswith("| CV-")}
    assert rows == ruled and not rows & open_ and {"CV-03", "CV-10", "CV-16", "CV-17", "CV-18", "CV-21"} <= open_
    assert not FORBIDDEN.search(md)
    for word in ("admiral", "yamaa", "params", "baseline_flag", "expert", "U7", "inclusive"):
        assert word not in md, word
    assert "AVISITN > 0" not in md          # change at the Baseline visit stays open
    assert "| CV-22 |" in md and r"\|BASE\|" in md


def test_bundle_carries_the_conventions_table(tmp_path: Path) -> None:
    v = pl.DataFrame({"dataset": ["adsl"], "variable": ["AGEGR1"], "label": ["Age Group"], "type": ["str"]})
    m = b2.write_bundle(tmp_path, {"dm": pl.DataFrame({"USUBJID": ["A"]})}, v)
    assert "design/conventions.md" in {f["path"] for f in m["files"]}
    assert (tmp_path / "design" / "conventions.md").read_text(encoding="utf-8").startswith("# Study conventions (settled)")
