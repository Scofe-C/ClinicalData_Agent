"""Apply the owner-approved reference adaptations, then draw the 80-subject pool (judge-side).

Reads   $REFERENCE_DIR/full/{sdtm,adam}/*.parquet
Writes  $REFERENCE_DIR/adapted/{sdtm,adam}/*.parquet    all subjects, adaptations applied
        $REFERENCE_DIR/pool80/{sdtm,adam}/*.parquet     the stratified subject pool
        $REFERENCE_DIR/pool80/MANIFEST.json             seed, strata, subjects, hashes, adaptation log
        $REFERENCE_DIR/test80/{sdtm,adam}/*.parquet     the TEST pool: same strata, disjoint from pool80 (P3 U2)
        $REFERENCE_DIR/test80/MANIFEST.json             its seed, strata, subjects, hashes
Prints  a values-free summary (counts only).

Adaptations (docs/experiment/reference-adaptations.md; rulings in reference-gap-report.md):
  RA01  DM: screen failures get null ARM/ARMCD/ACTARM/ACTARMCD; ARMNRS is kept      (A2)
  RA02  ADaM: the same subjects' arm/treatment columns holding a screen-failure label -> null (A2)
  RA03  SUPPDM: drop population-flag records QNAM in {ITT, SAFETY}                    (A3)
Nothing else is changed. Collected values are never touched (core data principle).

    uv run --env-file .env python -m datagen.adapt_reference
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import random
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from datagen.fetch_reference import FetchError, reference_dir

log = logging.getLogger("datagen.adapt_reference")

SEED = 20261211
POOL_SIZE = 80
TEST_SEED = 20261212   # owner ruling P3: a separate test pool, never seen during development
TEST_POOL = "test80"
SCREEN_FAILURE = "SCREEN FAILURE"
DM_ARM_COLUMNS = ("ARM", "ARMCD", "ACTARM", "ACTARMCD")
# ADaM columns that copy or derive from the arm; only cells holding a screen-failure label are nulled.
ADAM_ARM_COLUMNS = ("ARM", "ARMCD", "ACTARM", "ACTARMCD", "TRT01P", "TRT01A", "TRTP", "TRTA")
DROP_SUPPDM_QNAM = frozenset({"ITT", "SAFETY"})
# Reference columns the eval diff must ignore (owner ruling A1: EPOCH gap accepted).
DIFF_IGNORE_COLUMNS = ["EPOCH"]

Tables = dict[str, pa.Table]


@dataclass(frozen=True)
class Rule:
    id: str
    ruling: str
    description: str
    apply: Callable[[Tables, Tables, set[str]], dict[str, int]]


# --------------------------------------------------------------------------- helpers
def _null_where(table: pa.Table, column: str, mask: pa.ChunkedArray) -> tuple[pa.Table, int]:
    """Set `column` to null where mask is true; keeps the field (and its label metadata)."""
    idx = table.schema.get_field_index(column)
    col = table.column(column)
    hit = pc.and_(pc.fill_null(mask, False), pc.is_valid(col))
    n = pc.sum(pc.cast(hit, pa.int64())).as_py() or 0
    new = pc.if_else(hit, pa.scalar(None, type=col.type), col)
    return table.set_column(idx, table.schema.field(idx), new), n


def screen_failure_subjects(sdtm: Tables) -> set[str]:
    dm = sdtm["dm"]
    mask = pc.equal(pc.utf8_upper(dm.column("ARMNRS")), SCREEN_FAILURE)
    return set(pc.filter(dm.column("USUBJID"), pc.fill_null(mask, False)).to_pylist())


def _sf_labels(sdtm: Tables, sf: set[str]) -> set[str]:
    """Original arm labels/codes carried by screen failures (e.g. 'Screen Failure', 'Scrnfail')."""
    dm = sdtm["dm"]
    in_sf = pc.is_in(dm.column("USUBJID"), pa.array(sorted(sf)))
    vals: set[str] = set()
    for c in DM_ARM_COLUMNS:
        if c in dm.column_names:
            vals |= {v for v in pc.filter(dm.column(c), in_sf).to_pylist() if v is not None}
    return vals


# --------------------------------------------------------------------------- rules
def ra01(sdtm: Tables, adam: Tables, sf: set[str]) -> dict[str, int]:
    dm = sdtm["dm"]
    in_sf = pc.is_in(dm.column("USUBJID"), pa.array(sorted(sf)))
    counts = {}
    for c in DM_ARM_COLUMNS:
        if c in dm.column_names:
            dm, counts[f"dm.{c}"] = _null_where(dm, c, in_sf)
    sdtm["dm"] = dm
    return counts


def make_ra02(labels: set[str]) -> Callable[[Tables, Tables, set[str]], dict[str, int]]:
    def ra02(sdtm: Tables, adam: Tables, sf: set[str]) -> dict[str, int]:
        counts = {}
        for name, t in adam.items():
            if "USUBJID" not in t.column_names:
                continue
            in_sf = pc.is_in(t.column("USUBJID"), pa.array(sorted(sf)))
            for c in ADAM_ARM_COLUMNS:
                if c in t.column_names and pa.types.is_string(t.schema.field(c).type):
                    is_label = pc.is_in(t.column(c), pa.array(sorted(labels)))
                    t, n = _null_where(t, c, pc.and_(in_sf, pc.fill_null(is_label, False)))
                    if n:
                        counts[f"{name}.{c}"] = n
            adam[name] = t
        return counts
    return ra02


def ra03(sdtm: Tables, adam: Tables, sf: set[str]) -> dict[str, int]:
    supp = sdtm["suppdm"]
    keep = pc.invert(pc.fill_null(pc.is_in(supp.column("QNAM"), pa.array(sorted(DROP_SUPPDM_QNAM))), False))
    sdtm["suppdm"] = supp.filter(keep)
    return {"suppdm.rows_removed": supp.num_rows - sdtm["suppdm"].num_rows}


# --------------------------------------------------------------------------- pool
def allocate(strata: dict[tuple[str, str], list[str]], size: int) -> dict[tuple[str, str], int]:
    """Proportional allocation with largest remainders; every non-empty stratum gets >= 1."""
    total = sum(len(v) for v in strata.values())
    quotas = {k: size * len(v) / total for k, v in strata.items()}
    alloc = {k: max(1, int(q)) for k, q in quotas.items()}
    for k in sorted(quotas, key=lambda k: (-(quotas[k] - int(quotas[k])), k)):
        if sum(alloc.values()) >= size:
            break
        alloc[k] += 1
    return {k: min(n, len(strata[k])) for k, n in alloc.items()}


def draw_pool(full_dm: pa.Table, seed: int = SEED, size: int = POOL_SIZE,
              exclude: frozenset[str] = frozenset()) -> tuple[list[str], dict[str, Any]]:
    """Stratify by the ORIGINAL planned x actual arm codes (keeps screen failures and ARM != ACTARM).
    `exclude` removes subjects first (the test pool excludes the dev pool)."""
    rows = [r for r in full_dm.select(["USUBJID", "ARMCD", "ACTARMCD"]).to_pylist() if r["USUBJID"] not in exclude]
    strata: dict[tuple[str, str], list[str]] = {}
    for r in rows:
        strata.setdefault((r["ARMCD"] or "<none>", r["ACTARMCD"] or "<none>"), []).append(r["USUBJID"])
    alloc = allocate(strata, size)
    rng = random.Random(seed)
    chosen: list[str] = []
    for k in sorted(strata):
        chosen += rng.sample(sorted(strata[k]), alloc[k])
    info = {"seed": seed, "size": len(chosen),
            "strata": [{"planned": k[0], "actual": k[1], "available": len(strata[k]), "drawn": alloc[k]}
                       for k in sorted(strata)]}
    return sorted(chosen), info


def subset(tables: Tables, subjects: list[str]) -> tuple[Tables, list[str]]:
    """Keep the pool's subjects; datasets left empty are omitted (empty datasets are not submitted,
    and an empty XPT made CORE fail to build its evaluation datasets: P1 U4)."""
    keep = pa.array(subjects, type=pa.string())
    out, empty = {}, []
    for n, t in tables.items():
        s = t.filter(pc.is_in(t.column("USUBJID"), keep)) if "USUBJID" in t.column_names else t
        (out.__setitem__(n, s) if s.num_rows else empty.append(n))
    return out, empty


# --------------------------------------------------------------------------- io + run
def _read(d: Path) -> Tables:
    return {p.stem: pq.read_table(p) for p in sorted(d.glob("*.parquet"))}


def _write(tables: Tables, d: Path) -> dict[str, dict[str, Any]]:
    d.mkdir(parents=True, exist_ok=True)
    out = {}
    for n, t in tables.items():
        p = d / f"{n}.parquet"
        pq.write_table(t, p)
        out[n] = {"rows": t.num_rows, "sha256": hashlib.sha256(p.read_bytes()).hexdigest()}
    return out


def write_pool(ref: Path, name: str, sdtm: Tables, adam: Tables, subjects: list[str],
               info: dict[str, Any], extra: dict[str, Any]) -> dict[str, Any]:
    pool_sdtm, empty_sdtm = subset(sdtm, subjects)
    pool_adam, empty_adam = subset(adam, subjects)
    for d in (ref / name / "sdtm", ref / name / "adam"):  # never leave a stale file from a prior run
        for stale in d.glob("*.parquet") if d.exists() else []:
            if stale.stem in empty_sdtm + empty_adam:
                stale.unlink()
    files = {"sdtm": _write(pool_sdtm, ref / name / "sdtm"), "adam": _write(pool_adam, ref / name / "adam")}
    manifest = {**extra, "pool": {**info, "subjects": subjects},
                "pool_omitted_empty": sorted(empty_sdtm + empty_adam), "pool_files": files}
    (ref / name / "MANIFEST.json").write_text(json.dumps(manifest, indent=1) + "\n", encoding="utf-8")
    return manifest


def run(ref: Path) -> dict[str, Any]:
    sdtm, adam = _read(ref / "full" / "sdtm"), _read(ref / "full" / "adam")
    for need in ("dm", "suppdm"):
        if need not in sdtm:
            raise FetchError(f"reference is missing sdtm/{need}")
    original_dm = sdtm["dm"]
    sf = screen_failure_subjects(sdtm)
    labels = _sf_labels(sdtm, sf)
    rules = [
        Rule("RA01", "A2", "DM screen failures: null ARM/ARMCD/ACTARM/ACTARMCD, keep ARMNRS", ra01),
        Rule("RA02", "A2", "ADaM: null arm/treatment cells holding a screen-failure label", make_ra02(labels)),
        Rule("RA03", "A3", "SUPPDM: drop QNAM ITT and SAFETY", ra03),
    ]
    log_entries = []
    for r in rules:
        counts = r.apply(sdtm, adam, sf)
        log_entries.append({"rule": r.id, "ruling": r.ruling, "description": r.description, "changes": counts})
    adapted = {"sdtm": _write(sdtm, ref / "adapted" / "sdtm"), "adam": _write(adam, ref / "adapted" / "adam")}

    subjects, pool_info = draw_pool(original_dm)
    common = {"schema_version": 1,
              "source_manifest_sha256": hashlib.sha256((ref / "MANIFEST.json").read_bytes()).hexdigest(),
              "screen_failure_subjects": len(sf), "adaptations": log_entries,
              "diff_ignore_columns": DIFF_IGNORE_COLUMNS}
    manifest = write_pool(ref, "pool80", sdtm, adam, subjects, pool_info, {**common, "adapted_files": adapted})
    test_subjects, test_info = draw_pool(original_dm, TEST_SEED, POOL_SIZE, frozenset(subjects))
    if set(test_subjects) & set(subjects):
        raise FetchError("test pool overlaps the dev pool")
    test = write_pool(ref, TEST_POOL, sdtm, adam, test_subjects, test_info, common)
    manifest["test_pool"] = {k: v for k, v in test.items() if k not in common}
    return manifest


def summary(manifest: dict[str, Any]) -> dict[str, Any]:
    """Values-free: no subject ids, no data values (strata show arm codes = design labels)."""
    return {
        "screen_failure_subjects": manifest["screen_failure_subjects"],
        "adaptations": manifest["adaptations"],
        "diff_ignore_columns": manifest["diff_ignore_columns"],
        "pool": {k: v for k, v in manifest["pool"].items() if k != "subjects"},
        "pool_omitted_empty": manifest["pool_omitted_empty"],
        "pool_rows": {kind: {n: f["rows"] for n, f in files.items()} for kind, files in manifest["pool_files"].items()},
        "test_pool": {k: v for k, v in manifest["test_pool"]["pool"].items() if k != "subjects"},
        "test_pool_omitted_empty": manifest["test_pool"]["pool_omitted_empty"],
    }


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s", stream=sys.stderr)
    argparse.ArgumentParser(prog="datagen.adapt_reference", description=__doc__.splitlines()[0]).parse_args(argv)
    try:
        manifest = run(reference_dir())
    except FetchError as e:
        log.error("%s", e)
        return 1
    log.info("adapted + pool80 written under $REFERENCE_DIR (MANIFEST is judge-only)")
    print(json.dumps(summary(manifest), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
