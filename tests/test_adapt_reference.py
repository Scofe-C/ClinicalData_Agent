"""Tests for datagen.adapt_reference on a synthetic reference (never the real one)."""

from __future__ import annotations

import json
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from datagen import adapt_reference as ar

LBL = {"ARM": "Description of Planned Arm", "USUBJID": "Unique Subject Identifier"}


def _subjects() -> list[tuple[str, str, str, str | None]]:
    """(USUBJID, ARMCD, ACTARMCD, ARMNRS): 20 Pbo, 12 Hi, 3 Hi->Lo, 10 Lo, 5 screen failures."""
    rows = [(f"P-{i:02}", "Pbo", "Pbo", None) for i in range(20)]
    rows += [(f"H-{i:02}", "Xan_Hi", "Xan_Hi", None) for i in range(12)]
    rows += [(f"X-{i:02}", "Xan_Hi", "Xan_Lo", None) for i in range(3)]
    rows += [(f"L-{i:02}", "Xan_Lo", "Xan_Lo", None) for i in range(10)]
    rows += [(f"S-{i:02}", "Scrnfail", "Scrnfail", "SCREEN FAILURE") for i in range(5)]
    return rows


def _table(cols: dict[str, list], label_map: dict[str, str] | None = None) -> pa.Table:
    fields = [pa.field(k, pa.string(), metadata={"label": (label_map or {}).get(k, k)}) for k in cols]
    return pa.table(cols, schema=pa.schema(fields, metadata={"dataset_label": "synthetic"}))


@pytest.fixture
def ref(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    r = tmp_path / "reference"
    monkeypatch.setenv("REFERENCE_DIR", str(r))
    s = _subjects()
    arm = {"Pbo": "Placebo", "Xan_Hi": "Xanomeline High Dose", "Xan_Lo": "Xanomeline Low Dose",
           "Scrnfail": "Screen Failure"}
    tables = {
        ("sdtm", "dm"): _table({"USUBJID": [x[0] for x in s], "ARMCD": [x[1] for x in s],
                                "ARM": [arm[x[1]] for x in s], "ACTARMCD": [x[2] for x in s],
                                "ACTARM": [arm[x[2]] for x in s], "ARMNRS": [x[3] for x in s]}, LBL),
        ("sdtm", "suppdm"): _table({"USUBJID": ["P-00", "P-00", "P-00", "S-00"],
                                    "QNAM": ["ITT", "SAFETY", "COMPLT8", "ITT"]}),
        ("sdtm", "ae"): _table({"USUBJID": ["P-00", "S-01"], "AETERM": ["HEADACHE", "NAUSEA"]}),
        ("adam", "adsl"): _table({"USUBJID": [x[0] for x in s], "TRT01P": [arm[x[1]] for x in s],
                                  "TRT01A": [arm[x[2]] for x in s], "ARM": [arm[x[1]] for x in s]}),
        ("adam", "advs"): _table({"USUBJID": ["S-00", "S-00", "P-00"],
                                  "TRTA": ["Screen Failure", None, "Placebo"], "PARAMCD": ["SYSBP"] * 3}),
    }
    for (kind, name), t in tables.items():
        p = r / "full" / kind / f"{name}.parquet"
        p.parent.mkdir(parents=True, exist_ok=True)
        pq.write_table(t, p)
    (r / "MANIFEST.json").write_text("{}", encoding="utf-8")
    return r


@pytest.fixture
def manifest(ref: Path) -> dict:
    return ar.run(ref)


def _read(ref: Path, kind: str, name: str, where: str = "adapted") -> pa.Table:
    return pq.read_table(ref / where / kind / f"{name}.parquet")


def test_ra01_nulls_screen_failure_arms_only(ref: Path, manifest: dict) -> None:
    dm = _read(ref, "sdtm", "dm").to_pylist()
    sf = [r for r in dm if r["USUBJID"].startswith("S-")]
    assert all(r["ARM"] is None and r["ARMCD"] is None and r["ACTARM"] is None and r["ACTARMCD"] is None for r in sf)
    assert all(r["ARMNRS"] == "SCREEN FAILURE" for r in sf)
    assert all(r["ARM"] is not None for r in dm if not r["USUBJID"].startswith("S-"))
    changes = manifest["adaptations"][0]["changes"]
    assert changes == {"dm.ARM": 5, "dm.ARMCD": 5, "dm.ACTARM": 5, "dm.ACTARMCD": 5}


def test_labels_survive_adaptation(ref: Path, manifest: dict) -> None:
    schema = pq.read_schema(ref / "adapted" / "sdtm" / "dm.parquet")
    assert schema.field("ARM").metadata[b"label"] == b"Description of Planned Arm"
    assert schema.metadata[b"dataset_label"] == b"synthetic"


def test_ra02_cascades_only_screen_failure_labels(ref: Path, manifest: dict) -> None:
    adsl = {r["USUBJID"]: r for r in _read(ref, "adam", "adsl").to_pylist()}
    assert adsl["S-00"]["TRT01P"] is None and adsl["S-00"]["TRT01A"] is None and adsl["S-00"]["ARM"] is None
    assert adsl["X-00"]["TRT01P"] == "Xanomeline High Dose" and adsl["X-00"]["TRT01A"] == "Xanomeline Low Dose"
    advs = _read(ref, "adam", "advs").to_pylist()
    assert [r["TRTA"] for r in advs] == [None, None, "Placebo"]
    assert manifest["adaptations"][1]["changes"] == {"adsl.ARM": 5, "adsl.TRT01P": 5, "adsl.TRT01A": 5,
                                                     "advs.TRTA": 1}


def test_ra03_drops_only_itt_and_safety(ref: Path, manifest: dict) -> None:
    assert [r["QNAM"] for r in _read(ref, "sdtm", "suppdm").to_pylist()] == ["COMPLT8"]
    assert manifest["adaptations"][2]["changes"] == {"suppdm.rows_removed": 3}


def test_collected_data_untouched(ref: Path, manifest: dict) -> None:
    assert _read(ref, "sdtm", "ae").equals(pq.read_table(ref / "full" / "sdtm" / "ae.parquet"))


def test_allocation_is_proportional_and_covers_all_strata() -> None:
    strata = {("A", "A"): list("x" * 86), ("H", "L"): list("x" * 12), ("H", "H"): list("x" * 72),
              ("L", "L"): list("x" * 84), ("S", "S"): list("x" * 52)}
    # the real reference shape: 306 subjects -> 80
    assert ar.allocate(strata, 80) == {("A", "A"): 22, ("H", "L"): 3, ("H", "H"): 19, ("L", "L"): 22, ("S", "S"): 14}


def test_pool_is_deterministic_and_subsets_every_dataset(ref: Path) -> None:
    dm = pq.read_table(ref / "full" / "sdtm" / "dm.parquet")
    a, info = ar.draw_pool(dm, size=20)
    b, _ = ar.draw_pool(dm, size=20)
    assert a == b and len(a) == 20
    drawn = {(s["planned"], s["actual"]): s["drawn"] for s in info["strata"]}
    assert drawn[("Scrnfail", "Scrnfail")] >= 1 and drawn[("Xan_Hi", "Xan_Lo")] >= 1
    assert ar.draw_pool(dm, seed=1, size=20)[0] != a  # the seed matters


def test_pool_written_with_manifest(ref: Path, manifest: dict) -> None:
    pool_dm = pq.read_table(ref / "pool80" / "sdtm" / "dm.parquet")
    assert pool_dm.num_rows == manifest["pool"]["size"] == 50  # synthetic set is smaller than 80
    m = json.loads((ref / "pool80" / "MANIFEST.json").read_text(encoding="utf-8"))
    assert m["diff_ignore_columns"] == ["EPOCH"] and m["pool"]["seed"] == ar.SEED


def test_stdout_is_values_free(ref: Path, capsys) -> None:
    assert ar.main([]) == 0
    out = capsys.readouterr().out
    assert "P-00" not in out and "S-00" not in out and "HEADACHE" not in out
    assert "subjects" not in json.loads(out)["pool"]


def test_empty_pool_datasets_are_omitted(ref: Path) -> None:
    pq.write_table(_table({"USUBJID": ["NOT-IN-POOL"], "QNAM": ["ENTCRIT"]}), ref / "full" / "sdtm" / "suppds.parquet")
    m = ar.run(ref)
    assert m["pool_omitted_empty"] == ["suppds"]
    assert not (ref / "pool80" / "sdtm" / "suppds.parquet").exists()
    assert (ref / "adapted" / "sdtm" / "suppds.parquet").exists()  # still in the full adapted set


def test_test_pool_is_disjoint_and_stratified(ref: Path) -> None:
    """P3 U2: the test pool excludes the dev pool and keeps every stratum it can."""
    dm = pq.read_table(ref / "full" / "sdtm" / "dm.parquet")
    dev, _ = ar.draw_pool(dm, size=20)
    test, info = ar.draw_pool(dm, ar.TEST_SEED, 20, frozenset(dev))
    assert len(test) == 20 and not set(test) & set(dev)
    assert sum(s["available"] for s in info["strata"]) == 50 - 20
    assert ar.draw_pool(dm, ar.TEST_SEED, 20, frozenset(dev))[0] == test


def test_run_writes_both_pools(ref: Path, manifest: dict) -> None:
    t = json.loads((ref / "test80" / "MANIFEST.json").read_text(encoding="utf-8"))
    assert t["pool"]["seed"] == ar.TEST_SEED
    assert not set(t["pool"]["subjects"]) & set(manifest["pool"]["subjects"])
    assert "subjects" not in json.dumps(ar.summary(manifest)["test_pool"])
