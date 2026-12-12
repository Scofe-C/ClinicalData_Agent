"""Tests for tools.card (review card schema, validation, step.md rendering)."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from tools import card

FIXTURE = Path(__file__).parent / "fixtures" / "card" / "step.json"
SECTIONS = ["## 1. Conclusion", "## 2. Needs your decision",
            "## 3. Looks like entry errors (kept as collected, flagged only)",
            "## 4. What was done", "## 5. Not sure about", "## 6. Checks"]


@pytest.fixture
def good() -> dict[str, Any]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def _paths(errors: list[dict[str, str]]) -> list[str]:
    return [e["path"] for e in errors]


def test_fixture_is_valid(good: dict[str, Any]) -> None:
    assert card.validate(good) == []


@pytest.mark.parametrize("section", ["decisions_needed", "data_issues"])
@pytest.mark.parametrize("key", ["dataset", "usubjid", "variable", "evidence", "ref"])
def test_structured_keys_are_required(good: dict[str, Any], section: str, key: str) -> None:
    bad = copy.deepcopy(good)
    del bad[section][0][key]
    assert f"/{section}/0" in _paths(card.validate(bad))


@pytest.mark.parametrize(("field", "value"), [
    ("dataset", "DM"), ("variable", "age"), ("usubjid", ""), ("evidence", ""), ("question", ""),
])
def test_key_formats_are_enforced(good: dict[str, Any], field: str, value: str) -> None:
    bad = copy.deepcopy(good)
    bad["decisions_needed"][0][field] = value
    assert card.validate(bad), field


def test_unknown_fields_and_missing_sections_are_rejected(good: dict[str, Any]) -> None:
    bad = copy.deepcopy(good)
    bad["decisions_needed"][0]["note"] = "free text"
    assert card.validate(bad)
    bad = copy.deepcopy(good)
    del bad["uncertain"]
    assert card.validate(bad)


def test_rounds_must_run_one_to_n(good: dict[str, Any]) -> None:
    bad = copy.deepcopy(good)
    bad["rounds"] = [{"round": 2, "changed": "x", "result": "y"}]
    assert _paths(card.validate(bad)) == ["/rounds"]
    bad["rounds"] = [{"round": r, "changed": "x", "result": "y"} for r in (1, 2, 3, 3)]
    assert card.validate(bad)


def test_each_target_is_mapped_once(good: dict[str, Any]) -> None:
    bad = copy.deepcopy(good)
    bad["mappings"].append(dict(bad["mappings"][0]))
    assert _paths(card.validate(bad)) == ["/mappings"]


def test_render_follows_the_claude_md_order(good: dict[str, Any]) -> None:
    md = card.render(good)
    positions = [md.index(s) for s in SECTIONS]
    assert positions == sorted(positions)
    conclusion = md.split("## 1. Conclusion\n", 1)[1].splitlines()[0]
    assert conclusion.startswith(good["summary"])
    assert "2 items need your decision" in conclusion and "1 value looks like entry errors" in conclusion


def test_render_points_every_entry_to_evidence(good: dict[str, Any]) -> None:
    md = card.render(good)
    for e in good["decisions_needed"] + good["data_issues"] + good["uncertain"]:
        assert f"Look at: {e['evidence']}" in md
    assert "Default used: none (the value is left null)" in md
    assert "Collected value: `M`" in md
    assert "- AGE ← IT.DM.BRTHDTC, RFSTDTC, because age in years at the reference start date (D-004)" in md
    assert "- Conformance (CORE): findings, 2 findings." in md


def test_render_empty_card(good: dict[str, Any]) -> None:
    empty = {**good, "decisions_needed": [], "data_issues": [], "mappings": [], "uncertain": [], "rounds": []}
    assert card.validate(empty) == []
    md = card.render(empty)
    assert md.count("None.") == 4
    assert "0 items need your decision" in md and "- Repair rounds: none." in md
    assert "\n\n\n" not in md and md.endswith("\n") and not md.endswith("\n\n")


def test_cli_render_writes_lf_markdown(tmp_path: Path, good: dict[str, Any], capsys: pytest.CaptureFixture[str]) -> None:
    src = tmp_path / "step.json"
    src.write_text(json.dumps(good), encoding="utf-8")
    assert card.main(["render", str(src)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result == {"valid": True, "errors": [], "out": "step.md"}
    data = (tmp_path / "step.md").read_bytes()
    assert b"\r\n" not in data and data.decode("utf-8") == card.render(good)
    assert card.main(["render", str(src)]) == 0
    assert (tmp_path / "step.md").read_bytes() == data


def test_cli_invalid_card_writes_nothing(tmp_path: Path, good: dict[str, Any], capsys: pytest.CaptureFixture[str]) -> None:
    bad = copy.deepcopy(good)
    bad["dataset"] = "DM"
    src = tmp_path / "step.json"
    src.write_text(json.dumps(bad), encoding="utf-8")
    assert card.main(["render", str(src)]) == 1
    assert json.loads(capsys.readouterr().out)["valid"] is False
    assert not (tmp_path / "step.md").exists()
    src.write_text("{not json", encoding="utf-8")
    assert card.main(["validate", str(src)]) == 1
    assert "cannot read card as JSON" in capsys.readouterr().out


def test_schema_is_valid_draft_2020_12() -> None:
    card._validator()  # check_schema raises on an invalid schema
