"""Build the stage-1 input bundle next to the clean ODM (judge-side generator).

Reads   $REFERENCE_DIR/pool80/sdtm/*.parquet, $REFERENCE_DIR/inputs/clean/odm/snapshot.xml (must be current),
        datagen/odm_design.yaml
Writes  $REFERENCE_DIR/inputs/clean/crf/blank.md            arm A: rendered from the ODM metadata only
        $REFERENCE_DIR/inputs/clean/crf/annotated.md        arm B: blank + SDTM annotations (aCRF)
        $REFERENCE_DIR/inputs/clean/design/*.parquet        protocol design tables (no subject data)
        $REFERENCE_DIR/inputs/clean/design/README.md        the same tables, for reading
        $REFERENCE_DIR/inputs/clean/MANIFEST.json     hashes, generator hashes, arm visibility (runner only)
Prints  a values-free summary: files, row counts, and how well each table reproduces the pool.

    uv run --env-file .env python -m datagen.build_inputs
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

from datagen import build_odm as bo
from datagen import render_crf
from datagen.fetch_reference import FetchError, reference_dir

log = logging.getLogger("datagen.build_inputs")
ROOT = Path(__file__).resolve().parent.parent
GENERATOR_SOURCES = ("datagen/build_inputs.py", "datagen/build_odm.py", "datagen/render_crf.py",
                     "datagen/odm_design.yaml")
ARMS = {"A": "blank CRF", "B": "annotated CRF (aCRF)"}
BOTH = ["A", "B"]

# Design tables: (source datasets, key, dependent columns). Each key must determine its columns.
LOOKUPS: dict[str, tuple[tuple[str, ...], list[str], list[str]]] = {
    "vs_tests": (("vs",), ["VSTESTCD"], ["VSTEST", "VSSTRESU"]),
    "vs_timepoints": (("vs",), ["VSTPT"], ["VSTPTNUM", "VSELTM", "VSTPTREF"]),
    "supp_qualifiers": (("suppae", "suppdm"), ["RDOMAIN", "QNAM"], ["IDVAR", "QLABEL", "QORIG", "QEVAL"]),
}
# Only qualifiers with a ruling (D-011, D-012). EFFICACY is outside the zero-diff scope.
# A looked-up column that is null when the record has no result (D-013: tests not done have no VSSTRESU).
ONLY_WITH_RESULT = {"VSSTRESU": "VSORRES"}
RULED_QNAMS = ("AETRTEM", "COMPLT8", "COMPLT16", "COMPLT24")
# Study constants a ruling points to (D-006).
CONSTANTS = (("ex", "EXDOSU"), ("ex", "EXDOSFRM"), ("ex", "EXDOSFRQ"), ("ex", "EXROUTE"))
VISITDY_SOURCES = ("sv", "ex", "vs")
COVERAGE = Path(__file__).with_name("variable_coverage.yaml")
ZERO_DIFF = Path(__file__).with_name("zero_diff_scope.yaml")
DECISIONS = ROOT / "pipeline" / "decisions"
BASES = {"IG", "unruled", "excluded", "empty"}


class InputsError(RuntimeError):
    pass


def sha256(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


# --------------------------------------------------------------------------- design tables
def lookup(df: pl.DataFrame, key: list[str], cols: list[str], name: str) -> pl.DataFrame:
    """One row per key; a column with two non-missing values for one key is refused."""
    df = df.filter(pl.all_horizontal(pl.col(k).is_not_null() for k in key))
    agg = df.group_by(key).agg([pl.col(c).drop_nulls().unique().alias(c) for c in cols])
    for c in cols:
        bad = agg.filter(pl.col(c).list.len() > 1).height
        if bad:
            raise InputsError(f"{name}: {bad} value(s) of {'+'.join(key)} map to more than one {c}")
    return agg.with_columns([pl.col(c).list.first().alias(c) for c in cols]).sort(key)


def visit_schedule(sdtm: dict[str, pl.DataFrame], plan: bo.Plan) -> pl.DataFrame:
    """Scheduled events of the ODM with their VISITNUM, VISIT and planned day."""
    ev = pl.DataFrame({"STUDYEVENTOID": [e["oid"] for e in plan.events],
                       "VISITNUM": [float(e["visitnum"]) for e in plan.events],
                       "VISIT": [e["name"] for e in plan.events]})
    pairs = [sdtm[d].select(pl.col("VISITNUM").cast(pl.Float64), pl.col("VISITDY").cast(pl.Float64))
             for d in VISITDY_SOURCES if d in sdtm and "VISITDY" in sdtm[d].columns]
    if pairs:
        dy = lookup(pl.concat(pairs).join(ev.select("VISITNUM"), on="VISITNUM", how="semi"),
                    ["VISITNUM"], ["VISITDY"], "visit_schedule")
    else:
        dy = pl.DataFrame(schema={"VISITNUM": pl.Float64, "VISITDY": pl.Float64})
    return ev.join(dy, on="VISITNUM", how="left").sort("VISITNUM")


def study_constants(sdtm: dict[str, pl.DataFrame]) -> pl.DataFrame:
    rows = []
    for ds, var in CONSTANTS:
        if ds not in sdtm or var not in sdtm[ds].columns:
            raise InputsError(f"study constant {ds}.{var} is not in the pool")
        col = sdtm[ds][var]
        vals = col.drop_nulls().unique().to_list()
        if len(vals) != 1 or col.null_count():
            raise InputsError(f"{ds}.{var} is not a constant ({len(vals)} values, {col.null_count()} missing)")
        rows.append({"DOMAIN": ds.upper(), "VARIABLE": var, "VALUE": str(vals[0])})
    return pl.DataFrame(rows, schema={"DOMAIN": pl.String, "VARIABLE": pl.String, "VALUE": pl.String})


def design_tables(sdtm: dict[str, pl.DataFrame], plan: bo.Plan,
                  supp_extra: list[dict[str, Any]] | None = None) -> dict[str, pl.DataFrame]:
    """`supp_extra`: qualifier rows the design declares although no pool has them (study build v3)."""
    out = {"visit_schedule": visit_schedule(sdtm, plan), "study_constants": study_constants(sdtm)}
    for name, (sources, key, cols) in LOOKUPS.items():
        frames = [sdtm[s].select(key + cols) for s in sources if s in sdtm]
        if not frames:
            raise InputsError(f"{name}: none of {sources} is in the pool")
        df = pl.concat(frames, how="vertical_relaxed")
        if name == "supp_qualifiers":
            df = df.filter(pl.col("QNAM").is_in(RULED_QNAMS))
            if supp_extra:
                df = pl.concat([df, pl.DataFrame(supp_extra, schema={c: pl.String for c in key + cols})],
                               how="vertical_relaxed")
        out[name] = lookup(df, key, cols, name)
    return dict(sorted(out.items()))


def _same(a: str, b: str) -> pl.Expr:
    return (pl.col(a) == pl.col(b)).fill_null(False) | (pl.col(a).is_null() & pl.col(b).is_null())


def reproduction(sdtm: dict[str, pl.DataFrame], tables: dict[str, pl.DataFrame], prefix: str) -> dict[str, Any]:
    """Join each table back onto the pool; count rows where the looked-up value differs (values-free)."""
    res: dict[str, Any] = {}
    vs_ = tables["visit_schedule"].select("VISITNUM", pl.col("VISITDY").alias("_t"))
    for d in VISITDY_SOURCES:
        if d in sdtm and "VISITDY" in sdtm[d].columns:
            df = sdtm[d].with_columns(pl.col("VISITNUM").cast(pl.Float64), pl.col("VISITDY").cast(pl.Float64))
            j = df.join(vs_, on="VISITNUM", how="left")
            uns = pl.col("VISIT").str.starts_with(prefix) if "VISIT" in df.columns else pl.lit(False)
            j = j.with_columns(pl.when(uns).then(None).otherwise(pl.col("_t")).alias("_t"))
            res[f"{d}.VISITDY"] = {"checked": j.height, "differ": j.filter(~_same("VISITDY", "_t")).height}
    for name, (sources, key, cols) in LOOKUPS.items():
        t = tables[name].rename({c: f"_t_{c}" for c in cols})
        for s in sources:
            if s not in sdtm:
                continue
            df = sdtm[s].filter(pl.all_horizontal(pl.col(k).is_not_null() for k in key))
            if name == "supp_qualifiers":
                df = df.filter(pl.col("QNAM").is_in(RULED_QNAMS))
            j = df.join(t, on=key, how="left")
            for c in cols:
                if c in ONLY_WITH_RESULT and ONLY_WITH_RESULT[c] in j.columns:
                    j = j.with_columns(pl.when(pl.col(ONLY_WITH_RESULT[c]).is_null()).then(None)
                                       .otherwise(pl.col(f"_t_{c}")).alias(f"_t_{c}"))
                res[f"{s}.{c}"] = {"checked": j.height, "differ": j.filter(~_same(c, f"_t_{c}")).height}
    return dict(sorted(res.items()))


def tables_markdown(tables: dict[str, pl.DataFrame]) -> str:
    out = ["# Study design tables", "",
           "Protocol-level design data for stage 1. The `.parquet` files are what specs read; this page shows the same rows.",
           "Rulings that use them: pipeline/decisions (D-006, D-008, D-009, D-011, D-012, D-013).", ""]
    for name, df in tables.items():
        out += [f"## {name}.parquet", "", "| " + " | ".join(df.columns) + " |", "|" + "---|" * df.width]
        for row in df.iter_rows():
            out.append("| " + " | ".join("" if v is None else bo.fmt(v) or "" for v in row) + " |")
        out.append("")
    return "\n".join(out).rstrip() + "\n"


# --------------------------------------------------------------------------- coverage (P2 gate)
def coverage(sdtm: dict[str, pl.DataFrame], design: dict[str, Any], cov: dict[str, Any],
             zero_diff: dict[str, Any], rulings: set[str]) -> dict[str, Any]:
    """Every pool column needs a basis: an ODM item, a ruling, IG, unruled, excluded or empty (values-free)."""
    odm: dict[str, set[str]] = {}
    for f in design["forms"]:
        specs = f.get("items", []) + f.get("group_items", []) + f.get("test_items", [])
        vs = {v for i in specs for v in (i["var"], i.get("decode_var")) if v}
        odm.setdefault(f["domain"], set()).update(vs | ({f["test_var"]} if f.get("test_var") else set()))
    excluded = {(e.get("dataset"), e["column"]) for e in zero_diff.get("ignore_columns", [])}
    skipped = {e["dataset"] for e in zero_diff.get("ignore_datasets", [])}
    problems: list[str] = []
    counts: dict[str, int] = {}
    for ds, df in sorted(sdtm.items()):
        if ds in skipped:
            counts["excluded dataset"] = counts.get("excluded dataset", 0) + df.width
            continue
        explicit = {**cov.get("all_datasets", {}), **cov.get("datasets", {}).get(ds, {})}
        for col in df.columns:
            basis = explicit.get(col) or ("ODM" if col in odm.get(ds, set()) else None)
            if basis is None:
                problems.append(f"{ds}.{col}: no basis")
                continue
            if basis not in BASES | {"ODM"} and basis not in rulings:
                problems.append(f"{ds}.{col}: cites unknown ruling {basis}")
            if basis == "empty" and df[col].null_count() != df.height:
                problems.append(f"{ds}.{col}: marked empty but has values")
            if basis == "excluded" and not ({(ds, col), (None, col)} & excluded):
                problems.append(f"{ds}.{col}: marked excluded but not in zero_diff_scope.yaml")
            key = "D-xxx" if basis.startswith("D-") else basis
            counts[key] = counts.get(key, 0) + 1
    return {"columns_by_basis": dict(sorted(counts.items())), "problems": problems}


# --------------------------------------------------------------------------- bundle
def write_bundle(inputs: Path, xml: bytes, design: dict[str, Any], tables: dict[str, pl.DataFrame],
                 design_path: Path, pool_manifest: Path, extra: dict[str, Any] | None = None,
                 extra_annotations: dict[str, str] | None = None) -> tuple[dict[str, Any], bytes]:
    """One self-contained variant bundle: ODM, blank CRF, aCRF, design tables, MANIFEST (runner-only).
    `extra_annotations`: aCRF text for items a trap variant adds (e.g. a shared ItemOID, S06)."""
    ann, notes, study_notes = render_crf.annotations(design)
    ann = {**ann, **(extra_annotations or {})}
    files: dict[str, tuple[bytes, list[str]]] = {
        "odm/snapshot.xml": (xml, BOTH),
        "crf/blank.md": (render_crf.render(xml).encode("utf-8"), ["A"]),
        "crf/annotated.md": (render_crf.render(xml, ann, notes, study_notes).encode("utf-8"), ["B"]),
    }
    (inputs / "design").mkdir(parents=True, exist_ok=True)
    for name, df in tables.items():
        p = inputs / "design" / f"{name}.parquet"
        df.write_parquet(p)
        files[f"design/{name}.parquet"] = (p.read_bytes(), BOTH)
    files["design/README.md"] = (tables_markdown(tables).encode("utf-8"), BOTH)
    for rel, (data, _) in files.items():
        p = inputs / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        if not p.is_file() or p.read_bytes() != data:
            p.write_bytes(data)
    manifest = {
        "version": 1,
        "note": "Runner-only: copies each file into a run per its arms. This MANIFEST is never distributed.",
        "arms": ARMS,
        "generator": {"module": "datagen.build_inputs",
                      "sources": {s: sha256((ROOT / s).read_bytes()) for s in GENERATOR_SOURCES}},
        "design_sha256": sha256(design_path.read_bytes()),
        "pool_manifest_sha256": sha256(pool_manifest.read_bytes()),
        **(extra or {}),
        "files": [{"path": rel, "sha256": sha256(data), "bytes": len(data), "arms": arms}
                  for rel, (data, arms) in sorted(files.items())],
    }
    mbytes = (json.dumps(manifest, indent=1) + "\n").encode("utf-8")
    (inputs / "MANIFEST.json").write_bytes(mbytes)
    return manifest, mbytes


# --------------------------------------------------------------------------- run
def build(ref: Path, design_path: Path = bo.DESIGN) -> dict[str, Any]:
    design = yaml.safe_load(design_path.read_text(encoding="utf-8"))
    pool_manifest = ref / "pool80" / "MANIFEST.json"
    if not pool_manifest.is_file():
        raise InputsError("pool80/MANIFEST.json is missing (run datagen.adapt_reference)")
    st = bo.study(ref, design)
    raw = {p: bo.load_pool(ref / p / "sdtm") for p in st.pools}   # without the CRF-only fields
    sdtm, plan = raw["pool80"], st.plans["pool80"]
    covs = {}
    for name, frames in raw.items():
        covs[name] = coverage(frames, design, yaml.safe_load(COVERAGE.read_text(encoding="utf-8")),
                              yaml.safe_load(ZERO_DIFF.read_text(encoding="utf-8")),
                              {p.stem for p in DECISIONS.glob("D-*.yaml")})
        if covs[name]["problems"]:
            raise InputsError(f"variable coverage ({name}): " + "; ".join(covs[name]["problems"]))
    cov = covs["pool80"]
    inputs = bo.variant_dir(ref)
    odm_path = inputs / "odm" / "snapshot.xml"
    xml = bo.render(plan, design, st.metadata)
    if not odm_path.is_file() or odm_path.read_bytes() != xml:
        raise InputsError("inputs/clean/odm/snapshot.xml is missing or stale (run datagen.build_odm)")

    union = {ds: pl.concat([raw[p][ds] for p in raw if ds in raw[p]], how="diagonal_relaxed")
             for ds in sorted({d for frames in raw.values() for d in frames})}
    tables = design_tables(union, plan, design.get("supp_extra"))   # protocol-level: one study build for every pool
    manifest, mbytes = write_bundle(inputs, xml, design, tables, design_path, pool_manifest)
    ann = render_crf.annotations(design)[0]
    prefix = design["events"]["unscheduled"]["visit_prefix"]
    return {
        "manifest_sha256": sha256(mbytes),
        "files": {f["path"]: {"sha256": f["sha256"][:16], "bytes": f["bytes"], "arms": f["arms"]}
                  for f in manifest["files"]},
        "tables": {n: {"rows": df.height, "columns": df.columns} for n, df in tables.items()},
        "annotated_items": len(ann),
        "reproduction": reproduction(sdtm, tables, prefix),
        "coverage": cov["columns_by_basis"],
        "other_pools": {p: {"coverage": covs[p]["columns_by_basis"],
                            "reproduction_differ": sum(v["differ"] for v in reproduction(raw[p], tables, prefix).values())}
                        for p in raw if p != "pool80"},
    }


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s", stream=sys.stderr)
    argparse.ArgumentParser(prog="datagen.build_inputs", description=__doc__.splitlines()[0]).parse_args(argv)
    try:
        summary = build(reference_dir())
    except (FetchError, bo.BuildError, InputsError, render_crf.RenderError) as e:
        log.error("%s", e)
        return 1
    print(json.dumps(summary, indent=1))
    differ = [k for k, v in summary["reproduction"].items() if v["differ"]] + \
        [p for p, o in summary["other_pools"].items() if o["reproduction_differ"]]
    if differ:
        log.error("design tables do not reproduce: %s", ", ".join(differ))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
