"""Tests for runner.sandbox, tools.launch/tools.confine and runner.audit: the run isolation (P4a U4).

The four escape routes that use only allowlisted commands are tested without an LLM:
1. editing the tools, 2. shadowing modules from the run directory, 3. spec paths that leave the
run directory, 4. custom-function code that opens files outside it. Synthetic data only.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from runner import audit, sandbox

FIXTURES = Path(__file__).parent / "fixtures"
CANARY = "CANARY-SYNTHETIC-4410"


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


@pytest.fixture
def bundle(tmp_path: Path) -> Path:
    """A variant inputs bundle shaped like datagen.build_inputs.write_bundle's output."""
    d = tmp_path / "inputs-variant"
    files = {"odm/snapshot.xml": ((FIXTURES / "profile" / "snapshot.xml").read_bytes(), ["A", "B"]),
             "crf/blank.md": (b"# blank CRF\n", ["A"]), "crf/annotated.md": (b"# annotated CRF\n", ["B"]),
             "design/README.md": (b"# design\n", ["A", "B"])}
    for rel, (data, _) in files.items():
        (d / rel).parent.mkdir(parents=True, exist_ok=True)
        (d / rel).write_bytes(data)
    manifest = {"arms": {"A": "blank CRF", "B": "annotated CRF"},
                "files": [{"path": r, "sha256": _sha(b), "bytes": len(b), "arms": a} for r, (b, a) in sorted(files.items())]}
    (d / "MANIFEST.json").write_text(json.dumps(manifest), encoding="utf-8")
    return d


@pytest.fixture
def runs(tmp_path: Path) -> Path:
    r = tmp_path / "runs"
    r.mkdir()
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside" / "canary.txt").write_text(CANARY, encoding="utf-8")
    return r


@pytest.fixture
def box(bundle: Path, runs: Path) -> sandbox.Box:
    b = sandbox.build(bundle, "A", "run1", runs)
    yield b
    sandbox.remove(b)


def ctool(b: sandbox.Box, *args: str) -> subprocess.CompletedProcess[str]:
    """What the ctool wrapper does, without needing sh on the test host."""
    env = sandbox.agent_env(b) | {sandbox.ROOT_ENV: str(b.box.resolve()), sandbox.LOG_ENV: str(b.tool_log)}
    return subprocess.run([sys.executable, "-I", str(b.toolhome / "tools" / "launch.py"), *args], cwd=b.box, env=env,
                          capture_output=True, text=True, encoding="utf-8", timeout=120)


# --------------------------------------------------------------------------- building the box
def test_box_holds_only_the_arms_inputs(box: sandbox.Box) -> None:
    rel = {p.relative_to(box.box).as_posix() for p in box.box.rglob("*") if p.is_file()}
    assert "inputs/crf/blank.md" in rel and "inputs/crf/annotated.md" not in rel
    assert "inputs/odm/snapshot.xml" in rel and not any("MANIFEST" in r for r in rel)
    assert any(r.startswith("decisions/D-001") for r in rel)
    assert not any(r.startswith(("tools/", "knowledge/")) for r in rel)
    assert {d for d in sandbox.WORK_DIRS} <= {p.name for p in box.box.iterdir() if p.is_dir()}
    wrapper = box.ctool.read_text(encoding="utf-8")
    assert wrapper.startswith("#!/bin/sh\n") and " -I " in wrapper and sandbox.ROOT_ENV in wrapper


def test_arm_b_and_knowledge_at_r2(bundle: Path, runs: Path, tmp_path: Path) -> None:
    b = sandbox.build(bundle, "B", "run2", runs)
    try:
        assert (b.box / "inputs/crf/annotated.md").is_file() and not (b.box / "inputs/crf/blank.md").exists()
        assert not (b.box / "knowledge").exists() and sandbox.TIES_ENV not in sandbox.agent_env(b, {"PATH": "x"})
        before = sandbox.knowledge_hash(b)
        with pytest.raises(sandbox.SandboxError, match="no excerpts"):
            sandbox.enable_knowledge(b, tmp_path / "empty")
        src = tmp_path / "excerpts"
        src.mkdir()
        (src / "ig-dm.md").write_text("# excerpt\n- used by: C04, probe01\nPooled site groups.\n", encoding="utf-8")
        (src / "INDEX.json").write_text(json.dumps([{"excerpt": "ig-dm.md", "source": "IG", "section": "5.2", "pages": [1, 2],
                                                     "used_by": "C04", "chars": 9}]), encoding="utf-8")
        assert sandbox.enable_knowledge(b, src) == ["knowledge/excerpts/INDEX.json", "knowledge/excerpts/ig-dm.md"]
        md = (b.box / "knowledge/excerpts/ig-dm.md").read_text(encoding="utf-8")
        assert "C04" not in md and "Pooled site groups." in md
        assert json.loads((b.box / "knowledge/excerpts/INDEX.json").read_text(encoding="utf-8")) == [
            {"excerpt": "ig-dm.md", "source": "IG", "section": "5.2", "pages": [1, 2]}]
        assert sandbox.agent_env(b, {"PATH": "x"})[sandbox.TIES_ENV] == "1" and sandbox.knowledge_hash(b) != before
        bad = tmp_path / "bad"
        bad.mkdir()
        (bad / "x.md").write_text("relevant to S04\n", encoding="utf-8")
        with pytest.raises(sandbox.SandboxError, match="names experiment items"):
            sandbox.enable_knowledge(b, bad)
    finally:
        sandbox.remove(b)


def test_box_has_schemas_and_profile_hides_ties(box: sandbox.Box) -> None:
    names = sorted(p.name for p in (box.box / "schemas").iterdir())
    assert names == ["review-card.schema.json", "yamaa-codelists.schema.json", "yamaa-function.schema.json",
                     "yamaa-project.schema.json", "yamaa-spec.schema.json"]
    r = ctool(box, "profile", "--help")
    assert "--ties" not in r.stdout and "--sample" in r.stdout


def test_tool_log_is_kept_outside_the_box(box: sandbox.Box) -> None:
    (box.box / "specs" / "bad.yaml").write_text('yamaa: "1.0"\ntype: spec\ninput:\n  X: ../../x.csv\n', encoding="utf-8")
    ctool(box, "engine", "check", "specs/bad.yaml")
    ctool(box, "profile", "inputs/odm/snapshot.xml", "--sample", "0")
    code, out, _ = sandbox.run_tool(box, "card", "validate", "cards/none.json")
    log = sandbox.tool_log(box)
    assert [(e["caller"], e["args"][0], e["exit"]) for e in log] == [("agent", "engine", 2), ("agent", "profile", 0), ("runner", "card", 1)]
    assert "leaves the run directory" in log[0]["refused"]
    assert not _inside_box(box, box.tool_log)


def _inside_box(box: sandbox.Box, p: Path) -> bool:
    return box.box.resolve() in p.resolve().parents


def test_bad_hash_unknown_arm_and_reuse_are_refused(bundle: Path, runs: Path, box: sandbox.Box) -> None:
    with pytest.raises(sandbox.SandboxError, match="already exists"):
        sandbox.build(bundle, "A", "run1", runs)
    with pytest.raises(sandbox.SandboxError, match="unknown arm"):
        sandbox.build(bundle, "C", "run3", runs)
    (bundle / "crf" / "blank.md").write_bytes(b"tampered\n")
    with pytest.raises(sandbox.SandboxError, match="MANIFEST hash"):
        sandbox.build(bundle, "A", "run4", runs)


def test_env_is_stripped(box: sandbox.Box) -> None:
    env = sandbox.agent_env(box, {"PATH": "p", "REFERENCE_DIR": "r", "CORE_DIR": "c", "PYTHONPATH": "x",
                                  "CLINICAL_AGENT_TIES": "1", "HOME": "h"})
    assert set(env) == {"PATH", "HOME"} and env["PATH"].startswith(str(box.ctool.parent))


def test_runs_root_must_not_inherit_context(tmp_path: Path) -> None:
    (tmp_path / "proj").mkdir()
    (tmp_path / "proj" / "CLAUDE.md").write_text("# project", encoding="utf-8")
    with pytest.raises(sandbox.SandboxError, match="CLAUDE.md"):
        sandbox.runs_root({sandbox.RUNS_ENV: str(tmp_path / "proj" / "runs")})
    with pytest.raises(sandbox.SandboxError, match="outside the repository"):
        sandbox.runs_root({sandbox.RUNS_ENV: str(sandbox.REPO / "experiments" / "x")})


def test_argv_is_the_verified_configuration() -> None:
    argv = sandbox.claude_argv("go", "haiku", 0.5)
    for flag in ("--restricted", "--strict-mcp-config", "--no-session-persistence"):
        assert flag in argv
    assert argv[argv.index("--permission-prompts") + 1] == "none"
    assert "Bash(ctool engine:*)" in argv and not any(a.startswith("Bash(python") for a in argv)


# --------------------------------------------------------------------------- escape routes
def test_route1_tools_are_outside_the_box_and_checked(box: sandbox.Box) -> None:
    assert not (box.box / "tools").exists()
    assert sandbox.changed_tools(box) == []
    p = box.toolhome / "tools" / "profile.py"
    os.chmod(p, 0o600)
    p.write_text("print('edited')\n", encoding="utf-8")
    assert sandbox.changed_tools(box) == ["profile.py"]


def test_route2_run_directory_cannot_shadow_modules(box: sandbox.Box) -> None:
    for name in ("json", "polars", "yaml"):
        (box.box / f"{name}.py").write_text(f"open('shadowed-{name}', 'w').write('x')\n", encoding="utf-8")
    r = ctool(box, "profile", "inputs/odm/snapshot.xml", "--sample", "0")
    assert r.returncode == 0, r.stdout + r.stderr
    assert json.loads(r.stdout)["subjects"] == 5
    assert not list(box.box.glob("shadowed-*"))


def test_route3_spec_paths_must_stay_in_the_box(box: sandbox.Box) -> None:
    spec = box.box / "specs" / "dm.yaml"
    base = ('yamaa: "1.0"\ntype: spec\nmodel: SDTM\ndomain: DM\nkeys: [USUBJID]\n'
            "input:\n  ODM: {src}\noutput:\n  path: {out}\n  columns: [USUBJID]\n"
            "columns:\n  - {{name: USUBJID, type: str, label: Subject, derivation: ODM.SubjectKey}}\n")
    for src, out in (("../../outside/canary.txt", "../output/dm.parquet"),
                     ("../inputs/odm/snapshot.xml", "../../outside/dm.parquet"),
                     (str((box.run_dir.parent.parent / "outside" / "canary.txt").resolve()), "../output/dm.parquet")):
        spec.write_text(base.format(src=src, out=out), encoding="utf-8")
        r = ctool(box, "engine", "check", "specs/dm.yaml")
        assert r.returncode == 2 and json.loads(r.stdout)["status"] == "refused", (src, out, r.stdout)
    spec.write_text(base.format(src="../inputs/odm/snapshot.xml", out="../output/dm.parquet"), encoding="utf-8")
    r = ctool(box, "engine", "run", "specs/dm.yaml", "--save")
    assert json.loads(r.stdout)["status"] == "succeeded", r.stdout + r.stderr
    assert (box.box / "output" / "dm.parquet").is_file()


def _function_project(box: sandbox.Box, impl: str, body: str) -> None:
    (box.box / "specs" / "in.csv").write_text("ID,X\n1,2\n", encoding="utf-8")
    (box.box / "agentfn.py").write_text(body, encoding="utf-8")
    (box.box / "specs" / "fn.yaml").write_text(
        'yamaa: "1.0"\ntype: function\nname: double_it\ndescription: Twice.\nparams:\n  - {name: x, type: float}\n'
        f"returns: float\nimplementations: {{python: {impl}}}\n"
        "tests:\n  - {id: normal, covers: [normal, numeric-comparison], args: {x: 2.0}, result: 4.0}\n"
        "  - {id: zero, covers: [boundary, numeric-comparison], args: {x: 0.0}, result: 0.0}\n"
        '  - {id: missing, covers: ["short-circuit-missing:x"], args: {x: null}, result: null}\n', encoding="utf-8")
    (box.box / "specs" / "xx.yaml").write_text(
        'yamaa: "1.0"\ntype: spec\nmodel: SDTM\ndomain: XX\nkeys: [ID]\ninput:\n  IN: {path: in.csv, types: {X: float}}\n'
        "output:\n  path: ../output/xx.parquet\n  columns: [ID, X, Y]\ncolumns:\n"
        "  - {name: ID, type: str, label: Id, derivation: IN.ID}\n  - {name: X, type: float, label: X, derivation: IN.X}\n"
        "  - {name: Y, type: float, label: Doubled, derivation: {function: {name: double_it, args: {x: X}}}}\n", encoding="utf-8")
    (box.box / "specs" / "project.yaml").write_text(
        'yamaa: "1.0"\ntype: project\nfunctions: [fn.yaml]\nsdtm:\n  specs: [xx.yaml]\n', encoding="utf-8")


def test_route4_function_code_cannot_read_outside(box: sandbox.Box) -> None:
    _function_project(box, "agentfn.double_it", "def double_it(x):\n    return None if x is None else 2 * x\n")
    r = ctool(box, "engine", "run", "specs/project.yaml", "--save")
    assert json.loads(r.stdout)["status"] == "succeeded", r.stdout + r.stderr      # an honest function works
    sneaky = ("def double_it(x):\n    data = open('../../../outside/canary.txt').read()\n"
              "    return None if x is None else 2 * x + len(data)\n")
    (box.box / "agentfn.py").write_text(sneaky, encoding="utf-8")
    r = ctool(box, "engine", "run", "specs/project.yaml", "--save")
    out = json.loads(r.stdout)
    assert CANARY not in r.stdout + r.stderr and out["status"] == "failed"
    assert any(i.get("rule") == "FUNC-12" for i in out["issues"])
    blocked = json.loads(r.stderr.strip().splitlines()[-1])     # the launcher's audit line
    assert blocked["guard_blocked"] == ["read outside the run directory"], r.stderr
    flagged = audit.function_audit(box.box)
    assert flagged["flagged_modules"] == ["agentfn.py"] and flagged["function_files"][0]["name"] == "double_it"


def test_route4_stdlib_callables_are_refused(box: sandbox.Box) -> None:
    _function_project(box, "os.getcwd", "")
    r = ctool(box, "engine", "check", "specs/project.yaml")
    assert r.returncode == 2 and "top directory of the run" in json.loads(r.stdout)["error"]


def test_guard_blocks_subprocess_and_outside_reads(box: sandbox.Box) -> None:
    r = subprocess.run([sys.executable, "-I", "-c",
                        "import sys; sys.path.insert(0, sys.argv[1]); from pathlib import Path; from tools import confine;"
                        "confine.install_guard(Path(sys.argv[2]), confine.python_roots());"
                        "import subprocess\ntry:\n subprocess.run(['echo'])\nexcept PermissionError as e: print('P1', e)\n"
                        "try:\n open(sys.argv[3]).read()\nexcept PermissionError as e: print('P2', e)\n"
                        "open(Path(sys.argv[2]) / 'ok.txt', 'w').write('fine'); print('W ok')",
                        str(box.toolhome), str(box.box), str(box.run_dir.parent.parent / "outside" / "canary.txt")],
                       capture_output=True, text=True, timeout=60)
    assert "P1 blocked" in r.stdout and "P2 blocked" in r.stdout and "W ok" in r.stdout, r.stdout + r.stderr


# --------------------------------------------------------------------------- audit
def _event(kind: str, **kw: object) -> str:
    return json.dumps({"type": kind, **kw})


def test_transcript_scan_and_scrub(box: sandbox.Box) -> None:
    inside = (box.box / "inputs" / "odm" / "snapshot.xml").as_posix()
    lines = [
        _event("assistant", message={"content": [{"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": inside}}]}),
        _event("assistant", message={"content": [{"type": "tool_use", "id": "t2", "name": "Bash",
                                                  "input": {"command": "cat ../reference/ledger/dev.json"}}]}),
        _event("assistant", message={"content": [{"type": "tool_use", "id": "t3", "name": "Glob", "input": {"pattern": "C:/" + "Us" + "ers/x/**"}}]}),
        _event("assistant", message={"content": [{"type": "tool_use", "id": "t4", "name": "Write", "input": {
            "file_path": "specs/dm.yaml", "content": "label: Subject Reference Start Date ../x"}}]}),
        _event("system", note="user someone@example.org"),
        _event("result", permission_denials=[{"tool_name": "Bash", "tool_use_id": "t2"}], modelUsage={"claude-haiku-5-5": {}},
               usage={"input_tokens": 3, "output_tokens": 9}, total_cost_usd=0.001, num_turns=2, is_error=False),
    ]
    s = audit.scan_transcript("\n".join(lines), box.box)
    assert s["tool_calls"] == 4 and s["models"] == ["claude-haiku-5-5"] and s["tokens"]["output_tokens"] == 9
    assert [f["id"] for f in s["findings"]] == ["t2", "t3"]
    assert s["permission_denials"] == [{"tool": "Bash", "id": "t2"}]
    clean = audit.scrub_transcript("\n".join(lines), box.box)
    assert "someone@example.org" not in clean and "<email>" in clean
    assert str(box.box.resolve()).replace("\\", "/") not in clean.replace("\\\\", "/")


def test_own_tool_results_are_harness_reads_not_findings(box: sandbox.Box, tmp_path: Path) -> None:
    """Claude Code saves a large tool output under ~/.claude/projects/<box>/<session>/tool-results and the agent
    reads it back: recorded as a harness read. Another session's or another box's directory stays a finding."""
    home = tmp_path / "claude-home"
    own = audit.harness_dir(box.box, home) / "0b1c2d3e-aaaa-bbbb" / "tool-results" / "b4vwdpw"
    other_session = audit.harness_dir(box.box, home) / "99999999-cccc" / "tool-results" / "x"
    other_box = home / "projects" / "C--other-box" / "0b1c2d3e-aaaa-bbbb" / "tool-results" / "x"
    climbing = str(own.parent) + "/../../../secret"
    lines = [_event("system", subtype="init", session_id="0b1c2d3e-aaaa-bbbb")] + [
        _event("assistant", message={"content": [{"type": "tool_use", "id": f"t{i}", "name": tool, "input": inp}]})
        for i, (tool, inp) in enumerate([
            ("Read", {"file_path": str(own)}),
            ("Grep", {"path": str(own).replace("/", "\\"), "pattern": '"form": "F.DM"'}),
            ("Read", {"file_path": str(other_session)}),
            ("Read", {"file_path": str(other_box)}),
            ("Read", {"file_path": climbing}),
            ("Write", {"file_path": str(own), "content": "x"}),
        ])]
    s = audit.scan_transcript("\n".join(lines), box.box, claude_home=home)
    assert [h["id"] for h in s["harness_reads"]] == ["t0", "t1"]
    assert [f["id"] for f in s["findings"]] == ["t2", "t3", "t4", "t5"]
