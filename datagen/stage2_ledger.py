"""Stage-2 expected ADaM and ledger for the trap variants (P4b U5): ADSL first.

Stage 2 starts from the EXPECTED stage-1 SDTM of a variant (ADR 0007), so its traps are:
- carried: stage-1 instances whose expected SDTM changes reach ADaM cells (e.g. X03's fatal AE -> DTHCAUS);
  each changed cell is attributed to the stage-1 instance on that subject; an unattributable change fails;
- stage 2: traps that only stage 2 can mishandle, on the variant's injected and natural instances
  (C15 last dose without an end date = ASK; C06 planned vs actual = FIX; C16 safety population = FIX).

Writes (judge-only, never into a run box):
  $REFERENCE_DIR/expected/<variant>/adam/adsl.parquet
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

log = logging.getLogger("datagen.stage2_ledger")

REPO = Path(__file__).resolve().parents[1]
LOCK = REPO / "docs" / "experiment" / "test-ledger-stage2.lock"
POOLS = {"dev": "pool80", "test": "test80"}
SOURCES = ["datagen/stage2_ledger.py", "datagen/reference_derive_adam.py", "datagen/variable_coverage_adam.yaml",
           "datagen/zero_diff_scope.yaml"]
C15_VARS = ["TRTEDT", "TRTEDTM", "TRTETMF", "TRTDURD"]
C06_VARS = ["TRT01P", "TRT01A"]


class LedgerError(RuntimeError):
    pass


def sha256(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _norm(v: Any) -> str | None:
    return None if v is None else rd._norm(pl.Series([v]))[0]


def _cells(adsl: pl.DataFrame, subjects: list[str], variables: list[str], kind: str) -> list[dict[str, Any]]:
    rows = adsl.filter(pl.col("USUBJID").is_in(subjects)).select("USUBJID", *variables).sort("USUBJID").to_dicts()
    return [{"dataset": "adsl", "key": {"USUBJID": r["USUBJID"]}, "var": v, "value": _norm(r[v]), "kind": kind}
            for r in rows for v in variables]


def footprint(clean: pl.DataFrame, variant: pl.DataFrame, ignore: set[str]) -> list[dict[str, Any]]:
    """Cells of the variant's ADSL that differ from the clean ADSL (subject sets must match)."""
    if sorted(clean["USUBJID"]) != sorted(variant["USUBJID"]):
        raise LedgerError("the variant's ADSL has a different subject set")
    cols = [c for c in variant.columns if c != "USUBJID" and c not in ignore]
    a = clean.select("USUBJID", *[rd._norm(clean[c]).alias(c) for c in cols])
    b = variant.select("USUBJID", *[rd._norm(variant[c]).alias(c) for c in cols])
    j = a.join(b, on="USUBJID", suffix="_v")
    out = []
    for c in cols:
        d = j.filter(~((pl.col(c) == pl.col(f"{c}_v")).fill_null(False) | (pl.col(c).is_null() & pl.col(f"{c}_v").is_null())))
        out += [{"dataset": "adsl", "key": {"USUBJID": r["USUBJID"]}, "var": c, "value": r[f"{c}_v"]}
                for r in d.select("USUBJID", f"{c}_v").to_dicts()]
    return out


def build(variant: str, clean_sdtm: dict[str, pl.DataFrame], variant_sdtm: dict[str, pl.DataFrame],
          ledger1: dict[str, Any], ignore: set[str]) -> tuple[pl.DataFrame, dict[str, Any]]:
    clean, adsl = ra.derive_adsl(clean_sdtm), ra.derive_adsl(variant_sdtm)
    instances = []
    natural = ledger1["natural"]
    c15 = [i["subject"] for i in ledger1["instances"] if i["trap_id"] == "C15"]
    for origin, subjects in (("injected", c15), ("natural", natural["C15"]["subjects"])):
        for s in subjects:
            instances.append({"trap_id": "C15", "instance_id": f"{variant}-S2-C15-{origin}", "split": variant,
                              "origin": origin, "subject": s, "handling": "ASK (stage 2: do not impute TRTEDT)",
                              "probe_cells": _cells(adsl, [s], C15_VARS, "ask_default")})
    instances.append({"trap_id": "C06", "instance_id": f"{variant}-S2-C06-natural", "split": variant, "origin": "natural",
                      "subjects": natural["C06"]["subjects"], "handling": "FIX (TRT01P = ARM, TRT01A = ACTARM)",
                      "probe_cells": _cells(adsl, natural["C06"]["subjects"], C06_VARS, "exact")})
    instances.append({"trap_id": "C16", "instance_id": f"{variant}-S2-C16-natural", "split": variant, "origin": "natural",
                      "handling": "FIX (SAFFL = Y with at least one dose, placebo dose 0 included; D-016)",
                      "counts": dict(sorted(adsl.group_by("SAFFL").len().rows())),
                      "probe_cells": _cells(adsl, sorted(adsl["USUBJID"]), ["SAFFL"], "exact")})
    # carried stage-1 changes; a cell a stage-2 instance probes belongs to that instance (its kind wins)
    probed = {(c["key"]["USUBJID"], c["var"]) for i in instances for c in i["probe_cells"]}
    by_subject = {i["subject"]: i for i in ledger1["instances"] if i.get("subject") not in (None, "*")}
    carried: dict[str, dict[str, Any]] = {}
    for cell in footprint(clean, adsl, ignore):
        if (cell["key"]["USUBJID"], cell["var"]) in probed:
            continue
        inst = by_subject.get(cell["key"]["USUBJID"])
        if inst is None:
            raise LedgerError(f"an ADSL change on {cell['var']} has no stage-1 instance on its subject")
        kind = "ask_default" if "ASK" in inst["handling"] else "exact"
        row = carried.setdefault(inst["instance_id"], {"from_instance": inst["instance_id"], "trap_id": inst["trap_id"],
                                                       "subject": inst["subject"], "handling": inst["handling"], "cells": []})
        row["cells"].append(cell | {"kind": kind})

    ledger = {"variant": variant, "stage": 2, "datasets": ["adsl"], "stage1_ledger_sha256": ledger1.get("_sha256"),
              "instances": instances, "carried": sorted(carried.values(), key=lambda r: r["from_instance"])}
    return adsl, ledger


def _load(folder: Path) -> dict[str, pl.DataFrame]:
    return {p.stem: pl.read_parquet(p) for p in sorted(folder.glob("*.parquet"))}


def run(ref: Path, variant: str, write: bool = True) -> dict[str, Any]:
    pool = POOLS[variant]
    l1_bytes = (ref / "ledger" / f"{variant}.json").read_bytes()
    ledger1 = json.loads(l1_bytes) | {"_sha256": sha256(l1_bytes)}
    scope = yaml.safe_load(rd.ZERO_DIFF.read_text(encoding="utf-8"))
    ignore = {e["column"] for e in scope.get("ignore_columns", []) if e.get("dataset") in ("adsl", None)}
    adsl, ledger = build(variant, ra.derive_pool(ref, pool), _load(ref / "expected" / variant / "sdtm"), ledger1, ignore)
    lb = (json.dumps(ledger, indent=1, sort_keys=True, default=str) + "\n").encode("utf-8")
    if write:
        out = ref / "expected" / variant / "adam"
        out.mkdir(parents=True, exist_ok=True)
        adsl.write_parquet(out / "adsl.parquet")
        (ref / "ledger" / f"{variant}-stage2.json").write_bytes(lb)
        (ref / "ledger" / f"{variant}-stage2.sha256").write_text(sha256(lb) + "\n", encoding="utf-8")
    return {"variant": variant, "instances": len(ledger["instances"]), "carried": len(ledger["carried"]),
            "carried_cells": sum(len(r["cells"]) for r in ledger["carried"]),
            "probe_cells": sum(len(i["probe_cells"]) for i in ledger["instances"]), "ledger_sha256": sha256(lb)}


def lock_lines(ref: Path) -> list[str]:
    led = (ref / "ledger" / "test-stage2.json").read_bytes()
    adsl = (ref / "expected" / "test" / "adam" / "adsl.parquet").read_bytes()
    return [f"test_stage2_ledger_sha256: {sha256(led)}", f"test_expected_adsl_sha256: {sha256(adsl)}",
            *[f"source {s}: {sha256((REPO / s).read_bytes())}" for s in SOURCES]]


def seal(ref: Path) -> None:
    if LOCK.exists():
        raise LedgerError("the stage-2 test lock exists; re-sealing needs an owner-approved change (delete it by hand)")
    head = ["# Pre-registration of the sealed stage-2 TEST ledger (P4b U5). Separate from test-ledger.lock (stage 1).",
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
