"""Agent-side launcher for the run's tools: `ctool <profile|engine|card> ARGS...`.

The runner copies tools/ to a tool home outside the run directory and writes a `ctool` wrapper
that sets CLINICAL_AGENT_ROOT and starts `python -I tools/launch.py`. So:
- the agent cannot edit the tools (they are outside its writable directory);
- modules in the run directory cannot shadow the standard library or packages
  (-I keeps the working directory off sys.path; the run root is appended last, only so the
  engine can import the agent's own function implementations);
- engine specs are checked for paths and implementations (tools.confine.check_spec);
- an audit hook refuses file access outside the run and tool home, subprocesses and sockets.
"""

from __future__ import annotations

import importlib
import json
import os
import sys
from pathlib import Path

TOOLS = {"profile": "tools.profile", "engine": "tools.engine", "card": "tools.card", "schema": "tools.schema"}
ROOT_ENV = "CLINICAL_AGENT_ROOT"
LOG_ENV = "CLINICAL_AGENT_LOG"        # set by the wrapper: a file outside the run directory
CALLER_ENV = "CLINICAL_TOOL_CALLER"   # "runner" when the runner itself calls a tool


def main(argv: list[str]) -> int:
    home = Path(__file__).resolve().parent.parent
    if not argv or argv[0] not in TOOLS:
        sys.stdout.write(json.dumps({"error": f"usage: ctool <{'|'.join(TOOLS)}> ARGS..."}) + "\n")
        return 2
    root_s = os.environ.get(ROOT_ENV)
    if not root_s:
        sys.stdout.write(json.dumps({"error": f"{ROOT_ENV} is not set"}) + "\n")
        return 2
    root = Path(root_s).resolve()
    sys.dont_write_bytecode = True   # no .pyc writes into the read-only tool home (or the run directory)
    for stream in (sys.stdout, sys.stderr):   # one encoding on every platform (Windows defaults to the ANSI code page)
        stream.reconfigure(encoding="utf-8")
    sys.path[:] = [str(home)] + [p for p in sys.path if p and Path(p).resolve() != root] + [str(root)]
    os.chdir(root)
    from tools import confine

    # open the call log before the guard exists: the guard checks opens, so later writes go through
    log = open(os.environ[LOG_ENV], "a", encoding="utf-8") if os.environ.get(LOG_ENV) else None   # noqa: SIM115
    entry = {"caller": os.environ.get(CALLER_ENV, "agent"), "args": argv}
    code = 2
    try:
        code = _dispatch(argv, root, home, confine, entry)
        return code
    finally:
        entry["exit"] = code
        if log is not None:
            log.write(json.dumps(entry, ensure_ascii=False) + "\n")
            log.close()


def _dispatch(argv: list[str], root: Path, home: Path, confine: object, entry: dict) -> int:
    module = importlib.import_module(TOOLS[argv[0]])
    args = argv[1:]
    if argv[0] == "engine" and len(args) >= 2 and args[0] in ("check", "run", "submission"):
        try:
            confine.check_spec(Path(args[1]), root)
        except confine.ConfineError as exc:
            entry["refused"] = str(exc)
            sys.stdout.write(json.dumps({"status": "refused", "error": str(exc)}) + "\n")
            return 2
    blocked: list[str] = []
    confine.install_guard(root, [home, *confine.python_roots()], blocked)
    try:
        return int(module.main(args) or 0)
    finally:
        if blocked:   # in the call log (authoritative) and on stderr (for the caller)
            entry["guard_blocked"] = sorted(set(blocked))
            sys.stderr.write(json.dumps({"guard_blocked": sorted(set(blocked)), "count": len(blocked)}) + "\n")


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
