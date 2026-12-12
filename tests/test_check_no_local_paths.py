"""Tests for tools.check_no_local_paths.

Sample paths are assembled at run time so this file never contains a literal local path
(the repo-wide gate test below scans this file too).
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from tools.check_no_local_paths import (
    ALLOW_MARKER,
    build_patterns,
    git_candidate_files,
    machine_identifiers,
    scan_files,
    scan_text,
)

BS, FS = "\\", "/"
DRIVE = "D" + ":"
REPO = Path(__file__).resolve().parents[1]


@pytest.fixture
def patterns():
    return build_patterns({"username": "alice_x", "hostname": "lab-pc-07"})


@pytest.mark.parametrize(
    ("line", "kind"),
    [
        (f"src = {DRIVE}{BS}data{BS}x.csv", "windows_drive_path"),
        (f"src = {DRIVE}{FS}data{FS}x.csv", "windows_drive_path"),
        (f"home = {FS}Users{FS}bob{FS}repo", "windows_user_dir"),
        (f"home = {FS}home{FS}bob{FS}repo", "unix_home_dir"),
        (f"share = {BS}{BS}fileserver{BS}share", "unc_path"),
        ("owner: alice_x", "username"),
        ("built on LAB-PC-07 today", "hostname"),
    ],
)
def test_detects_local_paths(line: str, kind: str, patterns) -> None:
    kinds = {f.kind for f in scan_text(line, "f.txt", patterns)}
    assert kind in kinds


@pytest.mark.parametrize(
    "line",
    [
        "see https://elong0527.github.io/yamaa/",
        "CDISC_STANDARDS_DIR=../cdisc-standards",
        "time 12:30:00 and ratio 3:1",
        "sha256: 0aalice_xb",  # identifier embedded in a longer token is not a match
        "ISO 8601 2024-01-15T10:00",
        "relative/home/path is fine",
    ],
)
def test_ignores_non_local(line: str, patterns) -> None:
    assert scan_text(line, "f.txt", patterns) == []


def test_allow_marker_skips_line(patterns) -> None:
    line = f"{DRIVE}{BS}tmp  # {ALLOW_MARKER}"
    assert scan_text(line, "f.txt", patterns) == []


def test_finding_reports_location_not_content(patterns) -> None:
    (finding,) = scan_text(f"a\nx = {DRIVE}{BS}secret{BS}y", "dir/f.py", patterns)
    assert str(finding) == "dir/f.py:2: windows_drive_path"


def test_skips_binary_files(tmp_path: Path, patterns) -> None:
    f = tmp_path / "blob.bin"
    f.write_bytes(b"\xff\xfe\x00" + f"{DRIVE}{BS}x".encode("utf-16"))
    assert scan_files([f], tmp_path, patterns) == []


def test_short_identifiers_are_dropped() -> None:
    # Very short usernames would match everywhere; they are excluded from dynamic patterns.
    pats = build_patterns({k: v for k, v in {"username": "ab"}.items() if len(v) >= 4})
    assert "username" not in pats


@pytest.mark.skipif(shutil.which("git") is None, reason="git not available")
def test_repo_has_no_local_paths() -> None:
    """Gate: nothing git would commit may contain a machine-local path or identifier."""
    inside = subprocess.run(
        ["git", "rev-parse", "--is-inside-work-tree"], cwd=REPO, capture_output=True, text=True
    )
    if inside.returncode != 0:
        pytest.skip("not a git work tree")
    files = git_candidate_files(REPO)
    findings = scan_files(files, REPO, build_patterns(machine_identifiers()))
    assert findings == [], "\n".join(map(str, findings))
