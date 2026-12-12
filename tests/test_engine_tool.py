"""Tests for tools.engine (yamaa wrapper)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from tools import engine
from tools.check_no_local_paths import build_patterns, machine_identifiers, scan_text

FIXTURES = Path(__file__).parent / "fixtures" / "engine_tool"
PINNED_YAMAA = "0.9.0"


@pytest.fixture
def workdir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Copy fixtures to a temp dir and run from there (outputs land there, not in the repo)."""
    for f in FIXTURES.iterdir():
        shutil.copy(f, tmp_path / f.name)
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _no_local_paths(obj: object) -> None:
    text = json.dumps(obj, default=str)
    assert scan_text(text, "result", build_patterns(machine_identifiers())) == []


# --------------------------------------------------------------------------- info
def test_engine_info_has_exact_keys_and_pinned_version() -> None:
    info = engine.engine_info()
    assert tuple(info) == engine.INFO_KEYS
    assert info["version"] == PINNED_YAMAA
    _no_local_paths(info)


def test_parity_and_record_keys_are_disjoint() -> None:
    assert not set(engine.PARITY_KEYS) & set(engine.RECORD_ONLY_KEYS)


# --------------------------------------------------------------------------- scrub
def test_scrub_makes_root_paths_relative(tmp_path: Path) -> None:
    inside = str(tmp_path / "sub" / "x.yaml")
    assert engine.scrub({"p": inside}, root=tmp_path) == {"p": "sub/x.yaml"}


def test_scrub_redacts_foreign_absolute_paths(tmp_path: Path) -> None:
    foreign = "Q" + ":" + "\\" + "elsewhere\\x.csv"
    assert engine.scrub([foreign, "plain"], root=tmp_path) == [engine.REDACTED, "plain"]


# --------------------------------------------------------------------------- commands
def test_selftest_succeeds_and_writes_json(workdir: Path) -> None:
    out = workdir / "info.json"
    assert engine.main(["selftest", "--out", str(out)]) == 0
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["status"] == "succeeded"
    assert data["cases"] and all(c["status"] == "succeeded" for c in data["cases"])
    assert data["engine"]["version"] == PINNED_YAMAA
    _no_local_paths(data)


def test_check_good_spec(workdir: Path) -> None:
    res = engine.cmd_check(Path("good.yaml"))
    assert res["status"] == "succeeded" and engine.exit_code(res) == 0
    assert res["spec"] == "good.yaml"


def test_run_good_spec_and_save(workdir: Path) -> None:
    res = engine.cmd_run(Path("good.yaml"), save=True)
    assert engine.exit_code(res) == 0
    assert res["output"] == {"rows": 2, "columns": ["STUDYID", "USUBJID", "AGE"]}
    assert (workdir / "adsl.csv").is_file()
    _no_local_paths(engine.scrub(res))
    assert [Path(p).name for p in engine.scrub(res)["saved"]] == ["adsl.csv"]


def test_run_bad_spec_reports_unknown_field(workdir: Path) -> None:
    res = engine.cmd_run(Path("bad.yaml"), save=False)
    assert engine.exit_code(res) == 1
    assert {i["condition"] for i in res["issues"]} == {"unknown_field"}
    _no_local_paths(engine.scrub(res))


def test_run_with_absolute_spec_path_is_scrubbed(workdir: Path) -> None:
    res = engine.scrub(engine.cmd_run(workdir / "bad.yaml", save=False))
    assert res["spec"] == "bad.yaml"
    assert all(i.get("file") in (None, "bad.yaml") for i in res["issues"])


def test_cli_exit_code_on_failure(workdir: Path) -> None:
    assert engine.main(["run", "bad.yaml"]) == 1
