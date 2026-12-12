"""Probe 01 — missing values vs empty strings, through CSV, Parquet and XPT."""

from __future__ import annotations

from pathlib import Path

import polars as pl
import pyreadstat
import yamaa

from probe_helpers import by, codes, run, write

PARQUET_SPEC = """\
yamaa: "1.0"
type: spec
model: SDTM
domain: XX
keys: [ID]
input:
  IN: {input}
output:
  path: out_pq.csv
  columns: [ID, A, A_LEN, A_EQ_EMPTY]
columns:
  - {{name: ID, type: str, label: Id, derivation: IN.ID}}
  - {{name: A, type: str, label: A, derivation: IN.A}}
  - name: A_LEN
    type: int
    label: Length of A
    derivation: {{str_length: {{source: A}}}}
  - name: A_EQ_EMPTY
    type: str
    label: A equals empty
    derivation:
      case:
        - {{when: "A = ''", then: "'Y'"}}
        - {{when: "A <> ''", then: "'N'"}}
"""


def _parquet_input(empty_string: str | None) -> str:
    pl.DataFrame({"ID": ["1", "2", "3"], "A": ["x", None, ""]}).write_parquet("in.parquet")
    inp = "{path: in.parquet" + (f", empty_string: {empty_string}" if empty_string else "") + "}"
    write("pq.yaml", PARQUET_SPEC.format(input=inp))
    return "pq.yaml"


# --------------------------------------------------------------------------- CSV ingestion
def test_csv_empty_and_quoted_empty_both_become_missing(probe) -> None:
    probe("p01_missing_values")
    r = run("spec.yaml")
    assert r.status == "succeeded"
    out = by(r.output, "ID")
    assert out["2"]["A"] is None  # empty field
    assert out["3"]["A"] is None  # quoted "" — CSV cannot carry an empty string
    assert out["4"]["A"] == " "  # blank is kept, never trimmed


def test_missing_in_expressions(probe) -> None:
    probe("p01_missing_values")
    out = by(run("spec.yaml").output, "ID")
    assert out["2"]["A_NULL"] == "Y" and out["4"]["A_NULL"] == "N"
    assert out["2"]["A_LEN"] is None  # functions short-circuit on missing
    # comparison with missing is UNKNOWN: neither branch fires, result is missing
    assert out["2"]["A_EQ_EMPTY"] is None


def test_csv_cannot_declare_empty_string_present(probe) -> None:
    probe("p01_missing_values")
    write("bad.yaml", PARQUET_SPEC.format(input="{path: in.csv, empty_string: present}"))
    r = run("bad.yaml")
    assert r.status == "failed"
    assert codes(r.issues) == {("empty_string_present_unsupported", "INPUT-9")}


# --------------------------------------------------------------------------- Parquet ingestion
def test_parquet_empty_string_becomes_missing_by_default(probe) -> None:
    probe("p01_missing_values")
    out = by(run(_parquet_input(None)).output, "ID")
    assert out["3"]["A"] is None


def test_parquet_empty_string_present_is_kept(probe) -> None:
    probe("p01_missing_values")
    out = by(run(_parquet_input("present")).output, "ID")
    assert out["2"]["A"] is None
    assert out["3"]["A"] == "" and out["3"]["A_LEN"] == 0 and out["3"]["A_EQ_EMPTY"] == "Y"


# --------------------------------------------------------------------------- derived "" and XPT
def test_literal_empty_string_is_distinct_in_memory(probe) -> None:
    probe("p01_missing_values/xpt")
    out = by(run("xx.yaml").output, "USUBJID")
    assert out["S1-1"]["LITEMPTY"] == ""
    assert out["S1-2"]["A"] is None


def _submit(project: str = "project.yaml") -> yamaa.Submission:
    Path("sub").mkdir(exist_ok=True)  # engine does not create the define directory
    pr = yamaa.project(project).run()
    assert pr.status == "succeeded"
    pr.save()
    return yamaa.project(project).submission()


def test_xpt_refuses_present_empty_string(probe) -> None:
    probe("p01_missing_values/xpt")
    sub = _submit()
    assert sub.status == "failed"
    assert codes(sub.issues) == {("transport_text_invalid", "XPT-7")}


def test_xpt_guard_bypassed_by_csv_artifact(probe) -> None:
    """A CSV artifact writes "" as a quoted field but reads it back as missing,
    so the XPT-7 guard never sees the empty string."""
    d = probe("p01_missing_values/xpt")
    spec = d / "xx.yaml"
    spec.write_text(spec.read_text(encoding="utf-8").replace("xx.parquet", "xx.csv"), encoding="utf-8")
    sub = _submit()
    assert sub.status == "succeeded"
    assert (d / "xx.csv").read_text(encoding="utf-8").splitlines()[1].endswith(',""')
    xpt = next(p for p in sub.save() if p.endswith(".xpt"))
    df, _ = pyreadstat.read_xport(xpt)
    # missing and "" are indistinguishable in XPT character columns
    assert df["A"].tolist() == ["x", ""] and df["LITEMPTY"].tolist() == ["", ""]


def test_submission_without_define_dir_fails(probe) -> None:
    """Content checks (XPT-7) run before target admission, so use the CSV artifact here."""
    d = probe("p01_missing_values/xpt")
    spec = d / "xx.yaml"
    spec.write_text(spec.read_text(encoding="utf-8").replace("xx.parquet", "xx.csv"), encoding="utf-8")
    pr = yamaa.project("project.yaml").run()
    pr.save()
    sub = yamaa.project("project.yaml").submission()
    assert sub.status == "failed"
    assert {c for c, _ in codes(sub.issues)} == {"engine_rejected"}


def test_submission_needs_saved_artifact(probe) -> None:
    probe("p01_missing_values/xpt")
    Path("sub").mkdir()
    sub = yamaa.project("project.yaml").submission()
    assert sub.status == "failed"
    assert ("producer_contract_mismatch", "INPUT-11") in codes(sub.issues)
