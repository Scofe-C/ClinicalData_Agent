"""Tests for tools.core (CORE runner). Integration cases need $CORE_DIR and are skipped elsewhere."""

from __future__ import annotations

import datetime as dt
import json
import os
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pyreadstat
import pytest

from tools import core

REPO = Path(core.__file__).resolve().parents[1]


def _core_root() -> Path | None:
    raw = os.environ.get("CORE_DIR")
    if not raw:
        return None
    p = Path(raw)
    p = (p if p.is_absolute() else REPO / p).resolve()
    return p if (p / "core.py").is_file() else None


needs_core = pytest.mark.skipif(_core_root() is None, reason="CORE not installed ($CORE_DIR)")

CANNED = {
    "Conformance_Details": {"CORE_Engine_Version": "1.0.0", "Standard": "SDTMIG", "Version": "V3.4",
                            "CT_Version": "", "Define_XML_Version": None},
    "Dataset_Details": [{"filename": "DM", "path": "/secret/path/data", "length": 3}],
    "Issue_Summary": [{"dataset": "DM", "core_id": "CORE-000186", "message": "SUBJID is not unique within study.",
                       "issues": 2}],
    "Issue_Details": [{"core_id": "CORE-000186", "dataset": "DM", "USUBJID": "SUBJ-SECRET-1", "row": 1,
                       "variables": ["SUBJID"], "values": ["VALUE-SECRET"]}],
    "Rules_Report": [{"core_id": "CORE-000186", "cdisc_rule_id": "CG0151", "status": "ISSUE REPORTED"},
                     {"core_id": "CORE-000001", "cdisc_rule_id": "CG0176", "status": "SKIPPED"},
                     {"core_id": "CORE-000500", "cdisc_rule_id": "CG0999", "status": "EXECUTION ERROR"}],
}


# --------------------------------------------------------------------------- pure parts
def test_summary_is_values_free() -> None:
    s = core.summarize(CANNED)
    text = json.dumps(s)
    for secret in ("SUBJ-SECRET-1", "VALUE-SECRET", "/secret/path"):
        assert secret not in text
    assert s["rule_status_counts"] == {"SUCCESS": 0, "ISSUE REPORTED": 1, "EXECUTION ERROR": 1, "SKIPPED": 1}
    assert s["issues"] == [{"dataset": "DM", "core_id": "CORE-000186", "cdisc_rule_id": "CG0151",
                            "message": "SUBJID is not unique within study.", "issues": 2}]
    assert s["execution_errors"] == ["CORE-000500"] and s["ct_version"] is None


def test_parquet_to_xpt_keeps_labels_and_dates(tmp_path: Path) -> None:
    schema = pa.schema([pa.field("USUBJID", pa.string(), metadata={"label": "Unique Subject Identifier"}),
                        pa.field("TRTSDT", pa.date32(), metadata={"label": "Date of First Exposure"}),
                        pa.field("TRTSDTM", pa.timestamp("us"), metadata={"label": "Datetime of First Exposure"})],
                       metadata={"dataset_label": "Subject Level Analysis"})
    src = tmp_path / "adsl.parquet"
    pq.write_table(pa.table({"USUBJID": ["S-1", None], "TRTSDT": [dt.date(2014, 1, 2), None],
                             "TRTSDTM": [dt.datetime(2014, 1, 2, 8, 30), None]}, schema=schema), src)
    out = core.to_xpt(src, tmp_path)
    df, meta = pyreadstat.read_xport(str(out))
    assert meta.table_name == "ADSL" and meta.file_label == "Subject Level Analysis"
    assert meta.column_names_to_labels["USUBJID"] == "Unique Subject Identifier"
    assert df["TRTSDT"].iloc[0] == dt.date(2014, 1, 2)
    assert df["TRTSDTM"].iloc[0] == dt.datetime(2014, 1, 2, 8, 30)
    assert df["TRTSDT"].isna().iloc[1] and df["TRTSDTM"].isna().iloc[1]


def test_core_dir_guards(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CORE_DIR", raising=False)
    with pytest.raises(core.CoreError, match="CORE_DIR is not set"):
        core.core_dir()
    monkeypatch.setenv("CORE_DIR", "tools")
    with pytest.raises(core.CoreError, match="outside the repository"):
        core.core_dir()


# --------------------------------------------------------------------------- integration
@needs_core
@pytest.mark.slow
def test_core_reports_known_violation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Duplicate SUBJID within the study must be reported (CORE-000186)."""
    monkeypatch.setenv("CORE_DIR", str(_core_root()))
    data = tmp_path / "data"
    data.mkdir()
    labels = {"STUDYID": "Study Identifier", "DOMAIN": "Domain Abbreviation", "USUBJID": "Unique Subject Identifier",
              "SUBJID": "Subject Identifier for the Study", "SITEID": "Study Site Identifier", "SEX": "Sex",
              "COUNTRY": "Country"}
    cols = {"STUDYID": ["S1"] * 3, "DOMAIN": ["DM"] * 3, "USUBJID": ["S1-001", "S1-002", "S1-003"],
            "SUBJID": ["001", "001", "003"], "SITEID": ["01"] * 3, "SEX": ["M", "F", "F"], "COUNTRY": ["USA"] * 3}
    schema = pa.schema([pa.field(k, pa.string(), metadata={"label": v}) for k, v in labels.items()],
                       metadata={"dataset_label": "Demographics"})
    pq.write_table(pa.table(cols, schema=schema), data / "dm.parquet")
    summary = core.validate(data, "sdtmig", "3-4", tmp_path / "report.json")
    assert summary["engine"] == "1.0.0" and summary["standard"] == "SDTMIG"
    assert any(i["core_id"] == "CORE-000186" and i["dataset"] == "DM" for i in summary["issues"])
    assert (tmp_path / "report.json").is_file()
