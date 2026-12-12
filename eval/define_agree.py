"""Judge-side agreement of an agent's define.xml with the expected analysis data (stage 2; never shown to agents).

The expected data is right by construction, so a declaration it contradicts is wrong. Per expected variable in the
zero-diff scope (values-free counts):
  described   the define has an ItemRef for it
  type        DataType fits the expected column type (text / integer or float / date / datetime)
  length      a text Length is at least the longest expected value
  mandatory   Mandatory = Yes only where the expected column has no missing value; keys are Mandatory = Yes
  codelist    where the pilot study's own ADaM define binds the variable to a codelist (judge-side, the overlap with
              our data), the agent declares a codelist that holds every expected value
  keys        the KeySequence columns identify the expected records
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import polars as pl

from tools import define_check

KINDS = {"text": "text", "integer": "number", "float": "number", "date": "date", "datetime": "datetime"}


def _kind(dtype: pl.DataType) -> str:
    if dtype == pl.String:
        return "text"
    if dtype.is_numeric():
        return "number"
    if dtype == pl.Date:
        return "date"
    if isinstance(dtype, pl.Datetime):
        return "datetime"
    return "other"


def pilot_codelist_variables(pilot_define: Path | None) -> dict[str, set[str]]:
    """Variables the pilot study's ADaM define binds to a codelist, per dataset (lower-case)."""
    if pilot_define is None or not pilot_define.is_file():
        return {}
    d = define_check.read_define(pilot_define)
    return {ds: {c["name"] for c in m["items"] if c["codelist"]} for ds, m in d["datasets"].items()}


def agree(agent_define: Path | None, expected: dict[str, pl.DataFrame], columns: dict[str, list[str]],
          coded: dict[str, set[str]] | None = None) -> dict[str, Any]:
    """COLUMNS: the in-scope columns per dataset. Returns {dataset: {check: {checked, agree}}} and totals."""
    coded = coded or {}
    define = define_check.read_define(agent_define) if agent_define is not None and agent_define.is_file() else None
    out: dict[str, dict[str, dict[str, int]]] = {}
    for ds, df in sorted(expected.items()):
        counts = {k: {"checked": 0, "agree": 0} for k in ("described", "type", "length", "mandatory", "codelist", "keys")}

        def mark(check: str, ok: bool) -> None:
            counts[check]["checked"] += 1
            counts[check]["agree"] += int(ok)

        meta = (define or {"datasets": {}})["datasets"].get(ds)
        items = {c["name"]: c for c in meta["items"]} if meta else {}
        for col in columns.get(ds, []):
            c = items.get(col)
            mark("described", c is not None)
            if c is None:
                continue
            s = df[col]
            declared, actual = KINDS.get(c["data_type"] or "", "?"), _kind(s.dtype)
            # ADaM numeric dates: a date or datetime declared integer/float is the usual define convention
            mark("type", declared == actual or (declared == "number" and actual in ("date", "datetime")))
            if s.dtype == pl.String and s.drop_nulls().len():
                longest = int(s.drop_nulls().str.len_chars().max())
                mark("length", c["length"] is not None and c["length"] >= longest)
            if c["mandatory"] or c["key"]:
                mark("mandatory", s.null_count() == 0 and (c["mandatory"] or not c["key"]))
            if col in coded.get(ds, set()):
                allowed = set((define or {}).get("codelists", {}).get(c["codelist"] or "", []))
                values = {str(v) for v in s.drop_nulls().unique().to_list()}
                mark("codelist", bool(c["codelist"]) and values <= allowed)
        if meta and meta["keys"] and all(k in df.columns for k in meta["keys"]):
            mark("keys", df.select(meta["keys"]).unique().height == df.height)
        elif meta is not None:
            mark("keys", False)
        out[ds] = counts
    total = {k: {"checked": sum(v[k]["checked"] for v in out.values()), "agree": sum(v[k]["agree"] for v in out.values())}
             for k in ("described", "type", "length", "mandatory", "codelist", "keys")}
    checked = sum(t["checked"] for t in total.values())
    return {"define_present": define is not None, "by_dataset": out, "total": total,
            "agreement": round(sum(t["agree"] for t in total.values()) / checked, 6) if checked else None}
