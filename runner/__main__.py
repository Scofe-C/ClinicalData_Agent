"""uv run --env-file .env python -m runner --config experiments/<name>.yaml

Runs one experiment config with headless Claude Code (runner.loop). Prints the values-free summary.
The test variant is refused (sealed until the experiment ends; there is no flag for it in P4).
Exit status: 0 valid run, 1 invalid run record, 2 usage or setup error.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from runner import config, loop
from runner.agents import ClaudeCLIAgent


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="runner", description=__doc__.splitlines()[0])
    parser.add_argument("--config", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        cfg = config.load(args.config)
        if cfg.agent != "claude":
            raise config.ConfigError("the command line runs agent: claude only (scripted agents are for tests)")
        ref = os.environ.get("REFERENCE_DIR")
        if not ref:
            raise loop.RunnerError("REFERENCE_DIR is not set (use uv run --env-file .env)")
        system = loop.REPO / cfg.agent_prompt if cfg.agent_prompt else None
        lookup = ClaudeCLIAgent(cfg.model, cfg.budget_usd, loop.REPO / cfg.lookup_prompt) if cfg.lookup_prompt else None
        record = loop.run(cfg, ClaudeCLIAgent(cfg.model, cfg.budget_usd, system), Path(ref), lookup_agent=lookup)
    except (config.ConfigError, loop.RunnerError) as exc:
        sys.stdout.write(json.dumps({"error": str(exc)}) + "\n")
        return 2
    sys.stdout.write(json.dumps({k: record[k] for k in ("run_id", "valid", "invalid_reasons", "result", "tokens", "cost_usd")},
                                indent=1) + "\n")
    return 0 if record["valid"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
