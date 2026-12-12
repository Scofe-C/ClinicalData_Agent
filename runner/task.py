"""The per-round task message an agent receives (template: agent/prompts/task-stage1.v<n>.md).

What each part may contain (owner rulings, P4a U5):
- knowledge: only from R2 on (the knowledge layer is the variable R2 measures);
- check feedback inside a round: the engine's and CORE's own output, nothing from the comparison;
- a later round: only that the previous round was not accepted, plus engine and CORE output;
- R3 only: counterexamples {key, var, out, expected} (never the spec, never on the sealed test variant).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
TEMPLATE = REPO / "agent" / "prompts" / "task-stage1.v1.md"
MAX_ISSUES = 25

KNOWLEDGE = """- `knowledge/excerpts/`: excerpts of the standards (SDTMIG, ADaMIG and related), with their sources.
- `knowledge/notes/{dataset}.md` (if present): excerpts a colleague collected for {DATASET}, with sources.
- `ctool profile <file> --ties`: also lists records of one group that share a date value.
"""
PRECHECK = """- `inputs/precheck/listing.md` (also `listing.parquet`): a data review listing from a fixed set of checks a data
  manager ran on the snapshot (no AI). Each row is a finding: check, subject, visit, form, item, value, problem, suggestion.
  No value was changed. A finding is something to look at, not a ruling: decide each with the rules and rulings, and
  put what it means for {DATASET} in the card. A finding with study subject `*` is about the whole study.
"""
LOOKUP_TASK = "Dataset: {DATASET}. Write `knowledge/notes/{dataset}.md` as your instructions describe, then stop.\n"


def engine_lines(result: dict[str, Any] | None) -> list[str]:
    if not result:
        return ["- Engine: no result (the spec could not be run)."]
    lines = [f"- Engine: {result.get('status')}."]
    if result.get("error"):
        lines.append(f"  - {result['error']}")
    for i in (result.get("issues") or [])[:MAX_ISSUES]:
        lines.append(f"  - {i.get('severity')} {i.get('rule') or i.get('condition')}: {i.get('message')}"
                     + (f" ({i['file']})" if i.get("file") else ""))
    extra = len(result.get("issues") or []) - MAX_ISSUES
    if extra > 0:
        lines.append(f"  - and {extra} more issues.")
    return lines


def core_lines(summary: dict[str, Any] | None, conformance: str = "CORE") -> list[str]:
    if not summary:
        return [f"- Conformance ({conformance}): not run (no output dataset)."]
    issues = summary.get("issues") or []
    lines = [f"- Conformance ({conformance}): {len(issues)} rule finding(s)."]
    for i in issues[:MAX_ISSUES]:
        lines.append(f"  - {i.get('core_id')} ({i.get('cdisc_rule_id')}) on {i.get('dataset')}: {i.get('message')} "
                     f"[{i.get('issues')} record(s)]")
    return lines


def compose(dataset: str, round_no: int, max_rounds: int, *, knowledge: bool, checks: tuple[dict | None, dict | None] | None,
            previous: tuple[dict | None, dict | None] | None, counterexamples: list[dict[str, Any]] | None,
            template: Path = TEMPLATE, conformance: str = "CORE", precheck: bool = False) -> str:
    """The message for one agent session. CHECKS: (engine, CORE) on the current spec inside this round.
    PREVIOUS: (engine, CORE) at the end of the previous, not accepted, round."""
    parts: list[str] = []
    if previous is not None:
        parts += ["", "## Previous round", f"Round {round_no - 1} was not accepted. Its final checks:",
                  *engine_lines(previous[0]), *core_lines(previous[1], conformance)]
    if counterexamples:
        parts += ["", "## Records where your output differs from the expected output",
                  "Each item: the record key, the variable, your value, the expected value. "
                  "With variable null, a whole record is missing from your output or is not expected.", "```json",
                  json.dumps(counterexamples, indent=1, ensure_ascii=False), "```"]
    if checks is not None:
        parts += ["", "## Checks on your current spec", *engine_lines(checks[0]), *core_lines(checks[1], conformance),
                  "Revise the spec and the card where these checks show a problem; then stop."]
    text = template.read_text(encoding="utf-8")
    return text.format(DATASET=dataset.upper(), dataset=dataset, round=round_no, max_rounds=max_rounds,
                       knowledge=KNOWLEDGE.format(dataset=dataset, DATASET=dataset.upper()) if knowledge else "",
                       precheck=PRECHECK.format(DATASET=dataset.upper()) if precheck else "",
                       feedback="\n".join(parts))


def lookup(dataset: str) -> str:
    return LOOKUP_TASK.format(dataset=dataset, DATASET=dataset.upper())
