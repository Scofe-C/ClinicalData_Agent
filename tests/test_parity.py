"""Tests for tools.parity."""

from __future__ import annotations

import copy
import datetime as dt
import json
import shutil
from pathlib import Path

import pytest

from tools import parity

FIXTURES = Path(__file__).parent / "fixtures" / "engine_tool"


@pytest.fixture
def probe_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "probes"
    shutil.copytree(FIXTURES, root)
    monkeypatch.chdir(tmp_path)
    return Path("probes")


@pytest.fixture
def collected(probe_root: Path) -> dict:
    return parity.collect("test", [probe_root])


# --------------------------------------------------------------------------- canonical form
@pytest.mark.parametrize(
    ("a", "b"),
    [(1, 1.0), (1, "1"), (True, 1), (dt.date(2024, 1, 2), "2024-01-02"), (None, "")],
)
def test_tag_distinguishes_types(a, b) -> None:
    assert parity._tag(a) != parity._tag(b)


def test_float_tag_is_exact() -> None:
    assert parity._tag(68 * 2.54) == ["float", repr(68 * 2.54)]
    assert parity._tag(0.1 + 0.2) != parity._tag(0.3)


# --------------------------------------------------------------------------- collect
def test_collect_records_success_and_failure(collected: dict) -> None:
    res = collected["results"]
    assert set(res) == {"probes/good.yaml", "probes/bad.yaml"}
    good, bad = res["probes/good.yaml"], res["probes/bad.yaml"]
    assert good["status"] == "succeeded" and good["output"]["rows"] == 2
    assert bad["status"] == "failed" and "output" not in bad
    assert [i["condition"] for i in bad["issues"]] == ["unknown_field"]
    assert collected["selftest"]["status"] == "succeeded"


def test_collect_is_deterministic(probe_root: Path, collected: dict) -> None:
    assert parity.collect("test", [probe_root]) == collected


def test_digest_changes_with_data(probe_root: Path, collected: dict) -> None:
    csv = probe_root / "dm.csv"
    csv.write_text(csv.read_text(encoding="utf-8").replace("34", "35"), encoding="utf-8")
    again = parity.collect("test", [probe_root])
    key = "probes/good.yaml"
    assert again["results"][key]["output"]["sha256"] != collected["results"][key]["output"]["sha256"]


def test_parity_skip_marker(probe_root: Path) -> None:
    bad = probe_root / "bad.yaml"
    bad.write_text("# parity: skip needs its project\n" + bad.read_text(encoding="utf-8"), encoding="utf-8")
    assert set(parity.collect("t", [probe_root])["results"]) == {"probes/good.yaml"}


def test_non_yamaa_yaml_is_ignored(probe_root: Path) -> None:
    (probe_root / "notes.yaml").write_text("just: data\n", encoding="utf-8")
    assert all(not k.endswith("notes.yaml") for k in parity.collect("t", [probe_root])["results"])


# --------------------------------------------------------------------------- compare
def test_compare_identical_is_clean(collected: dict) -> None:
    assert parity.compare(collected, copy.deepcopy(collected)) == []


def test_compare_ignores_platform_fields(collected: dict) -> None:
    other = copy.deepcopy(collected)
    other["engine"].update(platform="linux-x86_64", host_version="3.12.99")
    other["label"] = "linux"
    assert parity.compare(collected, other) == []


def test_compare_flags_engine_version(collected: dict) -> None:
    other = copy.deepcopy(collected)
    other["engine"]["version"] = "9.9.9"
    assert parity.compare(collected, other) == ["engine.version: '0.9.0' != '9.9.9'"]


def test_compare_flags_output_and_missing(collected: dict) -> None:
    other = copy.deepcopy(collected)
    other["results"]["probes/good.yaml"]["output"]["sha256"] = "0" * 64
    del other["results"]["probes/bad.yaml"]
    diffs = parity.compare(collected, other)
    assert "only in A: probes/bad.yaml" in diffs
    assert "probes/good.yaml: differs in ['output']" in diffs


def test_cli_collect_and_compare(probe_root: Path, tmp_path: Path) -> None:
    a, b = tmp_path / "a.json", tmp_path / "b.json"
    for label, out in (("x", a), ("y", b)):
        assert parity.main(["collect", "--label", label, "--out", str(out), "--root", str(probe_root)]) == 0
    assert json.loads(a.read_text(encoding="utf-8"))["label"] == "x"
    assert parity.main(["compare", str(a), str(b)]) == 0
