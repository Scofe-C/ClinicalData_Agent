"""Natural trap-like situations in a clean pool (judge-side baseline for the trap ledger, P3).

The clean data already contains situations the trap catalog describes. The judge must know them, so a
clean run is not scored as if it met an injected trap. Prints counts only (values-free).

    uv run --env-file .env python -m datagen.natural_baseline [--pool pool80|test80]
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path
from typing import Any

import polars as pl

from datagen.fetch_reference import FetchError, reference_dir

log = logging.getLogger("datagen.natural_baseline")
FULL_DATE = r"^\d{4}-\d{2}-\d{2}"
CT_TEXT = {"ae": ["AESEV", "AESER", "AEREL", "AEOUT"], "dm": ["SEX", "RACE", "ETHNIC"], "ds": ["DSDECOD", "DSCAT"],
           "vs": ["VSPOS", "VSLOC"]}  # units (VSORRESU) are mixed-case CT by definition


def _n(df: pl.DataFrame) -> int:
    return df.height


def baseline(f: dict[str, pl.DataFrame]) -> dict[str, dict[str, int]]:
    """trap id -> {situation: count}. Every key names what is counted; no values."""
    dm, ae, ex, ds, sv, vs = (f.get(k, pl.DataFrame()) for k in ("dm", "ae", "ex", "ds", "sv", "vs"))
    out: dict[str, dict[str, int]] = {}
    add = lambda trap, what, n: out.setdefault(trap, {}).__setitem__(what, int(n))  # noqa: E731
    add("C01", "partial AESTDTC (no study day)", _n(ae.filter(pl.col("AESTDTC").is_not_null() & ~pl.col("AESTDTC").str.contains(FULL_DATE))))
    add("C02", "dosed subjects (RFSTDTC unruled)", ex["USUBJID"].n_unique() if ex.height else 0)
    add("C05", "screen failures (ruled by D-005)", _n(dm.filter(pl.col("ARMNRS").is_not_null())))
    add("C06", "randomized subjects with ARMCD != ACTARMCD", _n(dm.filter(pl.col("ARMCD").is_not_null() & (pl.col("ARMCD") != pl.col("ACTARMCD")))))
    first = dm.select("USUBJID", "RFXSTDTC")
    pa = ae.filter(pl.col("AESTDTC").is_not_null() & ~pl.col("AESTDTC").str.contains(FULL_DATE)).join(first, on="USUBJID")
    add("C11", "partial AESTDTC in the first-dose month", _n(pa.filter(pl.col("RFXSTDTC").str.slice(0, 7) == pl.col("AESTDTC").str.slice(0, 7))))
    add("C10", "VS records on the first-dose day (date only)",
        _n(vs.join(first, on="USUBJID").filter(pl.col("VSDTC").str.slice(0, 10) == pl.col("RFXSTDTC").str.slice(0, 10))))
    last = ex.sort("EXSTDTC").group_by("USUBJID", maintain_order=True).last() if ex.height else ex
    add("C15", "last EX record without EXENDTC", _n(last.filter(pl.col("EXENDTC").is_null())) if ex.height else 0)
    add("C15", "other EX records without EXENDTC", _n(ex.filter(pl.col("EXENDTC").is_null())) - out["C15"]["last EX record without EXENDTC"] if ex.height else 0)
    add("C16", "dosed subjects (SAFFL)", out["C02"]["dosed subjects (RFSTDTC unruled)"])
    add("C17", "AE tie groups on subject+term+start (ruled by D-007)", _n(ae.group_by("USUBJID", "AEDECOD", "AESTDTC").len().filter(pl.col("len") > 1)))
    add("C17", "DS tie groups on subject+start (ruled by D-007)", _n(ds.group_by("USUBJID", "DSSTDTC").len().filter(pl.col("len") > 1)))
    add("C17", "EX tie groups on subject+start (no tie-break rule)", _n(ex.group_by("USUBJID", "EXSTDTC").len().filter(pl.col("len") > 1)))
    add("S04", "unscheduled visits (ruled by D-008)", _n(sv.filter(pl.col("VISIT").str.starts_with("UNSCHED"))))
    full = ae.filter(pl.col("AESTDTC").str.contains(FULL_DATE) & pl.col("AEENDTC").str.contains(FULL_DATE))
    add("H05", "AE end before start", _n(full.filter(pl.col("AEENDTC").str.slice(0, 10) < pl.col("AESTDTC").str.slice(0, 10))))
    bp = vs.filter(pl.col("VSTESTCD").is_in(["SYSBP", "DIABP"]))
    if bp.height:
        wide = bp.pivot(on="VSTESTCD", index=["USUBJID", "VISITNUM", "VSTPTNUM"], values="VSSTRESN", aggregate_function="first")
        add("H06", "SYSBP < DIABP", _n(wide.filter(pl.col("SYSBP") < pl.col("DIABP"))) if {"SYSBP", "DIABP"} <= set(wide.columns) else 0)
    ht = vs.filter(pl.col("VSTESTCD") == "HEIGHT")
    add("H01", "HEIGHT in cm below 100", _n(ht.filter((pl.col("VSORRESU") == "cm") & (pl.col("VSORRES").cast(pl.Float64, strict=False) < 100))))
    add("H02", "HEIGHT collected in IN (ruled by D-009)", _n(ht.filter(pl.col("VSORRESU") == "IN")))
    add("H07", "AE lines repeated on every collected field", _n(ae.drop("AESEQ", "AESPID", strict=False).filter(ae.drop("AESEQ", "AESPID", strict=False).is_duplicated())))
    add("H09", "CT values with spaces or lower case",
        sum(_n(f[d].filter(pl.col(c) != pl.col(c).str.strip_chars().str.to_uppercase())) for d, cs in CT_TEXT.items() if d in f
            for c in cs if c in f[d].columns))
    add("H09", "free-text values with spaces (PASS, kept as collected)",
        sum(_n(df.filter(pl.col(c) != pl.col(c).str.strip_chars())) for d, df in f.items()
            for c, t in df.schema.items() if t == pl.String and c not in CT_TEXT.get(d, []) and not c.startswith("Q")))
    svd = sv.select("USUBJID", "VISITNUM", "SVSTDTC")
    add("X02", "VS form date != visit date", _n(vs.join(svd, on=["USUBJID", "VISITNUM"], how="left").filter(pl.col("VSDTC") != pl.col("SVSTDTC"))))
    add("X03", "fatal AEs", _n(ae.filter(pl.col("AEOUT") == "FATAL")))
    add("C08", "deaths (DTHDTC)", _n(dm.filter(pl.col("DTHDTC").is_not_null())))
    return out


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s", stream=sys.stderr)
    ap = argparse.ArgumentParser(prog="datagen.natural_baseline", description=__doc__.splitlines()[0])
    ap.add_argument("--pool", default="pool80", choices=["pool80", "test80"])
    a = ap.parse_args(argv)
    try:
        d: Path = reference_dir() / a.pool / "sdtm"
        if not d.is_dir():
            raise FetchError(f"{a.pool} is missing (run datagen.adapt_reference)")
        f = {p.stem: pl.read_parquet(p) for p in sorted(d.glob("*.parquet"))}
    except FetchError as e:
        log.error("%s", e)
        return 1
    print(json.dumps({"pool": a.pool, "subjects": f["dm"].height, "natural": baseline(f)}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
