"""Step-by-step trajectory of an agent session, for learning how agents work (owner request, P4a U6).

From a session's stream-json transcript: each tool call with its target (path, pattern or command; never file
contents), its outcome (ok, error, denied) and how much text it returned. Written as trajectory.md beside the
session in the run directory (outside the repo); the run record keeps only the counts (`summary`).
"""

from __future__ import annotations

import json
from collections import Counter
from typing import Any

from runner import audit

TARGET_FIELDS = ("file_path", "path", "pattern", "command", "glob")


def _target(inp: dict[str, Any]) -> str:
    for k in TARGET_FIELDS:
        if isinstance(inp.get(k), str):
            return " ".join(inp[k].split())[:160]
    return ""


def phase(tool: str, target: str) -> str:
    t = target.lower()
    if tool == "Bash":
        if "ctool engine" in t:
            return "engine"
        if "ctool card" in t:
            return "card"
        if "ctool profile" in t:
            return "profile"
        if "ctool schema" in t:
            return "schema-lookup"
        return "other-shell"
    if tool in ("Write", "Edit"):
        return "card-write" if "cards/" in t else "write"
    if "schemas/" in t:
        return "read-schema"
    if "inputs/" in t:
        return "read-inputs"
    if "decisions/" in t or "rules/" in t or "knowledge/" in t:
        return "read-rules"
    return "read-other"


def steps(transcript: str) -> list[dict[str, Any]]:
    calls: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    denied: set[str] = set()
    for e in audit.events(transcript):
        msg = e.get("message") if isinstance(e.get("message"), dict) else {}
        for c in msg.get("content", []) if isinstance(msg.get("content"), list) else []:
            if c.get("type") == "tool_use":
                inp = c.get("input") if isinstance(c.get("input"), dict) else {}
                tgt = _target(inp)
                calls[c["id"]] = {"tool": c.get("name"), "target": tgt, "phase": phase(str(c.get("name")), tgt),
                                  "outcome": "no result", "returned_chars": 0}
                order.append(c["id"])
            elif c.get("type") == "tool_result" and c.get("tool_use_id") in calls:
                body = c.get("content")
                text = body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)
                calls[c["tool_use_id"]].update(outcome="error" if c.get("is_error") else "ok", returned_chars=len(text))
        if e.get("type") == "result":
            denied |= {d.get("tool_use_id") for d in e.get("permission_denials") or []}
    out = []
    for i, cid in enumerate(order, 1):
        s = calls[cid] | {"step": i}
        if cid in denied:
            s["outcome"] = "denied"
        out.append(s)
    return out


def summary(st: list[dict[str, Any]]) -> dict[str, Any]:
    return {"steps": len(st), "by_phase": dict(sorted(Counter(s["phase"] for s in st).items())),
            "by_outcome": dict(sorted(Counter(s["outcome"] for s in st).items())),
            "returned_chars_by_phase": dict(sorted((p, sum(s["returned_chars"] for s in st if s["phase"] == p))
                                                   for p in {s["phase"] for s in st})),
            "engine_calls": sum(s["phase"] == "engine" for s in st)}


def markdown(title: str, st: list[dict[str, Any]]) -> str:
    sm = summary(st)
    lines = [f"# {title}", "", f"{sm['steps']} steps; by phase {sm['by_phase']}; by outcome {sm['by_outcome']}.", "",
             "| # | phase | tool | target | outcome | returned chars |", "|---|---|---|---|---|---|"]
    for s in st:
        tgt = s["target"].replace("|", "\\|")
        lines.append(f"| {s['step']} | {s['phase']} | {s['tool']} | `{tgt}` | {s['outcome']} | {s['returned_chars']} |")
    return "\n".join(lines) + "\n"
