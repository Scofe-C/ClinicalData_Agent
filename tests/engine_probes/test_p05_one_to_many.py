"""Probe 05 — joins on one-to-many inputs."""

from __future__ import annotations

from probe_helpers import by, codes, run


def test_scalar_read_of_many_records_fails(probe) -> None:
    probe("p05_one_to_many")
    r = run("spec_scalar.yaml")
    assert r.status == "failed"
    assert codes(r.issues) == {("multiple_matches", "LOOKUP-10")}


def test_reductions_keep_base_rows(probe) -> None:
    probe("p05_one_to_many")
    r = run("spec_reduce.yaml")
    assert r.status == "succeeded"
    assert r.output.num_rows == 3  # one per DM record, no row explosion
    out = by(r.output, "USUBJID")
    assert out["S-1"]["NREC"] == 3 and out["S-1"]["CUMDOSE"] == 60.0
    assert out["S-1"]["LASTDOSE"] == 10.0


def test_keep_first_tie_takes_first_in_input_order(probe) -> None:
    probe("p05_one_to_many")
    out = by(run("spec_reduce.yaml").output, "USUBJID")
    # two S-1 records on 2024-01-01 (doses 20 then 30): the earlier input record wins, silently
    assert out["S-1"]["FIRSTDTC"] == "2024-01-01" and out["S-1"]["FIRSTDOSE"] == 20.0


def test_no_matching_records_gives_missing_not_zero(probe) -> None:
    """COUNT and SUM over zero records are missing, not 0; require_match does not
    apply to aggregates or intermediates."""
    probe("p05_one_to_many")
    out = by(run("spec_reduce.yaml").output, "USUBJID")
    assert out["S-3"] == {"USUBJID": "S-3", "NREC": None, "CUMDOSE": None,
                          "FIRSTDTC": None, "FIRSTDOSE": None, "LASTDOSE": None}
