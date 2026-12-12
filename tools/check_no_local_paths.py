"""Scan files that would be committed for machine-local paths and identifiers.

Fails (exit 1) if any candidate file contains an absolute Windows drive path,
a user home directory, or the current machine's username / hostname.
The username and hostname are read at run time, never hardcoded.

A line may opt out with the marker ``path-scan: allow`` (use sparingly; review it).

Usage:
    uv run python -m tools.check_no_local_paths            # git candidate files
    uv run python -m tools.check_no_local_paths FILE...    # explicit files
"""

from __future__ import annotations

import argparse
import getpass
import logging
import re
import socket
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger("check_no_local_paths")

ALLOW_MARKER = "path-scan: allow"

# Static patterns: structure of local paths, independent of this machine.
STATIC_PATTERNS: dict[str, re.Pattern[str]] = {
    # C:\  or  D:/  at a word boundary (so "https://" does not match)
    "windows_drive_path": re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:[\\/]{1,2}(?=[A-Za-z0-9_.$~-])"),
    "windows_user_dir": re.compile(r"[\\/]Users[\\/][^\\/\s]+", re.IGNORECASE),
    "unix_home_dir": re.compile(r"(?<![A-Za-z0-9_])/home/[A-Za-z0-9_.-]+"),
    "unc_path": re.compile(r"(?<![\\])\\\\[A-Za-z0-9_.-]+\\[A-Za-z0-9_$.-]+"),
}

# Tokens too generic to be meaningful identifiers on their own.
_MIN_IDENT_LEN = 4


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    kind: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: {self.kind}"


def machine_identifiers() -> dict[str, str]:
    """Return this machine's username and hostname (read at run time)."""
    idents: dict[str, str] = {}
    try:
        idents["username"] = getpass.getuser()
    except Exception:  # noqa: BLE001 - absence is fine; static patterns still apply
        log.debug("username unavailable")
    host = socket.gethostname()
    if host:
        idents["hostname"] = host
    return {k: v for k, v in idents.items() if len(v) >= _MIN_IDENT_LEN}


def build_patterns(idents: dict[str, str]) -> dict[str, re.Pattern[str]]:
    patterns = dict(STATIC_PATTERNS)
    for kind, value in idents.items():
        # Bounded by non-alphanumerics so a hex hash containing the digits does not match.
        patterns[kind] = re.compile(
            rf"(?<![A-Za-z0-9]){re.escape(value)}(?![A-Za-z0-9])", re.IGNORECASE
        )
    return patterns


def scan_text(text: str, path: str, patterns: dict[str, re.Pattern[str]]) -> list[Finding]:
    findings: list[Finding] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        if ALLOW_MARKER in line:
            continue
        for kind, pattern in patterns.items():
            if pattern.search(line):
                findings.append(Finding(path, lineno, kind))
    return findings


def git_candidate_files(repo: Path) -> list[Path]:
    """Files git would commit: tracked + untracked-not-ignored."""
    out = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
        cwd=repo,
        check=True,
        capture_output=True,
    ).stdout
    return [repo / p for p in out.decode("utf-8").split("\0") if p]


def scan_files(files: list[Path], repo: Path, patterns: dict[str, re.Pattern[str]]) -> list[Finding]:
    findings: list[Finding] = []
    for f in files:
        if not f.is_file():
            continue
        try:
            text = f.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            log.debug("skip binary: %s", f)
            continue
        rel = f.relative_to(repo).as_posix() if f.is_relative_to(repo) else f.name
        findings.extend(scan_text(text, rel, patterns))
    return findings


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("files", nargs="*", type=Path, help="files to scan (default: git candidates)")
    args = parser.parse_args(argv)

    repo = Path.cwd()
    files = [f.resolve() for f in args.files] if args.files else git_candidate_files(repo)
    patterns = build_patterns(machine_identifiers())
    findings = scan_files(files, repo.resolve(), patterns)

    for f in findings:
        print(f)  # report goes to stdout for piping; never echoes the matched text
    log.info("scanned %d files, %d findings", len(files), len(findings))
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
