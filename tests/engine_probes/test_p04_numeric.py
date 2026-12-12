"""Probe 04 — numeric types, rounding, and float transport through XPT (trap H02)."""

from __future__ import annotations

import math
from pathlib import Path

import pyreadstat
import pytest
import yamaa

from probe_helpers import by, codes, run, write


@pytest.fixture
def out(probe):
    probe("p04_numeric")
    r = run("spec.yaml")
    assert r.status == "succeeded"
    return by(r.output, "ID")


def test_arithmetic_is_plain_binary64(out) -> None:
    assert out["1"]["HT_CM"] == 68 * 2.54 == 172.72  # H02: 68 in -> 172.72 cm
    assert out["2"]["HT_CM"] == 68.5 * 2.54
    assert out["1"]["SUM3"] == 0.1 + 0.2 != 0.3  # never rounded implicitly (VALUE-9)
    assert out["3"]["HT_CM"] is None  # missing propagates


def test_round_half_away_from_zero_is_decimal_correct(out) -> None:
    assert (out["1"]["X_R0"], out["2"]["X_R0"]) == (3.0, -3.0)
    assert out["3"]["X_R2"] == 0.13
    # 1.005 is stored as 1.00499999...; yamaa still gives 1.01 (Python's round gives 1.0)
    assert out["4"]["X_R2"] == 1.01 and round(1.005, 2) == 1.0
    assert out["1"]["HT_CM_R1"] == 172.7


def test_int_parsing_accepts_integral_text_only(out, probe) -> None:
    assert out["2"]["N"] == 68  # "68.0" is an exact integer
    d = Path.cwd()
    write(d / "in.csv", (d / "in.csv").read_text(encoding="utf-8").replace("68.0", "68.5"))
    r = run("spec.yaml")
    assert r.status == "failed"
    assert codes(r.issues) == {("field_parse_failed", "INPUT-7")}


def _xpt_roundtrip() -> tuple[list[float | None], list[float]]:
    Path("sub").mkdir(exist_ok=True)
    pr = yamaa.project("project.yaml").run()
    assert pr.status == "succeeded"
    pr.save()
    mem = [r["V"] for r in pr["XX"].output.to_pylist()]
    sub = yamaa.project("project.yaml").submission()
    assert sub.status == "succeeded", [i["condition"] for i in sub.issues.to_pylist()]
    df, _ = pyreadstat.read_xport(next(p for p in sub.save() if p.endswith(".xpt")))
    return mem, df["V"].tolist()


def test_xpt_float_roundtrip_is_exact(probe) -> None:
    probe("p04_numeric/xpt")
    mem, back = _xpt_roundtrip()
    for a, b in zip(mem[:4], back[:4]):
        assert repr(a) == repr(b)
    assert mem[4] is None and math.isnan(back[4])  # missing -> SAS missing


def test_xpt_refuses_out_of_range_magnitude(probe) -> None:
    d = probe("p04_numeric/xpt")
    write(d / "in.csv", (d / "in.csv").read_text(encoding="utf-8") + "S1,S1-6,1e-80\n")
    Path("sub").mkdir()
    pr = yamaa.project("project.yaml").run()
    pr.save()
    sub = yamaa.project("project.yaml").submission()
    assert sub.status == "failed"
    assert codes(sub.issues) == {("xpt_value_out_of_range", "XPT-8")}


def test_xpt_float_column_needs_length(probe) -> None:
    d = probe("p04_numeric/xpt")
    spec = d / "xx.yaml"
    write(spec, spec.read_text(encoding="utf-8").replace("length: 8, ", ""))
    pr = yamaa.project("project.yaml").run()
    with pytest.raises(yamaa.Error) as e:
        pr.save()
    assert ("submission_length_missing", "SUB-7") in codes(e.value.issues)
