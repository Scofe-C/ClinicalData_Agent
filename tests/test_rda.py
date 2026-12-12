"""Tests for datagen/rda.py (faithful .rda -> Parquet)."""

from __future__ import annotations

import datetime as dt
import json
import subprocess
import sys
from pathlib import Path

import pyarrow.parquet as pq
import pytest

from datagen import rda
from rda_fixture import column, sample_adsl, write_rda

SCRIPT = Path(rda.__file__)


@pytest.fixture
def adsl(tmp_path: Path) -> Path:
    return sample_adsl(tmp_path / "adsl.rda")


def test_types_values_and_missing(adsl: Path) -> None:
    table, info = rda.read_rda_table(adsl)
    assert info.object_name == "adsl" and info.rows == 3
    got = table.to_pydict()
    assert got["USUBJID"] == ["S-1", "S-2", None]
    assert got["AGE"] == [63.0, None, 40.5]
    assert got["N"] == [1, None, 3]
    assert got["FL"] == [True, False, None]
    assert got["TRTSDT"] == [dt.date(2014, 1, 2), None, dt.date(2014, 1, 3)]
    assert got["TRTSDTM"] == [dt.datetime(2014, 1, 2, 0, 0), None, dt.datetime(2014, 1, 3, 0, 0, 0, 500000)]
    assert got["ARM"] == ["Xanomeline", "Placebo", None]
    assert got["ALLNA"] == [None, None, None]
    types = {f.name: str(f.type) for f in table.schema}
    assert types == {"USUBJID": "string", "AGE": "double", "N": "int64", "FL": "bool",
                     "TRTSDT": "date32[day]", "TRTSDTM": "timestamp[us]", "ARM": "string",
                     "ALLNA": "string"}  # an all-missing character column stays string


def test_labels_are_kept(adsl: Path, tmp_path: Path) -> None:
    out = tmp_path / "adsl.parquet"
    rda.convert_file(adsl, out)
    schema = pq.read_schema(out)
    assert schema.metadata[b"dataset_label"] == b"Synthetic ADSL"
    assert schema.field("USUBJID").metadata[b"label"] == b"Unique Subject Identifier"
    assert schema.field("TRTSDTM").metadata[b"r_class"] == b"POSIXct,POSIXt"


@pytest.mark.parametrize(
    ("col", "message"),
    [
        (column("REAL", [1.0], "x", ["difftime"]), "unsupported R class"),
        (column("REAL", [0.0], "x", ["POSIXct", "POSIXt"], tzone=["America/New_York"]), "only UTC"),
        (column("REAL", [0.0], "x", ["POSIXct", "POSIXt"]), "only UTC"),  # no tzone: ambiguous
        (column("REAL", [1.5], "x", ["Date"]), "fractional day"),
    ],
)
def test_unsupported_or_ambiguous_columns_are_refused(tmp_path: Path, col, message: str) -> None:
    path = write_rda(tmp_path / "bad.rda", "bad", {"X": col})
    with pytest.raises(rda.RdaError, match=message):
        rda.read_rda_table(path)


def test_non_data_frame_is_refused(tmp_path: Path) -> None:
    path = write_rda(tmp_path / "list.rda", "obj", {"X": column("STR", ["a"])}, r_class=("list",))
    with pytest.raises(rda.RdaError, match="not a data.frame"):
        rda.read_rda_table(path)


def test_script_runs_isolated_and_reports_json(adsl: Path, tmp_path: Path) -> None:
    out = tmp_path / "o.parquet"
    proc = subprocess.run([sys.executable, "-I", str(SCRIPT), str(adsl), str(out)],
                          capture_output=True, text=True, cwd=tmp_path, timeout=120)
    assert proc.returncode == 0, proc.stderr
    info = json.loads(proc.stdout)
    assert info["rows"] == 3 and info["dataset_label"] == "Synthetic ADSL"
    assert {c["name"]: c["label"] for c in info["columns"]}["AGE"] == "Age"
    assert out.is_file()


def test_script_reports_refusal_as_json(tmp_path: Path) -> None:
    bad = write_rda(tmp_path / "bad.rda", "bad", {"X": column("REAL", [1.0], "x", ["difftime"])})
    proc = subprocess.run([sys.executable, "-I", str(SCRIPT), str(bad), str(tmp_path / "o.parquet")],
                          capture_output=True, text=True, timeout=120)
    assert proc.returncode == 1 and "unsupported R class" in json.loads(proc.stdout)["error"]
