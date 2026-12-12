"""CORE (CDISC Rules Engine) conformance runner.

    uv run --env-file .env python -m tools.core install
    uv run --env-file .env python -m tools.core validate DIR -s sdtmig -v 3-4 --out REPORT.json [--ct sdtmct-2026-09-25]

`install` downloads the pinned CORE source archive (its rules cache needs no API key),
verifies its sha256 and extracts it to $CORE_DIR. The cache files are Python pickles, so they
are trusted only through that pinned hash.

`validate` converts every *.parquet / *.xpt under DIR to SAS XPT v5 in a temp dir (CORE does
not read Parquet), runs CORE's own CLI there, writes CORE's full JSON report to --out (which
can hold subject ids and values: put it where the data lives), and prints a values-free
summary: rule statuses, and issue counts per rule and dataset.

Known limitation (P1 spike): without Define-XML, CORE does not run codelist (CT) value checks.
"""

from __future__ import annotations

import argparse
import collections
import datetime as dt
import hashlib
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

import pandas as pd
import pyarrow.parquet as pq
import pyarrow.types as pa_types
import pyreadstat

from tools.engine import scrub

log = logging.getLogger("tools.core")

REPO = Path(__file__).resolve().parents[1]
CORE_VERSION = "1.0.0"
ARCHIVE_URL = f"https://github.com/cdisc-org/cdisc-rules-engine/archive/refs/tags/v{CORE_VERSION}.zip"
ARCHIVE_SHA256 = "2f95f8b5f05d276562648c7ce60099d01de2e8e1569e830702b1179b3b425381"
SAS_EPOCH = dt.datetime(1960, 1, 1)
STATUSES = ("SUCCESS", "ISSUE REPORTED", "EXECUTION ERROR", "SKIPPED")


class CoreError(RuntimeError):
    pass


# --------------------------------------------------------------------------- location
def core_dir() -> Path:
    """$CORE_DIR: the extracted CORE source root (holds core.py), outside the repo."""
    try:
        raw = os.environ["CORE_DIR"]
    except KeyError as e:
        raise CoreError("CORE_DIR is not set (see .env.example; run with `uv run --env-file .env`)") from e
    p = Path(raw)
    p = (p if p.is_absolute() else REPO / p).resolve()
    if p == REPO or REPO in p.parents:
        raise CoreError("CORE_DIR must be outside the repository")
    return p


def check_installed(root: Path) -> None:
    if not (root / "core.py").is_file() or not (root / "resources" / "cache" / "rules.pkl").is_file():
        raise CoreError("CORE is not installed at $CORE_DIR (run `python -m tools.core install`)")
    out = subprocess.run([sys.executable, "core.py", "version"], cwd=root, capture_output=True, text=True,
                         timeout=300)
    version = out.stdout.strip().splitlines()[-1] if out.stdout.strip() else ""
    if version != CORE_VERSION:
        raise CoreError(f"CORE at $CORE_DIR reports version {version!r}, expected {CORE_VERSION}")


def install() -> Path:
    root = core_dir()
    if (root / "core.py").exists():
        log.info("already installed")
        check_installed(root)
        return root
    root.parent.mkdir(parents=True, exist_ok=True)
    archive = root.parent / f"cdisc-rules-engine-v{CORE_VERSION}.zip"
    if not archive.exists():
        log.info("download CORE v%s", CORE_VERSION)
        req = urllib.request.Request(ARCHIVE_URL, headers={"User-Agent": "clinical-agent-core-install"})
        with urllib.request.urlopen(req, timeout=600) as resp, archive.open("wb") as fh:  # noqa: S310
            shutil.copyfileobj(resp, fh)
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    if digest != ARCHIVE_SHA256:
        raise CoreError(f"CORE archive sha256 {digest[:12]} does not match the pinned {ARCHIVE_SHA256[:12]}")
    with zipfile.ZipFile(archive) as z, tempfile.TemporaryDirectory(dir=root.parent) as tmp:
        z.extractall(tmp)
        (extracted,) = Path(tmp).iterdir()
        extracted.rename(root)
    check_installed(root)
    return root


# --------------------------------------------------------------------------- conversion
def to_xpt(src: Path, dst_dir: Path) -> Path:
    """Parquet -> XPT v5, keeping variable and dataset labels (field/schema metadata)."""
    name = src.stem.upper()
    if src.suffix.lower() == ".xpt":
        return Path(shutil.copy(src, dst_dir / f"{src.stem.lower()}.xpt"))
    table = pq.read_table(src)
    labels = [(f.metadata or {}).get(b"label", b"").decode("utf-8")[:40] for f in table.schema]
    ds_label = (table.schema.metadata or {}).get(b"dataset_label", b"").decode("utf-8")[:40]
    df: pd.DataFrame = table.to_pandas()
    formats: dict[str, str] = {}
    for f in table.schema:
        # Explicit SAS numbers: pyreadstat's own datetime64 handling silently wrote 1970-01-01 (P1 U3).
        if pa_types.is_date(f.type):
            df[f.name] = [None if v is None or pd.isna(v) else float((v - SAS_EPOCH.date()).days)
                          for v in table.column(f.name).to_pylist()]
            formats[f.name] = "DATE9."
        elif pa_types.is_timestamp(f.type):
            df[f.name] = [None if v is None else (v - SAS_EPOCH).total_seconds()
                          for v in table.column(f.name).to_pylist()]
            formats[f.name] = "DATETIME20."
    out = dst_dir / f"{src.stem.lower()}.xpt"
    pyreadstat.write_xport(df, str(out), table_name=name, file_label=ds_label, file_format_version=5,
                           column_labels=labels, variable_format=formats or None)
    return out


# --------------------------------------------------------------------------- summary
def summarize(report: dict[str, Any]) -> dict[str, Any]:
    """Values-free view of a CORE JSON report: no subject ids, no data values, no paths."""
    details = report.get("Conformance_Details", {})
    rules = report.get("Rules_Report", [])
    status = collections.Counter(r.get("status") for r in rules)
    issues = sorted(({"dataset": i["dataset"], "core_id": i["core_id"], "cdisc_rule_id": None,
                      "message": i["message"], "issues": i["issues"]} for i in report.get("Issue_Summary", [])),
                    key=lambda d: (d["core_id"], d["dataset"]))
    cdisc_ids = {r["core_id"]: r.get("cdisc_rule_id") for r in rules}
    for i in issues:
        i["cdisc_rule_id"] = cdisc_ids.get(i["core_id"])
    return {
        "engine": details.get("CORE_Engine_Version"),
        "standard": details.get("Standard"), "version": details.get("Version"),
        "ct_version": details.get("CT_Version") or None,
        "define_xml": details.get("Define_XML_Version"),
        "datasets": {d["filename"]: d.get("length") for d in report.get("Dataset_Details", [])},
        "rule_status_counts": {s: status.get(s, 0) for s in STATUSES},
        "issues": issues,
        "execution_errors": sorted({r["core_id"] for r in rules if r.get("status") == "EXECUTION ERROR"}),
    }


def validate(data_dir: Path, standard: str, version: str, out: Path, ct: str | None = None,
             root: Path | None = None) -> dict[str, Any]:
    root = root or core_dir()
    check_installed(root)
    files = sorted(p for p in data_dir.iterdir() if p.suffix.lower() in (".parquet", ".xpt"))
    if not files:
        raise CoreError("no .parquet or .xpt datasets in the input directory")
    with tempfile.TemporaryDirectory() as tmp:
        xdir = Path(tmp) / "data"
        xdir.mkdir()
        for f in files:
            to_xpt(f, xdir)
        report_base = Path(tmp) / "report"
        cmd = [sys.executable, "core.py", "validate", "-s", standard, "-v", version, "-d", str(xdir),
               "-of", "json", "-o", str(report_base), "-p", "disabled", "-l", "error"]
        if ct:
            cmd += ["-ct", ct]
        proc = subprocess.run(cmd, cwd=root, capture_output=True, text=True, timeout=7200)
        report_file = report_base.with_suffix(".json")
        if not report_file.exists():
            raise CoreError(f"CORE produced no report (exit {proc.returncode}): {proc.stderr.strip()[-800:]}")
        report = json.loads(report_file.read_text(encoding="utf-8"))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    return summarize(report)


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s", stream=sys.stderr)
    parser = argparse.ArgumentParser(prog="tools.core", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("install", help="download, verify and extract the pinned CORE release into $CORE_DIR")
    v = sub.add_parser("validate", help="run CORE on a directory of datasets")
    v.add_argument("data", type=Path)
    v.add_argument("-s", "--standard", required=True)
    v.add_argument("-v", "--version", required=True)
    v.add_argument("--ct", help="controlled terminology package, e.g. sdtmct-2026-09-25")
    v.add_argument("--out", type=Path, required=True, help="full CORE report (contains subject-level detail)")
    args = parser.parse_args(argv)
    try:
        if args.command == "install":
            install()
            log.info("CORE %s ready at $CORE_DIR", CORE_VERSION)
            return 0
        summary = validate(args.data, args.standard, args.version, args.out, args.ct)
    except CoreError as e:
        log.error("%s", e)
        return 1
    print(json.dumps(scrub(summary), indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
