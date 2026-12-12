"""Tests for datagen.inject_traps on a synthetic pool with a small trap plan (never the real reference)."""

from __future__ import annotations

import json
from pathlib import Path

import polars as pl
import pytest
import yaml
from test_build_inputs import _augment
from test_build_odm import _pool

from datagen import build_inputs as bi
from datagen import build_odm as bo
from datagen import inject_traps as it
from datagen import reference_derive as rd

PLAN = {
    "version": 1,
    "variants": {"dev": {"pool": "pool80", "seed": 7}, "test": {"pool": "pool80", "seed": 8}},
    "subject_traps": [
        {"id": "H09", "handling": "FIX", "card": "none", "footprint": [], "probe": ["ae.AESEV"]},
        {"id": "H04", "handling": "FLAG", "card": "data_issue", "footprint": ["dm"]},
    ],
    "file_traps": [
        {"id": "S05", "handling": "FIX", "card": "none", "dev": {"codelist": "CL.ETHNIC"},
         "test_candidates": [{"codelist": "CL.ETHNIC"}, {"codelist": "CL.SEX"}]},
        {"id": "S07", "handling": "FIX", "card": "none", "dev": {"item": "IT.DS.DSSTDTC"},
         "test_candidates": [{"item": "IT.DM.DMDTC"}]},
    ],
}


@pytest.fixture
def ref(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    r = _augment(_pool(tmp_path / "reference"))
    bi.build(r)
    plan = tmp_path / "trap_plan.yaml"
    plan.write_text(yaml.safe_dump(PLAN), encoding="utf-8")
    monkeypatch.setattr(it, "PLAN", plan)
    return r


def test_text_dates_and_read_fixes() -> None:
    assert rd.text_date("05-JAN-2014") == "2014-01-05" and rd.text_date("UN-FEB-2014") == "2014-02"
    assert rd.text_date("UN-UNK-2014") == "2014" and rd.text_date("UNK") is None
    cl = {"1": "HISPANIC OR LATINO", "MILD": "MILD"}
    assert rd.read_fix("1", cl, "ETHNIC", False) == "HISPANIC OR LATINO"
    assert rd.read_fix("mild ", cl, "AESEV", False) == "MILD"
    assert rd.read_fix("MILD", cl, "AESEV", False) == "MILD"   # clean values are untouched


def test_variant_ledger_and_bundle(ref: Path) -> None:
    s = it.run(ref, "dev")
    assert s["instances"] == 4 and s["trapped_subjects"] == 2 and s["all_admissible"] and s["no_interaction"]
    ledger = json.loads((ref / "ledger" / "dev.json").read_text(encoding="utf-8"))
    rows = {r["trap_id"]: r for r in ledger["instances"]}
    assert rows["H09"]["expected_cells"] == [] and rows["H09"]["probe_cells"][0]["value"] == "MILD"   # FIX restores
    h04 = rows["H04"]["expected_cells"]
    assert [(c["dataset"], c["var"]) for c in h04] == [("dm", "BRTHDTC")] and h04[0]["value"].startswith("2042")
    assert rows["S05"]["expected_cells"] == [] and rows["S07"]["expected_cells"] == []
    xml = (ref / "inputs" / "dev" / "odm" / "snapshot.xml").read_bytes()
    assert b'CodedValue="1"' in xml and (b"-JAN-2014" in xml or b"-DEC-2013" in xml)   # S05 codes, S07 text dates
    assert (ref / "ledger" / "dev.sha256").read_text().strip() == bi.sha256((ref / "ledger" / "dev.json").read_bytes())
    exp = pl.read_parquet(ref / "expected" / "dev" / "sdtm" / "dm.parquet")
    assert not [c for c in exp.columns if (c.startswith("_") and c != "_ROW") or c.startswith("CRF_")]
    assert "_ROW" in exp.columns and h04[0]["row"] in exp["_ROW"].to_list()   # ledger rows resolve (eval.diff)


def test_variant_is_deterministic(ref: Path) -> None:
    assert it.run(ref, "dev")["ledger_sha256"] == it.run(ref, "dev")["ledger_sha256"]


def test_undeclared_footprint_is_refused(ref: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bad = json.loads(json.dumps(PLAN))
    bad["subject_traps"][1]["footprint"] = []
    p = tmp_path / "bad.yaml"
    p.write_text(yaml.safe_dump(bad), encoding="utf-8")
    monkeypatch.setattr(it, "PLAN", p)
    with pytest.raises(it.InjectError, match="undeclared datasets"):
        it.run(ref, "dev")


def test_fix_trap_must_leave_expected_clean(ref: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bad = json.loads(json.dumps(PLAN))
    bad["subject_traps"][1].update(handling="FIX")   # H04 changes the expected SDTM, so it cannot be a FIX
    p = tmp_path / "bad.yaml"
    p.write_text(yaml.safe_dump(bad), encoding="utf-8")
    monkeypatch.setattr(it, "PLAN", p)
    with pytest.raises(it.InjectError, match="must leave the expected SDTM clean"):
        it.run(ref, "dev")


def test_odm_level_traps_are_admissible(ref: Path) -> None:
    design = yaml.safe_load(bo.DESIGN.read_text(encoding="utf-8"))
    st = bo.study(ref, design)
    pool = st.pools["pool80"]
    tables = {q.stem: pl.read_parquet(q) for q in (ref / "inputs" / "clean" / "design").glob("*.parquet")}
    sv = pool["sv"].with_row_index("_r").filter(pl.col("VISIT").str.starts_with("UNSCHED")).to_dicts()[0]
    s04 = it.odm_drop_unsvisnum(sv, pool, design)
    s04.subject = "701-001"
    clean = it.build_variant(pool, design, st.metadata, tables, [])
    b = it.build_variant(pool, design, st.metadata, tables, [s04])
    assert it.admissibility(b, s04, clean) is None
    # ASK default: preceding scheduled visit (3) + 0.01
    assert 3.01 in b.derived["sv"]["VISITNUM"].to_list()
    s02 = it.odm_isnull("01-701-002", pool, design)
    s02.subject = "701-002"
    b = it.build_variant(pool, design, st.metadata, tables, [s02])
    assert it.admissibility(b, s02, clean) is None and b'IsNull="Yes"' in b.xml


def test_stdout_is_values_free(ref: Path, capsys, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(it, "reference_dir", lambda: ref)
    assert it.main(["--variant", "dev"]) == 0
    out = capsys.readouterr().out
    assert "701-" not in out and "2042" not in out and "MILD" not in out


def test_admissibility_catches_an_edit_that_never_reached_the_odm(ref: Path) -> None:
    design = yaml.safe_load(bo.DESIGN.read_text(encoding="utf-8"))
    st = bo.study(ref, design)
    pool = st.pools["pool80"]
    tables = {q.stem: pl.read_parquet(q) for q in (ref / "inputs" / "clean" / "design").glob("*.parquet")}
    clean = it.build_variant(pool, design, st.metadata, tables, [])
    edit, _op = it.cell_edit("H04", "dm", 0, "BRTHDTC", "2042-12-26", pool)
    ghost = it.Injection("H04", "701-001", [edit], [])          # recorded but not applied
    assert it.admissibility(clean, ghost, clean) == "dm.BRTHDTC does not read back as injected"
    removed, _ = it.cell_edit("C03", "dm", 0, "AGE", None, pool)
    assert it.admissibility(clean, it.Injection("C03", "701-001", [removed], []), clean) == "dm.AGE still carried"


def test_test_file_targets_differ_from_dev(ref: Path) -> None:
    it.run(ref, "test")
    targets = json.loads((ref / "ledger" / "test.json").read_text(encoding="utf-8"))["file_trap_targets"]
    s05 = next(t for t in targets if t["id"] == "S05")
    assert s05["codelist"] == "CL.SEX"   # the only candidate that is not the dev target


def test_interacting_traps_are_refused(ref: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S05 on CL.AESEV and H09 on an AESEV value touch the same item: the combined footprint differs."""
    bad = json.loads(json.dumps(PLAN))
    bad["file_traps"][0]["dev"] = {"codelist": "CL.AESEV"}
    p = tmp_path / "bad.yaml"
    p.write_text(yaml.safe_dump(bad), encoding="utf-8")
    monkeypatch.setattr(it, "PLAN", p)
    with pytest.raises(it.InjectError, match="traps interact"):
        it.run(ref, "dev")


def test_variant_bundle_is_neutral(ref: Path) -> None:
    from lxml import etree
    from test_build_inputs import FORBIDDEN
    it.run(ref, "dev")
    ns = {"o": bo.ODM_NS}

    def head(v: str) -> tuple:
        x = etree.parse(str(ref / "inputs" / v / "odm" / "snapshot.xml")).getroot()
        return x.get("FileOID"), x.findtext(".//o:StudyDescription", namespaces=ns), x.find(".//o:MetaDataVersion", ns).get("Name")
    assert head("dev") == head("clean")
    for rel in ("crf/blank.md", "crf/annotated.md", "design/README.md"):
        assert not FORBIDDEN.findall((ref / "inputs" / "dev" / rel).read_text(encoding="utf-8")), rel


def test_lock_and_check(ref: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(it, "reference_dir", lambda: ref)
    monkeypatch.setattr(it, "LOCK", tmp_path / "docs" / "experiment" / "test-ledger.lock")
    (tmp_path / "docs" / "experiment").mkdir(parents=True)
    for src in it.LOCK_SOURCES:   # the lock hashes the generator sources relative to the repo root
        (tmp_path / src).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / src).write_bytes((Path(__file__).resolve().parents[1] / src).read_bytes())
    assert it.main(["--lock"]) == 0
    assert it.main(["--check"]) == 0
    (tmp_path / "datagen" / "trap_plan.yaml").write_text("changed\n", encoding="utf-8")
    assert it.main(["--check"]) == 1   # a changed generator source no longer matches

