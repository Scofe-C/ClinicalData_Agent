"""Build a run's sandbox: the only directory an agent can read or write (CLAUDE.md isolation, ADR 0006).

Layout under the runs root (RUNS_DIR, default: the system temp dir):
    <run_id>/box/        agent working directory: inputs/ (per arm, from the variant MANIFEST),
                         decisions/, rules/, schemas/ (review card, yamaa file types),
                         knowledge/ (added at R2 only: enable_knowledge), specs/, output/, cards/
    <run_id>/toolhome/   tools/ (read-only copy) and bin/ctool (the only commands the agent may run)
    <run_id>/tool-log.jsonl   one line per ctool call (arguments, exit code, guard refusals),
                         written by the launcher outside the box, so the agent cannot suppress it

The variant name, the MANIFEST, datagen/ and anything judge-side never enter the box.
The runs root must not sit below a directory holding a CLAUDE.md (it would be loaded as context).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
RUNS_ENV = "RUNS_DIR"
AGENT_TOOLS = ("__init__.py", "launch.py", "confine.py", "profile.py", "engine.py", "card.py", "card_schema.json",
               "check_no_local_paths.py", "schema.py")
STRIP_ENV = ("REFERENCE_DIR", "CDISC_STANDARDS_DIR", "CORE_DIR", "RUNS_DIR", "VIRTUAL_ENV", "PYTHONPATH", "PYTHONHOME",
             "PYTHONSTARTUP", "UV_PROJECT_ENVIRONMENT")
TIES_ENV = "CLINICAL_AGENT_TIES"
ROOT_ENV = "CLINICAL_AGENT_ROOT"
LOG_ENV = "CLINICAL_AGENT_LOG"
CALLER_ENV = "CLINICAL_TOOL_CALLER"
EXCERPTS = REPO / "pipeline" / "standards" / "excerpts"
YAMAA_SCHEMAS = ("spec", "project", "function", "codelists")
WORK_DIRS = ("specs", "output", "cards")
ALLOWED_TOOLS = ["Read", "Write", "Edit", "Glob", "Grep",
                 "Bash(ctool profile:*)", "Bash(ctool engine:*)", "Bash(ctool card:*)", "Bash(ctool schema:*)"]


class SandboxError(RuntimeError):
    pass


def sha256(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


@dataclass
class Box:
    run_dir: Path
    box: Path
    toolhome: Path
    knowledge: bool
    arm: str
    files: list[dict[str, Any]] = field(default_factory=list)
    tools_sha: dict[str, str] = field(default_factory=dict)

    @property
    def ctool(self) -> Path:
        return self.toolhome / "bin" / "ctool"

    @property
    def tool_log(self) -> Path:
        return self.run_dir / "tool-log.jsonl"


# --------------------------------------------------------------------------- location
def context_files(path: Path) -> list[Path]:
    """CLAUDE.md files that a Claude Code session started in PATH would pick up from its ancestors."""
    home = Path.home().resolve()
    found = []
    for a in [path.resolve(), *path.resolve().parents]:
        for c in (a / "CLAUDE.md", a / "CLAUDE.local.md", a / ".claude" / "CLAUDE.md"):
            if c.is_file() and not (a == home and c.parent.name == ".claude"):   # user memory: not loaded under --restricted
                found.append(c)
    return found


def runs_root(env: dict[str, str] | None = None) -> Path:
    env = os.environ if env is None else env
    root = Path(env[RUNS_ENV]) if env.get(RUNS_ENV) else Path(tempfile.gettempdir()) / "clinical-agent-runs"
    if _inside(root.resolve(), REPO):
        raise SandboxError("the runs root must be outside the repository")
    root.mkdir(parents=True, exist_ok=True)
    if context_files(root):
        raise SandboxError(f"the runs root sits below {len(context_files(root))} CLAUDE.md file(s); choose another {RUNS_ENV}")
    return root.resolve()


def _inside(p: Path, root: Path) -> bool:
    return p == root or root in p.parents


# --------------------------------------------------------------------------- build
def _copy_tree(src: Path, dst: Path, rels: list[str]) -> None:
    if not src.is_dir():
        return
    for p in sorted(src.rglob("*")):
        if p.is_file() and "__pycache__" not in p.parts:
            t = dst / p.relative_to(src)
            t.parent.mkdir(parents=True, exist_ok=True)
            t.write_bytes(p.read_bytes())
            rels.append(t.as_posix())


def _wrapper(python: Path, launch: Path, box: Path, log: Path) -> str:
    q = lambda p: "'" + p.as_posix().replace("'", "'\\''") + "'"   # noqa: E731
    return (f"#!/bin/sh\nexport {ROOT_ENV}={q(box)}\nexport {LOG_ENV}={q(log)}\n"
            f"exec {q(python)} -I {q(launch)} \"$@\"\n")


def build(inputs_dir: Path, arm: str, run_id: str, root: Path, knowledge: bool = False,
          python: Path | None = None, datasets: list[str] | None = None) -> Box:
    """Copy one variant's inputs for ARM, the rulings, and the agent tools into a fresh run directory.
    A file the MANIFEST marks `withheld_for` (e.g. the expected ADSL, an input of ADAE and ADVS) is left out
    when the run derives any of those DATASETS; DATASETS None (unknown) leaves it out too."""
    manifest_path = inputs_dir / "MANIFEST.json"
    if not manifest_path.is_file():
        raise SandboxError("the inputs bundle has no MANIFEST.json")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if arm not in manifest.get("arms", {}):
        raise SandboxError(f"unknown arm {arm!r}")
    run_dir = root / run_id
    if run_dir.exists():
        raise SandboxError("the run directory already exists")
    b = Box(run_dir, run_dir / "box", run_dir / "toolhome", knowledge, arm)
    for f in manifest["files"]:
        if arm not in f["arms"]:
            continue
        if f.get("withheld_for") and (datasets is None or set(f["withheld_for"]) & set(datasets)):
            continue
        data = (inputs_dir / f["path"]).read_bytes()
        if sha256(data) != f["sha256"]:
            raise SandboxError(f"input {f['path']} does not match its MANIFEST hash")
        t = b.box / "inputs" / f["path"]
        t.parent.mkdir(parents=True, exist_ok=True)
        t.write_bytes(data)
        b.files.append({"path": f"inputs/{f['path']}", "sha256": f["sha256"]})
    copied: list[str] = []
    _copy_tree(REPO / "pipeline" / "decisions", b.box / "decisions", copied)
    _copy_tree(REPO / "pipeline" / "rules", b.box / "rules", copied)
    schemas = b.box / "schemas"
    schemas.mkdir(parents=True)
    (schemas / "review-card.schema.json").write_bytes((REPO / "tools" / "card_schema.json").read_bytes())
    import yamaa
    for kind in YAMAA_SCHEMAS:
        (schemas / f"yamaa-{kind}.schema.json").write_text(yamaa.schema(kind), encoding="utf-8", newline="\n")
    copied += [p.as_posix() for p in sorted(schemas.iterdir())]
    for c in copied:
        rel = Path(c).relative_to(b.box).as_posix()
        b.files.append({"path": rel, "sha256": sha256((b.box / rel).read_bytes())})
    for d in WORK_DIRS:
        (b.box / d).mkdir(parents=True, exist_ok=True)
    tools = b.toolhome / "tools"
    tools.mkdir(parents=True)
    for name in AGENT_TOOLS:
        data = (REPO / "tools" / name).read_bytes()
        (tools / name).write_bytes(data)
        b.tools_sha[name] = sha256(data)
        os.chmod(tools / name, stat.S_IREAD)
    bin_dir = b.toolhome / "bin"
    bin_dir.mkdir()
    b.ctool.write_bytes(_wrapper(python or Path(sys.executable), tools / "launch.py", b.box.resolve(),
                                 b.tool_log.resolve()).encode("utf-8"))
    os.chmod(b.ctool, stat.S_IREAD | stat.S_IEXEC)
    if knowledge:
        enable_knowledge(b)
    return b


def add_precheck(b: Box) -> dict[str, Any]:
    """Run the fixed pre-check (tools.precheck, no AI) on the box's ODM snapshot and put its data review listing in
    the inputs, as a data manager's listing would arrive. Values-free summary for the run record."""
    from tools import precheck

    listing = precheck.run(b.box / "inputs" / "odm" / "snapshot.xml")
    out = b.box / "inputs" / "precheck"
    out.mkdir(parents=True, exist_ok=True)
    (out / "listing.md").write_text(precheck.markdown(listing), encoding="utf-8", newline="\n")
    listing.write_parquet(out / "listing.parquet")
    for name in ("listing.md", "listing.parquet"):
        b.files.append({"path": f"inputs/precheck/{name}", "sha256": sha256((out / name).read_bytes())})
    return {"version": precheck.VERSION, "findings": listing.height,
            "by_check": dict(sorted(listing.group_by("check").len().rows())),
            "listing_sha256": sha256((out / "listing.md").read_bytes()),
            "study_checks_sha256": sha256(precheck.STUDY_CHECKS.read_bytes())}


TRAP_IDS = re.compile(r"\b[CSHX]\d{2}\b|\bprobe\s?\d{2}\b", re.I)
INDEX_KEYS = ("excerpt", "source", "section", "pages")


def _neutral(rel: str, data: bytes) -> bytes:
    """Excerpts as the agent sees them: no 'used by' notes that map them to experiment items."""
    if rel.endswith("INDEX.json"):
        index = json.loads(data.decode("utf-8"))
        return (json.dumps([{k: e[k] for k in INDEX_KEYS if k in e} for e in index], indent=1) + "\n").encode("utf-8")
    if rel.endswith(".md"):
        lines = data.decode("utf-8").splitlines(keepends=True)
        return "".join(ln for ln in lines if not ln.lstrip().lower().startswith("- used by:")).encode("utf-8")
    return data


def enable_knowledge(b: Box, source: Path = EXCERPTS) -> list[str]:
    """The knowledge layer (R2): standards excerpts in the box and `profile --ties`.
    Refuses an empty layer, and any excerpt that still names an experiment item after neutralizing."""
    copied: list[str] = []
    dst = b.box / "knowledge" / "excerpts"
    for p in sorted(source.rglob("*"), key=lambda q: q.as_posix()) if source.is_dir() else []:
        if not p.is_file() or "__pycache__" in p.parts:
            continue
        rel = p.relative_to(source).as_posix()
        data = _neutral(rel, p.read_bytes())
        if TRAP_IDS.search(data.decode("utf-8", "replace")):
            raise SandboxError(f"knowledge excerpt {rel} names experiment items; fix the excerpt before using it")
        (dst / rel).parent.mkdir(parents=True, exist_ok=True)
        (dst / rel).write_bytes(data)
        copied.append((dst / rel).as_posix())
    if not copied:
        raise SandboxError("the knowledge layer has no excerpts (pipeline/standards/excerpts is empty or missing)")
    for c in copied:
        rel = Path(c).relative_to(b.box).as_posix()
        b.files.append({"path": rel, "sha256": sha256((b.box / rel).read_bytes())})
    b.knowledge = True
    return [Path(c).relative_to(b.box).as_posix() for c in copied]


def disable_knowledge(b: Box) -> None:
    """Take the knowledge layer (excerpts and lookup notes) out again, so the next task's R1 starts without it."""
    k = b.box / "knowledge"
    if k.exists():
        shutil.rmtree(k)
    b.files = [f for f in b.files if not f["path"].startswith("knowledge/")]
    b.knowledge = False


def knowledge_hash(b: Box) -> str:
    """What the agent could consult besides the data: rulings, rules, schemas, knowledge layer."""
    parts = sorted(f["path"] + ":" + f["sha256"] for f in b.files if not f["path"].startswith("inputs/"))
    return sha256("\n".join(parts).encode("utf-8"))


def run_tool(b: Box, *args: str, timeout: int = 1800) -> tuple[int, dict[str, Any] | None, str]:
    """Run a ctool command as the runner (same launcher, confinement and guard as the agent)."""
    import subprocess

    env = agent_env(b) | {ROOT_ENV: str(b.box.resolve()), LOG_ENV: str(b.tool_log.resolve()), CALLER_ENV: "runner"}
    p = subprocess.run([sys.executable, "-I", str(b.toolhome / "tools" / "launch.py"), *args], cwd=b.box, env=env,
                       capture_output=True, text=True, encoding="utf-8", timeout=timeout)
    try:
        out = json.loads(p.stdout)
    except json.JSONDecodeError:
        out = None
    return p.returncode, out, p.stderr


def tool_log(b: Box) -> list[dict[str, Any]]:
    if not b.tool_log.is_file():
        return []
    return [json.loads(line) for line in b.tool_log.read_text(encoding="utf-8").splitlines() if line.strip()]


def changed_tools(b: Box) -> list[str]:
    """Tool files whose content differs from what the run started with (should be none)."""
    tools = b.toolhome / "tools"
    out = [n for n, h in b.tools_sha.items() if not (tools / n).is_file() or sha256((tools / n).read_bytes()) != h]
    extra = sorted(p.name for p in tools.iterdir() if p.is_file() and p.name not in b.tools_sha)
    return sorted(out + extra)


# --------------------------------------------------------------------------- agent process
def agent_env(b: Box, base: dict[str, str] | None = None) -> dict[str, str]:
    env = {k: v for k, v in (os.environ if base is None else base).items()
           if k not in STRIP_ENV and not k.startswith("CLINICAL_")}
    env["PATH"] = str(b.ctool.parent) + os.pathsep + env.get("PATH", "")
    if b.knowledge:
        env[TIES_ENV] = "1"
    return env


def claude_argv(prompt: str, model: str, budget_usd: float, system_prompt_file: Path | None = None,
                session_id: str | None = None, resume: bool = False) -> list[str]:
    """Headless Claude Code with only the box's file tools and the ctool commands (verified in the U4 spike).
    SESSION_ID: keep the session (instead of --no-session-persistence) so a later call can RESUME it."""
    if session_id is None:
        keep = ["--no-session-persistence"]
    else:
        keep = ["--resume", session_id] if resume else ["--session-id", session_id]
    argv = ["claude", "-p", prompt, "--model", model, "--restricted", "--strict-mcp-config",
            "--tools", "Read,Write,Edit,Glob,Grep,Bash", "--allowedTools", *ALLOWED_TOOLS,
            "--permission-prompts", "none", *keep,
            "--output-format", "stream-json", "--verbose", "--max-budget-usd", f"{budget_usd:.2f}"]
    if system_prompt_file is not None:
        argv += ["--append-system-prompt-file", str(system_prompt_file)]
    return argv


def remove(b: Box) -> None:
    """Delete a run directory (tool files are read-only)."""
    def onerror(func: Any, path: str, _exc: Any) -> None:
        os.chmod(path, stat.S_IWRITE)
        func(path)
    shutil.rmtree(b.run_dir, onexc=onerror)
