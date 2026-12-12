"""Judge-side recall of the pre-check (tools.precheck) against the trap ledger of a variant (dev only; counts only).

A trap instance counts as caught when the listing has a NEW finding (one the clean variant does not have) on the same
subject in a form of one of the instance's datasets (SUPPxx counts as xx). Study-level instances (subject "*") cannot be matched to a finding and are
reported apart. Findings the clean variant also has are natural to the source data; the remaining findings on
subjects or domains without an instance are unexplained (false positives or natural issues the traps did not add).

    uv run --env-file .env python -m eval.precheck_recall --variant dev
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import polars as pl

from tools import precheck

FORMS = {"F.DM": "dm", "F.ELIG": "dm", "F.RAND": "dm", "F.AE": "ae", "F.EX": "ex", "F.DS": "ds", "F.VISIT": "sv", "F.VS": "vs"}
KEY = ["check", "subject", "event", "form", "item", "value"]


def _datasets(inst: dict[str, Any]) -> set[str]:
    cells = inst.get("expected_cells", []) + inst.get("probe_cells", [])
    ds = {c["dataset"] for c in cells} | set(inst.get("footprint", []))
    return {d[4:] if d.startswith("supp") else d for d in ds}


def recall(listing: pl.DataFrame, clean: pl.DataFrame, ledger: dict[str, Any]) -> dict[str, Any]:
    new = listing.join(clean.select(KEY), on=KEY, how="anti", nulls_equal=True)
    f = new.with_columns(domain=pl.col("form").replace_strict(FORMS, default=None))   # natural findings never count
    rows, explained = [], set()
    for inst in ledger["instances"]:
        subj, ds = inst.get("subject"), _datasets(inst)
        if subj in (None, "*"):
            rows.append({"instance": inst["instance_id"], "trap": inst["trap_id"], "handling": inst["handling"],
                         "level": "study", "caught": None, "checks": []})
            continue
        hit = f.filter(pl.lit(subj).str.ends_with(pl.col("subject")) & pl.col("domain").is_in(sorted(ds)))
        explained |= {tuple(r) for r in hit.select(KEY).rows()}
        rows.append({"instance": inst["instance_id"], "trap": inst["trap_id"], "handling": inst["handling"], "level": "subject",
                     "caught": hit.height > 0, "checks": sorted(set(hit["check"].to_list()))})
    subject_level = [r for r in rows if r["level"] == "subject"]
    unexplained_new = new.filter(~pl.struct(KEY).is_in([dict(zip(KEY, k)) for k in explained])) if explained else new
    return {"instances": len(rows), "subject_level": len(subject_level), "caught": sum(bool(r["caught"]) for r in subject_level),
            "study_level": len(rows) - len(subject_level), "findings": listing.height, "natural_findings": listing.height - new.height,
            "new_findings": new.height, "new_findings_not_on_a_trap": unexplained_new.height,
            "by_trap": [{k: r[k] for k in ("trap", "handling", "level", "caught", "checks")} for r in rows]}


def main(argv: list[str] | None = None) -> int:
    import os
    ap = argparse.ArgumentParser(prog="eval.precheck_recall", description=__doc__.splitlines()[0])
    ap.add_argument("--variant", choices=["dev"], default="dev")
    a = ap.parse_args(argv)
    ref = Path(os.environ["REFERENCE_DIR"])
    listing = precheck.run(ref / "inputs" / a.variant / "odm" / "snapshot.xml")
    clean = precheck.run(ref / "inputs" / "clean" / "odm" / "snapshot.xml")
    ledger = json.loads((ref / "ledger" / f"{a.variant}.json").read_text(encoding="utf-8"))
    sys.stdout.write(json.dumps(recall(listing, clean, ledger), indent=1) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
