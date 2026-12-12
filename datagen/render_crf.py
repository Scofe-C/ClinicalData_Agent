"""Render the blank CRF and the annotated CRF (aCRF) as markdown.

- Blank CRF: rendered from the ODM metadata **only** (`render(xml)`). It shows nothing the ODM does not
  already carry, so arm A sees no more than the snapshot itself.
- aCRF: the same pages plus an SDTM annotation per item (DOMAIN.VARIABLE, from the judge-side design)
  and short notes that point to rulings (D-xxx) without restating them. Arm B only.

Called by datagen.build_inputs; pure functions, no I/O.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from lxml import etree

ODM_NS = "http://www.cdisc.org/ns/odm/v1.3"
NS = {"o": ODM_NS}


class RenderError(RuntimeError):
    pass


def _cell(text: str | None) -> str:
    return (text or "").replace("|", "\\|").replace("\n", " ")


def _translated(el: etree._Element, tag: str) -> str:
    t = el.find(f"o:{tag}/o:TranslatedText", NS)
    return t.text or "" if t is not None else ""


def annotations(design: dict[str, Any]) -> tuple[dict[str, str], dict[str, list[str]], list[str]]:
    """Item OID -> SDTM annotation; form OID -> notes; study notes. From the judge-side design."""
    ann: dict[str, str] = {}

    def one(domain: str, spec: dict[str, Any], where: str = "") -> str:
        if spec.get("acrf"):  # explicit annotation, e.g. NOT SUBMITTED or a check-box rule
            return spec["acrf"]
        text = f"{domain}.{spec['var']}{where}"
        if spec.get("decode_var"):
            text += f"; decode: {domain}.{spec['decode_var']}"
        if spec.get("acrf_note"):
            text += f"; related: {spec['acrf_note']}"
        return text

    notes: dict[str, list[str]] = {}
    for f in design["forms"]:
        dom = f["domain"].upper()
        notes[f["oid"]] = [f"Domain: {dom}"] + list(f.get("acrf_notes", []))
        for spec in f.get("items", []) + f.get("group_items", []):
            ann[spec["oid"]] = one(dom, spec)
        for t in f.get("tests", []):
            for ti in f.get("test_items", []):
                ann[f"IT.VS.{t['code']}.{ti['suffix']}"] = one(dom, ti, f" where {f['test_var']} = {t['code']}")
    return ann, notes, list(design.get("acrf_study_notes", []))


def render(xml: bytes, ann: dict[str, str] | None = None, form_notes: dict[str, list[str]] | None = None,
           study_notes: list[str] | None = None) -> str:
    """Blank CRF when `ann` is None; aCRF otherwise (every item must then be annotated)."""
    root = etree.fromstring(xml)
    study = root.find("o:Study", NS)
    mdv = study.find("o:MetaDataVersion", NS) if study is not None else None
    if mdv is None:
        raise RenderError("ODM has no Study/MetaDataVersion")
    annotated = ann is not None
    name = study.findtext("o:GlobalVariables/o:StudyName", namespaces=NS) or study.get("OID")
    by_oid = {tag: {e.get("OID"): e for e in mdv.findall(f"o:{tag}", NS)}
              for tag in ("StudyEventDef", "FormDef", "ItemGroupDef", "ItemDef", "CodeList")}
    form_events: dict[str, list[str]] = defaultdict(list)
    for se in by_oid["StudyEventDef"].values():
        for fr in se.findall("o:FormRef", NS):
            form_events[fr.get("FormOID")].append(se.get("OID"))

    out = [f"# {'Annotated CRF (aCRF)' if annotated else 'Blank CRF'} - {name}", ""]
    out.append(f"Rendered from the ODM metadata (MetaDataVersion {mdv.get('OID')}, \"{mdv.get('Name')}\").")
    if annotated:
        out.append("Annotations give the SDTM target as DOMAIN.VARIABLE. D-xxx points to a ruling in pipeline/decisions.")
    out.append("")
    if annotated and study_notes:
        out += ["## Study-level annotations", ""] + [f"- {n}" for n in study_notes] + [""]

    out += ["## Study events", "", "| Event OID | Name | Type | Repeating | Forms |", "|---|---|---|---|---|"]
    for se in by_oid["StudyEventDef"].values():
        forms = ", ".join(fr.get("FormOID") for fr in se.findall("o:FormRef", NS))
        out.append(f"| {se.get('OID')} | {_cell(se.get('Name'))} | {se.get('Type')} | {se.get('Repeating')} | {forms} |")
    out.append("")

    missing: list[str] = []
    for foid, fd in by_oid["FormDef"].items():
        out += [f"## Form {foid} - {_cell(fd.get('Name'))}", "",
                f"Used in events: {', '.join(form_events.get(foid, [])) or '(none)'}", ""]
        if annotated:
            out += [f"- {n}" for n in (form_notes or {}).get(foid, [])] + [""]
        for gr in fd.findall("o:ItemGroupRef", NS):
            g = by_oid["ItemGroupDef"][gr.get("ItemGroupOID")]
            out += [f"### Item group {g.get('OID')} - {_cell(g.get('Name'))} (repeating: {g.get('Repeating')})", ""]
            head = "| Item OID | Name | Question | Data type | Length | Codelist |"
            out += [head + (" SDTM annotation |" if annotated else ""),
                    "|---|---|---|---|---|---|" + ("---|" if annotated else "")]
            for ir in g.findall("o:ItemRef", NS):
                it = by_oid["ItemDef"][ir.get("ItemOID")]
                cl = it.find("o:CodeListRef", NS)
                row = (f"| {it.get('OID')} | {it.get('Name')} | {_cell(_translated(it, 'Question'))} | "
                       f"{it.get('DataType')} | {it.get('Length') or ''} | {cl.get('CodeListOID') if cl is not None else ''} |")
                if annotated:
                    a = ann.get(it.get("OID"))
                    if a is None:
                        missing.append(it.get("OID"))
                    row += f" {_cell(a)} |"
                out.append(row)
            out.append("")
    if missing:
        raise RenderError(f"items without an SDTM annotation: {', '.join(sorted(missing))}")

    out += ["## Codelists", ""]
    for cloid, cl in by_oid["CodeList"].items():
        out += [f"### {cloid} ({cl.get('DataType')})", "", "| Coded value | Decode |", "|---|---|"]
        for cli in cl.findall("o:CodeListItem", NS):
            out.append(f"| {_cell(cli.get('CodedValue'))} | {_cell(_translated(cli, 'Decode'))} |")
        out.append("")
    return "\n".join(out).rstrip() + "\n"
