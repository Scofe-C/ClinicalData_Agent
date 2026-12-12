"""Tests for datagen.reference_derive on synthetic data (never the real reference)."""

from __future__ import annotations

from pathlib import Path

import polars as pl
import pytest
from test_build_inputs import _augment
from test_build_odm import _pool

from datagen import build_inputs as bi
from datagen import build_odm as bo
from datagen import reference_derive as rd


def _consistent_supp(f: dict) -> None:
    """The shared fixture's SUPP rows are illustrative; here they must follow D-011/D-012 exactly."""
    meta = dict(STUDYID="CDISCPILOT01", USUBJID="01-701-001", IDVAR="AESEQ", QNAM="AETRTEM", RDOMAIN="AE",
                QLABEL="Treatment Emergent Flag", QORIG="DERIVED", QEVAL="CLINICAL STUDY SPONSOR")
    # AESEQ 1 starts 2014-01-03 (on/after first dose 2014-01-02) -> Y; AESEQ 2 starts 2014-01 (partial, same month) -> N
    f["suppae"] = pl.DataFrame([dict(meta, IDVARVAL="1", QVAL="Y"), dict(meta, IDVARVAL="2", QVAL="N")])
    f["suppdm"] = f["suppdm"].filter(pl.col("QNAM") == "EFFICACY")  # no WEEK 8 visit in the fixture -> no COMPLT8


@pytest.fixture
def ref(tmp_path: Path) -> Path:
    r = _augment(_pool(tmp_path / "reference"), _consistent_supp)
    bi.build(r)
    return r


def test_study_day_has_no_day_zero() -> None:
    df = pl.DataFrame({"d": ["2014-01-02", "2014-01-01", "2014-01", None], "r": ["2014-01-02"] * 4})
    assert df.select(rd.study_day("d", "r"))["d"].to_list() == [1.0, -1.0, None, None]


def test_race_from_check_boxes() -> None:
    boxes = {"B1": "WHITE", "B2": "ASIAN"}
    df = pl.DataFrame({"B1": ["Y", "Y", None], "B2": [None, "Y", None]})
    assert df.select(rd.race(boxes).alias("r"))["r"].to_list() == ["WHITE", "MULTIPLE", None]


def test_collected_view_holds_only_odm_fields(ref: Path) -> None:
    design = bo.yaml.safe_load(bo.DESIGN.read_text(encoding="utf-8"))
    pool = bo.crf_sources(bo.load_pool(ref / "pool80" / "sdtm"), design)
    view = rd.collected_view(pool, design)
    designed = {v for f in design["forms"] for i in f.get("items", []) + f.get("group_items", []) + f.get("test_items", [])
                for v in (i["var"], i.get("decode_var")) if v}
    for ds, df in view.items():
        extra = set(df.columns) - designed - set(rd.STRUCTURAL[ds]) - {"_ROW", "_LINE"}
        assert not extra, (ds, extra)
    assert "AESEQ" not in view["ae"].columns and "VISITDY" not in view["sv"].columns


def test_clean_pool_reproduces_and_a_wrong_reference_is_caught(ref: Path) -> None:
    r = rd.run(ref, "pool80")
    assert r["ok"], r
    p = ref / "pool80" / "sdtm" / "sv.parquet"
    pl.read_parquet(p).with_columns(pl.lit(99.0).alias("VISITDY")).write_parquet(p)  # tamper with a derived column
    r = rd.run(ref, "pool80")
    assert not r["ok"] and r["datasets"]["sv"]["differ"] == {"VISITDY": 4}


def test_treatment_emergent_uses_iso_text_comparison(ref: Path) -> None:
    """D-011: a partial start counts only when its known part is later than the first-dose date's."""
    p = ref / "pool80" / "sdtm" / "ae.parquet"
    pl.read_parquet(p).with_columns(pl.Series("AESTDTC", ["2014-02", "2014-01"])).write_parquet(p)
    bo.build(ref)
    bi.build(ref)
    design = bo.yaml.safe_load(bo.DESIGN.read_text(encoding="utf-8"))
    frames = bo.load_pool(ref / "pool80" / "sdtm")
    tables = {q.stem: pl.read_parquet(q) for q in (ref / "inputs" / "clean" / "design").glob("*.parquet")}
    meta = bo.json.loads((ref / "odm" / "metadata-study.json").read_text(encoding="utf-8"))
    out = rd.derive(rd.collected_view(bo.crf_sources(frames, design), design), tables, meta["codelists"], design, {})
    q = dict(zip(out["suppae"]["IDVARVAL"].to_list(), out["suppae"]["QVAL"].to_list()))
    # AESEQ 2 (line 2) starts 2014-02 > first dose 2014-01-02 -> Y; AESEQ 1 starts 2014-01 (same month) -> N
    assert q == {"1": "N", "2": "Y"}


def test_missing_inputs_fail_loud(tmp_path: Path) -> None:
    r = _pool(tmp_path / "reference")
    with pytest.raises(rd.DeriveError, match="inputs/clean/design"):
        rd.run(r, "pool80")


def test_odm_view_equals_the_pool_view_on_clean_data(ref: Path, tmp_path: Path) -> None:
    """P3 U4a: the read-back view holds exactly what the ODM carries; on clean data that is the collected pool."""
    design = bo.yaml.safe_load(bo.DESIGN.read_text(encoding="utf-8"))
    st = bo.study(ref, design)
    tables = {q.stem: pl.read_parquet(q) for q in (ref / "inputs" / "clean" / "design").glob("*.parquet")}
    xml = tmp_path / "s.xml"
    xml.write_bytes(bo.render(st.plans["pool80"], design, st.metadata))
    odm = rd.odm_view(xml, st.plans["pool80"], st.pools["pool80"], tables, design)
    pool = rd.collected_view(st.pools["pool80"], design)
    for ds, a in pool.items():
        b = odm[ds].select(a.columns)
        if ds == "dm":
            a, b = a.drop("ARM"), b.drop("ARM")   # ARM is the codelist decode, not ItemData
        for c in a.columns:
            x, y = rd._norm(a[c]), rd._norm(b[c].cast(a[c].dtype, strict=False))
            assert x.to_list() == y.to_list(), (ds, c)


def test_odm_view_sees_what_the_odm_drops(ref: Path, tmp_path: Path) -> None:
    """A value removed from the ODM is missing in the view even though the pool still has it (S04-style)."""
    design = bo.yaml.safe_load(bo.DESIGN.read_text(encoding="utf-8"))
    st = bo.study(ref, design)
    tables = {q.stem: pl.read_parquet(q) for q in (ref / "inputs" / "clean" / "design").glob("*.parquet")}
    xml = tmp_path / "s.xml"
    text = bo.render(st.plans["pool80"], design, st.metadata).decode("utf-8")
    import re
    text = re.sub(r'\s*<ItemData ItemOID="IT.VISIT.UNSVISNUM" Value="[^"]*"/>', "", text)
    xml.write_text(text, encoding="utf-8")
    view = rd.odm_view(xml, st.plans["pool80"], st.pools["pool80"], tables, design)
    sv = view["sv"]
    assert sv.filter(pl.col("VISITNUM").is_null()).height == 1      # the unscheduled visit lost its number
    assert st.pools["pool80"]["sv"]["VISITNUM"].null_count() == 0     # the pool did not


def test_design_v3_options_are_in_every_build(ref: Path) -> None:
    meta = bo.json.loads((ref / "odm" / "metadata-study.json").read_text(encoding="utf-8"))
    assert "FATAL" in meta["codelists"]["CL.AEOUT"] and {"DEATH", "OTHER"} <= set(meta["codelists"]["CL.DSDECOD"])
    assert b'CodedValue="FATAL"' in (ref / "inputs" / "clean" / "odm" / "snapshot.xml").read_bytes()

