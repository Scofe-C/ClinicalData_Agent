"""Probe 02 — partial ISO 8601 dates, non-ISO text dates, study day (traps S07, C01)."""

from __future__ import annotations

import datetime as dt

import pytest

from probe_helpers import by, codes, run


@pytest.fixture
def text_out(probe):
    probe("p02_partial_dates")
    r = run("spec_text.yaml")
    assert r.status == "succeeded"
    return by(r.output, "ID")


@pytest.mark.parametrize(
    ("rid", "prec"),
    [("01", "day"), ("02", "month"), ("03", "year"), ("04", "year"), ("05", "day"),
     ("06", None), ("07", None), ("12", None), ("14", None)],
)
def test_precision_reads_up_to_first_unknown_field(text_out, rid: str, prec: str | None) -> None:
    # '2024---15' keeps only the year: the reader stops at the first unknown field (TIME-7)
    assert text_out[rid]["PREC"] == prec


def test_iso_form_keeps_collected_precision_as_text(text_out) -> None:
    assert [text_out[i]["ISO"] for i in ("01", "02", "03", "04", "05")] == [
        "2024-01-15", "2024-01", "2024", "2024---15", "2024-01-15T10:30"]
    assert text_out["12"]["ISO"] is None  # month 13 is invalid, handled by invalid: null


def test_ddmonyyyy_needs_no_separators(text_out) -> None:
    assert text_out["09"]["DMY"] == "2024-01-15"
    assert text_out["10"]["DMY"] == "2024-01-15"  # month abbreviation is case-insensitive
    assert text_out["08"]["DMY"] is None  # 15-JAN-2024: separators not accepted
    assert text_out["06"]["DMY"] is None  # UN-JAN-2024: unknown-day token not accepted
    assert text_out["13"]["DMY"] is None  # 31FEB2024: impossible date


def test_s07_handled_by_replace_then_date_text(text_out) -> None:
    """Trap S07: UN-JAN-2024 -> 2024-01, UNK -> missing; no imputation."""
    assert text_out["06"]["CHAIN"] == "2024-01"
    assert text_out["07"]["CHAIN"] is None
    assert text_out["08"]["CHAIN"] == "2024-01-15"
    assert text_out["11"]["CHAIN"] == "2024-01"


def test_to_date_partial_is_missing_and_study_day_has_no_day_zero(probe) -> None:
    """Trap C01: on/after reference = diff + 1, before = diff; partial date -> missing."""
    probe("p02_partial_dates")
    r = run("spec_to_date.yaml")
    assert r.status == "succeeded"
    out = by(r.output, "ID")
    assert out["01"]["DT"] == dt.date(2024, 1, 15) and out["01"]["DY"] == 6
    assert out["05"]["DT"] == dt.date(2024, 1, 15)  # datetime cut to its date
    assert out["12"]["DY"] == 1 and out["11"]["DY"] == -1  # no day 0
    for rid in ("02", "03", "04", "14"):
        assert out[rid]["DT"] is None and out[rid]["DY"] is None


def test_to_date_on_non_iso_text_fails_the_run(probe) -> None:
    probe("p02_partial_dates")
    r = run("spec_to_date_invalid.yaml")
    assert r.status == "failed"
    assert codes(r.issues) == {("invalid_date_text", "TIME-2")}


def test_date_text_result_does_not_convert_to_date_column(probe) -> None:
    probe("p02_partial_dates")
    r = run("spec_date_type.yaml")
    assert r.status == "failed"
    assert codes(r.issues) == {("conversion_failed", "VALUE-15")}
