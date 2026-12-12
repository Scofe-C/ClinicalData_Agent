"""Tests for datagen.render_crf (pure rendering; synthetic ODM)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from datagen import build_odm as bo
from datagen import render_crf as rc

XML = b"""<?xml version='1.0' encoding='UTF-8'?>
<ODM xmlns="http://www.cdisc.org/ns/odm/v1.3" ODMVersion="1.3.2" FileType="Snapshot" FileOID="F" CreationDateTime="2026-12-11T00:00:00">
 <Study OID="S"><GlobalVariables><StudyName>STUDY1</StudyName><StudyDescription>d</StudyDescription><ProtocolName>P</ProtocolName></GlobalVariables>
  <MetaDataVersion OID="MDV.1" Name="Study build v1">
   <Protocol><StudyEventRef StudyEventOID="SE.COMMON" Mandatory="No"/></Protocol>
   <StudyEventDef OID="SE.COMMON" Name="COMMON" Repeating="No" Type="Common"><FormRef FormOID="F.DM" Mandatory="No"/></StudyEventDef>
   <FormDef OID="F.DM" Name="Demographics" Repeating="No"><ItemGroupRef ItemGroupOID="IG.DM" Mandatory="No"/></FormDef>
   <ItemGroupDef OID="IG.DM" Name="Demographics" Repeating="No">
    <ItemRef ItemOID="IT.DM.SEX" Mandatory="No"/><ItemRef ItemOID="IT.DM.AGE" Mandatory="No"/>
   </ItemGroupDef>
   <ItemDef OID="IT.DM.SEX" Name="SEX" DataType="text" Length="1"><Question><TranslatedText>Sex | gender</TranslatedText></Question><CodeListRef CodeListOID="CL.SEX"/></ItemDef>
   <ItemDef OID="IT.DM.AGE" Name="AGE" DataType="integer" Length="2"><Question><TranslatedText>Age</TranslatedText></Question></ItemDef>
   <CodeList OID="CL.SEX" Name="SEX" DataType="text"><CodeListItem CodedValue="F"><Decode><TranslatedText>F</TranslatedText></Decode></CodeListItem></CodeList>
  </MetaDataVersion>
 </Study>
</ODM>"""

ANN = {"IT.DM.SEX": "DM.SEX", "IT.DM.AGE": "DM.AGE"}


def test_blank_shows_only_odm_metadata() -> None:
    md = rc.render(XML)
    assert md.startswith("# Blank CRF - STUDY1")
    assert "| IT.DM.SEX | SEX | Sex \\| gender | text | 1 | CL.SEX |" in md  # pipe escaped
    assert "| F | F |" in md and "SE.COMMON" in md
    assert "annotation" not in md.lower()
    assert not re.search(r"\bD-\d{3}\b", md) and "| DM.SEX |" not in md


def test_annotated_adds_a_column_and_notes() -> None:
    md = rc.render(XML, ANN, {"F.DM": ["Domain: DM", "see D-001"]}, ["SubjectKey (D-001)"])
    assert md.startswith("# Annotated CRF (aCRF) - STUDY1")
    assert "| IT.DM.AGE | AGE | Age | integer | 2 |  | DM.AGE |" in md
    assert "- see D-001" in md and "## Study-level annotations" in md


def test_unannotated_item_is_refused() -> None:
    with pytest.raises(rc.RenderError, match="IT.DM.AGE"):
        rc.render(XML, {"IT.DM.SEX": "DM.SEX"})


def test_annotations_from_design() -> None:
    design = yaml.safe_load(bo.DESIGN.read_text(encoding="utf-8"))
    ann, notes, study = rc.annotations(design)
    assert ann["IT.VS.SYSBP.ORRES"] == "VS.VSORRES where VSTESTCD = SYSBP"
    assert ann["IT.RAND.ARMCD"].startswith("DM.ARMCD; decode: DM.ARM; related:")
    assert ann["IT.VISIT.UNSVISNUM"].startswith("SV.VISITNUM")
    assert notes["F.VS"][0] == "Domain: VS" and study
    # every note that points to a ruling points to one that exists
    have = {p.stem for p in (Path(__file__).parents[1] / "pipeline" / "decisions").glob("D-*.yaml")}
    cited = set(re.findall(r"D-\d{3}", " ".join(list(ann.values()) + sum(notes.values(), []) + study)))
    assert cited and cited <= have


def test_explicit_acrf_annotation_wins() -> None:
    design = yaml.safe_load(bo.DESIGN.read_text(encoding="utf-8"))
    ann, _, _ = rc.annotations(design)
    assert ann["IT.ELIG.SEX"] == "NOT SUBMITTED" and ann["IT.DM.FSTDOSDTC"] == "NOT SUBMITTED"
    assert ann["IT.DM.RACE_WHITE"].startswith("DM.RACE = WHITE when this is the only box ticked")
