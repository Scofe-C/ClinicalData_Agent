"""Build a run's sandbox: the only directory an agent can read or write (CLAUDE.md isolation, ADR 0006).

Layout under the runs root (RUNS_DIR, default: the system temp dir):
    <run_id>/box/        agent working directory: inputs/ (per arm, from the variant MANIFEST),
                         decisions/, rules/, knowledge/ (knowledge layer only), specs/, output/, cards/
    <run_id>/toolhome/   tools/ (read-only copy) and bin/ctool (the only commands the agent may run)

The variant name, the MANIFEST, datagen/ and anything judge-side never enter the box.
The runs root must not sit below a directory holding a CLAUDE.md (it would be loaded as context).
"""

from __future__ import annotations

import hashlib
import json
import os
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
               "check_no_local_paths.py")
STRIP_ENV = ("REFERENCE_DIR", "CDISC_STANDARDS_DIR", "CORE_DIR", "RUNS_DIR", "VIRTUAL_ENV", "PYTHONPATH", "PYTHONHOME",
             "PYTHONSTARTUP", "UV_PROJECT_ENVIRONMENT")
TIES_ENV = "CLINICAL_AGENT_TIES"
ROOT_ENV = "CLINICAL_AGENT_ROOT"
WORK_DIRS = ("specs", "output", "cards")
ALLOWED_TOOLS = ["Read", "Write", "Edit", "Glob", "Grep",
                 "Bash(ctool profile:*)", "Bash(ctool engine:*)", "Bash(ctool card:*)"]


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


def _wrapper(python: Path, launch: Path, box: Path) -> str:
    q = lambda p: "'" + p.as_posix().replace("'", "'\\''") + "'"   # noqa: E731
    return f"#!/bin/sh\nexport {ROOT_ENV}={q(box)}\nexec {q(python)} -I {q(launch)} \"$@\"\n"


def build(inputs_dir: Path, arm: str, run_id: str, root: Path, knowledge: bool = False,
          python: Path | None = None) -> Box:
    """Copy one variant's inputs for ARM, the rulings, and the agent tools into a fresh run directory."""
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
    if knowledge:
        _copy_tree(REPO / "pipeline" / "standards" / "excerpts", b.box / "knowledge" / "excerpts", copied)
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
    b.ctool.write_bytes(_wrapper(python or Path(sys.executable), tools / "launch.py", b.box.resolve()).encode("utf-8"))
    os.chmod(b.ctool, stat.S_IREAD | stat.S_IEXEC)
    return b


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


def claude_argv(prompt: str, model: str, budget_usd: float, system_prompt_file: Path | None = None) -> list[str]:
    """Headless Claude Code with only the box's file tools and the ctool commands (verified in the U4 spike)."""
    argv = ["claude", "-p", prompt, "--model", model, "--restricted", "--strict-mcp-config",
            "--tools", "Read,Write,Edit,Glob,Grep,Bash", "--allowedTools", *ALLOWED_TOOLS,
            "--permission-prompts", "none", "--no-session-persistence",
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
