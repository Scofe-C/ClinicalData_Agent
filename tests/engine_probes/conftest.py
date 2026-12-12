"""Shared helpers for engine probes.

Probes are characterization tests: they assert what the pinned yamaa *does*, so an
engine upgrade that changes behaviour fails here first. Findings: docs/architecture/engine-notes.md.

Every probe runs in a temp copy of its directory (the repo, and the Docker image's
/work, stay read-only; outputs never land in git).
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Callable

import pytest

from probe_helpers import PROBES


@pytest.fixture
def probe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[[str], Path]:
    """Copy tests/engine_probes/<name> to a temp dir and chdir into it."""

    def _copy(name: str) -> Path:
        dst = tmp_path / name
        shutil.copytree(PROBES / name, dst)
        monkeypatch.chdir(dst)
        return dst

    return _copy
