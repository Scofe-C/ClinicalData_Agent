"""Fetch the pinned reference datasets and convert them to Parquet under $REFERENCE_DIR.

    uv run --env-file .env python -m datagen.fetch_reference --lock   # first time: record hashes
    uv run --env-file .env python -m datagen.fetch_reference          # verify against the lock

Layout written (never inside the repo):
    $REFERENCE_DIR/sources/<package>/<tag>/<file>.rda   as downloaded, hash-verified
    $REFERENCE_DIR/full/<sdtm|adam>/<name>.parquet       converted by datagen/rda.py (isolated)
    $REFERENCE_DIR/MANIFEST.json                         sources, hashes, shapes, types, labels
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import logging
import os
import re
import subprocess
import sys
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

log = logging.getLogger("datagen.fetch_reference")

REPO = Path(__file__).resolve().parents[1]
SOURCES = Path(__file__).with_name("reference_sources.yaml")
LOCK = Path(__file__).with_name("reference_sources.lock.json")
RDA_SCRIPT = Path(__file__).with_name("rda.py")
TAG_PATTERN = re.compile(r"^v\d+\.\d+\.\d+$")
RAW_URL = "https://raw.githubusercontent.com/{repo}/{tag}/{path}"
USER_AGENT = "clinical-agent-reference-fetch"


class FetchError(RuntimeError):
    pass


@dataclass(frozen=True)
class Source:
    id: str
    package: str
    repo: str
    tag: str
    path: str
    license: str

    @property
    def url(self) -> str:
        return RAW_URL.format(repo=self.repo, tag=self.tag, path=self.path)

    @property
    def local(self) -> Path:
        return Path("sources") / self.package / self.tag / Path(self.path).name

    @property
    def output(self) -> Path:
        kind, name = self.id.split("/")
        return Path("full") / kind / f"{name}.parquet"


# --------------------------------------------------------------------------- config
def reference_dir() -> Path:
    """$REFERENCE_DIR, resolved against the repo root; must exist as a variable and lie outside the repo."""
    try:
        raw = os.environ["REFERENCE_DIR"]
    except KeyError as e:
        raise FetchError("REFERENCE_DIR is not set (see .env.example; run with `uv run --env-file .env`)") from e
    path = Path(raw)
    path = (path if path.is_absolute() else REPO / path).resolve()
    if path == REPO or REPO in path.parents:
        raise FetchError("REFERENCE_DIR must be outside the repository")
    return path


def load_sources(path: Path = SOURCES) -> list[Source]:
    cfg = yaml.safe_load(path.read_text(encoding="utf-8"))
    out = []
    for f in cfg["files"]:
        pkg = cfg["packages"][f["package"]]
        if not TAG_PATTERN.match(pkg["tag"]):
            raise FetchError(f"{f['id']}: package {f['package']} must pin a release tag, got {pkg['tag']!r}")
        out.append(Source(f["id"], f["package"], pkg["repo"], pkg["tag"], f["path"], pkg["license"]))
    ids = [s.id for s in out]
    if len(ids) != len(set(ids)):
        raise FetchError("duplicate source ids")
    return out


def load_lock(path: Path = LOCK) -> dict[str, dict[str, Any]]:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


# --------------------------------------------------------------------------- steps
def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def download(url: str, dest: Path, timeout: float = 60.0) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp, tmp.open("wb") as fh:  # noqa: S310 (pinned URL)
        fh.write(resp.read())
    tmp.replace(dest)


def ensure_source(src: Source, ref: Path, lock: dict[str, dict[str, Any]], relock: bool,
                  url: str | None = None) -> dict[str, Any]:
    dest = ref / src.local
    if not dest.exists():
        log.info("download %s", src.id)
        download(url or src.url, dest)
    digest, size = sha256(dest), dest.stat().st_size
    pinned = lock.get(src.id)
    if pinned is None:
        if not relock:
            raise FetchError(f"{src.id}: no pinned hash; run with --lock to record it")
        lock[src.id] = {"url": src.url, "sha256": digest, "bytes": size}
        log.info("locked %s sha256=%s", src.id, digest[:12])
    elif pinned["sha256"] != digest or pinned["url"] != src.url:
        raise FetchError(f"{src.id}: hash or URL differs from the lock (expected {pinned['sha256'][:12]}, "
                         f"got {digest[:12]}); refusing to use it")
    return {"id": src.id, "url": src.url, "license": src.license, "file": src.local.as_posix(),
            "sha256": digest, "bytes": size}


def convert(src: Source, ref: Path) -> dict[str, Any]:
    """Run datagen/rda.py isolated (-I): untrusted input, no project modules on sys.path."""
    out = ref / src.output
    proc = subprocess.run([sys.executable, "-I", str(RDA_SCRIPT), str(ref / src.local), str(out)],
                          capture_output=True, text=True, timeout=600)
    if proc.returncode != 0:
        detail = proc.stdout.strip() or proc.stderr.strip()[-500:]
        raise FetchError(f"{src.id}: conversion failed: {detail}")
    info = json.loads(proc.stdout)
    return {"output": src.output.as_posix(), "output_sha256": sha256(out), **info}


def run(relock: bool = False, sources: list[Source] | None = None,
        url_for: dict[str, str] | None = None, lock_path: Path = LOCK) -> dict[str, Any]:
    """url_for overrides download URLs (tests use file:// URLs); the lock always records src.url."""
    ref = reference_dir()
    sources = sources if sources is not None else load_sources()
    lock = load_lock(lock_path)
    entries = []
    for src in sources:
        entry = ensure_source(src, ref, lock, relock, (url_for or {}).get(src.id))
        entry.update(convert(src, ref))
        entries.append(entry)
        log.info("%s: %d rows x %d columns", src.id, entry["rows"], len(entry["columns"]))
    if relock:
        lock_path.write_text(json.dumps(dict(sorted(lock.items())), indent=2) + "\n", encoding="utf-8", newline="\n")
    manifest = {
        "schema_version": 1,
        "created": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "tools": {"python": sys.version.split()[0], "rdata": _version("rdata"), "pyarrow": _version("pyarrow")},
        "datasets": entries,
    }
    (ref / "MANIFEST.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
                                       encoding="utf-8", newline="\n")
    return manifest


def _version(dist: str) -> str:
    from importlib.metadata import version
    return version(dist)


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    parser = argparse.ArgumentParser(prog="datagen.fetch_reference", description=__doc__.splitlines()[0])
    parser.add_argument("--lock", action="store_true",
                        help="record hashes for sources that have none (never overwrites a pinned hash)")
    args = parser.parse_args(argv)
    try:
        manifest = run(relock=args.lock)
    except FetchError as e:
        log.error("%s", e)
        return 1
    log.info("reference ready: %d datasets ($REFERENCE_DIR/MANIFEST.json)", len(manifest["datasets"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
