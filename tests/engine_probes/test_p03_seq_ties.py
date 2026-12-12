"""Probe 03 — sort stability and --SEQ derivation."""

from __future__ import annotations

from pathlib import Path

from probe_helpers import rows, run


def _seq_by_src(spec: str) -> dict[str, int]:
    r = run(spec)
    assert r.status == "succeeded"
    return {row["SRC"]: row["AESEQ"] for row in rows(r.output)}


def test_missing_sorts_first(probe) -> None:
    probe("p03_seq_ties")
    assert _seq_by_src("spec.yaml")["r5"] == 1  # FATIGUE with no start date


def test_output_order_by_is_applied(probe) -> None:
    probe("p03_seq_ties")
    out = [(r["USUBJID"], r["AESEQ"]) for r in rows(run("spec.yaml").output)]
    assert out == sorted(out)


def test_same_input_same_seq(probe) -> None:
    probe("p03_seq_ties")
    assert _seq_by_src("spec.yaml") == _seq_by_src("spec.yaml")


def test_ties_follow_input_order_silently(probe) -> None:
    """r3 and r4 tie on every order key: their AESEQ follows input order, and
    reordering the input swaps them. No issue is raised."""
    probe("p03_seq_ties")
    a, b = _seq_by_src("spec.yaml"), _seq_by_src("spec_reordered.yaml")
    assert (a["r3"], a["r4"]) == (2, 3)
    assert (b["r3"], b["r4"]) == (3, 2)
    assert {k: v for k, v in a.items() if k not in ("r3", "r4")} == \
           {k: v for k, v in b.items() if k not in ("r3", "r4")}
    assert run("spec_reordered.yaml").issues.num_rows == 0


def test_tiebreaker_makes_seq_order_independent(probe) -> None:
    d = probe("p03_seq_ties")
    for name in ("spec.yaml", "spec_reordered.yaml"):
        p = Path(d / name)
        p.write_text(p.read_text(encoding="utf-8").replace(
            "order_by: [IN.AESTDTC, IN.AETERM]", "order_by: [IN.AESTDTC, IN.AETERM, IN.SRC]"),
            encoding="utf-8")
    assert _seq_by_src("spec.yaml") == _seq_by_src("spec_reordered.yaml")
