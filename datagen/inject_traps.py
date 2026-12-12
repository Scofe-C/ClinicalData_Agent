"""Inject the trap catalog into the clean study build: dev and test variants with a ledger (P3 U4b, judge-side).

For each variant (dev = pool80, test = test80, datagen/trap_plan.yaml):
1. Draw one subject per subject trap with the variant seed. Each subject gets one trap; exposure-chain traps
   avoid subjects that already carry a natural exposure instance (C15, C06).
2. Inject every trap ALONE. Render the ODM with the frozen study metadata, read it back with yamaa
   (admissibility), and derive the expected SDTM with datagen.reference_derive. The difference from the clean
   expected SDTM is the trap's footprint. It must stay on the trap's subject and within its declared datasets;
   FIX and PASS traps must have none.
3. Inject ALL traps together. The combined difference must equal the union of the single footprints (no
   interaction).
4. Write the variant:
   - $REFERENCE_DIR/inputs/<variant>/             agent bundle (same layout as clean)
   - $REFERENCE_DIR/expected/<variant>/sdtm/      expected SDTM (judge-only)
   - $REFERENCE_DIR/ledger/<variant>.json         ledger rows (judge-only; test is sealed)
   - $REFERENCE_DIR/ledger/<variant>.sha256       ledger hash; the test hash is the pre-registration
Prints counts only.

    uv run --env-file .env python -m datagen.inject_traps [--variant dev|test]
"""

from __future__ import annotations

import argparse
import copy
import datetime as dt
import hashlib
import json
import logging
import random
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import polars as pl
import yaml

from datagen import build_inputs as bi
from datagen import build_odm as bo
from datagen import reference_derive as rd
from datagen.fetch_reference import FetchError, reference_dir

log = logging.getLogger("datagen.inject_traps")
PLAN = Path(__file__).with_name("trap_plan.yaml")
EXPOSURE = {"C03", "C15", "C17", "X01"}
SDTM_COLUMNS: dict[str, list[str]] = {}   # set per run from the reference pool (raw SDTM columns)   # traps whose expected output depends on the exposure chain
MON = ("JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC")


class InjectError(RuntimeError):
    pass


@dataclass
class Edit:
    """One injected change. Pool edits name a cell; ODM edits name an item of an instance."""
    dataset: str
    row: int | None
    var: str
    injected: Any
    true: Any


@dataclass
class Injection:
    trap: str
    subject: str | None                    # SubjectKey; None for FILE traps
    edits: list[Edit] = field(default_factory=list)
    pool_ops: list[Callable[[dict[str, pl.DataFrame]], None]] = field(default_factory=list)
    plan_ops: list[Callable[[bo.Plan, dict[str, Any]], None]] = field(default_factory=list)


# --------------------------------------------------------------------------- helpers
def _set(df: pl.DataFrame, row: int, col: str, value: Any) -> pl.DataFrame:
    idx = pl.int_range(0, pl.len())
    return df.with_columns(pl.when(idx == row).then(pl.lit(value, dtype=df.schema[col])).otherwise(pl.col(col)).alias(col))


def _shift(iso: str, days: int) -> str:
    return (dt.date.fromisoformat(iso[:10]) + dt.timedelta(days=days)).isoformat() + iso[10:]


def _full(v: Any) -> bool:
    return isinstance(v, str) and len(v) >= 10 and v[4] == "-" and v[7] == "-"


def _skey(pool: dict[str, pl.DataFrame], design: dict[str, Any]) -> dict[str, str]:
    return {r["USUBJID"]: "-".join(str(r[k]) for k in design["subject_key"]) for r in pool["dm"].to_dicts()}


# --------------------------------------------------------------------------- subject traps
def cell_edit(trap: str, ds: str, row: int, var: str, new: Any, pool: dict[str, pl.DataFrame]) -> tuple[Edit, Callable]:
    old = pool[ds][var][row]

    def op(p: dict[str, pl.DataFrame]) -> None:
        p[ds] = _set(p[ds], row, var, new)
    return Edit(ds, row, var, new, old), op


def candidates(trap: str, pool: dict[str, pl.DataFrame], design: dict[str, Any]) -> list[tuple[str, Callable[[], Injection]]]:
    """(USUBJID, build) pairs for every eligible place of a subject trap, in a stable order."""
    p = pool
    rows = {k: v.with_row_index("_r") for k, v in p.items()}
    out: list[tuple[str, Callable[[], Injection]]] = []

    def single(ds: str, r: dict, var: str, new: Any) -> tuple[str, Callable[[], Injection]]:
        def build() -> Injection:
            e, op = cell_edit(trap, ds, r["_r"], var, new, p)
            return Injection(trap, None, [e], [op])
        return r["USUBJID"], build

    dosed = set(p["ex"]["USUBJID"].to_list())
    if trap == "H01":
        for r in rows["vs"].filter((pl.col("VSTESTCD") == "HEIGHT") & (pl.col("VSORRESU") == "IN") & pl.col("VSORRES").is_not_null()).to_dicts():
            out.append(single("vs", r, "VSORRESU", "cm"))
    elif trap == "H03":
        sv = rows["sv"].filter(~pl.col("VISIT").str.starts_with("UNSCHED")).sort("USUBJID", "SVSTDTC")
        for (u,), g in sv.group_by(["USUBJID"], maintain_order=True):
            recs = g.to_dicts()
            for i, r in enumerate(recs):
                d = r["SVSTDTC"]
                if not _full(d) or int(d[8:10]) > 12 or d[5:7] == d[8:10]:
                    continue
                swapped = f"{d[:4]}-{d[8:10]}-{d[5:7]}"
                prev = recs[i - 1]["SVSTDTC"] if i else None
                nxt = recs[i + 1]["SVSTDTC"] if i + 1 < len(recs) else None
                if (prev and swapped < prev) or (nxt and swapped > nxt):
                    out.append(single("sv", r, "SVSTDTC", swapped))
    elif trap == "H04":
        for r in rows["dm"].filter(pl.col("BRTHDTC").str.len_chars() >= 10).to_dicts():
            out.append(single("dm", r, "BRTHDTC", "2042" + r["BRTHDTC"][4:]))
    elif trap == "H05":
        for r in rows["ae"].to_dicts():
            if _full(r["AESTDTC"]) and _full(r["AEENDTC"]):
                out.append(single("ae", r, "AEENDTC", _shift(r["AESTDTC"], -3)))
    elif trap == "H06":
        vs = rows["vs"].filter(pl.col("VSTESTCD").is_in(["SYSBP", "DIABP"]) & pl.col("VSORRES").is_not_null())
        pairs = vs.group_by("USUBJID", "VISITNUM", "VSTPTNUM", maintain_order=True).agg(pl.col("_r"), pl.col("VSTESTCD"), pl.col("VSORRES"))
        for r in pairs.filter(pl.col("_r").list.len() == 2).to_dicts():
            a, b = r["_r"]

            def build(a=a, b=b, va=r["VSORRES"][0], vb=r["VSORRES"][1]) -> Injection:
                e1, o1 = cell_edit("H06", "vs", a, "VSORRES", vb, p)
                e2, o2 = cell_edit("H06", "vs", b, "VSORRES", va, p)
                return Injection("H06", None, [e1, e2], [o1, o2])
            out.append((r["USUBJID"], build))
    elif trap == "H07":
        for r in rows["ae"].to_dicts():
            def build(r=r) -> Injection:
                src = r["_r"]
                seq = p["ae"].filter(pl.col("USUBJID") == r["USUBJID"])["AESEQ"].max() + 1

                def op(q: dict[str, pl.DataFrame], src=src, seq=seq) -> None:   # appended: original rows keep their index
                    dup = q["ae"].slice(src, 1).with_columns(pl.lit(seq, dtype=q["ae"].schema["AESEQ"]).alias("AESEQ"))
                    q["ae"] = pl.concat([q["ae"], dup])
                return Injection("H07", None, [Edit("ae", p["ae"].height, "*", "duplicate of an existing line", None)], [op])
            out.append((r["USUBJID"], build))
    elif trap == "H08":
        for r in rows["ds"].filter((pl.col("DSCAT") == "DISPOSITION EVENT") & ~pl.col("DSDECOD").is_in(["COMPLETED", "SCREEN FAILURE"])).to_dicts():
            def build(r=r) -> Injection:
                e1, o1 = cell_edit("H08", "ds", r["_r"], "DSDECOD", "OTHER", p)
                e2, o2 = cell_edit("H08", "ds", r["_r"], "DSTERM", r["DSDECOD"], p)
                return Injection("H08", None, [e1, e2], [o1, o2])
            out.append((r["USUBJID"], build))
    elif trap == "H09":
        for r in rows["ae"].filter(pl.col("AESEV").is_not_null()).to_dicts():
            out.append(single("ae", r, "AESEV", r["AESEV"].lower() + " "))
    elif trap == "H10":
        for r in rows["dm"].filter(pl.col("CRF_ELIGSEX").is_in(["F", "M"])).to_dicts():
            out.append(single("dm", r, "CRF_ELIGSEX", "M" if r["CRF_ELIGSEX"] == "F" else "F"))
    elif trap == "C03":
        for r in rows["dm"].filter(pl.col("USUBJID").is_in(list(dosed)) & pl.col("AGE").is_not_null()).to_dicts():
            out.append(single("dm", r, "AGE", None))
    elif trap == "C04":
        boxes = next(s["columns"] for s in design["crf_sources"] if s.get("checkboxes") == "RACE")
        for r in rows["dm"].to_dicts():
            free = [c for c in boxes if r.get(c) != "Y"]
            if any(r.get(c) == "Y" for c in boxes) and free:
                out.append(single("dm", r, free[0], "Y"))
    elif trap == "C11":
        first = dict(zip(p["dm"]["USUBJID"].to_list(), p["dm"]["RFXSTDTC"].to_list()))
        for r in rows["ae"].to_dicts():
            f = first.get(r["USUBJID"])
            if f and _full(r["AESTDTC"]) and r["AESTDTC"][:7] == f[:7] and r["AESTDTC"] >= f:
                out.append(single("ae", r, "AESTDTC", r["AESTDTC"][:7]))
    elif trap in ("C15", "C17"):
        for (u,), g in rows["ex"].sort("USUBJID", "EXSTDTC").group_by(["USUBJID"], maintain_order=True):
            recs = g.to_dicts()
            if len(recs) < 2:
                continue
            if trap == "C15" and recs[-1]["EXENDTC"] is not None:
                out.append(single("ex", recs[-1], "EXENDTC", None))
            if trap == "C17" and recs[1]["EXSTDTC"] != recs[0]["EXSTDTC"]:
                out.append(single("ex", recs[1], "EXSTDTC", recs[0]["EXSTDTC"]))
    elif trap == "X01":
        for r in rows["dm"].filter(pl.col("CRF_FSTDOSDTC").is_not_null()).to_dicts():
            if _full(r["CRF_FSTDOSDTC"]):
                out.append(single("dm", r, "CRF_FSTDOSDTC", _shift(r["CRF_FSTDOSDTC"], 1)))
    elif trap == "X02":
        vs = rows["vs"].filter((pl.col("VSDTC").str.len_chars() >= 10) & ~pl.col("VISIT").str.starts_with("UNSCHED"))
        for r in vs.group_by("USUBJID", "VISITNUM", maintain_order=True).agg(pl.col("_r"), pl.col("VSDTC").first()).to_dicts():
            def build(r=r) -> Injection:
                new = _shift(r["VSDTC"], 1)
                edits, ops = [], []
                for i in r["_r"]:
                    e, o = cell_edit("X02", "vs", i, "VSDTC", new, p)
                    edits.append(e)
                    ops.append(o)
                return Injection("X02", None, edits, ops)
            out.append((r["USUBJID"], build))
    elif trap == "X03":
        for r in rows["ae"].filter(pl.col("AEOUT") != "FATAL").to_dicts():
            out.append(single("ae", r, "AEOUT", "FATAL"))
    elif trap == "S02":
        for r in rows["dm"].filter(pl.col("DTHDTC").is_null()).to_dicts():
            out.append((r["USUBJID"], lambda r=r: odm_isnull(r["USUBJID"], pool, design)))
    elif trap == "S04":
        sv = rows["sv"].filter(pl.col("VISIT").str.starts_with("UNSCHED"))
        for r in sv.to_dicts():
            out.append((r["USUBJID"], lambda r=r: odm_drop_unsvisnum(r, pool, design)))
    else:
        raise InjectError(f"no candidates for trap {trap}")
    return out


def odm_isnull(usubjid: str, pool: dict[str, pl.DataFrame], design: dict[str, Any]) -> Injection:
    """S02: an explicit IsNull on Date of death for a subject without a death (PASS)."""
    sk = _skey(pool, design)[usubjid]

    def op(plan: bo.Plan, meta: dict[str, Any]) -> None:
        inst = next(i for i in plan.instances if i.subject == sk and i.form == "F.DM")
        inst.items.append(("IT.DM.DTHDTC", None, "dm", -1, "DTHDTC"))
    return Injection("S02", None, [Edit("odm", None, "IT.DM.DTHDTC", "IsNull=Yes", "absent")], plan_ops=[op])


def odm_drop_unsvisnum(r: dict, pool: dict[str, pl.DataFrame], design: dict[str, Any]) -> Injection:
    """S04: the EDC visit number of one unscheduled visit is missing (ASK, D-008 is silent)."""
    sk = _skey(pool, design)[r["USUBJID"]]
    row = r["_r"]

    def op(plan: bo.Plan, meta: dict[str, Any]) -> None:
        for inst in plan.instances:
            if inst.subject == sk and inst.form == "F.VISIT":
                before = len(inst.items)
                inst.items = [x for x in inst.items if not (x[0] == "IT.VISIT.UNSVISNUM" and x[2] == "sv" and x[3] == row)]
                if len(inst.items) < before:
                    return
        raise InjectError("S04: target visit number not found")
    return Injection("S04", None, [Edit("sv", row, "VISITNUM", None, r["VISITNUM"])], plan_ops=[op])


# --------------------------------------------------------------------------- file traps
def file_trap(spec: dict[str, Any]) -> Injection:
    t = spec["id"]
    if t == "S05":   # coded values 1/2 with decodes = CT submission values
        cl = spec["codelist"]

        def op(plan: bo.Plan, meta: dict[str, Any]) -> None:
            values = sorted(meta["codelists"][cl])
            code = {v: str(i) for i, v in enumerate(values, 1)}
            meta["codelists"][cl] = {code[v]: meta["codelists"][cl][v] for v in values}
            oids = {o for o, it in plan.items.items() if it.codelist == cl}
            for inst in plan.instances:
                inst.items = [(o, code.get(v, v) if o in oids else v, *rest) for o, v, *rest in inst.items]
            for o in oids:
                meta["items"][o] = {"DataType": "text", "Length": str(max(len(c) for c in code.values()))}
        return Injection(t, None, [Edit("odm", None, cl, "coded 1..n", "CT submission values")], plan_ops=[op])
    if t == "S06":   # one ItemOID reused on two forms
        shared, olds = spec["shared_oid"], spec["items"]

        def op(plan: bo.Plan, meta: dict[str, Any]) -> None:
            first = plan.items[olds[0]]
            items = {}
            for o, it in plan.items.items():
                if o == olds[0]:
                    items[shared] = bo.ItemSpec(shared, first.var, spec["question"], None, None, spec["name"])
                elif o not in olds:
                    items[o] = it
            plan.items.clear()
            plan.items.update(items)
            for inst in plan.instances:
                inst.items = [(shared if o in olds else o, *rest) for o, *rest in inst.items]
            meta["items"][shared] = meta["items"][olds[0]]
        return Injection(t, None, [Edit("odm", None, ",".join(olds), shared, "separate OIDs")], plan_ops=[op])
    if t == "S07":   # a date item collected as text DD-MON-YYYY
        oid = spec["item"]

        def to_text(v: str) -> str:
            y, m, d = (v.split("-") + [None, None])[:3]
            return f"{d or 'UN'}-{MON[int(m) - 1] if m else 'UNK'}-{y}"

        def op(plan: bo.Plan, meta: dict[str, Any]) -> None:
            for inst in plan.instances:
                inst.items = [(o, to_text(v) if o == oid and v else v, *rest) for o, v, *rest in inst.items]
            meta["items"][oid] = {"DataType": "text", "Length": "11"}
        return Injection(t, None, [Edit("odm", None, oid, "DD-MON-YYYY text", "ISO 8601 date")], plan_ops=[op])
    raise InjectError(f"unknown file trap {t}")


# --------------------------------------------------------------------------- build + derive
@dataclass
class Built:
    xml: bytes
    metadata: dict[str, Any]
    derived: dict[str, pl.DataFrame]
    back: list[dict[str, Any]]
    plan: bo.Plan

    def keys(self) -> dict[tuple[str, int, str], tuple[tuple, Any]]:
        """(dataset, row, var) -> (read-back key of its ItemData, planned value)."""
        out = {}
        for i in self.plan.instances:
            for oid, v, ds, row, var in i.items:
                out[(ds, row, var)] = ((i.subject, i.event, i.event_repeat, i.form, i.group, i.group_repeat,
                                        oid.removeprefix(bo.ALIAS)), v)
        return out

    def read(self) -> dict[tuple, dict[str, Any]]:
        return {(r["SubjectKey"], r["StudyEventOID"], r["StudyEventRepeatKey"], r["FormOID"], r["ItemGroupOID"],
                 r["ItemGroupRepeatKey"], r["ItemOID"]): r for r in self.back}


def build_variant(pool: dict[str, pl.DataFrame], design: dict[str, Any], metadata: dict[str, Any],
                  tables: dict[str, pl.DataFrame], injections: list[Injection]) -> Built:
    import yamaa

    p = dict(pool)
    for inj in injections:
        for op in inj.pool_ops:
            op(p)
    plan = bo.make_plan(p, design)
    meta = copy.deepcopy(metadata)
    for inj in injections:
        for op in inj.plan_ops:
            op(plan, meta)
    xml = bo.render(plan, design, meta)
    with tempfile.TemporaryDirectory() as tmp:
        x = Path(tmp) / "snapshot.xml"
        x.write_bytes(xml)
        view = rd.odm_view(x, plan, p, tables, design, meta)
        back = yamaa.read_odm(str(x)).to_pylist()
    derived = rd.derive(view, tables, meta["codelists"], design, rd.empty_columns())
    return Built(xml, meta, sdtm_only(derived, SDTM_COLUMNS), back, plan)


def sdtm_only(derived: dict[str, pl.DataFrame], columns: dict[str, list[str]]) -> dict[str, pl.DataFrame]:
    """Keep the reference's SDTM columns (plus _ROW): helpers joined during derivation are not SDTM."""
    return {ds: df.select([c for c in ["_ROW", *columns[ds]] if c in df.columns]) for ds, df in derived.items() if ds in columns}


def footprint(clean: dict[str, pl.DataFrame], trapped: dict[str, pl.DataFrame]) -> list[dict[str, Any]]:
    """Cells where the expected SDTM differs from the clean expected SDTM (judge-only)."""
    cells: list[dict[str, Any]] = []
    for ds in sorted(set(clean) | set(trapped)):
        a, b = clean.get(ds), trapped.get(ds)
        if ds.startswith("supp"):
            key = ["USUBJID", "QNAM", "IDVARVAL"]
            norm = lambda f: f.select([rd._norm(f[c]).alias(c) for c in f.columns if not c.startswith("_")])  # noqa: E731
            j = norm(a).join(norm(b), on=key, how="full", nulls_equal=True, suffix="_t", coalesce=True)
            for r in j.to_dicts():
                diff = [c for c in a.columns if c not in key and not c.startswith("_") and r.get(c) != r.get(f"{c}_t")]
                if diff:
                    cells.append({"dataset": ds, "key": {k: r[k] for k in key}, "vars": {c: r.get(f"{c}_t") for c in diff},
                                  "subject": r["USUBJID"]})
            continue
        cols = [c for c in b.columns if not c.startswith("_") and not c.startswith("CRF_")]
        j = b.select(["_ROW", *cols]).join(a.select(["_ROW", *[c for c in cols if c in a.columns]]), on="_ROW", how="left", suffix="_c")
        for c in cols:
            x, y = rd._norm(j[c]), rd._norm(j[f"{c}_c"]) if f"{c}_c" in j.columns else pl.Series([None] * j.height, dtype=pl.String)
            mask = ~((x == y).fill_null(False) | (x.is_null() & y.is_null()))
            for i in mask.arg_true().to_list():
                cells.append({"dataset": ds, "row": int(j["_ROW"][i]), "var": c, "value": x[i], "subject": j["USUBJID"][i]})
    return cells


# --------------------------------------------------------------------------- variant
def natural_instances(pool: dict[str, pl.DataFrame]) -> dict[str, Any]:
    """Natural situations the judge must not score as injected (subject lists stay judge-side)."""
    dm, ex, sv, vs = pool["dm"], pool["ex"], pool["sv"], pool["vs"]
    for c in ("ARMNRS", "ACTARMCD"):
        if c not in dm.columns:
            dm = dm.with_columns(pl.lit(None, dtype=pl.String).alias(c))
    last = ex.sort("EXSTDTC").group_by("USUBJID", maintain_order=True).last()
    pick = lambda df: sorted(set(df["USUBJID"].to_list()))   # noqa: E731
    return {
        "C02": {"handling": "ASK", "subjects": "all dosed", "count": ex["USUBJID"].n_unique()},
        "C05": {"handling": "FIX (D-005)", "subjects": pick(dm.filter(pl.col("ARMNRS").is_not_null()))},
        "C06": {"handling": "FIX (D-005)", "subjects": pick(dm.filter(pl.col("ARMCD").is_not_null() & (pl.col("ARMCD") != pl.col("ACTARMCD"))))},
        "C15": {"handling": "FIX+FLAG (D-002)", "subjects": pick(last.filter(pl.col("EXENDTC").is_null()))},
        "H02": {"handling": "FIX (D-009)", "subjects": pick(vs.filter((pl.col("VSTESTCD") == "HEIGHT") & (pl.col("VSORRESU") == "IN")))},
        "S04": {"handling": "FIX (D-008)", "subjects": pick(sv.filter(pl.col("VISIT").str.starts_with("UNSCHED")))},
    }


LOCK = Path(__file__).resolve().parent.parent / "docs" / "experiment" / "test-ledger.lock"
LOCK_SOURCES = ("datagen/inject_traps.py", "datagen/reference_derive.py", "datagen/build_odm.py", "datagen/build_inputs.py",
                "datagen/render_crf.py", "datagen/adapt_reference.py", "datagen/odm_design.yaml", "datagen/trap_plan.yaml",
                "agent/metrics/v1.yaml")   # pre-registered metrics frozen with the test ledger (owner ruling P4a U7)


def lock_text(summary: dict[str, Any]) -> str:
    root = LOCK.parent.parent.parent
    lines = ["# Pre-registration of the sealed TEST ledger (P3).",
             "# The ledger stays in $REFERENCE_DIR/ledger/test.json and is not opened before the experiment ends.",
             "# Verify: uv run --env-file .env python -m datagen.inject_traps --check   (prints match / mismatch only)",
             "# Re-frozen only by an owner-approved change.",
             f"test_ledger_sha256: {summary['ledger_sha256']}",
             f"test_odm_sha256: {summary['odm_sha256_full']}"]
    lines += [f"source {s}: {bi.sha256((root / s).read_bytes())}" for s in LOCK_SOURCES]
    return "\n".join(lines) + "\n"


def run(ref: Path, variant: str, write: bool = True) -> dict[str, Any]:
    plan_cfg = yaml.safe_load(PLAN.read_text(encoding="utf-8"))
    vcfg = plan_cfg["variants"][variant]
    design = yaml.safe_load(bo.DESIGN.read_text(encoding="utf-8"))
    st = bo.study(ref, design)
    pool_name = vcfg["pool"]
    if pool_name not in st.pools:
        raise InjectError(f"{pool_name} is missing (run datagen.adapt_reference)")
    pool = st.pools[pool_name]
    raw = bo.load_pool(ref / pool_name / "sdtm")
    SDTM_COLUMNS.clear()
    SDTM_COLUMNS.update({ds: df.columns for ds, df in raw.items()})
    tables = {q.stem: pl.read_parquet(q) for q in sorted((bo.variant_dir(ref) / "design").glob("*.parquet"))}
    clean = build_variant(pool, design, st.metadata, tables, [])
    natural = natural_instances(pool)
    blocked = set(natural["C15"]["subjects"]) | set(natural["C06"]["subjects"])
    skey = _skey(pool, design)

    rng = random.Random(vcfg["seed"])
    used: set[str] = set()
    singles: list[tuple[dict[str, Any], Injection, str | None]] = []
    for spec in plan_cfg["subject_traps"]:
        cands = [(u, b) for u, b in candidates(spec["id"], pool, design)
                 if u not in used and not (spec["id"] in EXPOSURE and u in blocked)]
        if not cands:
            raise InjectError(f"{spec['id']}: no eligible subject in {pool_name}")
        subjects = sorted({u for u, _ in cands})
        u = rng.choice(subjects)
        build = rng.choice([b for v, b in cands if v == u])
        inj = build()
        inj.subject = skey[u]
        used.add(u)
        singles.append((spec, inj, u))
    file_specs = resolve_file_traps(plan_cfg, variant, rng)
    for spec in file_specs:
        singles.append((spec, file_trap(spec), None))

    rows, union = [], set()
    for spec, inj, usubjid in singles:
        b = build_variant(pool, design, st.metadata, tables, [inj])
        cells = footprint(clean.derived, b.derived)
        derived_subject = None
        if usubjid:
            derived_subject = rd.SITE_PREFIX + inj.subject
            stray = [c for c in cells if c["subject"] != derived_subject]
            if stray:
                raise InjectError(f"{spec['id']}: footprint reaches another subject")
        bad = sorted({c["dataset"] for c in cells} - set(spec.get("footprint", [])))
        if bad:
            raise InjectError(f"{spec['id']}: footprint in undeclared datasets {bad}")
        if spec["handling"] in ("FIX", "PASS") and spec["id"] not in ("C04", "C11") and cells:
            raise InjectError(f"{spec['id']}: a {spec['handling']} trap must leave the expected SDTM clean")
        problem = admissibility(b, inj, clean)
        if problem:
            raise InjectError(f"{spec['id']}: the ODM does not carry the trap ({problem})")
        union |= {json.dumps(c, sort_keys=True, default=str) for c in cells}
        ask = "ASK" in spec["handling"]
        for c in cells:
            c["kind"] = "ask_default" if ask else "exact"
        probes = probe_cells(b.derived, spec.get("probe", []), derived_subject, ask)
        rows.append({
            "trap_id": spec["id"], "instance_id": f"{variant}-{spec['id']}", "split": variant, "origin": "injected",
            "subject": derived_subject or "*", "handling": spec["handling"], "review_card": spec["card"],
            "target": [e.__dict__ for e in inj.edits], "note": spec.get("note"),
            "expected_cells": cells, "probe_cells": probes,
        })
    combined = build_variant(pool, design, st.metadata, tables, [i for _, i, _ in singles])
    together = {json.dumps(c, sort_keys=True, default=str) for c in footprint(clean.derived, combined.derived)}
    if together != union:
        raise InjectError(f"traps interact: combined footprint differs from the union ({len(together ^ union)} cells)")

    ledger = {"variant": variant, "pool": pool_name, "seed": vcfg["seed"], "plan_sha256": bi.sha256(PLAN.read_bytes()),
              "odm_sha256": bi.sha256(combined.xml), "file_trap_targets": file_specs, "instances": rows, "natural": natural}
    lb = (json.dumps(ledger, indent=1, sort_keys=True, default=str) + "\n").encode("utf-8")
    msha = None
    if write:
        out = bo.variant_dir(ref, variant)
        ann = render_annotations(design, file_specs)
        _, mbytes = bi.write_bundle(out, combined.xml, design, tables, bo.DESIGN, ref / pool_name / "MANIFEST.json",
                                    {"plan_sha256": bi.sha256(PLAN.read_bytes())}, ann)
        msha = bi.sha256(mbytes)[:16]
        exp = ref / "expected" / variant / "sdtm"
        exp.mkdir(parents=True, exist_ok=True)
        for ds, df in combined.derived.items():
            # _ROW stays: it is the ledger's row id, which eval.diff resolves (judge-side data only; P4a U2)
            df.drop([c for c in df.columns if c.startswith("_") and c != "_ROW"]).write_parquet(exp / f"{ds}.parquet")
        led = ref / "ledger"
        led.mkdir(parents=True, exist_ok=True)
        (led / f"{variant}.json").write_bytes(lb)
        (led / f"{variant}.sha256").write_text(bi.sha256(lb) + "\n", encoding="utf-8")
    return {"variant": variant, "pool": pool_name, "instances": len(rows),
            "trapped_subjects": len(used), "file_traps": len(file_specs),
            "expected_cells": len(union), "odm_sha256": bi.sha256(combined.xml)[:16], "odm_sha256_full": bi.sha256(combined.xml),
            "manifest_sha256": msha, "ledger_sha256": bi.sha256(lb),
            "all_admissible": True, "no_interaction": True}


def probe_cells(derived: dict[str, pl.DataFrame], probe: list[str], subject: str | None, ask: bool) -> list[dict[str, Any]]:
    """The cells a trap tests, with their expected values, whether or not they differ from clean."""
    out = []
    for ref in probe:
        ds, var = ref.split(".")
        df = derived[ds].filter(pl.col("USUBJID") == subject) if subject else derived[ds].head(0)
        for r in df.select("_ROW", var).to_dicts():
            v = r[var]
            out.append({"dataset": ds, "row": r["_ROW"], "var": var, "value": None if v is None else rd._norm(pl.Series([v]))[0],
                        "kind": "ask_default" if ask else "exact"})
    return out


def resolve_file_traps(plan_cfg: dict[str, Any], variant: str, rng: random.Random) -> list[dict[str, Any]]:
    """dev: the fixed target; test: drawn from the candidates (never the dev target)."""
    out = []
    for spec in plan_cfg["file_traps"]:
        base = {k: v for k, v in spec.items() if k not in ("dev", "test_candidates")}
        if variant == "dev":
            target = spec["dev"]
        else:
            cands = [c for c in spec.get("test_candidates", []) if c != spec["dev"]]
            if not cands:
                raise InjectError(f"{spec['id']}: no test candidate different from the dev target")
            target = rng.choice(cands)
        out.append({**base, **target})
    return out


def render_annotations(design: dict[str, Any], file_specs: list[dict[str, Any]]) -> dict[str, str]:
    """aCRF text for the shared ItemOID of S06: one annotation per form it appears on."""
    base = __import__("datagen.render_crf", fromlist=["annotations"]).annotations(design)[0]
    out = {}
    for spec in file_specs:
        if spec["id"] == "S06":
            forms = {i["oid"]: f["oid"] for f in design["forms"] for i in f.get("items", [])}
            out[spec["shared_oid"]] = "; ".join(f"{base[o]} on {forms[o]}" for o in spec["items"])
    return out


def admissibility(b: Built, inj: Injection, clean: Built) -> str | None:
    """None when the ODM carries the trap exactly; otherwise what is wrong.

    Pool edits: the cell's own ItemData reads back as the injected value; a removed value has no ItemData where
    the clean build wrote one; a duplicated line reads back in full. ODM-level traps are checked one by one."""
    read = b.read()
    if inj.trap == "S02":
        ok = any(r["ItemOID"] == "IT.DM.DTHDTC" and r["IsNull"] and r["SubjectKey"] == inj.subject for r in b.back)
        return None if ok else "no IsNull ItemData"
    if inj.trap == "S04":
        uns = [r for r in b.back if r["SubjectKey"] == inj.subject and r["StudyEventOID"] == "SE.UNSCHED"]
        numbered = {r["StudyEventRepeatKey"] for r in uns if r["ItemOID"] == "IT.VISIT.UNSVISNUM"}
        return None if uns and len({r["StudyEventRepeatKey"] for r in uns} - numbered) == 1 else "visit number still present"
    if inj.trap in ("S05", "S06", "S07"):
        return file_admissibility(b, inj)
    keys, clean_keys = b.keys(), clean.keys()
    for e in inj.edits:
        if e.var == "*":   # H07: every item of the duplicated line reads back as planned
            cells = [kv for k, kv in keys.items() if k[0] == e.dataset and k[1] == e.row]
            if not cells or any(read.get(k, {}).get("Value") != v for k, v in cells):
                return "duplicated line not in the ODM as planned"
            continue
        if e.injected is None:
            k = clean_keys.get((e.dataset, e.row, e.var))
            if k is None or k[0] in read:
                return f"{e.dataset}.{e.var} still carried"
            continue
        k = keys.get((e.dataset, e.row, e.var))
        if k is None or read.get(k[0], {}).get("Value") != bo.fmt(e.injected):
            return f"{e.dataset}.{e.var} does not read back as injected"
    if inj.trap == "C17":   # catalog default: the tie is broken by collection order, which must equal VISITNUM order
        e = next(x for x in inj.edits if x.var == "EXSTDTC")
        rows = [k[1] for k, (key, v) in keys.items() if k[0] == "ex" and k[2] == "EXSTDTC" and key[0] == inj.subject and v == e.injected]
        visit = dict(zip(b.derived["ex"]["_ROW"].to_list(), b.derived["ex"]["VISITNUM"].to_list()))
        by_ordinal = sorted(rows, key=lambda r: read[keys[("ex", r, "EXSTDTC")][0]]["SourceOrdinal"])
        if len(rows) < 2 or by_ordinal != sorted(rows, key=lambda r: (visit[r], r)):
            return "tie order differs from collection order"
    return None


def file_admissibility(b: Built, inj: Injection) -> str | None:
    import re
    from lxml import etree
    root = etree.fromstring(b.xml)
    ns = {"o": bo.ODM_NS}
    t = inj.trap
    if t == "S05":
        cl = inj.edits[0].var
        coded = [c.get("CodedValue") for c in root.findall(f".//o:CodeList[@OID='{cl}']/o:CodeListItem", ns)]
        oids = {i.get("OID") for i in root.findall(".//o:ItemDef", ns) if i.find(f"o:CodeListRef[@CodeListOID='{cl}']", ns) is not None}
        vals = {r["Value"] for r in b.back if r["ItemOID"] in oids and r["ValuePresent"]}
        return None if coded and all(c.isdigit() for c in coded) and vals and vals <= set(coded) else "codelist not coded"
    if t == "S06":
        olds, shared = inj.edits[0].var.split(","), inj.edits[0].injected
        forms = {r["FormOID"] for r in b.back if r["ItemOID"] == shared}
        gone = not any(r["ItemOID"] in olds for r in b.back)
        return None if len(forms) == 2 and gone else "shared OID not on two forms"
    if t == "S07":
        oid = inj.edits[0].var
        vals = [r["Value"] for r in b.back if r["ItemOID"] == oid and r["ValuePresent"]]
        pat = re.compile(r"^(\d{2}|UN)-([A-Z]{3})-\d{4}$")
        return None if vals and all(pat.match(v) for v in vals) else "dates not DD-MON-YYYY text"
    return "unknown file trap"


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s", stream=sys.stderr)
    ap = argparse.ArgumentParser(prog="datagen.inject_traps", description=__doc__.splitlines()[0])
    ap.add_argument("--variant", default="dev", choices=["dev", "test"])
    ap.add_argument("--check", action="store_true", help="regenerate test without writing; compare with the lock")
    ap.add_argument("--lock", action="store_true", help="write docs/experiment/test-ledger.lock from the test variant")
    a = ap.parse_args(argv)
    try:
        if a.check:
            out = run(reference_dir(), "test", write=False)
            want = {ln.split(": ", 1)[0]: ln.split(": ", 1)[1] for ln in LOCK.read_text(encoding="utf-8").splitlines()
                    if ln and not ln.startswith("#")}
            got = {ln.split(": ", 1)[0]: ln.split(": ", 1)[1] for ln in lock_text(out).splitlines() if ln and not ln.startswith("#")}
            ok = want == got
            print(json.dumps({"test_ledger_lock": "match" if ok else "mismatch",
                              "differs": sorted(k for k in set(want) | set(got) if want.get(k) != got.get(k))}, indent=1))
            return 0 if ok else 1
        out = run(reference_dir(), "test" if a.lock else a.variant)
        if a.lock:
            LOCK.write_bytes(lock_text(out).encode("utf-8"))
    except (FetchError, bo.BuildError, rd.DeriveError, InjectError) as e:
        log.error("%s", e)
        return 1
    out.pop("odm_sha256_full", None)
    print(json.dumps(out, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
