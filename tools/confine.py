"""Run confinement for agent-side tools (ADR 0004 audit, P4a U4 isolation).

Two layers, both active whenever an agent calls a tool through tools/launch.py:
1. check_spec: before yamaa sees a spec, every path it names (inputs, outputs, project members,
   function files) must stay inside the run root, and every Python implementation must be a
   module the agent wrote inside the run root (no standard-library or package callables).
2. install_guard: a Python audit hook that refuses file access outside the allowed roots
   (writes: run root only) and refuses subprocesses and sockets. It covers Python code,
   including agent-written function implementations. Native code is covered by layer 1 only.
"""

from __future__ import annotations

import os
import re
import sys
import sysconfig
from pathlib import Path
from typing import Any

import yaml

PATHISH = re.compile(r"[\\/]|^[A-Za-z]:|\.(xml|csv|parquet|ya?ml|json|xpt|py|txt|tar|gz|zip|sas7bdat|rda)$", re.I)
BLOCKED_EVENTS = {"subprocess.Popen", "os.system", "os.exec", "os.posix_spawn", "os.spawn", "os.startfile",
                  "socket.connect", "socket.bind", "socket.getaddrinfo", "urllib.Request", "os.fork", "os.forkpty"}
WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_TRUNC


class ConfineError(RuntimeError):
    pass


def _inside(p: Path, root: Path) -> bool:
    return p == root or root in p.parents


# --------------------------------------------------------------------------- layer 1: spec paths
def _check_path(value: str, base: Path, root: Path, where: str) -> Path:
    if value.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", value) or value.startswith("~"):
        raise ConfineError(f"{where}: absolute paths are not allowed ({value!r})")
    p = (base / value).resolve()
    if not _inside(p, root):
        raise ConfineError(f"{where}: path leaves the run directory ({value!r})")
    return p


def _module_file(module: str, root: Path) -> Path | None:
    parts = module.split(".")
    for cut in range(len(parts), 0, -1):
        rel = Path(*parts[:cut])
        for cand in (root / rel.with_suffix(".py"), root / rel / "__init__.py"):
            if cand.is_file():
                return cand
    return None


def check_spec(spec: Path, root: Path) -> list[str]:
    """Check SPEC and every YAML file it names. Returns the files checked; raises ConfineError."""
    root = root.resolve()
    todo, seen = [_check_path(str(spec), root, root, "spec")], []
    while todo:
        f = todo.pop()
        if f in seen:
            continue
        seen.append(f)
        if not f.is_file():
            continue
        try:
            doc = yaml.safe_load(f.read_text(encoding="utf-8"))
        except (yaml.YAMLError, UnicodeDecodeError) as exc:
            raise ConfineError(f"{f.name}: not readable YAML ({type(exc).__name__})") from None
        where = f.relative_to(root).as_posix()

        def walk(node: Any, key: str | None = None) -> None:
            if isinstance(node, dict):
                for k, v in node.items():
                    if k == "implementations" and isinstance(v, dict):
                        for lang, target in v.items():
                            if lang == "python":
                                module = str(target).rsplit(".", 1)[0]
                                mf = _module_file(module, root)
                                if mf is None or not _inside(mf.resolve(), root):
                                    raise ConfineError(f"{where}: python implementation {target!r} must be a module in the "
                                                       f"top directory of the run ({module.split('.')[0]}.py next to "
                                                       "inputs/ and specs/); standard-library and package callables "
                                                       "are not allowed")
                        continue
                    walk(v, str(k))
            elif isinstance(node, list):
                for v in node:
                    walk(v, key)
            elif isinstance(node, str) and PATHISH.search(node) and key not in ("label", "description", "name", "derivation"):
                p = _check_path(node, f.parent, root, where)
                if p.suffix.lower() in (".yaml", ".yml"):
                    todo.append(p)

        walk(doc)
    return [s.relative_to(root).as_posix() for s in seen]


# --------------------------------------------------------------------------- layer 2: audit hook
def python_roots() -> list[Path]:
    """Where the interpreter and installed packages live (read-only for the run)."""
    dirs = {sys.prefix, sys.base_prefix, sys.exec_prefix, sys.base_exec_prefix}
    dirs |= {v for k, v in sysconfig.get_paths().items() if k in ("stdlib", "platstdlib", "purelib", "platlib")}
    return sorted({Path(d).resolve() for d in dirs if d})


def install_guard(root: Path, read_roots: list[Path], blocked: list[str] | None = None) -> None:
    """Refuse Python-level file access outside the roots, and any subprocess or socket. Cannot be removed.
    Each refusal is also appended to BLOCKED (for the run's audit)."""
    root = root.resolve()
    readable = [root, *[r.resolve() for r in read_roots]]

    def allowed(path: Any, write: bool) -> bool:
        if isinstance(path, int) or path is None:
            return True
        try:
            p = Path(os.fsdecode(path))
        except TypeError:
            return True
        p = (p if p.is_absolute() else Path.cwd() / p).resolve()
        return _inside(p, root) if write else any(_inside(p, r) for r in readable)

    def refuse(what: str) -> None:
        if blocked is not None:
            blocked.append(what)
        raise PermissionError(f"blocked by the run guard: {what}")

    def hook(event: str, args: tuple[Any, ...]) -> None:
        if event == "open":
            path, mode, flags = args
            write = bool(mode and any(c in str(mode) for c in "wax+")) or bool(isinstance(flags, int) and flags & WRITE_FLAGS)
            if not allowed(path, write):
                refuse(f"{'write' if write else 'read'} outside the run directory")
        elif event in ("os.listdir", "os.scandir", "os.remove", "os.rename", "os.mkdir", "os.rmdir", "shutil.rmtree"):
            write = event not in ("os.listdir", "os.scandir")
            for a in args[:2]:
                if isinstance(a, (str, bytes, os.PathLike)) and not allowed(a, write):
                    refuse(f"{event} outside the run directory")
        elif event in BLOCKED_EVENTS or event.startswith("os.exec") or event.startswith("os.spawn"):
            refuse(event)

    sys.addaudithook(hook)
