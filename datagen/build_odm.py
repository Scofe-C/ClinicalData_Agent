"""Build the clean ODM-XML snapshot from the reference pool (judge-side).

Reads   $REFERENCE_DIR/pool80/sdtm/*.parquet and datagen/odm_design.yaml (the answer key)
Writes  $REFERENCE_DIR/inputs/clean/odm/snapshot.xml       agent-distributable input (variant `clean`)
        $REFERENCE_DIR/odm/provenance-clean.json        judge-only: ItemData <-> source row/variable
Prints  a values-free summary, including the lossless read-back check (via yamaa.read_odm).

The XML is deterministic: same pool + same design -> byte-identical file.

    uv run --env-file .env python -m datagen.build_odm
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import re
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import polars as pl
import yaml
from lxml import etree

from datagen.fetch_reference import FetchError, reference_dir

log = logging.getLogger("datagen.build_odm")

DESIGN = Path(__file__).with_name("odm_design.yaml")
ALIAS = "__alias__:"
ODM_NS = "http://www.cdisc.org/ns/odm/v1.3"
DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
DATETIME = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2})?$")
INTEGER = re.compile(r"^-?\d+$")


class BuildError(RuntimeError):
    pass


# --------------------------------------------------------------------------- values
def fmt(v: Any) -> str | None:
    """Collected value -> ODM Value text. Never alters content: floats use the shortest exact repr."""
    if v is None:
        return None
    if isinstance(v, float):
        if v != v:  # NaN
            return None
        return str(int(v)) if v.is_integer() else repr(v)
    if isinstance(v, int):
        return str(v)
    s = str(v)
    return s if s != "" else None


def odm_datatype(var: str, values: list[str], source_numeric: bool) -> str:
    if source_numeric:
        return "integer" if all(INTEGER.match(x) for x in values) else "float"
    if var.endswith("DTC"):
        if any("T" in x for x in values):
            return "datetime" if all(DATETIME.match(x) for x in values) else "partialDatetime"
        return "date" if all(DAY.match(x) for x in values) else "partialDate"
    return "text"


def visit_oid(visitnum: float, taken: set[str]) -> str:
    base = "SE.V" + fmt(visitnum).replace(".", "_")
    oid, k = base, 1
    while oid in taken:
        k += 1
        oid = f"{base}_N{k}"
    taken.add(oid)
    return oid


# --------------------------------------------------------------------------- plan
@dataclass
class ItemSpec:
    oid: str
    var: str
    question: str
    codelist: str | None = None
    decode_var: str | None = None
    name: str | None = None                        # ItemDef Name (defaults to var)


@dataclass
class Instance:
    """One ItemGroupData occurrence."""
    subject: str
    event: str
    event_repeat: str | None
    form: str
    group: str
    group_repeat: str | None
    items: list[tuple[str, str, str, int, str]] = field(default_factory=list)  # (item_oid, value, dataset, row, var)


@dataclass
class Plan:
    events: list[dict[str, Any]]                      # scheduled event defs, in visit order
    subject_events: dict[str, list[tuple[str, str | None, float]]]  # subject -> [(event, repeat, sort)]
    instances: list[Instance]
    items: dict[str, ItemSpec]
    decodes: dict[str, dict[str, str]]                # codelist -> coded -> decode
    numeric_items: set[str]
    coverage: set[tuple[str, int, str]]               # (dataset, row, var) cells that must reach the ODM


def crf_sources(sdtm: dict[str, pl.DataFrame], design: dict[str, Any]) -> dict[str, pl.DataFrame]:
    """Add CRF fields that SDTM does not carry, with clean values derived from collected data (P3 U1).

    copy:       the field repeats another collected field (e.g. sex recorded again at eligibility)
    min_of:     earliest value of another dataset's column per subject (e.g. first dose date on DM)
    checkboxes: one Y/missing box per value of a collected field (e.g. race check-boxes)
    """
    out = dict(sdtm)
    for src in design.get("crf_sources", []):
        ds = src["dataset"]
        if ds not in out:
            continue
        df = out[ds]
        cols = list(src["columns"]) if "checkboxes" in src else [src["column"]]
        if set(cols) & set(df.columns):
            raise BuildError(f"crf_sources: {ds} already has {sorted(set(cols) & set(df.columns))}")
        if "copy" in src:
            df = df.with_columns(pl.col(src["copy"]).alias(src["column"]))
        elif "min_of" in src:
            m = src["min_of"]
            if m["dataset"] in out:
                agg = out[m["dataset"]].group_by("USUBJID").agg(pl.col(m["column"]).drop_nulls().min().alias(src["column"]))
                df = df.join(agg, on="USUBJID", how="left")
            else:
                df = df.with_columns(pl.lit(None, dtype=pl.String).alias(src["column"]))
        elif "checkboxes" in src:
            field, boxes = src["checkboxes"], src["columns"]
            unknown = set(df[field].drop_nulls().unique().to_list()) - set(boxes.values())
            if unknown:
                raise BuildError(f"crf_sources: {ds}.{field} has values without a check-box")
            df = df.with_columns([pl.when(pl.col(field) == v).then(pl.lit("Y")).otherwise(None).alias(c)
                                  for c, v in boxes.items()])
        else:
            raise BuildError(f"crf_sources: unknown kind in {src}")
        out[ds] = df
    return out


def _rows(df: pl.DataFrame) -> list[dict[str, Any]]:
    return df.to_dicts()


def make_plan(sdtm: dict[str, pl.DataFrame], design: dict[str, Any]) -> Plan:
    for name in ("dm", "sv"):
        if name not in sdtm:
            raise BuildError(f"pool is missing sdtm/{name}")
    data = {n: df.with_row_index("_row") for n, df in sdtm.items()}
    ev = design["events"]
    common, unsched = ev["common"]["oid"], ev["unscheduled"]["oid"]
    prefix = ev["unscheduled"]["visit_prefix"]

    # subjects and their keys
    dm = data["dm"]
    key_vars = design["subject_key"]
    skey = {r["USUBJID"]: "-".join(str(r[k]) for k in key_vars) for r in _rows(dm)}
    if len(set(skey.values())) != len(skey):
        raise BuildError("subject keys are not unique")

    # scheduled events from SV; unscheduled visits become repeats in subject date order
    sv = data["sv"]
    taken: set[str] = {common, unsched}
    sched: dict[tuple[float, str], str] = {}
    for r in _rows(sv.filter(~pl.col("VISIT").str.starts_with(prefix)).select("VISITNUM", "VISIT").unique()
                   .sort("VISITNUM", "VISIT")):
        sched[(r["VISITNUM"], r["VISIT"])] = visit_oid(r["VISITNUM"], taken)
    events = [{"oid": oid, "name": name, "visitnum": num} for (num, name), oid in sched.items()]
    visit_of: dict[tuple[str, float], tuple[str, str | None]] = {}
    subject_events: dict[str, list[tuple[str, str | None, float]]] = defaultdict(list)
    for usubjid, grp in sv.group_by("USUBJID", maintain_order=True):
        rank = 0
        for r in _rows(grp.sort("SVSTDTC", "VISITNUM")):
            if r["VISIT"].startswith(prefix):
                rank += 1
                target = (unsched, str(rank))
            else:
                target = (sched[(r["VISITNUM"], r["VISIT"])], None)
            key = (usubjid[0] if isinstance(usubjid, tuple) else usubjid, r["VISITNUM"])
            if key in visit_of:
                raise BuildError("two SV records share a subject and VISITNUM")
            visit_of[key] = target
            subject_events[key[0]].append((target[0], target[1], r["VISITNUM"]))

    items: dict[str, ItemSpec] = {}
    decodes: dict[str, dict[str, str]] = defaultdict(dict)
    numeric_items: set[str] = set()
    instances: list[Instance] = []
    coverage: set[tuple[str, int, str]] = set()

    def register(spec: dict[str, Any], dataset: str, oid: str | None = None, question: str | None = None) -> ItemSpec:
        it = ItemSpec(oid or spec["oid"], spec["var"], question or spec["question"], spec.get("codelist"),
                      spec.get("decode_var"), spec.get("name"))
        df = sdtm[dataset]
        if it.var not in df.columns or (it.decode_var and it.decode_var not in df.columns):
            raise BuildError(f"design variable {it.var} is not in sdtm/{dataset}")
        items.setdefault(it.oid, it)
        if df.schema.get(it.var, pl.String).is_numeric():
            numeric_items.add(it.oid)
        return it

    def add(inst: Instance, it: ItemSpec, dataset: str, row: dict[str, Any]) -> None:
        coverage.add((dataset, row["_row"], it.var))
        val = fmt(row.get(it.var))
        if val is None:
            return
        inst.items.append((it.oid, val, dataset, row["_row"], it.var))
        if it.codelist:
            dec = fmt(row.get(it.decode_var)) if it.decode_var else val
            prev = decodes[it.codelist].setdefault(val, dec or val)
            if prev != (dec or val):
                raise BuildError(f"codelist {it.codelist}: one coded value has two decodes")

    def alias(inst: Instance, it: ItemSpec, dataset: str, row: dict[str, Any]) -> None:
        """A cell represented by a group item written once for several rows."""
        coverage.add((dataset, row["_row"], it.var))
        val = fmt(row.get(it.var))
        if val is not None:
            inst.items.append((ALIAS + it.oid, val, dataset, row["_row"], it.var))

    def where(dataset: str, usubjid: str, visitnum: float) -> tuple[str, str | None]:
        try:
            return visit_of[(usubjid, visitnum)]
        except KeyError as e:
            raise BuildError(f"{dataset}: a record's visit is not in SV") from e

    for form in design["forms"]:
        ds, layout = form["domain"], form["layout"]
        if ds not in data:
            log.info("form %s skipped: no sdtm/%s in the pool", form["oid"], ds)
            continue
        df = data[ds]
        if layout == "subject":
            specs = [register(i, ds) for i in form["items"]]
            for r in _rows(df):
                inst = Instance(skey[r["USUBJID"]], common, None, form["oid"], form["group"]["oid"], None)
                for it in specs:
                    add(inst, it, ds, r)
                if inst.items:
                    instances.append(inst)
                else:  # nothing collected on this form for this subject (e.g. screen failure: no randomization)
                    coverage.difference_update({(ds, r["_row"], it.var) for it in specs})
        elif layout == "log":
            specs = [register(i, ds) for i in form["items"]]
            for (usubjid,), grp in df.group_by(["USUBJID"], maintain_order=True):
                for n, r in enumerate(_rows(grp.sort(form["order_by"])), start=1):
                    inst = Instance(skey[usubjid], common, None, form["oid"], form["group"]["oid"], str(n))
                    for it in specs:
                        add(inst, it, ds, r)
                    instances.append(inst)
        elif layout in ("visit", "visit_log"):
            specs = [register(i, ds) for i in form["items"]]
            unsched_only = {i["oid"] for i in form["items"] if i.get("only_event") == "unscheduled"}
            for (usubjid, visitnum), grp in df.group_by(["USUBJID", "VISITNUM"], maintain_order=True):
                rows = _rows(grp.sort(form["order_by"]) if layout == "visit_log" else grp)
                if layout == "visit" and len(rows) > 1:
                    raise BuildError(f"{ds}: more than one record per subject and visit")
                event, erep = where(ds, usubjid, visitnum)
                for n, r in enumerate(rows, start=1):
                    inst = Instance(skey[usubjid], event, erep, form["oid"], form["group"]["oid"],
                                    str(n) if layout == "visit_log" else None)
                    for it in specs:
                        if it.oid in unsched_only and event != unsched:
                            continue  # e.g. the EDC visit number exists only on unscheduled visits
                        add(inst, it, ds, r)
                    instances.append(inst)
        elif layout == "horizontal":
            instances += _horizontal(form, ds, df, skey, where, register, add, alias)
        else:
            raise BuildError(f"unknown layout {layout}")
    # ItemDef/ItemRef order follows the design, never the order items happen to be met in the data
    rank = {oid: i for i, oid in enumerate(design_item_order(design))}
    unknown = sorted(set(items) - set(rank))
    if unknown:
        raise BuildError(f"items not in the design order: {unknown}")
    items = dict(sorted(items.items(), key=lambda kv: rank[kv[0]]))
    return Plan(events, dict(subject_events), instances, items, dict(decodes), numeric_items, coverage)


def design_item_order(design: dict[str, Any]) -> list[str]:
    out: list[str] = []
    for f in design["forms"]:
        out += [i["oid"] for i in f.get("items", []) + f.get("group_items", [])]
        out += [f"IT.VS.{t['code']}.{ti['suffix']}" for t in f.get("tests", []) for ti in f.get("test_items", [])]
    return out


def _horizontal(form, ds, df, skey, where, register, add, alias) -> list[Instance]:
    tests = {t["code"]: t for t in form["tests"]}
    groups = {g["oid"]: g for g in form["groups"]}
    gkey = form["group_keys"][0]
    out: list[Instance] = []
    unknown = set(df[form["test_var"]].unique().to_list()) - set(tests)
    if unknown:
        raise BuildError(f"{ds}: tests missing from the design: {sorted(unknown)}")

    def test_item(code: str, ti: dict[str, Any]) -> ItemSpec:
        return register({"var": ti["var"], "codelist": ti.get("codelist")}, ds, oid=f"IT.VS.{code}.{ti['suffix']}",
                        question=ti["question"].format(test=tests[code]["label"]))

    for gi in form["group_items"]:  # every designed field exists, filled in or not (P3 U2)
        register(gi, ds)
    for code in tests:
        for ti in form["test_items"]:
            test_item(code, ti)
    for (usubjid, visitnum), grp in df.group_by(["USUBJID", "VISITNUM"], maintain_order=True):
        event, erep = where(ds, usubjid, visitnum)
        n_rep = 0
        for (kval,), sub in sorted(grp.group_by([gkey], maintain_order=True), key=lambda kv: (kv[0][0] is None, kv[0][0] or 0)):
            gid = next(g for g, spec in groups.items()
                       if (spec["when_group_key"] == "present") == (kval is not None))
            if groups[gid]["repeating"]:
                n_rep += 1
            rows = _rows(sub)
            inst = Instance(skey[usubjid], event, erep, form["oid"], gid, str(n_rep) if groups[gid]["repeating"] else None)
            for gi in form["group_items"]:
                if gi.get("only_group", gid) != gid:
                    continue
                vals = {fmt(r.get(gi["var"])) for r in rows}
                if len(vals) > 1:
                    raise BuildError(f"{ds}: group item {gi['var']} varies within a group")
                it = register(gi, ds)
                add(inst, it, ds, rows[0])
                for r in rows[1:]:  # same value on every row of the group (checked above)
                    alias(inst, it, ds, r)
            for r in rows:
                code = r[form["test_var"]]
                if tests[code]["group"] != gid:
                    raise BuildError(f"{ds}: test {code} found outside its designed group")
                for ti in form["test_items"]:
                    add(inst, test_item(code, ti), ds, r)
            out.append(inst)
    return out


# --------------------------------------------------------------------------- XML
def _el(parent: etree._Element | None, tag: str, **attrs: str | None) -> etree._Element:
    a = {k: v for k, v in attrs.items() if v is not None}
    return etree.Element(f"{{{ODM_NS}}}{tag}", a) if parent is None else \
        etree.SubElement(parent, f"{{{ODM_NS}}}{tag}", a)


def _text(parent: etree._Element, tag: str, text: str) -> None:
    _el(_el(parent, tag), "TranslatedText").text = text


def metadata_of(plan: Plan) -> dict[str, Any]:
    """The metadata a clean build infers (DataType, Length, codelists): frozen for trap variants."""
    values: dict[str, list[str]] = defaultdict(list)
    for inst in plan.instances:
        for oid, val, *_ in inst.items:
            if not oid.startswith(ALIAS) and val is not None:   # S02 IsNull carries no value
                values[oid].append(val)
    items = {}
    for oid, it in plan.items.items():
        vals = values.get(oid)
        if vals:
            dtype = odm_datatype(it.var, vals, oid in plan.numeric_items)
            length = str(max(len(v) for v in vals)) if dtype in ("text", "integer", "float") else None
        else:  # a designed field nobody filled in (e.g. date of death, an unticked race box)
            dtype = "date" if it.var.endswith("DTC") else ("integer" if oid in plan.numeric_items else "text")
            coded = plan.decodes.get(it.codelist or "", {})
            length = str(max(len(c) for c in coded)) if dtype == "text" and coded else None
        items[oid] = {"DataType": dtype, "Length": length}
    return {"items": items, "codelists": {cl: dict(sorted(plan.decodes[cl].items())) for cl in sorted(plan.decodes)}}


def render(plan: Plan, design: dict[str, Any], metadata: dict[str, Any] | None = None) -> bytes:
    """`metadata` (from metadata_of on the clean build) freezes DataType, Length and codelists, so injected
    values never show in the metadata."""
    meta = metadata_of(plan)
    if metadata is not None:
        meta = {"items": {o: metadata["items"].get(o, m) for o, m in meta["items"].items()},
                "codelists": metadata["codelists"]}
    st = design["study"]
    ev = design["events"]
    root = etree.Element(f"{{{ODM_NS}}}ODM", nsmap={None: ODM_NS})
    for k, v in (("ODMVersion", "1.3.2"), ("FileType", "Snapshot"), ("FileOID", st["file_oid"]),
                 ("CreationDateTime", st["creation"])):
        root.set(k, v)
    study = _el(root, "Study", OID=st["oid"])
    gv = _el(study, "GlobalVariables")
    for tag, val in (("StudyName", st["name"]), ("StudyDescription", st["description"]), ("ProtocolName", st["protocol"])):
        _el(gv, tag).text = val
    mdv = _el(study, "MetaDataVersion", OID=st["mdv_oid"], Name=st["mdv_name"])

    used: dict[tuple[str, str, str], None] = {}  # (event, form, group) actually used, ordered
    values: dict[str, list[str]] = defaultdict(list)
    for inst in plan.instances:
        used.setdefault((inst.event, inst.form, inst.group))
        for oid, val, *_ in inst.items:
            if not oid.startswith(ALIAS):
                values[oid].append(val)
    form_order = [f["oid"] for f in design["forms"]]
    all_events = [(ev["common"]["oid"], ev["common"]["name"], "Common", "No")] + \
                 [(e["oid"], e["name"], "Scheduled", "No") for e in plan.events] + \
                 [(ev["unscheduled"]["oid"], ev["unscheduled"]["name"], "Unscheduled", "Yes")]
    events_used = [e for e in all_events if any(u[0] == e[0] for u in used)]
    protocol = _el(mdv, "Protocol")
    for oid, *_ in events_used:
        _el(protocol, "StudyEventRef", StudyEventOID=oid, Mandatory="No")
    for oid, name, kind, rep in events_used:
        sed = _el(mdv, "StudyEventDef", OID=oid, Name=name, Repeating=rep, Type=kind)
        for f in sorted({u[1] for u in used if u[0] == oid}, key=form_order.index):
            _el(sed, "FormRef", FormOID=f, Mandatory="No")
    names = {f["oid"]: f["name"] for f in design["forms"]}
    group_names = {}
    group_repeat = {}
    for f in design["forms"]:
        for g in f.get("groups", [f.get("group")]):
            if g:
                group_names[g["oid"]] = g["name"]
                group_repeat[g["oid"]] = "Yes" if g.get("repeating", f["layout"] in ("log", "visit_log")) else "No"
    form_groups: dict[str, list[str]] = defaultdict(list)
    group_items: dict[str, list[str]] = defaultdict(list)
    for inst in plan.instances:
        if inst.group not in form_groups[inst.form]:
            form_groups[inst.form].append(inst.group)
        for oid, *_ in inst.items:
            if not oid.startswith(ALIAS) and oid not in group_items[inst.group]:
                group_items[inst.group].append(oid)
    for f in design["forms"]:  # designed fields appear even when no subject filled them in
        if f["layout"] == "horizontal":
            designed = [(g["oid"], [gi["oid"] for gi in f["group_items"] if gi.get("only_group", g["oid"]) == g["oid"]]
                         + [f"IT.VS.{t['code']}.{ti['suffix']}" for t in f["tests"] if t["group"] == g["oid"]
                            for ti in f["test_items"]]) for g in f["groups"]]
        else:
            g = (f.get("group") or {}).get("oid")
            designed = [(g, [spec["oid"] for spec in f.get("items", [])])]
        for g, oids in designed:
            if g not in form_groups.get(f["oid"], []):
                continue
            for oid in oids:
                if oid in plan.items and oid not in group_items[g]:
                    group_items[g].append(oid)
    for f in [x for x in form_order if form_groups.get(x)]:
        fd = _el(mdv, "FormDef", OID=f, Name=names[f], Repeating="No")
        for g in sorted(form_groups[f]):
            _el(fd, "ItemGroupRef", ItemGroupOID=g, Mandatory="No")
    item_order = list(plan.items)
    for g in sorted(group_items):
        igd = _el(mdv, "ItemGroupDef", OID=g, Name=group_names[g], Repeating=group_repeat[g])
        for oid in sorted(group_items[g], key=item_order.index):
            _el(igd, "ItemRef", ItemOID=oid, Mandatory="No")
    referenced = {o for g in group_items.values() for o in g}
    for oid in [o for o in item_order if o in referenced]:
        it = plan.items[oid]
        m = meta["items"][oid]
        idef = _el(mdv, "ItemDef", OID=oid, Name=it.name or it.var, DataType=m["DataType"], Length=m["Length"])
        _text(idef, "Question", it.question)
        if it.codelist:
            _el(idef, "CodeListRef", CodeListOID=it.codelist)
    for cl in sorted(meta["codelists"]):
        cle = _el(mdv, "CodeList", OID=cl, Name=cl.removeprefix("CL."), DataType="text")
        for coded in sorted(meta["codelists"][cl]):
            cli = _el(cle, "CodeListItem", CodedValue=coded)
            _text(cli, "Decode", meta["codelists"][cl][coded])

    cd = _el(root, "ClinicalData", StudyOID=st["oid"], MetaDataVersionOID=st["mdv_oid"])
    by_subject: dict[str, list[Instance]] = defaultdict(list)
    for inst in plan.instances:
        by_subject[inst.subject].append(inst)
    ev_rank = {e[0]: i for i, e in enumerate(all_events)}
    for subject in sorted(by_subject):
        sd = _el(cd, "SubjectData", SubjectKey=subject)
        insts = by_subject[subject]
        evs = sorted({(i.event, i.event_repeat) for i in insts},
                     key=lambda e: (ev_rank[e[0]], int(e[1]) if e[1] else 0))
        for event, erep in evs:
            sed = _el(sd, "StudyEventData", StudyEventOID=event, StudyEventRepeatKey=erep)
            ev_insts = [i for i in insts if (i.event, i.event_repeat) == (event, erep)]
            for f in sorted({i.form for i in ev_insts}, key=form_order.index):
                fd = _el(sed, "FormData", FormOID=f)
                for inst in sorted([i for i in ev_insts if i.form == f],
                                   key=lambda i: (i.group, int(i.group_repeat) if i.group_repeat else 0)):
                    igd = _el(fd, "ItemGroupData", ItemGroupOID=inst.group, ItemGroupRepeatKey=inst.group_repeat)
                    for oid, val, *_ in sorted([x for x in inst.items if not x[0].startswith(ALIAS)],
                                                key=lambda x: item_order.index(x[0])):
                        if val is None:   # trap S02 (P3): an explicit null, never produced by a clean build
                            _el(igd, "ItemData", ItemOID=oid, IsNull="Yes")
                        else:
                            _el(igd, "ItemData", ItemOID=oid, Value=val)
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", pretty_print=True)


# --------------------------------------------------------------------------- provenance + check
def provenance(plan: Plan) -> list[dict[str, Any]]:
    return [{"dataset": ds, "row": row, "var": var, "subject": i.subject, "event": i.event,
             "event_repeat": i.event_repeat, "form": i.form, "group": i.group,
             "group_repeat": i.group_repeat, "item": oid}
            for i in plan.instances for oid, _, ds, row, var in i.items]


def lossless_check(xml_path: Path, plan: Plan, sdtm: dict[str, pl.DataFrame]) -> dict[str, Any]:
    """Read the ODM back with yamaa (an independent parser) and compare to the pool."""
    import yamaa

    odm = yamaa.read_odm(str(xml_path)).to_pylist()
    got = {(r["SubjectKey"], r["StudyEventOID"], r["StudyEventRepeatKey"], r["FormOID"], r["ItemGroupOID"],
            r["ItemGroupRepeatKey"], r["ItemOID"]): r["Value"] for r in odm}
    rows = {n: df.with_row_index("_row") for n, df in sdtm.items()}
    per_var: dict[str, dict[str, int]] = defaultdict(lambda: {"checked": 0, "mismatch": 0})
    claimed: set[tuple] = set()
    covered: set[tuple[str, int, str]] = set()
    for i in plan.instances:
        for oid, _, ds, row, var in i.items:
            covered.add((ds, row, var))
            src = fmt(rows[ds].row(row, named=True)[var])
            real = oid.removeprefix(ALIAS)
            key = (i.subject, i.event, i.event_repeat, i.form, i.group, i.group_repeat, real)
            if not oid.startswith(ALIAS):
                claimed.add(key)
            stat = per_var[f"{ds}.{var}"]
            stat["checked"] += 1
            if got.get(key) != src:
                stat["mismatch"] += 1
    uncovered = sorted({f"{ds}.{var}" for ds, row, var in plan.coverage - covered
                        if fmt(rows[ds].row(row, named=True)[var]) is not None})
    return {"odm_item_data": len(got), "unclaimed_odm_items": len(set(got) - claimed),
            "variables": dict(sorted(per_var.items())), "uncovered_variables": uncovered,
            "ok": all(v["mismatch"] == 0 for v in per_var.values()) and not uncovered and set(got) == claimed}


# --------------------------------------------------------------------------- run
def load_pool(pool_sdtm: Path) -> dict[str, pl.DataFrame]:
    out = {p.stem: pl.read_parquet(p) for p in sorted(pool_sdtm.glob("*.parquet"))}
    if not out:
        raise BuildError("no pool datasets found (run datagen.adapt_reference)")
    return out


def variant_dir(ref: Path, variant: str = "clean") -> Path:
    """$REFERENCE_DIR/inputs/<variant>/: one self-contained input bundle per variant (clean, dev, test)."""
    return ref / "inputs" / variant


POOLS = ("pool80", "test80")  # dev pool first; test80 is the sealed test pool (P3 U2)
_DATE = {"date": 0, "partialDate": 1, "datetime": 2, "partialDatetime": 3}


def merge_metadata(metas: list[dict[str, Any]]) -> dict[str, Any]:
    """One study build for all pools: codelists united, lengths maxed, types widened."""
    items: dict[str, dict[str, Any]] = {}
    for m in metas:
        for oid, it in m["items"].items():
            if oid not in items:
                items[oid] = dict(it)
                continue
            a, b = items[oid]["DataType"], it["DataType"]
            if a != b:
                if a in _DATE and b in _DATE:
                    rank = max(_DATE[a], _DATE[b])
                    dt = "partialDatetime" if (_DATE[a] < 2) != (_DATE[b] < 2) else [*_DATE][rank]
                else:
                    dt = "float" if {a, b} == {"integer", "float"} else "text"
                items[oid]["DataType"] = dt
            lens = [int(x) for x in (items[oid]["Length"], it["Length"]) if x]
            items[oid]["Length"] = str(max(lens)) if lens and items[oid]["DataType"] in ("text", "integer", "float") else None
    codelists: dict[str, dict[str, str]] = {}
    for m in metas:
        for cl, entries in m["codelists"].items():
            for coded, dec in entries.items():
                if codelists.setdefault(cl, {}).setdefault(coded, dec) != dec:
                    raise BuildError(f"codelist {cl}: pools decode one coded value differently")
    return {"items": items, "codelists": {cl: dict(sorted(e.items())) for cl, e in sorted(codelists.items())}}


@dataclass
class Study:
    """The clean study build: every pool, its plan, and the metadata shared by all of them."""
    pools: dict[str, dict[str, pl.DataFrame]]   # CRF-augmented SDTM per pool
    plans: dict[str, Plan]
    metadata: dict[str, Any]


def study(ref: Path, design: dict[str, Any]) -> Study:
    pools = {p: crf_sources(load_pool(ref / p / "sdtm"), design) for p in POOLS if (ref / p / "sdtm").is_dir()}
    if "pool80" not in pools:
        raise BuildError("no pool80 (run datagen.adapt_reference)")
    plans = {p: make_plan(s, design) for p, s in pools.items()}
    events = {p: [(e["oid"], e["name"]) for e in pl_.events] for p, pl_ in plans.items()}
    if len({tuple(v) for v in events.values()}) > 1:
        raise BuildError("pools disagree on the scheduled visits; the study build needs one schedule")
    meta = merge_metadata([metadata_of(plans[p]) for p in plans])
    used = {i.get("codelist") for f in design["forms"] for i in f.get("items", []) + f.get("group_items", []) + f.get("test_items", [])}
    for cl, values in design.get("codelist_extra", {}).items():  # CRF options nobody happened to pick (v3)
        if cl not in used:
            raise BuildError(f"codelist_extra: {cl} is not used by any designed item")
        meta["codelists"][cl] = dict(sorted({**meta["codelists"].get(cl, {}), **{v: v for v in values}}.items()))
    return Study(pools, plans, meta)


def build(ref: Path, design_path: Path = DESIGN) -> dict[str, Any]:
    import tempfile

    design = yaml.safe_load(design_path.read_text(encoding="utf-8"))
    st = study(ref, design)
    sdtm, plan = st.pools["pool80"], st.plans["pool80"]
    xml = render(plan, design, st.metadata)
    meta = ref / "odm" / "metadata-study.json"   # judge-side: the frozen study build for trap variants
    meta.parent.mkdir(parents=True, exist_ok=True)
    meta.write_text(json.dumps(st.metadata, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    stale = ref / "odm" / "metadata-clean.json"   # renamed in P3 U2
    if stale.is_file():
        stale.unlink()
    out = variant_dir(ref) / "odm" / "snapshot.xml"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(xml)
    prov = ref / "odm" / "provenance-clean.json"
    prov.parent.mkdir(parents=True, exist_ok=True)
    prov.write_text(json.dumps(provenance(plan)) + "\n", encoding="utf-8")
    check = lossless_check(out, plan, sdtm)
    others = {}
    for name in [p for p in st.plans if p != "pool80"]:  # checked, not written: variants come in P3 U4
        with tempfile.TemporaryDirectory() as tmp:
            x = Path(tmp) / "snapshot.xml"
            x.write_bytes(render(st.plans[name], design, st.metadata))
            c = lossless_check(x, st.plans[name], st.pools[name])
        others[name] = {"subjects": len({i.subject for i in st.plans[name].instances}), "lossless_ok": c["ok"],
                        "odm_item_data": c["odm_item_data"], "mismatches": sum(v["mismatch"] for v in c["variables"].values()),
                        "uncovered_variables": c["uncovered_variables"]}
    forms = defaultdict(int)
    for i in plan.instances:
        forms[f"{i.form}/{i.group}"] += 1
    return {
        "xml_sha256": hashlib.sha256(xml).hexdigest(), "xml_bytes": len(xml),
        "subjects": len({i.subject for i in plan.instances}),
        "scheduled_events": len(plan.events),
        "unscheduled_event_instances": sum(1 for evs in plan.subject_events.values() for e in evs if e[1]),
        "item_group_instances": dict(sorted(forms.items())),
        "items_defined": len(plan.items), "codelists": len(plan.decodes),
        "lossless": check,
        "other_pools": others,
    }


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s", stream=sys.stderr)
    argparse.ArgumentParser(prog="datagen.build_odm", description=__doc__.splitlines()[0]).parse_args(argv)
    try:
        summary = build(reference_dir())
    except (FetchError, BuildError) as e:
        log.error("%s", e)
        return 1
    print(json.dumps(summary, indent=1))
    return 0 if summary["lossless"]["ok"] and all(o["lossless_ok"] for o in summary["other_pools"].values()) else 1


if __name__ == "__main__":
    sys.exit(main())
