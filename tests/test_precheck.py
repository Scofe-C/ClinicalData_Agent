"""Tests for tools.precheck (fixed data review before any agent) and eval.precheck_recall. Synthetic data only."""

from __future__ import annotations

from pathlib import Path

import polars as pl

from eval import precheck_recall
from tools import precheck

FIXTURE = Path(__file__).parent / "fixtures" / "profile" / "snapshot.xml"


def _long(rows: list[tuple]) -> pl.DataFrame:
    """(subject, event, form, form repeat, item, value) -> the long ODM shape the checks read."""
    return pl.DataFrame([{"SubjectKey": s, "StudyEventOID": e, "StudyEventRepeatKey": None, "FormOID": f, "FormRepeatKey": r,
                          "ItemGroupRepeatKey": None, "ItemOID": i, "Value": v} for s, e, f, r, i, v in rows],
                        schema={c: pl.String for c in ["SubjectKey", "StudyEventOID", "StudyEventRepeatKey", "FormOID",
                                                       "FormRepeatKey", "ItemGroupRepeatKey", "ItemOID", "Value"]})


META = {"items": {"IT.AE.AESEV": {"type": "text", "codelist": "CL.SEV"}, "IT.AE.AESTDTC": {"type": "date", "codelist": None},
                  "IT.AE.AEENDTC": {"type": "date", "codelist": None}, "IT.DM.BRTHDTC": {"type": "date", "codelist": None}},
        "codelists": {"CL.SEV": ["MILD", "MODERATE", "SEVERE"]}, "created": "2015-01-01"}


def _checks(d: pl.DataFrame, meta: dict = META, spec: dict | None = None) -> dict[str, int]:
    parts = [p for p in precheck.generic(d, meta) + precheck.study(d, spec or {}) if p.height]
    out = pl.concat(parts) if parts else pl.DataFrame(schema={c: pl.String for c in precheck.COLUMNS})
    return dict(out.group_by("check").len().rows())


def test_codelist_dates_and_suggestions() -> None:
    d = _long([("1", "C", "F.AE", "1", "IT.AE.AESEV", "mild "), ("1", "C", "F.AE", "1", "IT.AE.AESTDTC", "2014-01-10"),
               ("1", "C", "F.AE", "1", "IT.AE.AEENDTC", "2014-01-05"), ("1", "C", "F.AE", "2", "IT.AE.AESEV", "BAD"),
               ("1", "C", "F.AE", "2", "IT.AE.AESTDTC", "UN-JAN-2014"), ("1", "C", "F.DM", "1", "IT.DM.BRTHDTC", "2042-01-01")])
    got = _checks(d)
    assert got["CL02"] == 1 and got["CL01"] == 1 and got["DT02"] == 1 and got["DT01"] == 1
    assert got["DT03"] == 1 and got["DT04"] == 1
    parts = [p for p in precheck.generic(d, META) if p.height and p["check"][0] == "CL02"]
    assert parts[0]["suggestion"][0] == "MILD" and parts[0]["value"][0] == "mild "   # suggested, never changed


def test_vital_signs_ranges_and_pressure() -> None:
    d = _long([("1", "V3", "F.VS", "1", "IT.VS.HEIGHT.ORRES", "68"), ("1", "V3", "F.VS", "1", "IT.VS.HEIGHT.ORRESU", "cm"),
               ("1", "V3", "F.VS", "2", "IT.VS.SYSBP.ORRES", "70"), ("1", "V3", "F.VS", "2", "IT.VS.SYSBP.ORRESU", "mmHg"),
               ("1", "V3", "F.VS", "2", "IT.VS.DIABP.ORRES", "80"), ("1", "V3", "F.VS", "2", "IT.VS.DIABP.ORRESU", "mmHg")])
    got = _checks(d, {"items": {}, "codelists": {}, "created": ""})
    assert got == {"VS01": 1, "VS02": 1}


def test_cross_form_study_checks() -> None:
    d = _long([("1", "C", "F.DM", "1", "IT.DM.SEX", "F"), ("1", "C", "F.ELIG", "1", "IT.ELIG.SEX", "M"),
               ("1", "C", "F.DM", "1", "IT.DM.FSTDOSDTC", "2014-01-03"), ("1", "V3", "F.EX", "1", "IT.EX.EXSTDTC", "2014-01-02"),
               ("1", "C", "F.AE", "1", "IT.AE.AEOUT", "FATAL")])
    spec = {"same_value": [{"id": "XF01", "items": ["IT.DM.SEX", "IT.ELIG.SEX"], "message": "m"}],
            "first_of": [{"id": "XF02", "item": "IT.DM.FSTDOSDTC", "earliest_of": "IT.EX.EXSTDTC", "message": "m"}],
            "implies": [{"id": "XF04", "when": {"item": "IT.AE.AEOUT", "equals": "FATAL"},
                         "requires_any": [{"item": "IT.DM.DTHDTC"}], "message": "m"}]}
    got = _checks(d, {"items": {}, "codelists": {}, "created": ""}, spec)
    assert {k: got[k] for k in ("XF01", "XF02", "XF04")} == {"XF01": 1, "XF02": 1, "XF04": 1}


def test_length_and_metadata_presence() -> None:
    d = _long([("1", "C", "F.DM", "1", "IT.DM.RACE", "WHITE  "), ("2", "C", "F.DM", "1", "IT.DM.RACE", "ASIAN"),
               ("1", "C", "F.XX", "1", "IT.XX.Y", "1")])
    meta = {"items": {"IT.DM.RACE": {"type": "text", "codelist": None, "length": 5},
                      "IT.DM.DTHDTC": {"type": "date", "codelist": None, "length": None}},
            "codelists": {}, "forms": {"F.DM", "F.AE"}, "form_refs": {"F.DM", "F.AE"}, "created": ""}
    parts = [p for p in precheck.generic(d, meta) if p.height]
    out = pl.concat(parts)
    assert out.filter(pl.col("check") == "LN01")["subject"].to_list() == ["1"]   # 7 > 5; "ASIAN" fits
    md = out.filter(pl.col("check") == "MD01")
    assert sorted(zip(md["form"].to_list(), md["item"].to_list()), key=str) == sorted(
        [("F.XX", None), ("F.AE", None), (None, "IT.XX.Y"), (None, "IT.DM.DTHDTC")], key=str)
    assert set(md["subject"].to_list()) == {"*"}


def test_runs_on_an_odm_file(tmp_path: Path) -> None:
    listing = precheck.run(FIXTURE)
    assert listing.columns == precheck.COLUMNS
    assert precheck.markdown(listing).startswith("# Data review listing (pre-check)")


def test_recall_counts_only_new_findings_on_the_trap_subject() -> None:
    cols = {c: pl.String for c in precheck.COLUMNS}
    row = lambda c, s, f: {"check": c, "subject": s, "event": "E", "form": f, "item": "I", "value": "v", "message": "m", "suggestion": None}  # noqa: E731
    listing = pl.DataFrame([row("VS01", "701-1", "F.VS"), row("DU02", "701-2", "F.AE"), row("DT02", "701-3", "F.AE")], schema=cols)
    clean = pl.DataFrame([row("DU02", "701-2", "F.AE")], schema=cols)          # natural: also in the clean data
    ledger = {"instances": [
        {"instance_id": "a", "trap_id": "H01", "handling": "FLAG", "subject": "01-701-1", "expected_cells": [{"dataset": "vs"}]},
        {"instance_id": "b", "trap_id": "C11", "handling": "FIX", "subject": "01-701-2", "expected_cells": [{"dataset": "ae"}]},
        {"instance_id": "c", "trap_id": "S05", "handling": "FIX", "subject": "*", "expected_cells": []}]}
    r = precheck_recall.recall(listing, clean, ledger)
    assert (r["caught"], r["subject_level"], r["study_level"], r["natural_findings"], r["new_findings_not_on_a_trap"]) == (1, 2, 1, 1, 1)
