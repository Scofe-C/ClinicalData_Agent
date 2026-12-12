"""ADaM conformance checks: a hand-implemented subset of the ADaM Conformance Rules v5.0 (ADaMIG v1.3 rule set).

    uv run python -m tools.adam_checks validate ADAM_DIR [--sdtm SDTM_DIR] --out REPORT.json

CORE 1.0.0 holds no ADaMIG rules (K39), so stage 2 gets its in-round conformance feedback from here (owner
decision 2026-12-12, P4b). Only rules that need no Define-XML and that the data alone can decide are
implemented; each keeps its CDISC rule id. Output mirrors `tools.core`: the printed summary is values-free
(rule statuses, issue counts per rule and dataset); the full report (--out) lists the failing record keys,
so put it where the data lives.

Statuses: SUCCESS, ISSUE REPORTED, SKIPPED (the rule's condition does not apply, e.g. a variable is absent).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import polars as pl

VERSION = "adam_checks 1 (ADaM CR v5.0, ADaMIG v1.3 subset)"
STATUSES = ("SUCCESS", "ISSUE REPORTED", "SKIPPED", "EXECUTION ERROR")
DATEFL = {"Y", "M", "D"}          # CDISC CT DATEFL
TIMEFL = {"H", "M", "S"}          # CDISC CT TIMEFL
ADSL_REQUIRED = {47: "SITEID", 49: "AGE", 50: "AGEU", 51: "SEX", 52: "RACE", 55: "SUBJID", 71: "ARM", 72: "TRT01P"}
DM_EQUAL = {204: "AGE", 205: "AGEU", 206: "SEX", 207: "RACE", 208: "SUBJID", 209: "SITEID", 210: "ARM", 367: "ACTARM"}

# A check returns None (SKIPPED) or the failing rows (empty = SUCCESS) of one dataset.
Check = Callable[[str, pl.DataFrame, dict[str, pl.DataFrame], dict[str, pl.DataFrame]], "pl.DataFrame | None"]


@dataclass(frozen=True)
class Rule:
    cdisc_id: int
    scope: str            # "ADSL", "ALL" or "NON-ADSL"
    message: str
    check: Check

    @property
    def core_id(self) -> str:
        return f"ADAM-{self.cdisc_id:03d}"


# --------------------------------------------------------------------------- helpers
def _suffix(df: pl.DataFrame, suffix: str, exclude: tuple[str, ...] = ()) -> list[str]:
    return [c for c in df.columns if c.endswith(suffix) and not c.endswith(exclude) and len(c) > len(suffix)]


def _rows(df: pl.DataFrame, mask: pl.Expr) -> pl.DataFrame:
    return df.with_row_index("_ROWNUM").filter(mask.fill_null(False))


def _empty(df: pl.DataFrame) -> pl.DataFrame:
    return df.with_row_index("_ROWNUM").head(0)


def _present(var: str) -> Check:
    return lambda ds, df, adam, sdtm: _empty(df) if var in df.columns else pl.DataFrame({"_ROWNUM": [None], "variable": [var]})


def _in_set(suffix: str, allowed: set[str], exclude: tuple[str, ...] = ()) -> Check:
    def f(ds: str, df: pl.DataFrame, adam: dict, sdtm: dict) -> pl.DataFrame | None:
        cols = [c for c in _suffix(df, suffix, exclude) if df.schema[c] == pl.String]
        if not cols:
            return None
        return _rows(df, pl.any_horizontal([pl.col(c).is_not_null() & ~pl.col(c).is_in(sorted(allowed)) for c in cols]))
    return f


def _typed(suffix: str, kind: type, exclude: tuple[str, ...] = ()) -> Check:
    def f(ds: str, df: pl.DataFrame, adam: dict, sdtm: dict) -> pl.DataFrame | None:
        cols = _suffix(df, suffix, exclude)
        if not cols:
            return None
        bad = [c for c in cols if not isinstance(df.schema[c], kind)]
        return pl.DataFrame({"_ROWNUM": [None] * len(bad), "variable": bad}, schema={"_ROWNUM": pl.UInt32, "variable": pl.String})
    return f


def _pairs(df: pl.DataFrame, a: str, b: str) -> list[tuple[str, str]]:
    return [(c, c[: -len(a)] + b) for c in _suffix(df, a) if c[: -len(a)] + b in df.columns]


# --------------------------------------------------------------------------- checks
def c_adsl_exists(ds: str, df: pl.DataFrame, adam: dict, sdtm: dict) -> pl.DataFrame | None:
    return _empty(df)            # evaluated on ADSL itself; absence is reported by validate()


def c_unique_usubjid(ds, df, adam, sdtm):
    if "USUBJID" not in df.columns:
        return None
    return _rows(df, pl.col("USUBJID").is_duplicated())


def c_trt_dates(start: bool) -> Check:
    def f(ds, df, adam, sdtm):
        if "ex" not in sdtm:
            return None
        names = ("TRTSDT", "TRTSDTM") if start else ("TRTEDT", "TRTEDTM")
        return _empty(df) if any(n in df.columns for n in names) else pl.DataFrame({"_ROWNUM": [None], "variable": [names[0]]})
    return f


def c_saffl(ds, df, adam, sdtm):
    if "SAFFL" not in df.columns:
        return None
    return _rows(df, ~pl.col("SAFFL").is_in(["Y", "N"]) | pl.col("SAFFL").is_null())


def c_dt_dtm_same_date(ds, df, adam, sdtm):
    pairs = [(d, m) for d, m in _pairs(df, "DT", "DTM") if isinstance(df.schema[d], pl.Date) and isinstance(df.schema[m], pl.Datetime)]
    if not pairs:
        return None
    return _rows(df, pl.any_horizontal([pl.col(d).is_not_null() & pl.col(m).is_not_null() & (pl.col(d) != pl.col(m).dt.date())
                                        for d, m in pairs]))


def c_dy_zero(ds, df, adam, sdtm):
    cols = [c for c in _suffix(df, "DY") if df.schema[c].is_numeric()]
    if not cols:
        return None
    return _rows(df, pl.any_horizontal([pl.col(c) == 0 for c in cols]))


def c_start_end(a: str, b: str) -> Check:
    def f(ds, df, adam, sdtm):
        pairs = _pairs(df, a, b)
        if not pairs:
            return None
        return _rows(df, pl.any_horizontal([pl.col(s) > pl.col(e) for s, e in pairs]))
    return f


def c_ast_aen(dtm: bool) -> Check:
    s, e = ("ASTDTM", "AENDTM") if dtm else ("ASTDT", "AENDT")

    def f(ds, df, adam, sdtm):
        if s not in df.columns or e not in df.columns:
            return None
        return _rows(df, pl.col(s) > pl.col(e))
    return f


def c_name_length(ds, df, adam, sdtm):
    bad = [c for c in df.columns if len(c) > 8]
    return pl.DataFrame({"_ROWNUM": [None] * len(bad), "variable": bad}, schema={"_ROWNUM": pl.UInt32, "variable": pl.String})


def c_name_chars(ds, df, adam, sdtm):
    bad = [c for c in df.columns if not re.fullmatch(r"[A-Za-z0-9_]+", c)]
    return pl.DataFrame({"_ROWNUM": [None] * len(bad), "variable": bad}, schema={"_ROWNUM": pl.UInt32, "variable": pl.String})


def c_char_length(ds, df, adam, sdtm):
    cols = [c for c, t in df.schema.items() if t == pl.String]
    if not cols:
        return None
    return _rows(df, pl.any_horizontal([pl.col(c).str.len_bytes() > 200 for c in cols]))


def c_in_dm(ds, df, adam, sdtm):
    if "dm" not in sdtm or "USUBJID" not in df.columns:
        return None
    return _rows(df, ~pl.col("USUBJID").is_in(sdtm["dm"]["USUBJID"].implode()))


def c_in_adsl(ds, df, adam, sdtm):
    if "adsl" not in adam or "USUBJID" not in df.columns:
        return None
    return _rows(df, ~pl.col("USUBJID").is_in(adam["adsl"]["USUBJID"].implode()))


def c_equals_dm(var: str) -> Check:
    def f(ds, df, adam, sdtm):
        dm = sdtm.get("dm")
        if dm is None or var not in df.columns or var not in dm.columns or "USUBJID" not in df.columns:
            return None
        j = df.with_row_index("_ROWNUM").join(dm.select("USUBJID", pl.col(var).alias("_DM")), on="USUBJID", how="inner")
        a, b = pl.col(var), pl.col("_DM")
        if df.schema[var].is_numeric() != dm.schema[var].is_numeric():
            a, b = a.cast(pl.String), b.cast(pl.String)
        return j.filter((a != b).fill_null(True) & ~(a.is_null() & b.is_null())).drop("_DM")
    return f


RULES: list[Rule] = [
    Rule(1, "ADSL", "ADSL dataset does not exist", c_adsl_exists),
    Rule(54, "ADSL", "There is more than one record for a unique value of USUBJID", c_unique_usubjid),
    *[Rule(i, "ADSL", f"{v} is not present", _present(v)) for i, v in ADSL_REQUIRED.items()],
    Rule(61, "ADSL", "Neither TRTSDT or TRTSDTM are present (SDTM.EX is present)", c_trt_dates(True)),
    Rule(365, "ADSL", "TRTEDT or TRTEDTM is not present (SDTM.EX is present)", c_trt_dates(False)),
    Rule(23, "ADSL", "SAFFL value is not Y or N", c_saffl),
    *[Rule(i, "ADSL", f"ADSL.{v} is not equal to DM.{v}", c_equals_dm(v)) for i, v in DM_EQUAL.items()],
    Rule(88, "ALL", "STUDYID is not present", _present("STUDYID")),
    Rule(89, "ALL", "USUBJID is not present", _present("USUBJID")),
    Rule(5, "ALL", "A variable with a suffix of FL has a value that is not Y, N or null", _in_set("FL", {"Y", "N"})),
    Rule(13, "ALL", "The length of a variable name exceeds 8 characters", c_name_length),
    Rule(15, "ALL", "A variable name contains a character other than letters, underscores, or numerals", c_name_chars),
    Rule(17, "ALL", "The length of a character value is greater than 200 characters", c_char_length),
    Rule(39, "ALL", "A variable with a suffix of DTF has a value not within Controlled Terminology for DATEFL", _in_set("DTF", DATEFL)),
    Rule(40, "ALL", "A variable with a suffix of TMF has a value not within Controlled Terminology for TIMEFL", _in_set("TMF", TIMEFL)),
    Rule(58, "ALL", "A variable with a suffix of DT is not a numeric (date) variable", _typed("DT", pl.Date, exclude=("_DT",))),
    Rule(60, "ALL", "A variable with a suffix of DTM is not a numeric (datetime) variable", _typed("DTM", pl.Datetime)),
    Rule(45, "ALL", "Date values of *DT and *DTM with the same root are different", c_dt_dtm_same_date),
    Rule(46, "ALL", "A variable with a suffix of DY has a value of zero", c_dy_zero),
    Rule(121, "ALL", "*SDT is greater than *EDT with the same root", c_start_end("SDT", "EDT")),
    Rule(122, "ALL", "*SDTM is greater than *EDTM with the same root", c_start_end("SDTM", "EDTM")),
    Rule(361, "ALL", "ASTDT is greater than AENDT", c_ast_aen(False)),
    Rule(362, "ALL", "ASTDTM is greater than AENDTM", c_ast_aen(True)),
    Rule(53, "ALL", "The value of USUBJID is not present in SDTM.DM", c_in_dm),
    Rule(256, "NON-ADSL", "The values of USUBJID are not present in ADSL", c_in_adsl),
]


# --------------------------------------------------------------------------- runner
def load(folder: Path | None) -> dict[str, pl.DataFrame]:
    if folder is None:
        return {}
    return {p.stem.lower(): pl.read_parquet(p) for p in sorted(folder.glob("*.parquet"))}


def evaluate(adam: dict[str, pl.DataFrame], sdtm: dict[str, pl.DataFrame],
             context: dict[str, pl.DataFrame] | None = None) -> dict[str, Any]:
    """Run every rule on every dataset in scope: (summary, details). Details hold failing row keys.
    CONTEXT: input analysis datasets (the given ADSL of an ADAE or ADVS task); rules read them, but only ADAM is checked."""
    statuses: Counter[str] = Counter()
    issues, details = [], []
    checked = list(adam)
    adam = {**(context or {}), **adam}
    for rule in RULES:
        targets = [d for d in checked if rule.scope == "ALL" or (rule.scope == "ADSL") == (d == "adsl")]
        if rule.cdisc_id == 1 and "adsl" not in adam:
            statuses["ISSUE REPORTED"] += 1
            issues.append({"dataset": "ADSL", "core_id": rule.core_id, "cdisc_rule_id": str(rule.cdisc_id),
                           "message": rule.message, "issues": 1})
            continue
        ran, failed = False, 0
        for d in targets:
            try:
                bad = rule.check(d, adam[d], adam, sdtm)
            except Exception as e:  # noqa: BLE001 - one broken rule must not hide the others (CORE does the same)
                statuses["EXECUTION ERROR"] += 1
                details.append({"core_id": rule.core_id, "dataset": d.upper(), "error": type(e).__name__})
                continue
            if bad is None:
                continue
            ran = True
            if bad.height:
                failed += 1
                issues.append({"dataset": d.upper(), "core_id": rule.core_id, "cdisc_rule_id": str(rule.cdisc_id),
                               "message": rule.message, "issues": bad.height})
                keys = [c for c in ("USUBJID", "variable") if c in bad.columns]
                details.append({"core_id": rule.core_id, "dataset": d.upper(), "message": rule.message,
                                "rows": bad.select(["_ROWNUM", *keys]).head(50).to_dicts()})
        statuses["ISSUE REPORTED" if failed else ("SUCCESS" if ran else "SKIPPED")] += 1
    summary = {"engine": VERSION, "standard": "adamig", "version": "1-3",
               "datasets": {d.upper(): adam[d].height for d in sorted(checked)},
               "rule_status_counts": {s: statuses.get(s, 0) for s in STATUSES},
               "issues": sorted(issues, key=lambda i: (i["core_id"], i["dataset"])), "execution_errors": []}
    return {"summary": summary, "details": details}


def validate(adam_dir: Path, out: Path, sdtm_dir: Path | None = None, context_dir: Path | None = None) -> dict[str, Any]:
    res = evaluate(load(adam_dir), load(sdtm_dir), load(context_dir))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(res, indent=1, default=str) + "\n", encoding="utf-8")
    return res["summary"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tools.adam_checks", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    v = sub.add_parser("validate", help="check a directory of ADaM Parquet datasets")
    v.add_argument("adam", type=Path)
    v.add_argument("--sdtm", type=Path, help="SDTM directory, for the cross-dataset rules (DM)")
    v.add_argument("--out", type=Path, required=True, help="full report (lists failing record keys)")
    sub.add_parser("rules", help="list the implemented rules")
    a = parser.parse_args(argv)
    if a.command == "rules":
        sys.stdout.write(json.dumps([{"core_id": r.core_id, "cdisc_rule_id": r.cdisc_id, "scope": r.scope,
                                      "message": r.message} for r in RULES], indent=1) + "\n")
        return 0
    sys.stdout.write(json.dumps(validate(a.adam, a.out, a.sdtm), indent=1) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
