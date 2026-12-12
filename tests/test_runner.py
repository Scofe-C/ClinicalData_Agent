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

from runner import audit, config, loop, sandbox, task
from runner.agents import ScriptedAgent
from test_build_inputs import FORBIDDEN
from tools import precheck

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
            "git_fn": lambda: {"sha": "a" * 40, "dirty": False}, "knowledge_source": ex,
            "core_version_fn": lambda: "1.0.0"}


def cfg(**kw: Any) -> config.RunConfig:
    return config.parse({"name": "t", "variant": "dev", "arm": "A", "datasets": ["dm"], "model": "scripted",
                         "agent": "scripted"} | kw)


# --------------------------------------------------------------------------- the loop
def test_accepted_in_round_one(ref: Path, runkw: dict[str, Any]) -> None:
    agent = ScriptedAgent(step)
    rec = loop.run(cfg(), agent, ref, **runkw)
    assert rec["valid"], rec["invalid_reasons"]
    assert rec["result"]["datasets"]["dm"] == {"accepted": True, "rounds_used": 1, "r2_condition": "knowledge"}
    assert len(agent.prompts) == 2
    assert "## Checks on your current spec" not in agent.prompts[0] and "## Checks on your current spec" in agent.prompts[1]
    assert "- Engine: succeeded." in agent.prompts[1]
    r1 = rec["rounds"][0]
    assert r1["knowledge"] == "none" and r1["cards"] == {"dm": "valid"} and r1["eval"]["ledger"]["not_attempted"] == 1
    assert [i["trap_id"] for i in r1["instances"]] == ["C03"] and r1["instances"][0]["pass"]
    assert rec["core"]["version"] == "1.0.0" and rec["models"] == ["scripted"] and rec["data"]["injection_seed"] == 31101
    assert rec["function_audit"]["spec_inputs"] == [{"spec": "specs/dm.yaml", "input": "ODM", "path": "inputs/odm/snapshot.xml",
                                                      "from_inputs": True, "produced_by_spec": None}]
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
    assert rec["result"]["datasets"]["dm"] == {"accepted": False, "rounds_used": 3, "r2_condition": "knowledge"}
    assert len(agent.prompts) == 6
    k = rec["knowledge"]["by_round"]
    assert k["dm:R1"] == "none" and k["dm:R2"] != "none" and k["dm:R3"] == k["dm:R2"]
    r2_first, r3_first = agent.prompts[2], agent.prompts[4]
    assert "Round 1 was not accepted" in r2_first and "knowledge/excerpts/" in r2_first
    assert "knowledge/excerpts/" not in agent.prompts[0] and "--ties" not in agent.prompts[0]
    for p in agent.prompts[:4]:
        assert "differs from the expected output" not in p and "cells_differ" not in p
    assert '"expected": "F"' in r3_first and '"out": "f"' in r3_first
    assert rec["rounds"][2]["counterexamples_given"] == 1


def test_knowledge_lookup_opens_round_two(ref: Path, runkw: dict[str, Any]) -> None:
    make_wrong(ref)

    def lookup_step(b: sandbox.Box, i: int, prompt: str) -> None:
        assert (b.box / "knowledge" / "excerpts").is_dir()      # the layer is in place before the lookup runs
        (b.box / "knowledge" / "notes").mkdir(parents=True, exist_ok=True)
        (b.box / "knowledge" / "notes" / "dm.md").write_text("- topic: quote (source)\n", encoding="utf-8")

    mapper, lookup = ScriptedAgent(step), ScriptedAgent(lookup_step)
    rec = loop.run(cfg(max_rounds=2, lookup_prompt="agent/prompts/knowledge-lookup.v1.md"), mapper, ref,
                   lookup_agent=lookup, **runkw)
    assert rec["valid"], rec["invalid_reasons"]
    assert lookup.prompts == ["Dataset: DM. Write `knowledge/notes/dm.md` as your instructions describe, then stop.\n"]
    assert "knowledge/notes/dm.md" in mapper.prompts[2] and "knowledge/notes" not in mapper.prompts[0]
    r2 = rec["rounds"][1]["sessions"]
    assert [s["role"] for s in r2] == ["lookup", "mapper", "mapper"] and r2[0]["notes_written"]
    assert rec["prompts"]["lookup_prompt_sha256"] and [s["role"] for s in rec["prompts"]["sessions"]].count("lookup") == 1
    with pytest.raises(loop.RunnerError, match="lookup"):
        loop.run(cfg(lookup_prompt="agent/prompts/knowledge-lookup.v1.md"), mapper, ref, **runkw)


def test_test_variant_is_sealed(ref: Path, runkw: dict[str, Any]) -> None:
    with pytest.raises(loop.RunnerError, match="sealed"):
        loop.run(cfg(variant="test"), ScriptedAgent(step), ref, **runkw)
    make_wrong(ref, "test")
    agent = ScriptedAgent(step)
    rec = loop.run(cfg(variant="test"), agent, ref, allow_test=True, **runkw)     # P6 only
    assert rec["result"]["datasets"]["dm"]["rounds_used"] == 2 and len(agent.prompts) == 4
    assert not any("differs from the expected output" in p for p in agent.prompts)
    assert all(r["instances"] == [] for r in rec["rounds"])
    for r in rec["rounds"]:      # counts only: numbers, no column names
        assert all(isinstance(v, int) or v is None for s in r["eval"]["datasets"].values() for v in s.values())
        assert r["eval"]["datasets"]["dm"]["cells_total"] == 10
    run_dirs = [p for p in runkw["runs_root"].iterdir()]
    assert not any((d / "judge" / "dm" / "R1" / "eval").exists() for d in run_dirs)


def test_engine_made_intermediates_are_not_flagged(ref: Path, runkw: dict[str, Any]) -> None:
    def chained(b: sandbox.Box, i: int, prompt: str) -> None:
        step(b, i, prompt)
        (b.box / "specs" / "rec.yaml").write_text(SPEC.replace("domain: DM", "domain: XR")
                                                  .replace("../output/dm.parquet", "../output/rec.parquet"), encoding="utf-8")
        (b.box / "specs" / "dm.yaml").write_text(SPEC.replace("ODM: ../inputs/odm/snapshot.xml",
                                                              "ODM: ../inputs/odm/snapshot.xml\n  REC: ../output/rec.parquet"),
                                                 encoding="utf-8")

    fa = loop.run(cfg(max_rounds=1), ScriptedAgent(chained), ref, **runkw)["function_audit"]
    assert fa["flagged"]["inputs_outside_inputs_dir"] == []
    assert [(i["path"], i["produced_by_spec"]) for i in fa["intermediate_inputs"]] == [("output/rec.parquet", "specs/rec.yaml")]


def test_core_version_is_recorded_when_no_output_exists(ref: Path, runkw: dict[str, Any]) -> None:
    rec = loop.run(cfg(max_rounds=1), ScriptedAgent(lambda b, i, p: None), ref, **runkw)   # writes nothing
    assert rec["valid"], rec["invalid_reasons"]
    assert rec["core"] == {"version": "1.0.0", "versions_seen": []} and rec["rounds"][0]["engine"]["status"] == "missing"
    rec = loop.run(cfg(max_rounds=1), ScriptedAgent(step), ref, **(runkw | {"core_version_fn": lambda: None}))
    assert not rec["valid"] and any(r.startswith("core/version") for r in rec["invalid_reasons"])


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


def test_transcript_findings_invalidate(good_record: dict[str, Any]) -> None:
    assert good_record["transcript_audit"]["findings"] == [] and good_record["valid"]
    bad = copy.deepcopy(good_record)
    bad["transcript_audit"]["findings"] = [{"tool": "Read", "id": "t1", "why": ["path outside the box"]}]
    assert any("transcript audit: 1 finding" in r for r in loop.validate(bad))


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
    texts = [(loop.REPO / "agent" / "prompts" / n).read_text(encoding="utf-8")
             for n in ("sdtm-mapper.v1.md", "knowledge-lookup.v1.md", "task-stage1.v1.md", "adam-deriver.v1.md",
                       "task-stage2.v1.md", "task-stage2.v2.md", "task-stage2.v3.md", "task-stage2.v4.md", "task-stage2.v5.md",
                       "task-stage1.v2.md", "task-stage1.v3.md")] + [task.lookup("dm"), task.PRECHECK]
    texts += [task.compose("adsl", 1, 3, knowledge=False, checks=({"status": "succeeded", "issues": []}, None), previous=None,
                           counterexamples=None, template=loop.REPO / "agent" / "prompts" / "task-stage2.v1.md",
                           conformance="ADaM checks")]
    texts += [task.compose("dm", r, 3, knowledge=r > 1, checks=({"status": "succeeded", "issues": []}, None),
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


# --------------------------------------------------------------------------- harness v2
def test_resume_session_keeps_one_session_per_round(ref: Path, runkw: dict[str, Any]) -> None:
    make_wrong(ref)
    agent = ScriptedAgent(step)
    rec = loop.run(cfg(max_rounds=2, resume_session=True, task_template="agent/prompts/task-stage1.v2.md"), agent, ref, **runkw)
    calls = agent.calls
    assert [c["resume"] for c in calls] == [False, True, False, True]
    assert calls[0]["session_id"] == calls[1]["session_id"] != calls[2]["session_id"] == calls[3]["session_id"]
    assert [s["resumed"] for r in rec["rounds"] for s in r["sessions"]] == [False, True, False, True]
    assert rec["config"]["resume_session"] is True and "ctool schema" in agent.prompts[0]
    first = sandbox.claude_argv("p", "sonnet", 1.0, None, "abc", resume=False)
    again = sandbox.claude_argv("p", "sonnet", 1.0, None, "abc", resume=True)
    assert "--no-session-persistence" not in first + again
    assert first[first.index("--session-id") + 1] == "abc" and again[again.index("--resume") + 1] == "abc"
    assert "--no-session-persistence" in sandbox.claude_argv("p", "sonnet", 1.0)


def test_trajectory_steps() -> None:
    from runner import trajectory

    events = [
        {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "a", "name": "Read", "input": {"file_path": "schemas/yamaa-spec.schema.json"}},
            {"type": "tool_use", "id": "b", "name": "Bash", "input": {"command": "ctool engine check specs/dm.yaml"}},
            {"type": "tool_use", "id": "c", "name": "Bash", "input": {"command": "cat x"}},
            {"type": "tool_use", "id": "d", "name": "Write", "input": {"file_path": "specs/dm.yaml", "content": "SECRET"}}]}},
        {"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "a", "content": "x" * 100},
            {"type": "tool_result", "tool_use_id": "b", "content": "bad", "is_error": True},
            {"type": "tool_result", "tool_use_id": "c", "content": "denied", "is_error": True},
            {"type": "tool_result", "tool_use_id": "d", "content": "ok"}]}},
        {"type": "result", "permission_denials": [{"tool_use_id": "c"}]},
    ]
    st = trajectory.steps("\n".join(json.dumps(e) for e in events))
    assert [(s["phase"], s["outcome"]) for s in st] == [("read-schema", "ok"), ("engine", "error"), ("other-shell", "denied"),
                                                         ("write", "ok")]
    sm = trajectory.summary(st)
    assert sm["returned_chars_by_phase"]["read-schema"] == 100 and sm["engine_calls"] == 1
    md = trajectory.markdown("t", st)
    assert "SECRET" not in md and "| 2 | engine | Bash |" in md


def test_engine_issue_codes_carry_no_values() -> None:
    from runner import trajectory

    result = "Exit code 1\nINFO tools.engine: run: failed (exit 1)\r\n" + json.dumps({"status": "failed", "issues": [
        {"rule": "NAME-3", "condition": "unknown_field", "message": "DM.NOPE", "context": {"value": "01-701-1015"}},
        {"rule": "CT-7", "condition": "value not in codelist: mild ", "context": {}},
        {"rule": "01-701-1015", "condition": "x"},
        {"rule": "NAME-3", "condition": "unknown_field"}]})
    events = [
        {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "a", "name": "Bash", "input": {"command": "ctool engine run specs/dm.yaml"}},
            {"type": "tool_use", "id": "b", "name": "Bash", "input": {"command": "ctool profile inputs/odm/snapshot.xml"}}]}},
        {"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "a", "content": [{"type": "text", "text": result}], "is_error": True},
            {"type": "tool_result", "tool_use_id": "b", "content": result}]}},
    ]
    st = trajectory.steps("\n".join(json.dumps(e) for e in events))
    sm = trajectory.summary(st)
    assert sm["engine_issue_codes"] == {"NAME-3:unknown_field": 2, "CT-7": 1}
    md = trajectory.markdown("t", st)
    assert "01-701-1015" not in md and "mild" not in md and "NAME-3:unknown_field" in md


def test_schema_tool_in_the_box(ref: Path, tmp_path: Path) -> None:
    (tmp_path / "runs").mkdir()
    b = sandbox.build(ref / "inputs" / "dev", "A", "s1", tmp_path / "runs")
    try:
        _, top, _ = sandbox.run_tool(b, "schema", "spec")
        assert {"domain", "columns", "input", "output"} <= set(top["fields"]) and top["definitions"] > 50
        _, col, _ = sandbox.run_tool(b, "schema", "spec", "column_class")
        assert col["definition"] == "column_class" and "fields" in col
        _, hits, _ = sandbox.run_tool(b, "schema", "spec", "--search", "odm")
        assert hits["definitions"]
        code, card_top, _ = sandbox.run_tool(b, "schema", "card")
        assert code == 0 and "decisions_needed" in card_top["fields"]
        code, missing, _ = sandbox.run_tool(b, "schema", "spec", "no_such_thing")
        assert code == 2 and "not found" in missing["error"]
        assert len(json.dumps(top)) < 20000      # far smaller than the whole schema
    finally:
        sandbox.remove(b)


def test_usage_counts_a_resumed_session_once() -> None:
    def result(sid: str, out: int, cost: float) -> str:
        return json.dumps({"type": "result", "session_id": sid, "total_cost_usd": cost,
                           "modelUsage": {"m": {"inputTokens": 1, "outputTokens": out, "cacheReadInputTokens": 0,
                                                "cacheCreationInputTokens": 0}}})
    # session s: 5 then (resumed) 9 cumulative; session t: 7 on its own
    tokens, cost, models = loop.usage_totals([result("s", 5, 0.2), result("s", 9, 0.3), result("t", 7, 0.1)])
    assert tokens["output"] == 9 + 7 and tokens["input"] == 2 and round(cost, 6) == 0.4 and models == {"m"}



# --------------------------------------------------------------------------- knowledge control (P4a U7)
def test_r2_conditions_are_seeded_and_balanced() -> None:
    c = cfg(datasets=["dm", "ae", "ex", "ds", "sv", "vs"], knowledge_control=True, seed=7)
    a, b = loop.r2_conditions(c), loop.r2_conditions(c)
    assert a == b and sorted(a.values()).count("knowledge") == 3
    assert loop.r2_conditions(cfg(datasets=["dm", "ae"])) == {"dm": "knowledge", "ae": "knowledge"}


def test_knowledge_never_reaches_a_later_task_r1_and_retry_gets_none(ref: Path, runkw: dict[str, Any]) -> None:
    make_wrong(ref)
    seen: list[tuple[str, bool]] = []

    def watch(b: sandbox.Box, i: int, prompt: str) -> None:
        task_line = prompt.splitlines()[0]
        seen.append((task_line + " | " + prompt.splitlines()[2][:8], (b.box / "knowledge").exists()))
        step(b, i, prompt)

    c = cfg(datasets=["dm", "ae"], max_rounds=2, knowledge_control=True, seed=1)
    cond = loop.r2_conditions(c)
    agent = ScriptedAgent(watch)
    rec = loop.run(c, agent, ref, **runkw)
    assert rec["valid"], rec["invalid_reasons"]
    for prompt, (label, has_knowledge) in zip(agent.prompts, seen):
        ds = "dm" if "Task: DM" in prompt else "ae"
        r2 = "Round 2 of" in prompt
        assert has_knowledge == (r2 and cond[ds] == "knowledge"), (label, cond)
        assert ("knowledge/excerpts/" in prompt) == has_knowledge
    assert {d: v["r2_condition"] for d, v in rec["result"]["datasets"].items()} == cond


def test_metrics_from_records(ref: Path, runkw: dict[str, Any]) -> None:
    from eval import metrics

    recs = [loop.run(cfg(arm=arm, max_rounds=1), ScriptedAgent(step), ref, **runkw) for arm in ("A", "B")]
    rows = [r for rec in recs for r in metrics.rows(rec)]
    assert [(r["arm"], r["round"], r["m1_cell_accuracy"], r["m2_trap_pass"], r["m3_ask_card"], r["m5_accepted"]) for r in rows] == [
        ("A", 1, 1.0, 1.0, 1.0, True), ("B", 1, 1.0, 1.0, 1.0, True)]
    s = metrics.summarize(pl.DataFrame(rows))
    assert s["arm_b_minus_a_m1_r1"]["mean"] == 0.0 and s["by_model_arm_r1"]["scripted|A"]["m1_cell_accuracy"]["n"] == 1
    make_wrong(ref)
    rec = loop.run(cfg(max_rounds=2), ScriptedAgent(step), ref, **runkw)
    rr = metrics.rows(rec)
    assert [r["m1_cell_accuracy"] for r in rr] == [0.9, 0.9] and rr[0]["m2_trap_pass"] == 0.0
    s = metrics.summarize(pl.DataFrame(rr))
    assert s["r2_gain_m1"]["knowledge"]["mean"] == 0.0


def test_metrics_registration_is_frozen_with_the_test_ledger() -> None:
    import yaml as _yaml

    from datagen import inject_traps

    m = _yaml.safe_load((loop.REPO / "agent" / "metrics" / "v1.yaml").read_text(encoding="utf-8"))
    assert {"design", "primary_metrics", "comparisons", "integrity"} <= set(m) and m["status"].startswith("exploratory")
    assert set(m["primary_metrics"]) == {"M1_cell_accuracy", "M2_trap_pass", "M3_ask_logged", "M4_flag_logged", "M5_acceptance"}
    assert "agent/metrics/v1.yaml" in inject_traps.LOCK_SOURCES
    if inject_traps.LOCK.is_file():     # docs/ is not in the Linux image
        assert "source agent/metrics/v1.yaml: " in inject_traps.LOCK.read_text(encoding="utf-8")


# --------------------------------------------------------------------------- stage 2 (P4b U6)
ADSL_SPEC = """yamaa: "1.0"
type: spec
model: ADaM
domain: ADSL
keys: [USUBJID]
input:
  DM: ../inputs/sdtm/dm.parquet
base: DM
output:
  path: ../output/adsl.parquet
  columns: [STUDYID, USUBJID, SEX]
columns:
  - {name: STUDYID, type: str, label: Study, derivation: "'S'"}
  - {name: USUBJID, type: str, label: Subject, derivation: DM.USUBJID}
  - {name: SEX, type: str, label: Sex, derivation: DM.SEX}
"""


@pytest.fixture
def ref2(ref: Path) -> Path:
    dm = pl.DataFrame({"USUBJID": ["S01", "S02", "S03", "S04", "S05"], "SEX": SEX})
    d = ref / "inputs-stage2" / "dev"
    (d / "sdtm").mkdir(parents=True)
    dm.write_parquet(d / "sdtm" / "dm.parquet")
    files = {"sdtm/dm.parquet": (d / "sdtm" / "dm.parquet").read_bytes()}
    (d / "MANIFEST.json").write_text(json.dumps({"arms": {"A": "a", "B": "b"}, "files": [
        {"path": r, "sha256": _sha(b), "arms": ["A", "B"]} for r, b in files.items()]}), encoding="utf-8")
    (ref / "expected" / "dev" / "adam").mkdir(parents=True)
    dm.with_columns(STUDYID=pl.lit("S")).write_parquet(ref / "expected" / "dev" / "adam" / "adsl.parquet")
    (ref / "ledger" / "dev-stage2.json").write_text(json.dumps({"variant": "dev", "stage": 2, "carried": [], "instances": [
        {"instance_id": "dev-S2-C15-injected", "trap_id": "C15", "handling": "ASK (stage 2)", "subject": "S02",
         "probe_cells": [{"dataset": "adsl", "key": {"USUBJID": "S02"}, "var": "SEX", "value": "f", "kind": "ask_default"}]},
        {"instance_id": "dev-S2-C16-natural", "trap_id": "C16", "handling": "FIX (D-016)",
         "probe_cells": [{"dataset": "adsl", "key": {"USUBJID": "S01"}, "var": "SEX", "value": "F", "kind": "exact"}]}]}),
        encoding="utf-8")
    return ref


def step2(decisions: list[tuple]) -> Any:
    def f(b: sandbox.Box, i: int, prompt: str) -> None:
        if i == 0:
            (b.box / "specs" / "adsl.yaml").write_text(ADSL_SPEC, encoding="utf-8")
        c = card(decisions) | {"stage": 2, "dataset": "adsl"}
        (b.box / "cards" / "adsl").mkdir(parents=True, exist_ok=True)
        (b.box / "cards" / "adsl" / "step.json").write_text(json.dumps(c), encoding="utf-8")
    return f


def test_stage2_round_uses_adam_checks_and_the_stage2_ledger(ref2: Path, runkw: dict[str, Any]) -> None:
    from tools import adam_checks

    agent = ScriptedAgent(step2([("adsl", "S02", "SEX")]))
    rec = loop.run(cfg(stage=2, datasets=["adsl"], task_template="agent/prompts/task-stage2.v1.md"), agent, ref2, **runkw)
    assert rec["valid"], rec["invalid_reasons"]
    r1 = rec["rounds"][0]
    assert r1["datasets"] == ["adsl"] and r1["accepted"] and r1["cards"] == {"adsl": "valid"}
    assert {i["trap_id"]: i["pass"] for i in r1["instances"]} == {"C15": True, "C16": True}
    assert rec["core"]["version"] == adam_checks.VERSION and r1["core"]["ran"]
    assert "ADAM-047" in r1["core"]["findings"]            # SITEID missing: the ADaM checks really ran on the output
    assert "- Conformance (ADaM checks):" in agent.prompts[1] and "inputs/sdtm/" in agent.prompts[0]


def test_stage2_ask_without_a_decision_entry_fails(ref2: Path, runkw: dict[str, Any]) -> None:
    agent = ScriptedAgent(step2([]))
    rec = loop.run(cfg(stage=2, datasets=["adsl"], max_rounds=1, task_template="agent/prompts/task-stage2.v1.md"),
                   agent, ref2, **runkw)
    inst = {i["trap_id"]: i for i in rec["rounds"][0]["instances"]}
    assert inst["C15"]["card"] == "absent" and inst["C15"]["pass"] is False and inst["C16"]["card"] == "n/a"
    assert not rec["rounds"][0]["accepted"]


def test_stage2_config() -> None:
    assert config.parse({"name": "t", "stage": 2, "variant": "dev", "arm": "A", "datasets": ["adsl"], "model": "m"}).stage == 2
    with pytest.raises(config.ConfigError, match="datasets"):
        config.parse({"name": "t", "stage": 2, "variant": "dev", "arm": "A", "datasets": ["dm"], "model": "m"})
    with pytest.raises(config.ConfigError, match="stage"):
        config.parse({"name": "t", "stage": 3, "variant": "dev", "arm": "A", "datasets": ["dm"], "model": "m"})


def test_stage2_card_matches_variable_and_subject_in_any_dataset() -> None:
    from eval import diff

    s = diff.score_card_adam
    v = {"TRTEDT", "TRTEDTM"}
    assert s("decision", "S02", v, [("decision", "ex", "S02", "TRTEDTM")]) == "exact"        # source dataset named
    assert s("decision", "S02", v, [("data_issue", "adsl", "S02", "TRTEDT")]) == "wrong_section"
    assert s("decision", "S02", v, [("decision", "adsl", None, "TRTEDTM")]) == "partial"     # study-level entry
    assert s("decision", "S02", v, [("decision", "adsl", "S03", "TRTEDTM")]) == "absent"
    assert s("decision", "S02", v, [("decision", "adsl", "S02", "AGE")]) == "absent"


def test_task_ends_when_only_the_card_fails(ref2: Path, runkw: dict[str, Any]) -> None:
    agent = ScriptedAgent(step2([]))
    rec = loop.run(cfg(stage=2, datasets=["adsl"], max_rounds=3, task_template="agent/prompts/task-stage2.v2.md"),
                   agent, ref2, **runkw)
    assert rec["result"]["datasets"]["adsl"] == {"accepted": False, "rounds_used": 1, "r2_condition": "knowledge",
                                                 "stopped": "values_correct_card_failed"}
    assert len(rec["rounds"]) == 1 and len(agent.prompts) == 2


def test_withheld_input_never_reaches_a_run_that_derives_it(tmp_path: Path) -> None:
    d = tmp_path / "bundle"
    files = {"sdtm/dm.parquet": b"dm", "adam/adsl.parquet": b"adsl"}
    for rel, data in files.items():
        (d / rel).parent.mkdir(parents=True, exist_ok=True)
        (d / rel).write_bytes(data)
    (d / "MANIFEST.json").write_text(json.dumps({"arms": {"A": "a"}, "files": [
        {"path": r, "sha256": _sha(b), "arms": ["A"]} | ({"withheld_for": ["adsl"]} if r.startswith("adam/") else {})
        for r, b in files.items()]}), encoding="utf-8")
    seen = {}
    for i, ds in enumerate((["adae", "advs"], ["adsl", "adae"], None)):
        b = sandbox.build(d, "A", f"w{i}", tmp_path / "runs", datasets=ds)
        try:
            seen[str(ds)] = (b.box / "inputs" / "adam" / "adsl.parquet").is_file()
        finally:
            sandbox.remove(b)
    assert seen == {"['adae', 'advs']": True, "['adsl', 'adae']": False, "None": False}


def test_adam_checks_read_the_input_adsl_but_check_only_the_output() -> None:
    from tools import adam_checks

    adae = pl.DataFrame({"STUDYID": ["S"], "USUBJID": ["S09"], "AESEQ": [1.0]})
    adsl = pl.DataFrame({"STUDYID": ["S"], "USUBJID": ["S01"]})
    alone = adam_checks.evaluate({"adae": adae}, {})["summary"]
    assert any(i["cdisc_rule_id"] == "1" for i in alone["issues"])                 # no ADSL at all
    given = adam_checks.evaluate({"adae": adae}, {}, {"adsl": adsl})["summary"]
    assert not any(i["cdisc_rule_id"] == "1" for i in given["issues"])
    assert any(i["cdisc_rule_id"] == "256" and i["dataset"] == "ADAE" for i in given["issues"])   # S09 not in ADSL
    assert given["datasets"] == {"ADAE": 1} and not any(i["dataset"] == "ADSL" for i in given["issues"])


@pytest.mark.parametrize("cmd,outside", [
    ("ctool profile output/tmp_bad.parquet --out tmp_bad.json", False),   # P4b U7d: relative paths named tmp*
    ("ctool engine run specs/tmpx.yaml --save", False),
    ("echo specs/c/x.yaml", False),
    ("cat /tmp/x", True), ("ls /d/NEU", True), ("cat " + "C:" + "/data/x", True), ("cat ../x", True), ("x=/mnt/c", True),
])
def test_outside_needs_a_real_absolute_path(cmd: str, outside: bool, tmp_path: Path) -> None:
    assert audit._outside(cmd, tmp_path / "box") is outside


def test_session_ended_by_the_service_invalidates(good_record: dict[str, Any]) -> None:
    assert all(s.get("api_error") is None for r in good_record["rounds"] for s in r["sessions"])
    bad = copy.deepcopy(good_record)
    bad["rounds"][0]["sessions"][0]["api_error"] = "usage_limit_reached"
    assert any("ended by the service (usage_limit_reached)" in r for r in loop.validate(bad))


# --------------------------------------------------------------------------- define (stage 2, define: true)
ADSL_DEFINE_SPEC = """yamaa: "1.0"
type: spec
model: ADaM
domain: ADSL
keys: [USUBJID]
submission: {label: Subject-Level Analysis Dataset, class: SUBJECT LEVEL ANALYSIS DATASET, structure: One record per subject, repeating: false}
input:
  DM: ../inputs/sdtm/dm.parquet
base: DM
output:
  path: ../output/adsl.parquet
  columns: [STUDYID, USUBJID, SEX]
columns:
  - {name: STUDYID, type: str, label: Study, derivation: "'S'", submission: {core: Req, mandatory: true, length: 1, origins: [{type: Assigned}]}}
  - {name: USUBJID, type: str, label: Subject, derivation: DM.USUBJID, submission: {core: Req, mandatory: true, length: 3, origins: [{type: Predecessor, description: DM.USUBJID}]}}
  - {name: SEX, type: str, label: Sex, derivation: DM.SEX, submission: {core: Perm, mandatory: false, length: 1, %s origins: [{type: Predecessor, description: DM.SEX}]}}
"""
PROJECT = """yamaa: "1.0"
type: project
codelists: [ct.yaml]
study: {id: S, name: S, description: Test study, protocol_name: S}
adam:
  specs: [adsl.yaml]
  standards:
    - {name: ADaMIG, version: "1.3", status: Final}
  define: ../output/define.xml
  transport: dataset_json
"""
CT = """yamaa: "1.0"
type: codelists
codelists:
  - {id: SEX, name: Sex, items: [{value: F}, {value: M}]}
"""


def step_define(codelist: bool, project: bool = True) -> Any:
    def f(b: sandbox.Box, i: int, prompt: str) -> None:
        if i == 0:
            (b.box / "specs" / "adsl.yaml").write_text(ADSL_DEFINE_SPEC % ("codelist: SEX," if codelist else ""), encoding="utf-8")
            if project:
                (b.box / "specs" / "project.yaml").write_text(PROJECT, encoding="utf-8")
                (b.box / "specs" / "ct.yaml").write_text(CT, encoding="utf-8")
        c = card([("adsl", "S02", "SEX")]) | {"stage": 2, "dataset": "adsl"}
        (b.box / "cards" / "adsl").mkdir(parents=True, exist_ok=True)
        (b.box / "cards" / "adsl" / "step.json").write_text(json.dumps(c), encoding="utf-8")
    return f


def test_define_is_composed_checked_and_compared(ref2: Path, runkw: dict[str, Any]) -> None:
    rec = loop.run(cfg(stage=2, datasets=["adsl"], max_rounds=1, define=True, task_template="agent/prompts/task-stage2.v5.md"),
                   ScriptedAgent(step_define(codelist=False)), ref2, **runkw)
    d = rec["rounds"][0]["define"]
    assert rec["rounds"][0]["engine"]["status"] == "succeeded"
    assert d["check"]["composed"] and d["check"]["findings"] == {}
    assert d["check"]["coverage"]["ADSL"] == {"columns": 3, "described": 3, "with_length": 3, "with_codelist": 0,
                                              "derived_with_method": 0, "mandatory": 2, "keys": 1}
    assert d["agree"]["define_present"] and d["agree"]["total"]["described"] == {"checked": 3, "agree": 3}
    assert d["agree"]["total"]["keys"] == {"checked": 1, "agree": 1}
    assert rec["config"]["define"] is True


def test_a_declared_codelist_is_enforced_by_the_engine(ref2: Path, runkw: dict[str, Any]) -> None:
    # the collected SEX holds a lowercase "f": a codelist of F and M makes the run fail (CT-7), so no define is composed
    rec = loop.run(cfg(stage=2, datasets=["adsl"], max_rounds=1, define=True, task_template="agent/prompts/task-stage2.v5.md"),
                   ScriptedAgent(step_define(codelist=True)), ref2, **runkw)
    assert rec["rounds"][0]["engine"]["status"] == "failed" and not rec["rounds"][0]["define"]["check"]["composed"]


def test_missing_define_is_a_finding_the_agent_sees(ref2: Path, runkw: dict[str, Any]) -> None:
    agent = ScriptedAgent(step_define(codelist=False, project=False))
    rec = loop.run(cfg(stage=2, datasets=["adsl"], max_rounds=1, define=True, task_template="agent/prompts/task-stage2.v5.md"),
                   agent, ref2, **runkw)
    d = rec["rounds"][0]["define"]
    assert not d["check"]["composed"] and d["check"]["findings"] == {"DEFINE-DD10": 1}
    assert d["agree"] == {"define_present": False, "total": d["agree"]["total"], "agreement": 0.0}
    assert "DEFINE-DD10" in agent.prompts[1]


def test_define_config_is_stage2_only() -> None:
    with pytest.raises(config.ConfigError, match="stage 2 only"):
        cfg(define=True)


def test_fixed_r2_condition_for_split_runs() -> None:
    assert loop.r2_conditions(cfg(r2_condition="retry")) == {"dm": "retry"}
    with pytest.raises(config.ConfigError, match="use one"):
        cfg(r2_condition="retry", knowledge_control=True)
    with pytest.raises(config.ConfigError, match="knowledge or retry"):
        cfg(r2_condition="maybe")


def test_precheck_listing_is_an_input_and_recorded(ref: Path, runkw: dict[str, Any]) -> None:
    agent = ScriptedAgent(step)
    t3 = "agent/prompts/task-stage1.v3.md"
    rec = loop.run(cfg(precheck=True, task_template=t3, max_rounds=1), agent, ref, **runkw)
    assert rec["valid"], rec["invalid_reasons"]
    pc = rec["data"]["precheck"]
    assert pc["version"] == precheck.VERSION and pc["findings"] == sum(pc["by_check"].values())
    assert "inputs/precheck/listing.md" in agent.prompts[0] and "{precheck}" not in agent.prompts[0]
    off = loop.run(cfg(task_template=t3, max_rounds=1), ScriptedAgent(step), ref, **runkw)
    assert off["data"]["precheck"] is None
    assert off["prompts"]["template_sha256"] == rec["prompts"]["template_sha256"]   # one template for both groups


def test_precheck_config_is_stage1_only() -> None:
    with pytest.raises(config.ConfigError, match="stage 1 only"):
        cfg(precheck=True, stage=2, datasets=["adsl"])
