"""Tests for datagen.fetch_reference (no network: sources are served via file:// URLs)."""

from __future__ import annotations

import json
from pathlib import Path

import pyarrow.parquet as pq
import pytest

from datagen import fetch_reference as fr
from rda_fixture import sample_adsl

REPO = Path(fr.__file__).resolve().parents[1]


def _source(tmp_path: Path) -> tuple[fr.Source, str]:
    (tmp_path / "served").mkdir(exist_ok=True)
    rda = sample_adsl(tmp_path / "served" / "adsl.rda")
    src = fr.Source("adam/adsl", "pharmaverseadam", "pharmaverse/pharmaverseadam", "v1.4.0",
                    "data/adsl.rda", "Apache-2.0")
    return src, rda.resolve().as_uri()


@pytest.fixture
def ref(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    d = tmp_path / "reference"
    monkeypatch.setenv("REFERENCE_DIR", str(d))
    return d


# --------------------------------------------------------------------------- config guards
def test_missing_env_fails_loud(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("REFERENCE_DIR", raising=False)
    with pytest.raises(fr.FetchError, match="REFERENCE_DIR is not set"):
        fr.reference_dir()


@pytest.mark.parametrize("inside", [".", "build/reference"])
def test_reference_dir_inside_repo_is_refused(monkeypatch: pytest.MonkeyPatch, inside: str) -> None:
    monkeypatch.setenv("REFERENCE_DIR", inside)
    with pytest.raises(fr.FetchError, match="outside the repository"):
        fr.reference_dir()


def test_relative_reference_dir_resolves_against_repo(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REFERENCE_DIR", "../reference")
    assert fr.reference_dir() == (REPO.parent / "reference").resolve()


def test_committed_sources_pin_release_tags_and_pairing() -> None:
    sources = fr.load_sources()
    assert {s.package: s.tag for s in sources} == {"pharmaversesdtm": "v1.5.0", "pharmaverseadam": "v1.4.0"}
    assert {s.id for s in sources} >= {"sdtm/dm", "sdtm/ae", "sdtm/vs", "adam/adsl", "adam/adae", "adam/advs"}
    assert all(s.url.startswith("https://raw.githubusercontent.com/pharmaverse/") for s in sources)


def test_unpinned_tag_is_refused(tmp_path: Path) -> None:
    cfg = tmp_path / "s.yaml"
    cfg.write_text("version: 1\npackages:\n  p: {repo: a/b, tag: main, license: x}\n"
                   "files:\n  - {id: sdtm/dm, package: p, path: data/dm.rda}\n", encoding="utf-8")
    with pytest.raises(fr.FetchError, match="release tag"):
        fr.load_sources(cfg)


# --------------------------------------------------------------------------- fetch + convert
def test_first_run_requires_lock(ref: Path, tmp_path: Path) -> None:
    src, url = _source(tmp_path)
    with pytest.raises(fr.FetchError, match="no pinned hash"):
        fr.run(sources=[src], url_for={src.id: url}, lock_path=tmp_path / "lock.json")


def test_lock_then_verify_end_to_end(ref: Path, tmp_path: Path) -> None:
    src, url = _source(tmp_path)
    lock = tmp_path / "lock.json"
    fr.run(relock=True, sources=[src], url_for={src.id: url}, lock_path=lock)
    pinned = json.loads(lock.read_text(encoding="utf-8"))["adam/adsl"]
    assert pinned["url"] == src.url  # the canonical URL is pinned, not the test override

    manifest = fr.run(sources=[src], url_for={src.id: url}, lock_path=lock)  # verify mode
    (entry,) = manifest["datasets"]
    assert entry["sha256"] == pinned["sha256"] and entry["rows"] == 3
    assert entry["dataset_label"] == "Synthetic ADSL"
    assert (ref / "sources/pharmaverseadam/v1.4.0/adsl.rda").is_file()
    out = ref / "full/adam/adsl.parquet"
    assert pq.read_table(out).num_rows == 3
    assert json.loads((ref / "MANIFEST.json").read_text(encoding="utf-8"))["datasets"][0]["output"] == \
        "full/adam/adsl.parquet"


def test_tampered_source_is_refused(ref: Path, tmp_path: Path) -> None:
    src, url = _source(tmp_path)
    lock = tmp_path / "lock.json"
    fr.run(relock=True, sources=[src], url_for={src.id: url}, lock_path=lock)
    cached = ref / src.local
    cached.write_bytes(cached.read_bytes() + b"x")
    with pytest.raises(fr.FetchError, match="differs from the lock"):
        fr.run(sources=[src], url_for={src.id: url}, lock_path=lock)


def test_relock_never_overwrites_a_pinned_hash(ref: Path, tmp_path: Path) -> None:
    src, url = _source(tmp_path)
    lock = tmp_path / "lock.json"
    lock.write_text(json.dumps({"adam/adsl": {"url": src.url, "sha256": "0" * 64, "bytes": 1}}), encoding="utf-8")
    with pytest.raises(fr.FetchError, match="differs from the lock"):
        fr.run(relock=True, sources=[src], url_for={src.id: url}, lock_path=lock)
