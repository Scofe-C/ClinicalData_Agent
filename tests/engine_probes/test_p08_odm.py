"""Probe 08 — reading ODM-XML (traps S01, S02, S03, S06, H10)."""

from __future__ import annotations

from pathlib import Path

import pytest
import yamaa

from probe_helpers import codes, error_codes, rows, run, write

SEX_LINE = '<ItemData ItemOID="IT.AGE" Value="34"/>'


def _variant(name: str, old: str, new: str) -> str:
    src = Path("snapshot.xml").read_text(encoding="utf-8")
    assert old in src
    write(name, src.replace(old, new, 1))
    return name


@pytest.fixture
def odm(probe) -> Path:
    return probe("p08_odm")


def test_read_odm_is_long_one_row_per_item(odm) -> None:
    t = yamaa.read_odm("snapshot.xml")
    for c in ("SubjectKey", "StudyEventOID", "FormOID", "ItemGroupOID", "ItemGroupRepeatKey",
              "ItemOID", "Value", "ValuePresent", "IsNull", "TransactionType", "SourceOrdinal"):
        assert c in t.column_names
    assert t.num_rows == 6
    assert [r["SourceOrdinal"] for r in rows(t)] == list(range(1, 7))


def test_metadata_supplies_item_names(odm) -> None:
    names = {r["ItemOID"]: r["ItemName"] for r in rows(yamaa.read_odm("snapshot_meta.xml"))}
    assert names["IT.SEX"] == "Sex" and names["IT.AGE"] == "Age"
    assert all(r["ItemName"] is None for r in rows(yamaa.read_odm("snapshot.xml")))


def test_isnull_item_is_a_row_without_value(odm) -> None:
    """Trap S02: IsNull='Yes' is kept as a flagged row, never an invented status."""
    race = [r for r in rows(yamaa.read_odm("snapshot.xml")) if r["ItemOID"] == "IT.RACE"]
    assert len(race) == 1
    assert race[0]["Value"] is None and race[0]["IsNull"] == "true" and race[0]["ValuePresent"] == "false"


def test_repeat_keys_preserved(odm) -> None:
    """Trap S03: one row per repeating group instance, repeat key kept."""
    ae = [(r["ItemGroupRepeatKey"], r["Value"]) for r in rows(yamaa.read_odm("snapshot.xml"))
          if r["ItemOID"] == "IT.AETERM"]
    assert ae == [("1", "HEADACHE"), ("2", "NAUSEA")]


def test_item_reused_across_forms_must_be_scoped(odm) -> None:
    """Traps S06/H10: IT.SEX on F.DM and F.VS. A bare read fails; a form-scoped read works."""
    r = run("dm_bare.yaml")
    assert r.status == "failed"
    assert codes(r.issues) == {("odm_not_unique", "NAME-13")}
    ok = run("dm_form.yaml")
    assert ok.status == "succeeded"
    assert rows(ok.output) == [{"USUBJID": "001", "SEXRAW": "1", "AGE": 34, "RACE": None}]


@pytest.mark.parametrize("source", ["snapshot.xml", "snapshot_meta.xml"])
def test_absent_and_unknown_items_are_silently_missing(odm, source: str) -> None:
    """IsNull and a never-collected (or misspelled) ItemOID look identical: missing, no
    issue — even when MetaDataVersion declares the ItemDefs (snapshot_meta.xml)."""
    spec = Path("dm_form.yaml")
    write(spec, spec.read_text(encoding="utf-8").replace("ODM: snapshot.xml", f"ODM: {source}")
          .replace("columns: [USUBJID, SEXRAW, AGE, RACE]", "columns: [USUBJID, SEXRAW, AGE, RACE, TYPO]")
          + "  - {name: TYPO, type: str, label: Misspelled OID, derivation: {odm: ODM.IT.AEG}}\n")
    r = run("dm_form.yaml")
    assert r.status == "succeeded" and r.issues.num_rows == 0
    assert rows(r.output)[0]["TYPO"] is None


def test_remove_transaction_rejects_whole_snapshot(odm) -> None:
    """Trap S01: a Remove inside a snapshot is not filterable — the file is refused."""
    f = _variant("remove.xml", SEX_LINE,
                 SEX_LINE + '\n            <ItemData ItemOID="IT.COMMENT" Value="old" TransactionType="Remove"/>')
    with pytest.raises(yamaa.Error) as e:
        yamaa.read_odm(f)
    assert error_codes(e.value) == {("source_odm_transactional", "ODM-1")}


def test_transactional_file_type_rejected(odm) -> None:
    f = _variant("transactional.xml", 'FileType="Snapshot"', 'FileType="Transactional"')
    with pytest.raises(yamaa.Error) as e:
        yamaa.read_odm(f)
    assert error_codes(e.value) == {("source_odm_transactional", "ODM-1")}


@pytest.mark.parametrize("ttype", ["Insert", "Update"])
def test_item_level_insert_update_accepted_but_not_reported(odm, ttype: str) -> None:
    """Accepted in a snapshot; the item-level TransactionType is not carried into the
    TransactionType column (stays missing), so this audit detail is lost on read."""
    f = _variant(f"{ttype}.xml", SEX_LINE, SEX_LINE.replace("/>", f' TransactionType="{ttype}"/>'))
    age = [r for r in rows(yamaa.read_odm(f)) if r["ItemOID"] == "IT.AGE"]
    assert len(age) == 1 and age[0]["Value"] == "34" and age[0]["TransactionType"] is None
