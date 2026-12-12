"""Tests for datagen.build_inputs on a synthetic pool (never the real reference)."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import polars as pl
import pytest
import yamaa
import yaml
from test_build_odm import _pool

from datagen import build_inputs as bi
from datagen import build_odm as bo

FORBIDDEN = re.compile(r"clean|pool|reference (?:pool|data|output|set)|trap|judge|answer|inject|adapt|zero-diff|derivation_check"
                       r"|\bASK\b|\b[CSH]\d{2}\b", re.I)
REPO = Path(__file__).resolve().parents[1]
DECISION_KEYS = ["id", "question", "ruling", "who", "date"]


def _augment(ref: Path, edit=None) -> Path:
    d = ref / "pool80" / "sdtm"
    f = {p.stem: pl.read_parquet(p) for p in d.glob("*.parquet")}
    dy = {1.0: -7.0, 3.0: 1.0}
    visitdy = pl.col("VISITNUM").replace_strict(dy, default=None, return_dtype=pl.Float64)
    f["sv"] = f["sv"].with_columns(visitdy.alias("VISITDY"))
    f["ex"] = f["ex"].with_columns(visitdy.alias("VISITDY"), pl.lit("mg").alias("EXDOSU"), pl.lit("PATCH").alias("EXDOSFRM"),
                                   pl.lit("QD").alias("EXDOSFRQ"), pl.lit("TRANSDERMAL").alias("EXROUTE"))
    test = {"SYSBP": ("Systolic Blood Pressure", "mmHg"), "DIABP": ("Diastolic Blood Pressure", "mmHg"),
            "TEMP": ("Temperature", "C"), "HEIGHT": ("Height", "cm")}
    tpt = {815.0: ("PT5M", "PATIENT SUPINE"), 816.0: ("PT1M", "PATIENT STANDING")}
    f["vs"] = f["vs"].with_columns(
        visitdy.alias("VISITDY"),
        pl.col("VSTESTCD").replace_strict({k: v[0] for k, v in test.items()}).alias("VSTEST"),
        pl.col("VSTESTCD").replace_strict({k: v[1] for k, v in test.items()}).alias("VSSTRESU"),
        pl.col("VSTPTNUM").replace_strict({k: v[0] for k, v in tpt.items()}, default=None).alias("VSELTM"),
        pl.col("VSTPTNUM").replace_strict({k: v[1] for k, v in tpt.items()}, default=None).alias("VSTPTREF"))
    supp = dict(STUDYID="S", USUBJID="01-701-001", QORIG="DERIVED", QEVAL=None)
    f["suppae"] = pl.DataFrame([dict(supp, RDOMAIN="AE", IDVAR="AESEQ", IDVARVAL="1", QNAM="AETRTEM",
                                     QLABEL="Treatment Emergent Flag", QVAL="Y", QEVAL="CLINICAL STUDY SPONSOR")])
    f["suppdm"] = pl.DataFrame([dict(supp, RDOMAIN="DM", IDVAR=None, IDVARVAL=None, QNAM="COMPLT8",
                                     QLABEL="Completers of Week 8 Population Flag", QVAL="Y"),
                                dict(supp, RDOMAIN="DM", IDVAR=None, IDVARVAL=None, QNAM="EFFICACY",
                                     QLABEL="Efficacy Population Flag", QVAL="Y")],
                               schema_overrides={"IDVAR": pl.String, "IDVARVAL": pl.String, "QEVAL": pl.String})
    if edit:
        edit(f)
    for name, df in f.items():
        df.write_parquet(d / f"{name}.parquet")
    (ref / "pool80" / "MANIFEST.json").write_text('{"seed": 1}\n', encoding="utf-8")
    bo.build(ref)
    return ref


@pytest.fixture
def bundle(tmp_path: Path) -> tuple[Path, dict]:
    ref = _augment(_pool(tmp_path / "reference"))
    return ref, bi.build(ref)


def _manifest(ref: Path) -> dict:
    return json.loads((ref / "inputs" / "clean" / "MANIFEST.json").read_text(encoding="utf-8"))


def test_tables_reproduce_the_pool(bundle) -> None:
    ref, s = bundle
    assert s["reproduction"] and all(v["differ"] == 0 for v in s["reproduction"].values()), s["reproduction"]
    assert s["reproduction"]["sv.VISITDY"]["checked"] == 4  # incl. the unscheduled visit (VISITDY null)
    d = ref / "inputs" / "clean" / "design"
    sched = pl.read_parquet(d / "visit_schedule.parquet")
    assert sched.to_dicts() == [
        {"STUDYEVENTOID": "SE.V1", "VISITNUM": 1.0, "VISIT": "SCREENING 1", "VISITDY": -7.0},
        {"STUDYEVENTOID": "SE.V3", "VISITNUM": 3.0, "VISIT": "BASELINE", "VISITDY": 1.0}]
    qnams = pl.read_parquet(d / "supp_qualifiers.parquet")["QNAM"].to_list()
    assert qnams == ["AETRTEM", "COMPLT8", "RACE1", "RACE2", "RACE3", "RACE4", "RACE5"]  # design rows (v3); no EFFICACY
    assert pl.read_parquet(d / "vs_timepoints.parquet").height == 2  # null timepoint not a row
    consts = pl.read_parquet(d / "study_constants.parquet")
    assert dict(zip(consts["VARIABLE"], consts["VALUE"])) == {
        "EXDOSU": "mg", "EXDOSFRM": "PATCH", "EXDOSFRQ": "QD", "EXROUTE": "TRANSDERMAL"}


def test_no_subject_data_in_design_tables(bundle) -> None:
    ref, s = bundle
    for name in s["tables"]:
        cols = set(pl.read_parquet(ref / "inputs" / "clean" / "design" / f"{name}.parquet").columns)
        assert not cols & {"USUBJID", "SUBJID", "SITEID", "IDVARVAL", "QVAL"}, name


def test_study_events_match_the_odm(bundle) -> None:
    ref, _ = bundle
    xml = (ref / "inputs" / "clean" / "odm" / "snapshot.xml").read_bytes()
    oids = set(re.findall(rb'StudyEventDef OID="(SE\.V[^"]+)"', xml))
    sched = pl.read_parquet(ref / "inputs" / "clean" / "design" / "visit_schedule.parquet")
    assert {o.decode() for o in oids} == set(sched["STUDYEVENTOID"])


def test_manifest_hashes_and_arms(bundle) -> None:
    ref, _ = bundle
    m = _manifest(ref)
    files = {f["path"]: f for f in m["files"]}
    assert files["crf/blank.md"]["arms"] == ["A"] and files["crf/annotated.md"]["arms"] == ["B"]
    assert files["odm/snapshot.xml"]["arms"] == ["A", "B"] and "MANIFEST.json" not in files
    for rel, f in files.items():
        assert hashlib.sha256((ref / "inputs" / "clean" / rel).read_bytes()).hexdigest() == f["sha256"], rel
    assert set(m["generator"]["sources"]) == set(bi.GENERATOR_SOURCES)


def test_deterministic(bundle) -> None:
    ref, s = bundle
    again = bi.build(ref)
    assert again["manifest_sha256"] == s["manifest_sha256"] and again["files"] == s["files"]


def test_blank_has_no_annotations_and_annotated_covers_every_item(bundle) -> None:
    ref, s = bundle
    blank = (ref / "inputs" / "clean" / "crf" / "blank.md").read_text(encoding="utf-8")
    acrf = (ref / "inputs" / "clean" / "crf" / "annotated.md").read_text(encoding="utf-8")
    assert not re.search(r"\bD-\d{3}\b", blank) and "annotation" not in blank.lower()
    assert "VS.VSORRES where VSTESTCD = SYSBP" in acrf
    n_items = len(re.findall(r"^\| IT\.", blank, re.M))
    assert n_items == len(re.findall(r"^\| IT\.", acrf, re.M)) > 0


def test_agent_visible_metadata_is_neutral(bundle) -> None:
    """Nothing an agent sees may reveal the data's origin or whether traps were injected."""
    ref, _ = bundle
    design = yaml.safe_load(bo.DESIGN.read_text(encoding="utf-8"))
    st = design["study"]
    texts = [st[k] for k in ("oid", "name", "description", "protocol", "file_oid", "mdv_oid", "mdv_name")]
    for f in design["forms"]:
        texts += [f["name"]] + [g["name"] for g in f.get("groups", [f.get("group")]) if g]
        texts += [i["question"] for i in f.get("items", []) + f.get("group_items", []) + f.get("test_items", [])]
    texts += design.get("acrf_study_notes", []) + sum((f.get("acrf_notes", []) for f in design["forms"]), [])
    assert not [t for t in texts if FORBIDDEN.search(str(t))]
    for rel in ("crf/blank.md", "crf/annotated.md", "design/README.md"):
        hits = FORBIDDEN.findall((ref / "inputs" / "clean" / rel).read_text(encoding="utf-8"))
        assert not hits, (rel, hits)
    assert (ref / "inputs" / "clean" / "odm" / "snapshot.xml").is_file()  # the file name says nothing either
    for p in sorted((REPO / "pipeline" / "decisions").iterdir()):  # copied into runs as-is
        hits = FORBIDDEN.findall(p.read_text(encoding="utf-8"))
        assert not hits, (p.name, hits)


def test_decisions_carry_only_agent_fields_and_audit_covers_them() -> None:
    """Evidence and trap links are judge-side (datagen/decision_audit.yaml)."""
    ids = []
    for p in sorted((REPO / "pipeline" / "decisions").glob("D-*.yaml")):
        doc = yaml.safe_load(p.read_text(encoding="utf-8"))
        assert list(doc) == DECISION_KEYS, p.name
        assert doc["id"] == p.stem
        ids.append(doc["id"])
    audit = yaml.safe_load((REPO / "datagen" / "decision_audit.yaml").read_text(encoding="utf-8"))
    assert sorted(audit["decisions"]) == ids
    assert all({"evidence", "related_traps"} <= set(v) for v in audit["decisions"].values())


def test_stale_odm_is_refused(bundle) -> None:
    ref, _ = bundle
    p = ref / "inputs" / "clean" / "odm" / "snapshot.xml"
    p.write_bytes(p.read_bytes().replace(b"Study build v1", b"Study build v2"))
    with pytest.raises(bi.InputsError, match="stale"):
        bi.build(ref)


def test_missing_pool_manifest_is_refused(bundle) -> None:
    ref, _ = bundle
    (ref / "pool80" / "MANIFEST.json").unlink()
    with pytest.raises(bi.InputsError, match="MANIFEST"):
        bi.build(ref)


def test_non_functional_lookup_is_refused(tmp_path: Path) -> None:
    def two_units(f):
        f["vs"] = f["vs"].with_columns(pl.when(pl.col("VSTPTNUM") == 816.0).then(pl.lit("kPa"))
                                       .otherwise(pl.col("VSSTRESU")).alias("VSSTRESU"))
    ref = _augment(_pool(tmp_path / "reference"), two_units)
    with pytest.raises(bi.InputsError, match="more than one VSSTRESU"):
        bi.build(ref)


def test_non_constant_is_refused(tmp_path: Path) -> None:
    def no_route(f):
        f["ex"] = f["ex"].with_columns(pl.lit(None, dtype=pl.String).alias("EXROUTE"))
    ref = _augment(_pool(tmp_path / "reference"), no_route)
    with pytest.raises(bi.InputsError, match="EXROUTE is not a constant"):
        bi.build(ref)


def test_yamaa_reads_design_tables_with_types(bundle, tmp_path: Path, monkeypatch) -> None:
    """A spec joins on decimal VISITNUM and reads a nullable VISITDY from the Parquet table."""
    ref, _ = bundle
    work = tmp_path / "spec"
    work.mkdir()
    (work / "visit_schedule.parquet").write_bytes((ref / "inputs" / "clean" / "design" / "visit_schedule.parquet").read_bytes())
    pl.DataFrame({"USUBJID": ["A", "A", "A"], "VISITNUM": [1.0, 3.0, 3.1]}).write_parquet(work / "sv.parquet")
    (work / "spec.yaml").write_text("""yamaa: "1.0"
type: spec
model: SDTM
domain: SV
keys: [USUBJID, VISITNUM]
input:
  RAW: sv.parquet
  SCHED: {path: visit_schedule.parquet, key: [VISITNUM]}
base: RAW
output:
  path: o.parquet
  columns: [USUBJID, VISITNUM, VISITDY]
columns:
  - {name: USUBJID, type: str, label: Subject, derivation: RAW.USUBJID}
  - {name: VISITNUM, type: float, label: Visit number, derivation: RAW.VISITNUM}
  - {name: VISITDY, type: float, label: Planned study day, derivation: SCHED.VISITDY}
""", encoding="utf-8", newline="\n")
    monkeypatch.chdir(work)
    r = yamaa.spec("spec.yaml").run()
    assert r.status == "succeeded", r.issues.to_pylist()
    assert {row["VISITNUM"]: row["VISITDY"] for row in r.output.to_pylist()} == {1.0: -7.0, 3.0: 1.0, 3.1: None}


def _cov(extra_cols: dict, cov: dict, rulings=frozenset({"D-001"})) -> list[str]:
    design = yaml.safe_load(bo.DESIGN.read_text(encoding="utf-8"))
    sdtm = {"dm": pl.DataFrame({"USUBJID": ["A"], "SEX": ["F"], **extra_cols})}
    zd = {"ignore_columns": [{"dataset": "dm", "column": "RFPENDTC"}]}
    return bi.coverage(sdtm, design, cov, zd, set(rulings))["problems"]


def test_coverage_accepts_odm_ruling_and_bases() -> None:
    cov = {"all_datasets": {"USUBJID": "D-001"},
           "datasets": {"dm": {"RFICDTC": "empty", "RFPENDTC": "excluded", "DMDY": "IG"}}}
    cols = {"RFICDTC": pl.Series([None], dtype=pl.String), "RFPENDTC": ["2014-01-01"], "DMDY": [1]}
    assert _cov(cols, cov) == []


def test_coverage_refuses_gaps() -> None:
    cov = {"all_datasets": {"USUBJID": "D-001"},
           "datasets": {"dm": {"RFICDTC": "empty", "DTHFL": "D-099", "RFENDTC": "excluded"}}}
    problems = _cov({"RFICDTC": ["2014-01-01"], "DTHFL": ["Y"], "RFENDTC": ["x"], "NEWVAR": ["x"]}, cov)
    assert problems == ["dm.RFICDTC: marked empty but has values", "dm.DTHFL: cites unknown ruling D-099",
                        "dm.RFENDTC: marked excluded but not in zero_diff_scope.yaml", "dm.NEWVAR: no basis"]


def test_real_coverage_file_cites_existing_rulings() -> None:
    cov = yaml.safe_load(bi.COVERAGE.read_text(encoding="utf-8"))
    have = {p.stem for p in bi.DECISIONS.glob("D-*.yaml")}
    cited = {b for d in [cov["all_datasets"], *cov["datasets"].values()] for b in d.values()} - bi.BASES
    adam = yaml.safe_load((REPO / "datagen" / "variable_coverage_adam.yaml").read_text(encoding="utf-8"))
    cited_adam = {b for d in adam["datasets"].values() for b in d.values()} - {"SDTM", "ADSL", "SAP", "IG", "unruled", "excluded"}
    assert cited <= have and cited_adam <= have
    assert have <= cited | cited_adam  # every ruling is used somewhere (stage 1 or stage 2)
