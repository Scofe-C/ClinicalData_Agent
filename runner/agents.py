"""Agents the runner can drive. Each session gets one task message in the run's box and returns a Turn.

ClaudeCLIAgent: headless Claude Code with the configuration verified in P4a U4 (runner.sandbox.claude_argv).
ScriptedAgent: a Python callable that edits the box directly (tests; no tokens). It emits a transcript
in the same stream-json shape, so the audit and the run record treat both alike.
"""

from __future__ import annotations

import json
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from runner import sandbox


@dataclass
class Turn:
    transcript: str
    stderr: str
    returncode: int
    wall_s: float


class ClaudeCLIAgent:
    kind = "claude"

    def __init__(self, model: str, budget_usd: float, system_prompt: Path | None = None, timeout_s: int = 3600) -> None:
        self.model, self.budget_usd, self.system_prompt, self.timeout_s = model, budget_usd, system_prompt, timeout_s

    def run(self, b: sandbox.Box, prompt: str) -> Turn:
        t0 = time.monotonic()
        argv = sandbox.claude_argv(prompt, self.model, self.budget_usd, self.system_prompt)
        try:
            p = subprocess.run(argv, cwd=b.box, env=sandbox.agent_env(b), capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=self.timeout_s)
            return Turn(p.stdout, p.stderr[-4000:], p.returncode, time.monotonic() - t0)
        except subprocess.TimeoutExpired as exc:
            out = exc.stdout.decode("utf-8", "replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
            return Turn(out, "timeout", -1, time.monotonic() - t0)


Step = Callable[[sandbox.Box, int, str], None]


class ScriptedAgent:
    """Calls STEP(box, session_index, prompt) once per session; records the prompts it was given."""
    kind = "scripted"
    model = "scripted"

    def __init__(self, step: Step) -> None:
        self.step, self.prompts = step, []

    def run(self, b: sandbox.Box, prompt: str) -> Turn:
        t0 = time.monotonic()
        self.prompts.append(prompt)
        self.step(b, len(self.prompts) - 1, prompt)
        events = [
            {"type": "assistant", "message": {"content": [{"type": "text", "text": "scripted session"}]}},
            {"type": "result", "subtype": "success", "is_error": False, "num_turns": 1, "duration_ms": 0,
             "total_cost_usd": 0.0, "permission_denials": [], "stop_reason": "end_turn",
             "usage": {"input_tokens": 0, "output_tokens": 0, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0},
             "modelUsage": {self.model: {"inputTokens": 0, "outputTokens": 0, "cacheReadInputTokens": 0,
                                         "cacheCreationInputTokens": 0, "costUSD": 0.0}}},
        ]
        return Turn("\n".join(json.dumps(e) for e in events) + "\n", "", 0, time.monotonic() - t0)
