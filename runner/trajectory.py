"""Step-by-step trajectory of an agent session, for learning how agents work (owner request, P4a U6).

From a session's stream-json transcript: each tool call with its target (path, pattern or command; never file
contents), its outcome (ok, error, denied) and how much text it returned. Written as trajectory.md beside the
session in the run directory (outside the repo); the run record keeps only the counts (`summary`).
Engine results add their issue codes (`RULE-n:condition`, e.g. `NAME-3:unknown_field`): which engine errors the
agent kept hitting (P4b U0b). Only codes that match a fixed pattern are kept, so no data value can pass.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from typing import Any

from runner import audit

TARGET_FIELDS = ("file_path", "path", "pattern", "command", "glob")
RULE = re.compile(r"^[A-Z]+-\d{1,4}$")
CONDITION = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


def issue_codes(text: str) -> list[str]:
    """`RULE-n:condition` of every issue in a `ctool engine` result (its JSON follows a log prefix)."""
    i = text.find("{")
    try:
        doc = json.loads(text[i:]) if i >= 0 else None
    except json.JSONDecodeError:
        return []
    out = []
    for iss in ((doc.get("issues") or []) if isinstance(doc, dict) else []):
        rule, cond = (iss.get("rule"), iss.get("condition")) if isinstance(iss, dict) else (None, None)
        if isinstance(rule, str) and RULE.match(rule):
            out.append(rule + (":" + cond if isinstance(cond, str) and CONDITION.match(cond) else ""))
    return out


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
                call = calls[c["tool_use_id"]]
                call.update(outcome="error" if c.get("is_error") else "ok", returned_chars=len(text))
                if call["phase"] == "engine":
                    raw = body if isinstance(body, str) else "".join(
                        x.get("text", "") for x in body or [] if isinstance(x, dict))
                    call["issue_codes"] = issue_codes(raw)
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
            "engine_calls": sum(s["phase"] == "engine" for s in st),
            "engine_issue_codes": dict(Counter(c for s in st for c in s.get("issue_codes", [])).most_common())}


def markdown(title: str, st: list[dict[str, Any]]) -> str:
    sm = summary(st)
    lines = [f"# {title}", "", f"{sm['steps']} steps; by phase {sm['by_phase']}; by outcome {sm['by_outcome']}.", "",
             f"Engine issue codes: {sm['engine_issue_codes'] or 'none'}.", "",
             "| # | phase | tool | target | outcome | returned chars |", "|---|---|---|---|---|---|"]
    for s in st:
        tgt = s["target"].replace("|", "\\|")
        lines.append(f"| {s['step']} | {s['phase']} | {s['tool']} | `{tgt}` | {s['outcome']} | {s['returned_chars']} |")
    return "\n".join(lines) + "\n"
