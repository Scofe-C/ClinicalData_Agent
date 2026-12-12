"""Tests for tools.define_check (define-vs-data consistency) and eval.define_agree (judge-side). Synthetic data only."""

from __future__ import annotations

from pathlib import Path

import polars as pl
import pytest

from eval import define_agree
from tools import define_check

DEFINE = """<?xml version="1.0" encoding="UTF-8"?>
<ODM xmlns="http://www.cdisc.org/ns/odm/v1.3" xmlns:def="http://www.cdisc.org/ns/def/v2.1">
 <Study OID="S"><MetaDataVersion OID="M" Name="M">
  <ItemGroupDef OID="IG.ADSL" Name="ADSL" Repeating="No">
   <ItemRef ItemOID="IT.USUBJID" OrderNumber="1" Mandatory="Yes" KeySequence="1"/>
   <ItemRef ItemOID="IT.SEX" OrderNumber="2" Mandatory="No"/>
   <ItemRef ItemOID="IT.AGE" OrderNumber="3" Mandatory="Yes"/>
   <ItemRef ItemOID="IT.AGEGR1" OrderNumber="4" Mandatory="No" MethodOID="MT.AGEGR1"/>
   <ItemRef ItemOID="IT.GONE" OrderNumber="5" Mandatory="No"/>
  </ItemGroupDef>
  <ItemDef OID="IT.USUBJID" Name="USUBJID" DataType="text" Length="3"><def:Origin Type="Predecessor"/></ItemDef>
  <ItemDef OID="IT.SEX" Name="SEX" DataType="text" Length="1"><CodeListRef CodeListOID="CL.SEX"/><def:Origin Type="Predecessor"/></ItemDef>
  <ItemDef OID="IT.AGE" Name="AGE" DataType="integer" Length="8"><def:Origin Type="Predecessor"/></ItemDef>
  <ItemDef OID="IT.AGEGR1" Name="AGEGR1" DataType="text" Length="4"><def:Origin Type="Derived"/></ItemDef>
  <ItemDef OID="IT.GONE" Name="GONE" DataType="text" Length="1"><def:Origin Type="Derived"/></ItemDef>
  <CodeList OID="CL.SEX" Name="Sex" DataType="text"><CodeListItem CodedValue="F"/><CodeListItem CodedValue="M"/></CodeList>
 </MetaDataVersion></Study>
</ODM>
"""


@pytest.fixture
def define(tmp_path: Path) -> Path:
    p = tmp_path / "define.xml"
    p.write_text(DEFINE, encoding="utf-8")
    return p


def _good() -> pl.DataFrame:
    return pl.DataFrame({"USUBJID": ["S01", "S02"], "SEX": ["F", "M"], "AGE": [70, 64], "AGEGR1": [">=65", "<65"]})


def test_reads_items_keys_codelists(define: Path) -> None:
    d = define_check.read_define(define)
    assert d["datasets"]["adsl"]["keys"] == ["USUBJID"] and d["codelists"] == {"CL.SEX": ["F", "M"]}
    sex = next(c for c in d["datasets"]["adsl"]["items"] if c["name"] == "SEX")
    assert (sex["length"], sex["codelist"], sex["mandatory"], sex["origin"]) == (1, "CL.SEX", False, "Predecessor")


def test_consistent_data_has_only_the_structural_findings(define: Path) -> None:
    res = define_check.evaluate(define_check.read_define(define), {"adsl": _good()})
    assert {i["cdisc_rule_id"]: i["issues"] for i in res["issues"]} == {"DD03": 1}   # GONE is described, not in the data
    assert res["coverage"]["ADSL"] == {"columns": 4, "described": 4, "with_length": 4, "with_codelist": 1,
                                       "derived_with_method": 1, "mandatory": 2, "keys": 1}


@pytest.mark.parametrize("change,rule,n", [
    (pl.lit(None, dtype=pl.Int64).alias("AGE"), "DD04", 2),
    (pl.lit("S01").alias("USUBJID"), "DD05", 1),
    (pl.lit("S001").alias("USUBJID"), "DD06", 2),
    (pl.lit("X").alias("SEX"), "DD07", 2),
    (pl.lit("70").alias("AGE"), "DD08", 1),
    (pl.lit(1).alias("EXTRA"), "DD02", 1),
])
def test_each_inconsistency_is_reported(define: Path, change: pl.Expr, rule: str, n: int) -> None:
    res = define_check.evaluate(define_check.read_define(define), {"adsl": _good().with_columns(change)})
    assert {i["cdisc_rule_id"]: i["issues"] for i in res["issues"]}[rule] == n


def test_no_define_and_unknown_dataset(define: Path) -> None:
    assert [i["cdisc_rule_id"] for i in define_check.evaluate(None, {"adsl": _good()})["issues"]] == ["DD10"]
    res = define_check.evaluate(define_check.read_define(define), {"adae": _good()})
    assert [i["cdisc_rule_id"] for i in res["issues"]] == ["DD01"]


def test_validate_writes_a_report_for_the_task_datasets(define: Path, tmp_path: Path) -> None:
    (tmp_path / "data").mkdir()
    _good().write_parquet(tmp_path / "data" / "adsl.parquet")
    _good().write_parquet(tmp_path / "data" / "other.parquet")
    res = define_check.validate(define, tmp_path / "data", tmp_path / "r.json", ["adsl"])
    assert res["datasets"] == {"ADSL": 2} and (tmp_path / "r.json").is_file()


def test_agreement_with_the_expected_data(define: Path) -> None:
    expected = {"adsl": pl.DataFrame({"USUBJID": ["S01", "S02"], "SEX": ["F", "U"], "AGE": [70.0, None], "AGEGR1": [">=65", "<65"],
                                      "RACE": ["WHITE", "ASIAN"]})}
    cols = {"adsl": ["USUBJID", "SEX", "AGE", "AGEGR1", "RACE"]}
    a = define_agree.agree(define, expected, cols, {"adsl": {"SEX"}})
    t = a["total"]
    assert t["described"] == {"checked": 5, "agree": 4}            # RACE has no ItemRef
    assert t["type"] == {"checked": 4, "agree": 4}
    assert t["mandatory"] == {"checked": 2, "agree": 1}             # AGE declared mandatory but missing in expected data
    assert t["codelist"] == {"checked": 1, "agree": 0}              # expected SEX holds U, outside F/M
    assert t["keys"] == {"checked": 1, "agree": 1} and a["define_present"]
    assert define_agree.agree(None, expected, cols)["define_present"] is False


def test_derived_column_without_a_method(tmp_path: Path) -> None:
    p = tmp_path / "d.xml"
    p.write_text(DEFINE.replace(' MethodOID="MT.AGEGR1"', ""), encoding="utf-8")
    res = define_check.evaluate(define_check.read_define(p), {"adsl": _good()})
    assert {i["cdisc_rule_id"]: i["message"] for i in res["issues"]}["DD09"].endswith(": AGEGR1")


def test_adam_numeric_dates_may_be_declared_integer(tmp_path: Path) -> None:
    import datetime as dt
    p = tmp_path / "d.xml"
    p.write_text(DEFINE.replace('Name="AGE" DataType="integer"', 'Name="AGE" DataType="integer"'), encoding="utf-8")
    df = _good().with_columns(pl.lit(dt.date(2014, 1, 2)).alias("AGE"))          # a Date column declared integer
    res = define_check.evaluate(define_check.read_define(p), {"adsl": df})
    assert "DD08" not in {i["cdisc_rule_id"] for i in res["issues"]}
    a = define_agree.agree(p, {"adsl": df}, {"adsl": ["AGE"]})
    assert a["total"]["type"] == {"checked": 1, "agree": 1}
