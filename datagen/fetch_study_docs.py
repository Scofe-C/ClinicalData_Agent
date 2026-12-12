"""Fetch the pinned pilot study documents (SAP in the CSR, ADaM define, ADRG, ADAE program) to $REFERENCE_DIR.

    uv run --env-file .env python -m datagen.fetch_study_docs --lock   # first time: record hashes
    uv run --env-file .env python -m datagen.fetch_study_docs          # verify against the lock

Judge-side only: the files are the target study's own specification and never enter a run box.
Layout: $REFERENCE_DIR/study-docs/<commit>/<file>. Nothing is parsed here (untrusted input is read with
`python -I` by whoever extracts from it).
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from datagen.fetch_reference import FetchError, download, load_lock, reference_dir, sha256

log = logging.getLogger("datagen.fetch_study_docs")

SOURCES = Path(__file__).with_name("study_docs_sources.yaml")
LOCK = Path(__file__).with_name("study_docs_sources.lock.json")
COMMIT = re.compile(r"^[0-9a-f]{40}$")
RAW_URL = "https://raw.githubusercontent.com/{repo}/{commit}/{root}/{path}"


@dataclass(frozen=True)
class Doc:
    id: str
    repo: str
    commit: str
    root: str
    path: str

    @property
    def url(self) -> str:
        return RAW_URL.format(repo=self.repo, commit=self.commit, root=self.root, path=self.path)

    @property
    def local(self) -> Path:
        return Path("study-docs") / self.commit / Path(self.path).name


def load_sources(path: Path = SOURCES) -> list[Doc]:
    cfg = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not COMMIT.match(str(cfg.get("commit", ""))):
        raise FetchError(f"study docs must pin a 40-hex commit, got {cfg.get('commit')!r}")
    docs = [Doc(f["id"], cfg["repo"], cfg["commit"], cfg["root"], f["path"]) for f in cfg["files"]]
    if len({d.id for d in docs}) != len(docs) or len({d.local for d in docs}) != len(docs):
        raise FetchError("duplicate study doc ids or file names")
    return docs


def run(relock: bool = False, docs: list[Doc] | None = None, url_for: dict[str, str] | None = None,
        lock_path: Path = LOCK) -> list[dict[str, Any]]:
    """url_for overrides download URLs (tests use file:// URLs); the lock always records doc.url."""
    ref = reference_dir()
    docs = docs if docs is not None else load_sources()
    lock = load_lock(lock_path)
    out = []
    for d in docs:
        dest = ref / d.local
        if not dest.exists():
            log.info("download %s", d.id)
            download((url_for or {}).get(d.id) or d.url, dest)
        digest, size = sha256(dest), dest.stat().st_size
        pinned = lock.get(d.id)
        if pinned is None:
            if not relock:
                raise FetchError(f"{d.id}: no pinned hash; run with --lock to record it")
            lock[d.id] = {"url": d.url, "sha256": digest, "bytes": size}
            log.info("locked %s sha256=%s", d.id, digest[:12])
        elif pinned["sha256"] != digest or pinned["url"] != d.url:
            raise FetchError(f"{d.id}: hash or URL differs from the lock (expected {pinned['sha256'][:12]}, "
                             f"got {digest[:12]}); refusing to use it")
        out.append({"id": d.id, "file": d.local.as_posix(), "sha256": digest, "bytes": size})
    if relock:
        lock_path.write_text(json.dumps(dict(sorted(lock.items())), indent=2) + "\n", encoding="utf-8", newline="\n")
    return out


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    parser = argparse.ArgumentParser(prog="datagen.fetch_study_docs", description=__doc__.splitlines()[0])
    parser.add_argument("--lock", action="store_true",
                        help="record hashes for documents that have none (never overwrites a pinned hash)")
    args = parser.parse_args(argv)
    try:
        docs = run(relock=args.lock)
    except FetchError as e:
        log.error("%s", e)
        return 1
    log.info("study docs ready: %d files under $REFERENCE_DIR/study-docs", len(docs))
    return 0


if __name__ == "__main__":
    sys.exit(main())
