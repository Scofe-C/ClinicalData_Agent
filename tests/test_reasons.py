"""Tests for eval.reasons (difference-reason register). Synthetic data only."""

from __future__ import annotations

from pathlib import Path

import polars as pl
import pytest

from eval import diff, reasons

KEYS = {"advs": {"key": ["USUBJID", "VSSEQ"]}}


def _exp() -> pl.DataFrame:
    return pl.DataFrame({"USUBJID": ["A", "A", "B"], "VSSEQ": [1.0, 2.0, 1.0], "ABLFL": ["Y", None, "Y"],
                         "BASE": [10.0, 10.0, 7.0], "CHG": [None, 2.0, None], "AVAL": [10.0, 12.0, 7.0],
                         "PARAM": ["P", "P", "P"], "AVALCAT1": ["x", "x", "y"]})


def _register(out: pl.DataFrame, judge: dict | None = None, ledger: dict | None = None) -> dict:
    cmp = diff.compare({"advs": out}, {"advs": _exp()}, scope={}, keys=KEYS)
    conv = {("advs", "ABLFL"): ["CV-17"]}
    return reasons.register(cmp, ledger, judge, conv, ledger_keys={"advs": ["USUBJID", "VSSEQ"]})


def _rows(reg: dict) -> set[tuple]:
    return {(r["variable"], r["reason"], r["ref"], r["cells"]) for r in reg["rows"]}


def test_open_convention_and_its_cascade() -> None:
    out = _exp().with_columns(pl.when(pl.col("VSSEQ") == 2.0).then(pl.lit("Y")).otherwise(pl.col("ABLFL")).alias("ABLFL"),
                              pl.when(pl.col("USUBJID") == "A").then(12.0).otherwise(pl.col("BASE")).alias("BASE"),
                              pl.when(pl.col("VSSEQ") == 2.0).then(0.0).otherwise(pl.col("CHG")).alias("CHG"))
    reg = _register(out)
    # record A2: ABLFL is the root, BASE and CHG follow it; record A1: BASE alone, governed through ABLFL
    assert _rows(reg) == {("ABLFL", "INPUT_AMBIGUOUS", "CV-17", 1), ("BASE", "CASCADE", "via ABLFL", 1),
                          ("BASE", "INPUT_AMBIGUOUS", "CV-17", 1), ("CHG", "CASCADE", "via BASE", 1)}
    assert reg["by_reason"] == {"CASCADE": 2, "INPUT_AMBIGUOUS": 2} and reg["cells_differing"] == 4


def test_trap_cell_wins_and_judge_fills_the_rest() -> None:
    out = _exp().with_columns(pl.lit("P2").alias("PARAM"), pl.lit("z").alias("AVALCAT1"))
    ledger = {"instances": [{"trap_id": "C99", "instance_id": "x", "handling": "FIX",
                             "probe_cells": [{"dataset": "advs", "key": {"USUBJID": "B", "VSSEQ": "1"}, "var": "PARAM",
                                              "value": "P", "kind": "exact"}]}]}
    judge = {("advs", "PARAM"): {"reason": "AGENT_REASONING", "note": ""}}
    reg = _register(out, judge, ledger)
    assert _rows(reg) == {("PARAM", "TRAP_MISHANDLED", "C99 (exact)", 1), ("PARAM", "AGENT_REASONING", "judge", 2),
                          ("AVALCAT1", "UNATTRIBUTED", "", 3)}


def test_missing_column_and_missing_records() -> None:
    reg = _register(_exp().drop("AVALCAT1").filter(pl.col("USUBJID") == "A"))
    assert ("AVALCAT1", "OUTPUT_MISSING", "column", 2) in _rows(reg)
    assert ("*", "OUTPUT_MISSING", "record", 8) in _rows(reg)       # record B: all 8 compared columns (as M1 counts them)


def test_judge_file_accepts_only_claude_md_causes(tmp_path: Path) -> None:
    f = tmp_path / "judge.yaml"
    f.write_text("reasons:\n  - {dataset: advs, variable: PARAM, reason: AGENT_REASONING, note: wrong label}\n", encoding="utf-8")
    assert reasons.load_judge(f) == {("advs", "PARAM"): {"reason": "AGENT_REASONING", "note": "wrong label"}}
    f.write_text("reasons:\n  - {dataset: advs, variable: PARAM, reason: BAD_LUCK}\n", encoding="utf-8")
    with pytest.raises(reasons.ReasonError, match="not a CLAUDE.md cause"):
        reasons.load_judge(f)


def test_open_conventions_come_from_the_study_file() -> None:
    conv = reasons.open_conventions()
    assert {"CV-16", "CV-17", "CV-18"} <= set(conv[("advs", "ABLFL")]) and conv[("adae", "ADURN")] == ["CV-10"]
    assert ("advs", "PARAM") not in conv
