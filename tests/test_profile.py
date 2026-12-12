"""Tests for tools.profile (agent data profile). Synthetic data only."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import polars as pl
import pytest

from tools import profile

FIXTURE = Path(__file__).parent / "fixtures" / "profile" / "snapshot.xml"


@pytest.fixture
def run_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A run sandbox: inputs/odm/snapshot.xml, working directory = sandbox."""
    (tmp_path / "inputs" / "odm").mkdir(parents=True)
    shutil.copy(FIXTURE, tmp_path / "inputs" / "odm" / "snapshot.xml")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv(profile.TIES_ENV, raising=False)
    return tmp_path


def groups(r: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {g["item_group"]: g for g in r["groups"]}


ODM = Path("inputs/odm/snapshot.xml")


def test_odm_profile_reports_items(run_dir: Path) -> None:
    r = profile.profile(ODM)
    assert (r["kind"], r["subjects"]) == ("odm", 5)
    dm, ae = groups(r)["IG.DM"], groups(r)["IG.AE"]
    assert (dm["repeating"], dm["records"], ae["repeating"], ae["records"]) == (False, 5, True, 4)
    sex, brth, wt = dm["items"]["IT.SEX"], dm["items"]["IT.BRTHDTC"], dm["items"]["IT.WEIGHT"]
    assert sex["codelist"] == "CL.SEX" and sex["outside_codelist"] == {"count": 1, "examples": [["f", "S02/SE.SCR"]]}
    assert brth["missing_flagged_isnull"] == 1 and brth["missing"] == 1
    assert brth["date_shapes"] == {"DD-MON-YYYY": 1, "YYYY": 1, "YYYY-MM": 1, "YYYY-MM-DD": 1}
    assert wt["numeric"]["max"] == 650 and wt["outliers"]["examples"] == [["650", "S04/SE.SCR"]]
    assert ae["items"]["IT.AESTDTC"]["date_shapes"] == {"YYYY-MM": 1, "YYYY-MM-DD": 3}
    assert "ties" not in ae


def test_sample_rows_are_bounded_and_deterministic(run_dir: Path) -> None:
    a = profile.profile(ODM, sample=2)
    assert [len(g["sample_rows"]) for g in a["groups"]] == [2, 2]
    assert groups(a)["IG.AE"]["sample_rows"][0] == {"_KEY": "S01/SE.AE/#1", "IT.AETERM": "HEADACHE", "IT.AESTDTC": "2014-01-02"}
    assert json.dumps(a, sort_keys=True) == json.dumps(profile.profile(ODM, sample=2), sort_keys=True)


def test_ties_need_the_knowledge_layer(run_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(profile.ProfileError, match="not available"):
        profile.profile(ODM, with_ties=True)
    monkeypatch.setenv(profile.TIES_ENV, "1")
    r = profile.profile(ODM, with_ties=True)
    t = groups(r)["IG.AE"]["ties"]["IT.AESTDTC"]
    assert (t["tie_groups"], t["records_in_ties"]) == (1, 2)
    assert t["examples"][0]["records"] == ["S01/SE.AE/#1", "S01/SE.AE/#2"]
    assert "ties" not in groups(r)["IG.DM"]


def test_paths_outside_the_run_are_refused(run_dir: Path, tmp_path_factory: pytest.TempPathFactory) -> None:
    outside = tmp_path_factory.mktemp("elsewhere") / "x.parquet"
    pl.DataFrame({"A": [1]}).write_parquet(outside)
    for p in (outside, Path("../") / run_dir.name / ".." / outside.parent.name / "x.parquet"):
        with pytest.raises(profile.ProfileError, match="refused"):
            profile.profile(p)
    assert profile.profile(run_dir / ODM)["kind"] == "odm"   # an absolute path inside the run is fine
    (run_dir / "notes.txt").write_text("x", encoding="utf-8")
    with pytest.raises(profile.ProfileError, match="unsupported"):
        profile.profile(Path("notes.txt"))


def test_dataset_profile_and_ties(run_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pl.DataFrame({"USUBJID": ["A", "A", "B"], "EXSEQ": [1.0, 2.0, 1.0], "EXSTDTC": ["2014-01-02", "2014-01-02", "2014-02"]}) \
        .write_parquet(run_dir / "ex.parquet")
    r = profile.profile(Path("ex.parquet"))
    assert r["dataset"] == "ex" and r["records"] == 3
    assert r["columns"]["EXSEQ"]["numeric"]["max"] == 2
    assert r["columns"]["EXSTDTC"]["date_shapes"] == {"YYYY-MM": 1, "YYYY-MM-DD": 2}
    monkeypatch.setenv(profile.TIES_ENV, "1")
    t = profile.profile(Path("ex.parquet"), with_ties=True)["ties"]["EXSTDTC"]
    assert t["examples"] == [{"USUBJID": "A", "value": "2014-01-02", "records": ["0", "1"]}]


def test_cli(run_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert profile.main([str(ODM), "--out", "work/profile.json"]) == 0
    assert json.loads(capsys.readouterr().out) == {"out": "profile.json"}
    assert json.loads((run_dir / "work" / "profile.json").read_text(encoding="utf-8"))["kind"] == "odm"
    assert profile.main([str(ODM), "--out", "../escape.json"]) == 2
    assert "refused" in capsys.readouterr().out and not (run_dir.parent / "escape.json").exists()
    assert profile.main([str(ODM), "--ties"]) == 2
    assert "not available" in capsys.readouterr().out
