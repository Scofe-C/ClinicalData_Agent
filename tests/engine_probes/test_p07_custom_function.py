"""Probe 07 — how custom functions execute, and what guards them.

Each case runs the project in a fresh subprocess with an explicitly built environment,
so the function worker never inherits this test process's PYTHONPATH or a cached worker.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from probe_helpers import REPO, write

RUNNER = """
import json, sys, yamaa
pr = yamaa.project("project.yaml").run()
member = pr[pr.names[0]] if pr.names else None
print(json.dumps({
    "status": pr.status,
    "issues": [{"condition": i["condition"], "rule": i["rule"],
                "reason": json.loads(i["context"] or "{}").get("reason")}
               for i in pr.issues.to_pylist()],
    "rows": member.output.to_pylist() if member is not None and member.status == "succeeded" else None,
}))
"""


def _run_project(workdir: Path, module_on_path: bool) -> dict:
    """module_on_path=False launches `python -I` (isolated: neither the cwd nor PYTHONPATH
    is on sys.path); True launches plain `python -c` from the spec directory, which puts
    the cwd — and so the loose probefn.py — on sys.path."""
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    flags = ["-c"] if module_on_path else ["-I", "-c"]
    proc = subprocess.run([sys.executable, *flags, RUNNER], cwd=workdir, env=env,
                          capture_output=True, text=True, timeout=300)
    assert proc.returncode == 0, proc.stderr[-2000:]
    return json.loads(proc.stdout.strip().splitlines()[-1])


def _codes(res: dict) -> set[tuple[str, str]]:
    return {(i["condition"], i["rule"]) for i in res["issues"]}


@pytest.fixture
def fn_dir(probe) -> Path:
    d = probe("p07_custom_function")
    (d / "IMPORTED.marker").unlink(missing_ok=True)
    return d


def test_isolated_host_cannot_import_loose_module(fn_dir: Path) -> None:
    res = _run_project(fn_dir, module_on_path=False)
    assert res["status"] == "failed"
    assert res["issues"][0]["reason"] == "invalid_callable"
    assert _codes(res) == {("function_file_invalid", "FUNC-2")}
    assert not (fn_dir / "IMPORTED.marker").exists()


def test_function_runs_in_the_python_host_when_importable(fn_dir: Path) -> None:
    """Callables resolve through the host's sys.path. Launched non-isolated from the
    spec directory and without a lock, a loose .py beside the spec runs: arbitrary
    code execution."""
    res = _run_project(fn_dir, module_on_path=True)
    assert res["status"] == "succeeded"
    assert [r["Y"] for r in res["rows"]] == [4.0, None, -3.0]
    assert (fn_dir / "IMPORTED.marker").exists()


def test_lock_refuses_unpinned_package_before_import(fn_dir: Path) -> None:
    shutil.copy(REPO / "uv.lock", fn_dir / "uv.lock")
    proj = fn_dir / "project.yaml"
    write(proj, proj.read_text(encoding="utf-8") + "environments:\n  python: {lock: uv.lock}\n")
    res = _run_project(fn_dir, module_on_path=True)
    assert res["status"] == "failed"
    assert _codes(res) == {("runtime_artifact_mismatch", "FUNC-3")}
    assert res["issues"][0]["reason"] == "distribution_not_identified"
    assert not (fn_dir / "IMPORTED.marker").exists()  # refused before any import-time code ran


LOCKED_FN = """\
yamaa: "1.0"
type: function
name: probe_fn
description: Harmless callable used to test what the lock admits.
params:
  - {{name: {param}, type: str}}
returns: str
implementations: {{python: {callable}}}
tests:
  - {{id: normal, covers: [normal], args: {{{param}: abc}}, result: abc}}
  - {{id: edge, covers: [boundary], args: {{{param}: "a b"}}, result: "{edge}"}}
  - {{id: missing, covers: ["short-circuit-missing:{param}"], args: {{{param}: null}}, result: null}}
"""


@pytest.mark.parametrize(
    ("callable_", "param", "edge"),
    [("shlex.quote", "s", "'a b'"),          # standard library: no distribution at all
     ("yaml.safe_load", "stream", "a b")],   # PyYAML: pinned in uv.lock
)
def test_lock_admits_stdlib_and_pinned_callables(fn_dir: Path, callable_: str, param: str, edge: str) -> None:
    """The lock restricts *packages*, not *callables*: under `-I` with the lock declared,
    any signature-compatible callable from the stdlib or a pinned package runs."""
    shutil.copy(REPO / "uv.lock", fn_dir / "uv.lock")
    write(fn_dir / "fn.yaml", LOCKED_FN.format(param=param, callable=callable_, edge=edge))
    write(fn_dir / "in.csv", "ID,X\n1,abc\n2,\n")
    spec = fn_dir / "xx.yaml"
    write(spec, spec.read_text(encoding="utf-8")
          .replace("types: {X: float}", "types: {X: str}")
          .replace("{name: X, type: float,", "{name: X, type: str,")
          .replace("type: float\n    label: Doubled", "type: str\n    label: Result")
          .replace("{name: double_it, args: {x: X}}", f"{{name: probe_fn, args: {{{param}: X}}}}"))
    proj = fn_dir / "project.yaml"
    write(proj, proj.read_text(encoding="utf-8") + "environments:\n  python: {lock: uv.lock}\n")
    res = _run_project(fn_dir, module_on_path=False)  # isolated host
    assert res["status"] == "succeeded", res["issues"]
    assert [r["Y"] for r in res["rows"]] == ["abc", None]


def test_callable_signature_must_match_params(fn_dir: Path) -> None:
    """C builtins with positional-only signatures (math.fabs(x, /)) are refused."""
    fn = fn_dir / "fn.yaml"
    write(fn, fn.read_text(encoding="utf-8")
          .replace("probefn.double_it", "math.fabs")
          .replace("args: {x: 2.0}, result: 4.0", "args: {x: -2.0}, result: 2.0"))
    res = _run_project(fn_dir, module_on_path=False)
    assert _codes(res) == {("function_file_invalid", "FUNC-2")}
    assert res["issues"][0]["reason"] == "invalid_callable"


def test_declared_tests_gate_execution(fn_dir: Path) -> None:
    impl = fn_dir / "probefn.py"
    write(impl, impl.read_text(encoding="utf-8").replace("2 * x", "3 * x"))
    res = _run_project(fn_dir, module_on_path=True)
    assert res["status"] == "failed"
    assert _codes(res) == {("function_conformance_failed", "FUNC-12")}


def test_tests_must_cover_obligations(fn_dir: Path) -> None:
    fn = fn_dir / "fn.yaml"
    write(fn, "\n".join(l for l in fn.read_text(encoding="utf-8").splitlines() if "id: zero" not in l) + "\n")
    res = _run_project(fn_dir, module_on_path=True)
    assert res["status"] == "failed"
    assert _codes(res) == {("function_file_invalid", "FUNC-2")}
    assert res["issues"][0]["reason"] == "missing_coverage_obligation"
