"""Tests for datagen.fetch_study_docs (no network: documents are served via file:// URLs)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from datagen import fetch_study_docs as fs
from datagen.fetch_reference import FetchError


def _doc(tmp_path: Path, body: bytes = b"%PDF-1.4 sap") -> tuple[fs.Doc, str]:
    served = tmp_path / "served"
    served.mkdir(exist_ok=True)
    f = served / "cdiscpilot01.pdf"
    f.write_bytes(body)
    return fs.Doc("csr", "cdisc-org/x", "a" * 40, "m5", "a/cdiscpilot01.pdf"), f.resolve().as_uri()


@pytest.fixture
def ref(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    d = tmp_path / "reference"
    monkeypatch.setenv("REFERENCE_DIR", str(d))
    return d


def test_committed_sources_pin_a_commit_and_have_a_lock() -> None:
    docs = fs.load_sources()
    assert {d.id for d in docs} == {"csr", "adam-define", "adrg", "adae-sas"}
    lock = json.loads(fs.LOCK.read_text(encoding="utf-8"))
    assert set(lock) == {d.id for d in docs}
    assert all(lock[d.id]["url"] == d.url and len(lock[d.id]["sha256"]) == 64 for d in docs)


def test_branch_name_is_refused(tmp_path: Path) -> None:
    p = tmp_path / "s.yaml"
    p.write_text("version: 1\nrepo: a/b\ncommit: master\nroot: m5\nfiles:\n  - {id: x, path: a.pdf}\n", encoding="utf-8")
    with pytest.raises(FetchError, match="commit"):
        fs.load_sources(p)


def test_lock_verify_and_tamper(ref: Path, tmp_path: Path) -> None:
    doc, url = _doc(tmp_path)
    lock = tmp_path / "lock.json"
    with pytest.raises(FetchError, match="no pinned hash"):
        fs.run(docs=[doc], url_for={doc.id: url}, lock_path=lock)
    fs.run(relock=True, docs=[doc], url_for={doc.id: url}, lock_path=lock)
    out = fs.run(docs=[doc], url_for={doc.id: url}, lock_path=lock)
    assert out[0]["file"] == f"study-docs/{'a' * 40}/cdiscpilot01.pdf"
    assert json.loads(lock.read_text())["csr"]["url"] == doc.url          # the pinned URL, not the test URL
    (ref / out[0]["file"]).write_bytes(b"changed")
    with pytest.raises(FetchError, match="differs from the lock"):
        fs.run(relock=True, docs=[doc], url_for={doc.id: url}, lock_path=lock)   # relock never overwrites


def test_docs_land_outside_the_repo_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REFERENCE_DIR", str(Path(fs.__file__).resolve().parents[1] / "x"))
    with pytest.raises(FetchError, match="outside the repository"):
        fs.run(docs=[])
