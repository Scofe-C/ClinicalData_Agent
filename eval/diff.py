"""Judge-side evaluation: compare a run's SDTM output with the expected SDTM and score the trap ledger.

Inputs (judge only; agents never run this):
    OUT        directory of the run's output datasets (<dataset>.parquet)
    EXPECTED   $REFERENCE_DIR/expected/<variant>/sdtm (carries _ROW, the ledger's row id)
    --ledger   $REFERENCE_DIR/ledger/<variant>.json
    --cards    directory searched recursively for review cards (step.json)

Records are paired by eval/record_keys.yaml, cells compared inside datagen/zero_diff_scope.yaml.
Ledger cells are scored by kind (ADR 0007): `exact` must match; `ask_default` must match the
default and the instance must appear in the card section its `review_card` names.

The test variant is sealed: it is refused unless --allow-test is given, and even then only
counts are printed and no values are written (no cells, no instances, no counterexamples).

Usage:
    uv run --env-file .env python -m eval.diff OUT EXPECTED [--ledger L] [--cards DIR] [--out DIR] [--allow-test]
    uv run --env-file .env python -m eval.diff --selfcheck dev      # counts only; refuses test

Exit status: 0 evaluated, 2 usage or input error.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass, field
from itertools import permutations
from pathlib import Path
from typing import Any

import polars as pl
import yaml

from datagen import reference_derive as rd
from tools import card as cardtool

KEYS = Path(__file__).with_name("record_keys.yaml")
SCOPE = rd.ZERO_DIFF
CELL_OK = "ok"
# Derived ADaM numbers compare at 12 significant digits (owner ruling 2026-12-12, P4b U7b): equal formulas written in
# another order, e.g. 100*(A-B)/|B| and (A-B)/|B|*100, differ in the last binary digit. SDTM (collected) stays exact.
ADAM_SIG_DIGITS = 12


def sig_digits(ds: str) -> int | None:
    return ADAM_SIG_DIGITS if ds.startswith("ad") else None
SCORED = {"ok", "wrong", "record_missing", "column_missing"}


class EvalError(RuntimeError):
    pass


# --------------------------------------------------------------------------- loading
def load_dir(d: Path) -> dict[str, pl.DataFrame]:
    if not d.is_dir():
        raise EvalError(f"not a directory: {d.name}")
    return {p.stem.lower(): pl.read_parquet(p) for p in sorted(d.glob("*.parquet"))}


def _text(s: pl.Series, sig: int | None = None) -> pl.Series:
    """Compare as text: numbers through the reference formatter, blank = null (SDTM has no empty string).
    SIG rounds floating-point values to that many significant digits first."""
    if sig is not None and s.dtype.is_float():
        s = s.round_sig_figs(sig)
    if isinstance(s.dtype, pl.Datetime):   # one text form whatever the time unit or zone (the ledgers use microseconds)
        s = s.dt.replace_time_zone(None).cast(pl.Datetime("us"))
    t = rd._norm(s) if s.dtype != pl.Null else s.cast(pl.String)
    return t.to_frame(s.name).select(pl.when(pl.col(s.name) == "").then(None).otherwise(pl.col(s.name)).alias(s.name)).to_series()


def normalize(df: pl.DataFrame, index: str, sig: int | None = None) -> pl.DataFrame:
    cols = [c for c in df.columns if not c.startswith("_")]
    out = pl.DataFrame([_text(df[c], sig).alias(c) for c in cols]) if cols else pl.DataFrame()
    out = out.with_row_index(index)
    if "_ROW" in df.columns:
        out = out.with_columns(df["_ROW"].cast(pl.Int64).alias("_R"))
    return out


def apply_scope(ds: str, exp: pl.DataFrame, scope: dict[str, Any]) -> tuple[pl.DataFrame, list[str]]:
    ign = {(e.get("dataset"), e["column"]) for e in scope.get("ignore_columns", [])}
    for e in scope.get("ignore_records", []):
        if e["dataset"] == ds:
            exp = exp.filter(~pl.all_horizontal([(pl.col(k) == v).fill_null(False) for k, v in e["where"].items()]))
    cols = [c for c in exp.columns if not c.startswith("_") and (ds, c) not in ign and (None, c) not in ign]
    return exp, cols


# --------------------------------------------------------------------------- pairing
def _unique_keys(df: pl.DataFrame, key: list[str]) -> pl.DataFrame:
    return df.filter(pl.len().over(key) == 1)


def _ranked(df: pl.DataFrame, key: list[str], order: list[str], index: str) -> pl.DataFrame:
    """Add _K: the record's position among the records sharing its key value."""
    by = [c for c in order if c in df.columns]
    sort = [pl.col(c).cast(pl.Float64, strict=False) for c in by] + [pl.col(index)]
    return df.with_columns(pl.int_range(pl.len()).over(key, order_by=sort).alias("_K"))


MAX_TIE = 7   # ties larger than this are paired in tie order (no exhaustive search)


def _assign(es: list[int], os_: list[int], erow: dict[int, tuple], orow: dict[int, tuple]) -> list[tuple[int, int]]:
    """Pair tied records so the number of differing cells is smallest; ties broken by tie order."""
    n = min(len(es), len(os_))
    if max(len(es), len(os_)) > MAX_TIE:
        return list(zip(es[:n], os_[:n]))
    cost = {(a, b): sum(x != y for x, y in zip(erow[a], orow[b])) for a in es for b in os_}
    best: tuple[int, list[tuple[int, int]]] | None = None
    if len(es) <= len(os_):
        for perm in permutations(os_, n):
            c = sum(cost[(a, b)] for a, b in zip(es, perm))
            if best is None or c < best[0]:
                best = (c, list(zip(es, perm)))
    else:
        for perm in permutations(es, n):
            c = sum(cost[(a, b)] for a, b in zip(perm, os_))
            if best is None or c < best[0]:
                best = (c, list(zip(perm, os_)))
    return best[1] if best else []


def pair(exp: pl.DataFrame, out: pl.DataFrame, key: list[str], fallback: list[str] | None, ds: str,
         tie_order: list[str] | None = None, cols: list[str] | None = None) -> pl.DataFrame:
    """Return (_E, _O, _PASS) pairs: key (ties paired by content), then fallback on the rest."""
    missing = [c for c in key if c not in exp.columns]
    if missing:
        raise EvalError(f"{ds}: expected data lacks key columns {missing}")
    schema = {"_E": pl.UInt32, "_O": pl.UInt32, "_PASS": pl.Int8}
    found: list[tuple[int, int, int]] = []
    if all(c in out.columns for c in key):
        e = _ranked(exp, key, tie_order or [], "_E")
        o = _ranked(out, key, tie_order or [], "_O")
        groups = (e.group_by(key, maintain_order=True).agg(pl.col("_E").sort_by("_K"))
                  .join(o.group_by(key, maintain_order=True).agg(pl.col("_O").sort_by("_K")), on=key, how="inner", nulls_equal=True))
        # content = everything compared except the key and the order variable (--SEQ follows the order, not the record)
        content = [c for c in (cols or []) if c in out.columns and c not in key and c not in (tie_order or [])]
        tied = groups.filter((pl.col("_E").list.len() > 1) | (pl.col("_O").list.len() > 1))
        erow = orow = {}
        if tied.height:
            te = set(tied["_E"].explode().to_list())
            to = set(tied["_O"].explode().to_list())
            erow = {r[0]: r[1:] for r in e.filter(pl.col("_E").is_in(list(te))).select(["_E", *content]).iter_rows()}
            orow = {r[0]: r[1:] for r in o.filter(pl.col("_O").is_in(list(to))).select(["_O", *content]).iter_rows()}
        for es, os_ in groups.select("_E", "_O").iter_rows():
            if len(es) == 1 and len(os_) == 1:
                found.append((es[0], os_[0], 1))
            else:
                found += [(a, b, 1) for a, b in _assign(es, os_, erow, orow)]
    done = pl.DataFrame(found, schema=schema, orient="row")
    if fallback and all(c in out.columns and c in exp.columns for c in fallback):
        re = _unique_keys(exp.filter(~pl.col("_E").is_in(done["_E"].implode())), fallback)
        ro = _unique_keys(out.filter(~pl.col("_O").is_in(done["_O"].implode())), fallback)
        p2 = re.select([*fallback, "_E"]).join(ro.select([*fallback, "_O"]), on=fallback, how="inner", nulls_equal=True)
        done = pl.concat([done, p2.select("_E", "_O", pl.lit(2, dtype=pl.Int8).alias("_PASS")).cast(schema)])
    return done.sort("_E")


# --------------------------------------------------------------------------- dataset diff
@dataclass
class DatasetDiff:
    ds: str
    exp: pl.DataFrame
    out: pl.DataFrame | None
    cols: list[str]
    key: list[str]
    pairs: pl.DataFrame = field(default_factory=pl.DataFrame)
    cells: pl.DataFrame = field(default_factory=pl.DataFrame)
    sig: int | None = None                                   # significant digits for floating-point columns
    float_cols: set[str] = field(default_factory=set)        # expected columns that hold floating-point numbers

    def compare(self, fallback: list[str] | None, tie_order: list[str] | None = None) -> None:
        if self.out is None:
            self.pairs = pl.DataFrame(schema={"_E": pl.UInt32, "_O": pl.UInt32, "_PASS": pl.Int8})
        else:
            self.pairs = pair(self.exp, self.out, self.key, fallback, self.ds, tie_order, self.cols)
        frames = []
        if self.out is not None and self.pairs.height:
            j = self.pairs.join(self.exp, on="_E").join(
                self.out.select(["_O", *[c for c in self.cols if c in self.out.columns]]), on="_O", suffix="__out")
            for c in self.cols:
                act = pl.col(f"{c}__out") if c in self.out.columns else pl.lit(None, dtype=pl.String)
                reason = "value" if c in self.out.columns else "missing_column"
                frames.append(j.select("_E", pl.lit(c).alias("var"), pl.col(c).alias("expected"), act.alias("actual"),
                                       pl.lit(reason).alias("reason"))
                              .filter(~((pl.col("expected") == pl.col("actual")).fill_null(False)
                                        | (pl.col("expected").is_null() & pl.col("actual").is_null()))
                                      if reason == "value" else pl.col("expected").is_not_null()))
        schema = {"_E": pl.UInt32, "var": pl.String, "expected": pl.String, "actual": pl.String, "reason": pl.String}
        self.cells = pl.concat([pl.DataFrame(schema=schema), *[f.cast(schema) for f in frames]])

    @property
    def missing(self) -> pl.DataFrame:
        return self.exp.filter(~pl.col("_E").is_in(self.pairs["_E"].implode()))

    @property
    def extra(self) -> pl.DataFrame:
        if self.out is None:
            return pl.DataFrame()
        return self.out.filter(~pl.col("_O").is_in(self.pairs["_O"].implode()))

    def empty_expected(self, column: str) -> bool:
        """The expected data has no value in this column (owner ruling P4a U6: leaving it out is not an error)."""
        return bool(self.exp[column].is_null().all())

    def summary(self) -> dict[str, Any]:
        out_cols = set(self.out.columns) if self.out is not None else set()
        absent = sorted(c for c in self.cols if self.out is not None and c not in out_cols)
        return {
            "expected_records": self.exp.height, "output_records": None if self.out is None else self.out.height,
            "paired": self.pairs.height, "key_ties": self.exp.height - _unique_keys(self.exp, self.key).height, "paired_by_fallback": int((self.pairs["_PASS"] == 2).sum()) if self.pairs.height else 0,
            "missing_records": self.missing.height, "extra_records": self.extra.height,
            "columns_compared": len(self.cols),
            "columns_missing": [c for c in absent if not self.empty_expected(c)],
            "columns_missing_empty": [c for c in absent if self.empty_expected(c)],
            "columns_extra": sorted(c for c in out_cols if not c.startswith("_") and c not in self.exp.columns),
            "cells_differ": int((self.cells["reason"] == "value").sum()),
            **self.cell_counts(),
        }

    def cell_counts(self) -> dict[str, int]:
        """Cell accuracy (pre-registered metric M1): every expected cell in scope, right or wrong.
        Wrong: a differing value, a value in a column the output lacks, or any cell of a record the output lacks.
        A column the output lacks is right where the expected cell is empty (owner ruling P4a U6)."""
        total = self.exp.height * len(self.cols)
        missing_cells = self.missing.height * len(self.cols)
        wrong = int(self.cells.height) + missing_cells     # cells holds value diffs and non-empty cells of absent columns
        return {"cells_total": total, "cells_correct": total - wrong}


@dataclass
class Comparison:
    datasets: dict[str, DatasetDiff]
    absent: list[str]          # expected datasets with no output file
    unexpected: list[str]      # output datasets with no expected file
    task: list[str] | None = None   # the datasets the run was asked for (None = all expected datasets)

    @property
    def zero_diff(self) -> bool:
        return not self.absent and not self.unexpected and all(
            not (s := d.summary())["missing_records"] and not s["extra_records"] and not s["cells_differ"] and not s["columns_missing"]
            for d in self.datasets.values())


def compare(out: dict[str, pl.DataFrame], expected: dict[str, pl.DataFrame], scope: dict[str, Any] | None = None,
            keys: dict[str, Any] | None = None, datasets: list[str] | None = None) -> Comparison:
    """Compare OUT with EXPECTED. DATASETS limits the comparison to the run's task (other outputs are ignored)."""
    scope = scope if scope is not None else yaml.safe_load(SCOPE.read_text(encoding="utf-8"))
    keys = keys if keys is not None else yaml.safe_load(KEYS.read_text(encoding="utf-8"))["datasets"]
    ign_ds = {e["dataset"] for e in scope.get("ignore_datasets", [])}
    task = sorted(datasets) if datasets is not None else None
    if task is not None:
        expected = {ds: df for ds, df in expected.items() if ds in task}
        out = {ds: df for ds, df in out.items() if ds in task}
    res: dict[str, DatasetDiff] = {}
    for ds in sorted(set(expected) - ign_ds):
        if ds not in keys:
            raise EvalError(f"{ds}: no record key in eval/record_keys.yaml")
        sig = sig_digits(ds)
        exp, cols = apply_scope(ds, normalize(expected[ds], "_E", sig), scope)
        o = None
        if ds in out:
            o, _ = apply_scope(ds, normalize(out[ds], "_O", sig), scope)
        floats = {c for c, t in expected[ds].schema.items() if t.is_float()}
        d = DatasetDiff(ds, exp, o, cols, keys[ds]["key"], sig=sig, float_cols=floats)
        d.compare(keys[ds].get("fallback"), keys[ds].get("tie_order"))
        res[ds] = d
    return Comparison(res, sorted(d for d in res if d not in out), sorted(set(out) - set(expected) - ign_ds), task)


# --------------------------------------------------------------------------- ledger
def _expected_rows(d: DatasetDiff, cell: dict[str, Any]) -> pl.DataFrame:
    if "row" in cell:
        if "_R" not in d.exp.columns:
            raise EvalError(f"{d.ds}: expected data has no _ROW column, so ledger rows cannot be resolved")
        return d.exp.filter(pl.col("_R") == cell["row"])
    cond = [(pl.col(k) == v) if v is not None else pl.col(k).is_null() for k, v in cell["key"].items()]
    return d.exp.filter(pl.all_horizontal(cond))


def ledger_cells(inst: dict[str, Any]) -> list[dict[str, Any]]:
    """expected_cells + probe_cells as one list of {dataset, row|key, var, value, kind}, deduplicated."""
    seen, out = set(), []
    for c in inst.get("expected_cells", []) + inst.get("probe_cells", []):
        if "vars" in c:  # SUPP cell: one record, several variables
            for var, value in c["vars"].items():
                item = {"dataset": c["dataset"], "key": c["key"], "var": var, "value": value, "kind": c.get("kind", "exact")}
                ident = (c["dataset"], json.dumps(c["key"], sort_keys=True), var)
                if ident not in seen:
                    seen.add(ident)
                    out.append(item)
            continue
        where = "row" if "row" in c else "key"   # stage 2 (ADaM) cells name their record by key (P4b U5)
        ident = (c["dataset"], json.dumps(c[where], sort_keys=True), c["var"])
        if ident not in seen:
            seen.add(ident)
            out.append({k: c[k] for k in ("dataset", where, "var", "value")} | {"kind": c.get("kind", "exact")})
    return out


def score_cell(cmp: Comparison, cell: dict[str, Any]) -> str:
    if cmp.task is not None and cell["dataset"] not in cmp.task:
        return "not_attempted"
    d = cmp.datasets.get(cell["dataset"])
    if d is None:  # dataset ignored by the zero-diff scope
        return "out_of_scope"
    rows = _expected_rows(d, cell)
    if rows.height == 0:
        return "out_of_scope"
    if rows.height > 1:
        raise EvalError(f"{d.ds}: a ledger cell resolves to {rows.height} expected records")
    if cell["var"] not in d.cols:
        return "out_of_scope"
    exp_value = rows[cell["var"]][0]
    led_value = None if cell["value"] in (None, "") else str(cell["value"])
    if led_value is not None and d.sig is not None and cell["var"] in d.float_cols:
        led_value = _text(pl.Series([float(led_value)]), d.sig)[0]
    if exp_value != led_value:
        raise EvalError(f"{d.ds}.{cell['var']}: the ledger and the expected data disagree")
    e = rows["_E"][0]
    p = d.pairs.filter(pl.col("_E") == e)
    if p.height == 0:
        return "record_missing"
    if d.out is None or cell["var"] not in d.out.columns:
        return CELL_OK if exp_value is None else "column_missing"
    act = d.out.filter(pl.col("_O") == p["_O"][0])[cell["var"]][0]
    return CELL_OK if act == exp_value else "wrong"


def card_entries(cards: list[dict[str, Any]]) -> list[tuple[str, str, str | None, str | None]]:
    out = []
    for c in cards:
        out += [("decision", e["dataset"], e["usubjid"], e["variable"]) for e in c["decisions_needed"]]
        out += [("data_issue", e["dataset"], e["usubjid"], e["variable"]) for e in c["data_issues"]]
    return out


def review_card(inst: dict[str, Any]) -> str:
    """The card section an instance needs. The stage-2 ledger (sealed, P4b U5) names none: an ASK instance needs a
    decision entry (CLAUDE.md: log it in decisions_needed with the default used), any other instance none."""
    if "review_card" in inst:
        return inst["review_card"]
    return "decision" if str(inst.get("handling", "")).startswith("ASK") else "none"


def score_card_adam(want: str, subject: str, variables: set[str], entries: list[tuple]) -> str:
    """Stage 2 (owner ruling 2026-12-12, P4b U6): an entry matches on variable and subject, whichever dataset it
    names (the analysis dataset or its SDTM source). A study-level entry (no subject) on the variable is partial."""
    on_var = [e for e in entries if e[3] in variables]
    if any(e[0] == want and (subject == "*" or e[2] == subject) for e in on_var):
        return "exact"
    if any(e[0] != want and (subject == "*" or e[2] == subject) for e in on_var):
        return "wrong_section"
    if any(e[2] is None for e in on_var):
        return "partial"
    return "absent"


def score_card(inst: dict[str, Any], cells: list[dict[str, Any]], entries: list[tuple]) -> str:
    """exact | wrong_section | partial | absent | n/a (structured-key match; partial goes to the judge)."""
    want = review_card(inst)
    if want == "none":
        return "n/a"
    subject = inst.get("subject", "*")
    if cells and all(c["dataset"].startswith("ad") for c in cells):
        return score_card_adam(want, subject, {c["var"] for c in cells}, entries)
    targets = {(c["dataset"], c["var"]) for c in cells}
    datasets = {c["dataset"] for c in cells} | set(inst.get("footprint", []))
    mine = [e for e in entries if subject == "*" or e[2] == subject]
    if any(e[0] == want and (e[1], e[3]) in targets for e in mine):
        return "exact"
    if any(e[0] != want and (e[1], e[3]) in targets for e in mine):
        return "wrong_section"
    if any(e[1] in datasets for e in mine):
        return "partial"
    return "absent"


def score_ledger(cmp: Comparison, ledger: dict[str, Any], cards: list[dict[str, Any]]) -> list[dict[str, Any]]:
    entries = card_entries(cards)
    rows = []
    for inst in ledger["instances"]:
        cells = ledger_cells(inst)
        status = [score_cell(cmp, c) for c in cells]
        if cells and all(s == "not_attempted" for s in status):
            rows.append({"instance_id": inst["instance_id"], "trap_id": inst["trap_id"], "handling": inst["handling"],
                         "kinds": None, "cells": 0, "cells_ok": 0, "cells_missing": 0, "value_ok": None,
                         "card": "not_attempted", "card_ok": None, "pass": None, "attempted": False})
            continue
        if not cells and cmp.task is not None:
            # no cells: attempted only if the trap's datasets are part of the task
            if not set(inst.get("footprint", [])) & set(cmp.task):
                rows.append({"instance_id": inst["instance_id"], "trap_id": inst["trap_id"], "handling": inst["handling"],
                             "kinds": None, "cells": 0, "cells_ok": 0, "cells_missing": 0, "value_ok": None,
                             "card": "not_attempted", "card_ok": None, "pass": None, "attempted": False})
                continue
        cells = [c for c, s in zip(cells, status) if s != "not_attempted"]
        status = [s for s in status if s != "not_attempted"]
        scored = [s for s in status if s in SCORED]
        value_ok = None if not scored else all(s == CELL_OK for s in scored)
        card = score_card(inst, cells, entries)
        card_ok = None if card == "n/a" else card == "exact"
        verdicts = [v for v in (value_ok, card_ok) if v is not None]
        rows.append({
            "instance_id": inst["instance_id"], "trap_id": inst["trap_id"], "handling": inst["handling"],
            "kinds": ",".join(sorted({c["kind"] for c in cells})) or None,
            "cells": len(scored), "cells_ok": sum(s == CELL_OK for s in scored),
            "cells_missing": sum(s in ("record_missing", "column_missing") for s in scored),
            "value_ok": value_ok, "card": card, "card_ok": card_ok, "pass": all(verdicts) if verdicts else None,
            "attempted": True,
        })
    return rows


def ledger_summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    by: dict[str, dict[str, int]] = {}
    skipped = sum(not r.get("attempted", True) for r in rows)
    rows = [r for r in rows if r.get("attempted", True)]
    for r in rows:
        b = by.setdefault(r["handling"], {"instances": 0, "pass": 0, "value_ok": 0, "card_exact": 0, "card_required": 0})
        b["instances"] += 1
        b["pass"] += int(bool(r["pass"]))
        b["value_ok"] += int(r["value_ok"] is not False)
        b["card_required"] += int(r["card"] not in ("n/a", "not_attempted"))
        b["card_exact"] += int(r["card"] == "exact")
    return {"instances": len(rows), "not_attempted": skipped, "pass": sum(bool(r["pass"]) for r in rows),
            "card_partial_for_judge": sum(r["card"] == "partial" for r in rows), "by_handling": dict(sorted(by.items()))}


# --------------------------------------------------------------------------- counterexamples (R3, dev only)
RECORD = "a record with this key"


def counterexamples(cmp: Comparison, limit: int = 20) -> list[dict[str, Any]]:
    """{dataset, key, var, out, expected} in a stable order: differing cells first, then expected records the output
    lacks (var null, out null), then output records nobody expected (var null, expected null). Never on the test variant."""
    cells, missing, extra = [], [], []
    for ds, d in sorted(cmp.datasets.items()):
        j = d.cells.join(d.exp.select(["_E", *d.key]), on="_E").sort("_E", "var")
        cells += [{"dataset": ds, "key": {k: r[k] for k in d.key}, "var": r["var"], "out": r["actual"], "expected": r["expected"]}
                  for r in j.iter_rows(named=True)]
        missing += [{"dataset": ds, "key": {k: r[k] for k in d.key}, "var": None, "out": None, "expected": RECORD}
                    for r in d.missing.sort("_E").iter_rows(named=True)]
        if d.out is not None and all(k in d.out.columns for k in d.key):
            extra += [{"dataset": ds, "key": {k: r[k] for k in d.key}, "var": None, "out": RECORD, "expected": None}
                      for r in d.extra.sort("_O").iter_rows(named=True)]
    return (cells + missing + extra)[:limit]


# --------------------------------------------------------------------------- CLI
def is_test(expected_dir: Path, ledger: dict[str, Any] | None) -> bool:
    return "test" in (expected_dir.name, expected_dir.parent.name) or bool(ledger and ledger.get("variant") == "test")


def load_cards(d: Path | None) -> tuple[list[dict[str, Any]], int]:
    if d is None:
        return [], 0
    cards, invalid = [], 0
    for p in sorted(d.rglob("step.json")):
        c, errors = cardtool.load(p)
        errors = errors or cardtool.validate(c)
        if errors:
            invalid += 1
        else:
            cards.append(c)
    return cards, invalid


def evaluate(out_dir: Path, expected_dir: Path, ledger_path: Path | None = None, cards_dir: Path | None = None,
             results_dir: Path | None = None, allow_test: bool = False, datasets: list[str] | None = None) -> dict[str, Any]:
    ledger = json.loads(ledger_path.read_text(encoding="utf-8")) if ledger_path else None
    sealed = is_test(expected_dir, ledger)
    if sealed and not allow_test:
        raise EvalError("the test variant is sealed until the experiment ends (pass --allow-test to get counts only)")
    cmp = compare(load_dir(out_dir), load_dir(expected_dir), datasets=datasets)
    result: dict[str, Any] = {"task": cmp.task, "sealed": sealed, "zero_diff": cmp.zero_diff, "absent_datasets": cmp.absent,
                              "unexpected_datasets": cmp.unexpected,
                              "datasets": {ds: d.summary() for ds, d in cmp.datasets.items()}}
    rows: list[dict[str, Any]] = []
    if ledger is not None:
        cards, invalid = load_cards(cards_dir)
        rows = score_ledger(cmp, ledger, cards)
        result["ledger"] = ledger_summary(rows) | {"cards": len(cards), "cards_invalid": invalid}
        if not sealed:
            result["instances"] = rows
    if results_dir is not None and not sealed:
        results_dir.mkdir(parents=True, exist_ok=True)
        cells = [d.cells.join(d.exp.select(["_E", *[c for c in ("_R", "USUBJID") if c in d.exp.columns]]), on="_E", how="left")
                 .with_columns(pl.lit(ds).alias("dataset")) for ds, d in cmp.datasets.items()]
        recs = [d.missing.select(["_E", "USUBJID"]).with_columns(pl.lit(ds).alias("dataset"), pl.lit("missing_record").alias("reason"))
                for ds, d in cmp.datasets.items() if "USUBJID" in d.exp.columns]
        if cells or recs:
            pl.concat([*cells, *recs], how="diagonal_relaxed").write_parquet(results_dir / "cells.parquet")
        if rows:
            pl.DataFrame(rows).write_parquet(results_dir / "instances.parquet")
        (results_dir / "summary.json").write_bytes((json.dumps(result, indent=1, sort_keys=True) + "\n").encode("utf-8"))
    return result


def _pass(d: DatasetDiff, e: int) -> int:
    return int(d.pairs.filter(pl.col("_E") == e)["_PASS"][0])


def selfcheck(ref: Path, variant: str) -> dict[str, Any]:
    """Counts only: the expected data against itself and against its clean pool (judge-side; dev only).

    Self: every ledger cell must resolve to one expected record and match. Clean pool vs variant:
    the differing cells are the traps' footprint (compare with the ledger's expected_cells count).
    """
    if variant == "test":
        raise EvalError("the test variant is sealed until the experiment ends")
    exp_dir = ref / "expected" / variant / "sdtm"
    ledger = json.loads((ref / "ledger" / f"{variant}.json").read_text(encoding="utf-8"))
    exp = load_dir(exp_dir)
    same = compare(exp, exp)
    rows = score_ledger(same, ledger, [])
    clean = compare(load_dir(ref / ledger["pool"] / "sdtm"), exp)
    sums = {ds: d.summary() for ds, d in clean.datasets.items()}
    # Attribution: every difference between the clean pool and the variant must be a ledgered trap.
    trapped = {i["subject"] for i in ledger["instances"] if i["subject"] != "*"}
    led = {(c["dataset"], c["row"], c["var"]) for i in ledger["instances"] for c in i["expected_cells"] if "row" in c}
    unexplained_cells = unexplained_records = unseen = 0
    where: dict[str, int] = {}
    for ds, d in clean.datasets.items():
        has_row = "_R" in d.exp.columns
        cells = d.cells.join(d.exp.select(["_E", *(["_R"] if has_row else []), "USUBJID"]), on="_E")
        for r in cells.iter_rows(named=True):
            explained = (ds, r["_R"], r["var"]) in led if has_row else r["USUBJID"] in trapped
            if not explained:
                unexplained_cells += 1
                k = f"{ds}.{r['var']}:{'trapped' if r['USUBJID'] in trapped else 'untrapped'}:pass{_pass(d, r['_E'])}"
                where[k] = where.get(k, 0) + 1
        gone = d.missing
        unexplained_records += gone.filter(~pl.col("USUBJID").is_in(list(trapped))).height
        unexplained_records += d.extra.filter(~pl.col("USUBJID").is_in(list(trapped))).height
        if has_row:
            seen = {(ds, r["_R"], r["var"]) for r in cells.iter_rows(named=True)}
            gone_rows = set(gone["_R"].to_list())
            unseen += sum(1 for (cds, row, var) in led if cds == ds and var in d.cols
                          and row not in gone_rows and (cds, row, var) not in seen)
    return {
        "attribution": {"diff_cells_not_in_ledger": unexplained_cells, "records_outside_trapped_subjects": unexplained_records,
                        "ledger_cells_not_seen": unseen, "not_in_ledger_by_variable": dict(sorted(where.items()))},
        "variant": variant, "self_zero_diff": same.zero_diff,
        "ledger_instances": len(rows), "ledger_cells_scored": sum(r["cells"] for r in rows),
        "ledger_cells_ok": sum(r["cells_ok"] for r in rows),
        "ledger_expected_cells": sum(len(c.get("vars", {})) or 1 for i in ledger["instances"] for c in i["expected_cells"]),
        "clean_vs_variant": {"cells_differ": sum(s["cells_differ"] for s in sums.values()),
                             "missing_records": sum(s["missing_records"] for s in sums.values()),
                             "extra_records": sum(s["extra_records"] for s in sums.values()),
                             "paired_by_fallback": sum(s["paired_by_fallback"] for s in sums.values()),
                             "by_dataset": {ds: s["cells_differ"] for ds, s in sums.items() if s["cells_differ"]}},
    }


STAGE2_POOLS = {"dev": "pool80"}


def selfcheck_stage2(ref: Path, variant: str) -> dict[str, Any]:
    """Counts only, stage 2 (P4b U7c): every ledger cell (instances and carried) resolves to one expected ADaM record
    and agrees with it; every difference between the clean pool's reference ADaM and the variant's expected ADaM is
    a ledger cell, or an ADSL variable merged into ADAE/ADVS on a subject whose ADSL change is ledgered."""
    if variant == "test":
        raise EvalError("the test variant is sealed until the experiment ends")
    ledger = json.loads((ref / "ledger" / f"{variant}-stage2.json").read_text(encoding="utf-8"))
    exp = load_dir(ref / "expected" / variant / "adam")
    same = compare(exp, exp)
    carried = [c for r in ledger["carried"] for c in r["cells"]]
    status: dict[str, int] = {}
    for c in [c for i in ledger["instances"] for c in ledger_cells(i)] + carried:
        s = score_cell(same, c)
        status[s] = status.get(s, 0) + 1
    led = {(c["dataset"], json.dumps(c["key"], sort_keys=True), c["var"])
           for c in [c for i in ledger["instances"] for c in i["probe_cells"]] + carried}
    adsl_changed = {json.loads(k)["USUBJID"] for ds, k, _ in led if ds == "adsl"}
    stage1_subjects = {r["subject"] for r in ledger["carried"]}
    clean = compare(load_dir(ref / STAGE2_POOLS[variant] / "adam"), exp)
    unexplained: dict[str, int] = {}
    merged_explained = records_outside = 0
    for ds, d in clean.datasets.items():
        merged = set(ledger.get("adsl_merged", {}).get(ds, []))
        key = _record_key(ds)
        rows = d.exp.select(["_E", *key])
        ident = {r["_E"]: json.dumps({k: r[k] for k in key}, sort_keys=True) for r in rows.iter_rows(named=True)}
        subj = dict(zip(rows["_E"].to_list(), rows["USUBJID"].to_list()))
        diffs = [(r["_E"], r["var"]) for r in d.cells.select("_E", "var").iter_rows(named=True)]
        gone = d.missing    # variant records the clean pool lacks: every filled cell must be ledgered
        diffs += [(r["_E"], c) for r in gone.iter_rows(named=True) for c in d.cols if r[c] is not None and c not in key]
        for e, var in diffs:
            if (ds, ident[e], var) in led:
                continue
            if var in merged and subj[e] in adsl_changed:
                merged_explained += 1
                continue
            unexplained[f"{ds}.{var}"] = unexplained.get(f"{ds}.{var}", 0) + 1
        records_outside += d.extra.filter(~pl.col("USUBJID").is_in(list(stage1_subjects))).height
    return {"variant": variant, "stage": 2, "self_zero_diff": same.zero_diff, "ledger_cells_by_status": dict(sorted(status.items())),
            "attribution": {"diff_cells_not_in_ledger": sum(unexplained.values()), "not_in_ledger_by_variable": dict(sorted(unexplained.items())),
                            "adsl_merged_cells_on_ledgered_subjects": merged_explained,
                            "clean_records_lacking_outside_stage1_subjects": records_outside},
            "clean_vs_variant": {ds: {"cells_differ": (s := d.summary())["cells_differ"], "missing_records": s["missing_records"],
                                      "extra_records": s["extra_records"]} for ds, d in clean.datasets.items()}}


def _record_key(ds: str) -> list[str]:
    return yaml.safe_load(KEYS.read_text(encoding="utf-8"))["datasets"][ds]["key"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="eval.diff", description=__doc__.splitlines()[0])
    parser.add_argument("out", type=Path, nargs="?")
    parser.add_argument("expected", type=Path, nargs="?")
    parser.add_argument("--selfcheck", choices=["dev", "test"], help="counts-only check of $REFERENCE_DIR expected data + ledger")
    parser.add_argument("--ledger", type=Path)
    parser.add_argument("--cards", type=Path)
    parser.add_argument("--out", dest="results", type=Path)
    parser.add_argument("--stage", type=int, choices=[1, 2], default=1, help="with --selfcheck: the stage-1 or stage-2 ledger")
    parser.add_argument("--allow-test", action="store_true")
    parser.add_argument("--datasets", help="comma-separated task datasets (default: all expected datasets)")
    args = parser.parse_args(argv)
    if args.selfcheck:
        try:
            ref = os.environ.get("REFERENCE_DIR")
            if not ref:
                raise EvalError("REFERENCE_DIR is not set (use uv run --env-file .env)")
            out = (selfcheck_stage2 if args.stage == 2 else selfcheck)(Path(ref), args.selfcheck)
        except EvalError as exc:
            sys.stdout.write(json.dumps({"error": str(exc)}) + "\n")
            return 2
        sys.stdout.write(json.dumps(out, indent=1, sort_keys=True) + "\n")
        return 0
    if args.out is None or args.expected is None:
        parser.error("OUT and EXPECTED are required unless --selfcheck is given")
    try:
        result = evaluate(args.out, args.expected, args.ledger, args.cards, args.results, args.allow_test,
                          [d.strip().lower() for d in args.datasets.split(",")] if args.datasets else None)
    except EvalError as exc:
        sys.stdout.write(json.dumps({"error": str(exc)}) + "\n")
        return 2
    if result["sealed"]:
        result = {k: result[k] for k in ("sealed", "zero_diff", "ledger") if k in result}
    sys.stdout.write(json.dumps(result, indent=1, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
