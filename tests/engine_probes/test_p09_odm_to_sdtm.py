"""Probe 09 — shaping ODM-XML into SDTM rows (stage-1 idioms and their pitfalls).

Evidence for P2/P5: a yamaa spec can build one row per subject, per AE log line, per
visit event, and transpose horizontal VS items into one row per test.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yamaa

from probe_helpers import codes, rows, run, write


@pytest.fixture
def p09(probe) -> Path:
    return probe("p09_odm_to_sdtm")


def test_read_odm_keeps_partial_dates_and_resolves_names(p09) -> None:
    t = rows(yamaa.read_odm("odm.xml"))
    by_item = {(r["ItemOID"], r["ItemGroupRepeatKey"]): r for r in t}
    assert by_item[("IT.AE.AESTDTC", "1")]["Value"] == "2014-01"  # partialDate stays text
    assert by_item[("IT.AE.AESTDTC", "2")]["Value"] == "2014"
    assert by_item[("IT.DM.SEX", None)]["ItemName"] == "Sex"
    # read_odm carries no DataType / CodeList / unit: the CRF must document them
    assert not {"DataType", "CodeListOID", "MeasurementUnitOID"} & set(t[0])


def test_one_row_per_subject(p09) -> None:
    r = run("dm.yaml")
    assert r.status == "succeeded"
    assert rows(r.output) == [{"USUBJID": "001", "SEX": "F", "AGE": 63, "BRTHDTC": "1950-12-26"}]


def test_one_row_per_ae_log_line(p09) -> None:
    r = run("ae.yaml")
    assert r.status == "succeeded"
    assert rows(r.output) == [
        {"USUBJID": "001", "AESEQ": 1, "AETERM": "HEADACHE", "AESTDTC": "2014-01", "AESEV": "MILD"},
        {"USUBJID": "001", "AESEQ": 2, "AETERM": "NAUSEA", "AESTDTC": "2014", "AESEV": None},
    ]


def test_horizontal_vs_transposes_and_skips_uncollected(p09) -> None:
    r = run("vs.yaml")
    assert r.status == "succeeded"
    got = sorted((x["VSTESTCD"], x["TPKEY"], x["VSORRES"], x["VSTPT"]) for x in rows(r.output))
    assert got == [("DIABP", "815", "80", "AFTER LYING DOWN FOR 5 MINUTES"),
                   ("SYSBP", "815", "120", "AFTER LYING DOWN FOR 5 MINUTES"),
                   ("SYSBP", "816", "118", "AFTER STANDING FOR 1 MINUTE")]  # no DIABP at 816


def test_one_row_per_visit_event_including_repeats(p09) -> None:
    r = run("sv.yaml")
    assert r.status == "succeeded"
    assert [(x["EVENT"], x["EVREP"], x["SVSTDTC"]) for x in rows(r.output)] == [
        ("SE.BASELINE", "0", "2014-01-02"), ("SE.UNSCHED", "1", "2014-02-10"), ("SE.UNSCHED", "2", "2014-03-11")]


# --------------------------------------------------------------------------- pitfalls
def _variant(src: str, old: str, new: str) -> str:
    text = Path(src).read_text(encoding="utf-8")
    assert old in text, old
    write("variant.yaml", text.replace(old, new))
    return "variant.yaml"


def test_pitfall_group_filter_cannot_read_raw_fields(p09) -> None:
    r = run(_variant("ae.yaml", "filter: \"IGOID = 'IG.AE'\"", "filter: \"ODM.ItemGroupOID = 'IG.AE'\""))
    assert codes(r.issues) == {("phase_boundary", "ROW-6")}


def test_pitfall_to_int_is_prohibited(p09) -> None:
    r = run(_variant("ae.yaml", "AESEQ: ODM.ItemGroupRepeatKey", 'AESEQ: "TO_INT(ODM.ItemGroupRepeatKey)"'))
    assert ("prohibited_function", "FORMULA-13") in codes(r.issues)


def test_pitfall_keys_must_not_be_missing(p09) -> None:
    r = run(_variant("vs.yaml", "keys: [USUBJID, VSTESTCD, EVENT, TPKEY]", "keys: [USUBJID, VSTESTCD, EVENT, EVREP, TPKEY]"))
    assert codes(r.issues) == {("missing_key", "OUTPUT-3")}


def test_pitfall_first_available_takes_variables_only(p09) -> None:
    text = Path("sv.yaml").read_text(encoding="utf-8")
    start = text.index("      EVREP:\n")
    end = text.index("      FORM:")
    write("variant.yaml", text[:start] +
          "      EVREP: {first_available: {sources: [ODM.StudyEventRepeatKey, \"'0'\"]}}\n" + text[end:])
    r = run("variant.yaml")
    assert {c for c, _ in codes(r.issues)} == {"pattern_mismatch"}
