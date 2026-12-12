"""Tests for datagen.build_odm on a synthetic pool (never the real reference)."""

from __future__ import annotations

import json
from pathlib import Path

import polars as pl
import pytest
import yamaa
from lxml import etree

from datagen import build_odm as bo

NS = {"o": bo.ODM_NS}


def _pool(root: Path) -> Path:
    d = root / "pool80" / "sdtm"
    d.mkdir(parents=True)
    frames = {
        "dm": pl.DataFrame({
            "USUBJID": ["01-701-001", "01-701-002"], "SITEID": ["701", "701"], "SUBJID": ["001", "002"],
            "BRTHDTC": ["1950-12-26", "1960-01-01"], "AGE": [63.0, 54.0], "SEX": ["F", "M"],
            "RACE": ["WHITE", "WHITE"], "ETHNIC": ["NOT HISPANIC OR LATINO"] * 2, "COUNTRY": ["USA"] * 2,
            "DMDTC": ["2013-12-26", "2013-12-20"], "DTHDTC": [None, None],
            "ARMCD": ["Pbo", None], "ARM": ["Placebo", None]}),  # 002 is a screen failure
        "ae": pl.DataFrame({
            "USUBJID": ["01-701-001", "01-701-001"], "AESEQ": [2.0, 1.0], "AESPID": ["E02", "E01"],
            "AETERM": ["NAUSEA", "HEADACHE"], "AEDECOD": ["Nausea", "Headache"], "AESEV": ["MILD", "MODERATE"],
            "AESTDTC": ["2014-01", "2014-01-03"], "AEENDTC": [None, "2014-01-05"], "AESER": ["N", "N"]}),
        "sv": pl.DataFrame({
            "USUBJID": ["01-701-001", "01-701-001", "01-701-001", "01-701-002"],
            "VISITNUM": [1.0, 3.0, 3.1, 1.0], "VISIT": ["SCREENING 1", "BASELINE", "UNSCHEDULED 3.1", "SCREENING 1"],
            "SVSTDTC": ["2013-12-26", "2014-01-02", "2014-01-20", "2013-12-20"]}),
        "ex": pl.DataFrame({"USUBJID": ["01-701-001"], "VISITNUM": [3.0], "EXDOSE": [0.0],
                            "EXSTDTC": ["2014-01-02"], "EXENDTC": ["2014-01-16"]}),
        "ds": pl.DataFrame({"USUBJID": ["01-701-002", "01-701-002"], "VISITNUM": [1.0, 1.0], "DSSEQ": [1, 2],
                            "DSCAT": ["DISPOSITION EVENT", "OTHER EVENT"], "DSTERM": ["SCREEN FAILURE", "X"],
                            "DSDECOD": ["SCREEN FAILURE", "X"], "DSSTDTC": ["2013-12-21", "2013-12-21"]}),
        "vs": pl.DataFrame({
            "USUBJID": ["01-701-001"] * 5, "VISITNUM": [3.0] * 5,
            "VSTESTCD": ["SYSBP", "DIABP", "SYSBP", "TEMP", "HEIGHT"],
            "VSTPTNUM": [815.0, 815.0, 816.0, None, None],
            "VSTPT": ["AFTER LYING DOWN FOR 5 MINUTES"] * 2 + ["AFTER STANDING FOR 1 MINUTE", None, None],
            "VSPOS": ["SUPINE", "SUPINE", "STANDING", None, None],
            "VSORRES": ["120", "80", "118", "98.6", "68"], "VSORRESU": ["mmHg", "mmHg", "mmHg", "F", "IN"],
            "VSLOC": [None, None, None, "ORAL CAVITY", None],
            "VSDTC": ["2014-01-02"] * 5}),
    }
    design = bo.yaml.safe_load(bo.DESIGN.read_text(encoding="utf-8"))
    needed: dict[str, set[str]] = {}
    for f in design["forms"]:
        specs = f.get("items", []) + f.get("group_items", []) + f.get("test_items", [])
        needed.setdefault(f["domain"], set()).update(
            v for i in specs for v in (i["var"], i.get("decode_var")) if v)
    derived = {c for src in design.get("crf_sources", []) for c in (src.get("columns") or [src.get("column")])}
    needed = {k: v - derived for k, v in needed.items()}  # CRF-only fields are derived by crf_sources
    for name, df in frames.items():  # designed columns not set above exist but are empty
        missing = sorted(needed.get(name, set()) - set(df.columns))
        df.with_columns([pl.lit(None, dtype=pl.String).alias(c) for c in missing]).write_parquet(d / f"{name}.parquet")
    return root


@pytest.fixture
def built(tmp_path: Path) -> tuple[Path, dict]:
    ref = _pool(tmp_path / "reference")
    return ref, bo.build(ref)


def _xml(ref: Path) -> etree._ElementTree:
    return etree.parse(str(ref / "inputs" / "clean" / "odm" / "snapshot.xml"))


def test_lossless_and_complete(built) -> None:
    ref, s = built
    assert s["lossless"]["ok"], s["lossless"]
    assert s["lossless"]["unclaimed_odm_items"] == 0 and s["lossless"]["uncovered_variables"] == []
    assert s["subjects"] == 2


def test_deterministic_bytes(built, tmp_path: Path) -> None:
    ref, s = built
    again = bo.build(ref)
    assert again["xml_sha256"] == s["xml_sha256"]


def test_snapshot_only_no_remove(built) -> None:
    ref, _ = built
    x = _xml(ref)
    assert x.getroot().get("FileType") == "Snapshot"
    assert not x.xpath("//o:*[@TransactionType]", namespaces=NS)


def test_ae_log_in_entry_order(built) -> None:
    ref, _ = built
    t = yamaa.read_odm(str(ref / "inputs/clean/odm/snapshot.xml")).to_pylist()
    ae = {(r["ItemGroupRepeatKey"], r["ItemOID"]): r["Value"] for r in t if r["ItemGroupOID"] == "IG.AE"}
    assert ae[("1", "IT.AE.AETERM")] == "HEADACHE" and ae[("2", "IT.AE.AETERM")] == "NAUSEA"  # AESEQ order
    assert ae[("2", "IT.AE.AESTDTC")] == "2014-01"  # partial date kept
    assert ("2", "IT.AE.AEENDTC") not in ae  # missing -> no ItemData


def test_events_unscheduled_and_screen_failure(built) -> None:
    ref, s = built
    x = _xml(ref)
    assert [e.get("OID") for e in x.xpath("//o:StudyEventDef", namespaces=NS)] == \
        ["SE.COMMON", "SE.V1", "SE.V3", "SE.UNSCHED"]
    un = x.xpath("//o:SubjectData[@SubjectKey='701-001']/o:StudyEventData[@StudyEventOID='SE.UNSCHED']",
                 namespaces=NS)
    assert [e.get("StudyEventRepeatKey") for e in un] == ["1"]
    sf_forms = x.xpath("//o:SubjectData[@SubjectKey='701-002']//o:FormData/@FormOID", namespaces=NS)
    assert "F.RAND" not in sf_forms and "F.DS" in sf_forms  # no randomization for the screen failure


def test_vs_is_horizontal_with_group_items(built) -> None:
    ref, _ = built
    t = [r for r in yamaa.read_odm(str(ref / "inputs/clean/odm/snapshot.xml")).to_pylist() if r["FormOID"] == "F.VS"]
    tpt = {(r["ItemGroupRepeatKey"], r["ItemOID"]): r["Value"] for r in t if r["ItemGroupOID"] == "IG.VS_TPT"}
    assert tpt[("1", "IT.VS.SYSBP.ORRES")] == "120" and tpt[("1", "IT.VS.DIABP.ORRES")] == "80"
    assert tpt[("1", "IT.VS.VSPOS")] == "SUPINE" and tpt[("2", "IT.VS.VSPOS")] == "STANDING"
    assert ("2", "IT.VS.DIABP.ORRES") not in tpt
    gen = {r["ItemOID"]: r["Value"] for r in t if r["ItemGroupOID"] == "IG.VS_GEN"}
    assert gen["IT.VS.TEMP.ORRES"] == "98.6" and gen["IT.VS.TEMP.LOC"] == "ORAL CAVITY"
    assert "IT.VS.VSTPT" not in gen  # only_group: IG.VS_TPT


def test_metadata_types_and_codelists(built) -> None:
    ref, _ = built
    x = _xml(ref)
    dtype = {i.get("OID"): i.get("DataType") for i in x.xpath("//o:ItemDef", namespaces=NS)}
    assert dtype["IT.AE.AESTDTC"] == "partialDate" and dtype["IT.DM.BRTHDTC"] == "date"
    assert dtype["IT.DM.AGE"] == "integer" and dtype["IT.EX.EXDOSE"] == "integer"
    assert dtype["IT.VS.TEMP.ORRES"] == "text"  # collected text stays text
    arm = x.xpath("//o:CodeList[@OID='CL.ARM']/o:CodeListItem", namespaces=NS)
    assert [(c.get("CodedValue"), c.xpath("string(o:Decode/o:TranslatedText)", namespaces=NS)) for c in arm] == \
        [("Pbo", "Placebo")]


def test_provenance_is_judge_side(built) -> None:
    ref, _ = built
    prov = json.loads((ref / "odm" / "provenance-clean.json").read_text(encoding="utf-8"))
    assert {"dataset", "row", "var", "item"} <= set(prov[0])
    assert not (ref / "inputs" / "clean" / "odm" / "provenance-clean.json").exists()


def test_group_item_must_be_constant(tmp_path: Path) -> None:
    ref = _pool(tmp_path / "reference")
    vs = pl.read_parquet(ref / "pool80/sdtm/vs.parquet").with_columns(
        pl.when(pl.col("VSTESTCD") == "DIABP").then(pl.lit("STANDING")).otherwise(pl.col("VSPOS")).alias("VSPOS"))
    vs.write_parquet(ref / "pool80/sdtm/vs.parquet")
    with pytest.raises(bo.BuildError, match="varies within a group"):
        bo.build(ref)


def test_unknown_test_code_is_refused(tmp_path: Path) -> None:
    ref = _pool(tmp_path / "reference")
    vs = pl.read_parquet(ref / "pool80/sdtm/vs.parquet").with_columns(
        pl.when(pl.col("VSTESTCD") == "HEIGHT").then(pl.lit("BMI")).otherwise(pl.col("VSTESTCD")).alias("VSTESTCD"))
    vs.write_parquet(ref / "pool80/sdtm/vs.parquet")
    with pytest.raises(bo.BuildError, match="tests missing from the design"):
        bo.build(ref)


def test_value_formatting_is_exact() -> None:
    assert bo.fmt(63.0) == "63" and bo.fmt(0.1 + 0.2) == "0.30000000000000004"
    assert bo.fmt(None) is None and bo.fmt("") is None and bo.fmt(" x") == " x"



def test_design_variable_missing_from_pool_is_refused(tmp_path: Path) -> None:
    ref = _pool(tmp_path / "reference")
    pl.read_parquet(ref / "pool80/sdtm/ex.parquet").drop("EXDOSE").write_parquet(ref / "pool80/sdtm/ex.parquet")
    with pytest.raises(bo.BuildError, match="EXDOSE is not in sdtm/ex"):
        bo.build(ref)


def test_edc_visit_number_only_on_unscheduled_visits(built) -> None:
    ref, s = built
    t = yamaa.read_odm(str(ref / "inputs/clean/odm/snapshot.xml")).to_pylist()
    nums = [(r["StudyEventOID"], r["Value"]) for r in t if r["ItemOID"] == "IT.VISIT.UNSVISNUM"]
    assert nums == [("SE.UNSCHED", "3.1")]
    assert s["lossless"]["ok"]


def test_bytes_do_not_depend_on_row_order(tmp_path: Path) -> None:
    """Regression (P2 U4): polars group_by order once leaked into ItemDef order (1 build in 3 differed)."""
    ref = _pool(tmp_path / "reference")
    first = bo.build(ref)["xml_sha256"]
    d = ref / "pool80" / "sdtm"
    for p in d.glob("*.parquet"):
        pl.read_parquet(p).reverse().write_parquet(p)
    assert bo.build(ref)["xml_sha256"] == first


def test_itemdef_order_follows_the_design(built) -> None:
    ref, _ = built
    got = [i.get("OID") for i in _xml(ref).xpath("//o:ItemDef", namespaces=NS)]
    design = bo.yaml.safe_load(bo.DESIGN.read_text(encoding="utf-8"))
    order = [o for o in bo.design_item_order(design) if o in got]
    assert got == order


# ---------------------------------------------------------------- study design v2 (P3 U1)
def test_crf_sources_derive_clean_values(built) -> None:
    ref, _ = built
    t = yamaa.read_odm(str(ref / "inputs/clean/odm/snapshot.xml")).to_pylist()
    v = {(r["SubjectKey"], r["ItemOID"]): r["Value"] for r in t}
    assert v[("701-001", "IT.ELIG.SEX")] == "F" and v[("701-002", "IT.ELIG.SEX")] == "M"  # copy of SEX
    assert v[("701-001", "IT.DM.FSTDOSDTC")] == "2014-01-02"  # earliest EXSTDTC
    assert ("701-002", "IT.DM.FSTDOSDTC") not in v  # screen failure: never dosed
    assert v[("701-001", "IT.DM.RACE_WHITE")] == "Y" and ("701-001", "IT.DM.RACE_ASIAN") not in v
    assert not any(r["ItemOID"] == "IT.DM.RACE" for r in t)  # race is collected only as check-boxes


def test_designed_fields_exist_even_when_never_filled(built) -> None:
    ref, _ = built
    x = _xml(ref)
    defs = {i.get("OID"): i for i in x.xpath("//o:ItemDef", namespaces=NS)}
    refs = set(x.xpath("//o:ItemGroupDef[@OID='IG.DM']/o:ItemRef/@ItemOID", namespaces=NS))
    for oid in ("IT.DM.RACE_ASIAN", "IT.DM.RACE_NHPI", "IT.DM.DTHDTC"):  # nobody ticked / no deaths
        assert oid in defs and oid in refs
    assert defs["IT.DM.DTHDTC"].get("DataType") == "date"
    assert defs["IT.DM.RACE_WHITE"].get("Name") == "RACE_WHITE"  # ItemDef name, not the internal column


def test_crf_source_errors(tmp_path: Path) -> None:
    design = bo.yaml.safe_load(bo.DESIGN.read_text(encoding="utf-8"))
    dm = pl.DataFrame({"USUBJID": ["A"], "SEX": ["F"], "RACE": ["OTHER"]})
    with pytest.raises(bo.BuildError, match="without a check-box"):
        bo.crf_sources({"dm": dm}, design)
    with pytest.raises(bo.BuildError, match="already has"):
        bo.crf_sources({"dm": dm.with_columns(pl.lit("F").alias("CRF_ELIGSEX"))}, design)


def test_frozen_metadata_hides_injected_values(tmp_path: Path) -> None:
    """A trap variant rendered with the clean metadata keeps the clean MetaDataVersion byte for byte."""
    ref = _pool(tmp_path / "reference")
    design = bo.yaml.safe_load(bo.DESIGN.read_text(encoding="utf-8"))
    clean = bo.make_plan(bo.crf_sources(bo.load_pool(ref / "pool80" / "sdtm"), design), design)
    frozen = bo.metadata_of(clean)
    sdtm = bo.load_pool(ref / "pool80" / "sdtm")
    sdtm["ae"] = sdtm["ae"].with_columns(pl.when(pl.col("AESEV") == "MILD").then(pl.lit("mild  "))
                                         .otherwise(pl.col("AESEV")).alias("AESEV"))
    trapped = bo.make_plan(bo.crf_sources(sdtm, design), design)

    def mdv(xml: bytes) -> bytes:
        return etree.tostring(etree.fromstring(xml).find(".//o:MetaDataVersion", NS))

    assert mdv(bo.render(trapped, design, frozen)) == mdv(bo.render(clean, design))
    assert mdv(bo.render(trapped, design)) != mdv(bo.render(clean, design))  # unfrozen would leak
    assert b'Value="mild  "' in bo.render(trapped, design, frozen)  # the data still carries the trap


def test_frozen_metadata_is_judge_side(built) -> None:
    ref, _ = built
    assert (ref / "odm" / "metadata-study.json").is_file()
    assert not list((ref / "inputs").rglob("metadata*"))


# ---------------------------------------------------------------- one study build for all pools (P3 U2)
def test_merge_metadata_widens_and_unites() -> None:
    a = {"items": {"I1": {"DataType": "date", "Length": None}, "I2": {"DataType": "integer", "Length": "2"},
                   "I3": {"DataType": "text", "Length": "3"}}, "codelists": {"CL.X": {"A": "A"}}}
    b = {"items": {"I1": {"DataType": "partialDate", "Length": None}, "I2": {"DataType": "float", "Length": "4"},
                   "I3": {"DataType": "text", "Length": "5"}}, "codelists": {"CL.X": {"B": "B"}}}
    m = bo.merge_metadata([a, b])
    assert m["items"]["I1"] == {"DataType": "partialDate", "Length": None}
    assert m["items"]["I2"] == {"DataType": "float", "Length": "4"}
    assert m["items"]["I3"]["Length"] == "5" and m["codelists"]["CL.X"] == {"A": "A", "B": "B"}
    with pytest.raises(bo.BuildError, match="decode one coded value"):
        bo.merge_metadata([a, {"items": {}, "codelists": {"CL.X": {"A": "other"}}}])


def test_study_build_spans_pools(tmp_path: Path) -> None:
    ref = _pool(tmp_path / "reference")
    test = ref / "test80" / "sdtm"
    test.mkdir(parents=True)
    for p in (ref / "pool80" / "sdtm").glob("*.parquet"):
        df = pl.read_parquet(p)
        if p.stem == "dm":  # a value only the test pool has reaches the shared codelist
            df = df.with_columns(pl.lit("ASIAN").alias("RACE"), pl.lit("NOT REPORTED").alias("ETHNIC"))
        df.write_parquet(test / p.name)
    s = bo.build(ref)
    assert s["other_pools"]["test80"]["lossless_ok"] and s["other_pools"]["test80"]["subjects"] == 2
    meta = json.loads((ref / "odm" / "metadata-study.json").read_text(encoding="utf-8"))
    assert "NOT REPORTED" in meta["codelists"]["CL.ETHNIC"]
    assert b"NOT REPORTED" in (ref / "inputs" / "clean" / "odm" / "snapshot.xml").read_bytes()  # dev CRF shows the study codelist


def test_pools_must_share_the_schedule(tmp_path: Path) -> None:
    ref = _pool(tmp_path / "reference")
    test = ref / "test80" / "sdtm"
    test.mkdir(parents=True)
    for p in (ref / "pool80" / "sdtm").glob("*.parquet"):
        df = pl.read_parquet(p)
        if p.stem == "sv":
            df = df.filter(pl.col("VISIT") != "BASELINE")
        if p.stem in ("ex", "vs"):
            df = df.head(0)
        df.write_parquet(test / p.name)
    with pytest.raises(bo.BuildError, match="disagree on the scheduled visits"):
        bo.build(ref)

