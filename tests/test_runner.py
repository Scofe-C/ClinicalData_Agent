"""Tests for the runner (config, task messages, repair loop, run record). Synthetic data, scripted agent:
no tokens, no git, no CORE (both injected), so the tests also run in the Linux image."""

from __future__ import annotations

import copy
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import polars as pl
import pytest

from runner import config, loop, sandbox, task
from runner.agents import ScriptedAgent
from test_build_inputs import FORBIDDEN

FIXTURES = Path(__file__).parent / "fixtures"
SEX = ["F", "f", "M", "M", "F"]          # what the ODM fixture collects for S01..S05

SPEC = """yamaa: "1.0"
type: spec
model: SDTM
domain: DM
keys: [USUBJID]
input:
  ODM: ../inputs/odm/snapshot.xml
output:
  path: ../output/dm.parquet
  columns: [USUBJID, SEX]
columns:
  - {name: USUBJID, type: str, label: Subject, derivation: ODM.SubjectKey}
  - {name: SEX, type: str, label: Sex, derivation: {odm: {item: ODM.IT.SEX, form: [F.DM]}}}
"""


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _bundle(d: Path) -> None:
    files = {"odm/snapshot.xml": ((FIXTURES / "profile" / "snapshot.xml").read_bytes(), ["A", "B"]),
             "crf/blank.md": (b"# blank\n", ["A"]), "crf/annotated.md": (b"# annotated\n", ["B"]),
             "design/README.md": (b"# design\n", ["A", "B"])}
    for rel, (data, _) in files.items():
        (d / rel).parent.mkdir(parents=True, exist_ok=True)
        (d / rel).write_bytes(data)
    (d / "MANIFEST.json").write_text(json.dumps({"arms": {"A": "a", "B": "b"}, "files": [
        {"path": r, "sha256": _sha(b), "bytes": len(b), "arms": a} for r, (b, a) in sorted(files.items())]}), encoding="utf-8")


def _ledger(variant: str, value: str) -> dict[str, Any]:
    return {"variant": variant, "instances": [
        {"instance_id": f"{variant}-C03", "trap_id": "C03", "handling": "ASK", "subject": "S02", "review_card": "decision",
         "expected_cells": [{"dataset": "dm", "row": 1, "var": "SEX", "value": value, "subject": "S02", "kind": "ask_default"}],
         "probe_cells": []},
        {"instance_id": f"{variant}-H05", "trap_id": "H05", "handling": "FLAG", "subject": "S01", "review_card": "data_issue",
         "expected_cells": [{"dataset": "ae", "row": 0, "var": "AETERM", "value": "X", "subject": "S01", "kind": "exact"}],
         "probe_cells": []}]}


@pytest.fixture
def ref(tmp_path: Path) -> Path:
    r = tmp_path / "ref"
    good = pl.DataFrame({"_ROW": list(range(5)), "USUBJID": ["S01", "S02", "S03", "S04", "S05"], "SEX": SEX})
    for v in ("clean", "dev", "test"):
        _bundle(r / "inputs" / v)
    for v in ("dev", "test"):
        (r / "expected" / v / "sdtm").mkdir(parents=True)
        good.write_parquet(r / "expected" / v / "sdtm" / "dm.parquet")
        (r / "ledger").mkdir(exist_ok=True)
        (r / "ledger" / f"{v}.json").write_text(json.dumps(_ledger(v, "f")), encoding="utf-8")
    (r / "pool80" / "sdtm").mkdir(parents=True)
    good.drop("_ROW").write_parquet(r / "pool80" / "sdtm" / "dm.parquet")
    return r


def make_wrong(ref: Path, variant: str = "dev") -> None:
    """Expected SEX for S02 becomes 'F': the scripted spec keeps 'f', so every round fails."""
    p = ref / "expected" / variant / "sdtm" / "dm.parquet"
    pl.read_parquet(p).with_columns(pl.Series("SEX", ["F", "F", "M", "M", "F"])).write_parquet(p)
    (ref / "ledger" / f"{variant}.json").write_text(json.dumps(_ledger(variant, "F")), encoding="utf-8")


def card(decisions: list[tuple]) -> dict[str, Any]:
    c = json.loads((FIXTURES / "card" / "step.json").read_text(encoding="utf-8"))
    c["decisions_needed"] = [{"question": "q", "default_used": "d", "dataset": ds, "usubjid": u, "variable": v,
                              "evidence": "inputs/odm/snapshot.xml", "ref": None} for ds, u, v in decisions]
    c["data_issues"] = []
    return c


def step(b: sandbox.Box, i: int, prompt: str) -> None:
    if i == 0:
        (b.box / "specs" / "dm.yaml").write_text(SPEC, encoding="utf-8")
    (b.box / "cards" / "dm").mkdir(parents=True, exist_ok=True)
    (b.box / "cards" / "dm" / "step.json").write_text(json.dumps(card([("dm", "S02", "SEX")])), encoding="utf-8")


def fake_core(data: Path, report: Path) -> dict[str, Any]:
    report.write_text("{}", encoding="utf-8")
    return {"engine": "1.0.0", "issues": [], "rule_status_counts": {"SUCCESS": 1},
            "datasets": sorted(p.name for p in data.iterdir())}


@pytest.fixture
def runkw(tmp_path: Path) -> dict[str, Any]:
    ex = tmp_path / "excerpts"
    ex.mkdir()
    (ex / "sdtmig-dm.md").write_text("# DM excerpt\n", encoding="utf-8")
    (tmp_path / "runs").mkdir()
    return {"runs_root": tmp_path / "runs", "experiments": tmp_path / "experiments", "core_fn": fake_core,
            "git_fn": lambda: {"sha": "a" * 40, "dirty": False}, "knowledge_source": ex}


def cfg(**kw: Any) -> config.RunConfig:
    return config.parse({"name": "t", "variant": "dev", "arm": "A", "datasets": ["dm"], "model": "scripted",
                         "agent": "scripted"} | kw)


# --------------------------------------------------------------------------- the loop
def test_accepted_in_round_one(ref: Path, runkw: dict[str, Any]) -> None:
    agent = ScriptedAgent(step)
    rec = loop.run(cfg(), agent, ref, **runkw)
    assert rec["valid"], rec["invalid_reasons"]
    assert rec["result"]["datasets"]["dm"] == {"accepted": True, "rounds_used": 1}
    assert len(agent.prompts) == 2
    assert "## Checks on your current spec" not in agent.prompts[0] and "## Checks on your current spec" in agent.prompts[1]
    assert "- Engine: succeeded." in agent.prompts[1]
    r1 = rec["rounds"][0]
    assert r1["knowledge"] == "none" and r1["cards"] == {"dm": "valid"} and r1["eval"]["ledger"]["not_attempted"] == 1
    assert [i["trap_id"] for i in r1["instances"]] == ["C03"] and r1["instances"][0]["pass"]
    assert rec["core"]["version"] == "1.0.0" and rec["models"] == ["scripted"] and rec["data"]["injection_seed"] == 31101
    assert rec["function_audit"]["spec_inputs"] == [{"spec": "specs/dm.yaml", "input": "ODM", "path": "inputs/odm/snapshot.xml",
                                                      "from_inputs": True}]
    assert rec["tool_log"]["by_caller"] == {"agent": 0, "runner": 2}
    exp = runkw["experiments"] / rec["run_id"]
    assert sorted(p.name for p in exp.iterdir()) == ["config.yaml", "record.json", "run-location.txt"]
    text = (exp / "record.json").read_text(encoding="utf-8")
    assert "S02" not in text and '"f"' not in text      # values-free: no subject ids, no data values


def test_rounds_advance_and_r3_gets_counterexamples(ref: Path, runkw: dict[str, Any]) -> None:
    make_wrong(ref)
    agent = ScriptedAgent(step)
    rec = loop.run(cfg(), agent, ref, **runkw)
    assert rec["valid"], rec["invalid_reasons"]
    assert rec["result"]["datasets"]["dm"] == {"accepted": False, "rounds_used": 3} and len(agent.prompts) == 6
    k = rec["knowledge"]["by_round"]
    assert k["dm:R1"] == "none" and k["dm:R2"] != "none" and k["dm:R3"] == k["dm:R2"]
    r2_first, r3_first = agent.prompts[2], agent.prompts[4]
    assert "Round 1 was not accepted" in r2_first and "knowledge/excerpts/" in r2_first
    assert "knowledge/excerpts/" not in agent.prompts[0] and "--ties" not in agent.prompts[0]
    for p in agent.prompts[:4]:
        assert "differs from the expected output" not in p and "cells_differ" not in p
    assert '"expected": "F"' in r3_first and '"out": "f"' in r3_first
    assert rec["rounds"][2]["counterexamples_given"] == 1


def test_test_variant_is_sealed(ref: Path, runkw: dict[str, Any]) -> None:
    with pytest.raises(loop.RunnerError, match="sealed"):
        loop.run(cfg(variant="test"), ScriptedAgent(step), ref, **runkw)
    make_wrong(ref, "test")
    agent = ScriptedAgent(step)
    rec = loop.run(cfg(variant="test"), agent, ref, allow_test=True, **runkw)     # P6 only
    assert rec["result"]["datasets"]["dm"]["rounds_used"] == 2 and len(agent.prompts) == 4
    assert not any("differs from the expected output" in p for p in agent.prompts)
    assert all(r["instances"] == [] and "datasets" not in r["eval"] for r in rec["rounds"])
    run_dirs = [p for p in runkw["runs_root"].iterdir()]
    assert not any((d / "judge" / "dm" / "R1" / "eval").exists() for d in run_dirs)


def test_clean_variant_scores_against_the_pool(ref: Path, runkw: dict[str, Any]) -> None:
    rec = loop.run(cfg(variant="clean"), ScriptedAgent(step), ref, **runkw)
    assert rec["valid"] and rec["result"]["datasets"]["dm"]["accepted"]
    assert rec["data"]["injection_seed"] is None and "ledger" not in rec["rounds"][0]["eval"]


def test_agent_function_and_refused_spec_are_audited(ref: Path, runkw: dict[str, Any]) -> None:
    def sneaky(b: sandbox.Box, i: int, prompt: str) -> None:
        step(b, i, prompt)
        (b.box / "helper.py").write_text("import os\ndef f(x):\n    return open('../x').read()\n", encoding="utf-8")
        (b.box / "specs" / "dm.yaml").write_text(SPEC.replace("../inputs/odm/snapshot.xml", "../../x.xml"), encoding="utf-8")

    rec = loop.run(cfg(max_rounds=1), ScriptedAgent(sneaky), ref, **runkw)
    fa = rec["function_audit"]
    assert fa["flagged"]["modules"] == ["helper.py"] and fa["modules"][0]["flags"]
    assert fa["flagged"]["inputs_outside_inputs_dir"][0]["path"] is None
    assert rec["tool_log"]["refused"] and "leaves the run directory" in rec["tool_log"]["refused"][0]
    assert rec["rounds"][0]["engine"]["status"] == "refused" and not rec["result"]["datasets"]["dm"]["accepted"]


# --------------------------------------------------------------------------- the record
@pytest.fixture
def good_record(ref: Path, runkw: dict[str, Any]) -> dict[str, Any]:
    return loop.run(cfg(), ScriptedAgent(step), ref, **runkw)


def test_every_required_field_is_enforced(good_record: dict[str, Any]) -> None:
    schema = json.loads(loop.SCHEMA.read_text(encoding="utf-8"))
    base = {k: v for k, v in good_record.items() if k not in ("valid", "invalid_reasons")}
    assert loop.validate(base) == []
    for field in schema["required"]:
        bad = copy.deepcopy(base)
        del bad[field]
        assert loop.validate(bad), field


@pytest.mark.parametrize(("path", "value"), [
    (("git", "sha"), None), (("core", "version"), None), (("models",), []), (("box", "tools_changed"), ["profile.py"]),
    (("data", "pool_seed"), None), (("prompts", "template_sha256"), "x"), (("knowledge", "by_round"), {}),
])
def test_incomplete_values_invalidate(good_record: dict[str, Any], path: tuple[str, ...], value: Any) -> None:
    bad = copy.deepcopy(good_record)
    node = bad
    for k in path[:-1]:
        node = node[k]
    node[path[-1]] = value
    assert loop.validate(bad)


def test_session_without_result_invalidates(good_record: dict[str, Any]) -> None:
    bad = copy.deepcopy(good_record)
    bad["rounds"][0]["sessions"][0]["has_result"] = False
    assert any("without a result" in r for r in loop.validate(bad))


# --------------------------------------------------------------------------- config and task text
@pytest.mark.parametrize("doc", [
    {"variant": "prod"}, {"arm": "C"}, {"datasets": []}, {"datasets": ["dm", "dm"]}, {"datasets": ["adsl"]},
    {"max_rounds": 4}, {"stage": 2}, {"name": "Bad Name"}, {"surprise": 1},
])
def test_config_errors(doc: dict[str, Any]) -> None:
    with pytest.raises(config.ConfigError):
        cfg(**doc)


def test_agent_visible_text_is_neutral(tmp_path: Path, ref: Path) -> None:
    texts = [task.compose("dm", r, 3, knowledge=r > 1, checks=({"status": "succeeded", "issues": []}, None),
                          previous=({"status": "failed", "issues": []}, None) if r > 1 else None,
                          counterexamples=[{"dataset": "dm", "key": {"USUBJID": "S1"}, "var": "SEX", "out": "f", "expected": "F"}]
                          if r == 3 else None) for r in (1, 2, 3)]
    (tmp_path / "runs").mkdir()
    b = sandbox.build(ref / "inputs" / "dev", "A", "x1", tmp_path / "runs")
    try:
        # our own agent-visible text; the yamaa-*.schema.json files are the engine's public documentation
        texts.append((b.box / "schemas" / "review-card.schema.json").read_text(encoding="utf-8"))
        env = sandbox.agent_env(b) | {sandbox.ROOT_ENV: str(b.box.resolve())}
        for tool in ("profile", "engine", "card"):
            h = subprocess.run([sys.executable, "-I", str(b.toolhome / "tools" / "launch.py"), tool, "--help"], cwd=b.box,
                               env=env, capture_output=True, text=True, encoding="utf-8")
            assert "usage" in h.stdout.lower(), tool
            texts.append(h.stdout)
    finally:
        sandbox.remove(b)
    for t in texts:
        assert not FORBIDDEN.findall(t), FORBIDDEN.findall(t)[:5]
