"""Profile the reference datasets (judge-side tool).

Reads $REFERENCE_DIR/full/{sdtm,adam}/*.parquet. Writes the full report, including
offending keys, to $REFERENCE_DIR/reports/profile-detail.json. Prints to stdout only a
values-free summary: counts, rates, column metadata, and design-level categories
(arms, epochs, test/parameter codes). No subject identifier or collected value leaves
$REFERENCE_DIR through stdout (enforced by tests/test_profile_reference.py).

    uv run --env-file .env python -m datagen.profile_reference [--labels]
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import sys
from pathlib import Path
from typing import Any

import polars as pl

from datagen.fetch_reference import FetchError, reference_dir

log = logging.getLogger("datagen.profile_reference")

# Natural keys checked for uniqueness (missing columns are reported, not guessed).
KEYS: dict[str, list[str]] = {
    "dm": ["USUBJID"], "ae": ["USUBJID", "AESEQ"], "ex": ["USUBJID", "EXSEQ"],
    "ds": ["USUBJID", "DSSEQ"], "sv": ["USUBJID", "VISITNUM"], "vs": ["USUBJID", "VSSEQ"],
    "suppdm": ["USUBJID", "QNAM"],  # DM-level SUPP records carry no IDVAR/IDVARVAL
    "suppae": ["USUBJID", "IDVAR", "IDVARVAL", "QNAM"],
    "suppds": ["USUBJID", "IDVAR", "IDVARVAL", "QNAM"],
    "adsl": ["USUBJID"], "adae": ["USUBJID", "AESEQ"], "advs": ["USUBJID", "ASEQ"],
}
# Candidate sort orders tested against each --SEQ (which rule produced it?).
SEQ_CANDIDATES: dict[str, list[list[str]]] = {
    "ae": [["AESTDTC", "AEDECOD"], ["AESTDTC", "AETERM"], ["AESTDTC"], ["AEDECOD"], ["AETERM"], []],
    "ex": [["EXSTDTC"], ["EXSTDTC", "EXTRT"], []],
    "ds": [["DSSTDTC"], ["DSSTDTC", "DSCAT"], ["DSCAT", "DSSTDTC"], []],
    "vs": [["VSTESTCD", "VISITNUM", "VSTPTNUM"], ["VISITNUM", "VSTPTNUM", "VSTESTCD"],
           ["VSTESTCD", "VSDTC", "VSTPTNUM"], ["VSDTC", "VSTESTCD"], []],
}
# Records that tie on every one of these keys cannot get a principled --SEQ (trap C17).
TIE_KEYS: dict[str, list[str]] = {
    "ae": ["USUBJID", "AEDECOD", "AESTDTC"],
    "vs": ["USUBJID", "VSTESTCD", "VISITNUM", "VSTPTNUM"],
    "ex": ["USUBJID", "EXTRT", "EXSTDTC"],
    "ds": ["USUBJID", "DSDECOD", "DSSTDTC"],
}
# Design-level categorical columns whose value counts may be summarized.
DESIGN_CATEGORIES: dict[str, list[str]] = {
    "dm": ["ARM", "ARMCD", "ACTARM", "ACTARMCD", "ARMNRS", "SEX", "RACE", "ETHNIC", "COUNTRY"],
    "ae": ["EPOCH", "AESER", "AEOUT"], "ex": ["EXTRT", "EPOCH"], "ds": ["DSCAT", "DSDECOD", "EPOCH"],
    "sv": ["VISIT"], "vs": ["VSTESTCD", "VSPOS", "VSTPT", "VSSTRESU", "EPOCH"],
    "suppdm": ["QNAM"], "suppae": ["QNAM", "IDVAR"], "suppds": ["QNAM", "IDVAR"],
    "adsl": ["TRT01P", "TRT01A", "SAFFL", "ITTFL", "EFFFL"], "adae": ["TRTEMFL", "ASTDTF"],
    "advs": ["PARAMCD", "AVISIT", "DTYPE", "ABLFL", "ANL01FL"],
}

ISO_PATTERNS = [
    ("year", re.compile(r"^\d{4}$")),
    ("month", re.compile(r"^\d{4}-\d{2}$")),
    ("day", re.compile(r"^\d{4}-\d{2}-\d{2}$")),
    ("minute", re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$")),
    ("second", re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?$")),
    ("gapped", re.compile(r"^\d{4}(-(\d{2}|-))*(T.*)?$")),  # e.g. 2024---15 (unknown middle field)
]


# --------------------------------------------------------------------------- loading
def load(ref: Path) -> dict[str, pl.DataFrame]:
    out: dict[str, pl.DataFrame] = {}
    for kind in ("sdtm", "adam"):
        for p in sorted((ref / "full" / kind).glob("*.parquet")):
            out[p.stem] = pl.read_parquet(p).with_row_index("_row")
    if not out:
        raise FetchError("no reference datasets under $REFERENCE_DIR/full (run datagen.fetch_reference)")
    return out


# --------------------------------------------------------------------------- checks
def check_columns(name: str, df: pl.DataFrame, labels: dict[str, str]) -> dict[str, Any]:
    cols = [c for c in df.columns if c != "_row"]
    nulls = {c: int(df[c].null_count()) for c in cols}
    empty = {c: int((df[c] == "").sum()) for c in cols if df[c].dtype == pl.String}
    return {
        "rows": df.height,
        "columns": [{"name": c, "type": str(df[c].dtype), **({"label": labels.get(c, "")} if labels else {})}
                    for c in cols],
        "all_null_columns": [c for c in cols if nulls[c] == df.height],
        "null_counts": {c: n for c, n in nulls.items() if n},
        "empty_string_counts": {c: n for c, n in empty.items() if n},
    }


def check_key(name: str, df: pl.DataFrame) -> tuple[dict[str, Any], list[Any]]:
    key = KEYS.get(name)
    if not key:
        return {"key": None}, []
    missing = [k for k in key if k not in df.columns]
    if missing:
        return {"key": key, "key_columns_missing": missing}, []
    dup = df.group_by(key).len().filter(pl.col("len") > 1)
    null_key = int(df.select(pl.any_horizontal([pl.col(k).is_null() for k in key])).to_series().sum())
    return ({"key": key, "unique": dup.height == 0 and null_key == 0, "duplicate_groups": dup.height,
             "rows_with_null_key": null_key}, dup.drop("len").head(50).to_dicts())


def check_dates(df: pl.DataFrame) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for c in [c for c in df.columns if c.endswith("DTC") and df[c].dtype == pl.String]:
        counts: dict[str, int] = {}
        for v in df[c].drop_nulls().to_list():
            kind = next((k for k, rx in ISO_PATTERNS if rx.match(v)), "non_iso")
            counts[kind] = counts.get(kind, 0) + 1
        out[c] = counts
    return out


def _rank_matches(df: pl.DataFrame, seq: str, order: list[str]) -> float:
    """Share of subjects whose --SEQ order equals a stable sort by `order` (nulls first),
    ties broken by file order. An empty `order` means plain file order."""
    present = [c for c in order if c in df.columns]
    if len(present) != len(order):
        return float("nan")
    ranked = df.sort([*order, "_row"], nulls_last=False, maintain_order=True)
    expected = ranked.with_columns(pl.int_range(1, pl.len() + 1).over("USUBJID").alias("_exp"))
    actual = expected.with_columns(pl.col(seq).rank("ordinal").over("USUBJID").cast(pl.Int64).alias("_act"))
    per_subject = actual.group_by("USUBJID").agg((pl.col("_exp") == pl.col("_act")).all().alias("ok"))
    return round(float(per_subject["ok"].mean()), 4)


def check_seq(name: str, df: pl.DataFrame) -> dict[str, Any]:
    seq = f"{name.upper()}SEQ"
    if seq not in df.columns or name not in SEQ_CANDIDATES:
        return {}
    contiguous = df.group_by("USUBJID").agg(
        ((pl.col(seq).sort() == pl.int_range(1, pl.len() + 1)).all()).alias("ok"))
    return {
        "seq": seq,
        "contiguous_1_to_n_share": round(float(contiguous["ok"].mean()), 4),
        "order_match_share": {"+".join(o) or "(file order)": _rank_matches(df, seq, o)
                              for o in SEQ_CANDIDATES[name]},
    }


def check_ties(name: str, df: pl.DataFrame) -> tuple[dict[str, Any], list[Any]]:
    keys = TIE_KEYS.get(name)
    if not keys or any(k not in df.columns for k in keys):
        return {}, []
    groups = df.group_by(keys).len().filter(pl.col("len") > 1)
    return ({"tie_keys": keys, "tied_groups": groups.height, "tied_rows": int(groups["len"].sum() or 0),
             "subjects_with_ties": groups["USUBJID"].n_unique()}, groups.drop("len").head(50).to_dicts())


def check_categories(name: str, df: pl.DataFrame) -> dict[str, Any]:
    out = {}
    for c in DESIGN_CATEGORIES.get(name, []):
        if c in df.columns:
            vc = df[c].fill_null("<missing>").value_counts(sort=True)
            out[c] = {str(r[c]): int(r["count"]) for r in vc.to_dicts()}
    return out


def _idvarval(s: pl.Series) -> pl.Series:
    """Canonical text for IDVAR matching: numeric 1.0 and text "1" must compare equal."""
    if s.dtype.is_numeric():
        return s.map_elements(lambda v: None if v is None else (str(int(v)) if float(v).is_integer() else repr(float(v))),
                              return_dtype=pl.String)
    as_num = s.cast(pl.Float64, strict=False)
    return pl.Series([None if t is None else (str(int(n)) if n is not None and float(n).is_integer() else t)
                      for t, n in zip(s.to_list(), as_num.to_list())], dtype=pl.String)


def check_cross(d: dict[str, pl.DataFrame]) -> tuple[dict[str, Any], dict[str, Any]]:
    summary: dict[str, Any] = {}
    detail: dict[str, Any] = {}

    def subj(name: str) -> set[str]:
        return set(d[name]["USUBJID"].drop_nulls().to_list()) if name in d else set()

    dm = subj("dm")
    for other in ("adsl", "ae", "ex", "ds", "sv", "vs", "adae", "advs"):
        if other in d:
            s = subj(other)
            summary[f"subjects_{other}_not_in_dm"] = len(s - dm)
            detail[f"subjects_{other}_not_in_dm"] = sorted(s - dm)[:50]
    if "adsl" in d:
        summary["subjects_dm_not_in_adsl"] = len(dm - subj("adsl"))
    if "dm" in d and {"ARM", "ACTARM"} <= set(d["dm"].columns):
        summary["dm_arm_ne_actarm"] = int(d["dm"].select(pl.col("ARM").ne_missing(pl.col("ACTARM"))).to_series().sum())
    for adam, sdtm, key in (("adae", "ae", ["USUBJID", "AESEQ"]), ("advs", "vs", ["USUBJID", "VSSEQ"])):
        if adam in d and sdtm in d and all(k in d[adam].columns and k in d[sdtm].columns for k in key):
            norm = [pl.col(key[0]), pl.col(key[1]).cast(pl.Float64)]  # --SEQ may be int or double
            a = d[adam].filter(pl.col(key[1]).is_not_null()).select(norm).unique()
            s = d[sdtm].select(norm).unique()
            summary[f"{adam}_vs_{sdtm}"] = {
                "matched": a.join(s, on=key, how="semi").height,
                f"only_in_{adam}": a.join(s, on=key, how="anti").height,
                f"only_in_{sdtm}": s.join(a, on=key, how="anti").height,
                f"{adam}_rows_without_{key[1]}": int(d[adam][key[1]].null_count()),
            }
    for supp, parent in (("suppdm", "dm"), ("suppae", "ae"), ("suppds", "ds")):
        if supp in d and parent in d:
            sp = d[supp]
            orphans = 0
            for idvar in sp["IDVAR"].drop_nulls().unique().to_list():
                rows = sp.filter(pl.col("IDVAR") == idvar)
                if idvar not in d[parent].columns:
                    orphans += rows.height
                    continue
                par = d[parent].select("USUBJID", _idvarval(d[parent][idvar]).alias("_v")).unique()
                rows = rows.with_columns(_idvarval(rows["IDVARVAL"]).alias("_v"))
                orphans += rows.join(par, on=["USUBJID", "_v"], how="anti").height
            no_idvar = sp.filter(pl.col("IDVAR").is_null())
            orphans += no_idvar.join(d[parent].select("USUBJID").unique(), on="USUBJID", how="anti").height
            summary[f"{supp}_orphan_rows"] = orphans
    if "sv" in d:
        sv = d["sv"]
        names = sv.group_by("VISITNUM").agg(pl.col("VISIT").n_unique().alias("n"))
        summary["sv_visitnum_with_multiple_visit_names"] = names.filter(pl.col("n") > 1).height
        summary["sv_unscheduled_visitnum_rows"] = int((sv["VISITNUM"] % 1 != 0).sum())
        if "vs" in d:
            pairs = d["vs"].select("USUBJID", "VISITNUM").unique()
            summary["vs_visits_missing_in_sv"] = pairs.join(sv.select("USUBJID", "VISITNUM").unique(),
                                                            on=["USUBJID", "VISITNUM"], how="anti").height
    return summary, detail


# --------------------------------------------------------------------------- run
def profile(ref: Path, with_labels: bool = False) -> tuple[dict[str, Any], dict[str, Any]]:
    data = load(ref)
    manifest = json.loads((ref / "MANIFEST.json").read_text(encoding="utf-8"))
    labels = {d["id"].split("/")[1]: {c["name"]: c["label"] or "" for c in d["columns"]}
              for d in manifest["datasets"]}
    summary: dict[str, Any] = {"datasets": {}}
    detail: dict[str, Any] = {"datasets": {}}
    for name, df in data.items():
        s = check_columns(name, df, labels.get(name, {}) if with_labels else {})
        key_s, key_d = check_key(name, df)
        tie_s, tie_d = check_ties(name, df)
        s.update(key=key_s, dates=check_dates(df), seq=check_seq(name, df), ties=tie_s,
                 categories=check_categories(name, df))
        if name in ("dm", "adsl"):
            s["subjects"] = df["USUBJID"].n_unique()
        summary["datasets"][name] = s
        detail["datasets"][name] = {"duplicate_keys": key_d, "tied_groups": tie_d}
    summary["cross"], detail["cross"] = check_cross(data)
    return summary, detail


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s", stream=sys.stderr)
    parser = argparse.ArgumentParser(prog="datagen.profile_reference", description=__doc__.splitlines()[0])
    parser.add_argument("--labels", action="store_true", help="include variable labels in the summary")
    args = parser.parse_args(argv)
    try:
        ref = reference_dir()
        summary, detail = profile(ref, with_labels=args.labels)
    except FetchError as e:
        log.error("%s", e)
        return 1
    reports = ref / "reports"
    reports.mkdir(parents=True, exist_ok=True)
    (reports / "profile-detail.json").write_text(json.dumps(detail, indent=1, default=str) + "\n", encoding="utf-8")
    (reports / "profile-summary.json").write_text(json.dumps(summary, indent=1) + "\n", encoding="utf-8")
    log.info("detail written to $REFERENCE_DIR/reports/profile-detail.json (judge-only)")
    print(json.dumps(summary, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
