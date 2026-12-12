"""Stage-2 agent bundles (P4b U6): what the adam-deriver may read, per variant.

    uv run --env-file .env python -m datagen.build_stage2_inputs [--variant clean|dev|test]

Writes $REFERENCE_DIR/inputs-stage2/<variant>/ (runner-only MANIFEST, same format as stage 1):
  sdtm/<dataset>.parquet        the EXPECTED stage-1 SDTM (ADR 0007), restricted to the reference SDTM's own
                                columns (no _ROW, no derivation helpers); clean = the clean derivation
  design/adam_variables.parquet the ADaM variables to produce (dataset, variable, label, type) and its .md
                                preview; columns outside the zero-diff scope are not listed
  sap/extract.md                pipeline/sap/extract.md (owner-approved)
  design/conventions.md         the SETTLED entries of pipeline/conventions/study-conventions.yaml (status ruled): topic,
                                question, value and source only; open entries (traps, pending, ambiguous) are left out
  adam/adsl.parquet             the variant's EXPECTED ADSL (P4b U7d), an input of the ADAE and ADVS tasks as the expected
                                SDTM is of stage 2; `withheld_for: [adsl]`: never copied into a run that derives ADSL
Both arms get the same files: the blank-CRF / aCRF arms are a stage-1 variable.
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

log = logging.getLogger("datagen.build_stage2_inputs")

ROOT = Path(__file__).resolve().parents[1]
SAP = ROOT / "pipeline" / "sap" / "extract.md"
CONVENTIONS = ROOT / "pipeline" / "conventions" / "study-conventions.yaml"
ARMS = {"A": "stage 2 (no CRF arm)", "B": "stage 2 (no CRF arm)"}
BOTH = ["A", "B"]
ADAM = ("adsl", "adae", "advs")
WITHHELD = {"adam/adsl.parquet": ["adsl"]}   # input file -> run datasets it must never reach
TYPES = {pl.String: "str", pl.Float64: "float", pl.Int64: "int", pl.Int32: "int", pl.Date: "date"}
SOURCES = ["datagen/build_stage2_inputs.py", "pipeline/sap/extract.md", "datagen/zero_diff_scope.yaml",
           "pipeline/conventions/study-conventions.yaml"]


class Stage2InputsError(RuntimeError):
    pass


def sha256(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _type(t: pl.DataType) -> str:
    if isinstance(t, pl.Datetime):
        return "datetime"
    for k, v in TYPES.items():
        if t == k:
            return v
    raise Stage2InputsError(f"no ADaM type for {t}")


def sdtm_view(sdtm: dict[str, pl.DataFrame], reference: dict[str, pl.DataFrame]) -> dict[str, pl.DataFrame]:
    """Each dataset with the reference SDTM's columns, in its order; helper columns dropped."""
    out = {}
    for ds, df in sorted(sdtm.items()):
        if ds not in reference:
            raise Stage2InputsError(f"{ds}: not a reference SDTM dataset")
        out[ds] = df.select([c for c in reference[ds].columns if c in df.columns])
    return out


def variables(ref: Path, scope: dict[str, Any], reference_adam: dict[str, pl.DataFrame]) -> pl.DataFrame:
    manifest = json.loads((ref / "MANIFEST.json").read_text(encoding="utf-8"))
    labels = {(d["id"].split("/")[1], c["name"]): c.get("label") for d in manifest["datasets"] if d["id"].startswith("adam/")
              for c in d["columns"]}
    ign = {(e.get("dataset"), e["column"]) for e in scope.get("ignore_columns", [])}
    rows = [{"dataset": ds, "variable": c, "label": labels.get((ds, c)), "type": _type(t)}
            for ds in ADAM if ds in reference_adam for c, t in reference_adam[ds].schema.items() if (ds, c) not in ign and (None, c) not in ign]
    return pl.DataFrame(rows, schema={"dataset": pl.String, "variable": pl.String, "label": pl.String, "type": pl.String})


def markdown(v: pl.DataFrame) -> str:
    lines = ["# ADaM variables to produce", "", "Same rows as `adam_variables.parquet`. Types: str, float, int, date, datetime.", ""]
    for ds in v["dataset"].unique(maintain_order=True):
        lines += [f"## {ds.upper()}", "", "| variable | label | type |", "|---|---|---|"]
        lines += [f"| {r['variable']} | {r['label'] or ''} | {r['type']} |" for r in v.filter(pl.col("dataset") == ds).to_dicts()]
        lines.append("")
    return "\n".join(lines)


def _value(v: Any) -> str:
    if isinstance(v, dict):
        return "; ".join(f"{str(k).replace('_', ' ')}: {_value(x)}" for k, x in v.items())
    if isinstance(v, list):
        return ", ".join(_value(x) for x in v)
    if isinstance(v, bool):
        return "yes" if v else "no"
    return str(v)


def conventions_md(doc: dict[str, Any]) -> str:
    """The settled conventions as one table. Only status `ruled`; only topic, question, value and source, so no trap
    id, run note, engine hint or open question reaches an agent."""
    rows = [e for e in doc["conventions"] if e.get("status") == "ruled"]
    if any(e.get("value") is None for e in rows):
        raise Stage2InputsError("a settled convention has no value")
    lines = ["# Study conventions (settled)", "",
             "Derivation conventions the sponsor has settled for this study. They restate the plan extract and the",
             "rulings in one place; where a ruling (D-nnn) or the plan is cited, it governs. A convention not listed here",
             "is not settled: decide it, apply your choice, and log it in the review card.", "",
             "| id | topic | question | value | source |", "|---|---|---|---|---|"]
    for e in rows:
        cells = [e["id"], e["topic"], e["question"], _value(e["value"]), _value(e.get("source") or [])]
        lines.append("| " + " | ".join(c.replace("|", "\\|") for c in cells) + " |")
    return "\n".join(lines) + "\n"


def write_bundle(out: Path, sdtm: dict[str, pl.DataFrame], v: pl.DataFrame, adsl: pl.DataFrame | None = None) -> dict[str, Any]:
    files: dict[str, bytes] = {}
    if adsl is not None:
        p = out / "adam" / "adsl.parquet"
        p.parent.mkdir(parents=True, exist_ok=True)
        adsl.write_parquet(p)
        files["adam/adsl.parquet"] = p.read_bytes()
    for ds, df in sdtm.items():
        p = out / "sdtm" / f"{ds}.parquet"
        p.parent.mkdir(parents=True, exist_ok=True)
        df.write_parquet(p)
        files[f"sdtm/{ds}.parquet"] = p.read_bytes()
    p = out / "design" / "adam_variables.parquet"
    p.parent.mkdir(parents=True, exist_ok=True)
    v.write_parquet(p)
    files["design/adam_variables.parquet"] = p.read_bytes()
    files["design/adam_variables.md"] = markdown(v).encode("utf-8")
    files["sap/extract.md"] = SAP.read_bytes()
    files["design/conventions.md"] = conventions_md(yaml.safe_load(CONVENTIONS.read_text(encoding="utf-8"))).encode("utf-8")
    for rel, data in files.items():
        q = out / rel
        q.parent.mkdir(parents=True, exist_ok=True)
        if not q.is_file() or q.read_bytes() != data:
            q.write_bytes(data)
    manifest = {"version": 1, "note": "Runner-only: copies each file into a run per its arms. This MANIFEST is never distributed.",
                "arms": ARMS, "generator": {"module": "datagen.build_stage2_inputs",
                                            "sources": {s: sha256((ROOT / s).read_bytes()) for s in SOURCES}},
                "files": [{"path": rel, "sha256": sha256(data), "arms": BOTH} | (
                    {"withheld_for": WITHHELD[rel]} if rel in WITHHELD else {}) for rel, data in sorted(files.items())]}
    (out / "MANIFEST.json").write_text(json.dumps(manifest, indent=1) + "\n", encoding="utf-8", newline="\n")
    return manifest


def run(ref: Path, variant: str) -> dict[str, Any]:
    pool = "test80" if variant == "test" else "pool80"
    if variant == "clean":
        sdtm = ra.derive_pool(ref, pool)
        adsl = ra.derive_adsl(sdtm)
    else:
        sdtm = {p.stem: pl.read_parquet(p) for p in sorted((ref / "expected" / variant / "sdtm").glob("*.parquet"))}
        adsl_path = ref / "expected" / variant / "adam" / "adsl.parquet"
        if not adsl_path.is_file():
            raise Stage2InputsError(f"expected/{variant}/adam/adsl.parquet missing (run datagen.stage2_ledger)")
        adsl = pl.read_parquet(adsl_path)
    reference = {p.stem: pl.read_parquet(p) for p in sorted((ref / pool / "sdtm").glob("*.parquet"))}
    reference_adam = {p.stem: pl.read_parquet(p) for p in sorted((ref / pool / "adam").glob("*.parquet"))}
    if missing := [ds for ds in ADAM if ds not in reference_adam]:
        raise Stage2InputsError(f"reference ADaM lacks {missing}")
    scope = yaml.safe_load(rd.ZERO_DIFF.read_text(encoding="utf-8"))
    m = write_bundle(ref / "inputs-stage2" / variant, sdtm_view(sdtm, reference), variables(ref, scope, reference_adam), adsl)
    return {"variant": variant, "files": len(m["files"]), "manifest_sha256": sha256(
        (ref / "inputs-stage2" / variant / "MANIFEST.json").read_bytes())[:16]}


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s", stream=sys.stderr)
    ap = argparse.ArgumentParser(prog="datagen.build_stage2_inputs", description=__doc__.splitlines()[0])
    ap.add_argument("--variant", choices=["clean", "dev", "test"], action="append")
    a = ap.parse_args(argv)
    try:
        out = [run(reference_dir(), v) for v in (a.variant or ["clean", "dev", "test"])]
    except (FetchError, rd.DeriveError, ra.DeriveError, Stage2InputsError) as e:
        log.error("%s", e)
        return 1
    print(json.dumps(out, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
