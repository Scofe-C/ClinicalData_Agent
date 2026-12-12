"""Probe 06 — controlled terminology case sensitivity (trap H09)."""

from __future__ import annotations

import json

import pytest
import yamaa

from probe_helpers import by, codes, run, write


@pytest.fixture
def out(probe):
    probe("p06_ct_case")
    r = run("spec.yaml")
    assert r.status == "succeeded"
    return by(r.output, "ID")


def test_mapping_is_case_sensitive_by_default(out) -> None:
    assert [out[i]["DFLT"] for i in "12345"] == ["MILD", "UNMAPPED", "UNMAPPED", "UNMAPPED", "SEVERE"]
    assert [out[i]["CS"] for i in "12345"] == [out[i]["DFLT"] for i in "12345"]


def test_case_insensitive_mapping_folds_case_but_never_trims(out) -> None:
    assert [out[i]["CI"] for i in "123"] == ["MILD"] * 3
    assert out["4"]["CI"] == "UNMAPPED"  # "mild " — whitespace is not ignored
    assert out["4"]["UP"] == "MILD "  # str_case does not trim either


def test_h09_needs_trim_then_fold(out) -> None:
    assert [out[i]["STD"] for i in "12345"] == ["MILD"] * 4 + ["SEVERE"]
    assert out["6"]["STD"] is None  # missing stays missing (no 'missing:' handler)


def test_case_fold_collision_is_rejected(probe) -> None:
    d = probe("p06_ct_case")
    spec = d / "spec.yaml"
    write(spec, spec.read_text(encoding="utf-8").replace(
        "dict: {MILD: MILD, SEVERE: SEVERE}, case_sensitive: false, unmapped: UNMAPPED}}\n  - name: UP",
        "dict: {MILD: MILD, mild: MILD}, case_sensitive: false, unmapped: UNMAPPED}}\n  - name: UP"))
    r = run("spec.yaml")
    assert r.status == "failed"
    assert {c for c, _ in codes(r.issues)} == {"ambiguous_dictionary"}


def test_codelist_binding_is_enforced_case_sensitively(probe) -> None:
    probe("p06_ct_case/project")
    pr = yamaa.project("project.yaml").run()
    assert pr.status == "failed"
    issues = pr["XX"].issues.to_pylist()
    assert {(i["condition"], i["rule"]) for i in issues} == {("allowed_values_failed", "CT-7")}
    ctx = json.loads(issues[0]["context"])
    assert ctx["values"] == ["mild"]  # lowercase alone is a violation
    assert ctx["keys"] == [{"STUDYID": "S1", "USUBJID": "S1-2"}]  # evidence location


def test_bound_spec_cannot_run_without_its_project(probe) -> None:
    probe("p06_ct_case/project")
    r = run("xx.yaml")
    assert r.status == "failed"
    assert codes(r.issues) == {("project_binding_missing", "CT-13")}
