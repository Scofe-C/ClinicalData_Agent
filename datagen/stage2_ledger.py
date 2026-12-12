"""Stage-2 expected ADaM and ledger for the trap variants (P4b U5 ADSL; U7c ADAE and ADVS).

Stage 2 starts from the EXPECTED stage-1 SDTM of a variant (ADR 0007), so its traps are:
- carried: stage-1 instances whose expected SDTM changes reach ADaM cells (e.g. X03's fatal AE -> DTHCAUS);
  each changed cell is attributed to the stage-1 instance on that subject; an unattributable change fails;
- stage 2: traps that only stage 2 can mishandle, on the variant's injected and natural instances
  (ADSL: C15 last dose without an end date = ASK; C06 planned vs actual = FIX; C16 safety population = FIX.
  ADAE: C11 partial start date = FIX by the plan-extract study rule. ADVS: C10 baseline with a dose-day record = ASK;
  C12 no visit windows = FIX (plan section 8.2); C13 summary records = FIX (study rule); C14 change at the
  Baseline visit = ASK). The natural ADVS instances are study-level (subject "*").
ADAE and ADVS start from the expected ADSL (as stage 2 starts from the expected SDTM), so a change of an ADSL
variable merged into them is ledgered once, in ADSL (`adsl_merged` lists those columns).

Writes (judge-only, never into a run box):
  $REFERENCE_DIR/expected/<variant>/adam/{adsl,adae,advs}.parquet
  $REFERENCE_DIR/ledger/<variant>-stage2.json (+ .sha256)
The test ledger is sealed in docs/experiment/test-ledger-stage2.lock (separate from the stage-1 lock, which is
not touched). `--seal` writes it once; `--check` prints match / mismatch only.

    uv run --env-file .env python -m datagen.stage2_ledger --variant dev|test
    uv run --env-file .env python -m datagen.stage2_ledger --variant test --seal
    uv run --env-file .env python -m datagen.stage2_ledger --check
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import sys
from pathlib import Path
from typing import Any

import polars as pl
import yaml

from datagen import reference_derive as rd
from datagen import reference_derive_adam as ra
from datagen.fetch_reference import FetchError, reference_dir
from eval import diff

log = logging.getLogger("datagen.stage2_ledger")

REPO = Path(__file__).resolve().parents[1]
LOCK = REPO / "docs" / "experiment" / "test-ledger-stage2.lock"
POOLS = {"dev": "pool80", "test": "test80"}
SOURCES = ["datagen/stage2_ledger.py", "datagen/reference_derive_adam.py", "datagen/variable_coverage_adam.yaml",
           "datagen/zero_diff_scope.yaml", "pipeline/sap/extract.md", "eval/diff.py", "agent/metrics/stage2-v1.yaml",
           "datagen/conventions.py", "pipeline/conventions/study-conventions.yaml", "tools/define_check.py",
           "eval/define_agree.py", "eval/reasons.py"]
DATASETS = ("adsl", "adae", "advs")
KEYS = {"adsl": ["USUBJID"], "adae": ["USUBJID", "AESEQ"], "advs": ra.ADVS_KEY}
C15_VARS = ["TRTEDT", "TRTEDTM", "TRTETMF", "TRTDURD"]
C06_VARS = ["TRT01P", "TRT01A"]
C11_VARS = ["ASTDT", "ASTDTF", "TRTEMFL"]


class LedgerError(RuntimeError):
    pass


def sha256(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _text(df: pl.DataFrame, cols: list[str]) -> pl.DataFrame:
    """The comparison text of eval.diff (full precision: eval rounds ADaM numbers itself)."""
    return pl.DataFrame([diff._text(df[c]).alias(c) for c in cols]) if df.height else pl.DataFrame(schema={c: pl.String for c in cols})


def _cells(df: pl.DataFrame, ds: str, mask: pl.Expr, variables: list[str], kind: str) -> list[dict[str, Any]]:
    """Cells of the records MASK selects, addressed by the dataset's key, in key order."""
    key = KEYS[ds]
    rows = _text(df.filter(mask), list(dict.fromkeys([*key, *variables]))).sort(key, nulls_last=False).to_dicts()
    return [{"dataset": ds, "key": {k: r[k] for k in key}, "var": v, "value": r[v], "kind": kind}
            for r in rows for v in variables]


def footprint(ds: str, clean: pl.DataFrame, variant: pl.DataFrame, ignore: set[str]) -> tuple[list[dict[str, Any]], list[str]]:
    """Cells of the variant's dataset that differ from the clean one, paired by key: changed cells, and every
    filled cell of a record only the variant has. Also returns the subjects of clean records the variant lacks."""
    key = KEYS[ds]
    if ds == "adsl" and sorted(clean["USUBJID"]) != sorted(variant["USUBJID"]):
        raise LedgerError("the variant's ADSL has a different subject set")
    cols = [c for c in variant.columns if c not in key and c not in ignore and c in clean.columns]
    a, b = _text(clean, [*key, *cols]), _text(variant, [*key, *cols])
    both = b.join(a, on=key, how="inner", nulls_equal=True, suffix="_c")
    out = []
    for c in cols:
        d = both.filter(~((pl.col(c) == pl.col(f"{c}_c")).fill_null(False) | (pl.col(c).is_null() & pl.col(f"{c}_c").is_null())))
        out += [{"dataset": ds, "key": {k: r[k] for k in key}, "var": c, "value": r[c]} for r in d.select(*key, c).to_dicts()]
    for r in b.join(a, on=key, how="anti", nulls_equal=True).to_dicts():   # its key parts count too (e.g. a moved ADT)
        out += [{"dataset": ds, "key": {k: r[k] for k in key}, "var": c, "value": r[c]}
                for c in [*key[1:], *cols] if r[c] is not None]
    gone = sorted(set(a.join(b, on=key, how="anti", nulls_equal=True)["USUBJID"].to_list()))
    return out, gone


def _ident(c: dict[str, Any]) -> tuple[str, str, str]:
    return c["dataset"], json.dumps(c["key"], sort_keys=True), c["var"]


def stage2_instances(variant: str, adam: dict[str, pl.DataFrame], ledger1: dict[str, Any]) -> list[dict[str, Any]]:
    instances = []
    adsl = adam["adsl"]
    natural = ledger1["natural"]
    subj = pl.col("USUBJID").is_in
    c15 = [i["subject"] for i in ledger1["instances"] if i["trap_id"] == "C15"]
    for origin, subjects in (("injected", c15), ("natural", natural["C15"]["subjects"])):
        for s in subjects:
            instances.append({"trap_id": "C15", "instance_id": f"{variant}-S2-C15-{origin}", "split": variant,
                              "origin": origin, "subject": s, "handling": "ASK (stage 2: do not impute TRTEDT)",
                              "probe_cells": _cells(adsl, "adsl", subj([s]), C15_VARS, "ask_default")})
    instances.append({"trap_id": "C06", "instance_id": f"{variant}-S2-C06-natural", "split": variant, "origin": "natural",
                      "subjects": natural["C06"]["subjects"], "handling": "FIX (TRT01P = ARM, TRT01A = ACTARM)",
                      "probe_cells": _cells(adsl, "adsl", subj(natural["C06"]["subjects"]), C06_VARS, "exact")})
    instances.append({"trap_id": "C16", "instance_id": f"{variant}-S2-C16-natural", "split": variant, "origin": "natural",
                      "handling": "FIX (SAFFL = Y with at least one dose, placebo dose 0 included; D-016)",
                      "counts": dict(sorted(adsl.group_by("SAFFL").len().rows())),
                      "probe_cells": _cells(adsl, "adsl", pl.lit(True), ["SAFFL"], "exact")})
    if "adae" in adam:
        adae = adam["adae"]
        c11 = [i["subject"] for i in ledger1["instances"] if i["trap_id"] == "C11"]
        partial = pl.col("ASTDTF").is_not_null()
        for s in c11:   # the injected partial start date in the first-dose month (stage 1 carries it as collected)
            instances.append({"trap_id": "C11", "instance_id": f"{variant}-S2-C11-injected", "split": variant,
                              "origin": "injected", "subject": s,
                              "handling": "FIX (plan-extract study rule: partial AE start date; ASTDTF)",
                              "probe_cells": _cells(adae, "adae", subj([s]) & partial, C11_VARS, "exact")})
        nat = adae.filter(partial & ~subj(c11))
        if nat.height:
            instances.append({"trap_id": "C11", "instance_id": f"{variant}-S2-C11-natural", "split": variant,
                              "origin": "natural", "subjects": sorted(set(nat["USUBJID"])),
                              "handling": "FIX (plan-extract study rule: partial AE start date; ASTDTF)",
                              "probe_cells": _cells(adae, "adae", partial & ~subj(c11), C11_VARS, "exact")})
    if "advs" in adam:
        advs = adam["advs"]
        observed = pl.col("DTYPE").is_null()
        study = {"split": variant, "origin": "natural", "subject": "*"}
        instances += [
            {"trap_id": "C10", "instance_id": f"{variant}-S2-C10-natural", **study,
             "handling": "ASK (baseline: is a date-only record on the first-dose day pre-dose?)",
             "probe_cells": _cells(advs, "advs", (pl.col("ABLFL") == "Y") & (pl.col("ADT") == pl.col("TRTSDT")),
                                   ["ABLFL", "BASE"], "ask_default")},
            {"trap_id": "C12", "instance_id": f"{variant}-S2-C12-natural", **study,
             "handling": "FIX (no visit windows: visits as collected, plan section 8.2; D-021)",
             "probe_cells": _cells(advs, "advs", observed & pl.col("AVISITN").is_null(), ["AVISITN"], "exact")},
            {"trap_id": "C13", "instance_id": f"{variant}-S2-C13-natural", **study,
             "handling": "FIX (plan-extract study rule: AVERAGE summary records)",
             "probe_cells": _cells(advs, "advs", pl.col("DTYPE") == "AVERAGE", ["AVAL"], "exact")},
            {"trap_id": "C14", "instance_id": f"{variant}-S2-C14-natural", **study,
             "handling": "ASK (change from baseline on observed records at the Baseline visit)",
             "probe_cells": _cells(advs, "advs", observed & (pl.col("AVISITN") == 0), ["CHG", "PCHG"], "ask_default")},
        ]
    return instances


def build(variant: str, clean_sdtm: dict[str, pl.DataFrame], variant_sdtm: dict[str, pl.DataFrame],
          ledger1: dict[str, Any], ignore: dict[str, set[str]], adsl_merged: dict[str, list[str]] | None = None,
          datasets: tuple[str, ...] = DATASETS) -> tuple[dict[str, pl.DataFrame], dict[str, Any]]:
    """Expected ADaM of the variant and its stage-2 ledger. IGNORE: zero-diff columns per dataset; ADSL_MERGED: the
    ADSL columns merged into ADAE and ADVS (their changes are ledgered in ADSL only)."""
    adsl_merged = adsl_merged or {}
    clean, adam = derive(clean_sdtm, datasets), derive(variant_sdtm, datasets)
    instances = stage2_instances(variant, adam, ledger1)
    # carried stage-1 changes; a cell a stage-2 instance probes belongs to that instance (its kind wins)
    probed = {_ident(c) for i in instances for c in i["probe_cells"]}
    by_subject = {i["subject"]: i for i in ledger1["instances"] if i.get("subject") not in (None, "*")}
    carried: dict[str, dict[str, Any]] = {}
    for ds in datasets:
        skip = ignore.get(ds, set()) | set(adsl_merged.get(ds, []))
        cells, gone = footprint(ds, clean[ds], adam[ds], skip)
        for s in gone:
            if s not in by_subject:
                raise LedgerError(f"{ds}: a record the variant lacks has no stage-1 instance on its subject")
        for cell in cells:
            if _ident(cell) in probed:
                continue
            inst = by_subject.get(cell["key"]["USUBJID"])
            if inst is None:
                raise LedgerError(f"an {ds.upper()} change on {cell['var']} has no stage-1 instance on its subject")
            kind = "ask_default" if "ASK" in inst["handling"] else "exact"
            row = carried.setdefault(inst["instance_id"], {"from_instance": inst["instance_id"], "trap_id": inst["trap_id"],
                                                           "subject": inst["subject"], "handling": inst["handling"], "cells": []})
            row["cells"].append(cell | {"kind": kind})
    ledger = {"variant": variant, "stage": 2, "datasets": list(datasets), "stage1_ledger_sha256": ledger1.get("_sha256"),
              "adsl_merged": {ds: sorted(adsl_merged.get(ds, [])) for ds in datasets if ds != "adsl"},
              "instances": instances, "carried": sorted(carried.values(), key=lambda r: r["from_instance"])}
    return adam, ledger


def derive(sdtm: dict[str, pl.DataFrame], datasets: tuple[str, ...] = DATASETS) -> dict[str, pl.DataFrame]:
    adsl = ra.derive_adsl(sdtm)
    fns = {"adsl": lambda: adsl, "adae": lambda: ra.derive_adae(sdtm, adsl), "advs": lambda: ra.derive_advs(sdtm, adsl)}
    return {ds: fns[ds]() for ds in datasets}


def adsl_merged() -> dict[str, list[str]]:
    cov = yaml.safe_load(ra.COVERAGE.read_text(encoding="utf-8"))["datasets"]
    return {ds: sorted(c for c, b in cols.items() if b == "ADSL") for ds, cols in cov.items() if ds != "adsl"}


def _load(folder: Path) -> dict[str, pl.DataFrame]:
    return {p.stem: pl.read_parquet(p) for p in sorted(folder.glob("*.parquet"))}


def run(ref: Path, variant: str, write: bool = True) -> dict[str, Any]:
    pool = POOLS[variant]
    l1_bytes = (ref / "ledger" / f"{variant}.json").read_bytes()
    ledger1 = json.loads(l1_bytes) | {"_sha256": sha256(l1_bytes)}
    scope = yaml.safe_load(rd.ZERO_DIFF.read_text(encoding="utf-8"))
    ignore = {ds: {e["column"] for e in scope.get("ignore_columns", []) if e.get("dataset") in (ds, None)} for ds in DATASETS}
    adam, ledger = build(variant, ra.derive_pool(ref, pool), _load(ref / "expected" / variant / "sdtm"), ledger1, ignore,
                         adsl_merged())
    lb = (json.dumps(ledger, indent=1, sort_keys=True, default=str) + "\n").encode("utf-8")
    if write:
        out = ref / "expected" / variant / "adam"
        out.mkdir(parents=True, exist_ok=True)
        for ds, df in adam.items():
            df.write_parquet(out / f"{ds}.parquet")
        (ref / "ledger" / f"{variant}-stage2.json").write_bytes(lb)
        (ref / "ledger" / f"{variant}-stage2.sha256").write_text(sha256(lb) + "\n", encoding="utf-8")
    return {"variant": variant, "instances": len(ledger["instances"]), "carried": len(ledger["carried"]),
            "carried_cells": sum(len(r["cells"]) for r in ledger["carried"]),
            "probe_cells": sum(len(i["probe_cells"]) for i in ledger["instances"]),
            "probe_cells_by_instance": {i["instance_id"].split("-S2-")[1]: len(i["probe_cells"]) for i in ledger["instances"]},
            "carried_cells_by_dataset": {ds: sum(c["dataset"] == ds for r in ledger["carried"] for c in r["cells"])
                                         for ds in DATASETS},
            "ledger_sha256": sha256(lb)}


def lock_lines(ref: Path) -> list[str]:
    led = (ref / "ledger" / "test-stage2.json").read_bytes()
    adam = [f"test_expected_{ds}_sha256: {sha256((ref / 'expected' / 'test' / 'adam' / f'{ds}.parquet').read_bytes())}"
            for ds in DATASETS]
    return [f"test_stage2_ledger_sha256: {sha256(led)}", *adam,
            *[f"source {s}: {sha256((REPO / s).read_bytes())}" for s in SOURCES]]


def seal(ref: Path) -> None:
    if LOCK.exists():
        raise LedgerError("the stage-2 test lock exists; re-sealing needs an owner-approved change (delete it by hand)")
    head = ["# Pre-registration of the sealed stage-2 TEST ledger (P4b U5; ADAE and ADVS added in U7c) and the stage-2",
            "# metrics (agent/metrics/stage2-v1.yaml). Separate from test-ledger.lock (stage 1).",
            "# Verify: uv run --env-file .env python -m datagen.stage2_ledger --check   (match / mismatch only)",
            "# Re-frozen only by an owner-approved change."]
    LOCK.write_text("\n".join(head + lock_lines(ref)) + "\n", encoding="utf-8", newline="\n")


def check(ref: Path) -> dict[str, Any]:
    want = [ln for ln in LOCK.read_text(encoding="utf-8").splitlines() if ln and not ln.startswith("#")]
    have = lock_lines(ref)
    differs = [w.split(":")[0] for w, h in zip(want, have, strict=False) if w != h]
    return {"test_stage2_lock": "match" if want == have else "mismatch", "differs": differs}


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s", stream=sys.stderr)
    ap = argparse.ArgumentParser(prog="datagen.stage2_ledger", description=__doc__.splitlines()[0])
    ap.add_argument("--variant", choices=sorted(POOLS))
    ap.add_argument("--seal", action="store_true", help="write docs/experiment/test-ledger-stage2.lock (test only, once)")
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args(argv)
    try:
        ref = reference_dir()
        if a.check:
            out = check(ref)
            print(json.dumps(out, indent=1))
            return 0 if out["test_stage2_lock"] == "match" else 1
        if not a.variant:
            ap.error("--variant or --check is required")
        out = run(ref, a.variant)
        if a.seal:
            if a.variant != "test":
                ap.error("--seal applies to the test variant only")
            seal(ref)
            out["sealed"] = True
        if a.variant == "test":   # the sealed split: counts only, no ledger hash detail beyond the lock
            out = {k: out[k] for k in ("variant", "instances", "carried") if k in out} | {"sealed": out.get("sealed", False)}
    except (FetchError, rd.DeriveError, ra.DeriveError, LedgerError) as e:
        log.error("%s", e)
        return 1
    print(json.dumps(out, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
