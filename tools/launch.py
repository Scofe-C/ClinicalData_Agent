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

TOOLS = {"profile": "tools.profile", "engine": "tools.engine", "card": "tools.card"}
ROOT_ENV = "CLINICAL_AGENT_ROOT"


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
    sys.path[:] = [str(home)] + [p for p in sys.path if p and Path(p).resolve() != root] + [str(root)]
    os.chdir(root)
    from tools import confine

    module = importlib.import_module(TOOLS[argv[0]])
    args = argv[1:]
    if argv[0] == "engine" and len(args) >= 2 and args[0] in ("check", "run"):
        try:
            confine.check_spec(Path(args[1]), root)
        except confine.ConfineError as exc:
            sys.stdout.write(json.dumps({"status": "refused", "error": str(exc)}) + "\n")
            return 2
    blocked: list[str] = []
    confine.install_guard(root, [home, *confine.python_roots()], blocked)
    try:
        return int(module.main(args) or 0)
    finally:
        if blocked:   # one line for the run's audit (the runner collects stderr)
            sys.stderr.write(json.dumps({"guard_blocked": sorted(set(blocked)), "count": len(blocked)}) + "\n")


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
