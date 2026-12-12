"""Tests for datagen.profile_reference on a tiny synthetic reference (never the real one)."""

from __future__ import annotations

import json
from pathlib import Path

import polars as pl
import pytest

from datagen import profile_reference as pr

SUBJECTS = ["SYN-001", "SYN-002", "SYN-003"]
SECRET_VALUES = ["SYN-001", "SYN-002", "SYN-003", "SECRET HEADACHE TERM", "2031-05-06", "2031-05"]


def _write(ref: Path, kind: str, name: str, df: pl.DataFrame) -> None:
    p = ref / "full" / kind / f"{name}.parquet"
    p.parent.mkdir(parents=True, exist_ok=True)
    df.write_parquet(p)


@pytest.fixture
def ref(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    r = tmp_path / "reference"
    monkeypatch.setenv("REFERENCE_DIR", str(r))
    _write(r, "sdtm", "dm", pl.DataFrame({"USUBJID": SUBJECTS, "ARM": ["Placebo", "Drug", None],
                                          "ACTARM": ["Placebo", "Placebo", None],
                                          "ARMNRS": [None, None, "SCREEN FAILURE"]}))
    _write(r, "sdtm", "ae", pl.DataFrame({
        "USUBJID": ["SYN-001", "SYN-001", "SYN-001", "SYN-002"],
        "AESEQ": [1.0, 2.0, 3.0, 1.0],  # R stores --SEQ as double
        "AEDECOD": ["SECRET HEADACHE TERM", "SECRET HEADACHE TERM", "NAUSEA", "NAUSEA"],
        "AETERM": ["SECRET HEADACHE TERM", "SECRET HEADACHE TERM", "NAUSEA", "NAUSEA"],
        "AESTDTC": ["2031-05-06", "2031-05-06", "2031-05-07", "2031-05"],
    }))
    _write(r, "sdtm", "suppae", pl.DataFrame({
        "USUBJID": ["SYN-001", "SYN-002"], "IDVAR": ["AESEQ", "AESEQ"], "IDVARVAL": ["1", "9"],
        "QNAM": ["AETRTEM", "AETRTEM"]}))
    _write(r, "sdtm", "sv", pl.DataFrame({"USUBJID": ["SYN-001", "SYN-001"], "VISITNUM": [1.0, 1.1],
                                          "VISIT": ["SCREENING", "UNSCHEDULED 1.1"]}))
    _write(r, "adam", "adsl", pl.DataFrame({"USUBJID": SUBJECTS[:2], "SAFFL": ["Y", "Y"]}))
    _write(r, "adam", "adae", pl.DataFrame({"USUBJID": ["SYN-001", "SYN-002"], "AESEQ": [1, 7], "ASEQ": [1, 1]}))
    manifest = {"datasets": [{"id": f"x/{n}", "columns": [{"name": "USUBJID", "label": "Unique Subject Identifier"}]}
                             for n in ("dm", "ae", "suppae", "sv", "adsl", "adae")]}
    (r / "MANIFEST.json").write_text(json.dumps(manifest), encoding="utf-8")
    return r


@pytest.fixture
def summary(ref: Path) -> dict:
    return pr.profile(ref)[0]


def test_summary_leaks_no_subject_ids_or_collected_values(ref: Path, capsys) -> None:
    assert pr.main([]) == 0
    out = capsys.readouterr().out
    for secret in SECRET_VALUES:
        assert secret not in out, secret
    json.loads(out)  # stdout is exactly the summary


def test_detail_stays_in_reference_dir(ref: Path) -> None:
    pr.main([])
    detail = (ref / "reports" / "profile-detail.json").read_text(encoding="utf-8")
    assert "SYN-001" in detail  # offending keys are kept for the judge, outside the repo


def test_keys_dates_and_ties(summary: dict) -> None:
    ae = summary["datasets"]["ae"]
    assert ae["key"]["unique"] is True
    assert ae["dates"]["AESTDTC"] == {"day": 3, "month": 1}
    assert ae["ties"] == {"tie_keys": ["USUBJID", "AEDECOD", "AESTDTC"], "tied_groups": 1,
                          "tied_rows": 2, "subjects_with_ties": 1}


def test_seq_rule_inference(summary: dict) -> None:
    seq = summary["datasets"]["ae"]["seq"]
    assert seq["contiguous_1_to_n_share"] == 1.0
    assert seq["order_match_share"]["AESTDTC+AEDECOD"] == 1.0
    assert seq["order_match_share"]["AEDECOD"] == 0.5  # SYN-001 breaks a decode-only order


def test_cross_checks(summary: dict) -> None:
    cross = summary["cross"]
    assert cross["subjects_dm_not_in_adsl"] == 1
    assert cross["dm_arm_ne_actarm"] == 1  # missing == missing is not a mismatch
    assert cross["adae_vs_ae"] == {"matched": 1, "only_in_adae": 1, "only_in_ae": 3, "adae_rows_without_AESEQ": 0}
    assert cross["suppae_orphan_rows"] == 1  # SYN-002 / AESEQ 9 has no parent record
    assert cross["sv_unscheduled_visitnum_rows"] == 1


def test_design_categories_only(summary: dict) -> None:
    assert summary["datasets"]["dm"]["categories"]["ARMNRS"] == {"<missing>": 2, "SCREEN FAILURE": 1}
    assert "categories" in summary["datasets"]["ae"] and "AEDECOD" not in summary["datasets"]["ae"]["categories"]


def test_labels_only_on_request(ref: Path) -> None:
    plain, _ = pr.profile(ref)
    labelled, _ = pr.profile(ref, with_labels=True)
    assert "label" not in plain["datasets"]["dm"]["columns"][0]
    assert labelled["datasets"]["dm"]["columns"][0]["label"] == "Unique Subject Identifier"



def test_suppdm_key_allows_null_idvar(ref: Path) -> None:
    _write(ref, "sdtm", "suppdm", pl.DataFrame({"USUBJID": ["SYN-001", "SYN-002"], "IDVAR": [None, None],
                                                "IDVARVAL": [None, None], "QNAM": ["COMPLT8", "COMPLT8"]},
                                               schema_overrides={"IDVAR": pl.String, "IDVARVAL": pl.String}))
    summary, _ = pr.profile(ref)
    assert summary["datasets"]["suppdm"]["key"]["unique"] is True
    assert summary["cross"]["suppdm_orphan_rows"] == 0
